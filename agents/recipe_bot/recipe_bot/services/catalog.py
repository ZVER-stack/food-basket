from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from recipe_bot.models import Product
from recipe_bot.normalize import canonical_ingredient, normalize_quantity, normalize_text, normalize_unit


class CatalogError(ValueError):
    """Raised when a fixture or catalog cannot satisfy the common contract."""


_STOREFRONT_LABELS = {
    "lavka:regular": "Лавка у дома",
    "lavka:supermarket": "Большая Лавка",
    "ozon_fresh": "Ozon Fresh (без карты)",
    "samokat": "Самокат",
    "vkusvill": "ВкусВилл",
}


def _storefront_type(storefront_id: str) -> str:
    if ':address:' in storefront_id:
        return {'lavka_small': 'lavka:regular', 'lavka_big': 'lavka:supermarket'}.get(
            storefront_id.split(':', 1)[0], storefront_id.split(':', 1)[0])
    return storefront_id.rsplit(":", 1)[0]


def storefront_label(storefront_id: str, service: str | None = None) -> str:
    return _STOREFRONT_LABELS.get(_storefront_type(storefront_id), service or storefront_id)


class Catalog:
    def __init__(
        self,
        products: Iterable[Product],
        *,
        address: dict[str, Any] | None = None,
        notice: str | None = None,
        source_path: str | None = None,
        source_stats: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self.products = tuple(products)
        self.address = dict(address or {})
        self.notice = notice
        self.source_path = source_path
        self.source_stats = source_stats or {}
        zone_products: dict[str, list[Product]] = defaultdict(list)
        zone_storefronts: dict[str, set[str]] = defaultdict(set)
        for product in self.products:
            if product.zone_id:
                zone_products[product.zone_id].append(product)
                zone_storefronts[product.zone_id].add(product.storefront_id)
        self._zone_products = {zone: tuple(items) for zone, items in zone_products.items()}
        self._zone_storefronts = {
            zone: tuple(sorted(stores)) for zone, stores in zone_storefronts.items()
        }
        self._storefront_ids = tuple(sorted({item.storefront_id for item in self.products}))

    @classmethod
    def from_file(cls, path: str | Path) -> "Catalog":
        source = Path(path)
        if source.suffix.casefold() == ".csv":
            return cls.from_lavka_csv(source)
        with source.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        catalog = cls.from_payload(payload)
        catalog.source_path = str(source.resolve())
        return catalog

    @classmethod
    def from_lavka_csv(cls, path: Path) -> "Catalog":
        from recipe_bot.services.catalog_sources import _amount

        products: list[Product] = []
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = csv.DictReader(handle)
            required = {"service", "store_id", "product_id", "name", "category",
                        "amount", "price", "in_stock", "parsed_at"}
            fields = set(rows.fieldnames or ())
            if not required.issubset(fields) or not ({"zone_id", "h3_index"} & fields):
                raise CatalogError("Ожидается CSV штатного экспортёра Яндекс Лавки.")
            for row in rows:
                zone_id = row.get("zone_id") or row.get("h3_index")
                if not zone_id or not all(row.get(key) for key in ("product_id", "store_id", "name", "parsed_at")):
                    continue
                extra = json.loads(row.get("extra") or "{}")
                currency = row.get("currency") or extra.get("currency")
                storefront = row.get("storefront") or extra.get("storefront")
                if row["service"] != "lavka" or currency != "RUB" or not storefront:
                    continue
                quantity, unit = _amount(row["amount"]) or (None, None)
                store = f"lavka:{storefront}:{row['store_id']}"
                products.append(_product_from_mapping({
                    "sku": row["product_id"], "service": "Яндекс Лавка", "storefront_id": store,
                    "zone_id": zone_id, "name": row["name"], "category": row["category"],
                    "package_qty": quantity, "package_unit": unit,
                    "price_rub": row["price"], "available": row["in_stock"].casefold() == "true",
                    "regular_price_rub": row.get("price_regular"),
                    "captured_at": row["parsed_at"], "url": row.get("url"),
                }))
        zones = {product.zone_id for product in products}
        if not zones:
            raise CatalogError("В CSV Лавки нет товаров с доступной зоной и витриной.")
        return cls(products, address={
            "label": next(iter(zones)) if len(zones) == 1 else None,
            "resolved_storefronts": sorted({product.storefront_id for product in products}) if len(zones) == 1 else [],
            "kind": "lavka_snapshot",
        }, notice="Яндекс Лавка: цены и наличие на дату выгрузки, без доставки.", source_path=str(path.resolve()))

    @classmethod
    def from_sources(cls, paths: Iterable[str | Path], zone_mapping_path: str | Path) -> "Catalog":
        """Load four service snapshots using the same ten verified delivery points."""
        from recipe_bot.services.catalog_sources import load_products

        source_paths = [Path(path) for path in paths]
        if not source_paths:
            raise CatalogError("Не указаны файлы каталогов.")
        products, stats = load_products(source_paths, Path(zone_mapping_path))
        return cls(
            products,
            address={"kind": "multi_snapshot"},
            notice=(
                "Цены из выгрузок, без доставки."
            ),
            source_path=";".join(str(path.resolve()) for path in source_paths),
            source_stats=stats,
        )

    @classmethod
    def from_payload(cls, payload: Any) -> "Catalog":
        if isinstance(payload, list):
            rows = payload
            address: dict[str, Any] = {}
            notice = None
        elif isinstance(payload, dict):
            rows = payload.get("products")
            if not isinstance(rows, list):
                raise CatalogError("Catalog JSON must contain a products list")
            address = payload.get("address") or {}
            notice = payload.get("README")
        else:
            raise CatalogError("Catalog JSON must be an object or a list")

        products: list[Product] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            products.append(_product_from_mapping(row))
        return cls(products, address=address, notice=notice)

    @property
    def storefront_ids(self) -> tuple[str, ...]:
        return self._storefront_ids

    @property
    def zone_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._zone_products))

    def storefronts_for_zone(self, zone_id: str) -> tuple[str, ...]:
        return self._zone_storefronts.get(zone_id, ())

    def missing_storefronts(self, storefront_ids: Iterable[str]) -> list[str]:
        if self.address.get("kind") != "multi_snapshot":
            return []
        loaded_types = {_storefront_type(store) for store in self.storefront_ids}
        covered_types = {_storefront_type(store) for store in storefront_ids}
        return [label for key, label in _STOREFRONT_LABELS.items()
                if key in loaded_types and key not in covered_types]

    def search_products(
        self,
        query: str,
        *,
        storefront_ids: Iterable[str] | None = None,
        zone_ids: Iterable[str] | None = None,
        filters: dict[str, Any] | None = None,
        limit: int = 15,
    ) -> list[Product]:
        if not query.strip() or limit <= 0:
            return []
        allowed_storefronts = set(self.storefront_ids if storefront_ids is None else storefront_ids)
        allowed_zones = set(self.zone_ids if zone_ids is None else zone_ids)
        if not allowed_storefronts or not allowed_zones:
            return []
        filters = filters or {}
        query_canonical = canonical_ingredient(query)
        query_tokens = set(normalize_text(query).split())

        scored: list[tuple[int, float, Product]] = []
        snapshot = self.address.get("kind") in {"lavka_snapshot", "multi_snapshot"}
        if self.address.get("kind") == "multi_snapshot" and zone_ids is not None:
            candidates = (
                product for zone in allowed_zones
                for product in self._zone_products.get(zone, ())
            )
        else:
            candidates = iter(self.products)
        for product in candidates:
            if product.storefront_id not in allowed_storefronts:
                continue
            if product.zone_id and product.zone_id not in allowed_zones:
                continue
            if product.available is False and not filters.get("include_unavailable"):
                continue
            if filters.get("service") and product.service != filters["service"]:
                continue
            if filters.get("package_unit") and product.package_unit != filters["package_unit"]:
                continue
            if snapshot and not _matches_snapshot_ingredient(product, query_canonical):
                continue

            haystack = " ".join(
                part for part in (product.name, product.brand, product.category) if part
            )
            product_canonical = canonical_ingredient(haystack)
            normalized_haystack = normalize_text(haystack)
            product_tokens = set(normalized_haystack.split())
            score = 0
            if product_canonical == query_canonical:
                score += 100
            if normalize_text(query) in normalized_haystack:
                score += 40
            score += 5 * len(query_tokens & product_tokens)
            if score == 0 and not snapshot:
                continue
            price = product.comparison_price_rub
            unit_price = price / product.package_qty if price is not None and product.package_qty else float("inf")
            scored.append((score, unit_price, product))

        scored.sort(key=lambda item: (-item[0], item[1], item[2].name))
        if snapshot:
            by_store: dict[str, list[Product]] = defaultdict(list)
            for _, _, product in scored:
                by_store[product.storefront_id].append(product)
            # Give both Lavka storefronts a chance even when one lists more SKUs.
            return [products[index] for index in range(limit) for products in by_store.values()
                    if index < len(products)][:limit]
        return [item[2] for item in scored[:limit]]


