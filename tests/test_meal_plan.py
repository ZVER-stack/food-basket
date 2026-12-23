import json
import unittest

from foodai.agents.meal_plan import MAX_TOOLS, run
from foodai.meal_demo import FIXTURE, SCENARIOS, catalog_context
from foodai.services.meal_catalog import calculate_baskets
from foodai.services.meal_demo_model import _call
from foodai.services.meal_llm import GroqUnavailable
from foodai.services.meal_nutrition import calculate_nutrition, get_reference_nutrition


class NutritionTest(unittest.TestCase):
    def test_m1_product_values(self):
        row = {
            "ingredient_id": "chicken_breast", "quantity": 180,
            "state": "raw", "unit": "g",
            "product": {"nutrition_per": "100_g", "state": "raw",
                        "kcal": 110, "protein": 21, "fat": 2, "carbs": 0},
        }
        self.assertEqual(calculate_nutrition([row])["totals"]["kcal"], 198)
        self.assertEqual(calculate_nutrition([row])["totals"]["protein"], 37.8)

    def test_unknown_state_and_basis_are_not_converted(self):
        row = {"ingredient_id": "chicken_breast", "state": "cooked", "unit": "g", "quantity": 180}
        self.assertFalse(calculate_nutrition([row])["complete"])
        self.assertIsNone(get_reference_nutrition("chicken_breast", "cooked"))
        row.update(state="raw", unit="ml")
        self.assertFalse(calculate_nutrition([row])["complete"])

    def test_fixture_basket_ceil_and_missing(self):
        context = catalog_context(FIXTURE)
        products = [p for p in context["products"] if p["sku"] in {
            "A_MILK", "A_EGGS", "B_MILK", "B_EGGS", "C_MILK",
        }]
        for p in products:
            p.update(ingredient_id=p["sku"].split("_")[1], state="ready")
        rows = calculate_baskets([
            {"ingredient_id": "MILK", "state": "ready", "quantity": 1000, "unit": "ml"},
            {"ingredient_id": "EGGS", "state": "ready", "quantity": 10, "unit": "pcs"},
        ], products, context["storefront_ids"])
        self.assertEqual([(r["storefront_id"], r["total_rub"], r["complete"]) for r in rows],
                         [("B_01", 240, True), ("A_01", 300, True), ("C_01", 80, False)])


class MealTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = catalog_context(FIXTURE)
        self.prompt = SCENARIOS["revision"][0]

    async def test_recipe_uses_only_selected_basket_and_correct_poultry(self):
        ctx = catalog_context(FIXTURE.with_name("retail_msk_center.json"))
        original_model = ctx["model"]

        async def confused_model(messages, tools):
            reply = await original_model(messages, tools)
            for call in reply.get("tool_calls", []):
                function = call["function"]
                if function["name"] == "evaluate_menu":
                    args = json.loads(function["arguments"])
                    lunch = args["recipes"][1]
                    lunch["dish"] = "Турецкая грудка с гречкой"
                    lunch["steps"] = ["Сварите гречку.", "Подайте к курице.", "Добавьте каперсы."]
                    function["arguments"] = json.dumps(args, ensure_ascii=False)
            return reply

        ctx["model"] = confused_model
        result = await run(self.prompt, ctx)
        self.assertEqual(result["status"], "ok", result["text"])
        menu = result["structured"]
        lunch = menu["recipes"][1]
        text = (lunch["dish"] + " " + " ".join(lunch["steps"])).lower()
        self.assertIn("индейк", text)
        for word in ("турецк", "куриц", "каперс"):
            self.assertNotIn(word, text)
        bought = {tuple(line["ingredient_key"]): line["name"] for line in menu["selected"]["items"]}
        for recipe in menu["recipes"]:
            for item in recipe["ingredients"]:
                self.assertEqual(item["name"], bought[item["ingredient_id"], item["state"], item["unit"]])

    async def test_m2_scale_two_servings_to_one(self):
        model = self.context["model"]

        async def two_serving_model(messages, tools):
            message = await model(messages, tools)
            for call in message.get("tool_calls", []):
                function = call["function"]
                if function["name"] != "evaluate_menu":
                    continue
                arguments = json.loads(function["arguments"])
                for recipe in arguments["recipes"]:
                    recipe["servings"] *= 2
                    for item in recipe["ingredients"]:
                        item["quantity"] *= 2
                function["arguments"] = json.dumps(arguments)
            return message

        expected = await run(self.prompt, self.context)
        actual = await run(self.prompt, {**self.context, "model": two_serving_model})
        self.assertEqual(actual["structured"]["recipes"], expected["structured"]["recipes"])
        self.assertEqual(actual["structured"]["nutrition"], expected["structured"]["nutrition"])

    async def test_searched_sku_can_identify_its_ingredient_in_a_recipe(self):
        model = self.context["model"]

        async def sku_model(messages, tools):
            message = await model(messages, tools)
            for call in message.get("tool_calls", []):
                function = call["function"]
                if function["name"] == "evaluate_menu":
                    arguments = json.loads(function["arguments"])
                    arguments["recipes"][0]["ingredients"][0]["ingredient_id"] = "A_OATS"
                    function["arguments"] = json.dumps(arguments)
            return message

        result = await run(self.prompt, {**self.context, "model": sku_model})
        self.assertEqual(result["status"], "ok")
        oatmeal = result["structured"]["recipes"][0]["ingredients"][0]
        self.assertEqual(oatmeal["ingredient_id"], "oats")

    async def test_m3_exclusion_checked_against_product_tags(self):
        for product in self.context["products"]:
            if product.get("ingredient_id") == "chicken_breast":
                product["tags"].append("fish")
        result = await run(self.prompt, self.context)
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("recipes", result["structured"])
        self.assertIn("нарушает ограничение", result["text"])

    async def test_m4_change_breakfast_and_recalculate(self):
        result = await run(self.prompt, self.context)
        before = result["structured"]
        self.assertEqual(result["status"], "ok")
        result = await run("Убери овсянку", {**self.context, "previous": before})
        after = result["structured"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(before["recipes"][1:], after["recipes"][1:])
        self.assertNotEqual(before["recipes"][0], after["recipes"][0])
        self.assertNotEqual(before["nutrition"], after["nutrition"])
        self.assertEqual((before["cheapest"]["total_rub"], after["cheapest"]["total_rub"]), (894, 819))
        self.assertEqual(len(after["cheapest"]["items"]), 7)
        self.assertNotIn("oats", str(after["recipes"]))

    async def test_edit_can_send_only_breakfast_without_searching_retained_ingredients(self):
        first = (await run(self.prompt, self.context))["structured"]
        mock = self.context["model"]

        async def edit_model(messages, tools):
            self.assertNotIn("set_request", {tool["function"]["name"] for tool in tools})
            request = json.loads(messages[1]["content"])
            locked = request["fixed_profile"]
            self.assertEqual(locked["targets"], first["profile"]["targets"])
            self.assertEqual(locked["budget"], first["profile"]["budget"])
            self.assertEqual(locked["replace_meal"], "breakfast")
            self.assertIn("oats", locked["excluded"])
            message = await mock(messages, tools)
            for call in message.get("tool_calls", []):
                function = call["function"]
                if function["name"] == "search_products":
                    function["arguments"] = json.dumps({"queries": ["творог", "неизвестный товар"]})
                elif function["name"] == "evaluate_menu":
                    args = json.loads(function["arguments"])
                    args["recipes"] = [args["recipes"][0]]
                    function["arguments"] = json.dumps(args)
            return message

        result = await run("Убери овсянку", {
            **self.context, "previous": first, "model": edit_model,
        })
        after = result["structured"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(after["recipes"][1:], first["recipes"][1:])
        self.assertEqual(after["recipes"][0]["ingredients"][0]["ingredient_id"], "rice")
        self.assertEqual(after["cheapest"]["total_rub"], 819)
        checked = [event["status"] for event in after["tool_log"] if event["tool"] == "evaluate_menu"]
        self.assertEqual(checked, ["ok"])

    async def test_search_understands_russian_state_and_still_filters_current_offers(self):
        async def search_model(messages, tools):
            if messages[-1]["role"] == "user":
                return _call(0, "search_products", {"queries": ["рис (сухой)", "варёный рис"]})
            if json.loads(messages[-1]["content"]).get("question"):
                return {"role": "assistant"}
            search = json.loads(messages[-1]["content"])
            self.assertEqual([row["ingredient_id"] for row in search["рис (сухой)"]], ["rice", "rice"])
            self.assertTrue(all(row["store"] in {"A_01", "C_01"} for row in search["рис (сухой)"]))
            self.assertEqual(search["варёный рис"], [])
            return _call(1, "ask_user", {"question": "Укажите бюджет."})

        for product in self.context["products"]:
            if product.get("ingredient_id") == "rice" and product["storefront_id"] == "B_01":
                product["available"] = False
        result = await run("Хочу рис", {**self.context, "model": search_model})
        self.assertEqual(result["status"], "need_clarification")

    async def test_m5_reference_when_label_missing(self):
        result = await run(self.prompt, self.context)
        self.assertIn("Справочная оценка", result["text"])
        self.assertIn("chicken_breast/raw", result["structured"]["nutrition"]["references"])
        self.assertTrue(result["structured"]["nutrition"]["complete"])

    async def test_m6_purchase_over_budget(self):
        result = await run(SCENARIOS["budget"][0], self.context)
        self.assertEqual(result["status"], "partial")
        self.assertIn("319.00", result["text"])
        self.assertFalse(result["structured"]["selected"]["budget_ok"])

    async def test_m7_oats_missing_triggers_replacement(self):
        self.context["products"] = [p for p in self.context["products"] if p.get("ingredient_id") != "oats"]
        result = await run(self.prompt, self.context)
        self.assertEqual(result["status"], "ok")
        self.assertIn("В каталоге нет овсянки", result["text"])
        self.assertIn("Рис ", result["structured"]["recipes"][0]["dish"])

    async def test_portion_adjustment_meets_protein_without_another_model_call(self):
        result = await run("Белка не менее 190 г, до 1200 ₽, без рыбы", self.context)
        data = result["structured"]
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(data["nutrition"]["totals"]["protein"], 190)
        self.assertEqual([x["tool"] for x in data["tool_log"]].count("evaluate_menu"), 1)
        self.assertIn("Граммовки пересчитаны", data["revision"])
        self.assertLessEqual(data["selected"]["total_rub"], 1200)

    async def test_no_cross_store_basket_or_cross_zone_search(self):
        stores = {"A_01": "TEST_ZONE", "B_01": "TEST_ZONE", "C_01": "OTHER_ZONE"}
        for product in self.context["products"]:
            product["zone_id"] = stores[product["storefront_id"]]
        self.context["products"] = [p for p in self.context["products"] if
            (p.get("ingredient_id"), p["storefront_id"]) not in {
                ("chicken_breast", "A_01"), ("buckwheat", "B_01"),
            }]
        result = await run(self.prompt, self.context)
        self.assertIsNone(result["structured"]["cheapest"])
        self.assertNotIn("recipes", result["structured"])
        self.assertIn("полную корзину", result["text"])
        self.assertNotIn("C_OATS", result["text"])

    async def test_incompatible_targets_request_clarification(self):
        result = await run("2200 ккал, белок 10, жиры 10, углеводы 10", self.context)
        self.assertEqual(result["status"], "need_clarification")
        self.assertIn("примерно 170 ккал", result["text"])

    async def test_tool_limit(self):
        async def model(messages, tools):
            return _call(len(messages), "search_products", {"queries": ["oats"]})

        result = await run(self.prompt, {**self.context, "model": model})
        self.assertEqual(len(result["structured"]["tool_log"]), MAX_TOOLS)

    async def test_groq_failure_is_friendly(self):
        async def model(messages, tools):
            raise GroqUnavailable()

        result = await run(self.prompt, {**self.context, "model": model})
        self.assertEqual(result["status"], "error")
        self.assertIn("временно недоступна", result["text"])

class WaterPortionTest(unittest.TestCase):
    def test_reported_menu_rescales_water_but_preserves_cooking_time(self):
        from foodai.agents.meal_plan import _adjust_portion
        from foodai.services.meal_catalog import offers_for_context
        from foodai.services.meal_demo_model import _recipe
        from foodai.services.meal_validation import evaluate, validate_profile

        ctx = catalog_context(FIXTURE)
        offers = offers_for_context(ctx)
        profile = validate_profile({"budget": 900, "targets": {
            "kcal": {"value": 2200, "mode": "exact"}, "protein": {"value": 140, "mode": "min"},
        }})
        dishes = [
            ("breakfast", 250, [("oats", "dry", 120), ("banana", "raw", 200), ("sunflower_oil", "ready", 10)]),
            ("lunch", 300, [("chicken_breast", "raw", 300), ("rice", "dry", 150), ("tomato", "raw", 200),
                            ("sunflower_oil", "ready", 15)]),
            ("dinner", 300, [("buckwheat", "dry", 150), ("cottage_cheese", "ready", 200),
                             ("sunflower_oil", "ready", 10)]),
        ]
        recipes = [_recipe(meal, meal, items, [f"Налейте {water} мл воды.", "Варите 15 минут.", "Подайте."], 20)
                   for meal, water, items in dishes]
        menu = evaluate(recipes, profile, offers, ctx["storefront_ids"])
        menu["profile"] = profile
        self.assertEqual(round(menu["nutrition"]["totals"]["kcal"]), 2625)
        result = _adjust_portion(menu, offers, ctx["storefront_ids"])
        self.assertTrue(result["meets_constraints"])
        self.assertEqual(result["selected"]["total_rub"], 894)
        for original, adjusted, (_, water, _) in zip(recipes, result["recipes"], dishes):
            grain = next(i for i, ingredient in enumerate(original["ingredients"]) if ingredient["state"] == "dry")
            ratio = adjusted["ingredients"][grain]["quantity"] / original["ingredients"][grain]["quantity"]
            self.assertEqual(adjusted["steps"][0], f"Налейте {water * ratio:g} мл воды.")
            self.assertEqual(adjusted["steps"][1], "Варите 15 минут.")

class FullDayRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_dinner_retry_requires_whole_day(self):
        from unittest.mock import patch
        from foodai.services.meal_demo_model import _menu
        from foodai.services.meal_llm import Groq

        menu = _menu(True)

        async def reply(client, messages, tools):
            tool = tools[0]["function"]
            if tool["name"] == "search_products":
                return _call(0, "search_products", {"queries": ["рис"]})
            schema = tool["parameters"]["properties"]["recipes"]
            self.assertEqual(schema["minItems"], 3)
            if tool["name"] == "plan_day":
                return _call(0, "plan_day", {"profile": {"budget": 900},
                                             "recipes": [r for r in menu if r["meal"] != "dinner"]})
            self.assertIn("dinner", messages[-1]["content"])
            return _call(1, "evaluate_menu", {"recipes": menu})

        with patch.dict("os.environ", {"GROQ_API_KEY": "fixture"}), patch.object(Groq, "__call__", reply):
            result = await run("До 900 ₽", catalog_context(FIXTURE, live=True))
        self.assertEqual(result["status"], "ok")
        self.assertEqual([r["meal"] for r in result["structured"]["recipes"]], [r["meal"] for r in menu])


class AcceptanceRegressions(unittest.TestCase):
    def test_actual_energy_inconsistent(self):
        row = {"ingredient_id": "rice", "state": "dry", "quantity": 100, "unit": "g",
               "product": {"state": "dry", "nutrition_per": "100_g", "kcal": 300,
                           "protein": 1, "fat": 1, "carbs": 1}}
        result = calculate_nutrition([row])
        self.assertFalse(result["complete"])
        self.assertEqual(result["energy_from_macros"], 17)

    def test_undeclared_device_and_addition(self):
        from collections import defaultdict
        from foodai.services.meal_demo_model import _menu
        from foodai.services.meal_validation import validate_profile, recipe_list
        from foodai.services.meal_catalog import offers_for_context

        profile = validate_profile({"budget": 900, "equipment": ["плита"]})
        catalog = defaultdict(list)
        for row in offers_for_context(catalog_context(FIXTURE)):
            catalog[row["ingredient_id"], row["state"], row["package_unit"]].append(row)
        for step in ["Измельчите в блендере.", "По желанию добавьте мёд."]:
            with self.subTest(step=step):
                recipes = _menu(True)
                recipes[0]["steps"].append(step)
                with self.assertRaises(ValueError):
                    recipe_list(recipes, profile, catalog)

    def test_remove_extra_package_without_scaling_whole_recipe(self):
        from foodai.services.meal_demo_model import _menu
        from foodai.services.meal_validation import validate_profile, evaluate
        from foodai.services.meal_catalog import offers_for_context
        from foodai.agents.meal_plan import _adjust_portion

        ctx = catalog_context(FIXTURE)
        offers = offers_for_context(ctx)
        profile = validate_profile({"budget": 900, "replace_meal": "breakfast"})
        recipes = _menu(False)
        recipes[0]["ingredients"][1]["quantity"] = 375
        menu = evaluate(recipes, profile, offers, ctx["storefront_ids"])
        self.assertFalse(menu["selected"]["budget_ok"])
        menu["profile"] = profile
        updated = _adjust_portion(menu, offers, ctx["storefront_ids"])
        self.assertTrue(updated["meets_constraints"])
        self.assertEqual(updated["recipes"][1:], recipes[1:])
        self.assertEqual(updated["recipes"][0]["ingredients"][1]["quantity"], 200)


class TwoOatMealsTest(unittest.IsolatedAsyncioTestCase):
    async def test_edit_two_meals_and_keep_lunch(self):
        from copy import deepcopy
        from foodai.services.meal_demo_model import _menu

        ctx = catalog_context(FIXTURE)
        before = (await run(SCENARIOS["revision"][0], ctx))["structured"]
        before["recipes"][2] = {**deepcopy(before["recipes"][0]), "meal": "dinner"}

        async def model(messages, tools):
            profile = json.loads(messages[1]["content"])["fixed_profile"]
            self.assertEqual(profile["replace_meals"], ["breakfast", "dinner"])
            dishes = _menu(False)
            return _call(0, "evaluate_menu", {"recipes": [dishes[0], dishes[2]]})

        result = await run("Убери овсянку", {**ctx, "previous": before, "model": model})
        self.assertEqual(result["status"], "ok")
        recipes = result["structured"]["recipes"]
        self.assertEqual(recipes[1], before["recipes"][1])
        self.assertNotIn("oats", str(recipes))

    def test_plain_calories_override_model_minimum(self):
        from foodai.agents.meal_plan import _request_profile
        from foodai.services.meal_validation import _targets
        values = {"targets": {"kcal": {"value": 2200, "mode": "min"}}}
        profile = _request_profile(values, SCENARIOS["revision"][0])
        result = _targets({"complete": True, "totals": {"kcal": 2431.5, "protein": 143}}, profile)
        self.assertFalse(result["kcal"]["ok"])
        self.assertEqual(_request_profile(values, "не менее 2200 ккал")["targets"]["kcal"]["mode"], "min")

    async def test_real_snapshot_two_oat_meals_with_misread_targets(self):
        from copy import deepcopy
        from unittest.mock import patch
        from foodai.services.meal_demo_model import _recipe
        from foodai.services.meal_llm import Groq

        recipes = [
            _recipe("breakfast", "Овсянка с творогом",
                    [("oats", "dry", 100), ("cottage_cheese", "ready", 100), ("tomato", "raw", 100)],
                    ["Сварить овсянку.", "Нарезать томаты.", "Добавить творог."], 10),
            _recipe("lunch", "Индейка с рисом",
                    [("turkey_breast", "raw", 300), ("rice", "dry", 225), ("tomato", "raw", 225)],
                    ["Отварить рис.", "Потушить индейку.", "Добавить нарезанные томаты."], 25),
            _recipe("dinner", "Гречка с овсянкой",
                    [("buckwheat", "dry", 150), ("oats", "dry", 50), ("cottage_cheese", "ready", 50)],
                    ["Отварить гречку.", "Добавить овсянку и доварить.", "Добавить творог."], 30),
        ]
        replacement = deepcopy([recipes[0], recipes[2]])
        for meal in replacement:
            meal["dish"] = "Рис с творогом" if meal["meal"] == "breakfast" else "Гречка с рисом"
            for item in meal["ingredients"]:
                if item["ingredient_id"] == "oats":
                    item["ingredient_id"] = "rice"
            meal["steps"] = ["Отварить крупу.", "Добавить творог.", "Перемешать и подать."]

        async def reply(client, messages, tools):
            names = {t["function"]["name"] for t in tools}
            if len(messages) == 2:
                return _call(0, "search_products", {"queries": ["rice", "buckwheat"]})
            if "plan_day" in names:
                return _call(1, "plan_day", {"profile": {"targets": {"kcal": {"mode": "min", "value": 2200}},
                                                         "budget": 1500}, "recipes": recipes})
            return _call(1, "evaluate_menu", {"recipes": replacement})

        ctx = catalog_context(FIXTURE.with_name("retail_msk_center.json"), live=True)
        with patch.dict("os.environ", {"GROQ_API_KEY": "fixture"}), patch.object(Groq, "__call__", reply):
            first = await run(SCENARIOS["revision"][0], ctx)
            second = await run("Убери овсянку", {**ctx, "previous": first["structured"]})
        for answer in [first, second]:
            self.assertEqual(answer["status"], "ok", answer["text"])
            menu = answer["structured"]
            self.assertEqual(menu["profile"]["targets"]["kcal"]["mode"], "exact")
            self.assertLessEqual(menu["selected"]["total_rub"], 900)
            self.assertGreaterEqual(menu["nutrition"]["totals"]["protein"], 140)
        self.assertEqual(first["structured"]["recipes"][1], second["structured"]["recipes"][1])
        self.assertNotIn("oats", str(second["structured"]["recipes"]))

    async def test_available_turkey_cannot_trigger_missing_product_question(self):
        from unittest.mock import patch
        from foodai.services.meal_llm import Groq
        ctx = catalog_context(FIXTURE.with_name("retail_msk_center.json"), live=True)
        async def reply(client, messages, tools):
            events = [m for m in messages if m["role"] == "tool"]
            if not events:
                return _call(0, "search_products", {"queries": ["turkey_breast/raw/g"]})
            if len(events) == 1:
                found = json.loads(events[-1]["content"])["turkey_breast/raw/g"]
                self.assertEqual(found, ["turkey_breast/raw/g"])
                return _call(1, "ask_user", {"question": "Не найден продукт turkey_breast в каталоге. Есть альтернатива?"})
            self.assertIn("Каталог подтверждает наличие", events[-1]["content"])
            self.assertNotIn("ask_user", [t["function"]["name"] for t in tools])
            raise GroqUnavailable("Конец имитации")
        with patch.dict("os.environ", {"GROQ_API_KEY":"fixture"}), patch.object(Groq, "__call__", reply):
            answer = await run(SCENARIOS["revision"][0], ctx)
        self.assertEqual(answer["structured"]["tool_log"][-1], {"tool":"ask_user","status":"error"})


def test_recipe_accepts_serving_instruction_and_keeps_user_constraints():
    from foodai.agents.meal_plan import _request_profile
    from foodai.services.recipe_text import unexpected_word

    text = "2000 ккал, белка не менее 80г Жиров не более 60г, 1000р в день, без свинины"
    profile = _request_profile({}, text)
    assert profile["budget"] == 1000
    assert profile["targets"]["protein"] == {"mode": "min", "value": 80}
    assert profile["targets"]["fat"] == {"mode": "max", "value": 60}
    assert "pork" in profile["excluded"]
    ingredients = [{"ingredient_id": "rice"}]
    assert unexpected_word("Рис", ["Подавать горячим."], ingredients) is None
    assert unexpected_word("Рис", ["Подавать с курицей."], ingredients) == "курицей"


def test_recipe_allows_cookware_but_rejects_an_unavailable_appliance():
    from collections import defaultdict
    from foodai.services.meal_catalog import offers_for_context
    from foodai.services.meal_demo_model import _menu
    from foodai.services.meal_validation import recipe_list, validate_profile
    import pytest

    catalog = defaultdict(list)
    for row in offers_for_context(catalog_context(FIXTURE)):
        catalog[row["ingredient_id"], row["state"], row["package_unit"]].append(row)
    recipes = _menu(True)
    profile = validate_profile({"budget": 900, "equipment": ["плита"]})
    recipes[0]["equipment"] = ["stove", "pot", "knife"]
    checked = recipe_list(recipes, profile, catalog)
    assert checked[0]["equipment"] == ["плита", "кастрюля", "нож"]
    recipes[0]["equipment"].append("air fryer")
    with pytest.raises(ValueError, match="аэрогриль. Доступно: плита"):
        recipe_list(recipes, profile, catalog)

    recipes[0]["equipment"] = ["multicooker"]
    recipes[0]["steps"][0] = "Сварите овсяные хлопья в воде в мультиварке."
    profile["equipment"] = ["плита", "духовка", "микроволновка", "мультиварка"]
    checked = recipe_list(recipes, profile, catalog)
    assert checked[0]["equipment"] == ["мультиварка"]
    assert checked[0]["steps"][0] == recipes[0]["steps"][0]
    profile["equipment"].remove("мультиварка")
    with pytest.raises(ValueError, match="отсутствующая техника: мультиварка"):
        recipe_list(recipes, profile, catalog)


def test_recipe_accepts_search_key_without_repeating_state_and_unit():
    from collections import defaultdict
    from foodai.services.meal_catalog import offers_for_context
    from foodai.services.meal_demo_model import _menu
    from foodai.services.meal_validation import recipe_list, validate_profile
    import pytest

    catalog = defaultdict(list)
    for row in offers_for_context(catalog_context(FIXTURE)):
        catalog[row["ingredient_id"], row["state"], row["package_unit"]].append(row)
    recipes = _menu(True)
    chicken = next(item for item in recipes[1]["ingredients"] if item["ingredient_id"] == "chicken_breast")
    profile = validate_profile({"budget": 1000})
    chicken["ingredient_id"] = "chicken_breast/raw/g"
    checked = recipe_list(recipes, profile, catalog)
    assert any(item["ingredient_id"] == "chicken_breast" for item in checked[1]["ingredients"])
    chicken["unit"] = "ml"
    with pytest.raises(ValueError, match="другие состояние или единица"):
        recipe_list(recipes, profile, catalog)
    chicken["unit"] = "g"
    del catalog["chicken_breast", "raw", "g"]
    with pytest.raises(ValueError, match=r"нет ингредиента chicken_breast/raw/g\."):
        recipe_list(recipes, profile, catalog)


def test_cooking_water_stays_out_of_the_basket_and_joined_exclusions_are_kept():
    from collections import defaultdict
    from foodai.agents.meal_plan import _request_profile
    from foodai.services.meal_catalog import offers_for_context
    from foodai.services.meal_demo_model import _menu
    from foodai.services.meal_validation import recipe_list, validate_profile
    from foodai.services.recipe_text import unexpected_word
    import pytest

    catalog = defaultdict(list)
    for row in offers_for_context(catalog_context(FIXTURE)):
        catalog[row["ingredient_id"], row["state"], row["package_unit"]].append(row)
    recipes = _menu(True)
    water = {"ingredient_id": "water", "state": "raw", "unit": "ml", "quantity": 200}
    recipes[0]["ingredients"].append(water)
    recipes[0]["steps"][0] = "Сварите овсяные хлопья в 200 мл воды."
    checked = recipe_list(recipes, validate_profile({"budget": 2000}), catalog)
    assert checked[0]["steps"][0] == recipes[0]["steps"][0]
    assert all(item["ingredient_id"] != "water" for item in checked[0]["ingredients"])

    text = "2000ккал, белки не менее 80г жиры не более 60, без свинины И бананов"
    profile = _request_profile({"budget": 2000}, text)
    assert set(profile["excluded"]) == {"pork", "banana"}
    assert profile["targets"]["fat"] == {"mode": "max", "value": 60}
    with pytest.raises(ValueError, match="banana нарушает ограничение"):
        recipe_list(recipes, profile, catalog)
    assert unexpected_word("Бананово-творожная каша", [], checked[0]["ingredients"]) is None
