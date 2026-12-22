from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.cart_vision import validate_extraction
from foodai.services.pricing import calculate_basket
from foodai.models import number
from foodai.services.macro_optimizer import optimize_macros
from foodai.services.savings_presentation import macro_text


def products(catalog):
    template = next(iter(catalog.products.values()))
    for sku, name, size, price, unit, basis in (
        ('488', 'Филе грудки цыпленка-бройлера', '1000', '676', 'g', 'kg'),
        ('1067', 'Филе бедра индейки', '1000', '912', 'g', 'kg'),
        ('ground', 'Фарш из филе грудки цыпленка-бройлера', '1000', '695', 'g', 'kg'),
        ('slices', 'Слайсы из филе грудки цыпленка-бройлера', '1000', '695', 'g', 'kg'),
        ('steak', 'Стейк из филе грудки цыпленка-бройлера', '1000', '695', 'g', 'kg'),
        ('cut', 'Филе бедра индейки По-домашнему, нарезка', '1000', '912', 'g', 'kg'),
        ('herring', 'Сельдь малосоленая филе, 200 г', '200', '185', 'g', 'package'),
        ('milk', 'Молоко 3,2% в бутылке, 900 мл', '900', '106', 'ml', 'package'),
        ('cream', 'Сметана 20%, 350 г', '350', '158', 'g', 'package'),
        ('small_cream', 'Сметана 20%, 200 г', '200', '96', 'g', 'package'),
    ):
        p = replace(template, sku=sku, name=name, package_qty=Decimal(size), price_rub=Decimal(price),
                    package_unit=unit, price_basis=basis)
        catalog.products[p.storefront_id, p.zone_id, p.sku] = p
        catalog.by_zone[p.zone_id].append(p)


def photo():
    return {'complete': True, 'goods_total': None, 'items': [
        {'name': 'Филе грудки цыпленка-бройлера', 'price_basis': 'kg', 'weight_qty': '0.7', 'weight_unit': 'kg',
         'packs': None, 'unit_price': '695', 'line_total': '486.50', 'uncertain': False},
        {'name': 'Филе бедра индейки', 'price_basis': 'kg', 'weight_qty': '0.88', 'weight_unit': 'kg',
         'packs': None, 'unit_price': '912', 'line_total': '802.56', 'uncertain': False},
        {'name': 'Сельдь малосоленая филе', 'package_qty': '200', 'package_unit': 'g', 'packs': '1',
         'unit_price': '185', 'line_total': '185', 'uncertain': False},
        {'name': 'Молоко 3,2% в бутылке', 'package_qty': '900', 'package_unit': 'ml', 'packs': '1',
         'unit_price': '106', 'line_total': '106', 'uncertain': False},
        {'name': 'Сметана 20%', 'package_qty': '350', 'package_unit': 'g', 'packs': '1',
         'unit_price': '158', 'line_total': '158', 'uncertain': False},
    ]}


async def test_actual_weight_is_not_fractional_package_and_plain_fillet_is_not_mince(macro_catalog):
    products(macro_catalog); vision = AsyncMock(); vision.extract.return_value = photo()
    flow = ScreenshotCart(macro_catalog, vision)
    state = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    result = await flow.receive(state, b'photo')
    assert not flow.errors(state), result.text
    assert '700 г' in result.text and '880 г' in result.text and '0.7 уп' not in result.text
    assert all(r['selected'] is not None for r in state['screenshot_cart']['rows'])
    flow.commit(state)
    a = state['agent_states']['savings']
    assert [r['source_sku'] for r in a['requirements']] == ['488', '1067', 'herring', 'milk', 'cream']
    assert [number(r['quantity']) for r in a['requirements'][:2]] == [700, 880]
    assert number(a['baseline']['basket']['total']) == Decimal('1738.06')
    assert number(a['baseline']['basket']['lines'][0]['package_price']) == 695


def test_weighted_checkout_does_not_round_to_whole_kilograms(macro_catalog):
    products(macro_catalog)
    result = calculate_basket([{'id': 'chicken', 'query': 'Филе грудки цыпленка-бройлера', 'quantity': '700', 'unit': 'g'}],
                              [{'requirement_id': 'chicken', 'sku': '488'}], 'vkusvill:test', macro_catalog, 'msk_center')
    assert result['complete'] and Decimal(result['total']) == Decimal('473.2')
    assert Decimal(result['lines'][0]['packages']) == Decimal('0.7')
    assert Decimal(result['lines'][0]['purchased_qty']) == 700


def test_weight_metadata_survives_double_validation_without_guessing_stock_or_count():
    p = photo(); p['items'][0]['stock_qty'] = '3.45'
    first = validate_extraction(p); second = validate_extraction(first)
    assert second['items'][0]['weight_g'] == '700.0'
    assert second['items'][0]['packs'] is None
    assert second['items'][0]['unit_price'] == '695'


async def test_weighted_receipt_is_preserved_while_remaining_products_can_be_optimized(macro_catalog):
    products(macro_catalog)
    original = macro_catalog.products['vkusvill:test', 'msk_center', 'cream']
    cheap = replace(original, sku='cheap_cream', name='Сметана 20% эконом', price_rub=Decimal('100'))
    macro_catalog.products[cheap.storefront_id, cheap.zone_id, cheap.sku] = cheap
    macro_catalog.by_zone[cheap.zone_id].append(cheap)
    vision = AsyncMock(); vision.extract.return_value = photo(); flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(s, b'photo'); flow.commit(s)
    a = s['agent_states']['savings']; result = optimize_macros(macro_catalog, a)
    assert result['best']
    kept = {l['sku']: l for l in result['best']['lines']}
    assert number(kept['488']['quantity']) == 700 and number(kept['1067']['quantity']) == 880
    assert number(kept['488']['subtotal']) == Decimal('486.50')
    assert number(kept['1067']['subtotal']) == Decimal('802.56')
    assert result['best']['total'] == '1680.06'
    a['macro_result'] = result
    assert '0.7 уп' not in macro_text(a, macro_catalog)


async def test_weight_edit_uses_per_kg_price_instead_of_pack_count(macro_catalog):
    products(macro_catalog); vision = AsyncMock(); vision.extract.return_value = photo()
    flow = ScreenshotCart(macro_catalog, vision)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'vkusvill', 'phase': 'photo'}}
    await flow.receive(s, b'photo')
    text = flow.handle_text(s, 'Вес 1 800 г').text
    assert not flow.errors(s) and '800 г; 556 ₽' in text


def test_weighted_checkout_rounds_kopecks_and_prices_only_the_purchased_weight(macro_catalog):
    products(macro_catalog)
    p = macro_catalog.products['vkusvill:test', 'msk_center', '488']
    updated = replace(p, price_rub=Decimal('695'))
    macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = updated
    req = [{'id': 'chicken', 'query': p.name, 'quantity': '701', 'unit': 'g'}]
    chosen = [{'requirement_id': 'chicken', 'sku': p.sku}]
    result = calculate_basket(req, chosen, p.storefront_id, macro_catalog, p.zone_id)
    assert result['total'] == '487.20'
    result = calculate_basket(req, chosen, p.storefront_id, macro_catalog, p.zone_id,
                              pantry={p.sku: {'quantity': '500', 'unit': 'g'}})
    assert result['total'] == '139.70' and number(result['lines'][0]['purchased_qty']) == 201
