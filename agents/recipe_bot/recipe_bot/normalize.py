from __future__ import annotations

import re
import unicodedata
from functools import lru_cache


INGREDIENT_ALIASES: dict[str, tuple[str, ...]] = {
    "сливочное масло": ("сливочное масло", "сливочного масла", "масло сливочное"),
    "перец черный молотый": ("перец черный молотый", "черный молотый перец", "молотый черный перец", "черного молотого перца"),
    "рис": ("рис", "риса", "рисом"),
    "яйцо": ("яйцо", "яйца", "яиц", "яйцами", "яич"),
    "морковь": ("морковь", "моркови", "морковью", "морковка", "морковки", "морковку", "морковок", "морков"),
    "курица": ("курица", "курицы", "курицу", "курицей", "курин"),
    "молоко": ("молоко", "молока", "молоком", "молочный"),
    "мука пшеничная": ("мука пшеничная", "пшеничная мука", "пшеничной муки", "мука", "муки", "муку"),
    "сахар": ("сахар", "сахара", "сахаром"),
    "гречка": ("гречка", "гречки", "гречку", "гречкой", "гречнев"),
    "томатная паста": ("томатная паста", "томатной пасты", "паста томатная"),
    "помидор": ("помидор", "помидоры", "помидоров", "томат свежий"),
    "лук": ("лук", "лука", "луком", "луковица"),
    "масло растительное": (
        "масло растительное",
        "растительное масло",
        "подсолнечное масло",
    ),
    "картофель": ("картофель", "картофеля", "картошку", "картошка", "картошки"),
    "свекла": ("свекла", "свеклы", "свеклу", "свеклой"),
    "творог": ("творог", "творога", "творогом"),
    "сметана": ("сметана", "сметаны", "сметану", "сметаной"),
    "колбаса": ("колбаса", "колбасы", "колбасу", "колбасой"),
    "горошек": ("горошек", "горошка", "горошком", "горох", "горохом", "гороха"),
    "огурцы соленые": ("соленые огурцы", "соленых огурцов", "огурцы соленые", "маринованные огурцы"),
    "майонез": ("майонез", "майонеза", "майонезом"),
    "соль": ("соль", "соли", "солью"),
    "сосиска": ("сосиска", "сосиски", "сосисок", "сосиской", "сосисками", "сосику", "сосика", "сосикой"),
}

DEFAULT_UNITS = {
    "яйцо": "pcs",
    "молоко": "ml",
    "масло растительное": "ml",
    "сосиска": "pcs",
}

# Rough only: used when a recipe needs grams but the user counted loose pieces.
APPROX_PIECE_WEIGHTS_G = {"картофель": 150, "морковь": 75, "лук": 100, "сосиска": 50}

UNIT_ALIASES = {
    "g": "g",
    "гр": "g",
    "г": "g",
    "грамм": "g",
    "грамма": "g",
    "граммов": "g",
    "kg": "kg",
    "кг": "kg",
    "кило": "kg",
    "килограмм": "kg",
    "килограмма": "kg",
    "килограммов": "kg",
    "ml": "ml",
    "мл": "ml",
    "миллилитр": "ml",
    "миллилитра": "ml",
    "миллилитров": "ml",
    "l": "l",
    "л": "l",
    "литр": "l",
    "литра": "l",
    "литров": "l",
    "pcs": "pcs",
    "шт": "pcs",
    "штук": "pcs",
    "штука": "pcs",
    "штуки": "pcs",
}


@lru_cache(maxsize=400_000)
def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    value = re.sub(r"[^0-9a-zа-я%]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def is_plain_water(value: str) -> bool:
    return normalize_text(value) in {"вода", "вода для варки", "питьевая вода", "вода питьевая", "водопроводная вода"}


def canonical_ingredient(value: str) -> str:
    normalized = normalize_text(value)
    for canonical, aliases in INGREDIENT_ALIASES.items():
        if any(normalize_text(alias) in normalized for alias in aliases):
            return canonical
    return normalized


def ingredient_is_present(value: str, canonical: str) -> bool:
    normalized = normalize_text(value)
    aliases = INGREDIENT_ALIASES.get(canonical, (canonical,))
    return any(normalize_text(alias) in normalized for alias in aliases)


def normalize_unit(unit: str | None, ingredient: str | None = None) -> str:
    if unit:
        normalized = normalize_text(unit)
        if normalized in UNIT_ALIASES:
            return UNIT_ALIASES[normalized]
    canonical = canonical_ingredient(ingredient or "")
    return DEFAULT_UNITS.get(canonical, "g")


def normalize_quantity(quantity: float, unit: str) -> tuple[float, str]:
    unit = normalize_unit(unit)
    if unit == "kg":
        return quantity * 1000, "g"
    if unit == "l":
        return quantity * 1000, "ml"
    return quantity, unit
