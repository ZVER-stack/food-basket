"""Расчёт по съеденным количествам и проверенным значениям на 100 г/мл."""
from decimal import Decimal, InvalidOperation

NUTRIENTS = ("kcal", "protein", "fat", "carbs")
BASIS = {"g": "100_g", "ml": "100_ml"}
REFERENCES = {
    ("chicken_breast", "raw"): (
        (120, 22.5, 2.62, 0),
        "https://www.ars.usda.gov/ARSUserFiles/80400525/Data/SR27/reports/sr27fg05.pdf",
    ),
    ("oats", "dry"): (
        (379, 13.15, 6.52, 67.7),
        "https://www.ars.usda.gov/ARSUserFiles/80400535/Data/SR/SR28/reports/sr28fg08.pdf",
    ),
}


def number(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Ожидалось конечное неотрицательное число.") from None
    if not result.is_finite() or not 0 <= result <= 1_000_000:
        raise ValueError("Число вне допустимого диапазона.")
    return result


def get_reference_nutrition(ingredient: str, state: str) -> dict | None:
    entry = REFERENCES.get((ingredient, state))
    if entry is None:
        return None
    values, url = entry
    return {
        **dict(zip(NUTRIENTS, values)),
        "nutrition_per": "100_g",
        "nutrition_source": "reference",
        "state": state,
        "source_url": url,
    }


def _values(record, unit, state):
    if unit not in BASIS or record.get("nutrition_per") != BASIS.get(unit) or record.get("state") != state:
        return None
    try:
        return [number(record.get(key)) for key in NUTRIENTS]
    except ValueError:
        return None


def calculate_nutrition(ingredients) -> dict:
    """Ингредиент содержит ingredient_id, state, quantity, unit и опциональный product."""
    totals = dict.fromkeys(NUTRIENTS, Decimal(0))
    unknown = set()
    references = {}
    for item in ingredients:
        ingredient = item["ingredient_id"]
        state, unit = item["state"], item["unit"]
        quantity = number(item["quantity"])
        values = _values(item.get("product") or {}, unit, state)
        if values is None:
            reference = get_reference_nutrition(ingredient, state)
            values = _values(reference or {}, unit, state)
            if values is not None:
                references[f"{ingredient}/{state}"] = reference["source_url"]
        if values is None:
            unknown.add(f"{ingredient}/{state}")
            continue
        for key, value in zip(NUTRIENTS, values):
            totals[key] += value * quantity / 100
    macro_kcal = 4 * totals["protein"] + 9 * totals["fat"] + 4 * totals["carbs"]
    consistent = abs(totals["kcal"] - macro_kcal) <= max(10, totals["kcal"] / 5)
    return {
        "totals": {key: float(value) for key, value in totals.items()},
        "complete": not unknown and consistent,
        "energy_consistent": consistent,
        "energy_from_macros": float(macro_kcal),
        "unknown": sorted(unknown),
        "references": references,
    }
