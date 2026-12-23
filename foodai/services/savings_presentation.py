"""Short shopping instructions. Exact solver data stays in structured results."""
import re
from foodai.models import number
from foodai.presentation import decimal_text, money, package_size, store_name
from foodai.services.macro_optimizer import original_lines
from foodai.services.units import normalize_quantity


def rounded(value):
    return decimal_text(number(value).quantize(number('0.1')))


def price_summary(baseline, best, saving):
    return ['🛒 ' + store_name(best['storefront_id'], best.get('service', '')),
            'Было: ' + money(baseline['total']) + ' → Стало: ' + money(best['total']),
            '💰 Экономия: ' + money(saving)]


def missing_pack_size(product):
    for qty,unit in re.findall(r'\b(\d+(?:[.,]\d+)?)\s*(кг|г|мл|л|шт)\b',product['name'],re.I):
        value,base=normalize_quantity(qty,unit.lower())
        if value==number(product['package_qty']) and base==product['package_unit']:
            return ''
    return ' по '+package_size(product['package_qty'],product['package_unit'])


def shopping_line(line):
    p = line['product']
    if p.get('price_basis') == 'kg':
        return '• ' + p['name'] + ' — ' + package_size(line['quantity'], line['unit'])
    text = '• ' + p['name'] + ' — ' + str(line['packages']) + ' уп.' + missing_pack_size(p)
    if number(line['quantity']) != number(p['package_qty']) * number(line['packages']):
        text += '; порция ' + package_size(line['quantity'], line['unit'])
    return text


def replacement_actions(source, after):
    old = {}
    for s in source:
        sku = s['product']['sku']
        if sku not in old:
            old[sku] = dict(s, quantity=number(0))
        old[sku]['quantity'] += s['quantity']
    current = {line['sku']: line for line in after}
    changed = {sku for sku,s in old.items() if sku not in current or number(current[sku]['quantity']) != s['quantity']}
    added = {sku for sku,line in current.items() if sku not in old or sku in changed}
    groups = list(dict.fromkeys([s['role'] for s in old.values() if s['product']['sku'] in changed] +
                               [l['role'] for l in after if l['sku'] in added]))
    # Added fat is jointly optimized with raw protein, so show the combination
    # together rather than pretending it is an unrelated shopping instruction.
    extra_fat = 'raw_protein' in groups and not any(s['role']=='fat' for s in source)
    if extra_fat:
        groups = [g for g in groups if g!='fat']
    lines = []
    for group in groups:
        before = [s for sku,s in old.items() if sku in changed and s['role']==group]
        replacements = [l for l in after if l['sku'] in added and
                        (l['role']==group or group=='raw_protein' and extra_fat and l['role']=='fat')]
        def before_label(s):
            p=s['product']; label=p['name']
            if s['quantity'] != number(p['package_qty']):
                label += ' — ' + package_size(s['quantity'],s['unit'])
            return label
        if before and replacements:
            lines += ['• ' + ' + '.join(before_label(s) for s in before)]
            lines += [('  → ' if i==0 else '  + ') + shopping_line(l)[2:] for i,l in enumerate(replacements)]
        elif before:
            lines += ['• Убрать: ' + before_label(s) for s in before]
        else:
            lines += ['• Добавить: ' + shopping_line(l)[2:] for l in replacements]
    return ['\nЧто заменить:'] + lines if lines else ['\nТовары и количества остаются прежними.']


def macro_text(state, catalog):
    result = state['macro_result']; best = result.get('best')
    baseline = state['baseline']['basket']
    if not best:
        if result.get('reason')=='no_verified_nutrition':
            alternative = result.get('price_alternative')
            if alternative is not None:
                return ('КБЖУ исходной корзины не удалось подтвердить. '
                        'Проверил более дешёвые аналоги с сохранением количества.\n\n' +
                        price_text(dict(state, price_result=alternative)))
            return ('🛒 ' + store_name(baseline['storefront_id'],baseline['service']) +
                    '\nКорзина: ' + money(baseline['total']) +
                    '\nВ этой корзине пока нет товаров с подтверждёнными КБЖУ. '
                    'Состав и количества сохранены. Можно попробовать другую корзину.')
        budget = state.get('macro_options', {}).get('budget')
        explanation = ('Не удалось подобрать корзину в пределах бюджета ' + money(budget) +
                       ' с сохранением КБЖУ и заданных ограничений.' if budget is not None and number(budget) < number(baseline['total']) else
                       'Более дешёвый вариант с сохранением КБЖУ пока не найден.')
        return ('🛒 ' + store_name(baseline['storefront_id'], baseline['service']) +
                '\nКорзина: ' + money(baseline['total']) +
                '\n' + explanation + ' '
                'Можно изменить список продуктов.')
    lines = price_summary(baseline, best, best['saving'])
    source = original_lines(state, catalog)
    lines += replacement_actions(source, best['lines'])
    # Verified macros refer to the displayed portions; prices cover whole packs.
    lines.append('\nКБЖУ рассчитанной части: было → стало' if result.get('nutrition_scope') == 'calculated_items'
                 else '\nКБЖУ порций: было → стало')
    for metric, label in (('kcal', 'Ккал'), ('protein', 'Белки, г'), ('fat', 'Жиры, г'), ('carbs', 'Углеводы, г')):
        old = number(result['baseline_nutrition']['totals'][metric]); new = number(best['nutrition']['totals'][metric])
        delta = (new - old) / old * 100 if old else None
        suffix = ' (' + ('+' if delta >= 0 else '') + rounded(delta) + '%)' if delta is not None else ''
        lines.append(label + ': ' + rounded(old) + ' → ' + rounded(new) + suffix)
    if catalog.demo:
        lines.insert(0, 'ТЕСТОВЫЙ каталог и цены.')
    return '\n'.join(lines)


def price_text(state):
    result = state['price_result']; baseline = state['baseline']['basket']; best = result.get('best')
    if not best:
        return ('Корзина: ' + money(baseline['total']) +
                '\nБолее дешёвую полную корзину пока не нашёл.\nПищевая ценность не проверена.')
    lines = price_summary(baseline, best, result['saving'])
    changes = [c for c in result['changes'] if c['before']['sku'] != c['after']['sku']]
    if changes:
        lines.append('\nЗаменить:')
        targets=list(dict.fromkeys(c['after']['sku'] for c in changes))
        for sku in targets:
            related=[c for c in result['changes'] if c['after']['sku']==sku]
            before=[]
            for change in related:
                p=change['before'];label=p['name']
                if number(change['quantity'])!=number(p['package_qty']) or change['unit']!=p['package_unit']:
                    label+=' — '+package_size(change['quantity'],change['unit'])
                before.append(label)
            count=sum((number(l['packages']) for l in best['lines'] if l['sku']==sku),number(0))
            target=next(c['after'] for c in related if c['before']['sku']!=sku)
            lines.append('• '+' + '.join(before)+'\n  → '+target['name']+
                         ' — '+decimal_text(count)+' уп.'+missing_pack_size(target))
    else:
        lines.append('\nТовары прежние; разница только в ценах скриншота и выгрузки.')
    lines += ['\nПищевая ценность не проверена; количество не уменьшено.']
    return '\n'.join(lines)
