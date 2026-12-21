from datetime import datetime
import json
import sqlite3
import httpx
from unittest.mock import patch
import pytest
from foodai.import_catalog import convert, import_data
from foodai.services.llm import GroqLLM, LLMError
from foodai.agents.basket import TOOLS


def test_import_keeps_verified_price_and_skips_inferred():
    row = {'product_id': '1', 'name': 'Молоко', 'amount': '0.93 л', 'price': '90',
           'in_stock': 'true', 'extra': {}, 'parsed_at': '2026-11-21 10:00:00'}
    product = convert(row, 'ozon_fresh', 'msk_center', row['parsed_at'], 'ordinary')
    assert product['package_qty'] == '930.00' and product['price_rub'] == '90'
    assert product['storefront_id'] == 'ozon_fresh:address:msk_center'
    with pytest.raises(ValueError):
        convert(row | {'extra': {'ordinary_price_inferred': True}}, 'ozon_fresh', 'msk_center', row['parsed_at'], 'ordinary')
    with pytest.raises(ValueError):
        convert(row, 'ozon_fresh', '8711aa123ffffff', row['parsed_at'], 'ordinary')


async def test_groq_uses_local_tools_and_retries_without_secret_leak(monkeypatch):
    requests = []
    waits = []
    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={'Retry-After': '12'})
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'Уточните количество'}}]})
    real_client = httpx.AsyncClient
    async def no_wait(seconds):
        waits.append(seconds)
    monkeypatch.setattr('foodai.services.llm.asyncio.sleep', no_wait)
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(handle), **kw)):
        response = await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
            [{'role': 'user', 'content': 'Привет'}], [])
    assert len(requests) == 2 and response['content']
    assert waits == [12]
    assert json.loads(requests[-1].content)['parallel_tool_calls'] is False


async def test_tool_generation_400_has_one_strict_json_recovery_without_losing_nulls():
    requests = []
    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(400, json={'error': {'code': 'tool_use_failed',
                'message': 'Tool choice is required, but model did not call a tool'}})
        assert 'tools' not in payload and 'tool_choice' not in payload
        assert payload['response_format']['json_schema']['strict'] is True
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': json.dumps({
            'action': {'name': 'set_requirements', 'arguments': {'items': [{'id': 'milk', 'query': 'молоко',
                'quantity': None, 'unit': None, 'brand': None, 'required_terms': None,
                'exclude_terms': None, 'exclude_brands': None}], 'replace_all': True}}})}}]})
    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(**kw, transport=httpx.MockTransport(handle))):
        result = await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
            [{'role': 'user', 'content': 'молоко'}], TOOLS[:1])
    assert len(requests) == 2
    args = json.loads(result['tool_calls'][0]['function']['arguments'])
    assert args['items'] == [{'id': 'milk', 'query': 'молоко', 'quantity': None, 'unit': None}]


async def test_unrelated_http_400_is_not_retried_or_hidden_by_recovery():
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(400, json={'error': {'code': 'invalid_request_error', 'message': 'Bad request'}})
    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(**kw, transport=httpx.MockTransport(handle))):
        with pytest.raises(LLMError, match='Корзина сохранена'):
            await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
                [{'role': 'user', 'content': 'молоко'}], TOOLS[:1])
    assert len(requests) == 1


def test_structured_recovery_cannot_execute_an_unoffered_action():
    with pytest.raises(ValueError):
        GroqLLM.decode_action({'content': '{"action":{"name":"run_python","arguments":{}}}'}, TOOLS, 'test')


async def test_failed_native_and_strict_generation_recover_with_json_mode():
    from foodai.agents.savings import TOOLS as savings_tools, validate_value
    requests = []
    items = [{'id': str(i), 'query': 'test product', 'quantity': '1', 'unit': 'g'} for i in range(5)]

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(400, json={'error': {'code': 'tool_use_failed'}})
        if len(requests) == 2:
            assert payload['response_format']['type'] == 'json_schema'
            return httpx.Response(400, json={'error': {'code': 'json_validate_failed',
                'message': 'Failed to generate JSON matching the schema'}})
        assert payload['response_format'] == {'type': 'json_object'}
        assert 'tools' not in payload and 'tool_choice' not in payload
        assert payload['max_completion_tokens'] > 1536
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({
            'action': {'name': 'set_savings_request', 'arguments': {'items': items,
                'replace_all': True, 'constraints': {'preserve_protein': True, 'locked_ids': None}}}})}}]})

    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(
            **kw, transport=httpx.MockTransport(handle))):
        result = await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
            [{'role': 'user', 'content': 'technical test'}], savings_tools[:1])
    args = json.loads(result['tool_calls'][0]['function']['arguments'])
    validate_value(args, savings_tools[0]['function']['parameters'])
    assert args['items'] == items and args['constraints'] == {'preserve_protein': True}
    assert result['_http_calls'] == 3


