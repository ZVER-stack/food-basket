from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from foodai.agents.savings import SavingsAgent, run as savings_run, DEFINITIONS, validate_value
from foodai.application import Application, MODES
from foodai.services.address import AddressService
from foodai.services.catalog import Catalog
from foodai.services.llm import GroqLLM, LLMError
from foodai.services.nutrition import calculate_nutrition, compare_nutrition
from foodai.services.pricing import calculate_basket, compare_stores, package_count
from foodai.services.savings_mock import SavingsMockLLM
from foodai.services.substitutions import admissibility, savings_amount
from foodai.storage import Storage

ROOT = Path(__file__).parents[1]
QUERY = 'Филе курицы Эталон 1 кг, йогурт Эталон 500 г, творог Эталон 5% 400 г; белок нельзя уменьшать'


@pytest.fixture
def savings_catalog():
    return Catalog(ROOT / 'fixtures/savings_catalog.json')


@pytest.fixture
def savings_agent(savings_catalog):
    return SavingsAgent(savings_catalog, SavingsMockLLM(savings_catalog))


async def confirmed(agent, context=None, query=QUERY):
    context = context if context is not None else {'zone_id': 'msk_center'}
    first = await agent.run(query, context)
    assert first.status == 'need_clarification', first.text
    assert first.structured['needs_baseline_confirmation']
    return await agent.run('да', context), context


def test_S1_saving_is_checkout_difference_and_percentage():
    assert savings_amount('500', '425') == {'rub': '75', 'percent': '15.00', 'is_saving': True}
    assert savings_amount(0, 0)['percent'] is None
    assert not savings_amount(500, 600)['is_saving']


async def test_S1_full_dialogue_has_500_to_425_and_verified_protein(savings_agent):
    first, context = await confirmed(savings_agent)
    result = await savings_agent.run('Творог не трогай', context)
    assert result.status == 'ok'
    assert result.structured['baseline']['basket']['total'] == '500'
    best = result.structured['best']
    assert best['total'] == '425' and best['saving']['rub'] == '75'
    assert Decimal(best['saving']['percent']) == 15
    assert best['nutrition']['totals']['protein'] == '293'
    assert result.structured['baseline']['nutrition']['totals']['protein'] == '293'
    assert [row['tool'] for row in result.structured['tool_trace']] == [
        'find_alternatives', 'calculate_basket', 'calculate_nutrition', 'compare_stores']
    assert 'ТЕСТОВЫЕ' in result.text and '01.11.2026' in result.text
    assert 'Без доставки' in result.text and '15%' in result.text
    assert first.structured['best']['total'] == '405'


def test_S2_200_to_180_protein_is_rejected():
    before = {'totals': {'protein': '200', 'kcal': None, 'fat': None, 'carbs': None}}
    after = {'totals': {'protein': '180', 'kcal': None, 'fat': None, 'carbs': None}}
    assert compare_nutrition(before, after, {'preserve_protein': True}) == ['protein: значение уменьшилось']


async def test_S2_python_rejects_model_proposal_with_lower_protein(savings_agent):
    _, context = await confirmed(savings_agent)
    state = context['agent_state']
    state.pop('candidate_baskets', None)
    state.pop('candidate_nutrition', None)
    state.pop('result', None)
    # A real, cheaper yogurt with less protein is in the model's offered pool.
    args = {'baskets': [{'storefront_id': 'lavka_small:msk_center', 'items': [
        {'requirement_id': r['id'], 'sku': 'lavka_small_weak_yogurt' if 'йогурт' in r['query'] else
         next(s['sku'] for s in state['baseline']['selections'] if s['requirement_id'] == r['id'])}
        for r in state['requirements']]}]}
    savings_agent._execute('calculate_basket', args, state, '')
    savings_agent._execute('calculate_nutrition', {}, state, '')
    result = savings_agent._execute('compare_stores', {}, state, '')
    assert result['best'] is None
    rejected = result['comparison']['rejected']
    assert any('protein: значение уменьшилось' in b['rejection_reasons'] for b in rejected)


async def test_S3_locked_curd_remains_exact_sku_and_store(savings_agent):
    _, context = await confirmed(savings_agent)
    result = await savings_agent.run('Не меняй творог', context)
    best = result.structured['best']
    curd = next(line for line in best['lines'] if 'Творог' in line['name'])
    assert curd['sku'] == 'lavka_small_curd'
    assert best['storefront_id'] == 'lavka_small:msk_center'
    assert 'творог 5%' in result.text


async def test_S3_ambiguous_pronoun_is_clarified_without_silent_substitution(savings_agent):
    _, context = await confirmed(savings_agent)
    result = await savings_agent.run('Этот продукт не меняй', context)
    assert result.status == 'need_clarification' and 'Какую позицию' in result.text
    result = await savings_agent.run('творог', context)
    assert result.status == 'ok'
    assert next(line for line in result.structured['best']['lines'] if 'Творог' in line['name'])['sku'] == 'lavka_small_curd'


def test_S4_cheaper_per_100g_does_not_mean_cheaper_checkout():
    assert package_count(400, 2000, 'g') * 400 == 400
    assert package_count(400, 400, 'g') * 100 == 100
    assert not savings_amount(100, 400)['is_saving']


def test_S5_partial_store_cannot_win():
    full = {'storefront_id': 'A', 'complete': True, 'total': '425'}
    partial = {'storefront_id': 'B', 'complete': False, 'total': '1'}
    assert compare_stores([partial, full])['winner'] == 'A'


