"""Keep a clearly read original item when no catalog card exists.

This is receipt evidence, never a new shop offer or an invented retailer SKU.
"""
import hashlib
import json
import re

from foodai.services.cart_identity import identifiable
from foodai.services.receipt_quantity import weighted, price_count, row_total


def source_candidate(row, zone, service, stores):
    if (row.get('sku') or row.get('uncertain') or re.search(r'\.{2,}|…', row['name'])
            or not identifiable(row['name']) or price_count(row) is None or price_count(row) <= 0
            or row_total(row) <= 0):
        return None
    if not weighted(row) and (not row.get('package_qty') or row.get('package_unit') not in ('g', 'ml', 'pcs')):
        return None
    if len(stores) != 1:
        return None
    fields = [service, row['name'].casefold(), row.get('package_qty'), row.get('package_unit'), row.get('price_basis')]
    internal = 'receipt_only:' + hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()[:24]
    product = {'sku': internal, 'service': service, 'storefront_id': stores[0], 'zone_id': zone,
        'name': row['name'], 'package_qty': '1000' if weighted(row) else row['package_qty'],
        'package_unit': 'g' if weighted(row) else row['package_unit'],
        'price_rub': str(row_total(row) / price_count(row)), 'available': None,
        'captured_at': '', 'brand': '', 'category': '', 'product_url': '',
        'nutrition_per': 'unknown', 'nutrition_source': 'unknown',
        'kcal': None, 'protein': None, 'fat': None, 'carbs': None,
        'price_basis': 'kg' if weighted(row) else 'package', 'receipt_only': True}
    return {'sku': internal, 'storefront_id': stores[0], 'catalog_zone': zone,
            'receipt_product': product, 'match_kind': 'receipt_only', 'local': False,
            'price_match': False, 'exact_sku': False, 'exact_name': False}
