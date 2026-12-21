"""Receipt arithmetic distinguishes measured kg from counted retail packages."""
from decimal import ROUND_HALF_UP
from foodai.models import number


def weighted(row):
    return row.get('price_basis') == 'kg'


def price_count(row):
    value = row.get('weight_g') if weighted(row) else row.get('packs')
    return None if value in (None, '') else number(value) / (1000 if weighted(row) else 1)


def row_total(row):
    if row.get('line_total') not in (None, ''):
        return number(row['line_total'])
    count = price_count(row)
    if not row.get('unit_price') or count is None:
        return number(0)
    cost = number(row['unit_price']) * count
    return cost.quantize(number('0.01'), rounding=ROUND_HALF_UP) if weighted(row) else cost