async def test_S6_without_profitable_alternatives_no_saving_claim(tmp_path):
    data = json.loads((ROOT / 'fixtures/savings_catalog.json').read_text(encoding='utf-8'))
    data['products'] = [p for p in data['products'] if p['brand'] == 'Эталон']
    path = tmp_path / 'only_original.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    catalog = Catalog(path)
    result, _ = await confirmed(SavingsAgent(catalog, SavingsMockLLM(catalog)))
    assert result.status == 'ok' and result.structured['best'] is None
    assert 'Достоверной экономии не найдено' in result.text
    assert 'Экономия:' not in result.text


async def test_malformed_catalog_protein_is_unknown_not_a_runtime_failure(tmp_path):
    data=json.loads((ROOT/'fixtures/savings_catalog.json').read_text(encoding='utf-8'))
    for product in data['products']:
        if 'yogurt' in product['sku']:
            product['protein']='NaN'
    path=tmp_path/'unknown_nutrition.json'
    path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    catalog=Catalog(path)
    result,_=await confirmed(SavingsAgent(catalog,SavingsMockLLM(catalog)))
    assert result.status=='ok' and result.structured['best'] is None
    assert 'недостаточно подтверждённых данных' in result.text


async def test_S7_banning_brand_recalculates_and_preserves_previous_lock(savings_agent):
    _, context = await confirmed(savings_agent)
    await savings_agent.run('Творог не трогай', context)
    result = await savings_agent.run('Не покупай бренд Эконом', context)
    assert result.structured['best']['total'] == '435'
    assert 'Эконом' in result.structured['constraints']['exclude_brands']
    assert all('Эконом' not in line['name'] for line in result.structured['best']['lines'])
    assert next(line for line in result.structured['best']['lines'] if 'Творог' in line['name'])['sku'] == 'lavka_small_curd'


@pytest.mark.parametrize('required,size,unit,expected', [(1000,930,'ml',2),(400,400,'g',1),
    (1,'0.5','kg',2),(10,10,'pcs',1),(3,10,'pack',3)])
def test_package_counts(required, size, unit, expected):
    assert package_count(required, size, unit) == expected


@pytest.mark.parametrize('value', [0,-1,'NaN','Infinity',True,None])
def test_package_count_rejects_invalid_quantities(value):
    with pytest.raises((ValueError, TypeError)):
        package_count(value, 100, 'g')


def test_physical_units_and_piece_weight_never_guessed():
    with pytest.raises(ValueError):
        package_count(1000, 1000, 'g', 'ml')
    egg = {'sku': 'egg', 'package_qty': 10, 'package_unit': 'pcs', 'nutrition_per': '100_g',
           'nutrition_source': 'product', 'protein': '12', 'kcal': '150', 'fat': '10', 'carbs': '1'}
    result = calculate_nutrition([{'product': egg, 'quantity': 10, 'unit': 'pcs'}])
    assert result['totals']['protein'] is None


def test_pantry_and_duplicate_requirements_buy_shared_whole_packs(savings_catalog):
    reqs = [{'id': 'a', 'query': 'йогурт', 'quantity': '300', 'unit': 'g'},
            {'id': 'b', 'query': 'йогурт', 'quantity': '300', 'unit': 'g'}]
    choices = [{'requirement_id': r['id'], 'sku': 'lavka_small_yogurt'} for r in reqs]
    result = calculate_basket(reqs, choices, 'lavka_small:msk_center', savings_catalog, 'msk_center',
                              pantry={'lavka_small_yogurt': {'quantity': 150, 'unit': 'g'}})
    assert result['total'] == '100' and result['lines'][0]['packages'] == 1
    assert result['lines'][0]['required_qty'] == '600'
    assert result['lines'][0]['pantry_used'] == '150'
    assert result['lines'][0]['leftover_qty'] == '50'


def test_fractional_packs_are_rejected(savings_catalog):
    with pytest.raises(ValueError):
        calculate_basket([{'id':'a','query':'йогурт','quantity':'0.5','unit':'pack'}], [],
                          'lavka_small:msk_center', savings_catalog, 'msk_center')


def test_nutrition_uses_consumed_quantity_not_rounded_package_count(savings_catalog):
    product = savings_catalog.get_product_details('lavka_small_yogurt', 'lavka_small:msk_center', 'msk_center')
    result = calculate_nutrition([{'product': product, 'quantity': 600, 'unit': 'g'}])
    assert result['totals']['protein'] == '30'
    assert package_count(600,500,'g') == 2


def test_reference_values_are_marked_as_estimates(savings_catalog):
    product = savings_catalog.get_product_details('lavka_small_yogurt', 'lavka_small:msk_center', 'msk_center')
    product['nutrition_source'] = 'reference'
    result = calculate_nutrition([{'product': product, 'quantity': 500, 'unit': 'g'}])
    assert result['estimated'] and result['lines'][0]['reference']


@pytest.mark.parametrize('bad', [None,'','NaN','-5'])
def test_unknown_or_invalid_nutrition_never_becomes_zero_or_equal(bad, savings_catalog):
    product = savings_catalog.get_product_details('lavka_small_yogurt', 'lavka_small:msk_center', 'msk_center')
    product['protein'] = bad
    report = calculate_nutrition([{'product': product, 'quantity': 500, 'unit': 'g'}])
    assert report['totals']['protein'] is None
    assert compare_nutrition(report, report, {'preserve_protein': True})


def test_allergens_and_vegetarianism_require_verified_data(savings_catalog):
    product = savings_catalog.get_product_details('lavka_small_yogurt','lavka_small:msk_center','msk_center')
    req = {'id':'a','query':'йогурт','quantity':'500','unit':'g'}
    assert admissibility(req, product, {'allergens':['орехи']})
    assert admissibility(req, product, {'vegetarian':True})
    product.update(verified_allergens=[],vegetarian=True)
    assert not admissibility(req,product,{'allergens':['орехи'],'vegetarian':True})
    product['verified_allergens']=['орехи']
    assert admissibility(req,product,{'allergens':['орехи']})
    product['verified_allergens']=['арахис']
    assert admissibility(req,product,{'allergens':['орехи']})
    product['verified_allergens']=[]
    assert admissibility(req,product,{'allergens':['неуточнённый аллерген']})


