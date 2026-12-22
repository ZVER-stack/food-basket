from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


def _clean_number(value: float | int | None) -> float | int | None:
    if value is None:
        return None
    number = float(value)
    return int(number) if number.is_integer() else round(number, 4)


@dataclass(frozen=True)
class Product:
    sku: str
    service: str
    storefront_id: str
    zone_id: str | None
    name: str
    package_qty: float | None
    package_unit: str | None
    price_rub: float | None
    available: bool | None = True
    brand: str | None = None
    category: str | None = None
    captured_at: str | None = None
    product_url: str | None = None
    kcal: float | None = None
    protein: float | None = None
    fat: float | None = None
    carbs: float | None = None
    nutrition_per: str | None = None
    nutrition_source: str = "unknown"
    regular_price_rub: float | None = None
    price_basis: str = "package"

    @property
    def comparison_price_rub(self) -> float | None:
        return self.regular_price_rub if self.regular_price_rub is not None else self.price_rub

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["package_qty"] = _clean_number(self.package_qty)
        result["price_rub"] = _clean_number(self.price_rub)
        return result


@dataclass(frozen=True)
class PantryItem:
    ingredient: str
    quantity: float | None
    unit: str
    quantity_assumed: bool = False

    def to_dict(self) -> dict[str, Any]:
        result = {
            "ingredient": self.ingredient,
            "quantity": _clean_number(self.quantity),
            "unit": self.unit,
        }
        if self.quantity_assumed:
            result["quantity_assumed"] = True
        return result


@dataclass(frozen=True)
class Ingredient:
    ingredient: str
    quantity: float
    unit: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ingredient": self.ingredient,
            "quantity": _clean_number(self.quantity),
            "unit": self.unit,
        }


@dataclass(frozen=True)
class Recipe:
    name: str
    reason: str
    portions: int
    time_minutes: int
    equipment: tuple[str, ...]
    ingredients: tuple[Ingredient, ...]
    steps: tuple[str, ...]
    source: str = "offline_rules"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "reason": self.reason,
            "portions": self.portions,
            "time_minutes": self.time_minutes,
            "equipment": list(self.equipment),
            "ingredients": [item.to_dict() for item in self.ingredients],
            "steps": list(self.steps),
            "source": self.source,
        }


@dataclass
class AgentResult:
    text: str
    status: str = "ok"
    structured: dict[str, Any] = field(default_factory=dict)
    buttons: list[str] = field(
        default_factory=lambda: ["Изменить блюдо", "Главное меню"]
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "status": self.status,
            "structured": self.structured,
            "buttons": self.buttons,
        }
