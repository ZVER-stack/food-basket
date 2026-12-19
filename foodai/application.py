import asyncio
from collections import defaultdict
from foodai.models import AgentResult

MODES = {'basket': '🛒 Где купить дешевле?', 'meal_plan': '🥗 Составить рацион',
         'cook': '🍳 Что приготовить?', 'savings': '💰 Сэкономить на покупках'}
PROMPTS = {'basket': 'Напишите, что хотите купить. Например: «Купи молоко и яйца». Если количества не хватает, я уточню.',
           'meal_plan': 'Напиши цель по КБЖУ, число дней и бюджет.',
           'cook': 'Напиши, что есть дома, сколько порций нужно и сколько времени есть на готовку.',
           'savings': 'Пришли свой список или корзину с количествами. Напиши, что заменять нельзя и какие параметры важны. Например: «Йогурт 500 г, творог 5% 400 г; белок нельзя уменьшать».'}


class Application:
    def __init__(self, storage, addresses, agents, agent_timeout=120):
        self.storage, self.addresses, self.agents = storage, addresses, agents
        self.agent_timeout = agent_timeout
        self.locks = defaultdict(asyncio.Lock)

    async def handle(self, user_id, text='', location=None):
        async with self.locks[user_id]:
            state = self.storage.get(user_id)
            revision = getattr(self.addresses.catalog, 'revision', None)
            if revision and state.get('catalog_revision') != revision:
                # Keep the user's address; stale SKU selections and totals must be rebuilt.
                for key in ('basket_state', 'agent_states', 'last_result', 'history'):
                    state.pop(key, None)
                state['catalog_revision'] = revision
            text = (text or '').strip()
            if len(text) > 4000:
                return AgentResult('Напишите сообщение до 4 000 символов. Сохранённый список не изменён.', 'need_clarification')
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
                    'Цены берутся из каталога зоны, доставка уточняется в магазине. '
                    'Адреса определяются через Photon, © OpenStreetMap contributors.', 'ok')
            if text in ('Изменить адрес', '/address'):
                state = {'mode': 'WAIT_ADDRESS', 'zone_id': None, 'history': []}
                self.storage.save(user_id, state)
                return AgentResult('Напишите свой адрес в Москве: улицу и номер дома. Можно отправить геопозицию.', 'need_clarification')
            if text in ('/start', '/menu', 'Главное меню', 'Назад'):
                state['mode'] = 'MAIN_MENU' if state.get('zone_id') else 'WAIT_ADDRESS'
                self.storage.save(user_id, state)
                address = self.addresses.zone_info(state['zone_id']) if state.get('zone_id') else {}
                return AgentResult(('📍 ' + (state.get('address_display') or address['catalog_address'] or address['zone_name']) + '\nВыберите раздел.')
                                   if address else 'Напишите свой адрес в Москве: улицу и номер дома. Можно отправить геопозицию.', 'ok')
            if not state.get('zone_id'):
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
                state['mode'] = modes[text]
                self.storage.save(user_id, state)
                return AgentResult(PROMPTS[state['mode']], 'ok')
            if state['mode'] not in MODES:
                return AgentResult('Выбери раздел кнопкой в меню.', 'need_clarification')
            mode = state['mode']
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
            state['basket_state'] = context.get('basket_state', {})
            state.setdefault('agent_states', {})[mode] = context.get('agent_state', {})
            state['history'] = (state.get('history', []) + [{'user': text, 'assistant': result.text, 'status': result.status}])[-6:]
            structured = {k: v for k, v in result.structured.items() if k != 'tool_trace'}
            state['last_result'] = structured
            self.storage.save(user_id, state)
            return result