@pytest.mark.parametrize('text',['Аллергий нет','Нет аллергии','Я не вегетарианец'])
def test_explicit_absence_of_dietary_restrictions_is_not_reversed(text):
    from foodai.services.savings_input import trusted_constraints
    result=trusted_constraints(text,[])
    assert not result.get('allergens') and not result.get('vegetarian')


def test_chicken_fillet_cannot_be_replaced_with_raw_wings_or_mince():
    req={'id':'a','query':'филе курицы','quantity':'1000','unit':'g'}
    original={'sku':'a','name':'Филе курицы','category':'Птица','package_unit':'g','storefront_id':'A'}
    for name in ['Крылья куриные','Фарш куриный','Котлеты куриные']:
        candidate=original|{'sku':'b','name':name}
        assert admissibility(req,candidate,{},original)


def test_plain_curd_cannot_be_replaced_with_infant_food():
    req = {'id':'a','query':'творог 5%','quantity':'400','unit':'g'}
    product = {'sku':'a','name':'Творог ФрутоНяня, 5%, с 6 месяцев, 100 г',
               'category':'Детское питание','package_unit':'g','storefront_id':'A'}
    assert admissibility(req, product, {})
    ordinary = {**product, 'name':'Творог 5%, 200 г', 'category':'Молочные продукты'}
    assert not admissibility(req, ordinary, {})


def test_search_filters_food_family_before_truncating_fuzzy_results(tmp_path):
    data=json.loads((ROOT/'fixtures/savings_catalog.json').read_text(encoding='utf-8'))
    prototype=data['products'][0]
    for i in range(30):
        data['products'].append(prototype|{'sku':f'milk_{i}','name':f'Молоко 5% {i}',
            'category':'Молочные','price_rub':1,'brand':'Похожее'})
    path=tmp_path/'fuzzy.json'
    path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    catalog=Catalog(path)
    agent=SavingsAgent(catalog,SavingsMockLLM(catalog))
    state={'zone_id':'msk_center','constraints':{},'requirements':[
        {'id':'a','query':'творог 5%','quantity':'400','unit':'g'}]}
    result=agent._search({},state,False)
    assert any(result['results']['a'].values())
    assert all('творог' in p['name'].lower() for rows in result['results']['a'].values() for p in rows)


async def test_missing_amounts_are_clarified_without_losing_other_items(savings_agent):
    context = {'zone_id':'msk_center'}
    first = await savings_agent.run('йогурт Эталон, творог Эталон 5% 400 г',context)
    assert first.status == 'need_clarification' and not first.structured.get('needs_baseline_confirmation')
    second = await savings_agent.run('500 г',context)
    assert second.structured['needs_baseline_confirmation']
    assert len(second.structured['requirements']) == 2
    assert [Decimal(r['quantity']) for r in second.structured['requirements']] == [500,400]


async def test_user_must_confirm_baseline_and_source_is_not_invented(savings_agent):
    context = {'zone_id':'msk_center'}
    first = await savings_agent.run(QUERY, context)
    assert first.status == 'need_clarification' and 'Экономия:' not in first.text
    assert first.structured['baseline']['source'] == 'awaiting_confirmation'
    assert (await savings_agent.run('покажи варианты',context)).status == 'need_clarification'


async def test_model_cannot_reduce_explicit_quantity_or_disable_protein_guard(savings_catalog):
    agent = SavingsAgent(savings_catalog,None)
    state = {'zone_id':'msk_center','constraints':{}}
    req = {'id':'a','query':'филе курицы','quantity':'500','unit':'g'}
    with pytest.raises(ValueError):
        agent._set_request({'items':[req],'replace_all':True},state,'филе курицы 1 кг')
    req['quantity'] = '1000'
    agent._set_request({'items':[req],'replace_all':True,'constraints':{'preserve_protein':False}},state,
                       'филе курицы 1 кг; белок нельзя уменьшать')
    assert state['constraints']['preserve_protein'] is True


async def test_foreign_zone_or_hallucinated_sku_rejected_before_pricing(savings_agent):
    _, context = await confirmed(savings_agent)
    state = context['agent_state']
    with pytest.raises(ValueError):
        savings_agent._calculate({'baskets':[{'storefront_id':'lavka_small:msk_09','items':[]}]},state)
    with pytest.raises(ValueError):
        savings_agent._calculate({'baskets':[{'storefront_id':'lavka_small:msk_center','items':[
            {'requirement_id':state['requirements'][0]['id'],'sku':'invented'}]}]},state)


async def test_pack_request_keeps_original_physical_amount(savings_agent):
    result, context = await confirmed(savings_agent,query='йогурт Эталон 1 упаковка')
    req = context['agent_state']['requirements'][0]
    assert req['unit'] == 'g' and Decimal(req['quantity']) == 500


async def test_unknown_repeated_tool_stops_without_an_action_budget(savings_catalog):
    llm = AsyncMock()
    llm.complete.return_value = {'tool_calls':[{'function':{'name':'execute_sql','arguments':'{}'}}]}
    result = await SavingsAgent(savings_catalog,llm).run('йогурт Эталон 500 г',{'zone_id':'msk_center'})
    assert result.status == 'partial' and llm.complete.call_count == 2
    assert result.structured['stop_reason'] == 'repeated_action'
    assert result.structured['last_error'] and result.structured['phase'] == 'request'
    assert len(result.structured['tool_trace']) == 2
    assert all('error' in r['result'] for r in result.structured['tool_trace'])


