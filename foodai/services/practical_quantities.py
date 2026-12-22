"""Convenient portions are solver constraints, never display-only rounding."""
from decimal import Decimal, ROUND_CEILING

import pulp

from foodai.models import number


POLICY = '10 g/ml; fats 5 g/ml; pcs 1; whole packages and unchanged source quantities exact'


def portion_step(product, group):
    return number(1 if product['package_unit']=='pcs' else 5 if group=='fat' else 10)


def constrain_portion(problem, index, q, packs, selected, product, group, cap, original_qty):
    step=portion_step(product,group);size=number(product['package_qty'])
    grid=pulp.LpVariable('portion_grid_'+str(index),0,int((cap/step).to_integral_value(rounding=ROUND_CEILING)),cat='Integer')
    whole=pulp.LpVariable('whole_packs_'+str(index),cat='Binary')
    original=pulp.LpVariable('original_portion_'+str(index),cat='Binary') if original_qty else 0
    maximum_packs=int((cap/size).to_integral_value(rounding=ROUND_CEILING))
    big=float(cap+size*maximum_packs)
    problem += whole+original <= selected
    # Either the amount is on the kitchen grid, all bought packs are used,
    # or the original SKU and its exact original amount are retained.
    problem += q-float(step)*grid <= big*(whole+original)
    problem += q-float(step)*grid >= -big*(whole+original)
    problem += q-float(size)*packs <= big*(1-whole)
    problem += q-float(size)*packs >= -big*(1-whole)
    if original_qty:
        problem += q-float(original_qty) <= big*(1-original)
        problem += q-float(original_qty) >= -big*(1-original)


def checked_portion(value, product, group, original_qty=Decimal(0)):
    """Recover exact Decimal amounts from CBC, rejecting arbitrary grams."""
    raw=number(value);step=portion_step(product,group);size=number(product['package_qty'])
    possibilities=[size*(raw/size).to_integral_value(),step*(raw/step).to_integral_value()]
    if original_qty:possibilities.insert(0,number(original_qty))
    return next((qty for qty in possibilities if qty>0 and abs(qty-raw)<=number('0.00001')),None)
