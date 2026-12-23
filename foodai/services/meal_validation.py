"""Проверка рецептов, ограничений и стоимости рациона."""
import re

from .meal_catalog import calculate_baskets
from .recipe_text import simple_recipe, unexpected_word
from .meal_nutrition import NUTRIENTS, calculate_nutrition, number

MEALS = ("breakfast", "lunch", "dinner", "snack")
LABELS = dict(zip(MEALS, ("Завтрак", "Обед", "Ужин", "Перекус")))
NUTRIENT_LABELS = dict(zip(NUTRIENTS, ("ккал", "белок", "жиры", "углеводы")))
STATES = ("raw", "dry", "ready", "cooked")
COOKWARE = {"кастрюля", "сковорода", "нож", "разделочная доска", "миска", "тарелка", "лопатка", "противень", "форма для запекания"}
RUBLE_UNIT = r"(?:₽|(?:рублей|рубля|рубль|руб|р)\b\.?)"
EXCLUSION_PATTERNS = {
    'pork': r'свинин\w*|свинь\w*',
    'fish': r'рыб\w*', 'oats': r'овсян\w*|хлопь\w*|геркулес\w*', 'cottage_cheese': r'творог\w*',
    'rice': r'рис(?:а|ом)?', 'buckwheat': r'гречк\w*', 'banana': r'банан\w*',
    'tomato': r'помидор\w*|томат\w*', 'chicken_breast': r'куриц\w*|курин\w* грудк\w*',
    'turkey_breast': r'индейк\w*', 'sunflower_oil': r'подсолнечн\w* масл\w*',
}


def canonical(value):
    return " ".join(value.lower().replace("ё", "е").split())


def requested_exclusions(text):
    exclusions = set()
    alternatives = "|".join(f"(?:{pattern})" for pattern in EXCLUSION_PATTERNS.values())
    lists = re.findall(rf"\b(?:без|убери|исключи|не ем)\s+((?:{alternatives})\b"
                       rf"(?:\s*(?:,|\bи\b)\s*(?:{alternatives})\b)*)", canonical(text))
    for group in lists:
        for ingredient in re.split(r"\s*(?:,|\bи\b)\s*", group):
            exclusions.update(code for code, pattern in EXCLUSION_PATTERNS.items()
                              if re.fullmatch(pattern, ingredient))
    return exclusions


def equipment_name(value):
    name = canonical(value)
    return {"plita": "плита", "stove": "плита", "blender": "блендер", "oven": "духовка",
            "pot": "кастрюля", "pan": "сковорода", "frying pan": "сковорода", "knife": "нож",
            "cutting board": "разделочная доска", "microwave": "микроволновка",
            "mixer": "миксер", "slow cooker": "мультиварка", "multicooker": "мультиварка",
            "multi cooker": "мультиварка", "multi-cooker": "мультиварка", "air fryer": "аэрогриль",
            "airfryer": "аэрогриль", "air-fryer": "аэрогриль", "bowl": "миска"}.get(name, name)


def as_text(value, limit=160):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Ожидался непустой текст.")
    return value.strip()


def text_list(values, maximum):
    if not isinstance(values, list) or len(values) > maximum:
        raise ValueError("Некорректный список.")
    return [as_text(value, 300) for value in values]