@pytest.mark.parametrize('confirm_old', [False, True])
async def test_new_incomplete_list_replaces_old_basket_instead_of_searching_old_alternatives(savings_agent, confirm_old):
    context = {'zone_id': 'msk_center'}
    await savings_agent.run(QUERY, context)
    if confirm_old:
        await savings_agent.run('Подтвердить корзину', context)
    result = await savings_agent.run('молоко 1 л, филе курицы', context)
    assert result.status == 'need_clarification'
    assert result.structured['tool_trace'][0]['tool'] == 'set_savings_request'
    assert [r['query'] for r in context['agent_state']['requirements']] == ['молоко', 'филе курицы']
    assert context['agent_state']['requirements'][0]['quantity'] == '1000'
    assert context['agent_state']['requirements'][1]['quantity'] is None
    assert not context['agent_state'].get('baseline')
    assert not context['agent_state']['constraints'].get('preserve_protein')
    assert not any(t['tool'] == 'find_alternatives' for t in result.structured['tool_trace'])


@pytest.mark.parametrize('suffix', ['', '. Белок нельзя уменьшать', '.Белок нельзя уменьшать'])
async def test_screenshot_list_starts_a_new_five_item_request(savings_agent, suffix):
    _, context = await confirmed(savings_agent)
    text = ('молоко литр, яйца 10штук, курица 900грам филе, '
            'хлеб черный 1 буханка, пеппер стейк охлажденный 1 штука') + suffix
    result = await savings_agent.run(text, context)
    needs = context['agent_state']['requirements']
    assert len(needs) == 5
    assert [(r['quantity'], r['unit']) for r in needs] == [
        ('1000', 'ml'), ('10', 'pcs'), ('900', 'g'), ('1', 'pack'), ('1', 'pcs')]
    assert result.structured['tool_trace'][0]['tool'] == 'set_savings_request'
    assert result.structured.get('stop_reason') != 'repeated_action'
    assert all('йогурт' not in r['query'] and 'творог' not in r['query'] for r in needs)
    if suffix:
        assert context['agent_state']['constraints']['preserve_protein'] is True


def test_food_descriptors_and_decimal_quantities_are_not_dropped_as_constraints():
    from foodai.services.savings_input import local_request
    items, prompt, _ = local_request('капуста белокочанная 1,5 кг, молоко 1.5 л. Белок нельзя уменьшать')
    assert not prompt and len(items) == 2
    assert items[0]['query'] == 'капуста белокочанная' and items[0]['quantity'] == '1500.0'
    assert items[1]['quantity'] == '1500.0'


async def test_provider_failure_preserves_five_item_draft_and_protein_constraint(savings_catalog):
    llm = AsyncMock()
    llm.complete.side_effect = LLMError('API failed')
    llm.last_error = {'status': 400, 'code': 'json_validate_failed'}
    agent = SavingsAgent(savings_catalog, llm)
    context = {'zone_id': 'msk_center'}
    text = ('яйца 10штук, молоко литр, курица 900грам филе, хлеб черный 1 буханка, '
            'пеппер стейк охлажденный 1 штука. Белок нельзя уменьшать')
    result = await agent.run(text, context)
    assert result.status == 'error'
    assert len(context['agent_state']['input_draft']) == 5
    assert context['agent_state']['constraints']['preserve_protein'] is True
    snapshot = json.loads(llm.complete.call_args.args[0][1]['content'])
    assert len(snapshot['input_draft']) == 5
    assert result.structured['provider_code'] == 'json_validate_failed'


def test_new_list_detection_preserves_followup_questions_and_constraints():
    from foodai.services.savings_input import starts_new_request
    assert starts_new_request('молоко 1 л, курица')
    assert starts_new_request('молоко, яйца')
    for text in ['Творог не трогай', 'Сколько сэкономлю?', 'Покажи варианты, пожалуйста',
                 'Удешеви эту корзину', 'Подтвердить корзину', '500 г']:
        assert not starts_new_request(text), text


@pytest.mark.parametrize('limit', [None, 0, 30])
async def test_savings_finishes_after_more_than_eight_useful_actions(savings_catalog, limit):
    driver = SavingsMockLLM(savings_catalog)
    cards = list(savings_catalog.by_zone['msk_center'])[:12]
    pending = list(cards)
    delivered = []
    llm = AsyncMock()

    async def complete(messages, tools):
        snapshot = json.loads(messages[1]['content'])
        if snapshot.get('last_product'):
            delivered.append(snapshot['last_product']['sku'])
        if pending and 'get_product_details' in {t['function']['name'] for t in tools}:
            p = pending.pop()
            return {'tool_calls': [{'function': {'name': 'get_product_details', 'arguments': json.dumps({
                'sku': p.sku, 'storefront_id': p.storefront_id})}}]}
        return await driver.complete(messages, tools)

    llm.complete.side_effect = complete
    agent = SavingsAgent(savings_catalog, llm, max_tools=limit)
    context = {'zone_id': 'msk_center'}
    initial = await agent.run(QUERY, context)
    assert initial.structured['needs_baseline_confirmation']
    assert all(t.get('local') for t in initial.structured['tool_trace'][1:])
    pending[:] = cards
    result = await agent.run('Подтвердить корзину', context)
    assert result.status == 'ok' and len(result.structured['tool_trace']) > 8
    assert len(delivered) == 12  # Every retrieved card is returned to the model.
    assert result.structured['best']['saving']['rub'] == '95'


async def test_provider_failure_is_user_friendly_without_losing_state(savings_catalog):
    llm = AsyncMock()
    llm.complete.side_effect = LLMError('Временный сбой API')
    context = {'zone_id':'msk_center'}
    result = await SavingsAgent(savings_catalog,llm).run(QUERY,context)
    assert result.status == 'error' and 'Временный сбой' in result.text
    assert 'Traceback' not in result.text


