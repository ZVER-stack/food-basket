"""Provider faults exercised through the same application as Telegram messages."""
from unittest.mock import AsyncMock, patch
import httpx
import pytest

from foodai.application import MODES
from foodai.services.llm import GroqLLM


@pytest.mark.parametrize('status', [400, 401, 403, 404, 413, 429, 500, 502, 503, 504])
async def test_provider_http_errors_keep_cart_and_never_expose_response(app, status):
    requests = []
    def reply(request):
        requests.append(request)
        return httpx.Response(status, json={'error': {'code': 'provider_error',
            'message': 'private provider details gsk_do_not_show'}}, headers={'retry-after': '1'})
    real = httpx.AsyncClient
    llm = GroqLLM('gsk_do_not_show', 'openai/gpt-oss-120b', 'https://provider.invalid')
    app.agents['basket'].llm = llm
    await app.handle(91, 'msk_center')
    await app.handle(91, MODES['basket'])
    await app.handle(91, 'молоко 1 л')
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw:
            real(**kw, transport=httpx.MockTransport(reply))), \
         patch('foodai.services.llm.asyncio.sleep', new=AsyncMock()):
        result = await app.handle(91, 'молоко другой марки')
    assert result.status == 'error'
    assert 'gsk_' not in result.text and 'private provider' not in result.text
    assert 'Traceback' not in result.text
    assert len(requests) == (3 if status in (429, 500, 502, 503, 504) else 1)
    assert app.storage.get(91)['basket_state']['requirements'][0]['quantity'] == '1000'


@pytest.mark.parametrize('message', ['tokens per day limit exceeded', 'requests per day limit exceeded'])
async def test_daily_limit_is_not_retried(app, message):
    requests = []
    def reply(request):
        requests.append(request)
        return httpx.Response(429, json={'error': {'message': message}})
    real = httpx.AsyncClient
    app.agents['basket'].llm = GroqLLM('secret', 'openai/gpt-oss-120b', 'https://provider.invalid')
    await app.handle(91, 'msk_center')
    await app.handle(91, MODES['basket'])
    await app.handle(91, 'молоко 1 л')
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw:
            real(**kw, transport=httpx.MockTransport(reply))):
        result = await app.handle(91, 'молоко другой марки')
    assert result.status == 'error' and 'дневной лимит' in result.text
    assert len(requests) == 1


@pytest.mark.parametrize('body', [{}, {'choices': []}, {'choices': [{}]},
                                  {'choices': [{'message': None}]}])
async def test_malformed_provider_success_never_crashes_dialogue(app, body):
    real = httpx.AsyncClient
    app.agents['basket'].llm = GroqLLM('secret', 'openai/gpt-oss-120b', 'https://provider.invalid')
    await app.handle(91, 'msk_center')
    await app.handle(91, MODES['basket'])
    await app.handle(91, 'молоко 1 л')
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw:
            real(**kw, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))):
        result = await app.handle(91, 'молоко другой марки')
    assert result.status == 'error'
    assert 'Traceback' not in result.text
    assert app.storage.get(91)['basket_state']['requirements'][0]['quantity'] == '1000'


@pytest.mark.parametrize('exception', [httpx.ReadTimeout, httpx.ConnectError])
async def test_provider_timeout_or_disconnect_is_bounded_and_cart_survives(app, exception):
    requests = []
    def reply(request):
        requests.append(request)
        raise exception('private network details', request=request)
    real = httpx.AsyncClient
    app.agents['basket'].llm = GroqLLM('secret', 'openai/gpt-oss-120b', 'https://provider.invalid')
    await app.handle(91, 'msk_center')
    await app.handle(91, MODES['basket'])
    await app.handle(91, 'молоко 1 л')
    with patch('foodai.services.llm.httpx.AsyncClient', side_effect=lambda **kw:
            real(**kw, transport=httpx.MockTransport(reply))), \
         patch('foodai.services.llm.asyncio.sleep', new=AsyncMock()):
        result = await app.handle(91, 'молоко другой марки')
    assert result.status == 'error'
    assert len(requests) == 3 and 'private network' not in result.text
    assert app.storage.get(91)['basket_state']['requirements'][0]['quantity'] == '1000'
