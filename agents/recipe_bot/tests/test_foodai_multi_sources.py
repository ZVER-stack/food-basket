"""The four exports must compare offers only at the same verified address."""

import csv
import gzip
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from recipe_bot.services.catalog import Catalog
from recipe_bot.services.catalog_sources import SourceImportError
from recipe_bot.services.pricing import calculate_baskets, compare_stores


def _csv_text(rows):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


class FourSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mapping = self.root / "mapping.csv"
        self.mapping.write_text(_csv_text([
            {"zone_id": "msk_center", "h3_index": "8711aa7a8ffffff", "address": "Москва, Дом 1"},
            {"zone_id": "msk_01", "h3_index": "8711aa7a9ffffff", "address": "Москва, Дом 2"},
        ]), encoding="utf-8")

        self.lavka = self.root / "lavka.csv"
        self.lavka.write_text(_csv_text([
            {"service": "lavka", "zone_id": "msk_center", "store_id": "depot1",
             "product_id": "L1", "name": "Молоко 1 л", "category": "Молочный прилавок",
             "amount": "1 л", "price": "45", "price_regular": "90", "in_stock": "true", "storefront": "regular"},
            {"service": "lavka", "zone_id": "msk_01", "store_id": "depot2",
             "product_id": "L2", "name": "Молоко 1 л", "category": "Молочный прилавок",
             "amount": "1 л", "price": "10", "price_regular": "20", "in_stock": "true", "storefront": "regular"},
        ]), encoding="utf-8")

        self.vkus = self.root / "vkus.csv.gz"
        with gzip.open(self.vkus, "wt", encoding="utf-8") as handle:
            handle.write(_csv_text([{"service": "vkusvill", "h3_index": "8711aa7a8ffffff",
                "store_id": "vv", "product_id": "V1", "name": "Молоко 1 л",
                "amount": "1 л", "price": "75", "in_stock": "true"}]))

        self.samokat = self.root / "samokat.zip"
        with zipfile.ZipFile(self.samokat, "w") as archive:
            archive.writestr("samokat.csv", _csv_text([
                {"service": "samokat", "zone_id": "msk_center", "store_id": "s1",
                 "product_id": "S1", "name": "Молоко 1 л", "amount": "1 л",
                 "price": "65", "in_stock": "true"},
                {"service": "samokat", "zone_id": "msk_01", "store_id": "",
                 "product_id": "", "name": "", "amount": "", "price": "", "in_stock": "false"},
            ]))

        self.ozon = self.root / "ozon.csv.gz"
        with gzip.open(self.ozon, "wt", encoding="utf-8") as handle:
            handle.write(_csv_text([
                {"Код зоны": "msk_center", "Адрес дома": "Москва, Дом 1",
                 "ID товара": "O1", "Название товара": "Молоко 1 л",
                 "Цена с Ozon Картой": "1", "Цена без Ozon Карты": "80", "Вес": "1 л"},
                {"Код зоны": "msk_01", "Адрес дома": "Москва, Дом 2",
                 "ID товара": "O2", "Название товара": "Молоко 1 л",
                 "Цена с Ozon Картой": "2", "Цена без Ozon Карты": "70", "Вес": "1 л"},
            ]))

    def _catalog(self):
        return Catalog.from_sources(
            [self.lavka, self.vkus, self.samokat, self.ozon], self.mapping
        )

    def test_same_address_comparison_and_ordinary_ozon_price(self):
        catalog = self._catalog()
        center = "msk_center"
        stores = catalog.storefronts_for_zone(center)
        found = catalog.search_products("молоко", zone_ids=[center],
                                        storefront_ids=stores, limit=20)
        self.assertEqual({"L1", "V1", "S1", "O1"}, {product.sku for product in found})
        self.assertEqual(80, next(product.price_rub for product in found if product.sku == "O1"))
        baskets = calculate_baskets([{"ingredient": "молоко", "quantity": 200,
                                      "unit": "ml"}], {"молоко": found}, stores)
        winner = compare_stores(baskets)["winner"]
        self.assertEqual("samokat:s1", winner["storefront_id"])
        self.assertEqual(65, winner["total_rub"])
        lavka = next(basket for basket in baskets if basket["storefront_id"] == "lavka:regular:depot1")
        self.assertEqual(90, lavka["total_rub"])
        self.assertEqual(45, lavka["offer_total_rub"])
        self.assertNotIn("L2", {item["sku"] for basket in baskets for item in basket["items"]})
        self.assertFalse(any(store.startswith("samokat:")
                             for store in catalog.storefronts_for_zone("msk_01")))

    def test_ozon_address_must_match_reference(self):
        with gzip.open(self.ozon, "wt", encoding="utf-8") as handle:
            handle.write(_csv_text([{"Код зоны": "msk_center", "Адрес дома": "Другой дом",
                "ID товара": "O1", "Название товара": "Молоко 1 л",
                "Цена без Ozon Карты": "80", "Вес": "1 л"}]))
        with self.assertRaises(SourceImportError):
            self._catalog()


if __name__ == "__main__":
    unittest.main()
