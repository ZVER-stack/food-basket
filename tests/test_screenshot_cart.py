from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
import json
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image
import pytest

from test_macro_optimizer import macro_catalog
from foodai.application import Application, MODES
from foodai.agents.macro_savings import MacroSavingsAgent
from foodai.services.address import AddressService
from foodai.services.cart_vision import GroqCartVision, prepare_image, validate_extraction
from foodai.services.llm import LLMError
from foodai.services.savings_mock import SavingsMockLLM
from foodai.services.screenshot_cart import ScreenshotCart, START
from foodai.storage import Storage


def extraction(**kwargs):
    value = {'complete': True, 'goods_total': '1000', 'unallocated_discount': False, 'items': [
        {'name': 'Стейк говяжий', 'sku': 'beef', 'package_qty': '300', 'package_unit': 'g',
         'packs': '1', 'unit_price': '1000', 'line_total': '1000', 'uncertain': False}]}
    value.update(kwargs)
    return value


def state():
    return {'mode': 'savings', 'zone_id': 'msk_center'}


@pytest.fixture
def flow(macro_catalog):
    vision = AsyncMock()
    vision.extract.return_value = extraction()
    return ScreenshotCart(macro_catalog, vision)


async def review(flow, payload=None):
    s = state()
    flow.begin(s); flow.handle_text(s, 'ВкусВилл')
    if payload is not None:
        flow.vision.extract.return_value = payload
    result = await flow.receive(s, b'test image is stubbed')
    return s, result


async def test_exact_card_preserves_screenshot_price_packages_and_scope(flow):
    s, result = await review(flow)
    assert 'Подтвердить распознавание' in str(result.structured)
    ready = flow.handle_text(s, 'scart:' + s['screenshot_cart']['id'] + ':confirm')
    assert ready.status == 'need_clarification' and s['screenshot_cart']['phase'] == 'strategy'
    assert flow.handle_text(s, 'scart:' + s['screenshot_cart']['id'] + ':mode:flexible') == 'продолжи'
    a = s['agent_states']['savings']
    assert a['baseline']['basket']['total'] == '1000'  # catalog price is 600
    assert a['baseline']['basket']['lines'][0]['package_price'] == '1000'
    assert a['requirements'][0]['quantity'] == '300'
    assert a['receipt_scope'] == {'service': 'vkusvill', 'storefront_id': 'vkusvill:test', 'price_basis': 'screenshot'}
    assert a['confirmed']


async def test_cheaper_other_service_and_other_warehouse_never_enter_result(flow, macro_catalog):
    s, _ = await review(flow)
    flow.commit(s)
    for service, store in [('samokat', 'samokat:cheap'), ('vkusvill', 'vkusvill:elsewhere')]:
        macro_catalog.manifest['msk_center', store] = {'service': service, 'status': 'demo'}
        for raw in list(macro_catalog.by_zone['msk_center']):
            if raw.storefront_id != 'vkusvill:test':
                continue
            p = replace(raw, service=service, storefront_id=store, price_rub=Decimal('1'))
            macro_catalog.products[store, p.zone_id, p.sku] = p
            macro_catalog.by_zone[p.zone_id].append(p)
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    context = {'zone_id': 'msk_center', 'agent_state': s['agent_states']['savings']}
    result = await agent.run('продолжи', context)
    assert result.structured['best']['storefront_id'] == 'vkusvill:test'
    assert result.structured['best']['total'] == '250'
    assert {r['storefront_id'] for r in result.structured['stores']} == {'vkusvill:test'}


async def test_ambiguous_match_needs_manual_choice_and_is_not_silently_substituted(flow, macro_catalog):
    p = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    alt = replace(p, sku='other_beef', name='Стейк говяжий Элитный')
    macro_catalog.products[alt.storefront_id, alt.zone_id, alt.sku] = alt
    macro_catalog.by_zone[alt.zone_id].append(alt)
    payload = extraction(); payload['items'][0].update(sku=None, name='говяжий стейк')
    s, result = await review(flow, payload)
    assert s['screenshot_cart']['rows'][0]['selected'] is None
    assert 'confirm' not in [a['data'].split(':')[-1] for a in result.structured['screen_actions']]
    nonce = s['screenshot_cart']['id']
    flow.handle_text(s, f'scart:{nonce}:0:0')
    assert not flow.errors(s)


