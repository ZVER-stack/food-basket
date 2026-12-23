"""Explicit price-only mode. Never claims to preserve unverified nutrients."""
from dataclasses import asdict
from copy import deepcopy
from collections import Counter
from decimal import Decimal
import re

from foodai.models import jsonable, number
from foodai.services.cart_identity import ANIMALS
from foodai.services.matching import normalized
from foodai.services.macro_optimizer import original_lines
from foodai.services.pricing import package_count, calculate_basket
from foodai.services.substitutions import admissibility, family
from foodai.services.food_rules import is_chocolate, dairy_flavours


def optimize_price(catalog, state, options):
    scope = state.get('receipt_scope') or state['baseline']['basket']; store = scope['storefront_id']; zone = state['zone_id']
    choices, explanations = [], []
    originals = original_lines(state, catalog)
    counts = Counter(s['product']['sku'] for s in originals)
    # This mode is explicitly selected without nutrition guarantees. A real
    # catalog card does not need KBJU to compare checkout prices. Receipt-only
    # evidence and variable-weight offers still cannot invent replacement stock
    # or retail order increments; chocolate keeps its permanent lock.
    frozen_skus = {s['product']['sku'] for s in originals
                   if (s['product'].get('receipt_only') and (not family(s['product']['name']) or counts[s['product']['sku']] > 1)) or s['product'].get('price_basis')=='kg'
                   or s['requirement']['id'] in state['constraints'].get('locked_ids',[])
                   or is_chocolate(s['product']['name'])}
    fixed = [deepcopy(line) for line in state['baseline']['basket']['lines'] if line['sku'] in frozen_skus]
    if {line['sku'] for line in fixed} != frozen_skus:
        raise ValueError('Не найдена исходная стоимость сохраняемых товаров.')
    active = []
    for source in originals:
        req, original = source['requirement'], source['product']
        if original['sku'] in frozen_skus:
            explanations.append({'before': original, 'after': original, 'quantity': req['quantity'], 'unit': req['unit']})
            continue
        valid = []
        for raw in catalog.by_zone[zone]:
            if raw.storefront_id != store or raw.available is not True:
                continue
            p = jsonable(asdict(raw))
            if p.get('price_basis') == 'kg':
                continue
            if admissibility(req, p, state['constraints'], original):
                continue
            if (re.search(r'йогурт|творог|сырок|кефир',normalized(original['name']))
                    and dairy_flavours(original['name'])!=dairy_flavours(p['name'])):
                continue
            if any(re.search(a, normalized(original['name'])) and not re.search(a, normalized(p['name'])) for a in ANIMALS):
                continue
            if not family(original['name']):
                head = re.search(r'[а-яa-z]{3,}', normalized(original['name']))
                if head and head[0][:5] not in normalized(p['name']):
                    continue
            count = package_count(req['quantity'], p['package_qty'], req['unit'], p['package_unit'])
            cost = count * number(p['price_rub'])
            valid.append((cost, p['sku'], p))
        if original.get('receipt_only') and (not valid or min(v[0] for v in valid) >=
                package_count(req['quantity'], original['package_qty'], req['unit'], original['package_unit']) * number(original['price_rub'])):
            if original['sku'] not in {line['sku'] for line in fixed}:
                fixed.extend(deepcopy(line) for line in state['baseline']['basket']['lines'] if line['sku'] == original['sku'])
            explanations.append({'before': original, 'after': original, 'quantity': req['quantity'], 'unit': req['unit']})
            continue
        active.append(req)
        if valid:
            _, sku, product = min(valid, key=lambda x: (x[0], x[1]))
            choices.append({'requirement_id': req['id'], 'sku': sku})
            explanations.append({'before': original, 'after': product, 'quantity': req['quantity'], 'unit': req['unit']})
    basket = calculate_basket(active, choices, store, catalog, zone)
    if not active:
        basket['complete'] = state['baseline']['basket']['complete']
    basket['lines'] += fixed
    basket['total'] = number(basket['total']) + sum((number(line['subtotal']) for line in fixed), Decimal(0))
    budget = number(options.get('budget') or state['baseline']['basket']['total'])
    saving = number(state['baseline']['basket']['total']) - number(basket['total']) if basket['complete'] else None
    best = basket if basket['complete'] and saving > 0 and number(basket['total']) <= budget else None
    return jsonable({'status': 'ok' if best else 'no_saving', 'mode': 'price_only', 'nutrition_verified': False,
        'best': best, 'saving': saving if best else None, 'basket': basket, 'changes': explanations,
        'options': options, 'storefront_id': store, 'service': scope['service']})
