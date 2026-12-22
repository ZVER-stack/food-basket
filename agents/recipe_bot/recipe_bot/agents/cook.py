from __future__ import annotations

import asyncio
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from recipe_bot.models import AgentResult, PantryItem, Recipe
from recipe_bot.normalize import canonical_ingredient, normalize_text, normalize_unit
from recipe_bot.services.address import resolve_address
from recipe_bot.services.catalog import Catalog, storefront_label
from recipe_bot.services.llm import (
    RecipeGenerationError, RecipeGenerator, RuleBasedRecipeGenerator, requested_recipe_name,
)
from recipe_bot.services.nutrition import calculate_nutrition
from recipe_bot.services.pantry import merge_pantry, parse_cook_request
from recipe_bot.services.pricing import calculate_baskets, calculate_deficits, compare_stores
from recipe_bot.storage import PantryStorage


class CookAgent:
    def __init__(
        self,
        catalog: Catalog,
        *,
        recipe_generator: RecipeGenerator | None = None,
        pantry_storage: PantryStorage | None = None,
        max_tool_calls: int = 8,
    ) -> None:
        self.catalog = catalog
        self.recipe_generator = recipe_generator or RuleBasedRecipeGenerator()
        self.pantry_storage = pantry_storage
        self.max_tool_calls = max_tool_calls

    async def run(self, user_text: str, context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(user_text, str) or not user_text.strip():
            return AgentResult(
                "Напиши, что есть дома, сколько порций нужно и сколько времени есть на готовку.",
                "need_clarification",
                buttons=["Главное меню"],
            ).to_dict()

        tool_log: list[dict[str, Any]] = []
        parsed = parse_cook_request(user_text)
        session = context.setdefault("cook_session", {})
        stored_pantry = self._load_stored_pantry(context)
        session_pantry = _pantry_from_dicts(session.get("pantry", []))
        context_pantry = _pantry_from_dicts(context.get("pantry", []))
        base_pantry = session_pantry or context_pantry or stored_pantry
        pantry = merge_pantry(
            () if parsed.replace_pantry else base_pantry,
            parsed.pantry, parsed.replacement, parsed.ambiguous_quantities,
            parsed.additive, parsed.removed,
        )
        self._log_tool(
            tool_log,
            "get_user_pantry",
            {"user_id": context.get("user_id")},
            {"items": len(pantry), "updated_from_message": len(parsed.pantry)},
        )

        normalized_request = normalize_text(user_text)
        preference = _recipe_preference(user_text, bool(parsed.pantry or parsed.removed), session)
        fixed_recipe = requested_recipe_name(preference)
        if not (pantry or parsed.empty_pantry or fixed_recipe
                or session.get("last_result") and (parsed.portions or parsed.time_limit_minutes or parsed.avoid or parsed.allow or parsed.equipment or parsed.removed)
                or re.match(r"^(?:хочу|приготовь|сделай|предложи)\s+\S", normalized_request)):
            return AgentResult(
                "Не удалось выделить домашние продукты. Напиши, например: «Дома 200 г риса, 3 яйца и 150 г моркови. На 2 порции, до 25 минут».",
                "need_clarification",
                {"tool_log": tool_log},
                ["Главное меню"],
            ).to_dict()

        portions = parsed.portions or int(session.get("portions") or context.get("portions") or 2)
        time_limit = parsed.time_limit_minutes or int(
            (None if fixed_recipe and preference == user_text
             else session.get("time_limit_minutes"))
            or context.get("time_limit_minutes")
            or (40 if fixed_recipe == "Салат Оливье" else 30)
        )
        equipment = parsed.equipment or tuple(session.get("equipment") or context.get("equipment") or ())
        no_oven = parsed.no_oven or bool(session.get("no_oven") or context.get("no_oven"))
        avoid = tuple(
            dict.fromkeys(
                (*[value for value in session.get("avoid", ()) if canonical_ingredient(value) not in parsed.allow],
                 *context.get("avoid", ()), *parsed.avoid)
            )
        )
        # Preserve the user's explicit pantry and restrictions even when no recipe fits.
        session.update(pantry=[item.to_dict() for item in pantry], portions=portions,
                       time_limit_minutes=time_limit, equipment=list(equipment),
                       no_oven=no_oven, avoid=list(avoid))

        address = resolve_address(
            self.catalog,
            address=context.get("address"),
            latitude=context.get("latitude"),
            longitude=context.get("longitude"),
            resolved_storefronts=context.get("resolved_storefronts"),
            zone_ids=context.get("zone_ids"),
        )
        self._log_tool(
            tool_log,
            "resolve_address",
            {"has_text": bool(context.get("address")), "has_geo": context.get("latitude") is not None},
            {"status": address.status, "storefronts": list(address.storefront_ids)},
        )
        if address.status != "ok":
            return AgentResult(
                address.reason or "Не удалось определить доступные витрины.",
                "need_clarification",
                {
                    "pantry": [item.to_dict() for item in pantry],
                    "address_resolution": address.to_dict(),
                    "tool_log": tool_log,
                },
                ["Изменить адрес", "Главное меню"],
            ).to_dict()

        generator = (RuleBasedRecipeGenerator() if fixed_recipe else
                     context.get("recipe_generator") or self.recipe_generator)
        generator_warning: str | None = None
        try:
            recipes = await asyncio.to_thread(
                generator.generate,
                pantry,
                portions=portions,
                time_limit_minutes=time_limit,
                equipment=equipment,
                no_oven=no_oven,
                avoid=avoid,
                preference_text=preference,
            )
        except RecipeGenerationError as exc:
            if not context.get("allow_offline_fallback", True):
                return AgentResult(
                    "Не удалось получить рецепт от модели. Попробуй ещё раз позже.",
                    "error",
                    {"error": str(exc), "tool_log": tool_log},
                ).to_dict()
            generator_warning = f"Groq недоступен; использован офлайн-генератор: {exc}"
            recipes = RuleBasedRecipeGenerator().generate(
                pantry,
                portions=portions,
                time_limit_minutes=time_limit,
                equipment=equipment,
                no_oven=no_oven,
                avoid=avoid,
                preference_text=preference,
            )

        excluded = {canonical_ingredient(item) for item in avoid}
        previous_name = session.get('last_result', {}).get('recipe', {}).get('name')
        different_dish = bool(previous_name and re.search(r'\b(?:другое блюдо|что то другое|что нибудь другое|другой рецепт)\b', normalized_request))
        appliances = {'плита', 'духовка', 'микроволновка', 'мультиварка'}
        recipes = [recipe for recipe in recipes if
                   not excluded.intersection(canonical_ingredient(item.ingredient) for item in recipe.ingredients)
                   and (not different_dish or normalize_text(recipe.name) != normalize_text(previous_name))
                   and recipe.portions == portions and 0 < recipe.time_minutes <= time_limit
                   and (not equipment or (set(recipe.equipment) & appliances).issubset(equipment))
                   and (not no_oven or 'духовка' not in recipe.equipment)]
        if not recipes:
            session.pop('last_result', None)
            return AgentResult(
                "Не нашёл выполнимый рецепт с указанными продуктами, временем и оборудованием. Уточни ограничения или добавь ещё продукты.",
                "need_clarification",
                {
                    "pantry": [item.to_dict() for item in pantry],
                    "constraints": _constraints_dict(portions, time_limit, equipment, no_oven, avoid),
                    "tool_log": tool_log,
                },
            ).to_dict()

        recipe = recipes[0]
        deficits = calculate_deficits(recipe.ingredients, pantry)
        self._log_tool(
            tool_log,
            "calculate_deficits",
            {"recipe": recipe.name, "pantry_items": len(pantry)},
            {"missing_items": len(deficits["deficits"]), "unknown": deficits["unknown_quantities"]},
        )

        candidates_by_ingredient: dict[str, list[Any]] = {}
        baskets: list[dict[str, Any]] = []
        comparison = {"winner": None, "complete": [], "incomplete": []}
        if deficits["deficits"]:
            for item in deficits["deficits"]:
                ingredient = canonical_ingredient(item["ingredient"])
                candidates_by_ingredient[ingredient] = self.catalog.search_products(
                    ingredient,
                    storefront_ids=address.storefront_ids,
                    zone_ids=address.zone_ids,
                    filters={"package_unit": normalize_unit(item["unit"], ingredient)},
                    limit=max(50, len(address.storefront_ids) * 12),
                )
            self._log_tool(
                tool_log,
                "search_products",
                {"queries": [item["ingredient"] for item in deficits["deficits"]]},
                {
                    "candidate_counts": {
                        key: len(value) for key, value in candidates_by_ingredient.items()
                    }
                },
            )
            baskets = calculate_baskets(
                deficits["deficits"], candidates_by_ingredient, address.storefront_ids
            )
            self._log_tool(
                tool_log,
                "calculate_basket",
                {"storefronts": list(address.storefront_ids)},
                {"complete": sum(item["status"] == "complete" for item in baskets)},
            )

        nutrition = calculate_nutrition(recipe)
        self._log_tool(
            tool_log,
            "calculate_nutrition",
            {"recipe": recipe.name},
            {"status": nutrition["status"]},
        )

        if baskets:
            comparison = compare_stores(baskets)
            self._log_tool(
                tool_log,
                "compare_stores",
                {"basket_count": len(baskets)},
                {
                    "winner": comparison["winner"]["storefront_id"]
                    if comparison["winner"]
                    else None
                },
            )
        comparison["missing_storefronts"] = self.catalog.missing_storefronts(address.storefront_ids)

        clarifications: list[str] = []
        if deficits["unknown_quantities"]:
            containers = set(parsed.ambiguous_quantities) & set(deficits["unknown_quantities"])
            if "молоко" in containers:
                clarifications.append(
                    "Уточни, сколько молока осталось в мл: размер банки неизвестен."
                )
                containers.remove("молоко")
            if containers:
                clarifications.append(
                    "Уточни остаток " + ", ".join(sorted(containers))
                    + " в граммах или миллилитрах: размер упаковки неизвестен."
                )
            other_unknown = set(deficits["unknown_quantities"]) - set(parsed.ambiguous_quantities)
            if other_unknown:
                clarifications.append("Уточни количество дома: " + ", ".join(sorted(other_unknown)))
        if deficits["unit_conflicts"]:
            clarifications.append("Уточни единицы измерения домашних запасов.")
        if parsed.replacement:
            replacement_name = parsed.replacement[1]
            replacement_stock = next(
                (item for item in pantry if canonical_ingredient(item.ingredient) == replacement_name),
                None,
            )
            if replacement_stock is not None and replacement_stock.quantity is None:
                clarifications.append(f"Уточни, сколько продукта «{replacement_name}» есть дома.")

        status = "ok"
        if clarifications or (deficits["deficits"] and comparison["winner"] is None):
            status = "partial"
        warnings = [value for value in (generator_warning, self.catalog.notice) if value]
        text = _render_text(
            recipe,
            pantry,
            deficits,
            comparison,
            nutrition,
            clarifications,
            self.catalog.notice,
        )
        structured = {
            "pantry": [item.to_dict() for item in pantry],
            "constraints": _constraints_dict(portions, time_limit, equipment, no_oven, avoid),
            "recipe": recipe.to_dict(),
            "alternatives": [item.to_dict() for item in recipes[1:]],
            "deficits": deficits,
            "baskets": baskets,
            "comparison": comparison,
            "nutrition": nutrition,
            "address_resolution": address.to_dict(),
            "clarifications": clarifications,
            "warnings": warnings,
            "tool_log": tool_log,
        }
        session.update(
            {
                "pantry": structured["pantry"],
                "portions": portions,
                "time_limit_minutes": time_limit,
                "equipment": list(equipment),
                "no_oven": no_oven,
                "avoid": list(avoid),
                "last_result": structured,
            }
        )
        self._save_stored_pantry(context, pantry)
        return AgentResult(text, status, structured).to_dict()

    def _load_stored_pantry(self, context: dict[str, Any]) -> tuple[PantryItem, ...]:
        storage = context.get("pantry_storage") or self.pantry_storage
        user_id = context.get("user_id")
        if storage is None or user_id is None:
            return ()
        return tuple(storage.load_pantry(user_id))

    def _save_stored_pantry(
        self, context: dict[str, Any], pantry: Iterable[PantryItem]
    ) -> None:
        storage = context.get("pantry_storage") or self.pantry_storage
        user_id = context.get("user_id")
        if storage is not None and user_id is not None:
            storage.save_pantry(user_id, pantry)

    def _log_tool(
        self,
        log: list[dict[str, Any]],
        tool: str,
        arguments: dict[str, Any],
        result_summary: dict[str, Any],
    ) -> None:
        if len(log) >= self.max_tool_calls:
            raise RuntimeError("Cook agent tool-call limit exceeded")
        log.append(
            {"step": len(log) + 1, "tool": tool, "arguments": arguments, "result": result_summary}
        )


async def run(user_text: str, context: dict[str, Any]) -> dict[str, Any]:
    """Common agent contract used by the Telegram router."""

    catalog = context.get("catalog")
    if catalog is None:
        catalog_path = context.get("catalog_path") or _default_catalog_path()
        catalog = _load_catalog(str(Path(catalog_path).resolve()))
    if context.get("tool_calling_client") is not None or context.get("use_groq_tools"):
        from recipe_bot.agents.tool_calling import ToolCallingCookAgent
        from recipe_bot.services.llm import GroqToolCallingClient

        client = context.get("tool_calling_client") or GroqToolCallingClient()
        return await ToolCallingCookAgent(
            catalog,
            client,
            pantry_storage=context.get("pantry_storage"),
        ).run(user_text, context)
    generator = context.get("recipe_generator")
    agent = CookAgent(
        catalog,
        recipe_generator=generator,
        pantry_storage=context.get("pantry_storage"),
    )
    return await agent.run(user_text, context)


@lru_cache(maxsize=8)
def _load_catalog(path: str) -> Catalog:
    return Catalog.from_file(path)


def _default_catalog_path() -> Path:
    return Path(__file__).resolve().parents[2] / "fixtures" / "test_catalog.json"


def _recipe_preference(user_text: str, has_pantry: bool, session: dict[str, Any]) -> str:
    previous_recipe = session.get("last_result", {}).get("recipe", {}).get("name")
    request = normalize_text(user_text)
    if re.search(r"\b(?:вместо|замени)\b", request) or re.search(r"(?:^|[,;.!?]\s*)\s*(?:хочу|приготовь|сделай)\s+", user_text, re.I):
        return user_text
    if previous_recipe and re.search(r'\b(?:другое блюдо|что то другое|что нибудь другое|другой рецепт)\b', request):
        return f'{user_text}. Не повторяй прежнее блюдо «{previous_recipe}».'
    if previous_recipe and (
        re.match(r"^(?:теперь|до|на|для)\b", request)
        or has_pantry and not re.search(r"\b(?:хочу|сделай|приготовь|предложи|давай)\b", request)
    ):
        return f"{previous_recipe}. {user_text}"
    return user_text


def _pantry_from_dicts(values: Iterable[Any]) -> tuple[PantryItem, ...]:
    result: list[PantryItem] = []
    for value in values:
        if isinstance(value, PantryItem):
            result.append(value)
        elif isinstance(value, dict) and value.get("ingredient"):
            result.append(
                PantryItem(
                    str(value["ingredient"]),
                    float(value["quantity"]) if value.get("quantity") is not None else None,
                    str(value.get("unit") or "g"),
                    value.get("quantity_assumed") is True,
                )
            )
    return tuple(result)


def _constraints_dict(
    portions: int,
    time_limit: int,
    equipment: Iterable[str],
    no_oven: bool,
    avoid: Iterable[str],
) -> dict[str, Any]:
    return {
        "portions": portions,
        "time_limit_minutes": time_limit,
        "equipment": list(equipment),
        "no_oven": no_oven,
        "avoid": list(avoid),
    }


def _render_text(
    recipe: Recipe,
    pantry: Iterable[PantryItem],
    deficits: dict[str, Any],
    comparison: dict[str, Any],
    nutrition: dict[str, Any],
    clarifications: list[str],
    catalog_notice: str | None,
) -> str:
    blocks = [f"🍳 {recipe.name}\n{recipe.portions} порц. · {recipe.time_minutes} мин"]
    home = [
        f"{item.ingredient} (1 кг по умолчанию)" if item.quantity_assumed else
        f"{item.ingredient} ({_format_number(item.quantity)} {_unit_label(item.unit)})"
        if item.quantity is not None else f"{item.ingredient} (?)"
        for item in pantry
    ]
    supplies = ["🏠 Дома: " + ", ".join(home)] if home else []
    if deficits["deficits"]:
        shopping = [
            f"{item['ingredient']} ({_format_number(item['quantity'])} {_unit_label(item['unit'])})"
            for item in deficits["deficits"]
        ]
        supplies.append("🛒 Докупить: " + ", ".join(shopping))
    if supplies:
        blocks.append("\n".join(supplies))
    if clarifications:
        blocks.append("⚠️ " + "\n".join(clarifications))

    if not deficits["deficits"]:
        blocks.append("Покупать ничего не нужно. Итого 0 ₽.")
    else:
        if deficits["unknown_quantities"] or deficits["unit_conflicts"]:
            blocks.append("Суммы предварительные, пока не уточнены запасы.")
        baskets = comparison.get("complete", []) + comparison.get("incomplete", [])
        winner = comparison.get("winner")
        if not winner:
            blocks.append("Полной корзины нет; самый дешёвый сервис не определён.")
        for basket in baskets:
            is_winner = winner and basket["storefront_id"] == winner["storefront_id"]
            lines = _basket_heading(basket, "🏆" if is_winner else "🏪")
            if basket["status"] == "complete":
                status = "Самая дешёвая полная корзина" if is_winner else "Всё из списка найдено"
                lines.append(f"✓ {status}")
            else:
                found = ", ".join(item["ingredient"] for item in basket.get("items", []))
                if found:
                    lines.append("✓ Найдено: " + found)
                lines.append("✕ Нет: " + ", ".join(basket["missing"]))
            blocks.append("\n".join(lines))
        for label in comparison.get("missing_storefronts", []):
            blocks.append(f"🏪 {label}\nНет данных для этого адреса")

        notes = [catalog_notice or "Цены из выгрузок, без доставки."]
        if any("offer_total_rub" in basket for basket in baskets):
            notes.append("Лавка в сравнении по цене до скидки.")
        blocks.append("\n".join(notes))

    if not nutrition["unknown_ingredients"]:
        blocks.append(nutrition_summary(nutrition))
    if deficits.get("estimated_conversions") or recipe.source == "groq_estimated_pieces":
        blocks.append("Вес поштучных продуктов оценён приблизительно.")
    return "\n\n".join(blocks)


def render_basket_details(comparison: dict[str, Any]) -> str:
    blocks = ["🧾 Товары и цены"]
    for basket in comparison.get("complete", []) + comparison.get("incomplete", []):
        lines = _basket_heading(basket, "🏪")
        for item in basket.get("items", []):
            lines.append(f"• {item['name']}\n  {_package_label(item)} · {_format_money(item['line_total_rub'])}")
        if basket["missing"]:
            lines.append("✕ Нет: " + ", ".join(basket["missing"]))
        blocks.append("\n".join(lines))
    for label in comparison.get("missing_storefronts", []):
        blocks.append(f"🏪 {label}\nНет данных для этого адреса")
    blocks.append("Цены из выгрузок, без доставки.")
    return "\n\n".join(blocks)


def _basket_heading(basket: dict[str, Any], icon: str) -> list[str]:
    title = f"{icon} {_store_label(basket)}"
    if basket.get("items"):
        title += f" — {_format_money(basket['total_rub'])}"
        if basket["status"] == "incomplete":
            title += " за найденное"
    lines = [title]
    if basket.get("offer_total_rub") is not None:
        lines.append(f"По акции в выгрузке — {_format_money(basket['offer_total_rub'])}")
    return lines


def nutrition_summary(nutrition: dict[str, Any]) -> str:
    if nutrition["unknown_ingredients"]:
        return "Не хватает данных КБЖУ: " + ", ".join(nutrition["unknown_ingredients"])
    macros = nutrition["per_portion"]
    return (f"КБЖУ на порцию ≈ {macros['kcal']} ккал · Б {macros['protein']} · "
            f"Ж {macros['fat']} · У {macros['carbs']} г")


def _unit_label(unit: str) -> str:
    return {"g": "г", "ml": "мл", "pcs": "шт"}.get(unit, unit)


def _package_label(item: dict[str, Any]) -> str:
    if item.get('price_basis') == 'kg':
        return f"{_format_number(item['required_quantity'])} г (весовой товар)"
    amount = f"{_format_number(item['package_qty'])} {_unit_label(item['package_unit'])}"
    return f"{item['packages']} × {amount}" if item["packages"] > 1 else amount


def _store_label(basket: dict[str, Any]) -> str:
    return storefront_label(str(basket.get("storefront_id") or ""), basket.get("service"))


def _format_number(value: float | int | None) -> str:
    if value is None:
        return "?"
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.1f}".rstrip("0").rstrip(".")


def _format_money(value: float | int) -> str:
    return f"{float(value):.2f}".replace(".00", "") + " ₽"
