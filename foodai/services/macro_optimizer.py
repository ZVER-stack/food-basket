"""Whole-package MILP with independently checked consumed quantities and nutrition.

No LLM arithmetic, inferred densities, serving weights or missing nutrients.
Candidate selection is bounded and explicitly does not prove a catalog-wide optimum.
"""
from collections import defaultdict
from dataclasses import asdict
from decimal import Decimal, ROUND_CEILING
import math
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pulp

from foodai.models import jsonable, number
from foodai.services.matching import normalized, brand_key
from foodai.services.nutrition import METRICS, BASES, calculate_nutrition
from foodai.services.pricing import package_count
from foodai.services.substitutions import admissibility
from foodai.services.food_rules import is_chocolate,analogue_traits_errors
from foodai.services.practical_quantities import constrain_portion,checked_portion,POLICY


def solve_bounded(problem, time_limit):
    """CBC's internal clock alone cannot bound stalled native processes.

    Use serial CBC and an OS wall timeout; only read its standard MPS solution
    through PuLP's parser. Never patch global Popen or trust a partial result
    without the independent Decimal checks below.
    """
    solver = pulp.PULP_CBC_CMD(msg=False)
    if not solver.available():
        raise RuntimeError('CBC unavailable')
    with TemporaryDirectory(prefix='foodai_macros_') as folder:
        model, solution = Path(folder) / 'model.mps', Path(folder) / 'solution.sol'
        variables, var_names, con_names, _ = problem.writeMPS(str(model), rename=1)
        command = [solver.path, str(model), '-sec', str(time_limit), '-timeMode', 'elapsed',
                   '-branch', '-printingOptions', 'all', '-solution', str(solution)]
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=time_limit + 3,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        if result.returncode or not solution.is_file():
            raise RuntimeError('CBC did not produce a solution')
        status, values, _, _, _, sol_status = solver.readsol_MPS(
            str(solution), problem, variables, var_names, con_names)
        problem.assignVarsVals(values)
        problem.assignStatus(status, sol_status)


def verified_macros(product):
    if (product.get('nutrition_source') != 'product'
            or BASES.get(product.get('nutrition_per')) != product.get('package_unit')):
        return False
    try:
        values = [number(product[k]) for k in METRICS]
        return (all(0 <= v <= (1000 if k == 'kcal' else 100) for k, v in zip(METRICS, values))
                and sum(values[1:]) <= 110 and values[0] > 0)
    except (ValueError, KeyError, TypeError):
        return False


def preserve_original(product):
    # Retail order increments for variable-weight offers are not published in
    # this export. Preserve the observed quantity, not invented gram-sized packs.
    return not verified_macros(product) or product.get('price_basis') == 'kg'


