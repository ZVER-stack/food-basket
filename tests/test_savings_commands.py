from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from foodai.agents.savings import SavingsAgent
from foodai.services.savings_input import local_request, lock_targets, trusted_constraints
from foodai.services.savings_mock import SavingsMockLLM


QUERY = ('Молоко ВкусВилл 1 л, яйца ВкусВилл 10 шт, творог ВкусВилл 5% 400 г. '
         'Сэкономь, но яйца не заменяй. Молоко и творог можно заменить другими брендами. '
         'КБЖУ не ограничиваю.')


@pytest.mark.parametrize('instruction', [
    'Сэкономь, но яйца не заменяй.', 'Удешеви. Яйца не трогай.',
    'Сэкономь. Яйца нельзя заменять.', 'Не заменяй яйца.',
])
def test_commands_after_food_list_are_not_products(instruction):
    text = QUERY.replace('Сэкономь, но яйца не заменяй.', instruction)
    items, prompt, pending = local_request(text)
    assert not prompt and not pending
    assert [r['query'] for r in items] == ['молоко вкусвилл', 'яйца вкусвилл', 'творог вкусвилл 5%']
    assert [(r['quantity'], r['unit']) for r in items] == [('1000', 'ml'), ('10', 'pcs'), ('400', 'g')]
    constraints = trusted_constraints(text, items)
    assert constraints['locked_ids'] == [items[1]['id']]


def test_lock_uses_only_prohibition_clause_and_ignores_shared_brand():
    requirements = [
        {'id': 'milk', 'query': 'молоко Эталон', 'brand': 'Эталон'},
        {'id': 'eggs', 'query': 'яйца Эталон', 'brand': 'Эталон'},
        {'id': 'curd', 'query': 'творог Эталон', 'brand': 'Эталон'},
    ]
    text = 'Молоко Эталон 1 л, яйца Эталон 10 шт, творог Эталон 400 г. Яйца Эталон не заменяй.'
    assert [r['id'] for r in lock_targets(text, requirements)] == ['eggs']
    assert not lock_targets('Этот продукт не заменяй', requirements)


@pytest.mark.parametrize(('text', 'expected'), [
    ('Без бюджета, не меняй рис', 'rice'),
    ('Не меняй последний продукт. Бюджет 100 ₽', 'chicken'),
    ('Не меняй позицию 2', 'rice'),
])
def test_screenshot_lock_by_short_name_or_row(text, expected):
    requirements = [
        {'id': 'oats', 'query': 'Овсяные хлопья Самокат, 400 г'},
        {'id': 'rice', 'query': 'Рис басмати Самокат, 500 г'},
        {'id': 'chicken', 'query': 'Филе куриной грудки Самокат, 500 г'},
    ]
    assert [row['id'] for row in lock_targets(text, requirements)] == [expected]


@pytest.fixture
def three_product_catalog(catalog):
    store = next(s for s in catalog.storefronts('msk_center') if s.startswith('vkusvill:'))
    milk = next(p for p in catalog.by_zone['msk_center'] if p.storefront_id == store and p.name == 'Молоко 1 л')
    egg = next(p for p in catalog.by_zone['msk_center'] if 'яйц' in p.name.casefold() and p.package_unit == 'pcs')
    additions = [replace(egg, sku='vv_eggs', storefront_id=store, service='vkusvill', brand='ВкусВилл'),
                 replace(milk, sku='vv_curd', name='Творог ВкусВилл 5%', brand='ВкусВилл',
                         package_qty=Decimal('400'), package_unit='g', category='Творог', price_rub=Decimal('205'))]
    for product in additions:
        catalog.products[store, 'msk_center', product.sku] = product
        catalog.by_zone['msk_center'].append(product)
    return catalog


@pytest.mark.parametrize('old_draft', [False, True])
async def test_exact_request_recovers_old_draft_and_keeps_confirmed_eggs(three_product_catalog, old_draft):
    agent = SavingsAgent(three_product_catalog, SavingsMockLLM(three_product_catalog))
    context = {'zone_id': 'msk_center', 'agent_state': {}}
    if old_draft:
        parsed, _, _ = local_request(QUERY)
        context['agent_state'] = {'version': 1, 'zone_id': 'msk_center', 'constraints': {'locked_ids': ['item_0']},
            'requirements': parsed + [
                {'id': 'item_3', 'query': 'сэкономь', 'quantity': None, 'unit': None},
                {'id': 'item_4', 'query': 'но яйца не заменяй', 'quantity': None, 'unit': None}]}
    first = await agent.run(QUERY, context)
    assert first.structured.get('needs_baseline_confirmation'), first.text
    state = context['agent_state']
    assert len(state['requirements']) == 3
    egg_id = next(r['id'] for r in state['requirements'] if 'яйца' in r['query'])
    assert state['constraints']['locked_ids'] == [egg_id]
    assert all(r['source_service'] == 'vkusvill' for r in state['requirements'])
    source = deepcopy(state['baseline'])
    result = await agent.run('Подтвердить корзину', context)
    assert result.status == 'ok', result.text
    assert state['baseline']['basket'] == source['basket']
    source_egg = next(r['sku'] for r in source['selections'] if r['requirement_id'] == egg_id)
    for basket in result.structured['candidates']:
        if basket['eligible']:
            assert basket['storefront_id'] == source['basket']['storefront_id']
            assert any(line['sku'] == source_egg for line in basket['lines'])


def test_model_cannot_freeze_all_products_when_user_names_only_eggs(three_product_catalog):
    agent = SavingsAgent(three_product_catalog, None)
    items = [
        {'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml', 'brand_locked': True, 'brand': 'ВкусВилл'},
        {'id': 'eggs', 'query': 'яйца', 'quantity': '10', 'unit': 'pcs'},
        {'id': 'curd', 'query': 'творог 5%', 'quantity': '400', 'unit': 'g', 'brand_locked': True, 'brand': 'ВкусВилл'},
    ]
    state = {'zone_id': 'msk_center', 'constraints': {}}
    agent._set_request({'items': items, 'replace_all': True,
                        'constraints': {'locked_ids': ['milk', 'eggs', 'curd']}}, state, QUERY)
    assert state['constraints']['locked_ids'] == ['eggs']
    assert not state['requirements'][0]['brand_locked'] and not state['requirements'][2]['brand_locked']


async def test_post_confirmation_do_not_replace_is_resolved_without_losing_baseline(three_product_catalog):
    agent = SavingsAgent(three_product_catalog, SavingsMockLLM(three_product_catalog))
    context = {'zone_id': 'msk_center'}
    await agent.run(QUERY.replace('Сэкономь, но яйца не заменяй.', 'Сэкономь.'), context)
    await agent.run('Подтвердить корзину', context)
    baseline = deepcopy(context['agent_state']['baseline'])
    result = await agent.run('Яйца не заменяй', context)
    assert result.status == 'ok', result.text
    assert context['agent_state']['baseline'] == baseline
    assert context['agent_state']['constraints']['locked_ids'] == ['item_1']
