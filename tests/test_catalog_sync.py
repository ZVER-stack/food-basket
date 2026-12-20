import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from foodai.sync_catalog import main
from foodai.meal_demo import catalog_context
from foodai.services.meal_catalog import offers_for_context


class FourServiceSyncTest(unittest.TestCase):
    def test_only_same_address_can_be_combined(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "catalog.json"
            base = root / "base.json"
            mapping = root / "mapping.csv"
            mapping.write_text("service,product_id,ingredient_id,state\nlavka,1,rice,dry\nvkusvill,1,rice,dry\n")
            catalog = {"demo": False, "address": {"label": "zone", "h3_index": "hex",
                       "resolved_storefronts": ["ozon", "samokat"]}, "products": []}
            for store in ("ozon", "samokat"):
                catalog["products"].append({"zone_id": "zone", "storefront_id": store, "service": store,
                                            "available": True, "ingredient_id": "rice"})
            base.write_text(json.dumps(catalog))
            files = []
            for service in ("lavka", "vkusvill"):
                path = root / (service + ".csv")
                files.append(str(path))
                row = dict(service=service, product_id="1", h3_index="hex", parsed_at="2026-11-01",
                           store_id="store", amount="500 г", price="90", name="Рис", in_stock="true")
                with path.open("w", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=row)
                    writer.writeheader()
                    writer.writerow(row)
                    writer.writerow({**row, "store_id": "another", "h3_index": "another_zone"})
            argv = ["sync", "--base", str(base), "--mapping", str(mapping), "--output", str(output),
                    "--h3", "hex", *files]
            with patch("sys.argv", argv):
                main()
                offers = offers_for_context(catalog_context(output))
                self.assertEqual({r["service"] for r in offers}, {"lavka", "vkusvill", "ozon", "samokat"})
                before = output.read_bytes()
                catalog["address"]["h3_index"] = "other"
                base.write_text(json.dumps(catalog))
                with self.assertRaises(SystemExit):
                    main()
                self.assertEqual(output.read_bytes(), before)
