from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock

from recipe_bot.agents.cook import CookAgent, run
from recipe_bot.models import Ingredient, PantryItem, Product
from recipe_bot.services.catalog import Catalog
from recipe_bot.services.pantry import merge_pantry, parse_cook_request
from recipe_bot.services.pricing import calculate_deficits
from recipe_bot.services.llm import recipe_from_payload


ROOT = Path(__file__).resolve().parents[1]


class DeficitTests(unittest.TestCase):
    def test_plain_cooking_water_does_not_require_a_purchase(self):
        result = calculate_deficits([Ingredient('рис', 150, 'g'), Ingredient('вода', 300, 'ml')],
                                    [PantryItem('рис', 150, 'g')])
        self.assertEqual([], result['deficits'])
        self.assertTrue(any(item['ingredient'] == 'вода' for item in result['required']))

    def test_potato_and_sausage_phrase_replaces_old_pantry(self):
        parsed = parse_cook_request(
            "хочу пюре с сосикой на 5 человек. есть картошка 7 шт и 3 сосиски"
        )
        self.assertTrue(parsed.replace_pantry)
        self.assertEqual(5, parsed.portions)
        self.assertEqual({("картофель", 7, "pcs"), ("сосиска", 3, "pcs")},
                         {(item.ingredient, item.quantity, item.unit) for item in parsed.pantry})

    def test_piece_counts_are_estimated_before_subtracting_weight(self):
        result = calculate_deficits(
            [Ingredient("картофель", 1000, "g"), Ingredient("сосиска", 250, "g")],
            [PantryItem("картофель", 7, "pcs"), PantryItem("сосиска", 3, "pcs")],
        )
        self.assertEqual([{"ingredient": "сосиска", "quantity": 100, "unit": "g"}],
                         result["deficits"])
        self.assertEqual({"картофель", "сосиска"},
                         {item["ingredient"] for item in result["estimated_conversions"]})

    def test_recipe_piece_count_uses_approximate_grams(self):
        recipe = recipe_from_payload({
            "name": "Пюре с сосисками", "time_minutes": 30, "equipment": ["плита"],
            "ingredients": [{"ingredient": "сосиски", "quantity": 5, "unit": "pcs"}],
            "steps": ["Отварить", "Размять", "Подать"],
        }, 5, 40, False)
        self.assertEqual((Ingredient("сосиска", 250, "g"),), recipe.ingredients)
        self.assertEqual("groq_estimated_pieces", recipe.source)

    def test_half_jar_is_not_two_milliliters_or_old_stock(self):
        parsed = parse_cook_request("Дома пол банки молока для 2 человек")
        self.assertEqual(2, parsed.portions)
        self.assertEqual((PantryItem("молоко", None, "ml"),), parsed.pantry)
        merged = merge_pantry(
            (PantryItem("молоко", 2, "ml"),), parsed.pantry,
            parsed.replacement, parsed.ambiguous_quantities,
        )
        self.assertEqual((PantryItem("молоко", None, "ml"),), merged)

    def test_decimal_comma_is_preserved_in_stock_quantity(self):
        parsed = parse_cook_request("Дома 0,5 л молока на 2 порции")
        self.assertEqual((PantryItem("молоко", 500, "ml"),), parsed.pantry)

    def test_decimal_point_is_preserved_in_stock_quantity(self):
        parsed = parse_cook_request("Дома 0.5 л молока на 2 порции")
        self.assertEqual((PantryItem("молоко", 500, "ml"),), parsed.pantry)

    def test_chicken_eggs_are_not_chicken_meat(self):
        parsed = parse_cook_request("Дома 2 куриных яйца")
        self.assertEqual((PantryItem("яйцо", 2, "pcs"),), parsed.pantry)

    def test_people_count_does_not_become_liters(self):
        parsed = parse_cook_request("Пол банки молока для 2 людей")
        self.assertEqual((PantryItem("молоко", None, "ml"),), parsed.pantry)

    def test_requested_ingredient_and_portions_are_not_pantry_stock(self):
        parsed = parse_cook_request(
            "Дома 3 яйца. Приготовь омлет только из яиц и молока на 2 порции, до 20 минут."
        )
        self.assertEqual((PantryItem("яйцо", 3, "pcs"),), parsed.pantry)
        self.assertEqual(2, parsed.portions)

    def test_c1_surplus_rice_is_not_purchased(self):
        result = calculate_deficits(
            [Ingredient("рис", 200, "g")], [PantryItem("рис", 300, "g")]
        )
        self.assertEqual([], result["deficits"])
        self.assertEqual(100, result["leftovers"][0]["quantity"])

    def test_c2_missing_rice_is_250_grams(self):
        result = calculate_deficits(
            [Ingredient("рис", 450, "g")], [PantryItem("рис", 200, "g")]
        )
        self.assertEqual(250, result["deficits"][0]["quantity"])

    def test_c3_one_egg_remains(self):
        result = calculate_deficits(
            [Ingredient("яйцо", 2, "pcs")], [PantryItem("яйца", 3, "pcs")]
        )
        self.assertEqual([], result["deficits"])
        self.assertEqual(1, result["leftovers"][0]["quantity"])


class CookAgentAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.rich_catalog = Catalog.from_file(ROOT / "fixtures" / "cook_catalog.json")
        self.agent = CookAgent(self.rich_catalog)

    async def test_nothing_to_buy_costs_zero(self):
        result = await self.agent.run(
            "Дома 300 г риса, 3 яйца и 200 г моркови. На 2 порции, до 25 минут, без духовки.",
            {"address": "TEST_ZONE", "user_id": "c1"},
        )
        self.assertEqual("ok", result["status"])
        self.assertEqual([], result["structured"]["deficits"]["deficits"])
        self.assertIn("Покупать ничего не нужно. Итого 0 ₽.", result["text"])

    async def test_fried_rice_portions_are_calculated_before_deducting_pantry(self):
        generator = Mock()
        agent = CookAgent(self.rich_catalog, recipe_generator=generator)
        result = await agent.run(
            "Хочу салат жареный рис с яйцом и морковью на 4 порции. Дома: 150г риса, 4 яйца и 1 морковка",
            {"address": "TEST_ZONE", "pantry": [{"ingredient": "картофель", "quantity": 1000, "unit": "g"}]},
        )
        structured = result["structured"]
        self.assertEqual(4, structured["recipe"]["portions"])
        self.assertEqual({"рис": 400, "яйцо": 4, "морковь": 300},
                         {item["ingredient"]: item["quantity"] for item in structured["recipe"]["ingredients"]})
        self.assertEqual({"рис": 250, "морковь": 225},
                         {item["ingredient"]: item["quantity"] for item in structured["deficits"]["deficits"]})
        self.assertEqual({"рис": 150, "яйцо": 4, "морковь": 1},
                         {item["ingredient"]: item["quantity"] for item in structured["pantry"]})
        self.assertFalse(structured["clarifications"])
        generator.generate.assert_not_called()

    async def test_c4_c5_recipe_respects_no_oven_and_twenty_minutes(self):
        result = await self.agent.run(
            "Дома 3 яйца. На 2 порции, только 20 минут, без духовки.",
            {"address": "TEST_ZONE", "user_id": "c45"},
        )
        recipe = result["structured"]["recipe"]
        self.assertLessEqual(recipe["time_minutes"], 20)
        self.assertNotIn("духовка", recipe["equipment"])
        self.assertFalse(any("запек" in step.casefold() for step in recipe["steps"]))
        self.assertIsNotNone(result["structured"]["comparison"]["winner"])

    async def test_unknown_pantry_quantity_is_not_treated_as_infinite(self):
        result = await self.agent.run(
            "Дома 200 г риса, 3 яйца и морковь. На 2 порции, до 25 минут.",
            {"address": "TEST_ZONE", "user_id": "unknown"},
        )
        self.assertEqual("partial", result["status"])
        self.assertIn("морковь", result["structured"]["deficits"]["unknown_quantities"])
        self.assertTrue(result["structured"]["clarifications"])

    async def test_standalone_kg_means_one_kilo_but_explicit_weight_takes_priority(self):
        context = {"address": "TEST_ZONE", "user_id": "default-kg"}
        first = await self.agent.run(
            "Хочу пюре с сосисками на 5 человек. Дома есть картошка кг, пол кг моркови и 3 сосиски.",
            context,
        )
        self.assertIn("картофель (1 кг по умолчанию)", first["text"])
        self.assertIn("морковь (500 г)", first["text"])
        self.assertNotIn("картофель", {item["ingredient"] for item in first["structured"]["deficits"]["deficits"]})
        second = await self.agent.run("Осталось 800 г картошки", context)
        self.assertIn("картофель (800 г)", second["text"])
        self.assertIn({"ingredient": "картофель", "quantity": 200, "unit": "g"},
                      second["structured"]["deficits"]["deficits"])

    async def test_half_jar_corrects_previous_milk_amount_and_asks_for_volume(self):
        result = await self.agent.run(
            "Дома пол банки молока для 2 человек",
            {"address": "TEST_ZONE", "user_id": "half-jar",
             "pantry": [{"ingredient": "молоко", "quantity": 2, "unit": "ml"}]},
        )
        milk = next(item for item in result["structured"]["pantry"]
                    if item["ingredient"] == "молоко")
        self.assertIsNone(milk["quantity"])
        self.assertEqual("partial", result["status"])
        self.assertIn("размер банки неизвестен", result["text"])
        self.assertNotIn("2 мл", result["text"])

    async def test_olivier_separates_sausage_and_peas_and_prices_complete_basket(self):
        names = [
            ("картофель", "Картофель мытый", "g"),
            ("морковь", "Морковь мытая", "g"),
            ("яйцо", "Яйца куриные", "pcs"),
            ("колбаса", "Колбаса вареная", "g"),
            ("горошек", "Горошек зеленый консервированный", "g"),
            ("огурцы", "Огурцы маринованные", "g"),
            ("майонез", "Майонез Провансаль", "g"),
            ("лук", "Лук репчатый", "g"),
            ("соль", "Соль пищевая", "g"),
        ]
        products = [Product(key, "Яндекс Лавка", "lavka:regular:A", "msk_center",
                            title, 10 if unit == "pcs" else 500, unit, 100)
                    for key, title, unit in names]
        catalog = Catalog(products, address={"kind": "multi_snapshot"})
        result = await CookAgent(catalog).run(
            "Хочу оливье на 5 человек. Дома есть колбаса банка с горохом",
            {"user_id": "olivier", "address": "msk_center", "zone_ids": ["msk_center"],
             "resolved_storefronts": ["lavka:regular:A"],
             "pantry": [{"ingredient": "молоко", "quantity": 2, "unit": "ml"}]},
        )
        structured = result["structured"]
        self.assertEqual("Салат Оливье", structured["recipe"]["name"])
        self.assertEqual({"колбаса", "горошек"},
                         {item["ingredient"] for item in structured["pantry"]})
        self.assertNotIn("колбаса с горохом", result["text"])
        self.assertEqual(1, len(structured["comparison"]["complete"]))
        self.assertTrue(structured["nutrition"]["unknown_ingredients"])
        self.assertIn("✓ Самая дешёвая полная корзина", result["text"])
        self.assertNotIn("✕ Нет:", result["text"])
        self.assertNotIn("Как приготовить:", result["text"])

    async def test_puree_with_sausages_counts_pieces_and_finds_prices(self):
        products = [
            Product("milk", "Яндекс Лавка", "lavka:regular:A", "msk_center",
                    "Молоко питьевое", 1000, "ml", 90),
            Product("butter", "Яндекс Лавка", "lavka:regular:A", "msk_center",
                    "Масло сливочное", 180, "g", 190),
            Product("sausages", "Яндекс Лавка", "lavka:regular:A", "msk_center",
                    "Сосиски сливочные", 400, "g", 180),
        ]
        catalog = Catalog(products, address={"kind": "multi_snapshot"})
        result = await CookAgent(catalog).run(
            "хочу пюре с сосикой на 5 человек. есть картошка 7 шт и 3 сосиски",
            {"user_id": "puree", "address": "msk_center", "zone_ids": ["msk_center"],
             "resolved_storefronts": ["lavka:regular:A"],
             "pantry": [{"ingredient": "молоко", "quantity": 2, "unit": "ml"}]},
        )
        structured = result["structured"]
        self.assertEqual("Картофельное пюре с сосисками", structured["recipe"]["name"])
        self.assertEqual({"картофель", "сосиска"},
                         {item["ingredient"] for item in structured["pantry"]})
        self.assertEqual({"молоко", "сливочное масло", "сосиска"},
                         {item["ingredient"] for item in structured["deficits"]["deficits"]})
        self.assertEqual(1, len(structured["comparison"]["complete"]))
        self.assertIn("Вес поштучных продуктов оценён", result["text"])

    async def test_c6_no_complete_store_means_no_false_winner(self):
        sparse_agent = CookAgent(
            Catalog.from_file(ROOT / "fixtures" / "test_catalog.json")
        )
        result = await sparse_agent.run(
            "Дома 200 г гречки. На 2 порции, до 25 минут, без духовки.",
            {"address": "TEST_ZONE", "user_id": "c6"},
        )
        self.assertEqual("partial", result["status"])
        self.assertIsNone(result["structured"]["comparison"]["winner"])
        self.assertIn("самый дешёвый сервис не определён", result["text"])

    async def test_c7_four_portions_recalculate_recipe_and_deficit(self):
        context = {"address": "TEST_ZONE", "user_id": "c7"}
        first = await self.agent.run(
            "Дома 300 г риса, 3 яйца и 200 г моркови. На 2 порции, до 25 минут, без духовки.",
            context,
        )
        second = await self.agent.run("Теперь на 4 порции", context)
        first_rice = next(
            item for item in first["structured"]["recipe"]["ingredients"] if item["ingredient"] == "рис"
        )
        second_rice = next(
            item for item in second["structured"]["recipe"]["ingredients"] if item["ingredient"] == "рис"
        )
        self.assertEqual(first_rice["quantity"] * 2, second_rice["quantity"])
        self.assertEqual(4, second["structured"]["recipe"]["portions"])
        self.assertLessEqual(len(second["structured"]["tool_log"]), 8)

    async def test_replacement_removes_old_stock_and_requests_new_quantity(self):
        context = {"address": "TEST_ZONE", "user_id": "replacement"}
        await self.agent.run(
            "Дома 300 г риса, 3 яйца и 200 г моркови. На 2 порции, до 25 минут.",
            context,
        )
        result = await self.agent.run("А если вместо риса гречка?", context)
        pantry = {item["ingredient"]: item for item in result["structured"]["pantry"]}
        self.assertNotIn("рис", pantry)
        self.assertIsNone(pantry["гречка"]["quantity"])
        self.assertTrue(any("гречка" in value for value in result["structured"]["clarifications"]))


