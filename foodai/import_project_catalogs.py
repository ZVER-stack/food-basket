"""Build the live catalog from the team's committed, address-scoped exports."""
import csv
import gzip
import io
import json
from collections import Counter
from pathlib import Path
import sqlite3
import zipfile

from foodai.import_catalog import convert
from foodai.services.address import in_ring


def zone_mapping(hexagons, geojson):
    features = json.loads(Path(geojson).read_text(encoding='utf-8-sig'))['features']
    result = {}
    with Path(hexagons).open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            lon, lat = float(row['address_lon']), float(row['address_lat'])
            matches = []
            for feature in features:
                geo = feature['geometry']
                polygons = [geo['coordinates']] if geo['type'] == 'Polygon' else geo['coordinates']
                if any(in_ring(lon, lat, p[0]) and not any(in_ring(lon, lat, h) for h in p[1:]) for p in polygons):
                    matches.append(feature['properties']['zone_id'])
            if len(matches) == 1:
                result[row['h3_index']] = matches[0]
    return result


def lavka_catalog(root):
    """Import each Lavka storefront independently at its verified delivery address."""
    folder = Path(root) / 'parsers/yandex_lavka/data/yandex_lavka_ten_zones'
    with (folder / 'zone_h3_mapping.csv').open(encoding='utf-8-sig', newline='') as stream:
        zones = {r['zone_id']: r for r in csv.DictReader(stream)}
    with (Path(root) / 'data/zones.csv').open(encoding='utf-8-sig', newline='') as stream:
        reference = {r['zone_id']: r for r in csv.DictReader(stream)}
    if set(zones) != set(reference):
        raise ValueError('Lavka zones differ from project zones')
    for zone, row in zones.items():
        if any(abs(float(row[k]) - float(reference[zone][k])) > 0.000001
               for k in ('address_lat', 'address_lon')):
            raise ValueError('Lavka delivery point differs: ' + zone)
    products, coverage, rejected = {}, {}, Counter()
    for filename, kind, service in [('lavka_2026-11-25_home.csv', 'regular', 'lavka_small'),
                                    ('lavka_2026-11-25_big.csv', 'supermarket', 'lavka_big')]:
        with (folder / filename).open(encoding='utf-8-sig', newline='') as stream:
            for raw in csv.DictReader(stream):
                extra = json.loads(raw['extra'])
                zone = extra['zone_id']
                if (extra['currency'] != 'RUB' or extra['storefront'] != kind
                        or raw['h3_index'] != zones[zone]['h3_index']):
                    raise ValueError('Mismatched Lavka storefront or zone')
                # The source provides the ordinary price separately from the promotion.
                raw['price'] = raw['price_regular']
                try:
                    product = convert(raw, service, zone, raw['parsed_at'], 'ordinary')
                except (ValueError, KeyError, TypeError) as exc:
                    rejected[service + ':' + str(exc)] += 1
                    continue
                store = f'{service}:address:{zone}'
                product['storefront_id'] = store
                key = (store, zone, product['sku'])
                if key in products and products[key] != product:
                    raise ValueError('Conflicting Lavka offer: ' + str(key))
                products[key] = product
                coverage[store] = {'zone_id': zone, 'storefront_id': store, 'service': service,
                    'status': 'collected_with_gaps', 'captured_at': raw['parsed_at'],
                    'price_mode': 'ordinary', 'coverage_basis': 'representative_address_snapshot',
                    'catalog_address': zones[zone]['address']}
    return list(products.values()), list(coverage.values()), rejected


