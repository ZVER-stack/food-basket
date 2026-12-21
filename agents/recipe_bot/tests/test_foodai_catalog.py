from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from recipe_bot.models import Ingredient, Product
from recipe_bot.services.address import resolve_address
from recipe_bot.services.catalog import Catalog
from recipe_bot.services.pricing import calculate_baskets, compare_stores


ROOT = Path(__file__).resolve().parents[1]


class CatalogContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = Catalog.from_file(ROOT / "fixtures" / "test_catalog.json")
        self.address = resolve_address(self.catalog, address="TEST_ZONE")

    def test_sugar_query_rejects_products_without_sugar_and_flavoured_sugar(self):
        rows = [Product(str(i), 'Самокат', 'samokat:address:msk_center', 'msk_center', name,
                        500, 'g', 50, True, category='Бакалея') for i, name in enumerate([
            'Сахар белый песок', 'Йогурт без сахара', 'Сушки без добавления сахара',
            'Ванильный сахар Dr.Bakers', 'Сахарная пудра'])]
        catalog = Catalog(rows, address={'kind': 'multi_snapshot'})
        assert [p.name for p in catalog.search_products('сахар')] == ['Сахар белый песок']

    def test_flour_does_not_match_bread_made_from_flour(self):
        rows = [Product(str(i), 'Ozon Fresh', 'ozon_fresh:address:msk_center', 'msk_center', name,
                        500, 'g', 50, True, category='Продукты') for i, name in enumerate([
            'Мука пшеничная хлебопекарная', 'Мини-Лаваши из пшеничной муки'])]
        catalog = Catalog(rows, address={'kind': 'multi_snapshot'})
        assert [p.name for p in catalog.search_products('мука пшеничная')] == ['Мука пшеничная хлебопекарная']

    def test_fixture_address_resolves_only_declared_storefronts(self):
        self.assertEqual("ok", self.address.status)
        self.assertEqual(("A_01", "B_01", "C_01"), self.address.storefront_ids)
        self.assertEqual(("TEST_ZONE",), self.address.zone_ids)

    def test_arbitrary_address_is_not_mapped_to_nearest_store(self):
        result = resolve_address(self.catalog, address="Москва, неизвестный адрес")
        self.assertEqual("need_clarification", result.status)
        self.assertEqual((), result.storefront_ids)

    def test_verified_mapping_does_not_echo_private_address(self):
        result = resolve_address(
            self.catalog,
            address="Москва, Тверская улица, 1",
            resolved_storefronts=["A_01"],
            zone_ids=["TEST_ZONE"],
        )
        self.assertEqual("ok", result.status)
        self.assertIsNone(result.label)

    def test_control_basket_matches_attached_fixture(self):
        candidates = {
            "молоко": self.catalog.search_products(
                "молоко",
                storefront_ids=self.address.storefront_ids,
                zone_ids=self.address.zone_ids,
            ),
            "яйцо": self.catalog.search_products(
                "яйцо",
                storefront_ids=self.address.storefront_ids,
                zone_ids=self.address.zone_ids,
            ),
        }
        deficits = [
            Ingredient("молоко", 1000, "ml").to_dict(),
            Ingredient("яйцо", 10, "pcs").to_dict(),
        ]
        baskets = calculate_baskets(deficits, candidates, self.address.storefront_ids)
        by_service = {item["service"]: item for item in baskets}

        self.assertEqual(300, by_service["A"]["total_rub"])
        self.assertEqual(240, by_service["B"]["total_rub"])
        self.assertEqual("incomplete", by_service["C"]["status"])
        self.assertEqual("B_01", compare_stores(baskets)["winner"]["storefront_id"])

    def test_ten_zone_csv_keeps_prices_in_their_own_zone(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lavka.csv"
            columns = (
                "service", "zone_id", "parsed_at", "storefront", "store_id",
                "product_id", "name", "category", "amount", "price",
                "in_stock", "currency",
            )
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=columns)
                writer.writeheader()
                for zone_id, price in (("msk_center", "99"), ("msk_01", "129")):
                    writer.writerow({
                        "service": "lavka", "zone_id": zone_id,
                        "parsed_at": "2026-11-25 20:00:00", "storefront": "regular",
                        "store_id": zone_id, "product_id": "milk-1",
                        "name": "Молоко 2,5%", "category": "Молочный прилавок > Молоко",
                        "amount": "1 л", "price": price, "in_stock": "true",
                        "currency": "RUB",
                    })
            catalog = Catalog.from_file(path)
        self.assertEqual(("msk_01", "msk_center"), catalog.zone_ids)
        for zone_id, expected_price in (("msk_center", 99), ("msk_01", 129)):
            matches = catalog.search_products(
                "молоко", zone_ids=[zone_id],
                storefront_ids=catalog.storefronts_for_zone(zone_id),
            )
            self.assertEqual(1, len(matches))
            self.assertEqual(expected_price, matches[0].price_rub)
            self.assertEqual(zone_id, matches[0].zone_id)

    def test_longer_titles_and_brands_match_without_unrelated_products(self):
        def product(sku, name, service="Яндекс Лавка", category=None):
            return Product(sku, service, service, "msk_center", name, 1000, "ml", 90,
                           category=category)

        catalog = Catalog([
            product("milk", "Домик в деревне Молоко питьевое 2,5%, 1 л",
                    category="Молочный прилавок"),
            product("plant", "Молоко кокосовое 1 л", category="Молочный прилавок"),
            product("curd", "ВкусВилл Творог 5%, 200 г", service="ВкусВилл"),
            product("dessert", "Творожный десерт 200 г", service="ВкусВилл"),
            product("baby", "Творог детский с грушей 100 г", service="Ozon Fresh"),
            Product("sausages", "Самокат", "samokat:A", "msk_center",
                    "Сосиски сливочные 400 г", 400, "g", 180),
        ], address={"kind": "multi_snapshot"})
        self.assertEqual({"milk"}, {p.sku for p in catalog.search_products(
            "молоко", zone_ids=["msk_center"], limit=20)})
        self.assertEqual({"curd"}, {p.sku for p in catalog.search_products(
            "творог", zone_ids=["msk_center"], limit=20)})
        self.assertEqual({"sausages"}, {p.sku for p in catalog.search_products(
            "сосиска", zone_ids=["msk_center"], filters={"package_unit": "g"}, limit=20)})


if __name__ == "__main__":
    unittest.main()
