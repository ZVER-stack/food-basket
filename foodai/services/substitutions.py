"""Deterministic admissibility checks around model-proposed substitutions."""
import re
from decimal import Decimal, ROUND_HALF_UP
from foodai.models import number, jsonable
from foodai.services.matching import brand_key, normalized, matches_required_term, matches_ingredient
from foodai.services.nutrition import calculate_nutrition, compare_nutrition
from foodai.services.pricing import calculate_basket, compare_stores
from foodai.services.food_rules import is_chocolate,analogue_traits_errors,dairy_flavours
from foodai.services.cart_identity import ANIMALS

FAMILIES = {
    'chocolate': r'\bшоколад|\bchocolate\b',
    'curd': r'\bтворог\w*', 'yogurt': r'\bйогурт\w*',
    'sour_cream': r'\bсметан\w*', 'kefir': r'\b(?:био)?кефир\w*',
    'milk': r'\bмолок[оа]\b', 'egg': r'\bяйц\w*|\bяиц\b',
    'buckwheat': r'\bгреч\w*', 'rice': r'\bрис(?:а)?\b',
    'pasta': r'макарон|спагетти|пенне|фузилли',
    'cheese': r'\bсыр\b', 'bread': r'\bхлеб\w*|\bбатон\w*',
    'mince': r'\bфарш\w*', 'sausage': r'\bколбас\w*|\bсосиск\w*|\bсардельк\w*',
    'steak': r'\b(?:пеппер[- ]?)?стейк\w*|\b(?:pepper[- ]?)?steak\b',
    'chicken': r'куриц|курин|цыплен', 'turkey': r'индей',
    'fish': r'рыб|треск|лосос|горбуш|минта[йяюе]|тунец|тунц|скумбр',
}
ALLERGEN_LABELS = {'орехи', 'арахис', 'молоко', 'лактоза', 'яйца', 'глютен', 'соя',
                  'рыба', 'кунжут', 'ракообразные', 'моллюски', 'горчица', 'сельдерей', 'люпин', 'сульфиты'}


def family(text):
    text = normalized(text)
    return next((key for key, expression in FAMILIES.items() if re.search(expression, text)), None)


def food_state(product):
    text = normalized(product['name'] + ' ' + product.get('category', ''))
    if re.search(r'копчен', text):
        return 'smoked'
    if re.search(r'жарен|варен|тушен|готовая еда|готовое блюдо', text):
        return 'cooked'
    return 'ordinary'


