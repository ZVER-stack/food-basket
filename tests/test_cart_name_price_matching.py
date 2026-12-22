from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog
from test_screenshot_cart import extraction, review
from foodai.services.screenshot_cart import ScreenshotCart


def add(catalog, sku, name, price='289', size='80', zone='msk_center', service='vkusvill'):
    template = next(iter(catalog.products.values()))
    p = replace(template, sku=sku, name=name, price_rub=Decimal(price), package_qty=Decimal(size),
                zone_id=zone, service=service)
    catalog.products[p.storefront_id, p.zone_id, p.sku] = p
    catalog.by_zone[zone].append(p)


@pytest.mark.parametrize('query,name,size', [
    ('Говячий стейк «Рибай» Самокат, с ароматным...', 'Говяжий стейк «Рибай» Самокат, с ароматным маслом, охлаждённый', '200'),
    ('Кешью Самокат, обжаренный, со вкусом...', 'Обжаренный кешью Самокат, с чесноком, чили и листьями лайма', '80'),
    ('Стейк Чак ролл Микаторг Black Angus,...', 'Стейк Чак ролл Мираторг Black Angus, из мраморной говядины, охлаждённый', '280'),
])
async def test_visible_names_handle_ocr_errors_and_catalog_word_order(macro_catalog, query, name, size):
    add(macro_catalog, 'correct', name, size=size)
    flow = ScreenshotCart(macro_catalog, AsyncMock())
    payload = extraction(); payload['items'][0].update(name=query, sku=None, package_qty=size, uncertain=True)
    s, result = await review(flow, payload)
    row = s['screenshot_cart']['rows'][0]
    assert row['selected'] is not None and not flow.errors(s)
    assert flow.product(row['candidates'][row['selected']], s['zone_id'])['sku'] == 'correct'
    assert name in result.text


async def test_price_supports_small_ocr_error_without_overriding_product_type(macro_catalog):
    add(macro_catalog, 'cucumbers', 'Огурцы Самокат, пикули, маринованные, со специями', '279', '500')
    add(macro_catalog, 'noodles', 'Лапша быстрого приготовления', '279', '500')
    flow = ScreenshotCart(macro_catalog, AsyncMock()); payload = extraction()
    payload['items'][0].update(name='Огурцы Самокат, пикколи, маринованные...', sku=None,
        package_qty='500', unit_price='279', line_total='279', uncertain=True)
    payload['goods_total'] = None
    s, _ = await review(flow, payload); row = s['screenshot_cart']['rows'][0]
    assert flow.product(row['candidates'][row['selected']], s['zone_id'])['sku'] == 'cucumbers'


async def test_price_disambiguates_only_matching_names_and_package(macro_catalog):
    add(macro_catalog, 'garlic', 'Кешью, обжаренный, с чесноком', '289')
    add(macro_catalog, 'cheese', 'Кешью, обжаренный, с сыром', '250')
    add(macro_catalog, 'wrong_size', 'Кешью, обжаренный, с сыром', '289', '100')
    add(macro_catalog, 'unrelated', 'Лапша быстрого приготовления', '289')
    flow = ScreenshotCart(macro_catalog, AsyncMock()); payload = extraction()
    payload['items'][0].update(name='Кешью, обжаренный, со вкусом...', sku=None,
        package_qty='80', unit_price='289', line_total='289', uncertain=True)
    payload['goods_total'] = None
    s, _ = await review(flow, payload); row = s['screenshot_cart']['rows'][0]
    assert flow.product(row['candidates'][row['selected']], s['zone_id'])['sku'] == 'garlic'
    assert not flow.errors(s)


@pytest.mark.parametrize('price', ['289', '400'])
async def test_equal_or_outdated_prices_do_not_force_an_ambiguous_choice(macro_catalog, price):
    add(macro_catalog, 'garlic', 'Кешью, обжаренный, с чесноком', '289')
    add(macro_catalog, 'cheese', 'Кешью, обжаренный, с сыром', '289')
    flow = ScreenshotCart(macro_catalog, AsyncMock()); payload = extraction()
    payload['items'][0].update(name='Кешью, обжаренный...', sku=None,
        package_qty='80', unit_price=price, line_total=price, uncertain=True)
    payload['goods_total'] = None
    s, _ = await review(flow, payload)
    row = s['screenshot_cart']['rows'][0]
    assert row['selected'] is None
    assert len([e for e in flow.errors(s) if 'Строка 1' in e]) == 1


async def test_price_matching_counts_distinct_skus_not_zone_duplicates(macro_catalog):
    add(macro_catalog, 'garlic', 'Кешью, обжаренный, с чесноком', '289')
    add(macro_catalog, 'garlic', 'Кешью, обжаренный, с чесноком', '289', zone='msk_01')
    add(macro_catalog, 'cheese', 'Кешью, обжаренный, с сыром', '250')
    flow = ScreenshotCart(macro_catalog, AsyncMock()); payload = extraction()
    payload['items'][0].update(name='Кешью, обжаренный...', sku=None,
        package_qty='80', unit_price='289', line_total='289', uncertain=True)
    payload['goods_total'] = None
    s, _ = await review(flow, payload); row = s['screenshot_cart']['rows'][0]
    assert len(row['candidates']) == 2
    assert flow.product(row['candidates'][row['selected']], s['zone_id'])['sku'] == 'garlic'
