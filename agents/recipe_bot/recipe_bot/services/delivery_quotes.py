"""Live guest-cart quotes for products required by a recipe."""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from yandex_lavka import LavkaError, YandexLavkaParser

Quote = dict[str, Any]
QuoteProvider = Callable[[Mapping[str, Any], str], list[Quote]]
_LAVKA_STOREFRONTS = {"regular": "Лавка у дома", "supermarket": "Большая Лавка"}
_STOP_CODES = {"RATE_LIMITED", "ANTI_BOT_CHALLENGE", "AUTH_REQUIRED"}


def lavka_quotes(basket: Mapping[str, Any], address: str) -> list[Quote]:
    storefront_id = basket["storefront_id"]
    _, depot_type, depot_id = storefront_id.split(":", 2)
    label = _LAVKA_STOREFRONTS[depot_type]
    items = Counter()
    packages = {}
    for line in basket["items"]:
        items[line["sku"]] += line["packages"]
        packages[line["sku"]] = line
    raw = YandexLavkaParser(timeout=8).calculate_cart_options(
        [{"product_id": sku, "quantity": count} for sku, count in items.items()],
        address, depot_type=depot_type,
    )
    if raw.get("depot_id") != depot_id or raw.get("depot_type") != depot_type:
        return [{"label": label, "status": "warehouse_changed"}]
    quotes = []
    for mode, cart in raw["quotes"].items():
        name = f"{label} · {'Быстро' if mode == 'on_demand' else 'Подождать'}"
        quote: Quote = {"label": name, "status": "unconfirmed"}
        returned = {line["product_id"]: line["quantity"] for line in cart["items"] if line["available"]}
        if cart["status"] != "complete" or returned != dict(items):
            quote["status"] = "incomplete"
        elif (
            cart.get("pricing_confirmed") and cart.get("currency") == "RUB"
            and cart.get("selected_delivery_option") == mode
        ):
            goods = cart["items_subtotal"] - cart["discounts"]
            delivery, fees, total = cart["delivery_fee"], cart["service_fees"], cart["total"]
            if min(goods, delivery, fees) >= 0 and total > 0 and goods + delivery + fees == total:
                minimum = cart["minimum_order_remaining"]
                quote.update(
                    status="below_minimum" if minimum > 0 else (
                        "confirmed" if cart["available_for_checkout"] else "unavailable"
                    ),
                    goods_minor=goods, delivery_minor=delivery, fees_minor=fees, total_minor=total,
                    minimum_remaining_minor=minimum, eta_minutes=cart.get("delivery_eta_minutes"),
                    calculated_at=cart["calculated_at"],
                    items=[{**line, "package_qty": packages[line["product_id"]]["package_qty"],
                            "package_unit": packages[line["product_id"]]["package_unit"],
                            "name": line["name"] or packages[line["product_id"]]["name"]}
                           for line in cart["items"]],
                )
        quotes.append(quote)
    for error in raw.get("errors", {}).values():
        if error.get("code") in _STOP_CODES:
            quotes.append({"label": f"{label} · доставка", "status": "unconfirmed", "error_code": error["code"]})
    return quotes or [{"label": label, "status": "unconfirmed"}]


def compare_delivery(
    baskets: Iterable[Mapping[str, Any]], address: str,
    providers: Mapping[str, QuoteProvider],
) -> dict[str, Any]:
    quotes: list[Quote] = []
    suppressed: set[str] = set()
    for basket in baskets:
        storefront = basket["storefront_id"]
        service = storefront.split(":", 1)[0]
        provider = providers.get(service)
        mode = storefront.split(":")[1] if service == "lavka" else ""
        label = _LAVKA_STOREFRONTS.get(mode, basket.get("service") or storefront)
        if basket["status"] != "complete":
            quotes.append({"label": label, "status": "incomplete", "missing": basket.get("missing", [])})
            continue
        if provider is None or service in suppressed:
            quotes.append({"label": label, "status": "unconfirmed"})
            continue
        try:
            options = provider(basket, address)
            quotes.extend(options)
            if any(option.get("error_code") in _STOP_CODES for option in options):
                suppressed.add(service)
        except LavkaError as error:
            quotes.append({"label": label, "status": "unconfirmed", "error_code": error.code})
            if error.code in _STOP_CODES:
                suppressed.add(service)
    confirmed = sorted((q for q in quotes if q["status"] == "confirmed"), key=lambda q: q["total_minor"])
    return {"winner": confirmed[0] if confirmed else None, "options": confirmed + [q for q in quotes if q["status"] != "confirmed"]}


def render_delivery(comparison: Mapping[str, Any]) -> str:
    lines = ["🚚 Стоимость докупки с доставкой"]
    winner = comparison["winner"]
    if winner:
        lines.append(f"Лучший подтверждённый вариант — {winner['label']}, {_rub(winner['total_minor'])}.")
    else:
        lines.append("Среди проверенных вариантов нет полной корзины, доступной к заказу.")
    for quote in comparison["options"]:
        label, status = quote["label"], quote["status"]
        if status in {"confirmed", "below_minimum", "unavailable"}:
            parts = [f"товары {_rub(quote['goods_minor'])}", f"доставка {_rub(quote['delivery_minor'])}"]
            if quote["fees_minor"]:
                parts.append(f"сборы {_rub(quote['fees_minor'])}")
            text = f"• {label} — {', '.join(parts)}, итого {_rub(quote['total_minor'])}"
            if status == "below_minimum":
                text += f". До минимальной суммы не хватает {_rub(quote['minimum_remaining_minor'])}"
            elif status == "unavailable":
                text += ". Сейчас заказ недоступен"
            elif quote.get("eta_minutes") is not None:
                text += f", до {quote['eta_minutes']} мин."
            lines.append(text)
        elif status == "incomplete":
            missing = ", ".join(quote.get("missing", []))
            lines.append(f"• {label} — неполная корзина" + (f", не хватает: {missing}." if missing else "."))
        elif status == "warehouse_changed":
            lines.append(f"• {label} — магазин сменил склад для этого адреса.")
        else:
            lines.append(f"• {label} — итог с доставкой не подтверждён.")
    if winner:
        for item in winner.get("items", []):
            lines.append(f"• {item['name']}, {item['package_qty']} {item['package_unit']} × {item['quantity']} уп.")
        date = winner["calculated_at"].split("+")[0].replace("T", " ")
        lines.append(f"Проверено {date} МСК.")
    return "\n".join(lines)


def _rub(minor: int) -> str:
    return f"{minor // 100} ₽" if minor % 100 == 0 else f"{minor // 100},{minor % 100:02d} ₽"
