from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json

import pytest

from foodai.agents.macro_savings import MacroSavingsAgent
from foodai.models import Product
from foodai.services.catalog import Catalog
from foodai.services.macro_optimizer import optimize_macros, role, verified_macros
from foodai.services.savings_mock import SavingsMockLLM
from unittest.mock import patch
import subprocess


@pytest.fixture
def macro_catalog(tmp_path):
    products = [
        {'sku': 'beef', 'name': 'Стейк говяжий', 'package_qty': '300', 'price_rub': '600',
         'kcal': '170', 'protein': '20', 'fat': '10', 'carbs': '0', 'category': 'Мясо, птица'},
        {'sku': 'chicken', 'name': 'Филе куриной грудки', 'package_qty': '200', 'price_rub': '100',
         'kcal': '98', 'protein': '20', 'fat': '2', 'carbs': '0', 'category': 'Мясо, птица'},
        {'sku': 'oil', 'name': 'Масло сливочное', 'package_qty': '100', 'price_rub': '50',
         'kcal': '900', 'protein': '0', 'fat': '100', 'carbs': '0', 'category': 'Масло'},
    ]
    for p in products:
        p.update(service='vkusvill', storefront_id='vkusvill:test', zone_id='msk_center', brand='',
                 package_unit='g', available=True, captured_at='2026-12-01',
                 nutrition_per='100_g', nutrition_source='product')
    path = tmp_path / 'catalog.json'
    path.write_text(json.dumps({'demo': True, 'products': products, 'coverage': [
        {'zone_id': 'msk_center', 'storefront_id': 'vkusvill:test', 'service': 'vkusvill', 'status': 'demo'}]}), encoding='utf-8')
    return Catalog(path)


def macro_state(catalog):
    from foodai.services.pricing import calculate_basket
    requirements = [{'id': 'steak', 'query': 'стейк говяжий', 'quantity': '200', 'unit': 'g'}]
    choices = [{'requirement_id': 'steak', 'sku': 'beef'}]
    return {'version': 1, 'zone_id': 'msk_center', 'requirements': requirements, 'constraints': {},
            'baseline': {'basket': calculate_basket(requirements, choices, 'vkusvill:test', catalog, 'msk_center'),
                         'selections': choices}, 'confirmed': True}


def test_steak_is_replaced_with_chicken_and_fat_without_reducing_macros(macro_catalog):
    state = macro_state(macro_catalog)
    before = deepcopy(state)
    report = optimize_macros(macro_catalog, state, {'tolerance_pct': '0'})
    assert state == before
    assert report['status'] == 'ok'
    best = report['best']
    assert best['total'] == '150' and best['saving'] == '450'
    selected = {line['sku']: line for line in best['lines']}
    assert set(selected) == {'chicken', 'oil'}
    assert selected['chicken']['quantity'] == '200'
    assert selected['oil']['quantity'] == '16'
    assert selected['oil']['packages'] == 1 and selected['oil']['leftover'] == '84'
    assert best['nutrition']['totals'] == report['baseline_nutrition']['totals']
    # Oil costs its whole package, not its 16 consumed grams.
    assert selected['oil']['subtotal'] == '50'


def test_default_tolerance_has_both_sides_and_protein_cannot_drop(macro_catalog):
    result = optimize_macros(macro_catalog, macro_state(macro_catalog))
    best = result['best']
    for metric, bounds in result['bounds'].items():
        assert Decimal(bounds['min']) <= Decimal(best['nutrition']['totals'][metric]) <= Decimal(bounds['max'])
    assert result['bounds']['protein']['min'] == '40'
    assert result['bounds']['carbs'] == {'min': '0.00', 'max': '0.00'}


def test_unknown_nutrition_does_not_become_a_zero_or_an_estimate(macro_catalog):
    p = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    changed = replace(p, nutrition_per='unknown')
    macro_catalog.products['vkusvill:test', 'msk_center', 'beef'] = changed
    result = optimize_macros(macro_catalog, macro_state(macro_catalog))
    assert result['status'] == 'no_saving' and result['best'] is None
    assert result['unchanged_items'][0]['product']['nutrition_per'] == 'unknown'
    assert result['whole_basket_nutrition_complete'] is False


def test_no_cross_product_permission_and_locked_source_prevent_replacement(macro_catalog):
    state = macro_state(macro_catalog)
    assert optimize_macros(macro_catalog, state, {'cross_products': False})['best'] is None
    state['constraints']['locked_ids'] = ['steak']
    result = optimize_macros(macro_catalog, state)
    assert result['best'] is None
    basket = next(b for b in result['stores'] if b['status'] == 'verified')
    assert [(l['sku'], l['quantity']) for l in basket['lines']] == [('beef', '200')]


def test_impossible_budget_and_forbidden_brand_do_not_relax_constraints(macro_catalog):
    state = macro_state(macro_catalog)
    result = optimize_macros(macro_catalog, state, {'budget': '149', 'tolerance_pct': '0'})
    assert result['best'] is None
    assert all(r['status'] == 'infeasible' for r in result['stores'])
    state['constraints']['allergens'] = ['молоко']
    # No composition declarations exist in these cards, so no safe plan.
    assert optimize_macros(macro_catalog, state)['best'] is None


