import csv
import gzip
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.collect_yandex_lavka_city import extract_detail, unique_targets
from scripts.export_yandex_lavka_city_csv import ASSIGNMENT_COLUMNS, COLUMNS, export
from scripts.lavka_city_store import CityCatalogStore
from yandex_lavka.parser import ResolvedLocation


def mapping_row(h3: str, storefront: str, depot_id: str, address: str) -> dict[str, str]:
    return {
        "h3_index": h3,
        "address": address,
        "address_lat": "55.7",
        "address_lon": "37.6",
        "address_in_zone": "true",
        "okrug": "ЦАО",
        "district": "Тестовый",
        "storefront": storefront,
        "depot_id": depot_id,
        "currency": "RUB",
        "service_status": "open",
        "delivery_eta_text": "15–45 мин",
        "delivery_fee_rub": "0",
        "min_order_rub": "0",
        "checked_at": "2026-10-20 10:00:00",
        "status": "ok",
        "error_code": "",
        "error_message": "",
    }


class CityCollectorTests(unittest.TestCase):
    def test_assignment_export_uses_one_cheapest_available_offer_per_zone_product(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "city.sqlite3"
            rows = [
                mapping_row("msk_center", "regular", "d1", "Москва, Тверская, 1"),
                mapping_row("msk_center", "supermarket", "d2", "Москва, Тверская, 1"),
            ]
            targets = unique_targets(rows, ("regular", "supermarket"))
            task = {"category_id": "c1", "group_title": "Молоко", "title": "Молоко"}
            product = {
                "product_id": "p1", "name": "Молоко", "amount": "1 л",
                "quantity_value": 1, "quantity_unit": "l", "currency": "RUB",
                "available": True, "description": None, "image_url": None,
                "url": "https://example.test/p1", "subcategory_ids": [],
                "offer_extra": {},
            }
            with CityCatalogStore(database) as store:
                run_id, _ = store.create_or_resume_run("hash", "scope", resume=False)
                store.register_mapping(run_id, rows, targets)
                for target, price in zip(targets, (9900, 8900)):
                    store.save_layout(run_id, target["storefront"], target["depot_id"], [{
                        "category_id": "c1", "group_id": "g1", "group_title": "Молоко",
                        "title": "Молоко", "slug": "milk", "is_food": True, "raw": {},
                    }])
                    store.save_category_result(
                        run_id, target["storefront"], target["depot_id"], task,
                        [{**product, "price_minor": price, "old_price_minor": None}],
                    )
            output = root / "assignment.csv"
            zone_mapping = root / "zone_h3_mapping.csv"
            zone_mapping.write_text(
                "zone_id,h3_index\nmsk_center,8711aa7aaffffff\n", encoding="utf-8"
            )
            result = export(
                database, output, run_id,
                assignment_template=True, zone_h3_mapping=zone_mapping,
            )
            self.assertEqual(1, result["rows"])
            with output.open(encoding="utf-8", newline="") as source:
                exported = list(csv.DictReader(source))
            self.assertEqual(ASSIGNMENT_COLUMNS, list(exported[0]))
            self.assertEqual("8711aa7aaffffff", exported[0]["h3_index"])
            self.assertIn('"zone_id":"msk_center"', exported[0]["extra"])
            self.assertEqual("89", exported[0]["price"])
            self.assertEqual("89", exported[0]["price_regular"])
            self.assertEqual("d2", exported[0]["store_id"])

            for storefront, expected_price in (("regular", "99"), ("supermarket", "89")):
                single_output = root / f"{storefront}.csv"
                single_result = export(
                    database, single_output, run_id,
                    storefront=storefront, assignment_template=True,
                    zone_h3_mapping=zone_mapping,
                )
                self.assertEqual(1, single_result["rows"])
                with single_output.open(encoding="utf-8", newline="") as source:
                    single_row = next(csv.DictReader(source))
                self.assertEqual(expected_price, single_row["price"])
                self.assertIn(storefront, single_row["extra"])

    def test_unique_targets_group_same_depot(self):
        rows = [
            mapping_row("h1", "regular", "d1", "Москва, Тверская улица, 1"),
            mapping_row("h2", "regular", "d1", "Москва, Тверская улица, 2"),
            mapping_row("h3", "supermarket", "d2", "Москва, Арбат, 1"),
        ]
        targets = unique_targets(rows, ("regular", "supermarket"))
        self.assertEqual(2, len(targets))
        self.assertEqual({("regular", "d1"), ("supermarket", "d2")}, {
            (target["storefront"], target["depot_id"]) for target in targets
        })

    def test_extract_detail_reads_nutrients_and_description_blocks(self):
        location = ResolvedLocation(
            city="Москва", street="Тверская улица", house="1",
            longitude=37.6, latitude=55.7, depot_type="regular", depot_id="d1",
        )
        response = {
            "product": {
                "id": "p1",
                "longTitle": "Молоко 3,2%",
                "amount": "930 мл",
                "currentPrice": 99,
                "available": True,
                "brand": "Простоквашино",
                "description": "Пастеризованное молоко",
                "descriptionBlocks": [
                    {"value": "Молоко нормализованное", "attributes": ["ingredientsLoc"]},
                    {"value": "7 сут, от +2 °C до +6 °C", "attributes": ["shelf_life_unit", "condition"]},
                    {"value": "АО Тест, Россия", "attributes": ["manufacturer", "countryISO"]},
                ],
                "options": {"ingredients": {"pfcTraits": [
                    {"id": "calories", "measures": {"per100g": "58"}},
                    {"id": "protein", "measures": {"per100g": "3,0"}},
                    {"id": "fat", "measures": {"per100g": "3,2"}},
                    {"id": "carbohydrate", "measures": {"per100g": "4,7"}},
                ]}},
            }
        }
        detail = extract_detail(response, location)
        self.assertEqual("Молоко нормализованное", detail["composition"])
        self.assertEqual("7 сут", detail["shelf_life"])
        self.assertEqual("от +2 °C до +6 °C", detail["storage_conditions"])
        self.assertEqual("АО Тест", detail["manufacturer"])
        self.assertEqual("Россия", detail["country"])
        self.assertEqual(58.0, detail["kcal"])
        self.assertEqual(3.2, detail["fat"])

    def test_store_deduplicates_details_and_export_repeats_depot_for_zones(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "city.sqlite3"
            rows = [
                mapping_row("h1", "regular", "d1", "Москва, Тверская улица, 1"),
                mapping_row("h2", "regular", "d1", "Москва, Тверская улица, 2"),
                mapping_row("h3", "regular", "d2", "Москва, Арбат, 1"),
            ]
            targets = unique_targets(rows, ("regular",))
            product = {
                "product_id": "p1", "name": "Молоко", "brand": "Бренд",
                "amount": "1 л", "quantity_value": 1, "quantity_unit": "l",
                "price_minor": 9900, "old_price_minor": 10900,
                "currency": "RUB", "available": True,
                "description": None, "image_url": None, "url": "https://example.test/p1",
                "subcategory_ids": [], "offer_extra": {},
            }
            task = {
                "category_id": "c1", "group_title": "Молочный прилавок",
                "title": "Молоко",
            }
            with CityCatalogStore(database) as store:
                run_id, _ = store.create_or_resume_run("hash", "scope", resume=False)
                store.register_mapping(run_id, rows, targets)
                categories = [{
                    "category_id": "c1", "group_id": "g1",
                    "group_title": "Молочный прилавок", "title": "Молоко",
                    "slug": "milk", "is_food": True, "raw": {},
                }]
                for target in targets:
                    store.save_layout(run_id, "regular", target["depot_id"], categories)
                    store.save_category_result(run_id, "regular", target["depot_id"], task, [product])
                summary = store.summary(run_id)
                self.assertEqual(1, summary["products_total"])
                self.assertEqual(2, summary["offers"])
                store.save_detail("p1", {
                    "name": "Молоко", "brand": "Бренд", "composition": "молоко",
                    "kcal": 58, "protein": 3, "fat": 3.2, "carbs": 4.7,
                }, {"product": {"id": "p1"}})

            output = root / "result.csv.gz"
            result = export(database, output, run_id)
            self.assertEqual(3, result["rows"])
            with gzip.open(output, "rt", encoding="utf-8", newline="") as source:
                exported = list(csv.DictReader(source))
            self.assertEqual(COLUMNS, list(exported[0]))
            self.assertEqual({"h1", "h2", "h3"}, {row["h3_index"] for row in exported})
            self.assertTrue(all(row["product_id"] == "p1" for row in exported))
            self.assertTrue(all(row["composition"] == "молоко" for row in exported))


if __name__ == "__main__":
    unittest.main()