async def test_uncovered_zone_does_not_invoke_llm(savings_agent):
    savings_agent.catalog.manifest.clear()
    result = await savings_agent.run(QUERY,{'zone_id':'msk_center'})
    assert result.status == 'no_data'


async def test_application_persists_constraints_and_isolates_users_and_new_address(tmp_path,savings_agent):
    app = Application(Storage(tmp_path/'users.sqlite'),AddressService(savings_agent.catalog),{'savings':savings_agent})
    for uid,zone in [(1,'msk_center'),(2,'msk_09')]:
        await app.handle(uid,zone)
        await app.handle(uid,MODES['savings'])
        await app.handle(uid,QUERY)
        await app.handle(uid,'да')
    await app.handle(1,'Творог не трогай')
    restarted = Application(Storage(app.storage.path),app.addresses,app.agents)
    state1 = restarted.storage.get(1)['agent_states']['savings']
    state2 = restarted.storage.get(2)['agent_states']['savings']
    assert state1['constraints']['locked_ids'] and not state2['constraints']['locked_ids']
    assert state1['zone_id']=='msk_center' and state2['zone_id']=='msk_09'
    await restarted.handle(1,'Изменить адрес')
    assert not restarted.storage.get(1).get('agent_states')
    assert restarted.storage.get(2)['zone_id']=='msk_09'


async def test_common_run_contract_and_bootstrap_register_savings(tmp_path,savings_catalog):
    from foodai.bootstrap import build
    from foodai.config import Settings
    settings = Settings('','','openai/gpt-oss-120b','https://api.groq.com/openai/v1','mock',
        str(ROOT/'fixtures/savings_catalog.json'),str(tmp_path/'users.sqlite'),'','',8)
    app = build(settings)
    assert set(app.agents)=={'basket','savings','cook','meal_plan'}
    result = await savings_run(QUERY,{'catalog':savings_catalog,'zone_id':'msk_center'})
    assert not result.structured.get('needs_baseline_confirmation')
    assert 'baseline' in result.structured


