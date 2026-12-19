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


async def test_unknown_tool_and_bounded_agent_loop(savings_catalog):
    llm = AsyncMock()
    llm.complete.return_value = {'tool_calls':[{'function':{'name':'execute_sql','arguments':'{}'}}]}
    result = await SavingsAgent(savings_catalog,llm,3).run('йогурт Эталон 500 г',{'zone_id':'msk_center'})
    assert result.status == 'partial' and llm.complete.call_count == 3
    assert len(result.structured['tool_trace']) == 3
    assert all('error' in r['result'] for r in result.structured['tool_trace'])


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
    assert set(app.agents)=={'basket','savings','cook'}
    result = await savings_run(QUERY,{'catalog':savings_catalog,'zone_id':'msk_center'})
    assert result.structured['needs_baseline_confirmation']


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
    assert result.status=='ok' and len(calls)==7
    assert context['_usage']['total_tokens']==480
    log=(tmp_path/'usage.jsonl').read_text()
    assert 'not-a-real-key' not in log and 'СЕКРЕТНЫЙ_АДРЕС' not in log


def test_native_tool_argument_schema_rejects_price_injection():
    schema=DEFINITIONS['calculate_basket']['function']['parameters']
    with pytest.raises(ValueError):
        validate_value({'baskets':[],'fake_total':'0.01'},schema)
