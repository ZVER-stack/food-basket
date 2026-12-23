from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.types import Update

from foodai.meal_bot import EDIT, MEAL, RECIPES, make_router
from foodai.meal_demo import FIXTURE, catalog_context
from foodai.services.meal_demo_model import DemoModel
from test_bot import RecordingSession


async def test_standalone_meal_questionnaire_and_replacement():
    catalog = catalog_context(FIXTURE.with_name("retail_msk_center.json"))
    catalog["model"] = DemoModel(retail=True, available={
        row["ingredient_id"] for row in catalog["products"] if row["available"]
    })
    dispatcher = Dispatcher()
    dispatcher.include_router(make_router(catalog))
    session = RecordingSession()
    async with Bot("123456789:" + "A" * 35, session=session) as bot:
        async def send(index, text):
            await dispatcher.feed_update(bot, Update.model_validate({
                "update_id": index, "message": {
                    "message_id": index, "date": int(datetime.now(timezone.utc).timestamp()),
                    "chat": {"id": 5, "type": "private"},
                    "from": {"id": 5, "is_bot": False, "first_name": "Test"}, "text": text,
                }
            }))
        await send(1, "/start")
        assert [row[0].text for row in session.sent[-1].reply_markup.keyboard] == [MEAL]
        for index, text in enumerate(
            [MEAL, "2200 ккал, белка не менее 140 г", "900 ₽", "1", "Плита и аэрогриль"], 2
        ):
            await send(index, text)
        state = dispatcher.fsm.get_context(bot=bot, chat_id=5, user_id=5)
        first = (await state.get_data())["previous"]
        assert first["profile"]["equipment"] == ["плита", "аэрогриль"]
        assert first["profile"]["budget"] == 900
        assert first["profile"]["servings"] == 1
        assert len(first["baskets"]) == 5
        assert any("Бюджет на день за все порции — 900 ₽" in m.text for m in session.sent)

        await send(7, RECIPES)
        assert all(label in session.sent[-1].text for label in ("Завтрак —", "Обед —", "Ужин —"))
        await send(8, EDIT)
        await send(9, "Убери овсянку")
        revised = (await state.get_data())["previous"]
        assert "oats" in revised["profile"]["excluded"]
        assert revised["recipes"][1:] == first["recipes"][1:]
