"""Import verified ten-zone CSV snapshots into the shopping catalog."""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import zipfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator

from recipe_bot.models import Product
from recipe_bot.normalize import normalize_quantity, normalize_unit


class SourceImportError(ValueError):
    pass


_SIMPLE_AMOUNT = re.compile(
    r"\s*(\d+(?:[.,]\d+)?)\s*(г|гр|кг|мл|л|шт)\.?\s*", re.I
)
_MULTIPACK_AMOUNT = re.compile(
    r"\s*(\d+(?:[.,]\d+)?)\s*(г|гр|кг|мл|л|шт)\.?\s*[xх×]\s*"
    r"(\d+)\s*шт\.?\s*", re.I
)
_SERVICE_NAMES = {
    "lavka": "Яндекс Лавка",
    "vkusvill": "ВкусВилл",
    "samokat": "Самокат",
    "ozon_fresh": "Ozon Fresh (без карты)",
}


def load_zone_mapping(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Return H3→zone and zone→verified address, rejecting ambiguous mappings."""
    h3_to_zone: dict[str, str] = {}
    zone_addresses: dict[str, str] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"zone_id", "h3_index", "address"}.issubset(reader.fieldnames or ()):
            raise SourceImportError("Zone mapping needs zone_id, h3_index and address.")
        for row in reader:
            zone, h3, address = ((row[key] or "").strip() for key in (
                "zone_id", "h3_index", "address"
            ))
            if not zone or not re.fullmatch(r"[0-9a-f]{15}", h3) or not address:
                raise SourceImportError("Invalid zone/H3/address mapping.")
            if zone in zone_addresses or h3 in h3_to_zone:
                raise SourceImportError("Zone mapping must be one-to-one.")
            h3_to_zone[h3] = zone
            zone_addresses[zone] = address
    if not zone_addresses:
        raise SourceImportError("Zone mapping is empty.")
    return h3_to_zone, zone_addresses


@contextmanager
def _csv_rows(path: Path) -> Iterator[csv.DictReader]:
    if not path.is_file():
        raise SourceImportError(f"Catalog source is missing: {path}")
    if path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(path) as archive:
            members = [name for name in archive.namelist() if name.casefold().endswith(".csv")]
            if len(members) != 1:
                raise SourceImportError(f"Expected one CSV in {path.name}.")
            with archive.open(members[0]) as binary:
                with io.TextIOWrapper(binary, encoding="utf-8-sig", newline="") as text:
                    yield csv.DictReader(text)
    elif path.suffix.casefold() == ".gz":
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as text:
            yield csv.DictReader(text)
    elif path.suffix.casefold() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as text:
            yield csv.DictReader(text)
    else:
        raise SourceImportError(f"Unsupported catalog source: {path.name}")


def _amount(raw: str | None) -> tuple[float, str] | None:
    value = raw or ""
    if value.strip().removesuffix(".").casefold() == "кг":
        return 1000, "g"
    match = _SIMPLE_AMOUNT.fullmatch(value)
    multiplier = 1
    if match is None:
        match = _MULTIPACK_AMOUNT.fullmatch(value)
        if match is None:
            return None
        multiplier = int(match[3])
    quantity = float(match[1].replace(",", ".")) * multiplier
    if quantity <= 0 or multiplier <= 0:
        return None
    unit = normalize_unit(match[2])
    return normalize_quantity(quantity, unit)


def _price(raw: str | None) -> float | None:
    value = (raw or "").replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        price = Decimal(value)
    except InvalidOperation:
        return None
    return float(price) if price.is_finite() and price > 0 else None


def _number(raw: str | None) -> float | None:
    value = (raw or "").strip().replace(",", ".")
    try:
        return float(value) if value else None
    except ValueError:
        return None


def _standard_product(
    row: dict[str, str], h3_to_zone: dict[str, str], zone_addresses: dict[str, str]
) -> Product | None:
    service_key = (row.get("service") or "").strip().casefold()
    if service_key not in _SERVICE_NAMES or service_key == "ozon_fresh":
        raise SourceImportError(f"Unexpected service {service_key!r} in common CSV.")
    if not row.get("product_id") or not row.get("name"):
        return None  # An explicit no-delivery/unfinished-zone marker.
    extra: dict = {}
    if service_key == "lavka" and row.get("extra"):
        extra = json.loads(row["extra"])
    zone = row.get("zone_id") or extra.get("zone_id") or h3_to_zone.get(row.get("h3_index", ""))
    if zone not in zone_addresses:
        raise SourceImportError(f"Unmapped zone {zone!r} in {service_key} CSV.")
    if (row.get("in_stock") or "").casefold() != "true":
        return None
    amount = _amount(row.get("amount"))
    price = _price(row.get("price"))
    if amount is None or price is None:
        return None
    if service_key == "lavka":
        storefront = row.get("storefront") or extra.get("storefront")
        depot = row.get("store_id")
        if storefront not in {"regular", "supermarket"} or not depot:
            raise SourceImportError("Lavka offer needs a storefront and depot ID.")
        storefront_id = f"lavka:{storefront}:{depot}"
    elif service_key == "vkusvill":
        storefront_id = f"vkusvill:{zone}"
    else:
        storefront_id = f"samokat:{row.get('store_id') or zone}"
    return Product(
        sku=row["product_id"], service=_SERVICE_NAMES[service_key],
        storefront_id=storefront_id, zone_id=zone, name=row["name"],
        package_qty=amount[0], package_unit=amount[1], price_rub=price,
        regular_price_rub=_price(row.get("price_regular")) if service_key == "lavka" else None,
        available=True, brand=row.get("brand") or None,
        category=row.get("category") or None, captured_at=row.get("parsed_at") or None,
        product_url=row.get("url") or None,
        kcal=_number(row.get("kcal")), protein=_number(row.get("protein")),
        fat=_number(row.get("fat")), carbs=_number(row.get("carbs")),
    )


def _ozon_product(row: dict[str, str], zone_addresses: dict[str, str]) -> Product | None:
    zone = (row.get("Код зоны") or "").strip()
    if zone not in zone_addresses:
        raise SourceImportError(f"Unmapped Ozon zone {zone!r}.")
    if row.get("Адрес дома") != zone_addresses[zone]:
        raise SourceImportError(f"Ozon address differs from reference for {zone}.")
    amount = _amount(row.get("Вес"))
    price = _price(row.get("Цена без Ozon Карты"))
    if amount is None or price is None or not row.get("ID товара") or not row.get("Название товара"):
        return None
    return Product(
        sku=row["ID товара"], service=_SERVICE_NAMES["ozon_fresh"],
        storefront_id=f"ozon_fresh:{zone}", zone_id=zone,
        name=row["Название товара"], package_qty=amount[0], package_unit=amount[1],
        price_rub=price, available=True, brand=row.get("Бренд") or None,
        kcal=_number(row.get("Калории")), protein=_number(row.get("Белки")),
        fat=_number(row.get("Жиры")), carbs=_number(row.get("Углеводы")),
    )


def load_products(
    paths: list[Path], zone_mapping_path: Path
) -> tuple[list[Product], dict[str, dict[str, object]]]:
    h3_to_zone, zone_addresses = load_zone_mapping(zone_mapping_path)
    products: list[Product] = []
    stats: dict[str, dict[str, object]] = {}
    seen_products: set[tuple[str | None, str, str]] = set()
    for path in paths:
        with _csv_rows(path) as reader:
            fields = set(reader.fieldnames or ())
            if {"Код зоны", "Адрес дома", "ID товара", "Цена без Ozon Карты", "Вес"}.issubset(fields):
                service = "ozon_fresh"
                parse = lambda row: _ozon_product(row, zone_addresses)
            elif {"service", "product_id", "name", "price", "in_stock"}.issubset(fields):
                service = "common"
                parse = lambda row: _standard_product(row, h3_to_zone, zone_addresses)
            else:
                raise SourceImportError(f"Unknown CSV columns in {path.name}.")
            counts: Counter[str] = Counter()
            zones: set[str] = set()
            services: set[str] = set()
            for row in reader:
                counts["rows"] += 1
                product = parse(row)
                if product is None:
                    counts["skipped"] += 1
                    continue
                key = (product.zone_id, product.storefront_id, product.sku)
                if key in seen_products:
                    raise SourceImportError(f"Duplicate product offer in {path.name}: {key}")
                seen_products.add(key)
                products.append(product)
                counts["loaded"] += 1
                zones.add(product.zone_id or "")
                services.add(product.storefront_id.split(":", 1)[0])
            if not services or (service == "ozon_fresh" and services != {"ozon_fresh"}):
                raise SourceImportError(f"No usable products in {path.name}.")
            stats[path.name] = {
                "services": sorted(services), "rows": counts["rows"],
                "loaded": counts["loaded"], "skipped": counts["skipped"],
                "zones": len(zones),
            }
    return products, stats