async def test_unknown_pack_count_and_uncertainty_are_not_defaulted_to_one(flow):
    payload = extraction(); payload['items'][0].update(packs=None, uncertain=True)
    s, _ = await review(flow, payload)
    assert flow.errors(s)
    assert not isinstance(flow.commit(s), str)
    flow.handle_text(s, 'Количество 1 1')
    nonce = s['screenshot_cart']['id']
    flow.handle_text(s, f'scart:{nonce}:0:0')
    nonce = s['screenshot_cart']['id']
    flow.handle_text(s, f'scart:{nonce}:0:ok')
    assert not flow.errors(s)


async def test_wrong_package_size_cannot_be_matched_to_a_different_package(flow):
    payload = extraction(); payload['items'][0]['package_qty'] = '500'
    s, _ = await review(flow, payload)
    assert not s['screenshot_cart']['rows'][0]['candidates']
    assert not isinstance(flow.commit(s), str)
    flow.handle_text(s, 'Фасовка 1 300 г')
    assert s['screenshot_cart']['rows'][0]['selected'] == 0


async def test_overlapping_rows_are_blocked_instead_of_double_counted(flow):
    payload = extraction(); payload['items'].append(deepcopy(payload['items'][0])); payload['goods_total'] = None
    s, _ = await review(flow, payload)
    assert any('повтор' in e for e in flow.errors(s))
    flow.handle_text(s, 'Удалить 2')
    assert not flow.errors(s)


async def test_new_photo_replaces_draft_and_old_buttons_cannot_commit(flow):
    s, _ = await review(flow)
    old = s['screenshot_cart']['id']
    await flow.receive(s, b'second')
    assert len(s['screenshot_cart']['rows']) == 1
    assert old != s['screenshot_cart']['id']
    result = flow.handle_text(s, f'scart:{old}:confirm')
    assert 'старому' in result.text
    assert not s.get('agent_states')


async def test_discount_is_applied_to_receipt_total_and_delivery_cannot_raise_it(flow):
    s, _ = await review(flow, extraction(goods_total='900', unallocated_discount=True))
    flow.commit(s)
    basket = s['agent_states']['savings']['baseline']['basket']
    assert basket['total'] == '900' and basket['receipt_discount'] == '100'
    s, _ = await review(flow, extraction(goods_total='1100'))
    assert any('доставку' in e for e in flow.errors(s))


async def test_partial_or_unpriced_screenshot_cannot_be_confirmed(flow):
    payload = extraction(complete=False, goods_total=None)
    payload['items'][0].update(unit_price=None, line_total=None)
    s, _ = await review(flow, payload)
    assert not isinstance(flow.commit(s), str)
    flow.handle_text(s, 'Цена 1 1000')
    flow.handle_text(s, f"scart:{s['screenshot_cart']['id']}:complete")
    assert not flow.errors(s)


async def test_vision_error_does_not_destroy_previous_draft(flow):
    s, _ = await review(flow)
    before = deepcopy(s)
    flow.vision.extract.side_effect = LLMError('HTTP 429')
    result = await flow.receive(s, b'new image')
    assert s == before and 'Предыдущий черновик' in result.text


async def test_flow_is_persisted_and_other_user_cannot_use_callback(flow, tmp_path, macro_catalog):
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    app = Application(Storage(tmp_path / 'users.sqlite'), AddressService(macro_catalog), {'savings': agent})
    app.screenshot_cart = flow
    app.storage.save(1, state()); app.storage.save(2, state())
    await app.handle(1, START); await app.handle(1, 'ВкусВилл')
    await app.handle_image(1, b'photo')
    nonce = app.storage.get(1)['screenshot_cart']['id']
    bad = await app.handle(2, f'scart:{nonce}:confirm')
    assert 'не активен' in bad.text
    fresh = Application(app.storage, app.addresses, app.agents); fresh.screenshot_cart = flow
    result = await fresh.handle(1, f'scart:{nonce}:confirm')
    nonce = app.storage.get(1)['screenshot_cart']['id']
    result = await fresh.handle(1, f'scart:{nonce}:mode:flexible')
    assert result.status == 'ok' and result.structured['best']['total'] == '250'
    assert app.storage.get(1)['agent_states']['savings']['receipt_scope']['service'] == 'vkusvill'
    assert not app.storage.get(2).get('agent_states')
    await fresh.handle(1, 'Изменить адрес')
    assert not app.storage.get(1).get('screenshot_cart')


