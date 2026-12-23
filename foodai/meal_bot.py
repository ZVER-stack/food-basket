"""Отдельный бот «Составить рацион»."""
import asyncio
import os
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from .agents.meal_plan import format_recipe, run
from .meal_demo import FIXTURE, catalog_context
from .services.meal_demo_model import DemoModel
from .services.meal_validation import RUBLE_UNIT, equipment_name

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
        await message.answer("Какие цели по КБЖУ на день для одного человека? Например: "
                             "«2200 ккал, белка не менее 140 г, жиров до 70 г, без рыбы».",
                             reply_markup=form_keyboard)

    @router.message(Meal.goals, F.text)
    async def get_goals(message: Message, state: FSMContext):
        if not re.search(r"\d", message.text) or not re.search(
            r"ккал|калори|бел|жир|углевод|[кбжу]{3,}", message.text, re.I
        ):
            await message.answer("Укажите хотя бы одну цель, например «2200 ккал».")
            return
        await state.update_data(goals=message.text.strip())
        await state.set_state(Meal.budget)
        await message.answer("Сколько готовы потратить на продукты за день на все порции? Например: 900 ₽.")

    @router.message(Meal.budget, F.text)
    async def get_budget(message: Message, state: FSMContext):
        match = re.fullmatch(rf"(?:до\s+)?(\d{{1,8}}(?:[,.]\d{{1,2}})?)\s*(?:{RUBLE_UNIT})?",
                             message.text.strip().lower())
        if not match or float(match[1].replace(",", ".")) <= 0:
            await message.answer("Укажите сумму в рублях, например «900 ₽».")
            return
        await state.update_data(budget=float(match[1].replace(",", ".")))
        await state.set_state(Meal.servings)
        await message.answer("Сколько порций нужно для каждого блюда? Напишите число от 1 до 8.")

    @router.message(Meal.servings, F.text)
    async def get_servings(message: Message, state: FSMContext):
        match = re.fullmatch(r"([1-8])(?:\s*порц\w*)?", message.text.strip().lower())
        if not match:
            await message.answer("Напишите число порций от 1 до 8.")
            return
        await state.update_data(servings=int(match[1]))
        await state.set_state(Meal.equipment)
        await message.answer("Какая техника есть дома и на чём можно готовить? "
                             "Например: «плита», «аэрогриль» или «плита, духовка, аэрогриль».")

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
        equipment = [equipment_name(part) for part in re.split(r"\s*(?:[,;]|\bи\b)\s*",
                                                               message.text.strip()) if part.strip()]
        if not equipment or len(equipment) > 10 or any(len(part) > 40 for part in equipment):
            await message.answer("Перечислите технику через запятую, например «плита, аэрогриль».")
            return
        data = await state.get_data()
        form = {"budget": data["budget"], "servings": data["servings"], "equipment": equipment}
        prompt = (f"{data['goals']}; до {form['budget']:g} ₽; {form['servings']} порции; "
                  f"{', '.join(equipment)}; 1 день")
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
