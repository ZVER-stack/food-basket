import asyncio
from datetime import datetime, timezone
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import Update
from foodai.application import Application, MODES
from foodai.handlers.bot import make_router, navigation, zone_keyboard
from foodai.storage import Storage


async def test_two_users_and_persistence_and_address_change(app):
    await app.handle(1, '/start')
    await app.handle(1, 'msk_center')
    await app.handle(2, 'msk_09')
    await app.handle(1, MODES['basket'])
    await app.handle(2, MODES['cook'])
    await app.handle(1, 'молоко 1 л, яйца 10 шт')
    assert app.storage.get(1)['mode'] == 'basket'
    assert app.storage.get(2)['mode'] == 'cook'
    assert 'basket_state' not in app.storage.get(2)
    restarted = Application(Storage(app.storage.path), app.addresses, app.agents)
    assert restarted.storage.get(1)['zone_id'] == 'msk_center'
    await restarted.handle(1, 'Изменить адрес')
    assert not restarted.storage.get(1).get('basket_state')
    assert restarted.storage.get(1)['zone_id'] is None
    assert restarted.storage.get(2)['zone_id'] == 'msk_09'


async def test_menu_unknown_address_and_empty_text(app):
    assert (await app.handle(3, 'несуществующий адрес')).status == 'need_clarification'
    await app.handle(3, 'msk_01')
    assert (await app.handle(3, '/menu')).status == 'ok'
    await app.handle(3, MODES['meal_plan'])
    assert 'подключается' in (await app.handle(3, 'Составь рацион')).text
    await app.handle(3, 'Назад')
    assert app.storage.get(3)['mode'] == 'MAIN_MENU'
    await app.handle(3, MODES['basket'])
    assert (await app.handle(3, '')).status == 'need_clarification'


@pytest.mark.parametrize('command', ['очисти корзину', '/clear', 'Очистить корзину!', 'новая корзина'])
async def test_clear_cart_from_menu_removes_context_and_allows_new_list(app, command):
    user = 44
    await app.handle(user, 'msk_center')
    await app.handle(user, MODES['basket'])
    await app.handle(user, 'молоко 1 л, яйца 10 шт')
    state = app.storage.get(user)
    state['basket_state'].update(pending_requirements=[{'query': 'молоко'}],
                                 pending_preference={'id': 'item_0'}, package_decisions={'item_0': {'allow': True}},
                                 last_question='Старая корзина?')
    state['pending_request'] = {'mode': 'basket', 'text': 'старый запрос'}
    app.storage.save(user, state)
    await app.handle(user, 'Главное меню')
    result = await app.handle(user, command)
    assert result.status == 'ok' and 'Корзина пуста' in result.text
    state = app.storage.get(user)
    assert state['basket_state'] == {'zone_id': 'msk_center', 'draft': [], 'requirements': []}
    assert state['history'] == []
    assert 'last_result' not in state and 'pending_request' not in state
    assert state['mode'] == 'basket' and state['zone_id'] == 'msk_center'
    result = await app.handle(user, 'Покажи корзину')
    assert 'Корзина пуста' in result.text
    result = await app.handle(user, '1 кг гречки')
    assert [row['query'] for row in result.structured['requirements']] == ['гречка']


async def test_new_explicit_purchase_list_does_not_keep_old_products(app):
    await app.handle(45, 'msk_center')
    await app.handle(45, MODES['basket'])
    await app.handle(45, 'Купи 1 л молока, 10 яиц')
    result = await app.handle(45, 'Купи 2 л молока')
    assert [(r['query'], r['quantity']) for r in result.structured['requirements']] == [('молоко', '2000')]


async def test_clear_in_savings_discards_old_screenshot_and_baseline(app):
    from foodai.services.screenshot_cart import ScreenshotCart
    app.screenshot_cart = ScreenshotCart(app.addresses.catalog, None)
    await app.handle(46, 'msk_center')
    await app.handle(46, MODES['savings'])
    state = app.storage.get(46)
    state['screenshot_cart'].update(phase='confirmed', rows=[{'name': 'Молоко'}])
    state['agent_states'] = {'savings': {'confirmed': True}, 'meal_plan': {'previous': {'profile': 'saved'}}}
    state['history'] = [{'user': 'старая корзина', 'assistant': 'старый расчёт'}]
    old_id = state['screenshot_cart']['id']
    app.storage.save(46, state)
    result = await app.handle(46, 'очисти корзину')
    state = app.storage.get(46)
    assert 'Корзина очищена' in result.text and 'Выберите сервис' in result.text
    assert state['screenshot_cart']['phase'] == 'service' and state['screenshot_cart']['id'] != old_id
    assert 'rows' not in state['screenshot_cart'] and 'savings' not in state['agent_states']
    assert state['history'] == [] and state['agent_states']['meal_plan']['previous']['profile'] == 'saved'


