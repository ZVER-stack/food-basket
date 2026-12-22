"""Optimize the verified part while keeping unknown products and their cost intact."""
from copy import deepcopy

from foodai.models import jsonable, number
from foodai.services.macro_optimizer import _optimize_verified, preserve_original


def optimize_preserving_unknown(catalog, state, options, time_limit, source):
    options = dict(options or {})
    basket = state['baseline']['basket']
    frozen_skus = {s['product']['sku'] for s in source if preserve_original(s['product'])}
    originals = {line['sku']: line for line in basket['lines']}
    frozen = {}
    for s in source:
        sku = s['product']['sku']
        if sku not in frozen_skus:
            continue
        if sku not in originals:
            return {'status': 'calculation_failed', 'best': None, 'stores': []}
        row = originals[sku]
        if sku not in frozen:
            frozen[sku] = {'product': deepcopy(s['product']), 'sku': sku,
                'quantity': number(0), 'unit': s['unit'], 'packages': row['packages'],
                'subtotal': number(row['subtotal']), 'leftover': number(row.get('leftover_qty', '0')),
                'role': 'unchanged', 'preserved': True}
        frozen[sku]['quantity'] += s['quantity']
    fixed_cost = sum((line['subtotal'] for line in frozen.values()), number(0))
    total = number(basket['total'])
    budget = min(number(options.get('budget') or total), total)
    if budget <= 0:
        raise ValueError('Бюджет должен быть положительным.')
    known = deepcopy(state)
    known['requirements'] = [r for r in known['requirements']
                             if any(s['requirement']['id'] == r['id'] and s['product']['sku'] not in frozen_skus for s in source)]
    ids = {r['id'] for r in known['requirements']}
    metadata = {'nutrition_scope': 'calculated_items', 'whole_basket_nutrition_complete': False,
                'unchanged_items': list(frozen.values()), 'options': options}
    # Absolute whole-basket bounds cannot be certified without those constants.
    # Preserve them rather than silently interpreting them as subset bounds.
    if not ids:
        return jsonable({'status':'no_saving','best':None,'stores':[],
                         'reason':'no_verified_nutrition',**metadata})
    if budget <= fixed_cost or state['constraints'].get('nutrition_limits'):
        return jsonable({'status': 'no_saving', 'best': None, 'stores': [], **metadata})
    known['baseline']['selections'] = [r for r in known['baseline']['selections'] if r['requirement_id'] in ids]
    known['baseline']['basket']['lines'] = [r for r in known['baseline']['basket']['lines'] if r['sku'] not in frozen_skus]
    known['baseline']['basket']['total'] = str(total - fixed_cost)
    known['receipt_products'] = {k: v for k, v in known.get('receipt_products', {}).items() if k in ids}
    known['preserved_skus'] = sorted(frozen_skus)
    # The unchanged SKU is still bought in the original storefront.
    known['receipt_scope'] = state.get('receipt_scope') or {
        'service': basket['service'], 'storefront_id': basket['storefront_id']}
    known_options = dict(options, budget=str(budget - fixed_cost))
    result = _optimize_verified(catalog, known, known_options, time_limit)
    touched = set()
    for candidate in result.get('stores', []) + ([result['best']] if result.get('best') else []):
        if id(candidate) in touched or candidate.get('status') != 'verified':
            continue
        touched.add(id(candidate))
        candidate['lines'] += deepcopy(list(frozen.values()))
        candidate['total'] = number(candidate['total']) + fixed_cost
        candidate['saving'] = total - candidate['total']
        candidate['nutrition_scope'] = 'calculated_items'
        assert candidate['total'] <= budget
        assert all(sum(number(line['quantity']) for line in candidate['lines'] if line['sku'] == sku) == original['quantity']
                   for sku, original in frozen.items())
    result.update(metadata)
    return jsonable(result)
