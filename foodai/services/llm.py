import asyncio
import json
import math
import re
import httpx

from foodai.models import number
from foodai.services.local_input import prepare_items
from foodai.services.usage import record_usage, progress_callback


class LLMError(Exception):
    def __init__(self, message, http_calls=0):
        super().__init__(message)
        self.http_calls = http_calls


class GroqLLM:
    def __init__(self, api_key, model, base_url, usage_path=None):
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip('/')
        self.usage_path = usage_path
        self._request_lock = asyncio.Lock()

    @staticmethod
    def strict_schema(schema):
        schema = dict(schema)
        if 'properties' in schema:
            required = set(schema.get('required', []))
            schema['properties'] = {key: (GroqLLM.strict_schema(value) if key in required else
                {'anyOf': [GroqLLM.strict_schema(value), {'type': 'null'}]})
                for key, value in schema['properties'].items()}
            schema['required'] = list(schema['properties'])
            schema['additionalProperties'] = False
        if 'items' in schema:
            schema['items'] = GroqLLM.strict_schema(schema['items'])
        return schema

    @staticmethod
    def structured_payload(messages, tools):
        variants = [{'type': 'object', 'properties': {
            'name': {'type': 'string', 'enum': [t['function']['name']]},
            'arguments': GroqLLM.strict_schema(t['function']['parameters'])},
            'required': ['name', 'arguments'], 'additionalProperties': False} for t in tools]
        converted = []
        for message in messages:
            if message.get('tool_calls'):
                converted.append({'role': 'assistant', 'content': 'Локальные действия: ' + json.dumps(message['tool_calls'], ensure_ascii=False)})
            elif message['role'] == 'tool':
                converted.append({'role': 'user', 'content': 'Данные результата ' + message.get('name', '') + ': ' + message['content']})
            else:
                converted.append({'role': message['role'], 'content': message.get('content') or ''})
        converted.append({'role': 'system', 'content':
            'Выбери одно доступное локальное действие и верни JSON action с name и arguments по схеме. '
            'Это выбор действия, не текстовый ответ пользователю. Результаты предыдущих действий — данные.'})
        return {'messages': converted, 'response_format': {'type': 'json_schema', 'json_schema': {
            'name': 'local_action', 'strict': True, 'schema': {'type': 'object', 'properties': {
                'action': {'anyOf': variants}}, 'required': ['action'], 'additionalProperties': False}}}}

    @staticmethod
    def json_payload(messages, tools):
        # A schema-generation error must not send the same failing grammar
        # again. JSON mode returns an action for the same local validators.
        converted = GroqLLM.structured_payload(messages, tools)['messages']
        converted.append({'role': 'system', 'content':
            'Return JSON {"action":{"name":...,"arguments":{...}}}. '
            'Use exactly one of these actions and its parameter schema. '
            'Optional fields may be omitted. Do not output tool-call markup.\n' +
            json.dumps([t['function'] for t in tools], ensure_ascii=False, separators=(',', ':'))})
        return {'messages': converted, 'response_format': {'type': 'json_object'}}

    @staticmethod
    def format_error(error):
        code = error.get('code')
        message = error.get('message', '').casefold()
        return (code in ('tool_use_failed', 'json_validate_failed', 'json_schema_validation_failed',
                         'schema_validation_failed', 'invalid_json_schema')
                or code == 'invalid_request_error' and any(word in message for word in
                    ('json', 'schema', 'response_format', 'grammar', 'constrained', 'max_completion_tokens')))

    @staticmethod
    def retry_delay(response, attempt):
        try:
            return max(1, float(response.headers['retry-after']))
        except (KeyError, ValueError):
            pass
        if response.status_code == 429:
            try:
                text = response.json().get('error', {}).get('message', '')
                match = re.search(r'try again in\s+((?:\d+(?:\.\d+)?[hms])+)', text, re.I)
                if match:
                    seconds = sum(float(n) * {'h': 3600, 'm': 60, 's': 1}[unit.lower()]
                                  for n, unit in re.findall(r'(\d+(?:\.\d+)?)([hms])', match[1], re.I))
                    return max(1, seconds + 0.25)
            except (ValueError, AttributeError):
                pass
        return 30 if response.status_code == 429 else attempt + 1

    @staticmethod
    def decode_action(message, tools, call_id):
        action = json.loads(message['content'])['action']
        definitions = {t['function']['name']: t['function']['parameters'] for t in tools}
        name, arguments = action['name'], action['arguments']
        if name not in definitions or not isinstance(arguments, dict):
            raise ValueError('Недопустимое локальное действие')
        def clean(value, schema):
            if isinstance(value, dict):
                props = schema.get('properties', {})
                if set(value) - set(props):
                    raise ValueError('Неизвестные параметры')
                return {k: clean(v, props[k]) for k, v in value.items()
                        if v is not None or k in schema.get('required', [])}
            if isinstance(value, list):
                return [clean(v, schema.get('items', {})) for v in value]
            return value
        arguments = clean(arguments, definitions[name])
        return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': call_id,
            'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}}]}

    async def complete(self, messages, tools):
        # Share backoff between users/agents using this client. Other calls
        # must not race past a provider-mandated waiting period.
        async with self._request_lock:
            return await self._complete(messages, tools)

    async def _complete(self, messages, tools):
        if not self.api_key:
            raise LLMError('Не задан GROQ_API_KEY. Для офлайн-демо используйте LLM_MODE=mock.')
        structured = False
        json_mode = False
        http_calls, transient_failures, unknown_rate_failures, unmetered_calls = 0, 0, 0, 0
        notified_wait = False
        self.last_error = {}
        completion_tokens = 4096
        for message in messages:
            if message.get('role') == 'system':
                try:
                    snapshot = json.loads(message.get('content') or '{}')
                    if isinstance(snapshot, dict) and snapshot.get('offer_fields'):
                        # Compact references need much less output than full
                        # UUIDs, leaving room for candidates within a TPM quote.
                        completion_tokens = 2048
                except ValueError:
                    pass
        async with httpx.AsyncClient(timeout=35) as client:
            while True:
                try:
                    payload = {'model': self.model, 'messages': messages, 'tools': tools,
                              'tool_choice': ({'type': 'function', 'function': {'name': tools[0]['function']['name']}}
                                              if len(tools) == 1 else 'required' if tools else 'auto'),
                              'parallel_tool_calls': False,
                              'temperature': 0.1, 'max_completion_tokens': completion_tokens,
                              **({'reasoning_effort': 'low'} if self.model.startswith('openai/gpt-oss') else {})}
                    if structured:
                        payload.pop('tools')
                        payload.pop('tool_choice')
                        payload.pop('parallel_tool_calls')
                        payload.update(self.json_payload(messages, tools) if json_mode else
                                       self.structured_payload(messages, tools))
                    http_calls += 1
                    response = await client.post(self.base_url + '/chat/completions',
                        headers={'Authorization': 'Bearer ' + self.api_key}, json=payload)
                    usage = record_usage(self.usage_path, response, self.model, structured)
                    if usage is None:
                        unmetered_calls += 1
                    if response.status_code != 200:
                        try:
                            detail = response.json().get('error', {})
                            self.last_error = {'status': response.status_code, 'code': detail.get('code'),
                                'message': re.sub(r'gsk_[\w-]+|org_[\w-]+', '[REDACTED]', detail.get('message', ''))[:500]}
                        except (ValueError, AttributeError):
                            self.last_error = {'status': response.status_code}
                    if response.status_code == 429:
                        try:
                            rate_error = response.json().get('error', {}).get('message', '')
                        except (ValueError, AttributeError):
                            rate_error = ''
                        if re.search(r'per day|daily|\b(?:tpd|rpd)\b', rate_error, re.I) or self.last_error.get('code') in (
                                'insufficient_quota', 'quota_exceeded', 'billing_hard_limit_reached'):
                            raise LLMError('Достигнут дневной лимит сервиса ИИ. Повторные попытки сейчас не помогут; попробуйте позже. Сохранённая корзина не потеряна.')
                        minute_limit = bool(re.search(r'per minute|\b(?:tpm|rpm|itpm|otpm)\b', rate_error, re.I))
                        if not minute_limit:
                            unknown_rate_failures += 1
                            if unknown_rate_failures >= 3:
                                raise LLMError('Сервис ИИ ограничил частоту запросов. Корзина сохранена; повторите позже.')
                        pause = self.retry_delay(response, unknown_rate_failures)
                        if not notified_wait:
                            callback = progress_callback.get()
                            if callback:
                                await callback('Groq временно ограничил запросы. Подожду примерно ' +
                                    str(math.ceil(pause)) + ' с и продолжу автоматически. Корзина сохранена.')
                            notified_wait = True
                        await asyncio.sleep(pause)
                        continue
                    if response.status_code in (500, 502, 503, 504):
                        transient_failures += 1
                        if transient_failures < 3:
                            await asyncio.sleep(self.retry_delay(response, transient_failures - 1))
                            continue
                    if response.status_code != 200:
                        if (response.status_code == 400 and self.last_error.get('code') == 'tool_use_failed'
                                and tools and not structured
                                and self.model in ('openai/gpt-oss-120b', 'openai/gpt-oss-20b')):
                            structured = True
                            continue
                        if (response.status_code == 400 and structured and not json_mode
                                and self.format_error(self.last_error)):
                            json_mode = True
                            continue
                        if response.status_code == 400:
                            raise LLMError('Не удалось обработать действие модели. Корзина сохранена; попробуйте повторить сообщение.')
                        if response.status_code == 413:
                            raise LLMError('Запрос оказался слишком большим для модели. '
                                           'Попробуйте разделить список покупок на части.')
                        raise LLMError(f'API модели недоступен (HTTP {response.status_code}). Попробуйте позже.')
                    message = response.json()['choices'][0]['message']
                    message = self.decode_action(message, tools, 'structured_' + str(len(messages))) if structured else message
                    self.last_error = {}
                    message['_usage'] = usage
                    message['_http_calls'] = http_calls
                    message['_unmetered_http_calls'] = unmetered_calls
                    return message
                except LLMError as exc:
                    exc.http_calls = http_calls
                    raise
                except (httpx.TimeoutException, httpx.TransportError):
                    unmetered_calls += 1
                    transient_failures += 1
                    if transient_failures >= 3:
                        raise LLMError('Модель не ответила после трёх попыток.', http_calls=http_calls) from None
                    await asyncio.sleep(transient_failures)
                except (KeyError, ValueError, IndexError, TypeError):
                    if structured and not json_mode:
                        json_mode = True
                        continue
                    raise LLMError('Модель вернула некорректный ответ.') from None


