from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from recipe_bot.models import Recipe
from recipe_bot.normalize import canonical_ingredient, is_plain_water, normalize_quantity, normalize_unit


@dataclass(frozen=True)
class NutritionReference:
    basis_quantity: float
    basis_unit: str
    kcal: float
    protein: float
    fat: float
    carbs: float
    source: str = "demo_reference_table"


# These values exist only for an offline demonstrator and are always labelled
# as reference estimates. Production must replace the table with a curated,
# versioned source for the exact product type and state.
REFERENCE_NUTRITION: dict[str, NutritionReference] = {
    "рис": NutritionReference(100, "g", 360, 7.0, 0.7, 79.0),
    "яйцо": NutritionReference(1, "pcs", 72, 6.3, 4.8, 0.4),
    "морковь": NutritionReference(100, "g", 41, 0.9, 0.2, 9.6),
    "курица": NutritionReference(100, "g", 165, 31.0, 3.6, 0.0),
    "молоко": NutritionReference(100, "ml", 52, 3.0, 2.5, 4.7),
    "гречка": NutritionReference(100, "g", 343, 13.3, 3.4, 71.5),
    "томатная паста": NutritionReference(100, "g", 82, 4.3, 0.5, 18.9),
    "помидор": NutritionReference(100, "g", 18, 0.9, 0.2, 3.9),
    "лук": NutritionReference(100, "g", 40, 1.1, 0.1, 9.3),
    "масло растительное": NutritionReference(100, "ml", 884, 0.0, 100.0, 0.0),
}


def calculate_nutrition(recipe: Recipe) -> dict[str, Any]:
    totals = {"kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}
    unknown: list[str] = []
    sources: list[dict[str, str]] = []
    for ingredient in recipe.ingredients:
        canonical = canonical_ingredient(ingredient.ingredient)
        if is_plain_water(canonical):
            continue
        reference = REFERENCE_NUTRITION.get(canonical)
        if reference is None:
            unknown.append(canonical)
            continue
        quantity, unit = normalize_quantity(
            ingredient.quantity, normalize_unit(ingredient.unit, canonical)
        )
        if unit != reference.basis_unit:
            unknown.append(canonical)
            continue
        factor = quantity / reference.basis_quantity
        totals["kcal"] += reference.kcal * factor
        totals["protein"] += reference.protein * factor
        totals["fat"] += reference.fat * factor
        totals["carbs"] += reference.carbs * factor
        sources.append(
            {"ingredient": canonical, "source": reference.source, "status": "reference_estimate"}
        )

    portions = max(1, recipe.portions)
    return {
        "total": {key: round(value, 1) for key, value in totals.items()},
        "per_portion": {key: round(value / portions, 1) for key, value in totals.items()},
        "unknown_ingredients": list(dict.fromkeys(unknown)),
        "sources": sources,
        "status": "complete_reference_estimate" if not unknown else "partial_reference_estimate",
    }