def role(product):
    """Food use, never just the largest nutrient in an arbitrary product."""
    name = normalized(product['name'])
    category = normalized(product.get('category', ''))
    if re.search(r'корм|для собак|для кошек|бытовая|космет', name + ' ' + category):
        return None
    if re.search(r'^масло\s+(?:сливоч|оливков|подсолнеч|растит|рапсов|льнян|кокосов|топлен)|^масло гхи', name):
        return 'fat'
    if re.search(r'готовая еда|колбас|деликатес|конструктор готовых|детское питание|консерв|пресерв', category):
        return None
    # Promotional categories (e.g. "ЗОЖ") can hide raw cuts. An explicit
    # animal, cut and chilled/frozen state in the title supply that evidence;
    # a meat-flavoured snack or prepared recipe still must not enter this group.
    raw_title = (re.search(r'\b(?:стейк|филе|грудк|гуляш|ребр)\w*', name)
                 and re.search(r'говяж|говядин|свин|баран|теля|индей|цыплен|куриц|курин|утк|утен|лосос|минтай|треск|тунц|тунец', name)
                 and re.search(r'охлажд|заморож|замороз', name))
    if ((re.search(r'мясо|птица|рыба|морепродукт', category) or raw_title)
            and re.search(r'стейк|филе|грудк|говядин|говяж|свин|гуляш|ребр|индейк|цыплен|куриц|лосос|минтай|треск', name)
            and not re.search(r'марин|соус|солен|копчен|жарен|запеч|варен|паниров|котлет|фарш|кляр|консерв|сушен|снек|пельмен|сосиск|томлен|тушен|фрикадел|биточ|колбас|купат|кнел|рулет|бифштекс|икра|риет|равиол|манты|гедза|хинкал|сакеттин|хлопья|в масле|в заливке|палочк|нерыба|веган|имитац|вкусом|шоколад', name)):
        return 'raw_protein'
    if re.search(r'^творог\b', name) and not re.search(r'ванил|изюм|ягод|черник|клубник|шоколад|десерт|сливками', name):
        return 'curd'
    if re.search(r'^йогурт\b|^биойогурт\b', name):
        return 'yogurt'
    if re.search(r'^молоко\b', name):
        return 'milk'
    if re.search(r'^яйц', name):
        return 'eggs'
    if re.search(r'крупа|^рис\b|греч|макарон|спагетти|пенне', name) and not re.search(r'готов|варен|молоч|каша|суп', name + ' ' + category):
        return 'starch'
    if re.search(r'овощи|овощная', category) and not re.search(r'салат|маринов|солен|соус|суп', name):
        return 'vegetables'
    if re.search(r'фрукты|ягоды', category) and not re.search(r'сушен|цукат|десерт|сироп|орех', name):
        return 'fruit'
    return None


def original_lines(state, catalog):
    store = state['baseline']['basket']['storefront_id']
    selected = {r['requirement_id']: r['sku'] for r in state['baseline']['selections']}
    lines = []
    for req in state['requirements']:
        p = state.get('receipt_products', {}).get(req['id']) or catalog.get_product_details(selected[req['id']], store, state['zone_id'])
        qty = number(req['quantity'])
        unit = req['unit']
        if unit == 'pack':
            qty *= number(p['package_qty'])
            unit = p['package_unit']
        lines.append({'requirement': req, 'product': p, 'quantity': qty, 'unit': unit,
                      'role': role(p) or 'same:' + req['id']})
    return lines


def nutrient_bounds(totals, options, constraints):
    tolerance = number(options.get('tolerance_pct', '5'))
    if not 0 <= tolerance <= 20:
        raise ValueError('Допуск КБЖУ должен быть от 0 до 20%.')
    bounds = {}
    for metric in METRICS:
        target = number(totals[metric])
        lower = target * (1 - tolerance / 100)
        upper = target * (1 + tolerance / 100)
        if metric == 'protein':
            lower = target
        limits = constraints.get('nutrition_limits', {}).get(metric, {})
        bounds[metric] = {'min': max(lower, number(limits.get('min', lower))),
                          'max': min(upper, number(limits.get('max', upper)))}
    return bounds


