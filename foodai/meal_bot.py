"""Отдельный aiogram-бот для демонстрации агента на тестовой зоне."""
import asyncio
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from .agents.meal_plan import format_recipe, run
from .meal_demo import catalog_context

MEAL = "🥗 Составить рацион"
MENU = "Главное меню"
RECIPES = "Рецепты"
EDIT = "Изменить запрос"
PROMPT = "Напиши цель по калориям или БЖУ, бюджет и ограничения. Можно указать порции, время и технику."


class Meal(StatesGroup):
    active = State()


def _keyboard(*labels):
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=label)] for label in labels],
                               resize_keyboard=True)


async def _answer(message, text, keyboard=None):
    chunks = [text[start:start + 1900] for start in range(0, len(text), 1900)]
    for chunk in chunks[:-1]:
        await message.answer(chunk)
    await message.answer(chunks[-1], reply_markup=keyboard)


async def main():
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Задайте BOT_TOKEN.")
    catalog = catalog_context(live=os.getenv("MEAL_LIVE") == "1")
    label = "демонстрационный каталог" if catalog["demo"] else "каталог зоны " + catalog["zone_ids"][0]
    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())

    @dispatcher.message(CommandStart())
    @dispatcher.message(F.text == MENU)
    async def show_menu(message: Message, state: FSMContext):
        await state.set_state(None)
        await message.answer(f"FoodAI · {label}", reply_markup=_keyboard(MEAL))

    @dispatcher.message(F.text == MEAL)
    @dispatcher.message(Meal.active, F.text == EDIT)
    async def start_meal(message: Message, state: FSMContext):
        await state.set_state(Meal.active)
        await message.answer(PROMPT, reply_markup=_keyboard(MENU))

    @dispatcher.message(Meal.active, F.text == RECIPES)
    async def show_recipes(message: Message, state: FSMContext):
        data = await state.get_data()
        recipes = data.get("previous", {}).get("recipes", [])
        if not recipes:
            await message.answer("Сначала попросите составить рацион.")
        for recipe in recipes:
            await _answer(message, format_recipe(recipe))

    @dispatcher.message(Meal.active, F.text)
    async def process(message: Message, state: FSMContext):
        data = await state.get_data()
        result = await run(message.text, {**catalog, "previous": data.get("previous")})
        if "recipes" in result["structured"]:
            await state.update_data(previous=result["structured"])
        elif data.get("previous"):
            result["buttons"].insert(0, RECIPES)
        await _answer(message, result["text"], _keyboard(*result["buttons"]))

    @dispatcher.message(Meal.active)
    async def text_needed(message: Message):
        await message.answer("Пришлите запрос текстом.")

    await dispatcher.start_polling(Bot(token))


if __name__ == "__main__":
    asyncio.run(main())