# Category and name checks keep ready meals out of ingredient baskets.
_LAVKA_INGREDIENTS = {
    "сахар": ("бакалея", r"\bсахар\b", r"без\s+сахар|без\s+добавления\s+сахар|ваниль|пудра|заменител|сироп|жеватель|йогурт|кефир|сушки|печенье|конфет|напиток|тарaлли|таралли"),
    "мука пшеничная": ("бакалея", r"\bмука\b.*пшенич|пшенич\w*\s+мука\b", r"смесь|блинная|паниров|готовая|лаваш|\bхлеб\b|лепеш|макарон"),
    "молоко": ("молочный прилавок", r"\bмолок[оа]\b", r"сгущ|кокос|овсян|соев|шоколад|клубнич|топлен|козь|сухое|детское|\bс\b|\bсо\b"),
    "яйцо": ("молочный прилавок", r"\bяйц[оа]\b", r"перепел|варен|отварн"),
    "рис": ("бакалея", r"\bрис\b", r"воздушн|\bрис и\b|отварн|\bс овощ|\bс гриб"),
    "гречка": ("бакалея", r"\bгречк\w*|\bкрупа гречнев\w*", r"отварн|\bс гриб|\bс овощ"),
    "морковь": ("овощной прилавок", r"\bморков\w*", r"корейск|варен|отварн"),
    "лук": ("овощной прилавок", r"\bлук\b", r"зелен|порей|марин"),
    "помидор": ("овощной прилавок", r"\bтомат[ы]?\b|\bпомидор\w*", r"вялен|сушен|марин|паста|соус|сок"),
    "курица": ("мясной прилавок", r"\b(?:филе|грудк\w*)\b.{0,30}\b(?:кур\w*|цыплен\w*)\b|\b(?:кур\w*|цыплен\w*)\b.{0,30}\b(?:филе|грудк\w*)\b", r"копчен|марин|готов|наггетс|паниров"),
    "томатная паста": ("бакалея", r"\bтоматная паста\b|\bпаста томатная\b", r""),
    "масло растительное": ("бакалея", r"\bмасло (?:растительное|подсолнечное)\b|\bподсолнечное масло\b", r""),
    "сливочное масло": ("молочный прилавок", r"\bмасло сливочное\b|\bсливочное масло\b", r"с чесноком|с зеленью"),
    "соль": ("бакалея", r"\bсоль\b", r"нитрит|с чесноком|с травами"),
    "перец черный молотый": ("бакалея", r"\bперец\b(?=.*\bчерный\b)(?=.*\bмолотый\b)", r"смесь"),
    "горошек": ("", r"\b(?:горошек|горох)\b", r"сух|сушен|крупа|суп|пюре"),
    "огурцы соленые": ("", r"(?=.*\bогурц\w*\b)(?=.*(?:солен|марин|квашен))", r"салат|резан"),
    "колбаса": ("", r"\bколбас\w*\b", r"сырокопчен|полукопчен|копчен|нарезка|салат"),
    "майонез": ("", r"\bмайонез\w*\b", r"соус майонезный"),
    "картофель": ("", r"\b(?:картофел\w*|картошк\w*)\b",
                  r"пюре|чипс|\bфри\b|жарен|запечен|салат|суп|драник|пирог|хлопья"),
    "сосиска": ("", r"\bсосис(?:к\w*|ок)\b",
                r"в тесте|хот дог|пицц|салат|суп|сосиск\w* с гарниром"),
}
_GENERIC_EXCLUSIONS = {
    "творог": r"детск|десерт|груш|банан|фрукт|ягод|шоколад|сладк|сырок",
    "свекла": r"марин|варен|отварн|салат",
}


