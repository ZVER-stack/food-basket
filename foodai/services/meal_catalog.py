"""Офлайн-адаптер адресного каталога для отдельной демонстрации."""
from collections import defaultdict
from decimal import ROUND_CEILING

from .meal_nutrition import number


def offers_for_context(context):
    allowed = set(context.get("storefront_ids") or ())
    zones = set(context.get("zone_ids") or ())
    return [
        item for item in context.get("products", ())
        if item.get("available") is True
        and item.get("storefront_id") in allowed
        and item.get("zone_id") in zones
        and item.get("ingredient_id")
    ]


def calculate_baskets(items, offers, storefront_ids):
    required = defaultdict(int)
    for item in items:
        key = item["ingredient_id"], item["state"], item["unit"]
        required[key] += number(item["quantity"])

    groups = defaultdict(list)
    for product in offers:
        key = product["ingredient_id"], product["state"], product["package_unit"]
        groups[product["storefront_id"], key].append(product)

    baskets = []
    for store in sorted(set(storefront_ids)):
        lines = []
        missing = []
        for key, quantity in required.items():
            candidates = []
            for product in groups[store, key]:
                try:
                    package = number(product["package_qty"])
                    price = number(product["price_rub"])
                    if package == 0:
                        continue
                except (KeyError, ValueError):
                    continue
                packages = quantity / package if product.get('price_basis') == 'kg' else int((quantity / package).to_integral_value(rounding=ROUND_CEILING))
                candidates.append((price * packages, product["sku"], packages, product, price / package))
            if not candidates:
                missing.append("/".join(key))
                continue
            cost, sku, packages, product, per_unit = min(candidates, key=lambda row: row[:2])
            lines.append({
                "ingredient_key": list(key), "sku": sku, "name": product["name"], "packages": float(packages) if product.get('price_basis') == 'kg' else packages,
                "package_qty": product["package_qty"], "unit": key[2],
                "price_basis": product.get('price_basis', 'package'),
                "quantity": float(quantity), "total_rub": float(cost),
                "consumed_rub": float(per_unit * quantity),
                "captured_at": product.get("captured_at"), "product": product,
            })
        baskets.append({
            "storefront_id": store, "complete": not missing, "missing": missing,
            "items": lines,
            "total_rub": float(sum(number(line["total_rub"]) for line in lines)),
            "consumed_rub": round(sum(line["consumed_rub"] for line in lines), 2),
        })
    return sorted(baskets, key=lambda row: (not row["complete"], row["total_rub"]))
