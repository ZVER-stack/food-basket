"""Импорт снимка Лавки и ВкусВилла из адресных CSV парсеров FoodAI."""
import argparse
import csv
import gzip
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from .services.meal_nutrition import number

UNITS = {"г": ("g", 1), "кг": ("g", 1000), "мл": ("ml", 1), "л": ("ml", 1000)}
REQUIRED = {"service", "product_id", "h3_index", "parsed_at", "store_id", "amount",
            "in_stock", "name", "price"}


def read_snapshot(path, h3, mapping):
    opener = gzip.open if path.suffix == ".gz" else open
    latest = {}
    stores = set()
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not REQUIRED.issubset(reader.fieldnames or ()):
            raise ValueError(f"{path}: формат не совпадает с адресной CSV-выгрузкой")
        for row in reader:
            if row["h3_index"] != h3:
                continue
            service = row["service"]
            if service not in {"lavka", "vkusvill"}:
                raise ValueError(f"Неизвестный сервис {service}")
            if not row["product_id"]:
                continue
            extra = json.loads(row.get("extra") or "{}")
            store_id = row["store_id"]
            if service == "vkusvill" and not store_id:
                store_id = extra.get("store_fp")
            if not store_id:
                continue
            storefront = [service, store_id]
            if service == "lavka":
                variant = extra.get("storefront")
                if variant:
                    storefront.append(str(variant))
            store = ":".join(storefront)
            stores.add(store)
            sku = row["product_id"]
            if (service, sku) not in mapping:
                continue
            key = store, sku
            if key not in latest or row["parsed_at"] >= latest[key]["parsed_at"]:
                latest[key] = row
    products = []
    for (store, sku), row in latest.items():
        if row["in_stock"].lower() not in {"1", "true"} or not row["parsed_at"]:
            continue
        pack = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*(кг|г|мл|л)\s*", row["amount"].lower())
        if not pack or not row["price"]:
            continue
        unit, scale = UNITS[pack[2]]
        qty = number(pack[1].replace(",", ".")) * scale
        price = number(row["price"].replace(",", "."))
        if not qty or not price:
            continue
        match = mapping[row["service"], sku]
        item = dict(service=row["service"], sku=sku, name=row["name"], ingredient_id=match["ingredient_id"],
                    state=match["state"], zone_id=h3, storefront_id=store, available=True,
                    package_unit=unit, package_qty=float(qty), price_rub=float(price),
                    captured_at=row["parsed_at"], product_url=row.get("url", ""),
                    brand=row.get("brand", ""), category=row.get("category", ""), nutrition_source="unknown")
        if all(row.get(k) for k in ("kcal", "protein", "fat", "carbs")) and match.get("nutrition_per") in {"100_g","100_ml"}:
            item.update({k: float(number(row[k].replace(",", "."))) for k in ("kcal","protein","fat","carbs")})
            item["nutrition_per"] = match["nutrition_per"]
            item["nutrition_source"] = "product"
        products.append(item)
    return stores, products


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--h3", required=True, help="H3 адреса из таблицы зон парсера")
    parser.add_argument("--mapping", type=Path, required=True, help="CSV соответствий SKU ингредиентам")
    parser.add_argument("--base", type=Path, help="Реальный нормализованный каталог остальных сетей для того же H3")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("files", nargs="+", type=Path, help="Один снимок на сервис, CSV или CSV.GZ")
    args = parser.parse_args()
    with args.mapping.open(encoding="utf-8-sig", newline="") as stream:
        mapping = {(r["service"], r["product_id"]): r for r in csv.DictReader(stream)}
    stores, products = set(), []
    for path in args.files:
        found, items = read_snapshot(path, args.h3, mapping)
        if not found:
            parser.error(f"{path}: для зоны {args.h3} нет строк с магазином и SKU")
        if stores & found:
            parser.error(f"{path}: повторный снимок одной витрины")
        stores.update(found)
        products.extend(items)
    sources = [p.name for p in args.files]
    if args.base:
        base = json.loads(args.base.read_text(encoding="utf-8"))
        address = base["address"]
        if base.get("demo") is not False or args.h3 != address.get("h3_index", address["label"]):
            parser.error("Базовый каталог должен иметь подтверждённый совпадающий H3 и реальные цены")
        base_stores = set(address["resolved_storefronts"])
        if stores & base_stores:
            parser.error("Базовый каталог повторяет витрину входного снимка")
        for product in base["products"]:
            if product["zone_id"] == address["label"] and product["storefront_id"] in base_stores:
                products.append({**product, "zone_id": args.h3})
        stores.update(base_stores)
        sources.append(args.base.name)
    if not products:
        parser.error("Не найдено доступных сопоставленных SKU с ценой и фасовкой")
    catalog = {"demo": False, "address": {"label": args.h3, "resolved_storefronts": sorted(stores)},
               "products": products, "sources": sources}
    with NamedTemporaryFile(mode="w", dir=args.output.parent, encoding="utf-8", delete=False) as dest:
        json.dump(catalog, dest, ensure_ascii=False, indent=2)
    os.replace(dest.name, args.output)
    print(f"{args.output}: витрин {len(stores)}, предложений {len(products)}")


if __name__ == "__main__":
    main()