def image_bytes():
    image = Image.new('RGB', (40, 40), 'white'); stream = BytesIO(); image.save(stream, format='PNG')
    return stream.getvalue()


def test_image_validation_and_payload_do_not_accept_arbitrary_files():
    assert prepare_image(image_bytes()).startswith(b'\xff\xd8')
    with pytest.raises(ValueError):
        prepare_image(b'not an image')
    with pytest.raises(ValueError):
        validate_extraction(extraction(items=[{'name': 'x', 'package_unit': 'kg'}]))
    payload = extraction(); payload['items'][0]['packs'] = 'NaN'
    with pytest.raises(ValueError):
        validate_extraction(payload)


async def test_provider_uses_only_image_and_extraction_prompt_and_no_user_history():
    calls = []
    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(extraction())}}]})
    client = httpx.AsyncClient
    with patch('foodai.services.cart_vision.httpx.AsyncClient', side_effect=lambda **kw: client(**kw, transport=httpx.MockTransport(respond))):
        result = await GroqCartVision('private-key', 'https://example.test', 'vision').extract(image_bytes())
    assert result['items'][0]['packs'] == '1'
    assert calls[0]['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,')
    assert 'private-key' not in json.dumps(calls)
    assert 'history' not in json.dumps(calls)


@pytest.mark.parametrize('strategy',['gentle','flexible'])
async def test_real_telegram_photo_download_and_callback_path(flow, tmp_path, macro_catalog,strategy):
    from datetime import datetime, timezone
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.base import BaseSession
    from aiogram.methods import GetFile
    from aiogram.types import Update, File
    from foodai.handlers.bot import make_router
    class Capture(BaseSession):
        def __init__(self):
            super().__init__(); self.sent = []
        async def close(self):
            pass
        async def make_request(self, bot, method, timeout=None):
            self.sent.append(method)
            if isinstance(method, GetFile):
                return File(file_id='photo', file_unique_id='unique', file_size=100, file_path='test.png')
            return True
        async def stream_content(self, *args, **kwargs):
            yield image_bytes()
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    app = Application(Storage(tmp_path / 'users.sqlite'), AddressService(macro_catalog), {'savings': agent})
    app.screenshot_cart = flow; app.storage.save(5, state())
    capture = Capture(); bot = Bot('123456789:' + 'A'*35, session=capture)
    dp = Dispatcher(); dp.include_router(make_router(app))
    base = {'message_id': 1, 'date': int(datetime.now(timezone.utc).timestamp()),
        'chat': {'id': 5, 'type': 'private'}, 'from': {'id': 5, 'is_bot': False, 'first_name': 'Test'}}
    for i, text in enumerate([MODES['savings'], 'ВкусВилл'], 1):
        await dp.feed_update(bot, Update.model_validate({'update_id': i, 'message': {**base, 'text': text}}))
        if i == 1:
            assert app.storage.get(5)['screenshot_cart']['phase'] == 'service'
            assert 'Выберите сервис' in capture.sent[-1].text
            assert 'ВкусВилл' in str(capture.sent[-1].reply_markup)
    await dp.feed_update(bot, Update.model_validate({'update_id': 3, 'message': {**base, 'photo': [{
        'file_id': 'photo', 'file_unique_id': 'unique', 'width': 40, 'height': 40, 'file_size': 100}]}}))
    nonce = app.storage.get(5)['screenshot_cart']['id']
    assert any('Подтвердить распознавание' in str(getattr(m, 'reply_markup', '')) for m in capture.sent)
    await dp.feed_update(bot, Update.model_validate({'update_id': 4, 'callback_query': {
        'id': 'callback', 'from': base['from'], 'chat_instance': 'test', 'data': f'scart:{nonce}:confirm',
        'message': {**base, 'text': 'Review'}}}))
    nonce = app.storage.get(5)['screenshot_cart']['id']
    mode_markup=str(capture.sent[-1].reply_markup)
    assert 'Привычная корзина' in mode_markup and 'Больше экономии' in mode_markup
    assert 'mode:price' not in mode_markup and 'Допуск' not in mode_markup
    await dp.feed_update(bot, Update.model_validate({'update_id': 5, 'callback_query': {
        'id': 'mode', 'from': base['from'], 'chat_instance': 'test', 'data': f'scart:{nonce}:mode:{strategy}',
        'message': {**base, 'text': 'Mode'}}}))
    result = app.storage.get(5)['last_result']
    if strategy=='flexible':
        assert result['best']['total'] == '250' and result['best']['saving'] == '750'
        assert result['best']['storefront_id'] == app.storage.get(5)['agent_states']['savings']['receipt_scope']['storefront_id']
    else:
        assert result['best'] is None
    assert any('🛒 ВкусВилл' in (getattr(m, 'text', '') or '') for m in capture.sent)
    assert all(START not in str(getattr(m, 'reply_markup', '')) for m in capture.sent)
    serialized = json.dumps(app.storage.get(5))
    assert 'base64' not in serialized and 'file_id' not in serialized
    await bot.session.close()