class _ScriptedToolClient:
    def __init__(self) -> None:
        recipe = {
            "name": "Омлет с молоком",
            "reason": "Быстро и подходит под ограничения.",
            "portions": 2,
            "time_minutes": 15,
            "equipment": ["плита"],
            "ingredients": [
                {"ingredient": "яйцо", "quantity": 2, "unit": "pcs"},
                {"ingredient": "молоко", "quantity": 100, "unit": "ml"},
            ],
            "steps": [
                "Взбить яйца с молоком.",
                "Вылить смесь на сковороду.",
                "Готовить под крышкой до схватывания.",
            ],
        }
        self.responses = [
            _tool_call("1", "get_user_pantry", {}),
            _tool_call("2", "resolve_address", {}),
            _tool_call("3", "calculate_deficits", {"recipe": recipe}),
            _tool_call("4", "search_products", {"queries": ["молоко"]}),
            _tool_call(
                "5",
                "calculate_basket",
                {
                    "selected_skus": [
                        {"ingredient": "молоко", "sku": "A_MILK"},
                        {"ingredient": "молоко", "sku": "B_MILK"},
                        {"ingredient": "молоко", "sku": "C_MILK"},
                    ]
                },
            ),
            _tool_call("6", "calculate_nutrition", {}),
            _tool_call("7", "compare_stores", {}),
            {"role": "assistant", "content": "Проверки завершены."},
        ]
        self.calls = 0
        self.tool_results_seen = 0

    def complete(self, messages, tools):
        self.tool_results_seen = max(
            self.tool_results_seen,
            sum(message.get("role") == "tool" for message in messages),
        )
        response = self.responses[self.calls]
        self.calls += 1
        return response


def _tool_call(identifier, name, arguments):
    import json

    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": identifier,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }
        ],
    }


class ToolCallingAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_llm_selects_tools_reads_results_and_chooses_skus(self):
        client = _ScriptedToolClient()
        result = await run(
            "Дома 3 яйца. На 2 порции, до 20 минут, без духовки.",
            {
                "catalog_path": ROOT / "fixtures" / "test_catalog.json",
                "address": "TEST_ZONE",
                "user_id": "tool-loop",
                "tool_calling_client": client,
            },
        )
        log = result["structured"]["tool_log"]
        self.assertEqual("ok", result["status"])
        self.assertGreaterEqual(len(log), 2)
        self.assertTrue(all(item["selected_by"] == "llm" for item in log))
        self.assertGreaterEqual(client.tool_results_seen, 2)
        self.assertEqual("C_01", result["structured"]["comparison"]["winner"]["storefront_id"])
        self.assertEqual(7, len(log))


if __name__ == "__main__":
    unittest.main()