async def test_groq_protocol_and_tool_usage_without_network_or_address_leak(savings_catalog,tmp_path):
    calls=[]
    driver=SavingsMockLLM(savings_catalog)
    async def response(request):
        payload=json.loads(request.content)
        calls.append(payload)
        assert 'СЕКРЕТНЫЙ_АДРЕС' not in request.content.decode()
        message=await driver.complete(payload['messages'],payload['tools'])
        return httpx.Response(200,json={'choices':[{'message':message}],
            'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}})
    real=httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient',side_effect=lambda **kw: real(**kw,transport=httpx.MockTransport(response))):
        agent=SavingsAgent(savings_catalog,GroqLLM('not-a-real-key','openai/gpt-oss-120b',
                                                'https://api.groq.com/openai/v1',tmp_path/'usage.jsonl'))
        context={'zone_id':'msk_center','user_address':'СЕКРЕТНЫЙ_АДРЕС','history':[{'user':'СЕКРЕТНЫЙ_АДРЕС'}]}
        result,_=await confirmed(agent,context)
    assert result.status=='ok' and len(calls)==3
    assert context['_usage']['total_tokens']==240
    log=(tmp_path/'usage.jsonl').read_text()
    assert 'not-a-real-key' not in log and 'СЕКРЕТНЫЙ_АДРЕС' not in log


def test_native_tool_argument_schema_rejects_price_injection():
    schema=DEFINITIONS['calculate_basket']['function']['parameters']
    with pytest.raises(ValueError):
        validate_value({'baskets':[],'fake_total':'0.01'},schema)


async def test_compact_context_preserves_all_offers_and_rejects_cross_store_references(savings_agent):
    _, context = await confirmed(savings_agent)
    state = deepcopy(context['agent_state'])
    state.pop('baseline')
    for groups in state['original_offers'].values():
        for rows in groups.values():
            for p in rows:
                p['category'] = 'Подробный раздел каталога ' * 30
    raw = savings_agent._snapshot(state)
    compact, refs, stores = savings_agent._model_snapshot(state, None, [])
    assert refs and stores
    assert len(json.dumps(compact)) < len(json.dumps(raw)) * 0.6
    count = 0
    for key, groups in compact['offers'].items():
        for store_ref, rows in groups.items():
            actual_store = stores[store_ref]
            originals = {p['sku']: p for p in raw['offers'][key][actual_store]}
            for values in rows:
                p = dict(zip(compact['offer_fields'], values))
                binding = refs[p['sku']]
                assert binding['storefront_id'] == actual_store
                original = originals[binding['sku']]
                for field in ('name', 'brand', 'package_qty', 'package_unit', 'price_rub'):
                    assert p[field] == original[field]
                count += 1
    assert count == sum(len(rows) for groups in raw['offers'].values() for rows in groups.values())
    ref, product = next(iter(refs.items()))
    wrong_store = next(s for s, actual in stores.items() if actual != product['storefront_id'])
    with pytest.raises(ValueError, match='другой витрине'):
        savings_agent._expand_action_refs('get_product_details',
            {'sku': ref, 'storefront_id': wrong_store}, refs, stores)


async def test_weight_priced_piece_is_clarified_without_dropping_other_items(tmp_path):
    data = json.loads((ROOT / 'fixtures/savings_catalog.json').read_text(encoding='utf-8'))
    p = data['products'][0] | {'sku': 'pepper_steak', 'name': 'Пеппер стейк охлажденный',
        'category': 'Мясо', 'package_qty': '300', 'package_unit': 'g', 'price_rub': '350'}
    data['products'].append(p)
    path = tmp_path / 'steak.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    catalog = Catalog(path)
    agent = SavingsAgent(catalog, SavingsMockLLM(catalog))
    context = {'zone_id': p['zone_id']}
    result = await agent.run('йогурт 500 г, пеппер стейк охлажденный 1 штука. Белок нельзя уменьшать', context)
    assert result.status == 'need_clarification' and 'упаковка' in result.text
    assert len(context['agent_state']['requirements']) == 2
    steak = context['agent_state']['requirements'][1]
    assert steak['quantity'] == '1' and steak['unit'] is None
    followup = await agent.run('1 упаковка', context)
    assert followup.structured.get('stop_reason') != 'repeated_action'
    assert len(context['agent_state']['requirements']) == 2
    assert context['agent_state']['requirements'][1]['unit'] == 'pack'
    assert context['agent_state']['constraints']['preserve_protein'] is True
    assert followup.structured['tool_trace'][0].get('local') is True


@pytest.mark.parametrize('query,name,category,expected', [
    ('яйца', 'Яйцо перепелиное Молодецкие', 'Яйца', False),
    ('яйца', 'Яйца куриные С1', 'Яйца', True),
    ('перепелиные яйца', 'Яйцо перепелиное Молодецкие', 'Яйца', True),
    ('Перепелиные яйца', 'Яйца куриные С1', 'Яйца', False),
    ('яйца', 'Шоколадные яйца', 'Сладости', False),
    ('пеппер стейк охлажденный', 'Сухарики Хрусteam стейк и чёрный перец', 'Снеки', False),
    ('Пеппер Стейк Охлажденный', 'Стейк охлажденный', 'Мясо', False),
    ('Пеппер Стейк Охлажденный', 'Пепперстейк говяжий охлажденный', 'Мясо', True),
    ('пеппер стейк охлажденный', 'Пепперстейк замороженный', 'Мясо', False),
    ('пеппер стейк охлажденный', 'Говяжий стейк в маринаде малина и перец охлажденный', 'Мясо', False),
    ('хлеб черный', 'Хлеб пшеничный белый', 'Хлеб', False),
    ('хлеб черный', 'Хлеб Столичный', 'Хлеб', True),
])
def test_requested_food_identity_is_checked_before_fuzzy_price_ranking(query, name, category, expected):
    from foodai.services.matching import matches_ingredient
    assert bool(matches_ingredient(query, name, category)) is expected


async def test_baseline_completes_each_store_instead_of_distributing_products_between_shops(savings_agent):
    _, context = await confirmed(savings_agent)
    state = deepcopy(context['agent_state'])
    state.pop('baseline')
    needs = state['requirements']
    stores = savings_agent.catalog.storefronts(state['zone_id'])
    args = {'baskets': [{'storefront_id': store, 'items': [{'requirement_id': req['id'],
        'sku': state['original_offers'][req['id']][store][0]['sku']}]} for store, req in zip(stores[:2], needs)]}
    original_args = deepcopy(args)
    result = savings_agent._calculate(args, state)
    assert args == original_args
    assert result['auto_completed']
    assert all(b['complete'] for b in result['baskets'])
    assert all({key for line in b['lines'] for key in line['requirement_ids']} ==
               {r['id'] for r in needs} for b in result['baskets'])
    assert state['baseline']['source'] == 'awaiting_confirmation'
    assert not state['confirmed']
    assert state['baseline']['basket']['total'] == '500'


async def test_missing_product_clarification_keeps_other_products_and_known_quantities(savings_agent):
    context = {'zone_id': 'msk_center'}
    result = await savings_agent.run('йогурт 500 г, пеппер стейк охлажденный 1 упаковка', context)
    assert result.status == 'need_clarification' and result.structured['missing_products']
    assert len(context['agent_state']['requirements']) == 2
    missing = result.structured['missing_products'][0]
    # A model may use replace_all for a single clarified item. Keep the
    # unaffected list and don't turn its known quantity into an unknown one.
    savings_agent._set_request({'items': [{'id': missing['id'], 'query': 'пепперстейк охлажденный',
        'quantity': None, 'unit': None}], 'replace_all': True}, context['agent_state'], 'пепперстейк охлажденный')
    assert len(context['agent_state']['requirements']) == 2
    assert context['agent_state']['requirements'][0]['quantity'] == '500'
    assert context['agent_state']['requirements'][1]['quantity'] == '1'
    assert context['agent_state']['requirements'][1]['unit'] == 'pack'


async def test_saved_baseline_calculation_resumes_without_any_provider_calls(savings_agent):
    _, context = await confirmed(savings_agent)
    context['agent_state'].pop('baseline')
    blocked_llm = AsyncMock()
    blocked_llm.complete.side_effect = LLMError('HTTP 429 must not be needed for arithmetic')
    savings_agent.llm = blocked_llm
    result = await savings_agent.run('продолжи', context)
    assert result.structured['needs_baseline_confirmation']
    assert result.structured['baseline']['basket']['total'] == '500'
    assert context['_usage']['model_calls'] == 0
    assert all(step.get('local') for step in result.structured['tool_trace'])
    blocked_llm.complete.assert_not_called()


def test_original_service_is_bound_even_if_model_omits_brand_and_keeps_network_in_query(catalog):
    from dataclasses import replace
    # This small fixture has no Vkusvill egg offer; add a valid one so a full
    # original basket exists, as in the actual ten-zone catalog.
    store = next(s for s in catalog.storefronts('msk_center') if s.startswith('vkusvill:'))
    egg = next(p for p in catalog.by_zone['msk_center'] if 'яйц' in p.name.casefold() and p.package_unit == 'pcs')
    egg = replace(egg, sku='vv_eggs', storefront_id=store, service='vkusvill', brand='ВкусВилл')
    catalog.products[store, 'msk_center', egg.sku] = egg
    catalog.by_zone['msk_center'].append(egg)
    agent = SavingsAgent(catalog, None)
    state = {'version': 1, 'zone_id': 'msk_center', 'constraints': {}}
    text = 'Сэкономь: молоко ВкусВилл 1 л, яйца ВкусВилл 10 шт. Бренды можно менять. КБЖУ не ограничиваю.'
    # Exact shape observed in the failed live request: no brand/source fields.
    args = {'items': [{'id': 'milk', 'query': 'молоко вкусвилл', 'quantity': '1000', 'unit': 'ml'},
                      {'id': 'eggs', 'query': 'яйца вкусвилл', 'quantity': '10', 'unit': 'pcs'}], 'replace_all': True}
    agent._set_request(args, state, text)
    assert [r['query'] for r in state['requirements']] == ['молоко', 'яйца']
    assert all(r['source_service'] == 'vkusvill' for r in state['requirements'])
    original = agent._search({}, state, False)['results']
    assert all(store.startswith('vkusvill:') for group in original.values() for store, rows in group.items() if rows)
    agent._calculate({'baskets': []}, state)
    assert state['baseline']['basket']['service'] == 'vkusvill'
    agent._confirm(state, 'user_confirmed')
    alternatives = agent._search({}, state, True)['results']
    assert any(not store.startswith('vkusvill:') for group in alternatives.values() for store, rows in group.items() if rows)


def test_explicit_brand_permission_overrides_model_brand_lock_but_preserves_original_shop(catalog):
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}}
    args = {'items': [{'id': 'milk', 'query': 'молоко ВкусВилл', 'quantity': '1000', 'unit': 'ml',
                       'brand': 'ВкусВилл', 'brand_locked': True}], 'replace_all': True}
    agent._set_request(args, state, 'Молоко ВкусВилл 1 л. Бренды можно менять.')
    req = state['requirements'][0]
    assert req['source_service'] == 'vkusvill' and req['brand_locked'] is False
    assert not req.get('brand')
    # Short quantity clarification must not erase the authorised shop.
    state['requirements'][0]['unit'] = None
    agent._set_request({'items': [dict(req, unit='ml')], 'replace_all': False}, state, '1 л')
    assert state['requirements'][0]['source_service'] == 'vkusvill'


