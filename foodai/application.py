import asyncio
from collections import defaultdict
from foodai.models import AgentResult
from foodai.services.usage import progress_callback
from foodai.services.screenshot_cart import START
from foodai.services.local_input import is_cart_reset
from foodai.services.savings_input import local_request
import logging

MODES = {'basket': '🛒 Где купить дешевле?', 'meal_plan': '🥗 Составить рацион',
         'cook': '🍳 Что приготовить?', 'savings': '💰 Сэкономить на покупках'}
PROMPTS = {'basket': 'Напишите, что хотите купить. Например: «Купи молоко и яйца». Если количества не хватает, я уточню.',
           'meal_plan': 'Напишите цели по КБЖУ и бюджет на один день. Например: «2200 ккал, белка не менее 140 г, до 900 ₽, 1 порция, без рыбы».',
           'cook': 'Напиши, что есть дома, сколько порций нужно и сколько времени есть на готовку.',
           'savings': 'Пришлите корзину с количествами: подберу более дешёвый состав, сохраняя КБЖУ. '
                      'Продукты и количества можно менять; зафиксированные позиции сохраняются. '
                      'Допуск КБЖУ — 5%, белок не снижается. Пример: «Творог ВкусВилл 5% 400 г». '
                      'Для расчёта нужны проверенные КБЖУ товаров. Сначала покажу исходную корзину для подтверждения.'}


