"""Local Telegram entry point for the cooking prototype."""

import asyncio
import logging
import os
import re
from html import escape
from pathlib import Path
from urllib.request import getproxies

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.token import TokenValidationError
from dotenv import load_dotenv

from recipe_bot.agents.cook import nutrition_summary, render_basket_details, run
from recipe_bot.services.catalog import Catalog
from recipe_bot.services.delivery_addresses import DeliveryAddress, address_key, load_delivery_addresses
from recipe_bot.services.delivery_quotes import compare_delivery, lavka_quotes, render_delivery
from recipe_bot.services.llm import GroqRecipeGenerator, GroqToolCallingClient
from recipe_bot.services.price_lookup import render_price_lookup
from recipe_bot.storage import PantryStorage

ROOT = Path(__file__).resolve().parents[1]
REFERENCE_ZONES = ROOT.parents[1] / "parsers/yandex_lavka/data/yandex_lavka_ten_zones"
COOK = "🍳 Что приготовить?"
PRICE = "💰 Сравнить цены"
MENU = "Главное меню"
ADDRESS = "📍 Изменить адрес"
RECIPE = "📖 Рецепт"
BASKET_DETAILS = "📋 Товары и цены"
REVISE = "Изменить блюдо"
PROMPT = ("Напиши, какое блюдо хочешь, что есть дома и сколько порций нужно. "
          "Если блюдо ещё не выбрано, подберу рецепт по запасам.")


def keyboard(*rows: str | tuple[str, ...]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label) for label in ((row,) if isinstance(row, str) else row)]
                  for row in rows],
        resize_keyboard=True,
    )


def telegram_html(response: str) -> str:
    lines = []
    for line in response.splitlines():
        safe = escape(line, quote=False)
        if line.startswith(("🍳 ", "🏆 ", "🏪 ", "🧾 ")) or line in ("Ингредиенты", "Как приготовить"):
            safe = f"<b>{safe}</b>"
        elif line.startswith(("🏠 Дома: ", "🛒 Докупить: ")):
            heading, _, content = safe.partition(": ")
            safe = f"<b>{heading}:</b> {content}"
        lines.append(safe)
    return "\n".join(lines)


def response_chunks(response: str, limit: int = 4000) -> list[str]:
    """Keep service blocks together when a long comparison needs several messages."""
    chunks: list[str] = []
    current = ""
    for block in response.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(block) <= limit:
            current = block
            continue
        for line in block.splitlines():
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) > limit and current:
                chunks.append(current)
                current = line
            else:
                current = candidate
    if current:
        chunks.append(current)
    return chunks