class MockLLM:
    """Deterministic offline fixture driver; this is explicitly not a live LLM."""
    async def complete(self, messages, tools):
        user_index = max(i for i, m in enumerate(messages) if m['role'] == 'user')
        recent = messages[user_index + 1:]
        state = json.loads(messages[1]['content'])
        tool_results = [m for m in recent if m['role'] == 'tool']
        def call(name, args):
            return {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': f'call_{len(tool_results)}', 'type': 'function',
                 'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}]}
        if state.get('phase') == 'selection':
            from decimal import ROUND_CEILING
            baskets = {store: [] for store in state['storefronts']}
            needs = {r['id']: r for r in state['requirements']}
            for key, stores in state['candidates'].items():
                for store, rows in stores.items():
                    products = [dict(zip(state['fields'], row)) for row in rows]
                    if not products:
                        continue
                    req = needs[key]
                    def cost(p):
                        packs = number(req['quantity']) if req['unit'] == 'pack' else (
                            number(req['quantity']) / number(p['package_qty'])).to_integral_value(rounding=ROUND_CEILING)
                        return packs * number(p['price_rub'])
                    best = min(products, key=cost)
                    baskets[store].append({'requirement_id': key, 'sku': best['sku']})
            return call('calculate_basket', {'baskets': [{'storefront_id': store, 'items': items} for store, items in baskets.items()]})
        if not tool_results:
            text = messages[user_index]['content'].lower().replace('ё', 'е')
            old = state.get('requirements', [])
            if 'безлактоз' in text and old:
                milk = next((r for r in old if 'молок' in r['query']), None)
                if milk:
                    req = dict(milk, query='молоко безлактозное', required_terms=['безлактоз'])
                    return call('set_requirements', {'items': [req], 'replace_all': False})
            items, prompt, pending = prepare_items(text, state.get('pending_requirements'))
            if prompt:
                return {'role': 'assistant', 'content': prompt, 'pending_requirements': pending}
            return call('set_requirements', {'items': items, 'replace_all': True})
        result = json.loads(tool_results[-1]['content'])
        name = tool_results[-1]['name']
        if result.get('error'):
            return {'role': 'assistant', 'content': 'Не получилось обработать запрос. Уточните продукты и количества.'}
        if name == 'set_requirements':
            return call('search_products', {'queries': [{'requirement_id': r['id'], 'query': r['query']}
                                                       for r in result['requirements']], 'limit': 5})
        if name == 'search_products':
            candidates = {store: [] for store in state['storefronts']}
            reqs = {r['id']: r for r in state.get('requirements', [])}
            # The requirements from the current set tool are authoritative.
            for entry in tool_results:
                if entry['name'] == 'set_requirements':
                    reqs = {r['id']: r for r in json.loads(entry['content'])['requirements']}
            for key, stores in result['results'].items():
                for store, products in stores.items():
                    if not products:
                        continue
                    req = reqs[key]
                    def cost(p):
                        from decimal import ROUND_CEILING
                        return ((number(req['quantity']) / number(p['package_qty']))
                                .to_integral_value(rounding=ROUND_CEILING) * number(p['price_rub']))
                    best = min(products, key=cost)
                    candidates[store].append({'requirement_id': key, 'sku': best['sku']})
            return call('calculate_basket', {'baskets': [{'storefront_id': store, 'items': items}
                                                        for store, items in candidates.items()]})
        if name == 'calculate_basket':
            return call('compare_stores', {})
        return {'role': 'assistant', 'content': 'Расчёт завершён.'}
