"""Import the final ten-zone team exports, without requests to shops or an LLM."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import csv
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

from foodai.import_catalog import convert
from foodai.fetch_team_catalogs import expand_snapshot, verify_sources
from foodai.models import number
from foodai.services.address import address_key
from foodai.services.catalog import Catalog, ZONE_IDS
from foodai.services.ozon_nutrition import apply_ozon_nutrition


@contextmanager
def csv_rows(path):
    csv.field_size_limit(20_000_000)
    opener = gzip.open if Path(path).suffix == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', newline='') as stream:
        yield csv.DictReader(stream)


def extra_of(row):
    extra = row.get('extra') or {}
    return json.loads(extra) if isinstance(extra, str) else extra


def load_mapping(mapping_path, zones_path, source_zones_path):
    """Accept only the published one-to-one mapping for the same ten addresses."""
    with csv_rows(zones_path) as rows:
        local = {r['zone_id']: r for r in rows}
    with csv_rows(source_zones_path) as rows:
        source = {r['zone_id']: r for r in rows}
    if set(local) != set(ZONE_IDS) or set(source) != set(local):
        raise ValueError('Expected all ten project zones')
    if any(address_key(local[z]['address']) != address_key(source[z]['address']) for z in local):
        raise ValueError('Source addresses differ from configured project addresses')
    with csv_rows(mapping_path) as rows:
        mapping_rows = list(rows)
    mapping = {r['h3_index']: r['zone_id'] for r in mapping_rows}
    if (len(mapping_rows) != 10 or len(mapping) != 10 or set(mapping.values()) != set(local)
            or any(address_key(r['address']) != address_key(local[r['zone_id']]['address'])
                   for r in mapping_rows)):
        raise ValueError('Invalid or ambiguous ten-zone H3 mapping')
    return mapping, local


def mapped_zone(row, mapping):
    zone = mapping.get(row.get('h3_index'))
    if not zone:
        raise ValueError('unmapped_h3')
    declared = extra_of(row).get('zone_id')
    if declared and declared != zone:
        raise ValueError('conflicting_zone_id')
    return zone


def set_nutrition(product, raw, basis=None):
    """Numeric values alone do not prove their basis or identify a supplier."""
    for metric in ('kcal', 'protein', 'fat', 'carbs'):
        value = raw.get(metric)
        try:
            n = number(value)
            if n < 0 or n > (1000 if metric == 'kcal' else 100):
                raise ValueError('nutrition_out_of_range')
            product[metric] = str(n)
        except (ValueError, TypeError):
            product[metric] = None
    if basis and any(product[k] is not None for k in ('kcal', 'protein', 'fat', 'carbs')):
        product.update(nutrition_per=basis, nutrition_source='product')


def convert_lavka(row, zone, depot):
    extra = extra_of(row)
    kind = extra.get('storefront')
    if row.get('service') != 'lavka' or kind not in ('regular', 'supermarket'):
        raise ValueError('unexpected_lavka_storefront')
    if (extra.get('currency') != 'RUB' or depot.get('status') != 'ok'
            or str(row.get('store_id')) != str(depot.get('depot_id'))):
        raise ValueError('unverified_lavka_depot')
    service = 'lavka_small' if kind == 'regular' else 'lavka_big'
    product = convert(row, service, zone, row.get('parsed_at'), 'ordinary')
    # This collection deliberately did not fetch nutrition cards.
    set_nutrition(product, row)
    return product


def convert_vkusvill(row, zone):
    extra = extra_of(row)
    if row.get('service') != 'vkusvill':
        raise ValueError('unexpected_service')
    # Per-kg quotes have a price denominator, not a physical 1 kg package.
    if extra.get('price_per') not in ('шт', 'кг'):
        raise ValueError('variable_weight_or_unknown_price_basis')
    product = convert(row, 'vkusvill', zone, row.get('parsed_at'), 'ordinary')
    if extra.get('price_per') == 'кг':
        if product['package_unit'] != 'g':
            raise ValueError('unsupported_weighted_unit')
        product.update(package_qty='1000', price_basis='kg')
    # store_fp is a local parser fingerprint, never a public warehouse ID.
    product['storefront_id'] = 'vkusvill:address:' + zone
    product['category'] = row.get('category') or extra.get('category_page') or ''
    if row.get('stock_qty') not in (None, '') and number(row['stock_qty']) <= 0:
        product['available'] = False
    # parse_kbju in this source parser documents 100 g; multiple supplier
    # variants cannot be attributed to the actual delivered package.
    multiple_suppliers = len(str(extra.get('kbju_all_suppliers') or '').splitlines()) > 1
    basis = '100_g' if product['package_unit'] == 'g' and not multiple_suppliers else None
    set_nutrition(product, row, basis)
    return product


def convert_ozon(row, zone, address, fallback_stamp):
    extra = extra_of(row)
    if (extra.get('ordinary_price_verified_for_address') is not True
            or extra.get('ordinary_price_inferred') is not False
            or address_key(extra.get('delivery_address', '')) != address_key(address)):
        raise ValueError('unverified_ordinary_price_for_address')
    stamp = extra.get('ordinary_price_observed_at') or row.get('parsed_at') or fallback_stamp
    product = convert(row, 'ozon_fresh', zone, stamp, 'ordinary')
    # Generic columns may be per serving. Recover only complete, explicit
    # 100 g/ml evidence retained in this exact product's source snapshot.
    set_nutrition(product, row)
    apply_ozon_nutrition(product,row)
    return product


def verify_checksums(root):
    root = Path(root)
    report = json.loads((root / 'checksums.json').read_text(encoding='utf-8'))
    for asset in report['assets']:
        path = root / asset['name']
        if not path.is_file():
            continue
        if path.stat().st_size != asset['bytes']:
            raise ValueError('Wrong source size: ' + path.name)
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != asset['sha256']:
            raise ValueError('Wrong source checksum: ' + path.name)


def import_team(root, samokat_path, zones_path, output):
    root, output = Path(root), Path(output)
    source_manifest = verify_sources(root)
    verify_checksums(root)
    mapping, zones = load_mapping(root / 'zone_h3_mapping.csv', zones_path, root / 'zones.csv')
    seed = json.loads(Path(samokat_path).read_text(encoding='utf-8-sig'))
    if seed.get('demo') is not False or seed.get('price_mode') != 'ordinary':
        raise ValueError('Expected a real Samokat catalog with ordinary prices')
    if any(p['service'] != 'samokat' for p in seed['products']):
        raise ValueError('Seed must contain only Samokat')
    products = {(p['zone_id'], p['storefront_id'], p['sku']): p for p in seed['products']}
    coverage = {(c['zone_id'], c['storefront_id']): dict(c) for c in seed['coverage']}
    rejected, read_counts, accepted, unknown_nutrition = Counter(), Counter(), Counter(), Counter()
    observed_dates = {}

    def add(product, source, source_address='', nutrition_note=''):
        key = (product['zone_id'], product['storefront_id'], product['sku'])
        if key in products:
            raise ValueError('Duplicate offer in source: ' + str(key))
        products[key] = product
        accepted[source] += 1
        if product['nutrition_per'] == 'unknown':
            unknown_nutrition[source] += 1
        dt = datetime.fromisoformat(product['captured_at'])
        date_key = (product['zone_id'], product['storefront_id'])
        current = observed_dates.setdefault(date_key, [dt, dt])
        current[0], current[1] = min(current[0], dt), max(current[1], dt)
        coverage[date_key] = {'zone_id': product['zone_id'], 'storefront_id': product['storefront_id'],
            'service': product['service'], 'status': 'collected_with_gaps', 'price_mode': 'ordinary',
            'captured_at': current[1].isoformat(), 'captured_from': current[0].isoformat(),
            'coverage_basis': 'representative_address_snapshot',
            'catalog_address': source_address or zones[product['zone_id']]['address'],
            'source_file': source, 'nutrition_note': nutrition_note}

    with csv_rows(root / 'depot_mapping.csv') as rows:
        depots = {(r['h3_index'], r['storefront']): r for r in rows}
    for name in ('lavka_2026-11-25_home.csv', 'lavka_2026-11-25_big.csv',
                 'vkusvill_2026-12-01_shared_10_zones.csv.gz'):
        with csv_rows(root / name) as rows:
            for row in rows:
                read_counts[name] += 1
                try:
                    zone = mapped_zone(row, mapping)
                    extra = extra_of(row)
                    if name.startswith('lavka_'):
                        kind = extra.get('storefront')
                        expected = 'regular' if '_home.' in name else 'supermarket'
                        if kind != expected:
                            raise ValueError('wrong_lavka_file')
                        depot = depots.get((zone, kind), {})
                        product = convert_lavka(row, zone, depot)
                        source_address = depot.get('address', '')
                        note = 'Nutrition cards were not collected'
                    else:
                        product = convert_vkusvill(row, zone)
                        source_address = extra.get('vv_address', '')
                        note = '100 g only for fixed-weight products with an unambiguous supplier'
                except (ValueError, KeyError, TypeError) as exc:
                    rejected[name + ':' + str(exc)] += 1
                    continue
                add(product, name, source_address, note)

    # CSV is the final publication allowlist; SQLite retains precise price
    # timestamps and address verification. Do not revive quarantined SKUs.
    ozon_name = 'ozon_fresh_2026-12-02_10_zones.csv.gz'
    with csv_rows(root / ozon_name) as rows:
        published = {}
        for row in rows:
            key = (row['Код зоны'], row['ID товара'])
            if key in published:
                raise ValueError('Duplicate Ozon CSV offer')
            if key[0] not in zones or address_key(row['Адрес дома']) != address_key(zones[key[0]]['address']):
                raise ValueError('Ozon CSV address/zone mismatch')
            published[key] = row
    read_counts[ozon_name] = len(published)
    excluded = {str(r['sku']) for r in json.loads(
        (root / 'user_excluded_products.json').read_text(encoding='utf-8'))['products']}
    excluded.update(str(r) for r in json.loads((root / 'final_validation.json').read_text(
        encoding='utf-8')).get('unavailable_skus', []))
    seen = set()
    snapshot = expand_snapshot(root)
    with closing(sqlite3.connect(snapshot.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for zone, status, stamp, payload in db.execute('SELECT h3,status,parsed_at,payload FROM zones'):
            if zone not in zones or status not in ('complete', 'collected_with_gaps'):
                raise ValueError('Unexpected Ozon zone or status')
            for row in json.loads(payload):
                sku = str(row.get('product_id', ''))
                key = (zone, sku)
                if key not in published:
                    continue
                if key in seen:
                    raise ValueError('Duplicate Ozon snapshot offer')
                seen.add(key)
                public = published[key]
                if sku in excluded:
                    rejected[ozon_name + ':excluded_or_unavailable_sku'] += 1
                    continue
                if (number(row['price']) != number(public['Цена без Ozon Карты'])
                        or row.get('amount') != public['Вес'] or row['name'] != public['Название товара']):
                    raise ValueError('Ozon CSV does not match the snapshot')
                try:
                    product = convert_ozon(row, zone, zones[zone]['address'], stamp)
                except (ValueError, KeyError, TypeError) as exc:
                    rejected[ozon_name + ':' + str(exc)] += 1
                    continue
                add(product, ozon_name, nutrition_note='Only complete explicit 100 g/ml source evidence is verified; other numeric fields remain unknown')
    if seen != set(published):
        raise ValueError('Published Ozon offers are missing from the snapshot')

    for zone in ZONE_IDS:
        if not any(c['service'] == 'samokat' and c['zone_id'] == zone for c in coverage.values()):
            coverage[(zone, 'samokat:address:' + zone)] = {'zone_id': zone,
                'storefront_id': 'samokat:address:' + zone, 'service': 'samokat',
                'status': 'no_data', 'coverage_basis': 'representative_address_snapshot'}
        if depots[(zone, 'regular')]['status'] != 'ok':
            coverage[(zone, 'lavka_small:address:' + zone)] = {'zone_id': zone,
                'storefront_id': 'lavka_small:address:' + zone, 'service': 'lavka_small',
                'status': 'unavailable', 'coverage_basis': 'representative_address_snapshot',
                'reason': depots[(zone, 'regular')].get('error_code')}
    counts = Counter((p['service'], p['zone_id']) for p in products.values())
    for zone in ZONE_IDS:
        required_services = ['ozon_fresh', 'vkusvill', 'lavka_big']
        if depots[(zone, 'regular')]['status'] == 'ok':
            required_services.append('lavka_small')
        if any(not counts[service, zone] for service in required_services):
            raise ValueError('Missing imported service coverage for zone: ' + zone)
    report = {'source_rows': dict(read_counts), 'accepted': dict(accepted),
        'rejected': dict(rejected), 'nutrition_unknown': dict(unknown_nutrition),
        'offers': len(products), 'services': sorted({p['service'] for p in products.values()}),
        'per_zone': {z: {s: counts[s, z] for s in ('samokat', 'ozon_fresh', 'vkusvill',
                                                'lavka_small', 'lavka_big')} for z in ZONE_IDS},
        'notes': ['Historical prices; ordinary price without a loyalty card; delivery excluded',
                  'Variable-weight Vkusvill sources retained at their original measured weight; no artificial whole-kg packs',
                  'Missing or ambiguous nutrition is never replaced by zero']}
    data = {'demo': False, 'price_mode': 'ordinary', 'coverage': list(coverage.values()),
        'products': list(products.values()), 'excluded_products': seed.get('excluded_products', []),
        'import_report': report, 'sources': source_manifest}
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix('.json.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    # Check the adapter before exposing the new catalog to a bot process.
    verified = Catalog(temp)
    if len(verified.products) != len(products):
        raise ValueError('Canonical catalog validation failed')
    del verified
    temp.replace(output)
    output.with_suffix('.report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources', required=True)
    parser.add_argument('--samokat', default='data/samokat_verified.json')
    parser.add_argument('--zones', default='data/zones.csv')
    parser.add_argument('--output', default='data/team_catalog.json')
    args = parser.parse_args()
    print(json.dumps(import_team(args.sources, args.samokat, args.zones, args.output), ensure_ascii=False))


if __name__ == '__main__':
    main()
