from dataclasses import replace
from decimal import Decimal

import pytest

from test_macro_optimizer import macro_catalog
from foodai.services.screenshot_cart import ScreenshotCart


SERVICES = ('samokat', 'ozon_fresh', 'vkusvill', 'lavka_small', 'lavka_big')


@pytest.mark.parametrize('service', SERVICES)
def test_complete_flavour_combination_with_ocr_typo_rejects_extra_fruit(macro_catalog,service):
    offer(macro_catalog,service,'wanted','Йогурт питьевой АктиБио с клубникой и земляникой, 180 г')
    offer(macro_catalog,service,'wrong','Йогурт питьевой АктиБио с дыней, клубникой и земляникой, 180 г')
    row=recognize(macro_catalog,service,'Йогрт питьевой АктиБио с клубникой и земляникой, 180 г')
    assert row['candidates'][row['selected']]['sku']=='wanted'
    assert [c['sku'] for c in row['candidates']]==['wanted']


@pytest.mark.parametrize('service', SERVICES)
def test_hidden_second_flavour_is_not_guessed(macro_catalog,service):
    offer(macro_catalog,service,'a','Йогурт АктиБио с клубникой и земляникой, 180 г')
    offer(macro_catalog,service,'b','Йогурт АктиБио с клубникой и черникой, 180 г')
    row=recognize(macro_catalog,service,'Йогурт АктиБио с клубникой и...')
    assert row['selected'] is None
    assert len(row['candidates'])==2


@pytest.mark.parametrize('service', SERVICES)
def test_no_added_sugar_does_not_match_same_brand_sweetened_card(macro_catalog,service):
    offer(macro_catalog,service,'wanted','Йогурт АктиБио, персик, без добавления сахара, 180 г')
    offer(macro_catalog,service,'wrong','Йогурт АктиБио, персик, с сахаром, 180 г')
    row=recognize(macro_catalog,service,'Йогурт АктиБио, персик, без добавления сахара')
    assert [c['sku'] for c in row['candidates']]==['wanted']


def offer(catalog, service, sku, name, size='180', unit='g', brand=''):
    template = next(iter(catalog.products.values()))
    product = replace(template, service=service, storefront_id=service + ':test',
                      sku=sku, name=name, brand=brand, package_qty=Decimal(size),
                      package_unit=unit, price_rub=Decimal('85'))
    catalog.products[product.storefront_id, product.zone_id, sku] = product
    catalog.by_zone[product.zone_id].append(product)
    catalog.manifest[product.zone_id, product.storefront_id] = {'service':service, 'status':'demo'}


def recognize(catalog, service, name, size='180', unit='g'):
    row = {'name':name, 'sku':None, 'package_qty':size, 'package_unit':unit,
           'packs':'1', 'unit_price':'85', 'line_total':'85', 'uncertain':False}
    result = ScreenshotCart(catalog, None).match_row(row,
        {'zone_id':'msk_center', 'screenshot_cart':{'service':service}})
    return result


@pytest.mark.parametrize('service', SERVICES)
@pytest.mark.parametrize('lowercase', (False, True))
def test_visible_brand_in_title_wins_over_same_price_without_brand_metadata(macro_catalog, service, lowercase):
    for sku, brand in (('wanted','Агуша'), ('other','Тёма')):
        offer(macro_catalog, service, sku, 'Творог ' + brand + ', с яблоком и бананом, 180 г')
    query = 'Творог Агуша, с яблоком и...'
    row = recognize(macro_catalog, service, query.lower() if lowercase else query)
    assert row['candidates'][row['selected']]['sku'] == 'wanted'
    assert [p['sku'] for p in row['candidates']] == ['wanted']


@pytest.mark.parametrize('service', SERVICES)
def test_flavour_and_packaging_survive_same_price_collision(macro_catalog, service):
    offer(macro_catalog, service, 'wanted', 'Йогурт АктиБио с персиком и малиной, 180 г')
    offer(macro_catalog, service, 'flavour', 'Йогурт АктиБио с клубникой и черникой, 180 г')
    offer(macro_catalog, service, 'size', 'Йогурт АктиБио с персиком и малиной, 260 г', '260')
    offer(macro_catalog, service, 'unit', 'Йогурт АктиБио с персиком и малиной, 180 мл', unit='ml')
    row = recognize(macro_catalog, service, 'Йогурт АктиБио с персиком и малиной')
    assert row['candidates'][row['selected']]['sku'] == 'wanted'
    assert [p['sku'] for p in row['candidates']] == ['wanted']