@pytest.mark.parametrize('navigation', ['Главное меню', MODES['savings']])
async def test_navigation_cancels_pending_recognition_without_restoring_old_draft(flow, tmp_path, macro_catalog, navigation):
    import asyncio
    started = asyncio.Event()
    async def delayed(*args):
        started.set(); await asyncio.Event().wait()
    flow.vision.extract.side_effect = delayed
    app = Application(Storage(tmp_path / 'users.sqlite'), AddressService(macro_catalog), {})
    app.screenshot_cart = flow; app.storage.save(1, state())
    await app.handle(1, START); await app.handle(1, 'ВкусВилл')
    image = asyncio.create_task(app.handle_image(1, b'photo'))
    await started.wait()
    result = await app.handle(1, navigation)
    with pytest.raises(asyncio.CancelledError):
        await image
    if navigation == 'Главное меню':
        assert result.status == 'ok' and not app.storage.get(1).get('screenshot_cart')
    else:
        assert result.status == 'need_clarification'
        assert app.storage.get(1)['screenshot_cart']['phase'] == 'service'
        assert START not in result.buttons


async def test_editing_a_confirmed_receipt_requires_fresh_confirmation(flow):
    s, _ = await review(flow); flow.commit(s)
    old_baseline = deepcopy(s['agent_states']['savings']['baseline'])
    result = flow.handle_text(s, 'Количество 1 2')
    assert result.status == 'need_clarification' and s['screenshot_cart']['phase'] == 'review'
    assert s['agent_states']['savings']['baseline'] == old_baseline
    flow.commit(s)
    assert s['agent_states']['savings']['baseline']['basket']['total'] == '2000'
    flow.handle_text(s, 'Заменить скриншот')
    assert s['screenshot_cart']['phase'] == 'photo' and 'rows' not in s['screenshot_cart']


def test_screenshot_matching_preserves_fat_animal_and_brand(macro_catalog):
    flow = ScreenshotCart(macro_catalog, None)
    beef = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    variants = [replace(beef, sku='fat5', name='Творог Марка 5%', brand='Марка'),
                replace(beef, sku='fat9', name='Творог Марка 9%', brand='Марка'),
                replace(beef, sku='other_brand', name='Творог Другая 5%', brand='Другая')]
    for p in variants:
        macro_catalog.products[p.storefront_id, p.zone_id, p.sku] = p
        macro_catalog.by_zone[p.zone_id].append(p)
    row = {'name': 'Творог Марка 5%', 'package_qty': '300', 'package_unit': 'g', 'sku': None}
    assert [c['sku'] for c in flow.candidates(row, 'msk_center', 'vkusvill')] == ['fat5']
    row['name'] = 'Говяжий стейк'
    assert all(c['sku'] != 'chicken' for c in flow.candidates(row, 'msk_center', 'vkusvill'))