def cooking_router(
    catalog: Catalog, storage: PantryStorage, groq_options: dict,
    addresses: tuple[DeliveryAddress, ...] = (),
) -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    sessions: dict[int, dict] = {}
    price_mode: set[int] = set()
    multi_source = catalog.address.get("kind") == "multi_snapshot"
    snapshot = catalog.address.get("kind") in {"lavka_snapshot", "multi_snapshot"}
    address_choices = {address_key(point.address): point for point in addresses}
    selected_addresses: dict[int, DeliveryAddress] = {}
    pending_addresses: set[int] = set()

    async def choose_address(message: Message, prompt: str = "Выбери адрес доставки из списка.") -> None:
        if not addresses:
            await message.answer("Для этого каталога список адресов недоступен.", reply_markup=keyboard(COOK))
            return
        user_id = message.from_user.id
        pending_addresses.add(user_id)
        price_mode.discard(user_id)
        await message.answer(prompt, reply_markup=keyboard(*(point.address for point in addresses)))

    def menu_keyboard() -> ReplyKeyboardMarkup:
        return keyboard(COOK, ADDRESS) if addresses else keyboard(COOK)

    def result_keyboard(result: dict) -> ReplyKeyboardMarkup:
        if not result.get("recipe"):
            return keyboard(MENU)
        comparison = result.get("comparison", {})
        details = (RECIPE, BASKET_DETAILS) if comparison.get("complete") or comparison.get("incomplete") else (RECIPE,)
        return keyboard(details, (REVISE, MENU))

    def last_result(message: Message) -> dict:
        if message.from_user.id in pending_addresses:
            return {}
        return sessions.get(message.from_user.id, {}).get("cook_session", {}).get("last_result", {})

    async def send_result(message: Message, response: str, markup: ReplyKeyboardMarkup) -> None:
        for chunk in response_chunks(response):
            await message.answer(telegram_html(chunk), parse_mode="HTML", reply_markup=markup)

    async def show_prices(message: Message, query: str) -> None:
        point = selected_addresses.get(message.from_user.id)
        zone_id = point.zone_id if point else (catalog.zone_ids[0] if catalog.zone_ids else "")
        price_mode.discard(message.from_user.id)
        await send_result(message, render_price_lookup(catalog, query, zone_id), menu_keyboard())

    @router.message(CommandStart())
    @router.message(Command("menu"))
    @router.message(F.text == MENU)
    async def menu(message: Message) -> None:
        user_id = message.from_user.id
        price_mode.discard(user_id)
        point = selected_addresses.get(user_id)
        if addresses and point is None:
            await choose_address(message)
            return
        pending_addresses.discard(user_id)
        catalog_label = (
            f"{'Сравнение сервисов' if multi_source else 'Яндекс Лавка'} · "
            f"{point.zone_name if point else catalog.zone_ids[0]}"
            if snapshot else "тестовый каталог"
        )
        await message.answer(f"FoodAI · {catalog_label}\n\n{PROMPT}", reply_markup=menu_keyboard())

    @router.message(F.text == ADDRESS)
    @router.message(Command("address", "zone"))
    async def change_address(message: Message) -> None:
        await choose_address(message)

    @router.message(Command("sources"))
    async def sources(message: Message) -> None:
        if not catalog.source_stats:
            await message.answer("Загружен тестовый каталог.")
            return
        lines = ["Загруженные каталоги:"]
        for name, stats in catalog.source_stats.items():
            lines.append(
                f"• {', '.join(stats['services'])}: {stats['loaded']} предложений в "
                f"{stats['zones']} зонах ({name})"
            )
        await message.answer("\n".join(lines))

    @router.message(F.text == COOK)
    async def cook(message: Message) -> None:
        user_id = message.from_user.id
        if addresses and (user_id in pending_addresses or user_id not in selected_addresses):
            await choose_address(message)
            return
        price_mode.discard(user_id)
        await message.answer(PROMPT, reply_markup=keyboard(MENU))

    @router.message(F.text == PRICE)
    async def prices(message: Message) -> None:
        user_id = message.from_user.id
        if addresses and user_id not in selected_addresses:
            await choose_address(message)
            return
        price_mode.add(user_id)
        await message.answer("Какой товар найти? Например: «молоко» или «творог».",
                             reply_markup=keyboard(MENU))

    @router.message(Command("price"))
    async def price_command(message: Message) -> None:
        if addresses and message.from_user.id not in selected_addresses:
            await choose_address(message)
            return
        query = (message.text or "").partition(" ")[2].strip()
        if query:
            await show_prices(message, query)
        else:
            price_mode.add(message.from_user.id)
            await message.answer("Напиши товар после /price или отдельным сообщением.")

    @router.message(F.text == REVISE)
    async def revise(message: Message) -> None:
        price_mode.discard(message.from_user.id)
        await message.answer("Напиши, что изменить. Например, «Теперь на 4 порции».")

    @router.message(F.text == RECIPE)
    @router.message(Command("recipe"))
    async def show_recipe(message: Message) -> None:
        result = last_result(message)
        recipe = result.get("recipe")
        if not recipe:
            await message.answer(PROMPT, reply_markup=menu_keyboard())
            return
        units = {"g": "г", "ml": "мл", "pcs": "шт"}
        ingredients = [
            f"• {item['ingredient']} — {item['quantity']} {units.get(item['unit'], item['unit'])}"
            for item in recipe["ingredients"]
        ]
        steps = [f"{index}. {step}" for index, step in enumerate(recipe["steps"], 1)]
        blocks = [f"🍳 {recipe['name']}\n{recipe['portions']} порц. · {recipe['time_minutes']} мин",
                  "Ингредиенты\n" + "\n".join(ingredients),
                  "Как приготовить\n" + "\n".join(steps)]
        if result.get("nutrition"):
            blocks.append(nutrition_summary(result["nutrition"]))
        estimates = result.get("deficits", {}).get("estimated_conversions", [])
        if estimates:
            details = ", ".join(f"{item['ingredient']} ≈ {item['grams_per_piece']} г/шт" for item in estimates)
            blocks.append("Оценка веса: " + details)
        await send_result(message, "\n\n".join(blocks), result_keyboard(result))

    @router.message(F.text == BASKET_DETAILS)
    @router.message(Command("basket"))
    async def show_basket(message: Message) -> None:
        result = last_result(message)
        comparison = result.get("comparison", {})
        if not (comparison.get("complete") or comparison.get("incomplete")):
            await message.answer("Сначала напиши, что хочешь приготовить.", reply_markup=menu_keyboard())
            return
        await send_result(message, render_basket_details(comparison), result_keyboard(result))

    @router.message(F.text)
    async def handle(message: Message) -> None:
        user_id = message.from_user.id
        if addresses and (user_id in pending_addresses or user_id not in selected_addresses):
            point = address_choices.get(address_key(message.text))
            if point is None:
                await choose_address(message, "Для этого адреса нет проверенной выгрузки. Выбери адрес из списка.")
                return
            selected_addresses[user_id] = point
            pending_addresses.discard(user_id)
            sessions.pop(user_id, None)
            await message.answer(
                f"{point.address} · {point.zone_name}\nГексагон H3: {point.h3_index}\n\n{PROMPT}",
                reply_markup=menu_keyboard(),
            )
            return
        direct_price = re.match(
            r"^(?:сколько стоит|цена(?: на)?|поч[её]м)\s+(.+)",
            message.text.strip(), re.IGNORECASE,
        )
        if direct_price:
            await show_prices(message, direct_price.group(1).strip(" ?!.,"))
            return
        if user_id in price_mode:
            await show_prices(message, message.text)
            return
        point = selected_addresses.get(user_id)
        zone_id = point.zone_id if point else (catalog.zone_ids[0] if snapshot else None)
        context = sessions.setdefault(user_id, {
            "user_id": user_id,
            "address": zone_id if snapshot else catalog.address.get("label"),
            "catalog": catalog,
            "pantry_storage": storage,
            "cook_session": {},
        })
        if zone_id:
            context["zone_ids"] = [zone_id]
            context["resolved_storefronts"] = list(catalog.storefronts_for_zone(zone_id))
        result = await run(message.text, {**context, **groq_options}) if groq_options else None
        if result is None or (
            result["status"] != "need_clarification" and not result["structured"].get("recipe")
        ):
            result = await run(message.text, context)
            if groq_options:
                result["text"] = "Использован офлайн-режим.\n\n" + result["text"]
        response = result["text"]
        details = result.get("structured", {})
        deficits = details.get("deficits", {})
        if point and deficits.get("deficits") and not multi_source:
            if deficits.get("unknown_quantities") or deficits.get("unit_conflicts"):
                response += "\n\nУточни запасы, чтобы рассчитать корзину с доставкой."
            else:
                checkout = await asyncio.to_thread(
                    compare_delivery, details["baskets"], point.address, {"lavka": lavka_quotes},
                )
                response += "\n\n" + render_delivery(checkout)
        await send_result(message, response, result_keyboard(details))

    return router


