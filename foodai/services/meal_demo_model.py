"""Детерминированная имитация ответов Groq для приёмки без сети."""
import json
import re

from .meal_validation import canonical, EXCLUSION_PATTERNS, RUBLE_UNIT
from .recipe_text import simple_recipe


def _recipe(meal, dish, ingredients, steps, minutes):
    return {
        "meal": meal, "dish": dish, "servings": 1, "equipment": ["плита"],
        "cook_minutes": minutes, "steps": steps,
        "ingredients": [
            {"ingredient_id": code, "state": state, "quantity": grams, "unit": "g"}
            for code, state, grams in ingredients
        ],
    }


def _menu(with_oats):
    grain, name = ("oats", "овсяные хлопья") if with_oats else ("rice", "рис")
    return [
        _recipe("breakfast", "Овсянка с творогом и бананом" if with_oats else "Рис с творогом и бананом",
                [(grain, "dry", 100), ("cottage_cheese", "ready", 200), ("banana", "raw", 150)],
                [f"Сварите {name} в воде до мягкости.", "Нарежьте банан.",
                 "Добавьте к крупе творог и банан."], 25),
        _recipe("lunch", "Рис с тушёным куриным филе и томатами",
                [("rice", "dry", 110), ("chicken_breast", "raw", 250), ("tomato", "raw", 160),
                 ("sunflower_oil", "ready", 12)],
                ["Отварите рис в воде.", "Нарежьте филе и помидоры. Обжарьте филе в масле.",
                 "Добавьте помидоры и тушите до 74 °C в центре кусочков филе. Подавайте с рисом."], 35),
        _recipe("dinner", "Гречка с курицей и свежими томатами",
                [("buckwheat", "dry", 110), ("chicken_breast", "raw", 230), ("tomato", "raw", 170),
                 ("sunflower_oil", "ready", 12)],
                ["Промойте гречку и отварите в воде.", "Нарежьте филе и обжарьте на масле до 74 °C внутри.",
                 "Нарежьте помидоры, подайте с гречкой и курицей."], 35),
    ]


def _call(index, tool, args):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"demo-{index}", "type": "function",
        "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)},
    }]}


def _amount(text, pattern):
    match = re.search(pattern, text)
    return float(match[1].replace(",", ".").replace(" ", "")) if match else None


def _profile(text, previous):
    profile = dict(previous)
    profile.pop("replace_meal", None)
    targets = dict(profile.get("targets", {}))
    for key, label in (
        ("kcal", "ккал"), ("protein", "бел(?:ка|ок|ки|ков)"), ("fat", "жир(?:а|ов|ы)?"),
        ("carbs", "углевод(?:ов|ы|а)?"),
    ):
        if key == "kcal":
            before = re.search(r"(?:(не менее|от|не более|до)\s+)?(\d+(?:[,.]\d+)?)\s*ккал", text)
            if before:
                targets[key] = {
                    "value": float(before[2].replace(",", ".")),
                    "mode": {"не менее": "min", "от": "min", "не более": "max", "до": "max"}.get(before[1], "exact"),
                }
            continue
        match = re.search(rf"{label}\s*(не менее|от|не более|до)?\s*(\d+(?:[,.]\d+)?)", text)
        if match:
            targets[key] = {
                "value": float(match[2].replace(",", ".")),
                "mode": {"не менее": "min", "от": "min", "не более": "max", "до": "max"}.get(match[1], "exact"),
            }
    budget = _amount(text, r"(\d{1,3}(?: \d{3})+|\d+(?:[,.]\d+)?)\s*" + RUBLE_UNIT)
    if budget is not None:
        profile["budget"] = budget
    servings = _amount(text, r"(\d+)\s*порц")
    if servings is not None:
        profile["servings"] = int(servings)
    minutes = _amount(text, r"(\d+)\s*мин")
    if minutes is not None:
        profile["minutes"] = int(minutes)
    if "плита" in text or re.search(r"без\s+духовк", text):
        profile["equipment"] = ["плита"]
    if "съеденного" in text:
        profile["budget_basis"] = "consumed"

    blocked = set(profile.get("excluded", []))
    for identifier, pattern in EXCLUSION_PATTERNS.items():
        if re.search(rf"(?:без|убери|исключи|не ем)\s+(?:{pattern})\b", text):
            blocked.add(identifier)
    if "убери овсян" in text and previous:
        profile["replace_meal"] = "breakfast"
    profile["excluded"] = sorted(blocked)
    profile["targets"] = targets
    return profile