def _matches_lavka_ingredient(product: Product, ingredient: str) -> bool:
    name = normalize_text(product.name)
    category = normalize_text(product.category or "")
    if product.package_qty is None or product.price_rub is None or product.price_rub <= 0:
        return False
    rule = _LAVKA_INGREDIENTS.get(ingredient)
    if category.startswith(("готовая еда", "кулинария")):
        return False
    if rule is None:
        return _matches_name_terms(name, ingredient)
    _, include, exclude = rule
    return bool(re.search(include, name)) and not (exclude and re.search(exclude, name))


def _matches_snapshot_ingredient(product: Product, ingredient: str) -> bool:
    if product.service == "Яндекс Лавка":
        return _matches_lavka_ingredient(product, ingredient)
    name = normalize_text(product.name)
    category = normalize_text(product.category or "")
    if product.package_qty is None or product.price_rub is None or product.price_rub <= 0:
        return False
    rule = _LAVKA_INGREDIENTS.get(ingredient)
    if category.startswith(("готовая еда", "кулинария")):
        return False
    if rule is None:
        return _matches_name_terms(name, ingredient)
    _, include, exclude = rule
    return bool(re.search(include, name)) and not (exclude and re.search(exclude, name))


def _matches_name_terms(name: str, ingredient: str) -> bool:
    """Match a staple inside a longer title, allowing simple case endings."""
    query = normalize_text(ingredient).split()
    title = normalize_text(name).split()
    if not query or not title:
        return False
    exclusion = _GENERIC_EXCLUSIONS.get(ingredient)
    if exclusion and re.search(exclusion, normalize_text(name)):
        return False
    endings = ("", "а", "я", "ы", "и", "е", "у", "ю", "ом", "ой", "ого")
    for word in query:
        if word in {"и", "с", "со", "для"}:
            continue
        stem = word[:-1] if len(word) >= 5 and word[-1] in "аяоыиеь" else word
        if not any(token == word or (len(stem) >= 4 and token in {stem + ending for ending in endings})
                   for token in title):
            return False
    return True