@pytest.mark.parametrize('service', SERVICES)
def test_truncated_almond_title_is_not_false_exact_for_another_brand(macro_catalog, service):
    offer(macro_catalog, service, 'plain', 'Растительный напиток миндальный, без сахара', '1000', 'ml')
    offer(macro_catalog, service, 'branded', 'Растительный напиток миндальный, без сахара, Planto Barista', '1000', 'ml')
    row = recognize(macro_catalog, service, 'Растительный напиток миндальный, без сахара...', '1000', 'ml')
    assert row['selected'] is None
    assert len(row['candidates']) == 2


@pytest.mark.parametrize('service', SERVICES)
def test_spaced_lactose_free_matches_and_rejects_regular(macro_catalog, service):
    offer(macro_catalog, service, 'wanted', 'Молоко Parmalat без лактозы, 1 л', '1000', 'ml')
    offer(macro_catalog, service, 'regular', 'Молоко Parmalat, 1 л', '1000', 'ml')
    row = recognize(macro_catalog, service, 'Молоко Parmalat безлактозное', '1000', 'ml')
    assert row['candidates'][row['selected']]['sku'] == 'wanted'
    assert [p['sku'] for p in row['candidates']] == ['wanted']


@pytest.mark.parametrize('service', SERVICES)
def test_missing_visible_brand_is_never_silently_another_brand(macro_catalog, service):
    offer(macro_catalog, service, 'other', 'Творог Тёма, с яблоком и бананом, 180 г')
    row = recognize(macro_catalog, service, 'Творог Агуша, с яблоком и...')
    assert row['selected'] is None and not row['candidates']


@pytest.mark.parametrize('service', SERVICES)
def test_identical_full_cards_can_keep_receipt_without_guessing_store_sku(macro_catalog, service):
    for sku in ('a','b'):
        offer(macro_catalog, service, sku, 'Творог Агуша, с яблоком и бананом, 180 г')
    row = recognize(macro_catalog, service, 'Творог Агуша, с яблоком и бананом, 180 г')
    assert row['selected'] == 0
    assert row['candidates'][0]['sku'].startswith('receipt_only:')


@pytest.mark.parametrize('service', SERVICES)
def test_complete_inline_size_name_wins_over_alias_and_weaker_similar_card(macro_catalog,service):
    offer(macro_catalog,service,'literal','Шоколад молочный с печеньем, 45 г','45')
    offer(macro_catalog,service,'alias','Шоколад молочный с печеньем','45')
    offer(macro_catalog,service,'other','Шоколад молочный с печеньем В самое сердце','45')
    row=recognize(macro_catalog,service,'Шоколад молочный с печеньем, 45 г','45')
    assert row['candidates'][row['selected']]['sku']=='literal'


@pytest.mark.parametrize('service', SERVICES)
@pytest.mark.parametrize(('query','correct','other','size'), [
    ('Молочный шоколад Milka, с двухслойной начинкой, манго...',
     'Молочный шоколад Milka, с двухслойной начинкой, манго, 80 г',
     'Молочный шоколад Milka, с двухслойной начинкой, клубника, 80 г', '80'),
    ('Чипсы Lays, со сметаной и зеленью...',
     'Чипсы Lays, со сметаной и зеленью, 140 г',
     'Чипсы Lays, со вкусом краба, 140 г', '140'),
    ('Кешью обжаренный, с чесноком...',
     'Кешью обжаренный, с чесноком и чили, 80 г',
     'Кешью обжаренный, с сыром, 80 г', '80'),
])
def test_non_dairy_flavours_are_not_overridden_by_price(macro_catalog, service, query, correct, other, size):
    offer(macro_catalog, service, 'wanted', correct, size)
    offer(macro_catalog, service, 'other', other, size)
    row = recognize(macro_catalog, service, query, size)
    assert row['candidates'][row['selected']]['sku'] == 'wanted'
    assert [p['sku'] for p in row['candidates']] == ['wanted']