def _retail_menu(with_oats):
    grain = "oats" if with_oats else "rice"
    breakfast = "Овсяная каша" if with_oats else "Рисовая каша"
    return [
        _recipe("breakfast", breakfast + " с творогом", [(grain, "dry", 100), ("cottage_cheese", "ready", 180)],
                ["Сварите крупу в воде.", "Добавьте творог.", "Перемешайте и подавайте."], 25),
        _recipe("lunch", "Индейка с гречкой", [("turkey_breast", "raw", 200), ("buckwheat", "dry", 110),
                ("tomato", "raw", 150)], ["Отварите гречку.", "Потушите индейку с помидорами до готовности.",
                "Подавайте с гречкой."], 35),
        _recipe("dinner", "Рис с индейкой", [("rice", "dry", 130), ("turkey_breast", "raw", 200),
                ("tomato", "raw", 150)], ["Сварите рис.", "Потушите индейку с нарезанными помидорами до готовности.",
                "Добавьте рис и перемешайте."], 35),
    ]


class DemoModel:
    def __init__(self, retail=False, available=None):
        self.menu = _retail_menu if retail else _menu
        self.retail = retail
        self.available = set(available) if available is not None else None

    def adaptive_menu(self, profile):
        blocked = set(profile['excluded']) | set(profile.get('allergies', []))
        blocked.update(identifier for identifier, pattern in EXCLUSION_PATTERNS.items()
                       if any(re.fullmatch(pattern, term) for term in blocked))
        allowed = self.available - blocked
        grains = [code for code in ('oats', 'rice', 'buckwheat') if code in allowed]
        proteins = [code for code in ('chicken_breast', 'turkey_breast', 'cottage_cheese') if code in allowed]
        if not grains or not proteins:
            return []
        if profile.get('equipment') and 'плита' not in profile['equipment']:
            return []
        breakfast = [(grains[0], 'dry', 100)]
        if 'cottage_cheese' in allowed:
            breakfast.append(('cottage_cheese', 'ready', 180))
        if 'banana' in allowed:
            breakfast.append(('banana', 'raw', 100))
        if len(breakfast) == 1:
            protein = proteins[0]
            breakfast.append((protein, 'ready' if protein == 'cottage_cheese' else 'raw', 120))
        # Reuse the same protein for lunch and dinner so the user need not buy
        # two different packages merely to satisfy the menu template.
        protein = proteins[0]
        protein_state = 'ready' if protein == 'cottage_cheese' else 'raw'
        lunch = [(grains[min(1, len(grains)-1)], 'dry', 120), (protein, protein_state, 200)]
        dinner = [(grains[-1], 'dry', 130), (protein, protein_state, 200)]
        if 'tomato' in allowed:
            lunch.append(('tomato', 'raw', 150)); dinner.append(('tomato', 'raw', 150))
        result = []
        for meal, parts, minutes in (('breakfast', breakfast, 25), ('lunch', lunch, 35), ('dinner', dinner, 35)):
            recipe = _recipe(meal, '', parts, [], minutes)
            recipe['dish'], recipe['steps'] = simple_recipe(recipe['ingredients'], recipe['equipment'])
            result.append(recipe)
        return result

    async def __call__(self, messages, tools):
        request = json.loads(messages[1]["content"])
        text = canonical(request["request"])
        history = [message for message in messages if message["role"] == "tool"]
        step = len(history)
        fixed_profile = request.get("fixed_profile")
        profile = fixed_profile or _profile(text, request["previous_profile"])
        search_step = 0 if fixed_profile else 1
        if "аллерг" in text:
            question = "Офлайн-демо не проверяет аллергены. Для такого запроса нужен полный состав товаров."
            return _call(step, "ask_user", {"question": question}) if not step else {"role": "assistant"}
        if not (profile["targets"] or "budget" in profile):
            question = "Укажите калории, цель по БЖУ или бюджет, например «2200 ккал, до 900 ₽»."
            return _call(step, "ask_user", {"question": question}) if not step else {"role": "assistant"}
        # The standalone demo retains its original limited set; the shared
        # catalog adapter can handle exact exclusions from its available IDs.
        supported = r'рыб\w*|овсян\w*|хлопь\w*|геркулес\w*' if self.available is None else '|'.join(EXCLUSION_PATTERNS.values()) + r'|духовк\w*'
        unknown = re.search(r"\b(?:без|убери|исключи|не ем)\s+(?!(?:" + supported + r")\b)\w+", text)
        if unknown:
            question = ("В офлайн-демо поддержаны запреты на рыбу и овсянку. Для других запретов используйте Groq."
                        if self.available is None else "Не удалось однозначно определить ограничение. Уточните конкретный продукт, который нужно исключить.")
            return _call(step, "ask_user", {"question": question}) if not step else {"role": "assistant"}
        recipes = self.adaptive_menu(profile) if self.available is not None else self.menu("oats" not in profile["excluded"])
        if not recipes:
            return _call(step, 'ask_user', {'question': 'Не удалось составить рацион с этими ограничениями из доступных продуктов. Уточните разрешённые продукты и технику.'}) if not step else {'role': 'assistant'}
        previous_recipes = request["previous_recipes"]
        if self.available is not None and previous_recipes and (profile.get('replace_meal') or profile.get('replace_meals')):
            replace_meals = set(profile.get('replace_meals') or [profile.get('replace_meal')])
            recipes = [r for r in recipes if r['meal'] in replace_meals] + [r for r in previous_recipes if r['meal'] not in replace_meals]
        elif profile.get("replace_meal") and previous_recipes:
            recipes = [recipes[0], *[recipe for recipe in previous_recipes if recipe["meal"] != "breakfast"]]
        if step < search_step:
            return _call(step, "set_request", profile)
        if step == search_step:
            if history and "error" in json.loads(history[0]["content"]):
                return {"role": "assistant"}
            ingredients = sorted({item["ingredient_id"] for recipe in recipes for item in recipe["ingredients"]})
            return _call(step, "search_products", {"queries": ingredients})
        if step == search_step + 1 and not self.retail:
            return _call(step, "get_reference_nutrition", {"ingredient_id": "chicken_breast", "state": "raw"})
        evaluation_step = search_step + (1 if self.retail else 2)
        search = json.loads(history[search_step]["content"])
        revision = ""
        if self.available is None and search.get("oats") == []:
            recipes[0] = self.menu(False)[0]
            if not search.get("rice"):
                return {"role": "assistant"}
            revision = "В каталоге нет овсянки. На завтрак предложен рис с творогом."
        if self.available is None and profile.get("replace_meal") == "breakfast":
            revision = "Овсянку заменили рисом. Обед и ужин сохранены."
        if step == evaluation_step:
            args = {"recipes": recipes}
            if revision:
                args["revision"] = revision
            return _call(step, "evaluate_menu", args)
        if self.available is None and step == evaluation_step + 1 and not profile.get("replace_meal"):
            check = json.loads(history[-1]["content"])
            if check.get("budget_ok") is False and profile.get("budget_basis", "purchase") == "purchase":
                if "oats" in search and search.get("rice") and "oats" not in profile["excluded"]:
                    recipes[0] = self.menu(False)[0]
                    return _call(step, "evaluate_menu", {
                        "recipes": recipes,
                        "revision": "Для снижения цены заменил овсянку рисом из корзины.",
                    })
            protein = check.get("checks", {}).get("protein")
            if protein and protein["mode"] == "min" and protein["ok"] is False:
                grams = min(100, (protein["value"] - protein["actual"]) * 5)
                recipes[2]["ingredients"][1]["quantity"] += grams
                return _call(step, "evaluate_menu", {
                    "recipes": recipes, "revision": "Увеличена порция птицы в ужине для цели по белку.",
                })
        return {"role": "assistant", "content": "Расчёт готов."}
