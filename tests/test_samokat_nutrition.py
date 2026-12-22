from copy import deepcopy

import pytest

from foodai.import_catalog import convert
from foodai.services.macro_optimizer import verified_macros
from foodai.services.nutrition import calculate_nutrition


def source():
    return {'product_id': 'mignon', 'name': 'Стейк Филе-миньон', 'amount': '300 г',
        'price': '1699', 'kcal': '161', 'protein': '20', 'fat': '9', 'carbs': '0',
        'extra': {'source': 'samokat_web_api', 'raw_product': {'uuid': 'mignon',
            'attributes': {'kilocalories': '161', 'protein': '20', 'fats': '9', 'carbohydrates': '0'}}}}


def imported(raw, service='samokat'):
    return convert(raw, service, 'msk_04', '2026-11-24 22:00:00', 'ordinary')


def test_samokat_raw_attributes_are_100g_not_whole_pack():
    p = imported(source())
    assert verified_macros(p)
    assert p['nutrition_per'] == '100_g' and p['nutrition_source'] == 'product'
    result = calculate_nutrition([{'requirement_id': 'steak', 'quantity': '300', 'unit': 'g', 'product': p}])
    assert result['totals']['kcal'] == '483'
    assert result['totals']['protein'] == '60'


@pytest.mark.parametrize('bad', ['value', 'sku', 'source', 'invalid'])
def test_unsupported_or_conflicting_source_remains_unverified(bad):
    row = source()
    if bad == 'value': row['protein'] = '40'
    if bad == 'sku': row['extra']['raw_product']['uuid'] = 'another'
    if bad == 'source': row['extra']['source'] = 'unknown'
    if bad == 'invalid': row['extra']['raw_product']['attributes']['protein'] = 'NaN'
    assert not verified_macros(imported(row))


def test_missing_nutrient_is_not_zero_and_volume_is_not_mass():
    row = source(); row['carbs'] = ''
    p = imported(row)
    assert p['carbs'] is None and not verified_macros(p)
    row = source(); row['amount'] = '1 л'
    p = imported(row)
    assert p['nutrition_per'] == '100_g' and p['package_unit'] == 'ml'
    assert not verified_macros(p)


def test_samokat_convention_is_not_inferred_for_other_services():
    assert imported(source(), 'ozon_fresh')['nutrition_per'] == 'unknown'
