from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable, Mapping

from recipe_bot.models import Ingredient, PantryItem, Product
from recipe_bot.normalize import (
    APPROX_PIECE_WEIGHTS_G, canonical_ingredient, is_plain_water, normalize_quantity, normalize_unit,
)


def calculate_deficits(
    ingredients: Iterable[Ingredient], pantry: Iterable[PantryItem]
) -> dict[str, Any]:
    required: dict[str, Ingredient] = {}
    for item in ingredients:
        canonical = canonical_ingredient(item.ingredient)
        quantity, unit = normalize_quantity(item.quantity, normalize_unit(item.unit, canonical))
        if canonical in required and required[canonical].unit == unit:
            old = required[canonical]
            required[canonical] = Ingredient(canonical, old.quantity + quantity, unit)
        else:
            required[canonical] = Ingredient(canonical, quantity, unit)

    pantry_map = {canonical_ingredient(item.ingredient): item for item in pantry}
    deficits: list[dict[str, Any]] = []
    leftovers: list[dict[str, Any]] = []
    already_home: list[dict[str, Any]] = []
    unknown_quantities: list[str] = []
    unit_conflicts: list[dict[str, str]] = []
    estimated_conversions: list[dict[str, float | str]] = []

    for canonical, need in required.items():
        if is_plain_water(canonical):
            continue
        stock = pantry_map.get(canonical)
        if stock is None:
            deficits.append(_quantity_dict(canonical, need.quantity, need.unit))
            continue
        stock_unit = normalize_unit(stock.unit, canonical)
        if stock.quantity is None:
            unknown_quantities.append(canonical)
            deficits.append(_quantity_dict(canonical, need.quantity, need.unit))
            already_home.append(_quantity_dict(canonical, None, stock_unit))
            continue
        stock_quantity, stock_unit = normalize_quantity(stock.quantity, stock_unit)
        if stock_unit == "pcs" and need.unit == "g" and canonical in APPROX_PIECE_WEIGHTS_G:
            grams_per_piece = APPROX_PIECE_WEIGHTS_G[canonical]
            stock_quantity *= grams_per_piece
            stock_unit = "g"
            estimated_conversions.append({
                "ingredient": canonical, "grams_per_piece": grams_per_piece,
            })
        if stock_unit != need.unit:
            unit_conflicts.append(
                {"ingredient": canonical, "required_unit": need.unit, "pantry_unit": stock_unit}
            )
            deficits.append(_quantity_dict(canonical, need.quantity, need.unit))
            continue
        used = min(stock_quantity, need.quantity)
        already_home.append(_quantity_dict(canonical, used, need.unit))
        missing = max(0.0, need.quantity - stock_quantity)
        remaining = max(0.0, stock_quantity - need.quantity)
        if missing:
            deficits.append(_quantity_dict(canonical, missing, need.unit))
        if remaining:
            leftovers.append(_quantity_dict(canonical, remaining, need.unit))

    return {
        "required": [item.to_dict() for item in required.values()],
        "already_home": already_home,
        "deficits": deficits,
        "leftovers": leftovers,
        "unknown_quantities": unknown_quantities,
        "unit_conflicts": unit_conflicts,
        "estimated_conversions": estimated_conversions,
    }


def calculate_baskets(
    deficits: Iterable[Mapping[str, Any]],
    candidates_by_ingredient: Mapping[str, Iterable[Product]],
    storefront_ids: Iterable[str],
) -> list[dict[str, Any]]:
    deficits = [dict(item) for item in deficits if float(item.get("quantity") or 0) > 0]
    baskets: list[dict[str, Any]] = []
    for storefront_id in dict.fromkeys(storefront_ids):
        lines: list[dict[str, Any]] = []
        missing: list[str] = []
        for deficit in deficits:
            ingredient = canonical_ingredient(str(deficit["ingredient"]))
            required_quantity = float(deficit["quantity"])
            required_unit = normalize_unit(str(deficit["unit"]), ingredient)
            options: list[tuple[float, float, Product, int]] = []
            for product in candidates_by_ingredient.get(ingredient, ()):  # exact intent group
                if product.storefront_id != storefront_id or product.available is not True:
                    continue
                comparison_price = product.comparison_price_rub
                if comparison_price is None or not product.package_qty or not product.package_unit:
                    continue
                if normalize_unit(product.package_unit, ingredient) != required_unit:
                    continue
                packages = required_quantity / product.package_qty if product.price_basis == 'kg' else math.ceil(required_quantity / product.package_qty)
                line_total = round(packages * comparison_price, 2)
                surplus = packages * product.package_qty - required_quantity
                options.append((line_total, surplus, product, packages))
            if not options:
                missing.append(ingredient)
                continue
            line_total, surplus, product, packages = min(
                options, key=lambda item: (item[0], item[1], item[2].name)
            )
            line = {
                "ingredient": ingredient,
                "required_quantity": _number(required_quantity),
                "required_unit": required_unit,
                "sku": product.sku,
                "service": product.service,
                "storefront_id": product.storefront_id,
                "name": product.name,
                "package_qty": _number(product.package_qty),
                "package_unit": product.package_unit,
                "packages": packages,
                "price_basis": product.price_basis,
                "line_total_rub": _number(line_total),
                "surplus": _number(surplus),
                "captured_at": product.captured_at,
                "product_url": product.product_url,
            }
            if product.regular_price_rub is not None and product.price_rub is not None:
                offer_total = round(packages * product.price_rub, 2)
                if offer_total < line_total:
                    line["offer_total_rub"] = offer_total
            lines.append(line)
        basket = {
            "storefront_id": storefront_id,
            "service": lines[0]["service"] if lines else _service_for_storefront(
                storefront_id, candidates_by_ingredient
            ),
            "status": "complete" if not missing else "incomplete",
            "items": lines,
            "missing": missing,
            "total_rub": _number(sum(float(line["line_total_rub"]) for line in lines)),
        }
        if any("offer_total_rub" in line for line in lines):
            basket["offer_total_rub"] = _number(sum(
                line.get("offer_total_rub", line["line_total_rub"]) for line in lines
            ))
        baskets.append(basket)
    return baskets


def compare_stores(baskets: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    baskets = [dict(item) for item in baskets]
    complete = [item for item in baskets if item.get("status") == "complete"]
    complete.sort(key=lambda item: (float(item.get("total_rub") or 0), str(item.get("storefront_id"))))
    return {
        "winner": complete[0] if complete else None,
        "complete": complete,
        "incomplete": [item for item in baskets if item.get("status") != "complete"],
    }


def _service_for_storefront(
    storefront_id: str, candidates: Mapping[str, Iterable[Product]]
) -> str | None:
    for products in candidates.values():
        for product in products:
            if product.storefront_id == storefront_id:
                return product.service
    return None


def _quantity_dict(ingredient: str, quantity: float | None, unit: str) -> dict[str, Any]:
    return {"ingredient": ingredient, "quantity": _number(quantity), "unit": unit}


def _number(value: float | int | None) -> float | int | None:
    if value is None:
        return None
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value