def test_cheaper_wrong_zone_or_unavailable_offer_cannot_enter_plan(macro_catalog):
    source = macro_catalog.products['vkusvill:test', 'msk_center', 'chicken']
    for p in (replace(source, sku='unavailable', price_rub=Decimal('1'), available=False),
              replace(source, sku='elsewhere', price_rub=Decimal('1'), zone_id='msk_01')):
        macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = p
        macro_catalog.by_zone[p.zone_id].append(p)
    result = optimize_macros(macro_catalog, macro_state(macro_catalog), {'tolerance_pct': '0'})
    assert result['best']['total'] == '150'


@pytest.mark.parametrize(('product', 'expected'), [
    ({'name': 'Филе куриное жареное с рисом', 'category': 'Готовая еда'}, None),
    ({'name': 'Стейк со вкусом говядины', 'category': 'Снеки'}, None),
    ({'name': 'Масло для волос', 'category': 'Косметика'}, None),
    ({'name': 'Говядина томленая', 'category': 'Мясо, птица'}, None),
    ({'name': 'Колбаски из индейки', 'category': 'Мясо, птица'}, None),
    ({'name': 'Икра трески', 'category': 'Рыба, икра и морепродукты'}, None),
    ({'name': 'Тунец филе', 'category': 'Рыбные консервы'}, None),
    ({'name': 'Филе куриной грудки', 'category': 'Мясо, птица'}, 'raw_protein'),
    ({'name': 'Стейк Чак ролл Мираторг Black Angus, из мраморной говядины, охлаждённый, 280 г',
      'category': 'ЗОЖ и веганство > Для баланса в рационе'}, 'raw_protein'),
    ({'name': 'Филе куриной грудки, охлаждённое', 'category': 'ЗОЖ и веганство'}, 'raw_protein'),
    ({'name': 'Стейк из свинины, в маринаде, охлаждённый', 'category': 'ЗОЖ и веганство'}, None),
    ({'name': 'Филе куриное в панировке, замороженное', 'category': 'ЗОЖ и веганство'}, None),
    ({'name': 'Стейк со вкусом говядины, охлаждённый', 'category': 'ЗОЖ и веганство'}, None),
    ({'name': 'Свиной гуляш Слово Мясника, охлаждённый, 400 г', 'category': 'ЗОЖ и веганство'}, 'raw_protein'),
    ({'name': 'Говяжьи рёбрышки Мясо есть!, халяль, охлаждённые, 400 г', 'category': 'Мясо и рыба'}, 'raw_protein'),
    ({'name': 'Свиной гуляш тушёный', 'category': 'Мясо и рыба'}, None),
    ({'name': 'Говяжьи рёбрышки маринованные', 'category': 'Мясо и рыба'}, None),
])
def test_food_roles_do_not_treat_prepared_food_or_cosmetics_as_raw_meat(product, expected):
    assert role(product) == expected


def test_promotional_raw_steak_can_be_replaced_with_raw_chicken_and_oil(macro_catalog):
    for sku,name in (
            ('beef','Стейк Чак ролл, из мраморной говядины, охлаждённый'),
            ('chicken','Филе куриной грудки, охлаждённое')):
        old=macro_catalog.products['vkusvill:test','msk_center',sku]
        updated=replace(old,name=name,category='ЗОЖ и веганство > Для баланса в рационе')
        macro_catalog.products[old.storefront_id,old.zone_id,sku]=updated
        macro_catalog.by_zone[old.zone_id]=[updated if p.sku==sku else p for p in macro_catalog.by_zone[old.zone_id]]
    template=macro_catalog.products['vkusvill:test','msk_center','beef']
    prepared=replace(template,sku='marinated',name='Стейк из свинины, в маринаде, охлаждённый',price_rub=Decimal('1'))
    macro_catalog.products[prepared.storefront_id,prepared.zone_id,prepared.sku]=prepared
    macro_catalog.by_zone[prepared.zone_id].append(prepared)
    state=macro_state(macro_catalog)
    state['requirements'][0]['query']=template.name
    result=optimize_macros(macro_catalog,state,{'tolerance_pct':'0'})
    assert result['status']=='ok'
    assert {l['sku'] for l in result['best']['lines']}=={'chicken','oil'}
    assert result['best']['total']=='150'
    assert result['best']['nutrition']['totals']==result['baseline_nutrition']['totals']


