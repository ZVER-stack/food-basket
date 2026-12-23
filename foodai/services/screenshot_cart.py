"""User-confirmed screenshot import. Vision cannot choose prices, SKUs or scope silently."""
from copy import deepcopy
from decimal import Decimal
import re
from uuid import uuid4

from rapidfuzz.fuzz import WRatio

from foodai.models import AgentResult, jsonable, number
from foodai.presentation import money, package_size
from foodai.services.cart_vision import validate_extraction
from foodai.services.llm import LLMError
from foodai.services.matching import matches_ingredient, normalized, matches_required_term, brand_key
from foodai.services.savings_input import trusted_constraints, without_source_service, has_lock_request, lock_targets
from foodai.services.pricing import calculate_basket
from foodai.services.nutrition import calculate_nutrition
from foodai.agents.macro_savings import ENGINE, DEFAULTS, options_from_text
from foodai.services.cart_identity import identity_match, identifiable, visible_name
from foodai.services.receipt_quantity import weighted, price_count, row_total
from foodai.services.receipt_source import source_candidate
from foodai.services.private_labels import matches_private_label
from foodai.services.title_evidence import TitleEvidence

START = '📷 Корзина со скриншота'
SERVICES = {'ВкусВилл': 'vkusvill', 'Самокат': 'samokat', 'Ozon Fresh': 'ozon_fresh',
            'Яндекс Лавка': 'lavka_small', 'Большая Лавка': 'lavka_big'}
LABELS = {v: k for k, v in SERVICES.items()}