async def test_malformed_strict_json_can_recover_without_executing_unapproved_actions():
    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(400, json={'error': {'code': 'tool_use_failed'}})
        content = '{"action":' if len(calls) == 2 else '{"action":{"name":"run_python","arguments":{}}}'
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})

    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(
            **kw, transport=httpx.MockTransport(handle))):
        with pytest.raises(LLMError, match='некорректный ответ'):
            await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
                [{'role': 'user', 'content': 'test'}], TOOLS[:1])
    assert len(calls) == 3 and calls[-1]['response_format']['type'] == 'json_object'


@pytest.mark.parametrize('wait,seconds', [('30.1875s', 30.4375), ('1m2s', 62.25)])
def test_rate_limit_delay_uses_provider_message_when_header_is_absent(wait, seconds):
    response = httpx.Response(429, json={'error': {'message': f'Please try again in {wait}.'}})
    assert GroqLLM.retry_delay(response, 0) == pytest.approx(seconds)
    response = httpx.Response(429, headers={'Retry-After': '12'},
                             json={'error': {'message': f'Please try again in {wait}.'}})
    assert GroqLLM.retry_delay(response, 0) == 12


def test_provider_failure_logs_code_but_never_error_body_or_user_messages(tmp_path):
    from foodai.services.usage import record_usage
    target = tmp_path / 'usage.jsonl'
    request = httpx.Request('POST', 'https://api.groq.com/openai/v1/chat/completions',
                           json={'messages': [{'role': 'user', 'content': 'PRIVATE_MESSAGE'}],
                                 'response_format': {'type': 'json_object'}})
    response = httpx.Response(400, request=request,
        json={'error': {'code': 'json_validate_failed', 'message': 'PRIVATE_PROVIDER_BODY'}})
    record_usage(target, response, 'openai/gpt-oss-120b', True)
    content = target.read_text()
    assert 'PRIVATE_' not in content
    row = json.loads(content)
    assert row['error_code'] == 'json_validate_failed' and row['format'] == 'json_object'


async def test_minute_backoff_and_format_recovery_have_independent_retry_counters(monkeypatch):
    from foodai.services.usage import progress_callback
    requests, waits, notices = [], [], []

    async def sleep(seconds):
        waits.append(seconds)

    async def progress(message):
        notices.append(message)

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload.get('response_format', {}).get('type', 'tools'))
        if len(requests) in (1, 3, 5):
            return httpx.Response(429, headers={'Retry-After': '12'},
                json={'error': {'code': 'rate_limit_exceeded', 'message': 'Tokens per minute (TPM). Try again in 12s.'}})
        if len(requests) == 2:
            return httpx.Response(400, json={'error': {'code': 'tool_use_failed'}})
        if len(requests) == 4:
            return httpx.Response(400, json={'error': {'code': 'json_validate_failed'}})
        return httpx.Response(200, json={'usage': {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12},
            'choices': [{'message': {'content': json.dumps({'action': {'name': 'set_requirements',
                'arguments': {'items': [], 'replace_all': True}}})}}]})

    monkeypatch.setattr('foodai.services.llm.asyncio.sleep', sleep)
    real = httpx.AsyncClient
    token = progress_callback.set(progress)
    try:
        with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(
                **kw, transport=httpx.MockTransport(handle))):
            result = await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
                [{'role': 'user', 'content': 'test'}], TOOLS[:1])
    finally:
        progress_callback.reset(token)
    assert requests == ['tools', 'tools', 'json_schema', 'json_schema', 'json_object', 'json_object']
    assert waits == [12, 12, 12]
    assert len(notices) == 1 and 'автоматически' in notices[0]
    assert result['_http_calls'] == 6 and result['_unmetered_http_calls'] == 5


async def test_more_than_three_minute_deferrals_can_finish_without_resending_user_input(monkeypatch):
    calls, waits = [], []

    async def sleep(seconds):
        waits.append(seconds)

    def handle(request):
        calls.append(request)
        if len(calls) <= 4:
            return httpx.Response(429, json={'error': {'message': 'Rate limit TPM. Please try again in 2s.'}})
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]})

    monkeypatch.setattr('foodai.services.llm.asyncio.sleep', sleep)
    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(
            **kw, transport=httpx.MockTransport(handle))):
        result = await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
            [{'role': 'user', 'content': 'test'}], [])
    assert result['content'] == 'ok' and result['_http_calls'] == 5
    assert waits == [2.25] * 4


async def test_daily_quota_stops_instead_of_waiting_forever(monkeypatch):
    from unittest.mock import AsyncMock
    sleep = AsyncMock()
    monkeypatch.setattr('foodai.services.llm.asyncio.sleep', sleep)
    def handle(request):
        return httpx.Response(429, json={'error': {'code': 'rate_limit_exceeded',
            'message': 'Tokens per day (TPD) limit reached'}})
    real = httpx.AsyncClient
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw: real(
            **kw, transport=httpx.MockTransport(handle))):
        with pytest.raises(LLMError, match='дневной лимит') as error:
            await GroqLLM('secret', 'openai/gpt-oss-120b', 'https://api.groq.com/openai/v1').complete(
                [{'role': 'user', 'content': 'test'}], [])
    assert error.value.http_calls == 1
    sleep.assert_not_called()