def test_model_cannot_invent_a_more_expensive_original_shop(catalog):
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}}
    item = {'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml', 'source_service': 'vkusvill'}
    with pytest.raises(ValueError, match='не подтверждён'):
        agent._set_request({'items': [item], 'replace_all': True}, state, 'Молоко 1 л. Не покупай бренд ВкусВилл.')


def test_a_named_original_store_does_not_require_an_invented_source_sku(catalog):
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}}
    store = next(s for s in catalog.storefronts('msk_center') if s.startswith('vkusvill:'))
    item = {'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml', 'source_storefront_id': store}
    agent._set_request({'items': [item], 'replace_all': True}, state, 'Молоко ВкусВилл 1 л')
    found = agent._search({}, state, False)['results']['milk']
    assert found[store] and all(not rows for s, rows in found.items() if s != store)


def test_model_submitting_only_original_shop_does_not_skip_other_available_baskets(catalog):
    from dataclasses import replace
    store = next(s for s in catalog.storefronts('msk_center') if s.startswith('vkusvill:'))
    egg = next(p for p in catalog.by_zone['msk_center'] if 'яйц' in p.name.casefold() and p.package_unit == 'pcs')
    egg = replace(egg, sku='vv_eggs', storefront_id=store, service='vkusvill', price_rub=Decimal('300'))
    catalog.products[store, 'msk_center', egg.sku] = egg
    catalog.by_zone['msk_center'].append(egg)
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}}
    text = 'Молоко ВкусВилл 1 л, яйца ВкусВилл 10 шт. Бренды можно менять.'
    agent._set_request({'items': [{'id': 'milk', 'query': 'молоко вкусвилл', 'quantity': '1000', 'unit': 'ml'},
        {'id': 'eggs', 'query': 'яйца вкусвилл', 'quantity': '10', 'unit': 'pcs'}], 'replace_all': True}, state, text)
    agent._search({}, state, False)
    agent._calculate({'baskets': []}, state)
    baseline = deepcopy(state['baseline'])
    agent._confirm(state, 'user_confirmed')
    agent._search({}, state, True)
    # Actual failure: the model returned only the unchanged Vkusvill basket.
    result = agent._calculate({'baskets': [{'storefront_id': store, 'items': baseline['selections']}]}, state)
    agent._execute('calculate_nutrition', {}, state, '')
    comparison = agent._execute('compare_stores', {}, state, '')
    assert result['auto_completed']
    assert state['baseline']['basket'] == baseline['basket']
    assert comparison['best'] and Decimal(comparison['best']['saving']['rub']) > 0
    assert comparison['best']['service'] != 'vkusvill'


