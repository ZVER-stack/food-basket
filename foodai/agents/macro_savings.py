"""Agent 4: optimize a confirmed basket's composition, quantities and checkout."""
import asyncio
from copy import deepcopy
import re

from foodai.agents.savings import SavingsAgent, locally_supported_query
from foodai.models import AgentResult, number
from foodai.presentation import money, store_name
from foodai.services.macro_optimizer import optimize_macros, verified_macros
from foodai.services.price_alternatives import optimize_price
from foodai.services.matching import normalized
from foodai.services.savings_input import local_request, starts_new_request, trusted_constraints, has_lock_request, lock_targets

ENGINE = 'macro_v1'
DEFAULTS = {'tolerance_pct': '5', 'cross_products': True, 'practical_quantities': True}


def options_from_text(text, previous=None):
    options = dict(DEFAULTS, **(previous or {}))
    # Product policy: old saved options and old keyboard messages cannot
    # change the fixed tolerance used by the agent.
    options['tolerance_pct'] = DEFAULTS['tolerance_pct']
    options['practical_quantities'] = True
    # Two supported user strategies both preserve verified nutrition. Old
    # price-only sessions must not silently bypass the new confirmation menu.
    options.pop('economy_mode',None)
    lower = normalized(text)
    budget = re.search(r'(?:бюджет|не дороже|уложи\w*\s+в)\s*[:=]?\s*(\d+(?:[.,]\d+)?)', lower)
    if budget:
        value = number(budget[1])
        if value <= 0:
            raise ValueError('Бюджет должен быть больше нуля.')
        options['budget'] = str(value)
    if re.search(r'без\s+бюджета|сними\s+бюджет', lower):
        options.pop('budget', None)
    if re.search(r'привычная\s+корзина|только\s+бренды|виды\s+продуктов\s+не\s+менять', lower):
        options['cross_products'] = False
    elif re.search(r'больше\s+экономии|виды\s+продуктов\s+можно\s+менять', lower):
        options['cross_products'] = True
    return options


