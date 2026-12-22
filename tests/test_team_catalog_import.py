import csv
import gzip
import hashlib
import json

import pytest

from foodai.import_team_catalogs import (
    convert_lavka, convert_ozon, convert_vkusvill, import_team, load_mapping, mapped_zone, verify_checksums,
)
from foodai.fetch_team_catalogs import expand_snapshot, matches
from foodai.services.catalog import ZONE_IDS


def offer(**changes):
    return {'service': 'vkusvill', 'product_id': 'same-sku', 'name': 'Творог 5%',
            'amount': '200 г', 'price': '95', 'price_card': '75', 'parsed_at': '2026-12-01 20:00:00',
            'store_id': '', 'in_stock': 'true', 'protein': '16', 'kcal': '120', 'fat': '5',
            'carbs': '3', 'extra': {'price_per': 'шт'}, **changes}


def test_vkusvill_uses_package_price_and_verified_100g_basis():
    p = convert_vkusvill(offer(stock_qty='3'), 'msk_01')
    assert p['price_rub'] == '95'  # not the card price
    assert p['nutrition_per'] == '100_g' and p['nutrition_source'] == 'product'
    assert p['protein'] == '16'
    assert p['storefront_id'] == 'vkusvill:address:msk_01'


def test_weighted_price_never_becomes_a_fixed_package_price():
    p = convert_vkusvill(offer(amount='300 г', price='1000', extra={'price_per': 'кг'}), 'msk_01')
    assert p['price_basis'] == 'kg' and p['package_qty'] == '1000'
    assert p['price_rub'] == '1000' and p['package_unit'] == 'g'


def test_multiple_suppliers_and_liquid_density_do_not_get_fabricated_nutrition():
    p = convert_vkusvill(offer(extra={'price_per': 'шт', 'kbju_all_suppliers': 'Supplier A\nSupplier B'}), 'msk_01')
    assert p['nutrition_per'] == 'unknown'
    assert p['protein'] == '16'
    liquid = convert_vkusvill(offer(amount='1 л'), 'msk_01')
    assert liquid['nutrition_per'] == 'unknown'
    assert convert_vkusvill(offer(stock_qty='0'), 'msk_01')['available'] is False


def test_lavka_fronts_remain_separate_even_with_same_sku_and_depot():
    results = []
    for kind in ('regular', 'supermarket'):
        row = offer(service='lavka', store_id='123', extra={'storefront': kind, 'currency': 'RUB'})
        results.append(convert_lavka(row, 'msk_01', {'status': 'ok', 'depot_id': '123'}))
    assert {p['storefront_id'] for p in results} == {'lavka_small:123', 'lavka_big:123'}
    assert all(p['nutrition_per'] == 'unknown' for p in results)
    with pytest.raises(ValueError, match='unverified_lavka_depot'):
        convert_lavka(row, 'msk_01', {'status': 'ok', 'depot_id': '999'})


def test_ozon_ordinary_price_requires_address_proof_and_its_observation_time():
    extra = {'ordinary_price_verified_for_address': True, 'ordinary_price_inferred': False,
             'delivery_address': 'Москва, улица Тестовая, 1',
             'ordinary_price_observed_at': '2026-11-25 12:00:00'}
    row = offer(service='ozon_fresh', extra=extra)
    p = convert_ozon(row, 'msk_01', extra['delivery_address'], '2026-12-02 00:00:00')
    assert p['captured_at'] == '2026-11-25 12:00:00' and p['price_rub'] == '95'
    assert p['nutrition_per'] == 'unknown'
    for bad in (extra | {'ordinary_price_inferred': True},
                extra | {'ordinary_price_verified_for_address': False},
                extra | {'delivery_address': 'Москва, улица Другая, 1'}):
        with pytest.raises(ValueError, match='unverified_ordinary_price'):
            convert_ozon(row | {'extra': bad}, 'msk_01', extra['delivery_address'], '')


def test_h3_mapping_must_agree_with_explicit_zone():
    assert mapped_zone({'h3_index': 'abc', 'extra': {'zone_id': 'msk_01'}}, {'abc': 'msk_01'}) == 'msk_01'
    with pytest.raises(ValueError, match='conflicting_zone'):
        mapped_zone({'h3_index': 'abc', 'extra': {'zone_id': 'msk_02'}}, {'abc': 'msk_01'})
    with pytest.raises(ValueError, match='unmapped_h3'):
        mapped_zone({'h3_index': 'unknown'}, {'abc': 'msk_01'})