async def test_clear_cart_cancels_pending_model_response(app):
    started = asyncio.Event()

    class WaitingAgent:
        async def run(self, text, context):
            started.set()
            await asyncio.Event().wait()

    await app.handle(47, 'msk_center')
    await app.handle(47, MODES['basket'])
    app.agents['basket'] = WaitingAgent()
    request = asyncio.create_task(app.handle(47, 'молоко'))
    await asyncio.wait_for(started.wait(), timeout=1)
    result = await asyncio.wait_for(app.handle(47, 'очисти корзину'), timeout=1)
    assert 'Корзина пуста' in result.text
    with pytest.raises(asyncio.CancelledError):
        await request
    assert app.storage.get(47)['basket_state']['draft'] == []


async def test_outside_moscow_pin_explains_how_to_select_home_and_keeps_address_unset(app):
    native = await app.handle(37, location={'lat': 44.384147, 'lon': -53.747309})
    shared = await app.handle(37, 'https://maps.google.com/maps?q=44.384147,-53.747309&ll=44.384147,-53.747309&z=16')
    assert native.text == shared.text
    assert 'далеко от Москвы' in native.text and 'вручную' in native.text
    assert not app.storage.get(37).get('zone_id')


class RecordingSession(BaseSession):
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


async def test_aiogram_normal_entrypoint_without_telegram_network(app):
    session = RecordingSession()
    bot = Bot('123456789:' + 'A'*35, session=session)
    dp = Dispatcher()
    dp.include_router(make_router(app))
    async def send(index, text):
        update = Update.model_validate({'update_id': index, 'message': {'message_id': index,
            'date': int(datetime.now(timezone.utc).timestamp()),
            'chat': {'id': 5, 'type': 'private'}, 'from': {'id': 5, 'is_bot': False, 'first_name': 'Test'},
            'text': text}})
        await dp.feed_update(bot, update)
    for i, text in enumerate(['/start', 'msk_center', MODES['basket'], 'молоко 1 л, яйца 10 шт'], 1):
        await send(i, text)
    assert any('ТЕСТОВЫЕ' in (getattr(method, 'text', '') or '') for method in session.sent)
    assert len(zone_keyboard().inline_keyboard) == 10
    assert any(button.text == 'Изменить адрес' for row in navigation().keyboard for button in row)
    await bot.session.close()


async def test_aiogram_removal_preserves_other_products(app):
    session = RecordingSession()
    bot = Bot('123456789:' + 'A'*35, session=session)
    dp = Dispatcher()
    dp.include_router(make_router(app))
    app.storage.save(5, {'mode': 'basket', 'zone_id': 'msk_center',
        'catalog_revision': app.addresses.catalog.revision,
        'basket_state': {'zone_id': 'msk_center', 'draft': [
            {'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'},
            {'id': 's', 'query': 'колбаса', 'quantity': '500', 'unit': 'g'}]}})
    for index, text in enumerate(['убери колбасу', 'убери молоко'], 1):
        update = Update.model_validate({'update_id': index, 'message': {'message_id': index,
            'date': int(datetime.now(timezone.utc).timestamp()),
            'chat': {'id': 5, 'type': 'private'},
            'from': {'id': 5, 'is_bot': False, 'first_name': 'Test'}, 'text': text}})
        await dp.feed_update(bot, update)
        draft = app.storage.get(5)['basket_state']['draft']
        if index == 1:
            assert draft == [{'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]
            assert not any('Колбаса' in (getattr(m, 'text', '') or '') for m in session.sent)
        else:
            assert draft == []
            assert 'Корзина пуста' in session.sent[-1].text
    await session.close()


async def test_ambiguous_removal_asks_then_named_removal_keeps_chips(app):
    chips = {'id': 'chips', 'query': 'lays сметана и зелень', 'brand': 'Lays',
             'quantity': '3', 'unit': 'pack'}
    cola = {'id': 'cola', 'query': 'кола без сахара', 'quantity': '1500', 'unit': 'ml'}
    app.storage.save(51, {'mode': 'basket', 'zone_id': 'msk_center',
        'catalog_revision': app.addresses.catalog.revision,
        'basket_state': {'zone_id': 'msk_center', 'draft': [chips, cola]}})
    result = await app.handle(51, 'не, не надо ее')
    assert result.status == 'need_clarification'
    assert 'Какой товар убрать' in result.text
    assert app.storage.get(51)['basket_state']['draft'] == [chips, cola]
    await app.handle(51, 'убери колу')
    assert app.storage.get(51)['basket_state']['draft'] == [chips]