def candidate_allowed(product, group, source_lines, constraints, cross_products=True, receipt_original=False):
    if (not product['available'] and not receipt_original) or preserve_original(product):
        return False
    if is_chocolate(product['name']) and not any(s['product']['sku'] == product['sku'] for s in source_lines):
        return False
    if any(brand_key(b) and (brand_key(b) == brand_key(product.get('brand', ''))
           or brand_key(b) in brand_key(product['name'])) for b in constraints.get('exclude_brands', [])):
        return False
    # Check verified composition restrictions through the existing shared guard.
    dummy = {'id': '_candidate', 'query': '', 'unit': product['package_unit']}
    if admissibility(dummy, product, {k: constraints[k] for k in ('allergens', 'vegetarian') if k in constraints}):
        return False
    if group == 'fat' and not any(line['role'] == 'fat' for line in source_lines):
        return True
    for source in source_lines:
        if source['role'] != group or source['unit'] != product['package_unit']:
            continue
        req = source['requirement']
        if analogue_traits_errors(source['product'],product):
            continue
        if group == 'raw_protein' and cross_products:
            # Cross-species/form changes are explicit in the confirmation UI;
            # freshness and other user-stated properties still apply.
            text = normalized(product['name'] + ' ' + product.get('category', ''))
            query = normalized(req['query'])
            if 'охлажд' in query and 'охлажд' not in text:
                continue
            if ('заморож' in query or 'зам.' in query) and not re.search(r'заморож|зам\.', text):
                continue
            if req.get('brand_locked') and brand_key(req.get('brand', '')) != brand_key(product.get('brand', '')):
                continue
            if any(brand_key(b) and (brand_key(b) == brand_key(product.get('brand', ''))
                   or brand_key(b) in brand_key(product['name'])) for b in req.get('exclude_brands', [])):
                continue
            if any(normalized(t) not in text for t in req.get('required_terms', [])):
                continue
            if any(normalized(t) in text for t in req.get('exclude_terms', [])):
                continue
            return True
        local = dict(constraints, locked_ids=[])
        if not admissibility(req, product, local, source['product'],allow_species_change=cross_products):
            return True
    return False


def optimize_macros(catalog, state, options=None, time_limit=12):
    source = original_lines(state, catalog)
    if any(preserve_original(line['product']) for line in source):
        from foodai.services.partial_macros import optimize_preserving_unknown
        return optimize_preserving_unknown(catalog, state, options, time_limit, source)
    return _optimize_verified(catalog, state, options, time_limit)