def test_quantity_in_model_search_query_is_not_a_fuzzy_product_name_filter(catalog):
    agent = SavingsAgent(catalog, None)
    base = {'zone_id': 'msk_center', 'constraints': {}, 'requirements': [
        {'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]}
    normal = agent._search({}, deepcopy(base), False)['results']
    redundant = agent._search({'queries': [{'requirement_id': 'milk', 'query': 'молоко 1 л'}]}, deepcopy(base), False)['results']
    assert redundant == normal


def test_model_added_fat_percentage_cannot_hide_a_cheaper_allowed_milk(catalog):
    from dataclasses import replace
    milk = next(p for p in catalog.by_zone['msk_center']
                if p.name == 'Молоко 1 л' and p.package_unit == 'ml')
    cheap = replace(milk, sku='cheap_25', name='Молоко 2,5% 1 л', price_rub=Decimal('1'))
    expensive = [replace(milk, sku=f'expensive_32_{i}', name=f'Молоко 3,2% 1 л марка {i}',
                         price_rub=Decimal('200')) for i in range(20)]
    for product in [cheap, *expensive]:
        catalog.products[product.storefront_id, 'msk_center', product.sku] = product
        catalog.by_zone['msk_center'].append(product)
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}, 'requirements': [
        {'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]}
    args = {'queries': [{'requirement_id': 'milk', 'query': 'молоко 3,2% 1 л'}]}
    rows = agent._search(args, state, False)['results']['milk'][milk.storefront_id]
    assert rows[0]['sku'] == cheap.sku
    # A percentage actually requested by the user remains mandatory.
    state['requirements'][0]['query'] = 'молоко 3,2%'
    rows = agent._search(args, state, False)['results']['milk'][milk.storefront_id]
    assert rows and all('3,2%' in row['name'] for row in rows)


CURD_YOGURT_QUERY = ('Сэкономь: творог ВкусВилл 5% 400 г, йогурт ВкусВилл натуральный без сахара 500 г. '
                     'Бренды можно менять, жирность творога сохранить. КБЖУ не ограничиваю.')


async def test_live_curd_yogurt_action_does_not_repeat_or_reject_explicit_source(savings_catalog):
    # Real failing Groq arguments: the fat-preservation clause was parsed as
    # a third food, so host source validation rejected the valid two items.
    args = {'constraints': {'exclude_brands': [], 'locked_ids': [], 'preserve_nutrition': True},
            'items': [{'id': 'item_0', 'quantity': '400', 'query': 'творог 5% 400 г',
                       'source_service': 'vkusvill', 'unit': 'g'},
                      {'id': 'item_1', 'quantity': '500', 'query': 'йогурт натуральный без сахара 500 г',
                       'source_service': 'vkusvill', 'unit': 'g'}], 'replace_all': True}
    llm = AsyncMock()
    llm.complete.return_value = {'tool_calls': [{'function': {
        'name': 'set_savings_request', 'arguments': json.dumps(args, ensure_ascii=False)}}]}
    agent = SavingsAgent(savings_catalog, llm)
    context = {'zone_id': 'msk_center'}
    result = await agent.run(CURD_YOGURT_QUERY, context)
    state = context['agent_state']
    assert len(state['requirements']) == 2
    assert all(r['source_service'] == 'vkusvill' for r in state['requirements'])
    assert 'preserve_nutrition' not in state['constraints']
    assert 'preserve_protein' not in state['constraints']
    assert result.status == 'need_clarification'
    assert result.structured['missing_products'][0]['id'] == 'item_1'
    assert 'stop_reason' not in result.structured
    assert [t['tool'] for t in result.structured['tool_trace']] == ['set_savings_request', 'search_products']
    llm.complete.assert_awaited_once()


def test_fat_preservation_clause_is_not_a_food_and_decimal_percent_is_kept():
    from foodai.services.savings_input import local_request
    query = CURD_YOGURT_QUERY.replace('5%', '5,5%')
    parsed, prompt, pending = local_request(query)
    assert not prompt and not pending and len(parsed) == 2
    assert '5,5%' in parsed[0]['query']
    assert [(r['quantity'], r['unit']) for r in parsed] == [('400', 'g'), ('500', 'g')]


def test_user_can_remove_inferred_nutrition_limits_without_removing_product_fat():
    from foodai.services.savings_input import trusted_constraints
    old = {'preserve_nutrition': True, 'preserve_protein': True,
           'nutrition_limits': {'fat': {'max': '20'}}, 'locked_ids': ['eggs']}
    constraints = trusted_constraints(CURD_YOGURT_QUERY, [], old)
    assert constraints['locked_ids'] == ['eggs']
    assert not {'preserve_nutrition', 'preserve_protein', 'nutrition_limits'} & constraints.keys()
    assert old['preserve_nutrition'] is True


@pytest.mark.parametrize(('query', 'name', 'expected'), [
    ('йогурт греческий 2%', 'Йогурт Чудо с клубникой и земляникой 2%', False),
    ('йогурт греческий 2%', 'Йогурт Teos Греческий 2%', True),
    ('йогурт натуральный', 'Йогурт с клубникой', False),
    ('йогурт натуральный', 'Йогурт натуральный 2%', True),
])
def test_explicit_yogurt_variety_is_enforced_even_without_model_required_terms(query, name, expected):
    from foodai.services.matching import matches_ingredient
    assert matches_ingredient(query, name) is expected


def test_plain_curd_cannot_be_replaced_with_fruit_curd_dessert(savings_catalog):
    req = {'id': 'curd', 'query': 'творог 5%', 'quantity': '400', 'unit': 'g'}
    source = savings_catalog.get_product_details('vkusvill_curd', 'vkusvill:msk_center', 'msk_center')
    dessert = dict(source, sku='fruit_curd', name='Творог 5% «Из Лавки» черника со сливками')
    assert admissibility(req, dessert, {}, source)
    assert not admissibility(req, source, {}, source)


def test_search_keeps_percent_signs_in_required_properties(savings_catalog):
    rows = savings_catalog.search_products('творог 5%', ['msk_center'],
        {'required_terms': ['5%', 'творог'], 'unit': 'g', 'quantity': '400'}, 15)
    assert rows and rows['vkusvill:msk_center']
    assert all('5%' in p['name'] for products in rows.values() for p in products)


@pytest.mark.parametrize(('term', 'name', 'expected'), [
    ('5%', 'Творог 5,0%', True), ('5.0%', 'Творог 5%', True),
    ('5%', 'Творог 15%', False), ('5%', 'Творог 5 г', False),
    ('2,5%', 'Йогурт 2.5%', True),
])
def test_required_percent_is_numeric_and_does_not_match_another_number(term, name, expected):
    from foodai.services.matching import matches_required_term
    assert matches_required_term(term, name) is expected
