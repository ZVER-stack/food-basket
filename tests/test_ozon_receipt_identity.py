from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.macro_optimizer import optimize_macros
from foodai.services.price_alternatives import optimize_price
from foodai.services.cart_vision import validate_vision_result


def add(catalog, sku, name, size, price):
    template = next(iter(catalog.products.values()))
    p = replace(template, sku=sku, name=name, package_qty=Decimal(size), price_rub=Decimal(price))
    catalog.products[p.storefront_id, p.zone_id, p.sku] = p
    catalog.by_zone[p.zone_id].append(p)


def item(name, size, price, uncertain=False):
    return {'name': name, 'sku': None, 'package_qty': size, 'package_unit': 'g',
            'packs': '1', 'unit_price': price, 'line_total': price, 'uncertain': uncertain}


async def test_receipt_only_known_food_can_be_replaced_by_a_cheaper_real_card(macro_catalog):
    add(macro_catalog, 'cheap_curd', 'Творог 5% Бюджет', '100', '30')
    vision = AsyncMock()
    vision.extract.return_value = {'complete': True, 'items': [item('Творог 5% Неизвестная марка', '100', '100')]}
    flow = ScreenshotCart(macro_catalog, vision)
    state = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(state, b'photo')
    flow.handle_text(state, 'Итого 100')
    assert not flow.errors(state)
    flow.commit(state)
    source = state['agent_states']['savings']
    assert source['receipt_products']['photo_0']['receipt_only']
    result = optimize_price(macro_catalog, source, {})
    assert result['best']['total'] == '30' and result['saving'] == '70'
    assert result['nutrition_verified'] is False


async def test_flavour_is_not_overridden_by_same_price_and_ocr_brand_typo(macro_catalog):
    add(macro_catalog, 'peach85', 'Питьевой йогурт АктиБио с персиком и малиной без добавления сахара без лактозы, 1,5%, 260 г', '260', '85')
    add(macro_catalog, 'berry85', 'Питьевой йогурт АктиБио с клубникой и черникой без добавления сахара без лактозы, 1,5%, 260 г', '260', '85')
    add(macro_catalog, 'peach64', 'Питьевой йогурт АктиБио с персиком и малиной без добавления сахара без лактозы, 1,5%, 260 г', '260', '64')
    vision = AsyncMock(); vision.extract.return_value = {'complete': True, 'items': [
        item('Питьевой йогурт АккиБио с персиком и малиной без добавления сахара без лактозы, 1,5%', '260', '85')]}
    flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(s, b'photo'); row = s['screenshot_cart']['rows'][0]
    assert row['candidates'][row['selected']]['sku'] == 'peach85'
    assert not flow.errors(s)


async def test_missing_catalog_item_is_receipt_evidence_not_a_fabricated_store_sku(macro_catalog):
    vision = AsyncMock(); vision.extract.return_value = {'complete': True, 'items': [
        item('Напиток высокобелковый Пина Колада, молочный, обезжиренный, безлактозный', '250', '139')]}
    flow = ScreenshotCart(macro_catalog, vision)
    before = len(macro_catalog.products)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    result = await flow.receive(s, b'photo')
    assert not flow.errors(s) and 'Нужно уточнить' not in result.text
    flow.commit(s); a = s['agent_states']['savings']; product = a['receipt_products']['photo_0']
    assert product['receipt_only'] is True and product['nutrition_source'] == 'unknown'
    assert product['available'] is None and product['captured_at'] == ''
    assert 'source_sku' not in a['requirements'][0]
    assert len(macro_catalog.products) == before
    assert macro_catalog.get_product_details(product['sku'], product['storefront_id'], product['zone_id']) is None
    price = optimize_price(macro_catalog, a, {})
    assert price['basket']['complete'] and price['basket']['total'] == '139'
    assert price['best'] is None
    macros = optimize_macros(macro_catalog, a)
    assert macros['best'] is None and macros['unchanged_items'][0]['quantity'] == '250'


@pytest.mark.parametrize('bad', ['truncated', 'uncertain', 'quantity', 'package'])
async def test_receipt_fallback_does_not_invent_unreadable_values(macro_catalog, bad):
    row = item('Напиток высокобелковый Пина Колада', '250', '139')
    if bad == 'truncated': row['name'] += '...'
    if bad == 'uncertain': row['uncertain'] = True
    if bad == 'quantity': row['packs'] = None
    if bad == 'package': row['package_qty'] = None
    vision = AsyncMock(); vision.extract.return_value = {'complete': True, 'items': [row]}
    flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(s, b'photo')
    assert flow.errors(s) and not isinstance(flow.commit(s), str)


async def test_unmatched_receipt_item_does_not_block_known_product_savings(macro_catalog):
    add(macro_catalog, 'original_curd', 'Творог 5%', '180', '85')
    add(macro_catalog, 'budget_curd', 'Творог 5% Бюджет', '180', '50')
    vision = AsyncMock(); vision.extract.return_value = {'complete': True, 'items': [
        item('Напиток высокобелковый Пина Колада', '250', '139'), item('Творог 5%', '180', '85')]}
    flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(s, b'photo'); flow.commit(s); a = s['agent_states']['savings']; before = deepcopy(a)
    result = optimize_price(macro_catalog, a, {})
    assert a == before
    assert result['best']['total'] == '189' and result['saving'] == '35'
    assert len(result['best']['lines']) == 2
    kept = next(l for l in result['best']['lines'] if l['sku'].startswith('receipt_only:'))
    assert kept['subtotal'] == '139' and kept['required_qty'] == '250'


async def test_exact_name_handles_own_brand_and_inline_size_without_changing_drink_base(macro_catalog):
    template = next(iter(macro_catalog.products.values()))
    for sku, name in (
        ('almond', 'Растительный напиток миндальный, без сахара, 1 л, Ozon fresh'),
        ('banana', 'Растительный напиток банановый, без сахара, 1 л, Ozon fresh'),
        ('planto', 'Растительный напиток миндальный, без сахара 1,2% 1 л, Planto Barista'),
    ):
        p = replace(template, sku=sku, name=name, service='ozon_fresh', storefront_id='ozon_fresh:test',
                    package_qty=Decimal('1000'), package_unit='ml', price_rub=Decimal('169'))
        macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = p
        macro_catalog.by_zone[p.zone_id].append(p)
    macro_catalog.manifest['msk_center', 'ozon_fresh:test'] = {'service': 'ozon_fresh', 'status': 'demo'}
    row = item('Растительный напиток миндальный, без сахара, 1 л, Ozon fresh', '1000', '169')
    row['package_unit'] = 'ml'
    vision = AsyncMock(); vision.extract.return_value = {'complete': True, 'items': [row]}
    flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'ozon_fresh', 'phase': 'photo'}}
    await flow.receive(s, b'photo'); found = s['screenshot_cart']['rows'][0]
    assert found['candidates'][found['selected']]['sku'] == 'almond'
    assert all(c['sku'] != 'banana' for c in found['candidates'])


@pytest.mark.parametrize(('discount', 'evidence', 'total'), [
    (False, None, None), (False, 'Итого 761 ₽', None),
    (True, None, None), (True, 'Итого 500 ₽', None),
    (True, 'Итого товаров: 761 ₽', '761'),
])
def test_vision_cannot_invent_a_total_without_an_observed_discount(discount, evidence, total):
    result = validate_vision_result({'complete': True, 'goods_total': '761',
        'goods_total_text': evidence, 'unallocated_discount': discount,
        'items': [item('Творог 5%', '180', '85')]})
    assert result['goods_total'] == total
    assert 'goods_total_text' not in result