class Application:
    def __init__(self, storage, addresses, agents, agent_timeout=120):
        self.storage, self.addresses, self.agents = storage, addresses, agents
        self.agent_timeout = agent_timeout
        self.locks = defaultdict(asyncio.Lock)
        self.active_tasks = {}
        self.screenshot_cart = None

    async def handle_image(self, user_id, image):
        previous = self.active_tasks.get(user_id)
        if previous and previous is not asyncio.current_task() and not previous.done():
            previous.cancel()
        async with self.locks[user_id]:
            state = self.storage.get(user_id)
            if not state.get('zone_id'):
                return AgentResult('Сначала укажите адрес или зону, затем выберите сервис и отправьте скриншот.', 'need_clarification')
            if state.get('mode') != 'savings':
                return AgentResult('Нажмите «💰 Сэкономить на покупках», выберите сервис и отправьте скриншот.', 'need_clarification')
            if self.screenshot_cart is None:
                return AgentResult('Распознавание изображений не настроено в этой сборке.', 'no_data')
            current = asyncio.current_task()
            self.active_tasks[user_id] = current
            try:
                result = await self.screenshot_cart.receive(state, image)
                result = self._auto_commit_receipt(state, result)
                self.storage.save(user_id, state)
            finally:
                if self.active_tasks.get(user_id) is current:
                    self.active_tasks.pop(user_id, None)
        if isinstance(result, str):
            return await self.handle(user_id, result)
        return result

    def _auto_commit_receipt(self, state, result):
        if (isinstance(result, AgentResult) and self.screenshot_cart is not None
                and state.get('screenshot_cart', {}).get('phase') == 'review'
                and any(action['data'].endswith(':confirm') for action in result.structured.get('screen_actions', []))):
            return self.screenshot_cart.commit(state)
        return result

    async def handle(self, user_id, text='', location=None, on_progress=None):
        # Menu navigation must remain available while a provider asks us to
        # wait. Cancel the previous in-flight request before acquiring its lock.
        if ((text or '').strip() in ('/start', '/menu', 'Главное меню', 'Назад', 'Изменить адрес', '/address')
                or (text or '').strip() in MODES.values() or is_cart_reset(text)):
            previous = self.active_tasks.get(user_id)
            if previous and previous is not asyncio.current_task() and not previous.done():
                previous.cancel()
        async with self.locks[user_id]:
            state = self.storage.get(user_id)
            revision = getattr(self.addresses.catalog, 'revision', None)
            if revision and state.get('catalog_revision') != revision:
                # Keep the user's address; stale SKU selections and totals must be rebuilt.
                for key in ('basket_state', 'agent_states', 'last_result', 'history', 'screenshot_cart', 'pending_request'):
                    state.pop(key, None)
                state['catalog_revision'] = revision
            text = (text or '').strip()
            if len(text) > 4000:
                return AgentResult('Напишите сообщение до 4 000 символов. Сохранённый список не изменён.', 'need_clarification')
            if is_cart_reset(text):
                mode = 'savings' if state.get('mode') == 'savings' else 'basket'
                state.setdefault('agent_states', {}).pop(mode, None)
                if mode == 'basket':
                    state['basket_state'] = {'zone_id': state.get('zone_id'), 'draft': [], 'requirements': []}
                else:
                    state.pop('screenshot_cart', None)
                state['history'] = []
                for key in ('last_result', 'pending_request'):
                    state.pop(key, None)
                if not state.get('zone_id'):
                    state['mode'] = 'WAIT_ADDRESS'
                    result = AgentResult('Корзина очищена. Укажите адрес, чтобы начать покупки.', 'need_clarification')
                elif mode == 'savings' and self.screenshot_cart is not None:
                    result = self.screenshot_cart.begin(state)
                    result.text = 'Корзина очищена.\n' + result.text
                else:
                    state['mode'] = mode
                    result = AgentResult('Корзина пуста. Напишите новый список покупок.', 'ok', buttons=['Очистить корзину'])
                self.storage.save(user_id, state)
                return result
            if text.startswith('/') and text not in ('/start', '/menu', '/help', '/address') and not (
                    state.get('mode') == 'cook' and text in ('/recipe', '/basket')):
                return AgentResult('Неизвестная команда. /menu — главное меню, /help — помощь. Сохранённый список не изменён.', 'need_clarification')
            if state.get('zone_id') and not self.addresses.catalog.storefronts(state['zone_id']):
                state = {'mode': 'WAIT_ADDRESS', 'zone_id': None, 'history': []}
                self.storage.save(user_id, state)
                return AgentResult('Сохранённая зона больше недоступна. Укажите адрес в Москве: улицу и номер дома.', 'need_clarification')
            if state.get('zone_id') and state.get('mode') not in (*MODES, 'MAIN_MENU'):
                state['mode'] = 'MAIN_MENU'
                self.storage.save(user_id, state)
                return AgentResult('Выберите раздел кнопкой в меню. Ваш адрес сохранён.', 'need_clarification')
            if text == '/help':
                return AgentResult('Отправьте свой адрес в Москве (улица и дом) либо геопозицию, затем выберите раздел. '
                    'Для корзины укажите продукты и количества. /menu — главное меню. '
                    '/clear — очистить корзину и начать заново. '
                    'Цены берутся из каталога зоны, доставка уточняется в магазине. '
                    'Адреса определяются через Photon, © OpenStreetMap contributors.', 'ok')
            if text in ('Изменить адрес', '/address'):
                state = {'mode': 'WAIT_ADDRESS', 'zone_id': None, 'history': []}
                self.storage.save(user_id, state)
                return AgentResult('Напишите свой адрес в Москве: улицу и номер дома. Можно отправить геопозицию.', 'need_clarification')
            if text in ('/start', '/menu', 'Главное меню', 'Назад'):
                state.pop('screenshot_cart', None)
                state['mode'] = 'MAIN_MENU' if state.get('zone_id') else 'WAIT_ADDRESS'
                self.storage.save(user_id, state)
                address = self.addresses.zone_info(state['zone_id']) if state.get('zone_id') else {}
                return AgentResult(('📍 ' + (state.get('address_display') or address['catalog_address'] or address['zone_name']) + '\nВыберите раздел.')
                                   if address else 'Напишите свой адрес в Москве: улицу и номер дома. Можно отправить геопозицию.', 'ok')
            if not state.get('zone_id'):
                if text == START or text in MODES.values():
                    return AgentResult('Сначала укажите адрес или геопозицию для выбора зоны каталога.', 'need_clarification')
                resolved = await self.addresses.resolve_user_address(address=text, **(location or {}))
                if resolved['status'] != 'resolved':
                    messages = {
                        'unavailable': 'Сервис определения адреса временно недоступен. Попробуйте позже или отправьте точку дома на карте.',
                        'not_found': 'Не нашёл точный дом в адресном справочнике. Отправьте точку дома на карте: скрепка → «Геопозиция» → найдите дом → отправьте выбранную точку. Можно прислать ссылку Google Maps с координатами.',
                        'outside_moscow': 'Полученная точка находится далеко от Москвы. Если вы сейчас не у дома, выберите дом на карте вручную: скрепка → «Геопозиция» → найдите адрес → отправьте выбранную точку.',
                        'outside_coverage': 'Эта точка находится за пределами десяти зон, для которых сейчас есть товары. Выберите точку дома внутри зоны обслуживания.',
                        'invalid_location': 'Не удалось прочитать координаты. Отправьте точку дома через «Геопозиция» или ссылку Google Maps с координатами.',
                        'need_house_details': 'Уточните корпус или строение. В справочнике есть:\n' + '\n'.join(resolved.get('suggestions', [])) + '\nНапишите полный адрес подходящего дома или отправьте его точку на карте.'}
                    return AgentResult(messages.get(resolved['status'],
                        'Не удалось однозначно определить дом. Укажите улицу, дом и корпус либо выберите дом на карте.'), 'need_clarification')
                state.update(mode='MAIN_MENU', zone_id=resolved['zone_id'], address_source=resolved['source'],
                             address_value=location or text,
                             address_display=resolved.get('user_address') or
                             ('Геопозиция · ' + resolved['zone_name'] if location else resolved['catalog_address']))
                self.storage.save(user_id, state)
                label = state['address_display'] or resolved['zone_name']
                return AgentResult('📍 ' + label + '\nЗона: ' + resolved['zone_name'] +
                                   '\nВыберите раздел.\nАдресные данные: © OpenStreetMap contributors.', 'ok')
            modes = {label: mode for mode, label in MODES.items()}
            if text in modes:
                state.pop('screenshot_cart', None)
                state['mode'] = modes[text]
                state.pop('pending_request', None)
                if state['mode'] == 'savings' and self.screenshot_cart is not None:
                    saved = state.get('agent_states', {}).get('savings', {})
                    if saved.get('baseline'):
                        result = AgentResult('Корзина сохранена. Напишите, что изменить, или покажите текущий список.', 'ok',
                                             buttons=['Покажи корзину', START, 'Очистить корзину'])
                    else:
                        result = self.screenshot_cart.begin(state)
                    self.storage.save(user_id, state)
                    return result
                meal = self.agents.get('meal_plan')
                if state['mode'] == 'meal_plan' and hasattr(meal, 'start_form'):
                    session = state.setdefault('agent_states', {}).setdefault('meal_plan', {})
                    result = meal.start_form(session)
                    self.storage.save(user_id, state)
                    return result
                self.storage.save(user_id, state)
                return AgentResult(PROMPTS[state['mode']], 'ok', buttons=['Главное меню', 'Изменить адрес'])
            if self.screenshot_cart is not None:
                if state.get('mode') == 'savings' and state.get('screenshot_cart', {}).get('phase') in ('service', 'photo'):
                    try:
                        products, _, _ = local_request(text)
                    except (ValueError, TypeError):
                        products = []
                    if products:
                        state.pop('screenshot_cart', None)
                screen_result = self.screenshot_cart.handle_text(state, text)
                screen_result = self._auto_commit_receipt(state, screen_result)
                if isinstance(screen_result, AgentResult):
                    self.storage.save(user_id, state)
                    return screen_result
                if isinstance(screen_result, str):
                    text = screen_result
            if text.startswith('scart:'):
                return AgentResult('Скриншот больше не активен. Нажмите «💰 Сэкономить на покупках», чтобы начать заново.', 'need_clarification', buttons=['Главное меню'])
            if state['mode'] not in MODES:
                return AgentResult('Выбери раздел кнопкой в меню.', 'need_clarification')
            mode = state['mode']
            pending = state.get('pending_request', {})
            if pending.get('mode') == mode and text.casefold().strip(' .!?') in (
                    'продолжи', 'продолжить', 'повтори', 'повторить'):
                text = pending['text']
            agent = self.agents.get(mode)
            if agent is None:
                return AgentResult('Агент пока подключается. ' + PROMPTS[mode], 'partial')
            if not text or len(text) > 4000:
                return AgentResult('Напиши текстовый запрос до 4 000 символов.', 'need_clarification')
            context = {'zone_id': state['zone_id'], 'basket_state': state.get('basket_state', {}),
                       **self.addresses.zone_info(state['zone_id']),
                       'user_address': state.get('address_display', ''),
                       'history': state.get('history', []), 'last_result': state.get('last_result', {}),
                       'agent_state': state.get('agent_states', {}).get(mode, {}),
                       'catalog': self.addresses.catalog,
                       'storefronts': self.addresses.catalog.storefronts(state['zone_id'])}

            async def report_progress(message):
                state.setdefault('agent_states', {})[mode] = context.get('agent_state', {})
                state['basket_state'] = context.get('basket_state', {})
                state['pending_request'] = {'mode': mode, 'text': text}
                self.storage.save(user_id, state)
                if on_progress:
                    try:
                        await on_progress(message)
                    except Exception:
                        logging.getLogger(__name__).warning('Could not deliver progress notice')

            progress_token = progress_callback.set(report_progress)
            current_task = asyncio.current_task()
            self.active_tasks[user_id] = current_task
            try:
                operation = agent.run(text, context) if hasattr(agent, 'run') else agent(text, context)
                result = await asyncio.wait_for(operation, timeout=self.agent_timeout)
                if isinstance(result, dict):
                    result = AgentResult(**result)
                if (not isinstance(result, AgentResult) or not isinstance(result.text, str) or not result.text.strip()
                        or result.status not in ('ok', 'partial', 'no_data', 'need_clarification', 'error')
                        or not isinstance(result.structured, dict) or not isinstance(result.buttons, list)
                        or any(not isinstance(button, str) for button in result.buttons)):
                    raise ValueError('Invalid agent response')
                if '_usage' in context:
                    result.structured['usage'] = context['_usage']
            except asyncio.TimeoutError:
                result = AgentResult('Сервис ИИ отвечает слишком долго. Список сохранён. Попробуйте ещё раз или откройте /menu.', 'error')
            except Exception:
                # Do not send stack traces, addresses, tokens or API bodies to Telegram.
                return AgentResult('Не удалось выполнить запрос. Попробуйте ещё раз или вернитесь в меню.', 'error')
            finally:
                progress_callback.reset(progress_token)
                if self.active_tasks.get(user_id) is current_task:
                    self.active_tasks.pop(user_id, None)
            state['basket_state'] = context.get('basket_state', {})
            state.setdefault('agent_states', {})[mode] = context.get('agent_state', {})
            state['history'] = (state.get('history', []) + [{'user': text, 'assistant': result.text, 'status': result.status}])[-6:]
            structured = {k: v for k, v in result.structured.items() if k != 'tool_trace'}
            state['last_result'] = structured
            if result.status == 'error':
                state['pending_request'] = {'mode': mode, 'text': text}
            else:
                state.pop('pending_request', None)
            self.storage.save(user_id, state)
            return result
