import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from recipe_bot.models import Product
from recipe_bot.services.catalog import Catalog
from recipe_bot.services.delivery_addresses import load_delivery_addresses
from recipe_bot.storage import PantryStorage
from recipe_bot.telegram_bot import cooking_router


ZONES = Path(__file__).resolve().parents[3] / "parsers/yandex_lavka/data/yandex_lavka_ten_zones/zones.csv"


class AddressSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_price_question_uses_zone_catalog_without_recipe_model(self):
        catalog = Catalog([
            Product("milk-a", "Яндекс Лавка", "lavka:regular:A", "msk_center",
                    "Молоко питьевое 1 л", 1000, "ml", 90),
            Product("milk-b", "Яндекс Лавка", "lavka:regular:B", "msk_01",
                    "Молоко питьевое 1 л", 1000, "ml", 1),
        ], address={"kind": "multi_snapshot"})
        points = load_delivery_addresses(ZONES, catalog.zone_ids)
        message = SimpleNamespace(from_user=SimpleNamespace(id=12), text="/start", answer=AsyncMock())
        with PantryStorage(":memory:") as storage:
            router = cooking_router(catalog, storage, {}, points)
            handlers = {h.callback.__name__: h.callback for h in router.message.handlers}
            await handlers["menu"](message)
            message.text = points[0].address
            await handlers["handle"](message)
            await handlers["cook"](message)
            message.text = "сколько стоит молоко"
            with patch("recipe_bot.telegram_bot.run", new_callable=AsyncMock) as agent:
                await handlers["handle"](message)
                agent.assert_not_awaited()
            answer = message.answer.call_args.args[0]
            self.assertIn("90 ₽", answer)
            self.assertNotIn("1 ₽", answer)

    async def test_address_menu_filters_the_catalog_and_rejects_unknown_addresses(self):
        catalog = Catalog([
            Product("A", "Лавка", "store-A", "msk_center", "Молоко", 1000, "ml", 100),
            Product("B", "Лавка", "store-B", "msk_01", "Молоко", 1000, "ml", 110),
        ], address={"kind": "lavka_snapshot"})
        points = load_delivery_addresses(ZONES, catalog.zone_ids)
        self.assertEqual(2, len(points))
        self.assertEqual("8711aa7aaffffff", points[0].h3_index)
        user = SimpleNamespace(id=11)
        message = SimpleNamespace(from_user=user, text="/start", answer=AsyncMock())
        with PantryStorage(":memory:") as storage:
            router = cooking_router(catalog, storage, {}, points)
            handlers = {h.callback.__name__: h.callback for h in router.message.handlers}
            await handlers["menu"](message)
            self.assertIn("Выбери адрес", message.answer.call_args.args[0])
            message.text = "Москва, неизвестная улица, 999"
            await handlers["handle"](message)
            self.assertIn("нет проверенной выгрузки", message.answer.call_args.args[0])
            message.text = points[0].address.removeprefix("Москва, ")
            await handlers["handle"](message)
            self.assertIn(points[0].h3_index, message.answer.call_args.args[0])
            await handlers["cook"](message)
            message.text = "Дома есть яйца"
            with patch("recipe_bot.telegram_bot.run", new_callable=AsyncMock) as agent:
                agent.return_value = {"text": "Рецепт"}
                await handlers["handle"](message)
            context = agent.await_args.args[1]
            self.assertEqual(["msk_center"], context["zone_ids"])
            self.assertEqual(["store-A"], context["resolved_storefronts"])
            self.assertNotIn(points[0].address, context.values())
