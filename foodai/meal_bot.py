"""Отдельный бот «Составить рацион»."""
import asyncio
import os

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from .agents.meal_plan import format_recipe, run
from .meal_demo import FIXTURE, catalog_context
from .services.meal_demo_model import DemoModel
from .services.meal_form import QUESTIONS, meal_request, parse_answer

MEAL = "🥗 Составить рацион"
MENU = "Главное меню"
RECIPES = "Что приготовить?"
EDIT = "Замена ингредиента"


class Meal(StatesGroup):
    goals = State()
    budget = State()
    servings = State()
    equipment = State()
    ready = State()
    editing = State()


def _keyboard(*labels):
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=label)] for label in labels],
                               resize_keyboard=True)


async def _answer(message, text, keyboard=None):
    while len(text) > 3500:
        split = text.rfind("\n", 0, 3500)
        split = split if split > 0 else 3500
        await message.answer(text[:split])
        text = text[split:].lstrip("\n")
    await message.answer(text, reply_markup=keyboard)


def make_router(catalog):
    router = Router()
    form_keyboard = _keyboard(MENU)
    result_keyboard = _keyboard(RECIPES, EDIT, MEAL, MENU)

    @router.message(CommandStart())
    @router.message(F.text == MENU)
    async def show_menu(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Meal Planning · рацион на один день", reply_markup=_keyboard(MEAL))

    @router.message(F.text == MEAL)
    async def start_meal(message: Message, state: FSMContext):
        await state.clear()
        await state.set_state(Meal.goals)
        await message.answer(QUESTIONS["goals"], reply_markup=form_keyboard)

    @router.message(Meal.goals, F.text)
    @router.message(Meal.budget, F.text)
    @router.message(Meal.servings, F.text)
    async def get_answer(message: Message, state: FSMContext):
        field = (await state.get_state()).rsplit(":", 1)[-1]
        answer = parse_answer(field, message.text)
        if answer is None:
            await message.answer(QUESTIONS[field])
            return
        await state.update_data(**{field: answer})
        fields = list(QUESTIONS)
        next_field = fields[fields.index(field) + 1]
        await state.set_state(getattr(Meal, next_field))
        await message.answer(QUESTIONS[next_field])

    async def show_result(message, state, result):
        data = await state.get_data()
        previous = result["structured"]
        if previous.get("recipes"):
            await state.update_data(previous=previous)
            await state.set_state(Meal.ready)
        has_recipes = previous.get("recipes") or data.get("previous", {}).get("recipes")
        status = "Рацион не уложился во все условия.\n\n" if result["status"] == "partial" else ""
        budget = previous.get("profile", {}).get("budget")
        if budget is not None:
            status += f"Бюджет на день за все порции — {budget:g} ₽.\n\n"
        await _answer(message, status + result["text"],
                      result_keyboard if has_recipes else _keyboard(MEAL, MENU))

    @router.message(Meal.equipment, F.text)
    async def get_equipment(message: Message, state: FSMContext):
        equipment = parse_answer("equipment", message.text)
        if equipment is None:
            await message.answer(QUESTIONS["equipment"])
            return
        data = await state.get_data()
        prompt, form = meal_request({**data, "equipment": equipment})
        await state.set_state(Meal.ready)
        await show_result(message, state, await run(prompt, {**catalog, "meal_form": form}))

    @router.message(Meal.ready, F.text == RECIPES)
    @router.message(Meal.editing, F.text == RECIPES)
    async def show_recipes(message: Message, state: FSMContext):
        recipes = (await state.get_data()).get("previous", {}).get("recipes", [])
        if recipes:
            await _answer(message, "\n\n".join(map(format_recipe, recipes)), result_keyboard)

    @router.message(Meal.ready, F.text == EDIT)
    @router.message(Meal.editing, F.text == EDIT)
    async def ask_replacement(message: Message, state: FSMContext):
        if not (await state.get_data()).get("previous"):
            await message.answer("Сначала составьте рацион.")
            return
        await state.set_state(Meal.editing)
        await message.answer("Какой ингредиент убрать? Например: «Убери овсянку».",
                             reply_markup=result_keyboard)

    @router.message(Meal.editing, F.text)
    async def replace_ingredient(message: Message, state: FSMContext):
        previous = (await state.get_data())["previous"]
        await show_result(message, state, await run(message.text, {**catalog, "previous": previous}))

    return router


async def main():
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Задайте BOT_TOKEN.")
    live = os.getenv("MEAL_LIVE") == "1"
    path = os.getenv("MEAL_CATALOG_PATH") or FIXTURE.with_name("retail_msk_center.json")
    catalog = catalog_context(path, live=live)
    if not live and not catalog["demo"]:
        ingredients = {row["ingredient_id"] for row in catalog["products"] if row["available"]}
        catalog["model"] = DemoModel(retail=True, available=ingredients)
    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(make_router(catalog))
    async with Bot(token) as bot:
        await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
