"""Shared arithmetic over published nutrition of actually used quantities.

No weight-per-egg, density, cooking yield or nutritional averages are invented.
Reference values may be supplied by participant 2 through the same product fields.
"""
from foodai.models import jsonable, number
from foodai.services.units import normalize_quantity

METRICS = ('kcal', 'protein', 'fat', 'carbs')
BASES = {'100_g': 'g', '100_ml': 'ml', '100_pcs': 'pcs'}


def calculate_nutrition(ingredients):
    known = {key: number(0) for key in METRICS}
    complete = {key: True for key in METRICS}
    lines = []
    for ingredient in ingredients:
        product = ingredient['product']
        qty, unit = normalize_quantity(ingredient['quantity'], ingredient['unit'])
        if unit == 'pack':
            qty *= number(product['package_qty'])
            unit = product['package_unit']
        basis_ok = (BASES.get(product.get('nutrition_per')) == unit
                    and product.get('nutrition_source') in ('product', 'reference'))
        values, missing = {}, []
        for key in METRICS:
            value = None
            if basis_ok and product.get(key) not in (None, ''):
                try:
                    per_100 = number(product[key])
                    if per_100 >= 0:
                        value = per_100 * qty / 100
                except (ValueError, TypeError):
                    pass
            if value is None:
                complete[key] = False
                missing.append(key)
            else:
                known[key] += value
            values[key] = value
        lines.append({'requirement_id': ingredient.get('requirement_id'), 'sku': product['sku'],
                      'quantity': qty, 'unit': unit, 'values': values, 'unknown': missing,
                      'source': product.get('nutrition_source', 'unknown'),
                      'reference': product.get('nutrition_source') == 'reference'})
    return jsonable({'totals': {key: known[key] if complete[key] else None for key in METRICS},
                     'known_totals': known, 'complete': complete, 'lines': lines,
                     'estimated': any(line['reference'] for line in lines)})


def compare_nutrition(before, after, constraints):
    """Unknown is never equal to zero or evidence that a constraint is satisfied."""
    errors = []
    for metric in METRICS:
        original, proposed = before['totals'][metric], after['totals'][metric]
        preserve = constraints.get('preserve_' + metric, False) or constraints.get('preserve_nutrition', False)
        limits = constraints.get('nutrition_limits', {}).get(metric, {})
        if not preserve and not limits:
            continue
        if proposed is None or (preserve and original is None):
            errors.append(f'{metric}: недостаточно подтверждённых данных')
            continue
        actual = number(proposed)
        if preserve and actual < number(original):
            errors.append(f'{metric}: значение уменьшилось')
        if constraints.get('preserve_nutrition') and actual > number(original):
            errors.append(f'{metric}: значение увеличилось')
        if 'min' in limits and actual < number(limits['min']):
            errors.append(f'{metric}: меньше допустимого')
        if 'max' in limits and actual > number(limits['max']):
            errors.append(f'{metric}: больше допустимого')
    return errors