def admissibility(requirement, product, constraints, original=None, storefront_id=None,allow_species_change=False):
    errors = []
    target_family = family(requirement['query'])
    if (target_family and family(product['name']) != target_family
            or not matches_ingredient(requirement['query'], product['name'], product.get('category', ''))):
        errors.append('Другой вид продукта')
    requested_name = normalized(requirement['query'])
    source_name = normalized(original['name']) if original else requested_name
    candidate_name = normalized(product['name'])
    if not matches_ingredient(requirement['query'], product['name'], product.get('category', '')):
        errors.append('Не соответствует виду запрошенного продукта')
    if target_family == 'steak':
        if re.search(r'пеппер|pepper', requested_name) and not re.search(r'пеппер|pepper', candidate_name):
            errors.append('Не подтверждён запрошенный вид стейка')
        for meat in ANIMALS:
            if re.search(meat,source_name) and not re.search(meat,candidate_name):
                errors.append('Не подтверждён вид мяса')
        if re.search(r'охлажд|\bохл\b', requested_name) and not re.search(
                r'охлажд|\bохл\b', candidate_name + ' ' + normalized(product.get('category', ''))):
            errors.append('Не подтверждено охлаждённое состояние')
    if original is None and target_family in ('curd', 'yogurt') and not re.search(r'детск|агуш|фрутонян|месяц', requested_name):
        if re.search(r'детск|агуш|фрутонян|с\s+\d+\s+месяц', candidate_name + ' ' + normalized(product.get('category', ''))):
            errors.append('Детское питание отличается от обычного продукта')
    if target_family in ('chicken', 'turkey'):
        for form in ('филе', 'грудк', 'фарш', 'бедр', 'крыл'):
            if form in source_name and form not in candidate_name:
                errors.append('Часть птицы или форма продукта отличаются')
        if 'филе' in requested_name and 'филе' not in candidate_name:
            errors.append('Нужно именно филе')
    if target_family == 'milk':
        for form in ('сгущен', 'сухое', 'растительн', 'миндаль', 'кокос', 'овсян', 'соев'):
            if (form in source_name) != (form in candidate_name):
                errors.append('Другой вид молочного продукта или напитка')
    if original:
        errors += analogue_traits_errors(original,product)
        source_animals={a for a in ANIMALS if re.search(a,source_name)}
        if not allow_species_change and source_animals and source_animals!={a for a in ANIMALS if re.search(a,candidate_name)}:
            errors.append('Вид мяса или рыбы отличается')
        if target_family in ('yogurt','curd','kefir') and dairy_flavours(source_name)!=dairy_flavours(candidate_name):
            errors.append('Вкус продукта отличается')
        if is_chocolate(original['name']) and (product['sku'], product['storefront_id']) != (original['sku'], original['storefront_id']):
            errors.append('Шоколад сохраняется без замены')
        if requirement['id'] in constraints.get('locked_ids', []):
            if (product['sku'], product['storefront_id']) != (original['sku'], original['storefront_id']):
                errors.append('Позицию запрещено заменять')
        if food_state(product) != food_state(original):
            errors.append('Состояние продукта отличается: сырой/готовый/копчёный')
        if target_family == 'yogurt' and ('питьев' in candidate_name) != ('питьев' in source_name):
            errors.append('Вид йогурта отличается: питьевой/ложковый')
        if not target_family:
            same_category = normalized(original.get('category', '')) == normalized(product.get('category', ''))
            # A common retailer/brand or generic adjective is not a food type.
            visible=re.sub(r'\b(?:самокат|ozon|fresh|озон|фреш|из|лавки|вкусвилл)\b',' ',source_name)
            brand=normalized(original.get('brand') or '')
            if brand:visible=visible.replace(brand,' ')
            head=re.search(r'[а-яa-z]{3,}',visible)
            if not same_category or not head or head[0][:5] not in candidate_name:
                errors.append('Назначение аналога не подтверждено')
    if requirement['unit'] != 'pack' and product['package_unit'] != requirement['unit']:
        errors.append('Несовместимые единицы количества')
    for percent in re.findall(r'(\d+(?:[.,]\d+)?)\s*%', requirement['query']):
        wanted = number(percent)
        actual = [number(p) for p in re.findall(r'(\d+(?:[.,]\d+)?)\s*%', product['name'])]
        if wanted not in actual:
            errors.append('Не подтверждена требуемая жирность')
    if any(not matches_required_term(term, product['name']) for term in requirement.get('required_terms', [])):
        errors.append('Не выполнены свойства продукта')
    if any(normalized(term) in normalized(product['name']) for term in requirement.get('exclude_terms', [])):
        errors.append('В названии есть запрещённый признак')
    for brand in constraints.get('exclude_brands', []) + requirement.get('exclude_brands', []):
        if brand_key(brand) and (brand_key(product.get('brand', '')) == brand_key(brand)
                or brand_key(brand) in brand_key(product['name'])):
            errors.append('Запрещённый бренд')
    if requirement.get('brand_locked') and brand_key(product.get('brand', '')) != brand_key(requirement.get('brand', '')):
        errors.append('Бренд менять нельзя')
    # The current canonical catalog has no verified allergen or vegetarian flag.
    # Missing composition is not proof of safety; future catalog adapters may
    # supply these fields without changing the arithmetic or agent contracts.
    allergens = constraints.get('allergens', [])
    if allergens:
        declared = product.get('verified_allergens')
        requested = {normalized(a) for a in allergens}
        if not requested <= ALLERGEN_LABELS:
            errors.append('Нужно уточнить аллерген; неизвестная категория не считается безопасной')
        elif (not isinstance(declared, list) or any(not isinstance(a, str) or not a.strip() for a in declared)
              or not {normalized(a) for a in declared} <= ALLERGEN_LABELS):
            errors.append('Аллергены не подтверждены составом')
        else:
            declared = {normalized(v) for v in declared}
            # Broad "nuts" requests are treated conservatively; never infer
            # that a differently named nut is safe for this particular user.
            if requested & {'орехи', 'арахис'}:
                requested |= {'орехи', 'арахис'}
            if requested & declared:
                errors.append('Указан запрещённый аллерген')
    if constraints.get('vegetarian') and product.get('vegetarian') is not True:
        errors.append('Вегетарианский состав не подтверждён')
    return errors


def nutrition_for_basket(requirements, selections, storefront, catalog, zone):
    chosen = {row['requirement_id']: row['sku'] for row in selections}
    return calculate_nutrition([{'requirement_id': req['id'], 'quantity': req['quantity'],
        'unit': req['unit'], 'product': catalog.get_product_details(chosen[req['id']], storefront, zone)}
        for req in requirements if req['id'] in chosen
        and catalog.get_product_details(chosen[req['id']], storefront, zone)])


def savings_amount(before, after):
    original, proposed = number(before), number(after)
    if min(original, proposed) < 0:
        raise ValueError('Стоимость не может быть отрицательной')
    difference = original - proposed
    percent = ((difference / original * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
               if original else None)
    return jsonable({'rub': difference, 'percent': percent, 'is_saving': difference > 0})


def evaluate_savings(requirements, baseline, baskets, nutrition, constraints):
    checked = []
    for basket in baskets:
        result = dict(basket)
        errors = list(result.get('rejection_reasons', []))
        if result['complete']:
            errors += compare_nutrition(baseline['nutrition'], nutrition[result['storefront_id']], constraints)
        result['eligible'] = result['complete'] and not errors
        result['rejection_reasons'] = list(dict.fromkeys(errors))
        result['nutrition'] = nutrition.get(result['storefront_id'])
        result['saving'] = savings_amount(baseline['basket']['total'], result['total']) if result['complete'] else None
        checked.append(result)
    comparison = compare_stores(checked)
    better = [basket for basket in comparison['full'] if basket['saving']['is_saving']]
    return {'baseline': baseline, 'candidates': checked, 'comparison': comparison,
            'best': better[0] if better else None}
