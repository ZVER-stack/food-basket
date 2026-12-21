from unittest.mock import patch

from recipe_bot.services.delivery_quotes import compare_delivery, lavka_quotes, render_delivery
from yandex_lavka import LavkaError


def basket(depot_type="regular", depot="A", status="complete"):
    return {"storefront_id": f"lavka:{depot_type}:{depot}", "status": status,
            "items": [{"sku": "milk", "name": "Молоко", "packages": 2,
                       "package_qty": 900, "package_unit": "ml"}]}


def cart(**overrides):
    return {"status": "complete", "currency": "RUB", "pricing_confirmed": True,
            "selected_delivery_option": "on_demand", "available_for_checkout": True,
            "minimum_order_remaining": 0, "items_subtotal": 20000, "discounts": 1000,
            "delivery_fee": 15000, "service_fees": 1000, "total": 35000,
            "calculated_at": "2026-11-27T12:00:00+03:00",
            "items": [{"product_id": "milk", "name": "Молоко", "quantity": 2, "available": True}],
            **overrides}


def test_winner_uses_total_with_delivery_and_only_needed_packs():
    with patch("recipe_bot.services.delivery_quotes.YandexLavkaParser") as parser:
        mock = parser.return_value.calculate_cart_options
        mock.side_effect = [
            {"depot_id": "A", "depot_type": "regular", "quotes": {"on_demand": cart()}},
            {"depot_id": "B", "depot_type": "supermarket", "quotes": {"on_demand": cart(
                items_subtotal=25000, delivery_fee=0, total=25000)}},
        ]
        result = compare_delivery([basket(), basket("supermarket", "B"), basket(status="incomplete")],
                                  "Демо-адрес", {"lavka": lavka_quotes})
        assert mock.call_count == 2
        assert mock.call_args.args[0] == [{"product_id": "milk", "quantity": 2}]
    assert result["winner"]["total_minor"] == 25000
    assert "Большая Лавка" in result["winner"]["label"]
    assert "доставка 0 ₽" in render_delivery(result)


def test_minimum_unconfirmed_price_and_quantity_change_cannot_win():
    with patch("recipe_bot.services.delivery_quotes.YandexLavkaParser") as parser:
        mock = parser.return_value.calculate_cart_options
        for quote, expected in [
            (cart(minimum_order_remaining=11000), "below_minimum"),
            (cart(pricing_confirmed=False), "unconfirmed"),
            (cart(items=[{"product_id": "milk", "quantity": 1, "available": True}]), "incomplete"),
        ]:
            mock.return_value = {"depot_id": "A", "depot_type": "regular", "quotes": {"on_demand": quote}}
            result = compare_delivery([basket()], "Демо-адрес", {"lavka": lavka_quotes})
            assert result["winner"] is None
            assert result["options"][0]["status"] == expected


def test_rate_limit_stops_further_quotes_for_that_service():
    with patch("recipe_bot.services.delivery_quotes.YandexLavkaParser") as parser:
        mock = parser.return_value.calculate_cart_options
        mock.side_effect = LavkaError("RATE_LIMITED", "Too many requests")
        result = compare_delivery([basket(), basket("supermarket", "B")], "Демо-адрес", {"lavka": lavka_quotes})
        assert mock.call_count == 1
    assert result["winner"] is None


def test_warehouse_change_is_not_ranked():
    with patch("recipe_bot.services.delivery_quotes.YandexLavkaParser") as parser:
        parser.return_value.calculate_cart_options.return_value = {
            "depot_id": "B", "depot_type": "regular", "quotes": {"on_demand": cart()},
        }
        result = compare_delivery([basket()], "Демо-адрес", {"lavka": lavka_quotes})
    assert result["winner"] is None
    assert result["options"][0]["status"] == "warehouse_changed"
