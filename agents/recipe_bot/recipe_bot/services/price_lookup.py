"""Fast address-scoped price lookup without a recipe or external API call."""

from __future__ import annotations

from collections import defaultdict

from recipe_bot.models import Product
from recipe_bot.services.catalog import Catalog, storefront_label


def render_price_lookup(catalog: Catalog, query: str, zone_id: str) -> str:
    query = query.strip()
    if not query:
        return "Напиши название продукта, например: «молоко» или «творог»."
    storefronts = catalog.storefronts_for_zone(zone_id)
    if not storefronts:
        return "Для выбранного адреса нет загруженных цен. Выбери другой адрес."

    products = catalog.search_products(
        query, storefront_ids=storefronts, zone_ids=[zone_id],
        limit=max(40, len(storefronts) * 20),
    )
    by_store: dict[str, list[Product]] = defaultdict(list)
    for product in products:
        if product.price_rub is not None and product.package_qty and product.package_unit:
            by_store[product.storefront_id].append(product)
    blocks = [f"🧾 Цены на «{query}»"]
    has_lavka_offer = False
    for storefront in storefronts:
        choices = by_store.get(storefront, [])
        if not choices:
            blocks.append(f"🏪 {storefront_label(storefront)}\nНет подходящего товара")
            continue
        offer = min(choices, key=lambda p: (p.comparison_price_rub, p.comparison_price_rub / p.package_qty))
        basis = 1 if offer.package_unit == "pcs" else 100
        unit = {"g": "г", "ml": "мл", "pcs": "шт"}.get(offer.package_unit, offer.package_unit)
        price = offer.comparison_price_rub
        per_unit = price * basis / offer.package_qty
        name = offer.name if len(offer.name) <= 95 else offer.name[:92] + "…"
        lines = [
            f"🏪 {storefront_label(storefront, offer.service)} — {_money(price)}",
            name,
            f"{_quantity(offer.package_qty)} {unit} · {_money(per_unit)}/{basis} {unit}",
        ]
        if offer.price_rub < price:
            lines.append(f"По акции в выгрузке — {_money(offer.price_rub)}")
            has_lavka_offer = True
        blocks.append("\n".join(lines))
    for label in catalog.missing_storefronts(storefronts):
        blocks.append(f"🏪 {label}\nНет данных для этого адреса")
    notes = [catalog.notice or "Цены из выгрузок, без доставки."]
    if has_lavka_offer:
        notes.append("Лавка в сравнении по цене до скидки.")
    blocks.append("\n".join(notes))
    return "\n\n".join(blocks)


def _money(value: float) -> str:
    return f"{value:.2f}".replace(".00", "").replace(".", ",") + " ₽"


def _quantity(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value).replace(".", ",")
