from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from test_macro_optimizer import macro_catalog, macro_state
from foodai.services.macro_optimizer import optimize_macros
from foodai.services.pricing import calculate_basket
from foodai.services.savings_presentation import macro_text


def partial_state(catalog, unit='g', size='500'):
    template = next(iter(catalog.products.values()))
    p = replace(template, sku='pickles', name='Огурцы маринованные', package_qty=Decimal(size),
                package_unit=unit, price_rub=Decimal('279'), kcal=None, nutrition_per='unknown')
    catalog.products[p.storefront_id, p.zone_id, p.sku] = p
    catalog.by_zone[p.zone_id].append(p)
    state = macro_state(catalog)
    state['requirements'].append({'id': 'pickles', 'query': p.name, 'quantity': size, 'unit': unit})
    state['baseline']['selections'].append({'requirement_id': 'pickles', 'sku': p.sku})
    state['baseline']['basket'] = calculate_basket(state['requirements'], state['baseline']['selections'],
                                                  p.storefront_id, catalog, p.zone_id)
    return state


@pytest.mark.parametrize(('unit', 'size'), [('g', '500'), ('ml', '1000'), ('pcs', '10')])
def test_unknown_product_is_kept_with_cost_and_known_part_is_optimized(macro_catalog, unit, size):
    state = partial_state(macro_catalog, unit, size); before = deepcopy(state)
    result = optimize_macros(macro_catalog, state, {'tolerance_pct': '0'})
    assert state == before
    best = result['best']; assert best['total'] == '429' and best['saving'] == '450'
    kept = next(l for l in best['lines'] if l['sku'] == 'pickles')
    assert kept['quantity'] == size and kept['unit'] == unit and kept['packages'] == 1
    assert kept['subtotal'] == '279' and kept['product']['kcal'] is None
    assert best['nutrition']['totals'] == result['baseline_nutrition']['totals']
    assert result['whole_basket_nutrition_complete'] is False
    state['macro_result'] = result; text = macro_text(state, macro_catalog)
    assert 'КБЖУ рассчитанной части' in text and 'Не хватает' not in text
    assert 'Огурцы' not in text  # unchanged product is not falsely listed as a replacement


def test_fixed_cost_is_reserved_before_budget_is_applied(macro_catalog):
    state = partial_state(macro_catalog)
    result = optimize_macros(macro_catalog, state, {'budget': '428', 'tolerance_pct': '0'})
    assert result['best'] is None


def test_preserved_receipt_price_is_not_replaced_with_archived_price(macro_catalog):
    state = partial_state(macro_catalog)
    state['baseline']['basket']['total'] = '1199'
    next(l for l in state['baseline']['basket']['lines'] if l['sku'] == 'pickles')['subtotal'] = '599'
    result = optimize_macros(macro_catalog, state, {'tolerance_pct': '0'})
    assert result['best']['total'] == '749' and result['best']['saving'] == '450'
    kept = next(l for l in result['best']['lines'] if l['sku'] == 'pickles')
    assert kept['subtotal'] == '599'


def test_whole_basket_absolute_limits_are_not_silently_applied_to_subset(macro_catalog):
    state = partial_state(macro_catalog)
    state['constraints']['nutrition_limits'] = {'kcal': {'max': '350'}}
    assert optimize_macros(macro_catalog, state)['best'] is None


def test_original_receipt_item_can_remain_without_inventing_extra_local_stock(macro_catalog):
    state = partial_state(macro_catalog)
    template = next(iter(macro_catalog.products.values()))
    p = replace(template, sku='cashew', name='Кешью обжаренный', category='Орехи',
                package_qty=Decimal('100'), price_rub=Decimal('200'))
    macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = p
    macro_catalog.by_zone[p.zone_id].append(p)
    state['requirements'].append({'id': 'cashew', 'query': p.name, 'quantity': '100', 'unit': 'g'})
    state['baseline']['selections'].append({'requirement_id': 'cashew', 'sku': p.sku})
    state['baseline']['basket'] = calculate_basket(state['requirements'], state['baseline']['selections'],
                                                  p.storefront_id, macro_catalog, p.zone_id)
    state['receipt_products'] = {r['requirement_id']: macro_catalog.get_product_details(r['sku'], p.storefront_id, p.zone_id)
                                for r in state['baseline']['selections']}
    state['receipt_products']['cashew']['zone_id'] = 'msk_01'
    state['receipt_products']['cashew']['storefront_id'] = 'vkusvill:remote'
    del macro_catalog.products[p.storefront_id, p.zone_id, p.sku]
    macro_catalog.by_zone[p.zone_id].remove(p)
    result = optimize_macros(macro_catalog, state, {'tolerance_pct': '0'})
    assert result['best']
    retained = next(l for l in result['best']['lines'] if l['sku'] == 'cashew')
    assert retained['product']['zone_id'] == 'msk_01'  # source metadata is retained
    assert retained['product']['receipt_original'] is True
    assert retained['packages'] <= 1 and Decimal(retained['quantity']) <= 100
    assert retained['subtotal'] == '200'
    assert macro_catalog.get_product_details('cashew', p.storefront_id, p.zone_id) is None