def as_count(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Ожидалось целое число от {low} до {high}.")
    return value


def validate_profile(values):
    profile = {
        "servings": as_count(values.get("servings", 1), 1, 8),
        "excluded": [canonical(v) for v in text_list(values.get("excluded", []), 20)],
        "allergies": [canonical(v) for v in text_list(values.get("allergies", []), 20)],
        "equipment": [equipment_name(v) for v in text_list(values.get("equipment", []), 10)],
        "budget_basis": values.get("budget_basis", "purchase"),
        "targets": {},
        "replace_meal": values.get("replace_meal"),
    }
    if profile["budget_basis"] not in ("purchase", "consumed"):
        raise ValueError("Уточните, что ограничивает бюджет — покупку или расход продуктов.")
    if profile["replace_meal"] not in (*MEALS, None):
        raise ValueError("Укажите, какой приём пищи изменить.")
    if values.get("minutes") is not None:
        profile["minutes"] = as_count(values["minutes"], 1, 480)
    if values.get("budget") is not None:
        profile["budget"] = float(number(values["budget"]))
    for key, target in values.get("targets", {}).items():
        if key not in NUTRIENTS or target["mode"] not in ("exact", "min", "max"):
            raise ValueError("Укажите цель по КБЖУ и тип границы.")
        value = float(number(target["value"]))
        if key == "kcal" and value == 0:
            raise ValueError("Укажите цель по калориям больше нуля.")
        profile["targets"][key] = {"mode": target["mode"], "value": value}
    if not profile["targets"] and "budget" not in profile:
        raise ValueError("Укажите бюджет или хотя бы одну цель по КБЖУ.")

    targets = profile["targets"]
    if all(key in targets and targets[key]["mode"] == "exact" for key in NUTRIENTS):
        kcal = targets["kcal"]["value"]
        estimated = sum(targets[key]["value"] * factor for key, factor in (
            ("protein", 4), ("fat", 9), ("carbs", 4),
        ))
        if abs(kcal - estimated) > max(50, kcal * 0.2):
            raise ValueError(f"Заданные БЖУ дают примерно {estimated:g} ккал. Уточните цель.")
    return profile


def recipe_list(recipes, profile, catalog, repair_text=False):
    if not isinstance(recipes, list) or not 3 <= len(recipes) <= 4:
        raise ValueError("Нужны завтрак, обед и ужин. Перекус необязателен.")
    result = {}
    blocked = set(profile["excluded"] + profile["allergies"])
    sku_keys = {}
    for key, products in catalog.items():
        for product in products:
            alias = (product["sku"], key[1], key[2])
            sku_keys[alias] = key if alias not in sku_keys or sku_keys[alias] == key else None
    for recipe in recipes:
        meal = recipe["meal"]
        if meal not in MEALS or meal in result:
            raise ValueError("Каждый приём пищи должен встречаться один раз.")
        servings = as_count(recipe["servings"], 1, 8)
        equipment = [equipment_name(v) for v in text_list(recipe["equipment"], 8)]
        minutes = as_count(recipe["cook_minutes"], 0, 480)
        steps = text_list(recipe["steps"], 7)
        if any(re.fullmatch(r"(?:шаг|step)\s*\d+[.:)]?", step.strip(), re.I) for step in steps):
            raise ValueError("Опишите действие в каждом шаге рецепта, например «Промойте рис».")
        if len(steps) < 3:
            raise ValueError(f"Для приёма пищи {LABELS[meal].lower()} нужны 3–7 шагов. Указано {len(steps)}.")
        unavailable = set(equipment) - set(profile["equipment"]) - COOKWARE
        if profile["equipment"] and unavailable:
            available = ", ".join(profile["equipment"])
            missing = ", ".join(sorted(unavailable))
            raise ValueError(f"В рецепте указана отсутствующая техника: {missing}. Доступно: {available}.")
        if minutes > profile.get("minutes", 480):
            raise ValueError("Рецепт превышает лимит времени.")
        if not isinstance(recipe["ingredients"], list) or not 1 <= len(recipe["ingredients"]) <= 12:
            raise ValueError("На блюдо нужно от 1 до 12 ингредиентов.")
        ingredients = []
        for item in recipe["ingredients"]:
            identifier, state, unit = item["ingredient_id"], item["state"], item["unit"]
            key = (identifier, state, unit)
            if key not in catalog and key not in sku_keys:
                parts = identifier.rsplit("/", 2)
                if len(parts) == 3 and parts[1] in STATES:
                    if parts[1:] != [state, unit]:
                        raise ValueError(f"В коде {identifier} указаны другие состояние или единица измерения.")
                    key = (parts[0], state, unit)
            if key not in catalog and sku_keys.get(key):
                key = sku_keys[key]
            quantity = number(item["quantity"])
            if not 0 < quantity <= 5000:
                raise ValueError("Количество ингредиента должно быть больше 0 и не больше 5000.")
            if canonical(key[0]) in ("water", "вода") and state in STATES and unit in ("ml", "g"):
                continue  # Вода для готовки указывается в шагах и не закупается.
            products = catalog.get(key, ())
            if not products:
                raise ValueError(f"В текущем каталоге нет ингредиента {'/'.join(key)}. Замените его или проверьте состояние и единицу.")
            terms = {canonical(key[0])}
            for product in products:
                terms.update(canonical(v) for v in (
                    product.get("ingredient_name", product["name"]),
                    product["name"], *product.get("tags", []),
                ))
            if any(word in term or (
                word in EXCLUSION_PATTERNS and re.search(rf"\b(?:{EXCLUSION_PATTERNS[word]})\b", term)
            ) for word in blocked for term in terms):
                raise ValueError(f"Ингредиент {key[0]} нарушает ограничение.")
            ingredients.append({
                "ingredient_id": key[0], "state": key[1], "unit": key[2],
                "quantity": float(quantity * profile["servings"] / servings),
                "name": products[0].get("ingredient_name", products[0]["name"]),
            })
        if not ingredients:
            raise ValueError("В блюде должен быть хотя бы один продукт помимо воды.")
        instructions = canonical(" ".join(steps))
        for stem, device in (("блендер", "блендер"), ("духов", "духовка"),
                             ("микроволнов", "микроволновка"), ("мультивар", "мультиварка"),
                             ("миксер", "миксер"), ("аэрогрил", "аэрогриль")):
            if stem in instructions and device not in equipment:
                raise ValueError(f"В шагах используется техника вне списка: {device}. Исправьте рецепт.")
        dish = as_text(recipe["dish"])
        word = unexpected_word(dish, steps, ingredients)
        if word:
            replacement = simple_recipe(ingredients, equipment) if repair_text else None
            if replacement is None:
                raise ValueError(f"Слово «{word}» не подтверждено составом блюда. "
                                 "Используйте только перечисленные ингредиенты и простые действия.")
            dish, steps = replacement
        result[meal] = {
            "meal": meal, "dish": dish, "servings": profile["servings"],
            "ingredients": ingredients, "equipment": equipment, "cook_minutes": minutes,
            "steps": steps,
        }
    if not set(MEALS[:3]) <= result.keys():
        raise ValueError("Добавьте завтрак, обед и ужин.")
    return [result[meal] for meal in MEALS if meal in result]


def evaluate(recipes, profile, offers, storefront_ids):
    items = [item for recipe in recipes for item in recipe["ingredients"]]
    baskets = calculate_baskets(items, offers, storefront_ids)
    complete = [basket for basket in baskets if basket["complete"]]
    winner = complete[0] if complete else None
    cost_key = "total_rub" if profile["budget_basis"] == "purchase" else "consumed_rub"

    for basket in complete:
        products = {
            (product["ingredient_id"], product["state"], product["package_unit"]): product
            for line in basket["items"] for product in [line["product"]]
        }
        basket["nutrition"] = calculate_nutrition(_with_products(items, products, profile["servings"]))
        basket["checks"] = _targets(basket["nutrition"], profile)
        if any(not calculate_nutrition(_with_products(r["ingredients"], products, profile["servings"]))["energy_consistent"]
               for r in recipes):
            basket["nutrition"]["complete"] = False
        if "budget" in profile:
            basket["budget_ok"] = basket[cost_key] <= profile["budget"]
    matching = [
        basket for basket in complete
        if basket["nutrition"]["complete"] and basket.get("budget_ok", True)
        and all(check["ok"] for check in basket["checks"].values())
    ]
    verified = [basket for basket in complete if basket["nutrition"]["complete"]]
    selected = next(iter(matching or verified), winner)
    nutrition_products = {}
    if selected:
        for line in selected["items"]:
            product = line["product"]
            nutrition_products[product["ingredient_id"], product["state"], product["package_unit"]] = product
    nutrition = calculate_nutrition(_with_products(items, nutrition_products, profile["servings"]))
    dishes = [
        calculate_nutrition(_with_products(recipe["ingredients"], nutrition_products, profile["servings"]))
        for recipe in recipes
    ]
    for basket in baskets:
        for line in basket["items"]:
            line.pop("product")
    return {
        "recipes": recipes, "dishes": dishes, "nutrition": nutrition,
        "checks": _targets(nutrition, profile), "baskets": baskets,
        "cheapest": winner, "selected": selected,
        "meets_constraints": bool(matching) and not profile["allergies"],
    }


def _with_products(items, products, servings):
    return [
        {**item, "quantity": number(item["quantity"]) / servings,
         "product": products.get((item["ingredient_id"], item["state"], item["unit"]))}
        for item in items
    ]


def _targets(nutrition, profile):
    checks = {}
    for key, target in profile["targets"].items():
        goal, mode = target["value"], target["mode"]
        actual = nutrition["totals"][key]
        tolerance = 0.10 if key == "kcal" else 0.15
        satisfied = {
            "exact": abs(actual - goal) <= goal * tolerance,
            "min": actual >= goal,
            "max": actual <= goal,
        }[mode]
        checks[key] = {
            **target, "actual": actual, "delta": actual - goal,
            "ok": satisfied if nutrition["complete"] else None,
        }
    return checks