async def test_new_agent_confirms_conditions_then_optimizes_without_more_llm_calls(macro_catalog):
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    context = {'zone_id': 'msk_center'}
    first = await agent.run('Стейк говяжий 200 г. Допуск 0%.', context)
    assert not first.structured.get('needs_baseline_confirmation'), first.text
    assert first.structured['optimization_options']['tolerance_pct'] == '5'
    assert 'Экономия:' in first.text and first.structured['best']['total'] == '150'
    class NoMoreLLM:
        async def complete(self, *args):
            raise AssertionError('Optimization must not call an LLM')
    agent.llm = NoMoreLLM()
    result = await agent.run('Сколько сэкономлю?', context)
    assert result.status == 'ok' and result.structured['best']['total'] == '150'
    assert 'порция' in result.text
    assert all(Decimal(b['min'])<=Decimal(result.structured['best']['nutrition']['totals'][m])<=Decimal(b['max'])
               for m,b in result.structured['bounds'].items())
    assert not any('Допуск' in button for button in result.buttons)
    assert 'остаток' not in result.text.lower() and 'Артикул' not in result.text
    from unittest.mock import patch
    with patch('foodai.agents.macro_savings.optimize_macros', side_effect=AssertionError('Already calculated')):
        repeated = await agent.run('Сколько сэкономлю?', context)
    assert repeated.text == result.text and repeated.structured == result.structured
    result = await agent.run('Допуск 5%', context)
    assert result.structured['options']['tolerance_pct'] == '5'
    result = await agent.run('Стейк не заменяй', context)
    assert result.structured['best'] is None


async def test_legacy_state_is_migrated_without_optimizing_an_unconfirmed_new_mode(macro_catalog):
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    context = {'zone_id': 'msk_center', 'agent_state': macro_state(macro_catalog)}
    result = await agent.run('Стейк говяжий 200 г', context)
    assert not result.structured.get('needs_baseline_confirmation')
    assert context['agent_state']['engine'] == 'macro_v1'
    assert context['agent_state']['confirmed']


async def test_text_savings_keeps_previous_items_when_another_is_added(macro_catalog):
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    context = {'zone_id': 'msk_center'}
    first = await agent.run('Стейк говяжий 200 г', context)
    assert first.structured['best']
    result = await agent.run('Добавь 200 г филе куриной грудки', context)
    state = context['agent_state']
    assert len(state['requirements']) == 2
    assert {row['sku'] for row in state['baseline']['selections']} == {'beef', 'chicken'}
    assert not result.structured.get('needs_baseline_confirmation')


def test_native_solver_timeout_is_bounded_and_is_not_reported_as_infeasibility(macro_catalog):
    with patch('foodai.services.macro_optimizer.subprocess.run',
               side_effect=subprocess.TimeoutExpired('cbc', 15)) as child:
        result = optimize_macros(macro_catalog, macro_state(macro_catalog))
    assert result['status'] == 'calculation_failed'
    assert result['best'] is None
    assert result['stores'][0]['status'] == 'not_solved'
    assert child.call_args.kwargs['timeout'] == 15


async def test_generic_source_prefers_verifiable_cards_but_exact_unknown_sku_is_not_invented(macro_catalog):
    beef = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    unknown = replace(beef, sku='unknown', price_rub=Decimal('10'), nutrition_per='unknown')
    macro_catalog.products[unknown.storefront_id, unknown.zone_id, unknown.sku] = unknown
    macro_catalog.by_zone[unknown.zone_id].append(unknown)
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    context = {'zone_id': 'msk_center'}
    result = await agent.run('Стейк говяжий 200 г', context)
    assert result.structured['baseline']['selections'][0]['sku'] == 'beef'
    assert result.structured['baseline']['basket']['total'] == '600'
    assert agent._original_candidates([macro_catalog.get_product_details('unknown', 'vkusvill:test', 'msk_center')])[0]['sku'] == 'unknown'


async def test_aiogram_menu_confirmation_and_macro_result_use_the_new_agent(macro_catalog, tmp_path):
    from datetime import datetime, timezone
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.base import BaseSession
    from aiogram.types import Update
    from foodai.application import Application, MODES
    from foodai.handlers.bot import make_router
    from foodai.services.address import AddressService
    from foodai.storage import Storage
    class Capture(BaseSession):
        def __init__(self):
            super().__init__()
            self.sent = []
        async def close(self):
            pass
        async def make_request(self, bot, method, timeout=None):
            self.sent.append(method)
            return True
        async def stream_content(self, *args, **kwargs):
            if False:
                yield b''
    storage = Storage(tmp_path / 'sessions.sqlite')
    storage.save(5, {'mode': 'MAIN_MENU', 'zone_id': 'msk_center'})
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    app = Application(storage, AddressService(macro_catalog), {'savings': agent})
    capture = Capture()
    bot = Bot('123456789:' + 'A' * 35, session=capture)
    dp = Dispatcher()
    dp.include_router(make_router(app))
    for i, text in enumerate([MODES['savings'], 'Стейк говяжий 200 г. Допуск 0%.'], 1):
        await dp.feed_update(bot, Update.model_validate({'update_id': i, 'message': {
            'message_id': i, 'date': int(datetime.now(timezone.utc).timestamp()),
            'chat': {'id': 5, 'type': 'private'},
            'from': {'id': 5, 'is_bot': False, 'first_name': 'Test'}, 'text': text}}))
    assert storage.get(5)['last_result']['best']['total'] == '150'
    assert any('Экономия: 450 ₽' in m.text for m in capture.sent)
    assert storage.get(5)['agent_states']['savings']['engine'] == 'macro_v1'
    assert not storage.get(6).get('agent_states')
    await bot.session.close()
