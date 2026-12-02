import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from foodai.doctor import inspect


def settings(tmp_path,token=''):
    p=tmp_path/'catalog.json'
    p.write_text('{"demo":true,"products":[]}',encoding='utf-8')
    return SimpleNamespace(bot_token=token,groq_api_key='',llm_mode='mock',
        model_name='openai/gpt-oss-120b',catalog_path=str(p))


async def test_doctor_without_secrets_is_actionable_and_never_calls_network(tmp_path):
    with patch('foodai.doctor.Settings.load',return_value=settings(tmp_path)), \
         patch('foodai.doctor.httpx.AsyncClient') as network:
        result=await inspect()
    assert not result['ready'] and not result['bot_token_configured']
    assert 'BOT_TOKEN' in result['problems'][0]
    network.assert_not_called()


async def test_doctor_network_only_reads_identity_and_webhook_never_consumes_or_deletes(tmp_path):
    configured=settings(tmp_path,'private-token')
    calls=[]
    def response(request):
        calls.append(request.url.path.rsplit('/',1)[-1])
        return httpx.Response(200,json={'ok':True,'result':{'username':'example_bot'} if calls[-1]=='getMe' else
            {'url':'https://private.example/webhook','pending_update_count':3}})
    real=httpx.AsyncClient
    with patch('foodai.doctor.Settings.load',return_value=configured), \
         patch('foodai.doctor.httpx.AsyncClient',side_effect=lambda **kw: real(**kw,transport=httpx.MockTransport(response))):
        result=await inspect(True)
    assert calls==['getMe','getWebhookInfo']
    assert result['telegram_username']=='example_bot' and result['webhook_configured']
    assert not result['ready']
    assert 'private-token' not in json.dumps(result) and 'private.example' not in json.dumps(result)


async def test_doctor_transport_error_never_prints_token_url(tmp_path):
    configured=settings(tmp_path,'private-token')
    def response(request):
        raise httpx.ConnectError(str(request.url),request=request)
    real=httpx.AsyncClient
    with patch('foodai.doctor.Settings.load',return_value=configured), \
         patch('foodai.doctor.httpx.AsyncClient',side_effect=lambda **kw: real(**kw,transport=httpx.MockTransport(response))):
        result=await inspect(True)
    assert not result['ready'] and 'private-token' not in json.dumps(result)
