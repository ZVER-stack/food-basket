"""Agent 4: optimize a confirmed basket's composition, quantities and checkout."""
import asyncio
from copy import deepcopy
import re

from foodai.agents.savings import SavingsAgent
from foodai.models import AgentResult, number
from foodai.presentation import money, decimal_text
from foodai.services.macro_optimizer import optimize_macros, original_lines, verified_macros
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
        result.text += '\nДля исходного подбора при наличии выбора использованы карточки с полными проверенными КБЖУ. Это выбранные товары для подтверждения, а не ваш прежний чек.'
        options = options_from_text('',state.get('macro_options'))
        state['macro_options'] = options
        result.text += ('\n\nОптимизация КБЖУ: продукты и их количества можно менять. '
                        if options.get('cross_products', True) else '\n\nОптимизация КБЖУ: меняются бренды, фасовки и количества. ')
        result.text += ('Калории, жиры и углеводы — в пределах ±' + options['tolerance_pct'] +
                        '%, белок — не ниже исходного и не выше +' + options['tolerance_pct'] + '%.'
                        '\nСохраняются группы продуктов. Зафиксированные товары остаются с прежним количеством.'
                        '\nКБЖУ считаются для используемого количества, цена — за целые упаковки.')
        if options.get('cross_products', True):
            result.text += '\nДля сырого мяса и рыбы допускаются другие виды и добавление масла.'
        if options.get('budget'):
            result.text += '\nБюджет: ' + money(options['budget']) + '.'
        unknown = [s['product']['name'] for s in original_lines(state, self.catalog) if not verified_macros(s['product'])]
        if not unknown:
            totals = state['baseline']['nutrition']['totals']
            result.text += '\nКБЖУ исходного количества: ' + '; '.join(
                label + ' ' + decimal_text(totals[key]) for key, label in
                (('kcal', 'ккал'), ('protein', 'белки, г'), ('fat', 'жиры, г'), ('carbs', 'углеводы, г'))) + '.'
        result.structured['optimization_options'] = dict(options)
        return result

    async def run(self, user_text, context):
        if not isinstance(user_text, str) or not user_text.strip() or len(user_text) > 4000:
            return AgentResult('Пришлите корзину с количествами, до 4000 символов.', 'need_clarification')
        state = context.setdefault('agent_state', {})
        if state.get('engine') != ENGINE or state.get('zone_id') != context.get('zone_id'):
            state.clear()
            state.update(version=1, zone_id=context.get('zone_id'), constraints={}, engine=ENGINE)
        if state.get('macro_rules_version') != 4:
            state.pop('macro_result', None)
            state['macro_rules_version'] = 4
        if state.get('confirmed') and state.get('macro_result') and normalized(user_text).strip(' .!?') in (
                'сколько сэкономлю', 'сколько экономия', 'покажи результат', 'покажи корзину', 'итого'):
            return self._render_macros(state)
        fresh, _, pending = local_request(user_text)
        new_list = bool((fresh or pending) and starts_new_request(user_text))
        try:
            options = options_from_text(user_text, None if new_list else state.get('macro_options'))
        except ValueError as exc:
            return AgentResult(str(exc), 'need_clarification')
        state['macro_options'] = options
        if not state.get('requirements') and not new_list and re.search(r'сохраненн|мою корзину|эту корзину|текущую корзину', normalized(user_text)):
            if self._adopt_saved_basket(context, state):
                state['confirmed'] = False
                return self._confirmation(state, [])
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
            confirm = normalized(user_text).strip(' .!?') in ('да', 'подтверждаю', 'подтвердить корзину', 'подтверждаю корзину', 'согласен', 'согласна')
            if not state.get('confirmed'):
                if not confirm:
                    return self._confirmation(state, [])
                self._confirm(state, 'user_confirmed')
            state['macro_result'] = await asyncio.to_thread(optimize_macros, self.catalog, deepcopy(state), options)
            if (state['macro_result'].get('reason') == 'no_verified_nutrition'
                    and not state['constraints'].get('nutrition_limits')):
                state['macro_result']['price_alternative'] = await asyncio.to_thread(
                    optimize_price, self.catalog, deepcopy(state), options)
            return self._render_macros(state)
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
            return self._confirmation(state, result.structured.get('tool_trace', []))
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