def _optimize_verified(catalog, state, options=None, time_limit=12):
    options = dict(options or {})
    source = original_lines(state, catalog)
    missing = [line['product']['name'] for line in source if not verified_macros(line['product'])]
    if missing:
        return {'status': 'missing_nutrition', 'missing': list(dict.fromkeys(missing))}
    nutrition = calculate_nutrition([{'product': s['product'], 'quantity': s['quantity'], 'unit': s['unit']} for s in source])
    bounds = nutrient_bounds(nutrition['totals'], options, state['constraints'])
    if any(v['min'] > v['max'] for v in bounds.values()):
        return jsonable({'status': 'infeasible', 'baseline_nutrition': nutrition, 'bounds': bounds, 'stores': []})
    baseline_total = number(state['baseline']['basket']['total'])
    budget = number(options.get('budget') or baseline_total)
    if budget <= 0:
        raise ValueError('Бюджет должен быть положительным.')
    constraints = dict(state['constraints'])
    constraints['locked_ids'] = list(set(constraints.get('locked_ids', [])) | {
        s['requirement']['id'] for s in source if is_chocolate(s['product']['name'])})
    allowed_groups = {s['role'] for s in source}
    cross_products = options.get('cross_products', True)
    practical = options.get('practical_quantities',False)
    if 'raw_protein' in allowed_groups and cross_products:
        allowed_groups.add('fat')
    source_amounts = defaultdict(Decimal)
    source_products = {s['product']['sku']: s['product'] for s in source}
    fixed = defaultdict(Decimal)
    for s in source:
        source_amounts[s['role'], s['unit']] += s['quantity']
        if s['requirement']['id'] in constraints.get('locked_ids', []):
            fixed[s['product']['sku']] += s['quantity']
    reports = []
    for store in catalog.storefronts(state['zone_id']):
        receipt_scope = state.get('receipt_scope')
        if receipt_scope and (store != receipt_scope['storefront_id']
                              or store.split(':')[0] != receipt_scope['service']):
            continue
        if fixed and store != state['baseline']['basket']['storefront_id']:
            reports.append({'storefront_id': store, 'status': 'locked_store', 'candidate_count': 0})
            continue
        grouped = defaultdict(list)
        for raw in catalog.by_zone[state['zone_id']]:
            if raw.storefront_id != store or raw.available is not True or raw.sku in state.get('preserved_skus', []):
                continue
            p = jsonable(asdict(raw))
            group = role(p)
            groups = [group] if group in allowed_groups else [s['role'] for s in source if s['role'].startswith('same:')]
            for group in groups:
                if group and candidate_allowed(p, group, source, constraints, cross_products):
                    grouped[group].append(p)
        # Retain exact source products as a feasible fallback, including special
        # foods without a cross-product role. Restrictions still apply.
        if store == state['baseline']['basket']['storefront_id']:
            for s in source:
                original = s['product']
                receipt = s['requirement']['id'] in state.get('receipt_products', {})
                local = (original['zone_id'] == state['zone_id'] and original['storefront_id'] == store
                         and original['available'] is True)
                if (local or receipt) and candidate_allowed(original, s['role'], source, constraints, cross_products, receipt):
                    p = dict(original)
                    if receipt:
                        row = next(l for l in state['baseline']['basket']['lines'] if l['sku'] == p['sku'])
                        p.update(price_rub=str(number(row['subtotal']) / number(row['packages'])),
                                 receipt_original=True, receipt_max_packages=row['packages'])
                    grouped[s['role']].append(p)
        pool = {}
        for group, products in grouped.items():
            by_price = sorted(products, key=lambda p: (number(p['price_rub']) / number(p['package_qty']), p['sku']))
            by_pack = sorted(products, key=lambda p: (number(p['price_rub']), p['sku']))
            for p in by_price[:30] + by_pack[:30] + [p for p in products if p['sku'] in source_products]:
                pool[p['sku']] = (p, group)
        if not pool:
            reports.append({'storefront_id': store, 'status': 'no_verified_candidates', 'candidate_count': 0})
            continue
        problem = pulp.LpProblem('foodai_macros', pulp.LpMinimize)
        used, packages, chosen = {}, {}, {}
        for i, (sku, (p, group)) in enumerate(sorted(pool.items())):
            size = number(p['package_qty'])
            group_qty = source_amounts.get((group, p['package_unit']), Decimal(0))
            cap = group_qty * 2
            if group == 'fat' and not group_qty:
                cap = min(50, max(5, number(nutrition['totals']['fat']) * 2))
            if not cap:
                continue
            cap = max(cap, fixed.get(sku, 0))
            if p.get('receipt_original'):
                # The photo establishes the original quantity, not additional
                # stock in a zone absent from the archived catalog.
                cap = min(cap, size * number(p['receipt_max_packages']))
            q = pulp.LpVariable('q_' + str(i), 0, float(cap), cat='Continuous' if practical else 'Integer')
            n = pulp.LpVariable('n_' + str(i), 0, math.ceil(cap / size), cat='Integer')
            z = pulp.LpVariable('z_' + str(i), cat='Binary')
            used[sku], packages[sku], chosen[sku] = q, n, z
            problem += q <= float(size) * n
            problem += q <= float(cap) * z
            problem += q >= (1 if p['package_unit'] == 'pcs' else min(5, float(cap))) * z
            problem += n <= math.ceil(cap / size) * z
            if p.get('receipt_original'):
                problem += n <= p['receipt_max_packages']
            if practical:
                original_qty=sum((s['quantity'] for s in source if s['product']['sku']==sku),Decimal(0))
                constrain_portion(problem,i,q,n,z,p,group,cap,original_qty)
            if sku in fixed:
                original_qty = sum(s['quantity'] for s in source if s['product']['sku'] == sku)
                if fixed[sku] == original_qty:
                    problem += q == float(fixed[sku])
                else:
                    problem += q >= float(fixed[sku])
        if any(sku not in used for sku in fixed):
            reports.append({'storefront_id': store, 'status': 'locked_unavailable', 'candidate_count': len(pool)})
            continue
        cost = pulp.lpSum(float(number(pool[k][0]['price_rub'])) * n for k, n in packages.items())
        problem += cost
        problem += cost <= float(min(budget, baseline_total))
        problem += pulp.lpSum(chosen.values()) <= len(source) + 2
        for metric, limits in bounds.items():
            total = pulp.lpSum(float(number(pool[k][0][metric]) / 100) * q for k, q in used.items())
            problem += total >= float(limits['min'])
            problem += total <= float(limits['max'])
        for (group, unit), qty in source_amounts.items():
            terms = [q for k, q in used.items() if pool[k][1] == group and pool[k][0]['package_unit'] == unit]
            problem += pulp.lpSum(terms) >= float(qty / 2)
            problem += pulp.lpSum(terms) <= float(qty * 2)
        try:
            solve_bounded(problem, time_limit)
        except subprocess.TimeoutExpired:
            reports.append({'storefront_id': store, 'status': 'not_solved', 'candidate_count': len(pool)})
            continue
        except (pulp.PulpSolverError, OSError, RuntimeError):
            reports.append({'storefront_id': store, 'status': 'solver_unavailable', 'candidate_count': len(pool)})
            continue
        feasible = problem.sol_status in (pulp.LpSolutionOptimal, pulp.LpSolutionIntegerFeasible)
        if not feasible:
            status = 'infeasible' if problem.status == pulp.LpStatusInfeasible else 'not_solved'
            reports.append({'storefront_id': store, 'status': status, 'candidate_count': len(pool)})
            continue
        lines = []
        for sku, q in used.items():
            raw_q = q.value()
            if raw_q is None or raw_q < 0.5:
                continue
            p, group = pool[sku]
            if practical:
                original_qty=sum((s['quantity'] for s in source if s['product']['sku']==sku),Decimal(0))
                qty=checked_portion(raw_q,p,group,original_qty)
            else:
                qty=Decimal(round(raw_q)) if abs(raw_q-round(raw_q))<=1e-5 else None
            if qty is None:
                lines=[]
                break
            count = package_count(qty, p['package_qty'], p['package_unit'])
            lines.append({'product': p, 'sku': sku, 'quantity': qty, 'unit': p['package_unit'],
                          'packages': count, 'subtotal': count * number(p['price_rub']),
                          'leftover': count * number(p['package_qty']) - qty, 'role': group})
        after = calculate_nutrition(lines)
        actual = sum((line['subtotal'] for line in lines), Decimal(0))
        eps = Decimal('0.000001')
        valid = bool(lines) and actual <= min(budget, baseline_total)
        valid &= all(after['totals'][m] is not None and b['min'] - eps <= number(after['totals'][m]) <= b['max'] + eps for m, b in bounds.items())
        for sku, qty in fixed.items():
            consumed = sum((l['quantity'] for l in lines if l['sku'] == sku), Decimal(0))
            total_original = sum(s['quantity'] for s in source if s['product']['sku'] == sku)
            valid &= consumed == qty if qty == total_original else consumed >= qty
        for (group, unit), qty in source_amounts.items():
            consumed = sum((l['quantity'] for l in lines if l['role'] == group and l['unit'] == unit), Decimal(0))
            valid &= qty / 2 <= consumed <= qty * 2
        reports.append({'storefront_id': store, 'status': 'verified' if valid else 'verification_failed',
            'candidate_count': len(pool), 'solver_optimal': problem.status == pulp.LpStatusOptimal and problem.sol_status == pulp.LpSolutionOptimal,
            **({'total': actual, 'lines': lines, 'nutrition': after, 'saving': baseline_total - actual} if valid else {})})
    successful = [r for r in reports if r['status'] == 'verified' and r['saving'] > 0]
    best = min(successful, key=lambda r: (r['total'], r['storefront_id'])) if successful else None
    status = 'ok' if best else 'no_saving'
    if not any(r['status'] == 'verified' for r in reports) and any(
            r['status'] in ('solver_unavailable', 'not_solved', 'verification_failed') for r in reports):
        status = 'calculation_failed'
    return jsonable({'status': status, 'best': best, 'stores': reports,
                     'baseline_nutrition': nutrition, 'bounds': bounds, 'options': options,
                     'scope': 'verified_shortlist', 'quantity_step': POLICY if practical else '1 g/ml/pcs'})