def append_lavka(root, existing, output):
    data = json.loads(Path(existing).read_text(encoding='utf-8-sig'))
    if data.get('demo') or data.get('price_mode') != 'ordinary':
        raise ValueError('Requires verified ordinary-price production catalog')
    products, coverage, rejected = lavka_catalog(root)
    lavka_services = {'lavka', 'lavka_small', 'lavka_big', 'yandex_lavka'}
    data['products'] = [p for p in data['products'] if p['service'] not in lavka_services] + products
    data['coverage'] = [p for p in data['coverage'] if p['service'] not in lavka_services] + coverage
    data['import_report'] = dict(Counter(data.get('import_report', {})) + rejected)
    output = Path(output)
    temp = output.with_suffix('.json.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(',', ':'))
    temp.replace(output)
    return {'products_per_service': dict(Counter(p['service'] for p in data['products'])),
            'storefronts': len(data['coverage']), 'lavka_rejected': dict(rejected)}


def build(root, snapshot, output):
    root, snapshot, output = Path(root), Path(snapshot), Path(output)
    excluded = {str(p['sku']) for p in json.loads((snapshot/'user_excluded_products.json').read_text(encoding='utf-8'))['products']}
    products, coverage, rejected = {}, {}, Counter()
    counts = Counter()

    def add(raw, service, zone, stamp, address=''):
        if service == 'ozon_fresh' and str(raw.get('product_id')) in excluded:
            rejected[service + ':user_excluded'] += 1
            return
        try:
            product = convert(raw, service, zone, raw.get('parsed_at') or stamp, 'ordinary')
        except (ValueError, TypeError, KeyError) as exc:
            rejected[service + ':' + str(exc)] += 1
            return
        # Each source is scoped to its observed address, even when a warehouse ID repeats.
        product['storefront_id'] = f'{service}:address:{zone}'
        key = (service, zone, product['sku'])
        previous = products.get(key)
        if previous is None or previous['captured_at'] <= product['captured_at']:
            products[key] = product
        coverage[(service, zone)] = {'zone_id': zone, 'storefront_id': product['storefront_id'],
            'service': service, 'status': 'collected_with_gaps', 'captured_at': stamp,
            'price_mode': 'ordinary', 'coverage_basis': 'representative_address_snapshot',
            'catalog_address': address}

    with sqlite3.connect((snapshot/'snapshot.sqlite').as_uri()+'?mode=ro', uri=True) as db:
        assert db.execute('pragma quick_check').fetchone()[0] == 'ok'
        for zone, status, stamp, payload in db.execute('select h3,status,parsed_at,payload from zones'):
            if status in ('complete', 'collected_with_gaps'):
                for raw in json.loads(payload):
                    add(raw, 'ozon_fresh', zone, stamp)
    with zipfile.ZipFile(root/'parsers/Samokat10.zip') as archive:
        name, = [n for n in archive.namelist() if n.endswith('.csv')]
        with io.TextIOWrapper(archive.open(name), encoding='utf-8-sig', newline='') as f:
            for raw in csv.DictReader(f):
                add(raw, 'samokat', raw['zone_id'], raw['parsed_at'])
    mapping = zone_mapping(root/'parsers/vkusvill/hexagons.csv', root/'data/zones.geojson')
    with gzip.open(root/'parsers/vkusvill/data/vkusvill_2026-12-01_shared_10_zones.csv.gz', 'rt', encoding='utf-8-sig', newline='') as f:
        for raw in csv.DictReader(f):
            zone = mapping.get(raw['h3_index'])
            if not zone:
                raise ValueError('Unmapped VkusVill source zone: '+raw['h3_index'])
            extra = json.loads(raw.get('extra') or '{}')
            raw['category'] = raw.get('category') or extra.get('category_page') or extra.get('section', '')
            add(raw, 'vkusvill', zone, raw['parsed_at'], extra.get('vv_address', ''))
    lavka_products, lavka_coverage, lavka_rejected = lavka_catalog(root)
    for product in lavka_products:
        products[(product['service'], product['zone_id'], product['sku'])] = product
    for row in lavka_coverage:
        coverage[(row['service'], row['zone_id'])] = row
    rejected.update(lavka_rejected)
    for service, zone, sku in products:
        counts[service] += 1
    data = {'demo': False, 'price_mode': 'ordinary', 'coverage': list(coverage.values()),
            'products': list(products.values()), 'import_report': dict(rejected), 'excluded_products': []}
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_suffix('.json.tmp')
    with temp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    temp.replace(output)
    return {'products_per_service': dict(counts), 'storefronts': len(coverage),
            'rejected': dict(rejected)}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--snapshot')
    inputs.add_argument('--append-lavka', metavar='EXISTING_CATALOG')
    parser.add_argument('--output', default='data/catalog.json')
    args = parser.parse_args()
    report = (append_lavka(Path.cwd(), args.append_lavka, args.output) if args.append_lavka
              else build(Path.cwd(), Path(args.snapshot).resolve(), Path(args.output)))
    Path('data/catalog_import_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))
