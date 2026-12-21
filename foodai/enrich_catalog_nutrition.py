"""Apply reviewed product-card evidence to the exact offers in a catalog."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from foodai.models import number
from foodai.services.ozon_nutrition import METRICS, agrees, valid


SERVICES = {'lavka_small', 'lavka_big', 'ozon_fresh'}
BASES = {'100_g': 'g', '100_ml': 'ml'}


def card_url(url):
    """Keep the original host and card path; ignore tracking parameters."""
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.netloc != parts.hostname:
        raise ValueError(f'Invalid source URL: {url}')
    return parts.hostname, parts.path.rstrip('/')


def offer_key(row):
    return (row['service'], str(row['sku']), card_url(row['product_url']),
            row['name'], number(row['package_qty']), row['package_unit'])


def apply_evidence(catalog, evidence):
    index = {}
    for row in evidence:
        key = offer_key(row)
        basis, values = row['nutrition_per'], row['values']
        host, path = key[2]
        if (row['service'] not in SERVICES or BASES.get(basis) != key[-1]
                or set(values) != set(METRICS) or not valid(values)
                or number(values['kcal']) <= 0 or not row['source_urls']):
            raise ValueError(f'Invalid nutrition evidence for {key[:2]}')
        for url in row['source_urls']:
            card_url(url)
        if row['service'] == 'ozon_fresh':
            if (host != 'www.ozon.ru' or not re.fullmatch(r'/product/[^/]+-'+re.escape(key[1]), path)
                    or not any(card_url(url) == key[2] for url in row['source_urls'])):
                raise ValueError(f'Ozon evidence must name the exact article: {key[1]}')
        elif host != 'lavka.yandex.ru' or not re.fullmatch(r'/(?:supermarket/)?good/[^/]+', path):
            raise ValueError(f'Invalid Lavka product card: {key[1]}')
        if key in index:
            raise ValueError(f'Duplicate evidence for {key[:2]}')
        index[key] = row

    updated = Counter()
    conflicts = Counter()
    matched = set()
    products = set()
    for product in catalog['products']:
        if product['service'] not in SERVICES or not product.get('product_url'):
            continue
        # Older catalog rows can include relative URLs. They cannot match a proof.
        if not product['product_url'].startswith('https://'):
            continue
        try:
            key = offer_key(product)
        except ValueError:
            continue
        proof = index.get(key)
        if proof is None:
            continue
        matched.add(key)
        values = proof['values']
        if (not agrees(values, product)
                or product['nutrition_per'] not in ('unknown', proof['nutrition_per'])
                or (product['service'] == 'ozon_fresh' and any(product.get(k) in (None, '') for k in METRICS))):
            conflicts[product['service']] += 1
            continue
        if product['nutrition_source'] == 'product' and product['nutrition_per'] == proof['nutrition_per']:
            continue
        for metric, value in values.items():
            if product.get(metric) in (None, ''):
                product[metric] = value
        product.update(nutrition_per=proof['nutrition_per'], nutrition_source='product')
        updated[product['service']] += 1
        products.add(key[:2])
    return {'new_offers': dict(updated), 'conflicting_offers': dict(conflicts),
            'new_skus': dict(Counter(service for service, _ in products)),
            'unmatched_evidence': len(index.keys() - matched)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--evidence', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error('Write to a separate catalog to retain the original snapshot.')
    catalog = json.loads(args.input.read_text(encoding='utf-8-sig'))
    evidence = json.loads(args.evidence.read_text(encoding='utf-8'))['cards']
    report = apply_evidence(catalog, evidence)
    if report['unmatched_evidence']:
        parser.error(f"Evidence does not match the catalog: {report}")
    with NamedTemporaryFile('w', encoding='utf-8', dir=args.output.parent,
                            delete=False, newline='\n') as output:
        temporary = Path(output.name)
        try:
            json.dump(catalog, output, ensure_ascii=False, separators=(',', ':'))
            output.close()
            temporary.replace(args.output)
        finally:
            temporary.unlink(missing_ok=True)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
