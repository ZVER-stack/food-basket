"""Student 4: whole-package checkout prices, never prorated consumption costs."""
from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_HALF_UP
from foodai.models import number, jsonable
from foodai.services.matching import matches_ingredient
from foodai.services.units import normalize_quantity


def package_count(required, package_qty, unit, package_unit=None, pantry=0):
    """Compatible physical units only; inventory is consumed before buying packs."""
    original_unit = unit
    package_unit = package_unit or unit
    required, unit = normalize_quantity(required, unit)
    if unit == 'pack':
        if number(pantry) != 0:
            raise ValueError('Для запасов укажите физическое количество, а не упаковки')
        return int(required)
    size, size_unit = normalize_quantity(package_qty, package_unit)
    if size_unit != unit or size_unit == 'pack':
        raise ValueError('Нельзя пересчитывать граммы, миллилитры и штуки друг в друга')
    stock = number(pantry)
    if stock < 0:
        raise ValueError('Запас не может быть отрицательным')
    if stock:
        stock, _ = normalize_quantity(stock, original_unit)
    return int((max(number(0), required - stock) / size).to_integral_value(rounding=ROUND_CEILING))


def offer_cost(requirement, product):
    if product.get('price_basis') == 'kg':
        return number(requirement['quantity']) / number(product['package_qty']) * number(product['price_rub'])
    return number(package_count(requirement['quantity'], product['package_qty'], requirement['unit'],
                                product['package_unit'])) * number(product['price_rub'])


def calculate_basket(requirements, selections, storefront_id, catalog, zone_id, pantry=None):
    normalized = []
    for row in requirements:
        qty, unit = normalize_quantity(row['quantity'], row['unit'])
        if not isinstance(row['id'], str) or not row['id'] or not str(row['query']).strip():
            raise ValueError('У позиции нужны идентификатор и название')
        normalized.append(dict(row, quantity=str(qty), unit=unit))
    needs = {r['id']: r for r in normalized}
    if len(needs) != len(requirements):
        raise ValueError('Повтор идентификатора позиции')
    selected = {}
    for choice in selections:
        key = choice['requirement_id']
        if key not in needs or key in selected:
            raise ValueError('Неизвестная или повторная позиция')
        selected[key] = str(choice['sku'])
    missing, grouped = [], defaultdict(list)
    for key, req in needs.items():
        product = catalog.get_product_details(selected.get(key), storefront_id, zone_id)
        if (storefront_id not in catalog.storefronts(zone_id)
                or not product or product['available'] is not True
                or not matches_ingredient(req['query'], product['name'], product.get('category', ''))
                or (req['unit'] == 'pack' and product.get('price_basis') == 'kg')
                or (req['unit'] != 'pack' and product['package_unit'] != req['unit'])):
            missing.append(req['query'])
            continue
        grouped[product['sku']].append((req, product))
    lines, total = [], number(0)
    for sku, values in grouped.items():
        product = values[0][1]
        size = number(product['package_qty'])
        price = number(product['price_rub'])
        if size <= 0 or price < 0:
            raise ValueError('Неверные фасовка или цена')
        packs_requested = sum((number(req['quantity']) for req, _ in values if req['unit'] == 'pack'), number(0))
        quantity = sum((number(req['quantity']) for req, _ in values if req['unit'] != 'pack'), number(0))
        inventory = (pantry or {}).get(sku, {})
        stock = number(0)
        if inventory:
            if number(inventory['quantity']) == 0:
                _, stock_unit = normalize_quantity(1, inventory['unit'])
            else:
                stock, stock_unit = normalize_quantity(inventory['quantity'], inventory['unit'])
            if stock_unit != product['package_unit']:
                raise ValueError('Единицы запаса и товара не совпадают')
        shortage = max(number(0), quantity - stock)
        weighted = product.get('price_basis') == 'kg'
        if weighted and packs_requested:
            raise ValueError('Для весового товара укажите вес, а не упаковки')
        packs = shortage / size if weighted else int(packs_requested + (shortage / size).to_integral_value(rounding=ROUND_CEILING))
        subtotal = packs * price
        if weighted:
            subtotal = subtotal.quantize(number('0.01'), rounding=ROUND_HALF_UP)
        total += subtotal
        lines.append({'queries': [r['query'] for r, _ in values], 'sku': sku,
                      'name': product['name'], 'package_qty': product['package_qty'],
                      'package_unit': product['package_unit'], 'packages': packs,
                      'package_price': product['price_rub'], 'subtotal': subtotal,
                      'captured_at': product['captured_at'], 'product_url': product['product_url'],
                      'requirement_ids': [r['id'] for r, _ in values],
                      'required_qty': quantity + packs_requested * size,
                      'pantry_used': min(stock, quantity), 'purchased_qty': packs * size,
                      'leftover_qty': packs * size - shortage - packs_requested * size,
                      'consumed_cost': (quantity / size + packs_requested) * price})
        if weighted:
            lines[-1]['price_basis'] = 'kg'
    manifest = catalog.manifest.get((zone_id, storefront_id), {})
    return jsonable({'storefront_id': storefront_id, 'service': manifest.get('service', ''),
                     'complete': bool(needs) and not missing, 'total': total, 'lines': lines,
                     'missing': missing, 'catalog_status': manifest.get('status', 'unknown')})


def compare_stores(baskets):
    full = sorted((b for b in baskets if b['complete'] and b.get('eligible', True)),
                  key=lambda b: number(b['total']))
    return {'full': full, 'partial': [b for b in baskets if not b['complete']],
            'rejected': [b for b in baskets if b['complete'] and not b.get('eligible', True)],
            'winner': full[0]['storefront_id'] if full else None}
