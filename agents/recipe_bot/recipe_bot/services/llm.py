from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from recipe_bot.models import Ingredient, PantryItem, Recipe
from recipe_bot.normalize import APPROX_PIECE_WEIGHTS_G, canonical_ingredient, normalize_text, normalize_unit


class RecipeGenerationError(RuntimeError):
    pass


class RecipeGenerator(Protocol):
    def generate(
        self,
        pantry: Sequence[PantryItem],
        *,
        portions: int,
        time_limit_minutes: int,
        equipment: Sequence[str],
        no_oven: bool,
        avoid: Sequence[str],
        preference_text: str,
    ) -> list[Recipe]: ...


class ToolCallingClient(Protocol):
    def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> dict[str, Any]: ...


class GroqToolCallingClient:
    """Minimal OpenAI-compatible Groq client for an explicit tool loop."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 30,
    ) -> None:
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.model = model or os.getenv("MODEL_NAME", "openai/gpt-oss-120b")
        self.base_url = base_url or os.getenv(
            "GROQ_BASE_URL", "https://api.groq.com/openai/v1"
        )
        self.timeout_seconds = timeout_seconds
        if not self.api_key:
            raise RecipeGenerationError("GROQ_API_KEY is not configured")

    def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": "auto",
        }
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "FoodAI/0.1",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = json.load(response)
            message = raw["choices"][0]["message"]
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            suffix = f"; retry after {retry_after}s" if retry_after else ""
            raise RecipeGenerationError(f"Groq returned HTTP {exc.code}{suffix}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError) as exc:
            raise RecipeGenerationError(f"Groq tool request failed: {exc}") from exc
        if not isinstance(message, dict):
            raise RecipeGenerationError("Groq returned an invalid tool message")
        return message


@dataclass(frozen=True)
class _RecipeTemplate:
    name: str
    reason: str
    time_minutes: int
    equipment: tuple[str, ...]
    ingredients_per_portion: tuple[Ingredient, ...]
    steps: tuple[str, ...]


_TEMPLATES = (
    _RecipeTemplate(
        "Блины на молоке",
        "Использует молоко, яйца и пшеничную муку из домашних запасов.",
        25,
        ("плита",),
        (Ingredient("молоко", 125, "ml"), Ingredient("яйцо", 1, "pcs"),
         Ingredient("мука пшеничная", 75, "g"), Ingredient("сахар", 7.5, "g"),
         Ingredient("соль", 0.5, "g"), Ingredient("масло растительное", 5, "ml")),
        ("Взбейте яйца с молоком, сахаром и солью.",
         "Постепенно добавьте муку и перемешайте до однородности.",
         "Смажьте сковороду маслом и обжаривайте тонкие блины с двух сторон."),
    ),
    _RecipeTemplate(
        "Блины без сахара",
        "Несладкие тонкие блины из молока, яиц и муки.",
        25,
        ("плита",),
        (Ingredient("молоко", 125, "ml"), Ingredient("яйцо", 1, "pcs"),
         Ingredient("мука пшеничная", 75, "g"), Ingredient("соль", 0.5, "g"),
         Ingredient("масло растительное", 5, "ml")),
        ("Взбейте яйца с молоком и солью.",
         "Постепенно добавьте муку и перемешайте до однородности.",
         "Смажьте сковороду маслом и обжаривайте тонкие блины с двух сторон."),
    ),
    _RecipeTemplate(
        "Картофельное пюре с сосисками",
        "По одной сосиске на человека; вес поштучных продуктов приблизительный.",
        30,
        ("плита",),
        (
            Ingredient("картофель", 200, "g"),
            Ingredient("молоко", 50, "ml"),
            Ingredient("сливочное масло", 10, "g"),
            Ingredient("сосиска", 50, "g"),
        ),
        (
            "Отварите очищенный картофель до мягкости.",
            "Подогрейте молоко и разомните картофель с молоком и маслом.",
            "Приготовьте сосиски по инструкции на упаковке.",
            "Подайте пюре с одной сосиской на порцию.",
        ),
    ),
    _RecipeTemplate(
        "Салат Оливье",
        "Классический вариант; колбаса и консервированный горошек учитываются отдельно.",
        40,
        ("плита",),
        (
            Ingredient("картофель", 100, "g"),
            Ingredient("морковь", 50, "g"),
            Ingredient("яйцо", 1, "pcs"),
            Ingredient("колбаса", 60, "g"),
            Ingredient("горошек", 50, "g"),
            Ingredient("огурцы соленые", 40, "g"),
            Ingredient("майонез", 30, "g"),
            Ingredient("лук", 10, "g"),
            Ingredient("соль", 1, "g"),
        ),
        (
            "Отварите картофель, морковь и яйца, затем остудите.",
            "Нарежьте овощи, яйца, колбасу и солёные огурцы кубиками.",
            "Добавьте консервированный горошек без жидкости и мелко нарезанный лук.",
            "Заправьте майонезом, посолите и перемешайте.",
        ),
    ),
    _RecipeTemplate(
        "Жареный рис с яйцом и морковью",
        "Использует основные продукты из домашних запасов и готовится на одной сковороде.",
        25,
        ("плита",),
        (
            Ingredient("рис", 100, "g"),
            Ingredient("яйцо", 1, "pcs"),
            Ingredient("морковь", 75, "g"),
        ),
        (
            "Промойте сухой рис и отварите его до готовности.",
            "Нарежьте морковь и обжарьте на сковороде до мягкости.",
            "Добавьте рис, затем яйца и перемешивайте до готовности яиц.",
            "Проверьте вкус и сразу подавайте.",
        ),
    ),
    _RecipeTemplate(
        "Омлет с молоком",
        "Быстрое блюдо из яиц; докупить нужно только то, чего действительно нет дома.",
        15,
        ("плита",),
        (Ingredient("яйцо", 1, "pcs"), Ingredient("молоко", 50, "ml")),
        (
            "Взбейте яйца с молоком до однородности.",
            "Вылейте смесь на разогретую сковороду.",
            "Готовьте под крышкой на слабом огне до схватывания.",
        ),
    ),
    _RecipeTemplate(
        "Гречка с курицей и морковью",
        "Сытное блюдо с крупой и белком, которое укладывается в короткий лимит времени.",
        25,
        ("плита",),
        (
            Ingredient("гречка", 80, "g"),
            Ingredient("курица", 120, "g"),
            Ingredient("морковь", 50, "g"),
        ),
        (
            "Промойте гречку и поставьте вариться.",
            "Нарежьте курицу и морковь небольшими кусочками.",
            "Обжарьте курицу до готовности, добавьте морковь.",
            "Смешайте с готовой гречкой и прогрейте две минуты.",
        ),
    ),
    _RecipeTemplate(
        "Рисовая каша на молоке",
        "Подходит, когда дома есть рис, а недостающее молоко можно точно посчитать.",
        20,
        ("плита",),
        (Ingredient("рис", 80, "g"), Ingredient("молоко", 250, "ml")),
        (
            "Промойте рис и залейте небольшим количеством воды.",
            "После впитывания воды добавьте молоко.",
            "Варите на слабом огне, помешивая, до мягкости риса.",
        ),
    ),
)


def requested_recipe_name(preference_text: str) -> str | None:
    # A stock sentence can precede the actual request ("Дома ничего нет. Хочу омлет").
    request = re.search(r"(?:^|[,.!?;]\s*)(?:хочу|приготовь|сделай)\s+([^.!?;]+)", preference_text, re.IGNORECASE)
    dish = re.split(r"\b(?:дома|у меня)\b", normalize_text(request[1] if request else preference_text), maxsplit=1)[0]
    if "оливье" in dish:
        return "Салат Оливье"
    if re.fullmatch(r"омлет(?: с молоком)?(?: теперь)?(?: на \d+ порци\w*)?(?: без духовки)?", dish.strip()):
        return "Омлет с молоком"
    if re.search(r"\bблин(?:ы|ов|чики)\b", dish):
        if re.search(r"\b(?:без|не ем|исключи)\s+сахар\w*\b", normalize_text(preference_text)):
            return "Блины без сахара"
        if not re.search(r"\bбез\b", dish):
            return "Блины на молоке"
    if "пюре" in dish and ("сосис" in dish or "сосик" in dish):
        return "Картофельное пюре с сосисками"
    if re.search(r"\bжарен\w* рис(?:а|ом)? с (?:яйц\w* и морков\w*|морков\w* и яйц\w*)\b", dish):
        return "Жареный рис с яйцом и морковью"
    return None


class RuleBasedRecipeGenerator:
    """Deterministic offline fallback used by tests and API-free demos."""

    def generate(
        self,
        pantry: Sequence[PantryItem],
        *,
        portions: int,
        time_limit_minutes: int,
        equipment: Sequence[str],
        no_oven: bool,
        avoid: Sequence[str],
        preference_text: str,
    ) -> list[Recipe]:
        pantry_names = {canonical_ingredient(item.ingredient) for item in pantry}
        avoided = {canonical_ingredient(item) for item in avoid}
        preference = preference_text.casefold()
        requested_dish = requested_recipe_name(preference_text)
        if requested_dish == "Блины на молоке" and "сахар" in avoided:
            requested_dish = "Блины без сахара"
        allowed_equipment = set(equipment)
        ranked: list[tuple[int, _RecipeTemplate]] = []
        for template in _TEMPLATES:
            if requested_dish and requested_dish != template.name:
                continue
            if template.time_minutes > time_limit_minutes:
                continue
            if no_oven and "духовка" in template.equipment:
                continue
            if allowed_equipment and not set(template.equipment).issubset(allowed_equipment):
                continue
            template_names = {
                canonical_ingredient(item.ingredient)
                for item in template.ingredients_per_portion
            }
            if template_names & avoided:
                continue
            overlap = len(template_names & pantry_names)
            preference_bonus = sum(
                4 for name in template_names if name in preference
            )
            if pantry_names and overlap == 0 and preference_bonus == 0 and not requested_dish:
                continue
            ranked.append((overlap * 10 + preference_bonus, template))
        ranked.sort(key=lambda item: (-item[0], item[1].time_minutes, item[1].name))

        recipes: list[Recipe] = []
        for _, template in ranked[:2]:
            ingredients = tuple(
                Ingredient(
                    item.ingredient,
                    item.quantity * portions,
                    item.unit,
                )
                for item in template.ingredients_per_portion
            )
            recipes.append(
                Recipe(
                    template.name,
                    template.reason,
                    portions,
                    template.time_minutes,
                    template.equipment,
                    ingredients,
                    template.steps,
                    source="offline_rules",
                )
            )
        return recipes


class GroqRecipeGenerator:
    """Groq-compatible recipe generator with strict JSON validation.

    Python still calculates deficits, packaging, prices and nutrition after the
    model response. The exact home address is never sent to the model.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 30,
    ) -> None:
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.model = model or os.getenv("MODEL_NAME", "openai/gpt-oss-120b")
        self.base_url = base_url or os.getenv(
            "GROQ_BASE_URL", "https://api.groq.com/openai/v1"
        )
        self.timeout_seconds = timeout_seconds
        if not self.api_key:
            raise RecipeGenerationError("GROQ_API_KEY is not configured")

    def generate(
        self,
        pantry: Sequence[PantryItem],
        *,
        portions: int,
        time_limit_minutes: int,
        equipment: Sequence[str],
        no_oven: bool,
        avoid: Sequence[str],
        preference_text: str,
    ) -> list[Recipe]:
        input_data = {
            "pantry": [item.to_dict() for item in pantry],
            "portions": portions,
            "time_limit_minutes": time_limit_minutes,
            "equipment": list(equipment),
            "no_oven": no_oven,
            "avoid": list(avoid),
            "preference": preference_text,
        }
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Ты генерируешь 1-2 выполнимых рецепта. Верни только JSON: "
                        "{\"recipes\":[{\"name\":str,\"reason\":str,\"portions\":int,"
                        "\"time_minutes\":int,\"equipment\":[str],\"ingredients\":["
                        "{\"ingredient\":str,\"quantity\":number,\"unit\":\"g|ml|pcs\"}],"
                        "\"steps\":[str]}]}. Не выдумывай наличие продуктов. Соблюдай время, "
                        "оборудование и запреты. Нужны 3-7 шагов. Количества в ingredients укажи "
                        "на все запрошенные порции. Для названного блюда сначала рассчитай обычную "
                        "порцию и умножь на число порций. Не уменьшай нужное количество до того, "
                        "сколько есть дома. Вес риса и круп указывай в сухом виде, если в рецепте "
                        "их надо сварить. Если пользователь явно "
                        "попросил блюдо с конкретным ингредиентом, включи его в рецепт, даже "
                        "если его нет в запасах. Обычную воду для варки укажи только в шагах, "
                        "не как покупаемый ингредиент. Если пользователь просит только определённые продукты, "
                        "не добавляй приправы или масло. Python посчитает докупку."
                    ),
                },
                {"role": "user", "content": json.dumps(input_data, ensure_ascii=False)},
            ],
        }
        request = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "FoodAI/0.1",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = json.load(response)
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            suffix = f"; retry after {retry_after}s" if retry_after else ""
            raise RecipeGenerationError(f"Groq returned HTTP {exc.code}{suffix}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RecipeGenerationError(f"Groq request failed: {exc}") from exc
        try:
            content = raw["choices"][0]["message"]["content"]
            data = json.loads(content)
            recipes = [
                recipe_from_payload(item, portions, time_limit_minutes, no_oven)
                for item in data["recipes"][:2]
            ]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RecipeGenerationError("Groq returned an invalid recipe payload") from exc
        if not recipes:
            raise RecipeGenerationError("Groq returned no usable recipes")
        return recipes


def recipe_from_payload(
    item: dict[str, Any], portions: int, time_limit: int, no_oven: bool
) -> Recipe:
    if item.get("portions", portions) != portions:
        raise ValueError("recipe portion count differs from the request")
    time_minutes = int(item["time_minutes"])
    if time_minutes > time_limit:
        raise ValueError("recipe exceeds time limit")
    steps = tuple(str(step).strip() for step in item["steps"] if str(step).strip())
    if not 3 <= len(steps) <= 7:
        raise ValueError("recipe must have 3-7 steps")
    equipment = tuple(str(value) for value in item.get("equipment", []))
    if no_oven and (
        "духовка" in equipment or any("духов" in step.casefold() or "запек" in step.casefold() for step in steps)
    ):
        raise ValueError("recipe uses an oven")
    ingredients_list: list[Ingredient] = []
    estimated_pieces = False
    for value in item["ingredients"]:
        ingredient = canonical_ingredient(str(value["ingredient"]))
        quantity = float(value["quantity"])
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("recipe ingredient quantity must be positive and finite")
        unit = normalize_unit(str(value["unit"]), ingredient)
        if unit == "pcs" and ingredient in APPROX_PIECE_WEIGHTS_G:
            quantity *= APPROX_PIECE_WEIGHTS_G[ingredient]
            unit = "g"
            estimated_pieces = True
        ingredients_list.append(Ingredient(ingredient, quantity, unit))
    ingredients = tuple(ingredients_list)
    return Recipe(
        str(item["name"]),
        str(item.get("reason") or "Подходит под заданные условия."),
        portions,
        time_minutes,
        equipment,
        ingredients,
        steps,
        source="groq_estimated_pieces" if estimated_pieces else "groq",
    )