class ScreenshotCart:
    def __init__(self, catalog, vision):
        self.catalog, self.vision = catalog, vision
        self._title_evidence = None
        self._catalog_size = None

    @staticmethod
    def begin(state):
        state['mode'] = 'savings'
        state['screenshot_cart'] = {'phase': 'service', 'id': uuid4().hex[:10]}
        return AgentResult('Выберите сервис вашей корзины, затем отправьте скриншот. '
            'На нём должны быть видны товары, количества и цены.',
            'need_clarification', buttons=list(SERVICES) + ['Главное меню'])

    def candidates(self, row, zone, service):
        if self._catalog_size != len(self.catalog.products):
            self._title_evidence = TitleEvidence(self.catalog.products.values())
            self._catalog_size = len(self.catalog.products)
        result = []
        query = without_source_service(visible_name(row['name']), service)
        wanted_qty=number(row['package_qty']) if row.get('package_qty') else None
        wanted_price=number(row['unit_price']) if row.get('unit_price') else None
        is_weighted=weighted(row)
        def exact_key(name):
            name = without_source_service(name, service)
            if row.get('package_qty') and row.get('package_unit'):
                name = re.sub(r'\b\d+(?:[.,]\d+)?\s*(?:кг|г|мл|л|шт\.?)\b', ' ', name)
            return re.sub(r'\W', '', normalized(name))
        brands = {p.brand for p in self.catalog.by_zone[zone] if p.service == service and p.brand
                  and len(brand_key(p.brand)) >= 4 and brand_key(p.brand) in brand_key(query)}
        animals = [r'говяж|говядин', r'свин', r'курин|куриц|цыпл', r'индей', r'утен|утк', r'лосос', r'минтай', r'треск']
        for raw in self.catalog.products.values():
            if raw.service != service:
                continue
            if is_weighted != (raw.price_basis == 'kg'):
                continue
            if row.get('package_unit') and raw.package_unit != row['package_unit']:
                continue
            if wanted_qty is not None and raw.package_qty != wanted_qty:
                continue
            if not matches_private_label(row['name'], raw.name, raw.brand, service):
                continue
            if not self._title_evidence.matches(row['name'], raw, service):
                continue
            same_sku = row.get('sku') == raw.sku
            price_match = wanted_price is not None and wanted_price == raw.price_rub
            if not identity_match(query, {'name': raw.name, 'category': raw.category}, same_sku,
                                  price_match, truncated=bool(re.search(r'\.{2,}|…',row['name']))):
                continue
            if not matches_ingredient(row['name'], raw.name, raw.category):
                continue
            if any(not matches_required_term(percent + '%', raw.name)
                   for percent in re.findall(r'(\d+(?:[.,]\d+)?)\s*%', query)):
                continue
            if any(re.search(animal, normalized(query)) and not re.search(animal, normalized(raw.name)) for animal in animals):
                continue
            if brands and not any(brand_key(b) == brand_key(raw.brand) or brand_key(b) in brand_key(raw.name) for b in brands):
                continue
            score = WRatio(normalized(query), normalized(raw.name))
            if score < 65 and not same_sku:
                continue
            result.append({'sku': raw.sku, 'storefront_id': raw.storefront_id,
                           'catalog_zone': raw.zone_id, 'local': raw.zone_id == zone,
                           'price_match': price_match,
                           'score': score, 'exact_sku': same_sku,
                           'literal_name': not re.search(r'\.{2,}|…',row['name']) and
                               re.sub(r'\W','',normalized(row['name']))==re.sub(r'\W','',normalized(raw.name)),
                           'exact_name': not re.search(r'\.{2,}|…',row['name']) and exact_key(query) == exact_key(raw.name)})
        result.sort(key=lambda r: (-r['local'], -r['score'], r['sku']))
        unique = {}
        for item in result:
            previous = unique.get(item['sku'])
            if previous is None:
                unique[item['sku']] = item
            elif previous['local'] == item['local']:
                previous['price_match'] |= item['price_match']
        ranked = sorted(unique.values(), key=lambda r: (-r['exact_sku'], -r['literal_name'], -r['exact_name'],
                        -r['price_match'], -r['local'], -r['score'], r['sku']))
        return ranked[:3]

    def match_row(self, row, state):
        result = dict(row, candidates=self.candidates(row, state['zone_id'], state['screenshot_cart']['service']), selected=None)
        if not result['candidates']:
            service = state['screenshot_cart']['service']
            stores = [s for s in self.catalog.storefronts(state['zone_id']) if s.startswith(service + ':')]
            receipt = source_candidate(row, state['zone_id'], service, stores)
            if receipt:
                result.update(candidates=[receipt], selected=0)
                return result
        exact = [i for i, c in enumerate(result['candidates']) if c['exact_sku'] or c['exact_name']]
        skus = [i for i,c in enumerate(result['candidates']) if c['exact_sku']]
        literal = [i for i,c in enumerate(result['candidates']) if c.get('literal_name')]
        prices = [i for i, c in enumerate(result['candidates']) if c['price_match'] and (not exact or i in exact)]
        if len(skus)==1:
            result.update(selected=skus[0],uncertain=False)
        elif len(literal)==1:
            result.update(selected=literal[0],uncertain=False)
        elif len(exact) == 1:
            result.update(selected=exact[0], uncertain=False)
        elif len(result['candidates']) == 1 and identifiable(row['name']):
            result.update(selected=0, uncertain=False)
        elif len(prices) == 1 and identifiable(row['name']):
            result.update(selected=prices[0], uncertain=False)
        elif len(exact)>1:
            service=state['screenshot_cart']['service']
            stores=[s for s in self.catalog.storefronts(state['zone_id']) if s.startswith(service+':')]
            receipt=source_candidate(row,state['zone_id'],service,stores)
            if receipt:
                result.update(candidates=[receipt],selected=0)
        return result

    async def receive(self, state, image):
        draft = state.get('screenshot_cart', {})
        if not draft.get('service') or draft.get('phase') == 'service':
            return self.begin(state)
        # A new screenshot is an explicit replacement, never an additive merge
        # which could double-count overlapping rows from two screenshots.
        try:
            extracted = validate_extraction(await self.vision.extract(image))
        except (LLMError, ValueError) as exc:
            return AgentResult(str(exc) + '\nПредыдущий черновик не изменён.', 'need_clarification',
                               buttons=['Заменить скриншот', 'Главное меню'])
        updated = {**draft, **extracted, 'id': uuid4().hex[:10], 'phase': 'review',
                   'options': dict(DEFAULTS), 'constraints': {}, 'match_version': 10, 'goods_total_confirmed': False}
        updated['rows'] = []
        if draft.get('clarify_row'):
            if len(extracted['items']) != 1:
                return AgentResult('Пришлите фрагмент только одной уточняемой товарной строки.', 'need_clarification')
            row = next(r for r in draft['rows'] if r['id'] == draft['clarify_row'])
            new = dict(row)
            new.update({k: v for k, v in extracted['items'][0].items() if v is not None})
            new['sku'] = extracted['items'][0].get('sku')
            new['id'] = row['id']
            draft['rows'][draft['rows'].index(row)] = self.match_row(new, state)
            draft.pop('clarify_row', None); draft['id'] = uuid4().hex[:10]
            return self.review(state)
        state['screenshot_cart'] = updated
        for i, row in enumerate(extracted['items']):
            row['id'] = 'photo_' + str(i)
            updated['rows'].append(self.match_row(row, state))
        updated.pop('items', None)
        return self.review(state)

    def product(self, candidate, zone):
        if candidate.get('match_kind') == 'receipt_only':
            return candidate['receipt_product']
        return self.catalog.get_product_details(candidate['sku'], candidate['storefront_id'], candidate.get('catalog_zone', zone))

    def strategy(self, state):
        draft = state['screenshot_cart']; macro = state['agent_states']['savings']
        lines = ['Исходная корзина подтверждена: ' + money(macro['baseline']['basket']['total']) +
                 '. Сервис — ' + LABELS[draft['service']] + '.', 'Как будем удешевлять?']
        lines.append('Привычная корзина — сохраняем вид и вкус продуктов, меняем марки, фасовки и количества.\n'
                     'Больше экономии — можно менять продукты и количества, например стейк на грудку с маслом.')
        lines.append('В обоих вариантах КБЖУ — в пределах 5%, белок не снижается. '
                     'Порции подбираются с удобным шагом; стоимость — за целые упаковки.')
        actions = [{'label': 'Привычная корзина', 'data': f"scart:{draft['id']}:mode:gentle"},
                   {'label': 'Больше экономии', 'data': f"scart:{draft['id']}:mode:flexible"}]
        actions.append({'label': 'Исправить исходную корзину', 'data': f"scart:{draft['id']}:back"})
        return AgentResult('\n'.join(lines), 'need_clarification', {'screen_actions': actions}, buttons=['Главное меню'])

    def errors(self, state):
        draft = state['screenshot_cart']
        errors, stores, identities = [], set(), set()
        if not draft.get('complete'):
            errors.append('Подтвердите, что на фото вся корзина, или пришлите полный скриншот.')
        if draft.get('pending_lock'):
            errors.append('Укажите название или номер товара, который нельзя заменять.')
        total = Decimal(0)
        for i, row in enumerate(draft.get('rows', []), 1):
            if row.get('selected') is None:
                errors.append(f'Строка {i}: нужно полное название товара или более чёткий фрагмент строки.')
            else:
                candidate = row['candidates'][row['selected']]
                p = self.product(candidate, state['zone_id'])
                if not p or p['service'] != draft['service']:
                    errors.append(f'Строка {i}: карточка больше недоступна в выбранной зоне/сервисе.')
                if p and p['zone_id'] == state['zone_id']:
                    stores.add(candidate['storefront_id'])
                key = (candidate['storefront_id'], candidate['sku'])
                if key in identities:
                    errors.append(f'Строка {i}: повтор товара; объедините количество в одной строке и удалите повтор.')
                identities.add(key)
            packs = price_count(row)
            if weighted(row) and (packs is None or packs <= 0 or packs > 1000):
                errors.append(f'Строка {i}: уточните вес, например «Вес {i} 700 г».')
            elif not weighted(row) and (packs is None or packs != packs.to_integral_value() or packs > 1000):
                errors.append(f'Строка {i}: укажите целое число упаковок, например «Количество {i} 2».')
            if row.get('uncertain') and row.get('selected') is not None:
                errors.append(f'Строка {i}: проверьте чтение и нажмите «Строка {i} верна».')
            price, line_total = row.get('unit_price'), row.get('line_total')
            if not price and not line_total:
                price_unit = 'за килограмм' if weighted(row) else 'одной упаковки'
                errors.append(f'Строка {i}: не видна цена. Напишите «Цена {i} 100» — цена {price_unit}.')
            elif packs is not None and price and line_total and abs(number(price) * packs - number(line_total)) > Decimal('0.02'):
                errors.append(f'Строка {i}: цена × количество не совпали с суммой. Уточните цену одной упаковки.')
            elif packs is not None:
                total += number(line_total) if line_total else number(price) * packs
        if len(stores) > 1:
            errors.append('Выбранные карточки относятся к разным витринам. Корзина должна быть из одной витрины.')
        if draft.get('unallocated_discount') and draft.get('goods_total') is None:
            errors.append('Общая скидка не распределена. Укажите итог товаров после скидки без доставки: «Итого товаров 500».')
        if (draft.get('goods_total') is not None and number(draft['goods_total']) < total - Decimal('0.02')
                and not draft.get('unallocated_discount') and not draft.get('goods_total_confirmed')):
            errors.append('Сумма товаров ' + money(total) + ', а распознанный итог ' + money(draft['goods_total']) +
                          '. Если есть общая скидка, подтвердите итог сообщением «Итого товаров ' +
                          str(draft['goods_total']) + '». Иначе выберите сумму товаров.')
        if draft.get('goods_total') is not None and (number(draft['goods_total']) <= 0 or number(draft['goods_total']) > total + Decimal('0.02')):
            difference = number(draft['goods_total']) - total
            errors.append('Сумма строк ' + money(total) + ', итог на фото ' + money(draft['goods_total']) +
                '. Разница ' + money(difference) + ' может включать доставку или сбор. Подтвердите сумму только товаров или уточните цены.')
        return errors

    def review(self, state):
        draft = state['screenshot_cart']
        lines = ['🛒 ' + LABELS[draft['service']] + ' · распознанная корзина']
        actions = []
        active_row = next((i for i, row in enumerate(draft['rows'])
                           if row.get('selected') is None or row.get('uncertain')), None)
        for i, row in enumerate(draft['rows']):
            title = row['name']
            if row.get('selected') is not None:
                selected = self.product(row['candidates'][row['selected']], state['zone_id'])
                if selected:
                    title = selected['name']
            amount = (package_size(row['weight_g'], 'g') if row.get('weight_g') else 'вес не прочитан') if weighted(row) else str(row.get('packs') or '?') + ' уп.'
            price = money(row_total(row)) if row.get('line_total') or row.get('unit_price') and price_count(row) is not None else 'цена не прочитана'
            lines.append(f"\n{i+1}. {title} — {amount}; {price}.")
            for j, candidate in enumerate(row['candidates']):
                p = self.product(candidate, state['zone_id'])
                mark = '✓ ' if row.get('selected') == j else ''
                if not p:
                    lines.append('Карточка больше не доступна. Уточните название товара.')
                    continue
                if row.get('selected') is None and i == active_row:
                    lines.append(f"Это этот товар? {j+1}: {p['name']}.")
                if i == active_row and row.get('selected') is None:
                    actions.append({'label': mark + f'{i+1}: вариант {j+1}', 'data': f"scart:{draft['id']}:{i}:{j}"})
            if row.get('selected') is None and i == active_row:
                actions.append({'label': f'Уточнить строку {i+1}', 'data': f"scart:{draft['id']}:clarify:{i}"})
            if row['uncertain'] and i == active_row:
                actions.append({'label': f'Строка {i+1} верна', 'data': f"scart:{draft['id']}:{i}:ok"})
        constraints = draft.get('constraints', {})
        locked = [r['name'] for r in draft['rows'] if r['id'] in constraints.get('locked_ids', [])]
        if locked:
            lines.append('\nНе заменять: ' + '; '.join(locked) + '.')
        if constraints.get('exclude_brands'):
            lines.append('Не покупать бренды: ' + ', '.join(constraints['exclude_brands']) + '.')
        if draft.get('options', {}).get('budget'):
            lines.append('Бюджет: ' + money(draft['options']['budget']) + '.')
        errors = self.errors(state)
        if errors:
            lines += ['\nНужно уточнить:'] + ['• ' + e for e in errors]
        else:
            actions.append({'label': 'Подтвердить распознавание', 'data': f"scart:{draft['id']}:confirm"})
            lines.append('\nПодтвердите исходные товары — затем предложу способы удешевления только в ' + LABELS[draft['service']] + '.')
        if not draft.get('complete'):
            actions.append({'label': 'Это вся корзина', 'data': f"scart:{draft['id']}:complete"})
        row_sum = sum((row_total(r) for r in draft['rows']), Decimal(0))
        if draft.get('goods_total') is not None:
            needs_total_check = (number(draft['goods_total']) > row_sum or
                number(draft['goods_total']) < row_sum and not draft.get('unallocated_discount') and not draft.get('goods_total_confirmed'))
            label = 'Распознанный итог (нужно проверить): ' if needs_total_check else 'Итог товаров после скидок без доставки: '
            lines.append(label + money(draft['goods_total']) + '.')
        if (draft.get('goods_total') and row_sum > 0 and
                (number(draft['goods_total']) > row_sum or
                 number(draft['goods_total']) < row_sum and not draft.get('unallocated_discount') and not draft.get('goods_total_confirmed'))):
            actions.append({'label': 'Только товары: ' + money(row_sum), 'data': f"scart:{draft['id']}:subtotal"})
        actions.append({'label': 'Исправить данные', 'data': f"scart:{draft['id']}:help"})
        return AgentResult('\n'.join(lines), 'need_clarification', {'screen_actions': actions},
                           ['Заменить скриншот', 'Главное меню'])

    def commit(self, state):
        draft = state['screenshot_cart']
        if self.errors(state):
            return self.review(state)
        requirements, choices, prices, products = [], [], {}, {}
        local_stores = {r['candidates'][r['selected']]['storefront_id'] for r in draft['rows']
                        if r['candidates'][r['selected']].get('catalog_zone', state['zone_id']) == state['zone_id']}
        available_stores = [s for s in self.catalog.storefronts(state['zone_id']) if s.startswith(draft['service'] + ':')]
        if len(local_stores) > 1 or not available_stores:
            return AgentResult('Не удалось определить одну витрину сервиса для вашей зоны.', 'need_clarification')
        store = next(iter(local_stores)) if local_stores else available_stores[0] if len(available_stores) == 1 else None
        if not store:
            return AgentResult('Нужно уточнить витрину сервиса для вашей зоны.', 'need_clarification')
        for i, row in enumerate(draft['rows']):
            c = row['candidates'][row['selected']]
            p = self.product(c, state['zone_id'])
            packs = price_count(row)
            key = row['id']
            products[key] = p
            requirements.append({'id': key, 'query': p['name'], 'quantity': str(number(p['package_qty']) * packs),
                'unit': p['package_unit'], 'source_service': draft['service'], 'source_sku': p['sku'], 'source_storefront_id': store})
            if p.get('receipt_only'):
                requirements[-1].pop('source_sku')  # an internal receipt key is not a retailer SKU
            choices.append({'requirement_id': key, 'sku': p['sku']})
            prices[p['sku']] = row_total(row)
        lines = []
        for req, row in zip(requirements, draft['rows']):
            p = products[req['id']]; qty = number(req['quantity']); packs = price_count(row)
            if not weighted(row): packs = int(packs)
            lines.append({'sku': p['sku'], 'name': p['name'], 'queries': [req['query']], 'requirement_ids': [req['id']],
                'package_qty': p['package_qty'], 'package_unit': p['package_unit'], 'packages': packs,
                'package_price': str(row['unit_price'] if weighted(row) and row.get('unit_price') else prices[p['sku']] / packs), 'subtotal': str(prices[p['sku']]),
                'consumed_cost': str(prices[p['sku']]), 'required_qty': str(qty), 'purchased_qty': str(qty),
                'leftover_qty': '0', 'pantry_used': '0', 'captured_at': p['captured_at'], 'product_url': p.get('product_url', '')})
            if weighted(row): lines[-1]['price_basis'] = 'kg'
        basket = {'storefront_id': store, 'service': draft['service'], 'complete': True, 'missing': [],
                  'lines': lines, 'catalog_status': self.catalog.manifest[state['zone_id'], store].get('status', 'unknown')}
        rows_total = sum(prices.values(), Decimal(0))
        basket['total'] = str(number(draft['goods_total']) if draft.get('goods_total') is not None else rows_total)
        basket['receipt_discount'] = str(rows_total - number(basket['total']))
        nutrition = calculate_nutrition([{'requirement_id': r['id'], 'quantity': r['quantity'], 'unit': r['unit'],
            'product': products[r['id']]} for r in requirements])
        draft['options'] = options_from_text('',draft.get('options'))
        macro = {'engine': ENGINE, 'version': 1, 'zone_id': state['zone_id'],
            'requirements': requirements, 'constraints': draft.get('constraints', {}),
            'macro_options': dict(draft['options']), 'confirmed': True,
            'receipt_scope': {'service': draft['service'], 'storefront_id': store, 'price_basis': 'screenshot'},
            'receipt_products': products,
            'baseline': {'basket': basket, 'selections': choices, 'nutrition': nutrition, 'source': 'confirmed_screenshot'}}
        state.setdefault('agent_states', {})['savings'] = macro
        draft['phase'] = 'confirmed'
        state['mode'] = 'savings'
        return 'продолжи'

    def handle_text(self, state, text):
        if text == START:
            return self.begin(state)
        draft = state.get('screenshot_cart')
        if not draft:
            return None
        if draft.get('phase') == 'confirmed':
            macro = state.get('agent_states', {}).get('savings', {})
            if macro.get('receipt_scope'):
                draft['options'] = deepcopy(macro.get('macro_options', draft.get('options', {})))
                draft['constraints'] = deepcopy(macro.get('constraints', draft.get('constraints', {})))
        if draft.get('phase') == 'review' and draft.get('rows') and draft.get('match_version') != 10:
            draft['rows'] = [self.match_row(row, state) for row in draft['rows']]
            draft.update(match_version=10, id=uuid4().hex[:10])
            return self.review(state)
        if text in SERVICES:
            service = SERVICES[text]
            if not any(store.startswith(service + ':') for store in self.catalog.storefronts(state['zone_id'])):
                return AgentResult('В выбранной зоне нет подтверждённого каталога этого сервиса. Выберите другой.',
                    'no_data', buttons=list(SERVICES) + ['Главное меню'])
            state['screenshot_cart'] = {'id': uuid4().hex[:10], 'service': service, 'phase': 'photo'}
            return AgentResult('Сервис: ' + text + '. Пришлите скриншот корзины с названиями товаров, количеством и ценами.',
                'need_clarification', buttons=['Главное меню'])
        if text == 'Заменить скриншот':
            draft.update(phase='photo', id=uuid4().hex[:10])
            draft.pop('rows', None)
            return AgentResult('Отправьте новый полный скриншот. Он заменит прежний черновик.', 'need_clarification')
        if text == 'Выбрать способ экономии' and draft.get('phase') == 'confirmed':
            draft.update(phase='strategy', id=uuid4().hex[:10])
            return self.strategy(state)
        if draft.get('phase')=='confirmed':
            mode_callback=re.fullmatch(r'scart:[a-f0-9]{10}:mode:(gentle|flexible|price)',text)
            if mode_callback:
                if not text.startswith(f"scart:{draft['id']}:mode:") or mode_callback[1]=='price':
                    draft.update(phase='strategy',id=uuid4().hex[:10])
                    return self.strategy(state)
                draft['phase']='strategy'
            elif text in ('Привычная корзина','Больше экономии'):
                draft['phase']='strategy'
        if draft.get('phase') == 'strategy':
            if text == f"scart:{draft['id']}:back":
                draft.update(phase='review', id=uuid4().hex[:10]); return self.review(state)
            prefix = f"scart:{draft['id']}:mode:"
            mode = (text[len(prefix):] if text.startswith(prefix) else
                    {'Привычная корзина':'gentle','Больше экономии':'flexible'}.get(text))
            if mode in ('flexible', 'gentle'):
                macro = state['agent_states']['savings']
                options = options_from_text('',macro.get('macro_options'))
                macro['macro_options'] = options
                options.update(cross_products=mode == 'flexible')
                draft['phase'] = 'confirmed'
                return 'продолжи'
            return self.strategy(state)
        if draft['phase'] == 'confirmed' and re.match(r'(Количество|Цена|Название|Фасовка|Вес|Удалить|Вариант|Итого товаров)\s+\d', text, re.I):
            draft.update(phase='review', id=uuid4().hex[:10])
        if draft['phase'] == 'confirmed':
            if text.startswith('scart:'):
                return AgentResult('Эта корзина уже подтверждена. Для новой нажмите «💰 Сэкономить на покупках».', 'need_clarification', buttons=['Главное меню'])
            return None
        if draft['phase'] != 'review':
            return AgentResult('Выберите сервис и отправьте скриншот корзины.', 'need_clarification', buttons=list(SERVICES) + ['Главное меню'])
        if text.startswith('scart:'):
            parts = text.split(':')
            if len(parts) not in (3, 4) or parts[1] != draft['id']:
                return AgentResult('Эта кнопка относится к старому скриншоту. Используйте кнопки последнего ответа.', 'need_clarification')
            if parts[2] == 'confirm':
                result = self.commit(state)
                if isinstance(result, str):
                    draft['phase'] = 'strategy'
                    draft['id'] = uuid4().hex[:10]
                    return self.strategy(state)
                return result
            if parts[2] == 'help':
                return AgentResult('Напишите: «Количество 2 1» (число упаковок), «Цена 2 169» (цена упаковки), '
                    'для весового товара — «Вес 1 700 г», «Цена 1 695» (рублей за кг), '
                    '«Название 2 Молоко Parmalat …», «Фасовка 2 1 л», «Итого товаров 2728». '
                    'Либо нажмите уточнение строки и отправьте её фрагмент.', 'need_clarification')
            if parts[2] == 'clarify':
                try:
                    index = int(parts[3]); row = draft['rows'][index]
                    if index < 0: raise IndexError()
                except (ValueError, IndexError):
                    return AgentResult('Строка не найдена.', 'need_clarification')
                draft['clarify_row'] = row['id']
                return AgentResult('Уточняем только строку ' + str(index + 1) + ': «' + row['name'] +
                    '». Пришлите фрагмент этой строки или напишите полное название с маркой и жирностью. '
                    'Остальная корзина сохранена.', 'need_clarification')
            if parts[2] == 'subtotal':
                draft['excluded_from_order_total'] = draft.get('goods_total')
                draft['goods_total'] = str(sum((row_total(r) for r in draft['rows']), Decimal(0)))
                draft['id'] = uuid4().hex[:10]
                return self.review(state)
            if parts[2] == 'complete':
                draft['complete'] = True
            else:
                try:
                    index = int(parts[2]); row = draft['rows'][index]
                    if index < 0:
                        raise IndexError()
                    if parts[3] == 'ok':
                        row['uncertain'] = False
                    else:
                        selected = int(parts[3])
                        if not 0 <= selected < len(row['candidates']):
                            raise IndexError()
                        row['selected'] = selected
                        row['uncertain'] = False
                except (ValueError, IndexError):
                    return AgentResult('Карточка не найдена в этом черновике.', 'need_clarification')
            draft['id'] = uuid4().hex[:10]
            return self.review(state)
        if draft.get('clarify_row') and not re.match(r'(Количество|Цена|Название|Фасовка|Вес|Удалить|Вариант|Итого|Допуск|Бюджет)\b', text, re.I):
            index = next(i for i, row in enumerate(draft['rows']) if row['id'] == draft['clarify_row'])
            draft.pop('clarify_row')
            return self.handle_text(state, 'Название ' + str(index + 1) + ' ' + text)
        edit = re.fullmatch(r'(Количество|Цена|Название|Фасовка|Вес|Удалить|Вариант)\s+(\d+)(?:\s+(.+))?', text, re.I)
        if edit:
            try:
                index = int(edit[2]) - 1
                if not 0 <= index < len(draft['rows']):
                    raise ValueError('Укажите номер существующей строки.')
                row = draft['rows'][index]
                command = edit[1].casefold(); value = edit[3] or ''
                if command == 'удалить':
                    if len(draft['rows']) == 1:
                        raise ValueError('Нужна хотя бы одна строка корзины.')
                    draft['rows'].pop(index)
                elif command == 'вариант':
                    selected = int(value) - 1
                    if not 0 <= selected < len(row['candidates']):
                        raise ValueError('Укажите номер показанного варианта карточки.')
                    row['selected'] = selected
                    row['uncertain'] = False
                elif command in ('количество', 'цена'):
                    if command == 'количество' and weighted(row):
                        raise ValueError(f'Для весового товара напишите «Вес {index + 1} 700 г».')
                    n = number(value)
                    if not 0 < n <= 1_000_000 or command == 'количество' and (n != n.to_integral_value() or n > 1000):
                        raise ValueError('Количество — целое число упаковок; цена — положительное число.')
                    row['packs' if command == 'количество' else 'unit_price'] = str(n)
                    row['line_total'] = None
                elif command == 'название':
                    if not 1 <= len(value) <= 250:
                        raise ValueError('Укажите название до 250 символов.')
                    row.update(name=value, sku=None)
                    draft['rows'][index] = self.match_row(row, state)
                else:
                    from foodai.services.units import normalize_quantity
                    match = re.fullmatch(r'(\d+(?:[.,]\d+)?)\s*(г|кг|мл|л|шт)', value, re.I)
                    if not match:
                        raise ValueError('Пример: «Фасовка 1 125 г».')
                    qty, unit = normalize_quantity(match[1], match[2].lower())
                    if command == 'вес':
                        if not weighted(row) or unit != 'g':
                            raise ValueError('Команда «Вес» задаёт граммы/килограммы весового товара.')
                        row.update(weight_g=str(qty), line_total=None)
                    else:
                        row.update(package_qty=str(qty), package_unit=unit)
                    draft['rows'][index] = self.match_row(row, state)
                if command in ('удалить', 'количество', 'цена', 'вес'):
                    draft['goods_total'] = None
                    draft['goods_total_confirmed'] = False
                draft['id'] = uuid4().hex[:10]
            except ValueError as exc:
                return AgentResult(str(exc), 'need_clarification')
            return self.review(state)
        total = re.fullmatch(r'Итого(?: товаров)?\s*[:=]?\s*(\d+(?:[.,]\d+)?)\s*(?:₽|руб\.?|р\.?)?', text, re.I)
        if total:
            draft['goods_total'] = str(number(total[1])); draft['goods_total_confirmed'] = True
            draft['id'] = uuid4().hex[:10]
            return self.review(state)
        if draft.get('pending_lock') and not has_lock_request(text) and not re.search(r'допуск|бюджет|аллерг|вегетар|не покуп|бренд', text, re.I):
            needs = [{'id': row['id'], 'query': row['name']} for row in draft['rows']]
            targets = lock_targets(text, needs, require_instruction=False)
            if targets:
                locked = draft.setdefault('constraints', {}).setdefault('locked_ids', [])
                locked.extend(row['id'] for row in targets if row['id'] not in locked)
                draft.pop('pending_lock', None)
                draft['id'] = uuid4().hex[:10]
            return self.review(state)
        if has_lock_request(text) or re.search(r'допуск|бюджет|аллерг|вегетар|не покуп|бренд', text, re.I):
            try:
                draft['options'] = options_from_text(text, draft.get('options'))
                needs = [{'id': row['id'], 'query': row['name']} for row in draft['rows']]
                draft['constraints'] = trusted_constraints(text, needs, draft.get('constraints'))
                if has_lock_request(text):
                    if lock_targets(text, needs):
                        draft.pop('pending_lock', None)
                    else:
                        draft['pending_lock'] = True
                draft['id'] = uuid4().hex[:10]
            except ValueError as exc:
                return AgentResult(str(exc), 'need_clarification')
            return self.review(state)
        return self.review(state)