def _product_from_mapping(row: dict[str, Any]) -> Product:
    sku = row.get("sku") or row.get("product_id") or row.get("id")
    service = row.get("service") or "unknown"
    storefront_id = row.get("storefront_id") or row.get("depot_id") or service
    name = row.get("name") or row.get("title")
    if not sku or not name:
        raise CatalogError("Every product must have a sku/product_id and name")

    package_qty = row.get("package_qty", row.get("quantity_value"))
    package_unit = row.get("package_unit", row.get("quantity_unit"))
    if package_qty is not None:
        package_qty = float(package_qty)
        package_qty, package_unit = normalize_quantity(
            package_qty, normalize_unit(package_unit, str(name))
        )
    elif package_unit:
        package_unit = normalize_unit(package_unit, str(name))

    if "price_rub" in row:
        price_rub = _optional_float(row.get("price_rub"))
    else:
        # Existing service snapshots use integer kopecks in the `price` field.
        raw_price = _optional_float(row.get("price"))
        price_rub = raw_price / 100 if raw_price is not None else None
    regular_price = _optional_float(row.get("regular_price_rub"))

    available = row.get("available", True)
    if available not in (True, False, None):
        available = bool(available)

    return Product(
        sku=str(sku),
        service=str(service),
        storefront_id=str(storefront_id),
        zone_id=str(row["zone_id"]) if row.get("zone_id") is not None else None,
        name=str(name),
        package_qty=package_qty,
        package_unit=package_unit,
        price_rub=price_rub,
        regular_price_rub=regular_price if regular_price is not None and regular_price > 0 else None,
        available=available,
        brand=row.get("brand"),
        category=row.get("category") or row.get("category_hint"),
        captured_at=row.get("captured_at"),
        product_url=row.get("product_url") or row.get("url"),
        kcal=_optional_float(row.get("kcal")),
        protein=_optional_float(row.get("protein")),
        fat=_optional_float(row.get("fat")),
        carbs=_optional_float(row.get("carbs")),
        nutrition_per=row.get("nutrition_per"),
        nutrition_source=row.get("nutrition_source") or "unknown",
    )


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)