async def main() -> None:
    load_dotenv(ROOT / ".env")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Заполни BOT_TOKEN в .env.")
    source_paths = [value.strip() for value in os.getenv("CATALOG_PATHS", "").split(";") if value.strip()]
    if source_paths:
        catalog = Catalog.from_sources(
            [ROOT / value for value in source_paths],
            ROOT / os.getenv(
                "CATALOG_ZONE_MAPPING_PATH", str(REFERENCE_ZONES / "zone_h3_mapping.csv")
            ),
        )
    else:
        catalog = Catalog.from_file(ROOT / os.getenv("CATALOG_PATH", "fixtures/test_catalog.json"))
    addresses = load_delivery_addresses(
        ROOT / os.getenv("CATALOG_ZONES_PATH", str(REFERENCE_ZONES / "zones.csv")),
        catalog.zone_ids,
    )
    if catalog.address.get("kind") in {"lavka_snapshot", "multi_snapshot"} and len(catalog.zone_ids) > 1 and not addresses:
        raise SystemExit("Не найден справочник адресов для загруженных зон каталога.")
    groq_options = {}
    if os.getenv("GROQ_API_KEY", "").strip():
        if os.getenv("FOODAI_GROQ_TOOLS") == "1":
            groq_options["tool_calling_client"] = GroqToolCallingClient()
        else:
            groq_options["recipe_generator"] = GroqRecipeGenerator()
            groq_options["allow_offline_fallback"] = False
    local_dir = ROOT / ".foodai-local"
    local_dir.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.WARNING)
    try:
        proxy = os.getenv("TELEGRAM_PROXY") or getproxies().get("https")
        bot = Bot(token=token, session=AiohttpSession(proxy=proxy))
    except TokenValidationError:
        raise SystemExit("Проверь формат BOT_TOKEN в .env.") from None
    with PantryStorage(local_dir / "pantry.sqlite3") as storage:
        async with bot.context():
            while True:
                try:
                    account = await bot.get_me()
                    webhook = await bot.get_webhook_info()
                    break
                except TelegramAPIError as error:
                    logging.warning("Telegram недоступен (%s); повтор через 30 с", type(error).__name__)
                    await asyncio.sleep(30)
            if webhook.url:
                raise SystemExit("У бота настроен webhook. Для локального polling используй отдельного тестового бота.")
            dispatcher = Dispatcher()
            dispatcher.include_router(cooking_router(catalog, storage, groq_options, addresses))
            print(f"Telegram подключён: @{account.username}. Отправь /start.", flush=True)
            await dispatcher.start_polling(bot, handle_as_tasks=False, close_bot_session=False)


if __name__ == "__main__":
    asyncio.run(main())
