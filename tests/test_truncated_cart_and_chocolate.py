from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog, macro_state
from test_screenshot_cart import extraction, review
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.cart_identity import identity_match
from foodai.services.macro_optimizer import optimize_macros
from foodai.services.price_alternatives import optimize_price
from foodai.services.pricing import calculate_basket
from foodai.services.savings_presentation import macro_text, price_text


def add(catalog, p):
    catalog.products[p.storefront_id, p.zone_id, p.sku] = p
    catalog.by_zone[p.zone_id].append(p)


@pytest.mark.parametrize('name,prefix,size', [
    ('Молочный шоколад Milka, с двухслойной начинкой, манго', 'Молочный шоколад Milka, с двухслойной…', '80'),
    ('Шоколадное яйцо Kinder Surprise, Собери коллекцию новогодних игрушек', 'Шоколадное яйцо Kinder Surprise, Собери...', '20'),
])
async def test_unique_truncated_name_is_filled_without_extra_question(macro_catalog, name, prefix, size):
    template = next(iter(macro_catalog.products.values()))
    add(macro_catalog, replace(template, sku='choc', name=name, package_qty=Decimal(size)))
    flow = ScreenshotCart(macro_catalog, AsyncMock())
    payload = extraction(); payload['items'][0].update(name=prefix, sku=None, package_qty=size, uncertain=True)
    s, result = await review(flow, payload)
    row = s['screenshot_cart']['rows'][0]
    assert row['selected'] == 0 and not row['uncertain']
    assert name in result.text and not flow.errors(s)
    assert not any(':clarify:' in a['data'] or a['data'].endswith(':ok') for a in result.structured['screen_actions'])
    assert payload['items'][0]['name'] == prefix


async def test_truncated_name_with_two_distinct_cards_still_requires_choice(macro_catalog):
    template = next(iter(macro_catalog.products.values()))
    for taste in ('манго', 'малина'):
        add(macro_catalog, replace(template, sku=taste, name='Молочный шоколад Milka, с двухслойной начинкой, ' + taste))
    flow = ScreenshotCart(macro_catalog, AsyncMock()); payload = extraction()
    payload['items'][0].update(name='Молочный шоколад Milka, с двухслойной...', sku=None, uncertain=True)
    s, _ = await review(flow, payload)
    assert s['screenshot_cart']['rows'][0]['selected'] is None
    assert flow.errors(s)


def test_egg_grade_is_preserved_in_identification():
    q = 'Куриное яйцо Лето, СО, коричневое'
    assert not identity_match(q, {'name': 'Куриное яйцо Лето, С1, коричневое, 10 шт.'})
    assert identity_match(q, {'name': 'Куриное яйцо Лето, C0, коричневое, 10 шт.'})


def chocolate_state(catalog):
    state = macro_state(catalog)
    template = next(iter(catalog.products.values()))
    for sku, name, size, price in (
        ('milka', 'Молочный шоколад Milka, манго', '80', '338'),
        ('kinder', 'Шоколадное яйцо Kinder Surprise', '20', '266'),
        ('noodles', 'Лапша Kool, со вкусом соленого яйца', '90', '1'),
        ('other_choc', 'Молочный шоколад Другой', '80', '1'),
    ):
        add(catalog, replace(template, sku=sku, name=name, package_qty=Decimal(size), price_rub=Decimal(price),
            category='ЗОЖ и веганство > Для баланса в рационе'))
    for sku, size in (('milka', '80'), ('kinder', '20')):
        state['requirements'].append({'id': sku, 'query': catalog.products['vkusvill:test', 'msk_center', sku].name,
                                      'quantity': size, 'unit': 'g'})
        state['baseline']['selections'].append({'requirement_id': sku, 'sku': sku})
    state['baseline']['basket'] = calculate_basket(state['requirements'], state['baseline']['selections'],
                                                  'vkusvill:test', catalog, state['zone_id'])
    state['receipt_scope'] = {'storefront_id': 'vkusvill:test', 'service': 'vkusvill'}
    return state


def test_chocolate_and_egg_cannot_be_replaced_in_price_mode(macro_catalog):
    state = chocolate_state(macro_catalog); before = deepcopy(state)
    result = optimize_price(macro_catalog, state, {})
    assert state == before
    chosen = {l['sku']: l for l in result['basket']['lines']}
    assert chosen['milka']['required_qty'] == '80' and chosen['kinder']['required_qty'] == '20'
    assert 'noodles' not in chosen and 'other_choc' not in chosen


def test_chocolate_quantity_and_identity_are_fixed_in_macro_mode(macro_catalog):
    state = chocolate_state(macro_catalog); before = deepcopy(state)
    result = optimize_macros(macro_catalog, state, {'tolerance_pct': '20'})
    assert state == before and result['best']
    chosen = {l['sku']: l for l in result['best']['lines']}
    assert chosen['milka']['quantity'] == '80' and chosen['kinder']['quantity'] == '20'
    assert 'noodles' not in chosen and 'other_choc' not in chosen
    state['macro_result'] = result
    text = macro_text(state, macro_catalog)
    assert 'Предварительно' not in text and 'без доставки' not in text and '2026' not in text


def test_unavailable_chocolate_is_not_replaced_or_dropped(macro_catalog):
    state = chocolate_state(macro_catalog)
    p = macro_catalog.products['vkusvill:test', 'msk_center', 'kinder']
    updated = replace(p, available=False)
    macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = updated
    macro_catalog.by_zone[p.zone_id] = [updated if q.sku == p.sku else q for q in macro_catalog.by_zone[p.zone_id]]
    price = optimize_price(macro_catalog, state, {})
    assert price['best'] is None and price['basket']['complete']
    assert any(line['sku'] == 'kinder' for line in price['basket']['lines'])
    macros = optimize_macros(macro_catalog, state)
    assert macros['best'] is None


async def test_lower_total_without_discount_is_not_silently_trusted(macro_catalog):
    flow = ScreenshotCart(macro_catalog, AsyncMock())
    s, result = await review(flow, extraction(goods_total='900'))
    assert flow.errors(s) and not isinstance(flow.commit(s), str)
    flow.handle_text(s, 'Итого товаров 900')
    assert not flow.errors(s)
