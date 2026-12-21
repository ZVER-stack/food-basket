"""Recover an explicit nutrition basis retained in the pinned Ozon snapshot.

Generic numeric CSV columns and serving characteristics are not evidence of
100 g/ml. Accept only a complete explicit table agreeing with the saved values.
Mixed products, old/new recipes, ranges and contradictory sources stay unknown.
"""
from html import unescape
import re

from foodai.models import number

METRICS=('kcal','protein','fat','carbs')
NUMBER=r'\d+(?:[.,]\d+)?'
FOOD_HEADER=re.compile(r'\bпищев\w*\s*ценност\w*',re.I)
BASIS=re.compile(r'\b(?:на|в)\s*100\s*(мл|г(?:р(?:амм\w*)?)?)\b',re.I)
LABELS={'protein':r'белки|белков|белок|белка',
        'fat':r'жиры|жиров|жир|жира',
        'carbs':r'углеводы|углеводов|углевод|углевода'}


def valid(values):
    try:
        nums={k:number(values[k]) for k in METRICS}
        return (all(0<=v<=(1000 if k=='kcal' else 100) for k,v in nums.items())
                and sum(nums[k] for k in ('protein','fat','carbs'))<=110)
    except (ValueError,TypeError,KeyError):
        return False


def agrees(values,raw):
    try:
        return all(raw.get(k) in (None,'') or number(values[k])==number(raw[k]) for k in METRICS)
    except (ValueError,TypeError):
        return False


def from_characteristics(raw):
    extra=raw.get('extra') or {}
    if not isinstance(extra,dict):
        return None
    table=extra.get('product_characteristics') or {}
    if not isinstance(table,dict):
        return None
    found={};units=set();proof={}
    for title,items in table.items():
        if not isinstance(title,str):
            continue
        key=next((k for k,label in LABELS.items() if re.match(r'^(?:'+label+r')\b',title,re.I)),None)
        if re.match(r'^энергетическ\w*\s+ценност\w*',title,re.I):key='kcal'
        measure=re.search(r',\s*(ккал|г)\s*/\s*100\s*(мл|г)\s*$',title,re.I)
        if not key or not measure or measure[1].lower()!=('ккал' if key=='kcal' else 'г'):
            continue
        if (key in found or not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],str)
                or not re.fullmatch(NUMBER,items[0].strip())):
            return None
        units.add('100_ml' if measure[2].lower()=='мл' else '100_g')
        found[key]=str(number(items[0]));proof[title]=items
    if set(found)!=set(METRICS) or len(units)!=1 or not valid(found) or not agrees(found,raw):
        return None
    return {'values':found,'nutrition_per':units.pop(),'source':'product_characteristics','evidence':proof}


def from_description(raw):
    if not isinstance(raw.get('description'),str):
        return None
    text=unescape(re.sub(r'<[^>]*>',' ',raw['description'])).replace('\xa0',' ')
    headers=list(FOOD_HEADER.finditer(text))
    if len(headers)!=1:
        return None
    start=headers[0].start();head=text[start:start+160]
    first_value=re.search(r'\b(?:белки|белков|белок|жиры|жиров|жир|углеводы|углеводов)\b|'+NUMBER+r'\s*ккал',head,re.I)
    if first_value:
        head=head[:first_value.start()]
    basis=BASIS.search(head)
    if not basis:
        return None
    block=text[start:start+900]
    bases={'100_ml' if m[1].lower()=='мл' else '100_g' for m in BASIS.finditer(block)}
    if len(bases)!=1 or re.search(r'порци|стар\w*\s+состав|нов\w*\s+состав|не\s+(?:менее|более)',block,re.I):
        return None
    values={}
    for key,label in LABELS.items():
        matches=list(re.finditer(r'\b(?:'+label+r')\b\s*[:\-–—]?\s*('+NUMBER+r')',block,re.I))
        if len(matches)!=1:
            return None
        m=matches[0]
        if re.match(r'\s*(?:[\-–—/]\s*\d|до\b)',block[m.end():],re.I):
            return None
        values[key]=str(number(m[1]))
    kcal=list(re.finditer(r'('+NUMBER+r')\s*ккал\b',block,re.I))
    calories={str(number(m[1])) for m in kcal}
    if len(calories)!=1:
        return None
    values['kcal']=calories.pop()
    # Do not silently fill missing zeros or overwrite a disagreement between
    # the description and numeric columns (different recipes are common).
    if (any(raw.get(k) in (None,'') for k in METRICS)
            or not valid(values) or not agrees(values,raw)):
        return None
    return {'values':values,'nutrition_per':bases.pop(),'source':'product_description','evidence':block}


def confirmed_nutrition(raw):
    extra=raw.get('extra') or {}
    if isinstance(extra,str):
        import json
        try:extra=json.loads(extra)
        except (ValueError,TypeError):return None
        raw=dict(raw,extra=extra)
    characteristics=from_characteristics(raw)
    description=from_description(raw)
    if characteristics and description and (any(number(characteristics['values'][k])!=number(description['values'][k]) for k in METRICS)
            or characteristics['nutrition_per']!=description['nutrition_per']):
        return None
    return characteristics or description


def apply_ozon_nutrition(product,raw):
    # Snapshot product payloads omit service; the Ozon importer supplies that
    # authenticated source context. An explicit different service is rejected.
    if (product.get('service')!='ozon_fresh' or raw.get('service') not in (None,'','ozon_fresh')
            or str(raw.get('product_id',''))!=str(product.get('sku',''))):
        return None
    proof=confirmed_nutrition(raw)
    if proof and not agrees(proof['values'],product):
        return None
    if proof:
        # Retain exact published decimals when the numeric columns already
        # agree. Explicit characteristics may fill genuinely absent columns.
        for key,value in proof['values'].items():
            if product.get(key) in (None,''):
                product[key]=value
        product.update(nutrition_per=proof['nutrition_per'],nutrition_source='product')
    return proof
