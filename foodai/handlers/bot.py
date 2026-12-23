from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from foodai.application import MODES
from foodai.services.address import ZONE_NAMES
from foodai.services.catalog import ZONE_IDS
from foodai.services.cart_vision import MAX_IMAGE_BYTES
from io import BytesIO


def navigation(extra=None):
    rows = [[KeyboardButton(text=label)] for label in MODES.values()]
    rows.append([KeyboardButton(text='Назад'), KeyboardButton(text='Главное меню')])
    rows.append([KeyboardButton(text='Изменить адрес'),
                 KeyboardButton(text='Отправить геопозицию', request_location=True)])
    existing = {button.text for row in rows for button in row}
    for label in extra or []:
        if label not in existing:
            rows.insert(0, [KeyboardButton(text=label)])
            existing.add(label)
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def zone_keyboard(addresses=None):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=addresses.zone_label(zid) if addresses else name, callback_data='zone:' + zid)]
        for zid, name in zip(ZONE_IDS, ZONE_NAMES)])


def make_router(application):
    router = Router(name='foodai')

    async def reply_result(message, result, user_id):
        actions = result.structured.get('screen_actions')
        inline = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=a['label'], callback_data=a['data'])]
                  for a in actions]) if actions else None
        buttons = list(result.buttons)
        if application.storage.get(user_id).get('mode') in ('basket', 'savings') and 'Очистить корзину' not in buttons:
            buttons.append('Очистить корзину')
        for start in range(0, len(result.text), 3800):
            last = start + 3800 >= len(result.text)
            await message.answer(result.text[start:start + 3800],
                reply_markup=inline if inline and last else navigation(buttons) if last else None)

    async def deliver(message, user_id, text='', location=None):
        async def progress(text):
            await message.answer(text)
        result = await application.handle(user_id, text, location, on_progress=progress)
        # Plain text avoids interpreting model and catalog strings as Telegram HTML.
        await reply_result(message, result, user_id)

    @router.callback_query(F.data.startswith('scart:'))
    async def choose_cart_product(callback: CallbackQuery):
        await callback.answer()
        if callback.message and callback.message.chat.type == 'private':
            await deliver(callback.message, callback.from_user.id, callback.data)

    @router.callback_query(F.data.startswith('zone:'))
    async def choose_zone(callback: CallbackQuery):
        await callback.answer()
        if callback.message and callback.message.chat.type == 'private':
            if callback.data.removeprefix('zone:') not in ZONE_IDS:
                await callback.message.answer('Эта кнопка устарела. Откройте /menu или укажите адрес заново.')
                return
            # Selection is accepted only during address selection to invalidate old baskets.
            if application.storage.get(callback.from_user.id).get('zone_id'):
                await callback.message.answer('Для смены зоны нажмите «Изменить адрес».')
                return
            await deliver(callback.message, callback.from_user.id, callback.data.removeprefix('zone:'))

    @router.message(F.chat.type == 'private')
    async def message_received(message: Message):
        if not message.from_user:
            return
        if message.photo or message.document:
            if (application.screenshot_cart is None
                    or application.storage.get(message.from_user.id).get('mode') != 'savings'):
                await message.answer('Для этого раздела отправьте текст. Скриншот корзины можно загрузить в «Сэкономить на покупках».')
                return
            if message.media_group_id:
                await message.answer('Пришлите один полный скриншот, не альбом. Новый скриншот заменяет черновик.')
                return
            file = message.photo[-1] if message.photo else message.document
            if message.document and message.document.mime_type not in ('image/jpeg', 'image/png', 'image/webp'):
                await message.answer('Пришлите скриншот как фото либо файл JPEG, PNG или WebP.')
                return
            if file.file_size is None or file.file_size > MAX_IMAGE_BYTES:
                await message.answer('Пришлите изображение размером до 8 МБ.')
                return
            try:
                stream = BytesIO()
                await message.bot.download(file.file_id, destination=stream)
            except Exception:
                await message.answer('Не удалось загрузить фото из Telegram. Отправьте его ещё раз.')
                return
            result = await application.handle_image(message.from_user.id, stream.getvalue())
            await reply_result(message, result, message.from_user.id)
            return
        text = (message.text or '').strip()
        if text.startswith('/'):
            text = text.split()[0].split('@')[0]
        location = {'lat': message.location.latitude, 'lon': message.location.longitude} if message.location else None
        await deliver(message, message.from_user.id, text, location)

    return router
