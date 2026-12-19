"""User-visible paths through Telegram routing and persisted dialogue state."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import Update
import pytest

from foodai.application import MODES, PROMPTS
from foodai.handlers.bot import make_router
from foodai.models import AgentResult
from foodai.services.catalog import ZONE_IDS


class Session(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []
    async def close(self):
        pass
    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        return True
    async def stream_content(self, *args, **kwargs):
        if False:
            yield b''


async def send(app, text=None, *, chat_type='private', **payload):
    session = Session()
    bot = Bot('123456789:' + 'A'*35, session=session)
    dispatcher = Dispatcher()
    dispatcher.include_router(make_router(app))
    message = {'message_id': 1, 'date': int(datetime.now(timezone.utc).timestamp()),
        'chat': {'id': 15, 'type': chat_type},
        'from': {'id': 15, 'is_bot': False, 'first_name': 'QA'}, **payload}
    if text is not None:
        message['text'] = text
    try:
        await dispatcher.feed_update(bot, Update.model_validate({'update_id': 1, 'message': message}))
        return session.sent
    finally:
        await session.close()


@pytest.mark.parametrize('zone', ZONE_IDS)
@pytest.mark.parametrize('mode', MODES)
async def test_every_zone_and_menu_path(app, zone, mode):
    assert (await app.handle(15, '/start')).status == 'ok'
    assert (await app.handle(15, zone)).status == 'ok'
    replies = await send(app, MODES[mode])
    assert replies[-1].text == PROMPTS[mode]
    assert app.storage.get(15)['mode'] == mode
    assert app.storage.get(15)['zone_id'] == zone
    await send(app, 'Назад')
    assert app.storage.get(15)['mode'] == 'MAIN_MENU'


@pytest.mark.parametrize('command', ['/start', '/menu', '/help', '/address'])
async def test_commands_with_bot_mention_and_whitespace(app, command):
    replies = await send(app, '  ' + command + '@foodai_basket_10zones_231126_bot extra  ')
    assert replies
    assert 'не удалось' not in replies[-1].text.casefold()


@pytest.mark.parametrize('mode', ['WAIT_ADDRESS', 'basket', 'savings'])
async def test_unknown_command_never_calls_agent_or_geocoder(app, mode):
    agent = AsyncMock()
    app.agents['basket'] = app.agents['savings'] = agent
    app.addresses.resolve_user_address = AsyncMock(side_effect=AssertionError('unexpected lookup'))
    state = {'mode': mode, 'zone_id': None if mode == 'WAIT_ADDRESS' else 'msk_center'}
    app.storage.save(15, state)
    replies = await send(app, '/does_not_exist')
    assert '/help' in replies[-1].text
    agent.run.assert_not_called()
    app.addresses.resolve_user_address.assert_not_called()


@pytest.mark.parametrize('mode', ['WAIT_ADDRESS', 'basket', 'savings'])
async def test_oversized_message_never_reaches_external_services(app, mode):
    app.addresses.resolve_user_address = AsyncMock(side_effect=AssertionError('unexpected lookup'))
    app.storage.save(15, {'mode': mode, 'zone_id': None if mode == 'WAIT_ADDRESS' else 'msk_center'})
    replies = await send(app, 'я' * 4001)
    assert '4 000' in replies[-1].text
    app.addresses.resolve_user_address.assert_not_called()


@pytest.mark.parametrize('location', [
    {'lat': 91, 'lon': 37}, {'lat': 55, 'lon': 181},
    {'lat': float('nan'), 'lon': 37}, {'lat': 55, 'lon': float('inf')},
    {'lat': None, 'lon': 37}, {'lat': 'bad', 'lon': 37},
    {'lat': 0, 'lon': 0}, {'lat': 44.384147, 'lon': -53.747309},
])
async def test_invalid_or_distant_location_does_not_select_zone(app, location):
    result = await app.handle(15, location=location)
    assert result.status == 'need_clarification'
    assert not app.storage.get(15).get('zone_id')


@pytest.mark.parametrize('media', [
    {'voice': {'file_id': 'v', 'file_unique_id': 'v', 'duration': 1}},
    {'photo': [{'file_id': 'p', 'file_unique_id': 'p', 'width': 10, 'height': 10}]},
    {'document': {'file_id': 'd', 'file_unique_id': 'd'}},
    {'sticker': {'file_id': 's', 'file_unique_id': 's', 'type': 'regular',
                 'width': 10, 'height': 10, 'is_animated': False, 'is_video': False}},
])
async def test_unsupported_media_keeps_existing_cart(app, media):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    await app.handle(15, 'молоко 1 л')
    before = app.storage.get(15)['basket_state']
    replies = await send(app, **media)
    assert 'текст' in replies[-1].text.casefold()
    assert app.storage.get(15)['basket_state'] == before


@pytest.mark.parametrize('chat_type', ['group', 'supergroup', 'channel'])
async def test_public_chat_messages_are_not_processed(app, chat_type):
    assert not await send(app, '/start', chat_type=chat_type)
    assert not app.storage.get(15).get('zone_id')


@pytest.mark.parametrize('bad_result', [None, {}, AgentResult('', 'ok'), AgentResult(None, 'ok'),
    AgentResult('x', 'ok', structured=None), AgentResult('x', 'unexpected'),
    AgentResult('x', 'ok', buttons=None), AgentResult('x', 'ok', buttons=[42])])
async def test_malformed_agent_result_returns_a_safe_reply(app, bad_result):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    app.agents['basket'] = AsyncMock()
    app.agents['basket'].run.return_value = bad_result
    replies = await send(app, 'молоко 1 л')
    assert replies and 'не удалось' in replies[-1].text.casefold()
    assert 'Traceback' not in replies[-1].text


async def test_long_agent_reply_is_split_without_losing_text(app):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    text = ('Товар 🥗 123 ₽\n' * 1000)
    app.agents['basket'] = AsyncMock()
    app.agents['basket'].run.return_value = AgentResult(text, 'ok')
    replies = await send(app, 'покажи')
    assert len(replies) > 1
    assert ''.join(r.text for r in replies) == text
    assert all(len(r.text) <= 3800 for r in replies)


@pytest.mark.parametrize('zone,mode', [('obsolete_zone', 'basket'), ('msk_center', None)])
async def test_old_session_returns_to_usable_menu_or_address(app, zone, mode):
    app.storage.save(15, {'zone_id': zone, **({'mode': mode} if mode else {})})
    replies = await send(app, 'молоко 1 л')
    assert replies
    repaired = app.storage.get(15)
    if zone == 'obsolete_zone':
        assert not repaired.get('zone_id')
        assert repaired['mode'] == 'WAIT_ADDRESS'
    else:
        assert repaired['mode'] == 'MAIN_MENU'


async def test_same_user_concurrent_messages_do_not_lose_dialogue_state(app):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    class Agent:
        async def run(self, text, context):
            await asyncio.sleep(0)
            context['basket_state'].setdefault('seen', []).append(text)
            return AgentResult('ok', 'ok')
    app.agents['basket'] = Agent()
    await asyncio.gather(app.handle(15, 'first'), app.handle(15, 'second'))
    state = app.storage.get(15)
    assert state['basket_state']['seen'] == ['first', 'second']
    assert [row['user'] for row in state['history']] == ['first', 'second']


async def test_hung_agent_is_cancelled_without_losing_list_or_locking_menu(app):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    cancelled = asyncio.Event()
    class HungAgent:
        async def run(self, text, context):
            context['basket_state']['draft'] = [{'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
    app.agents['basket'] = HungAgent()
    app.agent_timeout = 0.01
    replies = await send(app, 'молоко 1 л')
    assert 'слишком долго' in replies[-1].text
    assert cancelled.is_set()
    assert app.storage.get(15)['basket_state']['draft'][0]['query'] == 'молоко'
    assert (await app.handle(15, '/menu')).status == 'ok'


@pytest.mark.parametrize('zone', [*ZONE_IDS, 'obsolete', 'http://invalid.example'])
async def test_zone_callback_validates_zone_before_address_lookup(app, zone):
    session = Session()
    bot = Bot('123456789:' + 'A'*35, session=session)
    dispatcher = Dispatcher()
    dispatcher.include_router(make_router(app))
    if zone not in ZONE_IDS:
        app.addresses.resolve_user_address = AsyncMock(side_effect=AssertionError('invalid zone lookup'))
    update = Update.model_validate({'update_id': 7, 'callback_query': {
        'id': 'callback_7', 'chat_instance': 'qa', 'data': 'zone:' + zone,
        'from': {'id': 15, 'is_bot': False, 'first_name': 'QA'},
        'message': {'message_id': 5, 'date': int(datetime.now(timezone.utc).timestamp()),
                    'chat': {'id': 15, 'type': 'private'}, 'text': 'Choose zone'}}})
    await dispatcher.feed_update(bot, update)
    if zone in ZONE_IDS:
        assert app.storage.get(15)['zone_id'] == zone
    else:
        app.addresses.resolve_user_address.assert_not_called()
        assert not app.storage.get(15).get('zone_id')
    assert session.sent
    await session.close()


@pytest.mark.parametrize('text', ['добавь молоко 1 л', 'добавь литр молока', 'ещё литр молока'])
async def test_additional_amount_is_added_to_existing_cart(app, text):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    await app.handle(15, 'молоко 1 л, яйца 10 шт')
    await send(app, text)
    draft = app.storage.get(15)['basket_state']['draft']
    assert len(draft) == 2
    assert next(r for r in draft if r['query'] == 'молоко')['quantity'] == '2000'
    assert next(r for r in draft if r['query'] == 'яйца')['quantity'] == '10'


async def test_clarify_multiple_amounts_then_edit_without_reinterpreting_cart(app):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    await app.handle(15, 'Купи молоко и яйца')
    await app.handle(15, '2 литра и 10 штук')
    draft = app.storage.get(15)['basket_state']['draft']
    assert [(r['query'], r['quantity']) for r in draft] == [('молоко','2000'), ('яйца','10')]
    app.agents['basket'].llm = AsyncMock()
    app.agents['basket'].llm.complete.side_effect = AssertionError('No model needed for exact edit')
    await app.handle(15, 'Убери яйца')
    assert len(app.storage.get(15)['basket_state']['draft']) == 1
    app.agents['basket'].llm.complete.assert_not_called()


@pytest.mark.parametrize('text', ['убери всё', 'удали все товары', 'очисти корзину'])
async def test_clear_cart_is_not_interpreted_as_a_product(app, text):
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['basket'])
    await app.handle(15, 'молоко 1 л, яйца 10 шт')
    replies = await send(app, text)
    assert 'Корзина пуста' in replies[-1].text
    assert app.storage.get(15)['basket_state']['draft'] == []
