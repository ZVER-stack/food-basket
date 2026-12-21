from dataclasses import replace
from decimal import Decimal

import pytest

from test_macro_optimizer import macro_catalog
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.private_labels import matches_private_label


@pytest.mark.parametrize(('other_price', 'source_price'), [('199', '199'), ('199', '195'), ('228', '195')])
def test_samokat_brand_is_not_discarded_as_service_context(macro_catalog, other_price, source_price):
    template = next(iter(macro_catalog.products.values()))
    for sku, label, price in (('klinsky', 'Клинский', other_price), ('own_brand', 'Самокат', source_price)):
        p = replace(template, service='samokat', storefront_id='samokat:test', sku=sku,
                    name='Варёная колбаса ' + label + ', Молочная, нарезка, 190 г', brand='',
                    package_qty=Decimal('190'), price_rub=Decimal(price))
        macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = p
        macro_catalog.by_zone[p.zone_id].append(p)
    flow = ScreenshotCart(macro_catalog, None)
    s = {'zone_id': 'msk_center', 'screenshot_cart': {'service': 'samokat'}}
    row = {'name': 'Варёная колбаса Самокат, Молочная,...', 'package_qty': '190', 'package_unit': 'g',
           'sku': None, 'packs': '1', 'unit_price': '199', 'line_total': '199', 'uncertain': False}
    matched = flow.match_row(row, s)
    assert matched['selected'] == 0
    assert [c['sku'] for c in matched['candidates']] == ['own_brand']


def test_private_label_can_be_verified_from_brand_metadata():
    assert matches_private_label('Молоко Самокат', 'Молоко 3,2%', 'Самокат', 'samokat')
    assert not matches_private_label('Молоко Самокат', 'Молоко 3,2%', 'Домик в деревне', 'samokat')
    assert matches_private_label('Молоко 3,2%', 'Молоко Домик в деревне', '', 'samokat')
    assert not matches_private_label('Напиток Ozon fresh', 'Напиток Planto', '', 'ozon_fresh')