class MacroSavingsAgent(SavingsAgent):
    """Reuse verified input/source confirmation, replace the entire optimization stage."""

    def _original_candidates(self, products):
        # If the user named a generic product, offer verifiable cards for
        # confirmation. An explicitly supplied unknown-nutrition SKU is never
        # replaced silently; its single-card pool remains unknown.
        verified = [p for p in products if verified_macros(p)]
        return verified or products

    def _confirmation(self, state, trace):
        result = super()._confirmation(state, trace)
        options = options_from_text('',state.get('macro_options'))
        state['macro_options'] = options
        result.structured['optimization_options'] = dict(options)
        return result

    async def _calculate_optimization(self, state, options):
        if not state.get('confirmed'):
            self._confirm(state, 'catalog_selection')
        state['macro_result'] = await asyncio.to_thread(optimize_macros, self.catalog, deepcopy(state), options)
        if (state['macro_result'].get('reason') == 'no_verified_nutrition'
                and not state['constraints'].get('nutrition_limits')):
            state['macro_result']['price_alternative'] = await asyncio.to_thread(
                optimize_price, self.catalog, deepcopy(state), options)
        state['macro_result'].update(baseline=deepcopy(state['baseline']), requirements=deepcopy(state['requirements']),
                                     optimization_options=dict(options))
        return self._render_macros(state)

    def _extend_catalog_basket(self, state, fresh, text):
        candidate = deepcopy(state)
        baseline = candidate.pop('baseline')
        store = baseline['basket']['storefront_id']
        selected = {row['requirement_id']: row['sku'] for row in baseline['selections']}
        rows = candidate['requirements']
        for row in rows:
            if row['id'] in selected:
                row.update(source_sku=selected[row['id']], source_storefront_id=store)
        additive = bool(re.match(r'\s*(?:добавь|добавить|еще|ещё|плюс)\b', text, re.I))
        for item in fresh:
            query = locally_supported_query(item['query']) or item['query']
            existing = next((r for r in rows if normalized(r['query']) == normalized(query)), None)
            if existing:
                quantity = number(item['quantity'])
                if additive:
                    if existing['unit'] != item['unit']:
                        raise ValueError('Уточните количество в исходных единицах.')
                    quantity += number(existing['quantity'])
                existing.update(quantity=str(quantity), unit=item['unit'])
            else:
                row_id = next(f'added_{n}' for n in range(1, 100) if all(r['id'] != f'added_{n}' for r in rows))
                rows.append(dict(item, id=row_id, query=query))
        if len(rows) > 15:
            raise ValueError('В корзине допускается до 15 товаров.')
        candidate['constraints'] = trusted_constraints(text, rows, candidate['constraints'])
        self._search({}, candidate, False)
        self._calculate({'baskets': [], 'baseline_storefront_id': store}, candidate)
        if not candidate.get('baseline'):
            return None
        return candidate

    async def run(self, user_text, context):
        if not isinstance(user_text, str) or not user_text.strip() or len(user_text) > 4000:
            return AgentResult('Пришлите корзину с количествами, до 4000 символов.', 'need_clarification')
        state = context.setdefault('agent_state', {})
        if state.get('engine') != ENGINE or state.get('zone_id') != context.get('zone_id'):
            state.clear()
            state.update(version=1, zone_id=context.get('zone_id'), constraints={}, engine=ENGINE)
        if state.get('macro_rules_version') != 5:
            state.pop('macro_result', None)
            state['macro_rules_version'] = 5
        if state.get('baseline') and normalized(user_text).strip(' .!?') == 'покажи корзину':
            basket = state['baseline']['basket']
            lines = ['🛒 ' + store_name(basket['storefront_id'], basket['service'])]
            lines.extend('• ' + row['name'] + ' — ' + money(row['subtotal']) for row in basket['lines'])
            lines.append('Итого: ' + money(basket['total']))
            return AgentResult('\n'.join(lines), 'ok', buttons=['Очистить корзину', 'Главное меню'])
        if state.get('confirmed') and state.get('macro_result') and normalized(user_text).strip(' .!?') in (
                'сколько сэкономлю', 'сколько экономия', 'покажи результат', 'покажи корзину', 'итого'):
            return self._render_macros(state)
        food_text = re.sub(r'^\s*(?:добавь|добавить|ещ[её]|плюс)\s+(?:ещ[её]\s+)?', '', user_text, flags=re.I)
        fresh, _, pending = local_request(food_text)
        new_list = bool((fresh or pending) and starts_new_request(user_text))
        if fresh and state.get('baseline') and not state.get('receipt_scope') and new_list:
            try:
                candidate = await asyncio.to_thread(self._extend_catalog_basket, state, fresh, user_text)
                options = options_from_text(user_text, state.get('macro_options'))
            except ValueError as exc:
                return AgentResult(str(exc), 'need_clarification')
            if not candidate:
                return AgentResult('Не удалось подобрать новые позиции в магазине исходной корзины. Текущая корзина сохранена.', 'no_data')
            state.clear()
            state.update(candidate)
            state['macro_options'] = options
            return await self._calculate_optimization(state, options)
        try:
            options = options_from_text(user_text, None if new_list else state.get('macro_options'))
        except ValueError as exc:
            return AgentResult(str(exc), 'need_clarification')
        state['macro_options'] = options
        if not state.get('requirements') and not new_list and re.search(r'сохраненн|мою корзину|эту корзину|текущую корзину', normalized(user_text)):
            if self._adopt_saved_basket(context, state):
                return await self._calculate_optimization(state, options)
        if state.get('baseline') and not new_list:
            state['constraints'] = trusted_constraints(user_text, state['requirements'], state.get('constraints'))
            if state.get('pending_lock'):
                targets = lock_targets(user_text, state['requirements'], require_instruction=False)
                if len(targets) != 1:
                    return AgentResult('Уточните один продукт, который нельзя заменять.', 'need_clarification')
                state['constraints'].setdefault('locked_ids', []).append(targets[0]['id'])
                state.pop('pending_lock')
            elif has_lock_request(user_text) and not lock_targets(user_text, state['requirements']):
                state['pending_lock'] = True
                return AgentResult('Какую позицию не менять? ' + ', '.join(r['query'] for r in state['requirements']) + '.', 'need_clarification')
            return await self._calculate_optimization(state, options)
        # Do not let the old agent automatically adopt and optimize a saved
        # basket using its legacy same-product candidate loop.
        before = dict(context, basket_state={})
        result = await super().run(user_text, before)
        context['agent_state'] = before['agent_state']
        if '_usage' in before:
            context['_usage'] = before['_usage']
        state = context['agent_state']
        state['engine'], state['macro_options'] = ENGINE, options
        # super().run may clear state for a new list; rebuild the confirmation
        # with the actual selected options, not the old/default ones.
        if result.structured.get('needs_baseline_confirmation'):
            return await self._calculate_optimization(state, options)
        return result

    def _render_price(self, state):
        from foodai.services.savings_presentation import price_text
        return AgentResult(price_text(state), 'ok', state['price_result'],
            ['Выбрать способ экономии', 'Главное меню'])

    def _render_macros(self, state):
        result = state['macro_result']
        if result['status'] == 'calculation_failed':
            return AgentResult('Расчёт оптимизации не завершён: решатель недоступен, превысил время '
                'или результат не прошёл проверку. Исходная корзина и условия сохранены. '
                'Напишите «продолжи», чтобы повторить расчёт. Отсутствие результата не означает, '
                'что подходящей корзины нет.', 'error', result)
        if result['status'] == 'missing_nutrition':
            return AgentResult('Не могу подтвердить сохранение КБЖУ: нет полных проверенных данных для: ' +
                '; '.join(result['missing']) + '.\nНужны калории, белки, жиры и углеводы с указанной базой '
                '(на 100 г/мл или штуки). Пришлите новую корзину из товаров с такими данными. '
                'Пропуски не считаются нулями. Исходная корзина сохранена.', 'no_data', result)
        from foodai.services.savings_presentation import macro_text
        return AgentResult(macro_text(state, self.catalog), 'ok', result,
            (['Выбрать способ экономии'] if state.get('receipt_scope') else []) +
            ['Главное меню', 'Изменить адрес'])
