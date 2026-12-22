from copy import deepcopy

from foodai.enrich_catalog_nutrition import apply_evidence


def example(service, sku, url):
    row = {'service': service, 'sku': sku, 'product_url': url, 'name': 'Творог 5% 200 г',
           'package_qty': '200', 'package_unit': 'g', 'price_rub': '120', 'available': True,
           'nutrition_per': 'unknown', 'nutrition_source': 'unknown'}
    values = {'kcal': '117', 'protein': '15', 'fat': '5', 'carbs': '3'}
    proof = dict(row, nutrition_per='100_g', values=values, source_urls=[url])
    return row, proof


def test_lavka_evidence_does_not_transfer_to_other_package_name_or_storefront():
    row, proof = example('lavka_small', 'a', 'https://lavka.yandex.ru/good/curd')
    different = [dict(row, **change) for change in (
        {'package_qty': '300'}, {'package_unit': 'ml'}, {'name': 'Творог 9% 200 г'},
        {'service': 'lavka_big'}, {'sku': 'b'}, {'product_url': row['product_url']+'-other'})]
    original = deepcopy(different)
    report = apply_evidence({'products': [row, *different]}, [proof])
    assert different == original
    assert row['nutrition_per'] == '100_g' and row['protein'] == '15'
    assert row['price_rub'] == '120' and row['available'] is True
    assert report['new_offers'] == {'lavka_small': 1}


def test_ozon_evidence_only_marks_snapshot_values_that_agree_with_public_card():
    row, proof = example('ozon_fresh', '123', 'https://www.ozon.ru/product/curd-123/')
    row.update(kcal='117.0', protein='15.0', fat='5', carbs='3')
    conflicting = dict(row, fat='9')
    missing = dict(row, fat=None)
    report = apply_evidence({'products': [row, conflicting, missing]}, [proof])
    assert row['nutrition_per'] == '100_g' and row['kcal'] == '117.0'
    assert conflicting['nutrition_per'] == missing['nutrition_per'] == 'unknown'
    assert report['new_offers'] == {'ozon_fresh': 1}
    assert report['conflicting_offers'] == {'ozon_fresh': 2}