def write_rows(path, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_mapping_checks_all_ten_addresses_and_rejects_duplicate_h3(tmp_path):
    zones = [{'zone_id': z, 'address': f'Москва, Тестовая улица, {i+1}'} for i, z in enumerate(ZONE_IDS)]
    mapping = [r | {'h3_index': str(i)} for i, r in enumerate(zones)]
    local, source, h3 = [tmp_path / n for n in ('local.csv', 'source.csv', 'h3.csv')]
    write_rows(local, zones); write_rows(source, zones); write_rows(h3, mapping)
    assert len(load_mapping(h3, local, source)[0]) == 10
    write_rows(source, [zones[0] | {'address': 'Другой адрес'}] + zones[1:])
    with pytest.raises(ValueError, match='addresses differ'):
        load_mapping(h3, local, source)
    write_rows(source, zones)
    write_rows(h3, [mapping[0] | {'h3_index': mapping[1]['h3_index']}] + mapping[1:])
    with pytest.raises(ValueError, match='ambiguous'):
        load_mapping(h3, local, source)


def test_release_hash_mismatch_stops_import(tmp_path):
    content = b'original'; (tmp_path / 'file.csv').write_bytes(content)
    (tmp_path / 'checksums.json').write_text(json.dumps({'assets': [{'name': 'file.csv',
        'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}]}))
    verify_checksums(tmp_path)
    (tmp_path / 'file.csv').write_bytes(b'tampered')
    with pytest.raises(ValueError, match='source'):
        verify_checksums(tmp_path)


def test_expanded_database_is_checked_against_compressed_source(tmp_path):
    expected = b'known database bytes'
    (tmp_path / 'snapshot_10_zones.sqlite.gz').write_bytes(gzip.compress(expected))
    target = tmp_path / 'snapshot_10_zones.sqlite'
    target.write_bytes(b'changed database')
    assert expand_snapshot(tmp_path).read_bytes() == expected
    assert matches(target, {'size': len(expected), 'sha256': hashlib.sha256(expected).hexdigest()})


def test_full_import_joins_final_csv_with_snapshot_and_keeps_stores_separate(tmp_path, monkeypatch):
    import sqlite3

    zones = [{'zone_id': z, 'address': f'Москва, Тестовая улица, {i+1}'} for i, z in enumerate(ZONE_IDS)]
    write_rows(tmp_path / 'zones.csv', zones)
    write_rows(tmp_path / 'zone_h3_mapping.csv', [r | {'h3_index': str(i)} for i, r in enumerate(zones)])
    depots, vv, small, big = [], [], [], []
    snapshot = tmp_path / 'snapshot_10_zones.sqlite'
    published = []
    with sqlite3.connect(snapshot) as db:
        db.execute('CREATE TABLE zones(h3,status,parsed_at,payload)')
        for i, z in enumerate(ZONE_IDS):
            address = zones[i]['address']
            for kind in ('regular', 'supermarket'):
                depots.append({'h3_index': z, 'storefront': kind, 'status': 'ok', 'depot_id': '123',
                               'address': address})
                row = offer(service='lavka', store_id='123', h3_index=str(i),
                            extra=json.dumps({'storefront': kind, 'currency': 'RUB', 'zone_id': z}))
                (small if kind == 'regular' else big).append(row)
            vv.append(offer(h3_index=str(i), extra=json.dumps({'price_per': 'шт', 'vv_address': address})))
            extra = {'ordinary_price_verified_for_address': True, 'ordinary_price_inferred': False,
                     'delivery_address': address}
            row = offer(service='ozon_fresh', extra=extra)
            # A quarantined observation in SQLite must not reappear without
            # being present in the final published CSV.
            db.execute('INSERT INTO zones VALUES(?,?,?,?)', (z, 'collected_with_gaps',
                row['parsed_at'], json.dumps([row, row | {'product_id': 'quarantined'}])))
            published.append({'Код зоны': z, 'ID товара': row['product_id'], 'Адрес дома': address,
                'Название товара': row['name'], 'Вес': row['amount'], 'Цена без Ozon Карты': row['price']})
    write_rows(tmp_path / 'depot_mapping.csv', depots)
    write_rows(tmp_path / 'lavka_2026-11-25_home.csv', small)
    write_rows(tmp_path / 'lavka_2026-11-25_big.csv', big)
    raw_vv = tmp_path / 'vv.csv'
    write_rows(raw_vv, vv)
    (tmp_path / 'vkusvill_2026-12-01_shared_10_zones.csv.gz').write_bytes(gzip.compress(raw_vv.read_bytes()))
    raw_ozon = tmp_path / 'ozon.csv'
    write_rows(raw_ozon, published)
    ozon_gz = tmp_path / 'ozon_fresh_2026-12-02_10_zones.csv.gz'
    ozon_gz.write_bytes(gzip.compress(raw_ozon.read_bytes()))
    for name, value in [('checksums.json', {'assets': []}),
                        ('user_excluded_products.json', {'products': []}),
                        ('final_validation.json', {'unavailable_skus': []})]:
        (tmp_path / name).write_text(json.dumps(value))
    seed_product = convert_vkusvill(offer(), 'msk_center') | {'service': 'samokat', 'storefront_id': 'samokat:1'}
    seed = tmp_path / 'seed.json'
    seed.write_text(json.dumps({'demo': False, 'price_mode': 'ordinary', 'products': [seed_product],
        'coverage': [{'zone_id': 'msk_center', 'storefront_id': 'samokat:1', 'service': 'samokat',
                      'status': 'collected_with_gaps'}]}))
    monkeypatch.setattr('foodai.import_team_catalogs.verify_sources', lambda root: [])
    monkeypatch.setattr('foodai.import_team_catalogs.expand_snapshot', lambda root: snapshot)
    out = tmp_path / 'catalog.json'
    seed_before = seed.read_bytes()
    report = import_team(tmp_path, seed, tmp_path / 'zones.csv', out)
    result = json.loads(out.read_text(encoding='utf-8'))
    assert report['offers'] == 41
    assert all(p['sku'] != 'quarantined' for p in result['products'])
    assert set(report['services']) == {'samokat', 'ozon_fresh', 'vkusvill', 'lavka_small', 'lavka_big'}
    assert report['per_zone']['msk_09']['vkusvill'] == 1
    assert seed.read_bytes() == seed_before
    # A CSV with a different ordinary price must fail before replacing output.
    before = out.read_bytes()
    published[0]['Цена без Ozon Карты'] = '1'
    write_rows(raw_ozon, published)
    ozon_gz.write_bytes(gzip.compress(raw_ozon.read_bytes()))
    with pytest.raises(ValueError, match='does not match'):
        import_team(tmp_path, seed, tmp_path / 'zones.csv', out)
    assert out.read_bytes() == before
