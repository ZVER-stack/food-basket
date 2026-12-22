"""Enrich existing address-scoped offers from the pinned team source files."""
import argparse
from collections import Counter
import csv
import gzip
import io
import json
from pathlib import Path
import sqlite3
import zipfile

from foodai.enrich_catalog_nutrition import apply_evidence
from foodai.import_catalog import convert
from foodai.import_project_catalogs import zone_mapping
from foodai.import_team_catalogs import convert_vkusvill
from foodai.models import number
from foodai.services.ozon_nutrition import apply_ozon_nutrition, agrees


def refresh(source, snapshot, output):
    root = Path(__file__).resolve().parents[1]
    if source.resolve() == output.resolve():
        raise ValueError('Output must be separate from the existing catalog')
    catalog = json.loads(source.read_text(encoding='utf-8-sig'))
    index = {(p['service'], p['zone_id'], p['sku']): p for p in catalog['products']}
    changes = Counter()

    def update(candidate):
        key = candidate['service'], candidate['zone_id'], candidate['sku']
        original = index.get(key)
        if (not original or original['name'] != candidate['name'] or original['package_unit'] != candidate['package_unit']
                or number(original['price_rub']) != number(candidate['price_rub'])
                or original.get('product_url') != candidate.get('product_url')):
            return
        if candidate.get('price_basis') == 'kg':
            original.update(package_qty=candidate['package_qty'], price_basis='kg')
            changes['weighted_prices'] += 1
        elif number(original['package_qty']) != number(candidate['package_qty']):
            return
        if candidate.get('nutrition_per') != 'unknown' and agrees(candidate, original):
            original.update({key: candidate[key] for key in ('nutrition_per', 'nutrition_source', 'kcal', 'protein', 'fat', 'carbs')})
            changes[candidate['service']] += 1

    with zipfile.ZipFile(root / 'parsers/Samokat10.zip') as archive:
        name, = [name for name in archive.namelist() if name.endswith('.csv')]
        with io.TextIOWrapper(archive.open(name), encoding='utf-8-sig', newline='') as stream:
            for row in csv.DictReader(stream):
                try:
                    update(convert(row, 'samokat', row['zone_id'], row['parsed_at'], 'ordinary'))
                except (ValueError, KeyError, TypeError):
                    changes['samokat_skipped'] += 1
    mapping = zone_mapping(root / 'parsers/vkusvill/hexagons.csv', root / 'data/zones.geojson')
    with gzip.open(root / 'parsers/vkusvill/data/vkusvill_2026-12-01_shared_10_zones.csv.gz', 'rt', encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            try:
                zone = mapping[row['h3_index']]
                update(convert_vkusvill(row, zone))
            except (ValueError, KeyError, TypeError):
                changes['vkusvill_skipped'] += 1
    with sqlite3.connect(snapshot.resolve().as_uri() + '?mode=ro', uri=True) as db:
        for zone, stamp, payload in db.execute('SELECT h3,parsed_at,payload FROM zones'):
            for row in json.loads(payload):
                try:
                    candidate = convert(row, 'ozon_fresh', zone, stamp, 'ordinary')
                    apply_ozon_nutrition(candidate, row)
                    update(candidate)
                except (ValueError, KeyError, TypeError):
                    changes['ozon_skipped'] += 1
    evidence = json.loads((root / 'fixtures/nutrition_card_evidence.json').read_text(encoding='utf-8'))['cards']
    report = apply_evidence(catalog, evidence)
    catalog['nutrition_refresh'] = {'source_matches': dict(changes), 'card_evidence': report}
    temporary = output.with_suffix('.tmp')
    try:
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(catalog, stream, ensure_ascii=False, separators=(',', ':'))
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return catalog['nutrition_refresh']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(refresh(args.input, args.snapshot, args.output), ensure_ascii=False))
