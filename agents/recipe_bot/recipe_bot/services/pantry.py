from __future__ import annotations

import re
from dataclasses import dataclass

from recipe_bot.models import PantryItem
from recipe_bot.normalize import (
    APPROX_PIECE_WEIGHTS_G,
    INGREDIENT_ALIASES,
    canonical_ingredient,
    normalize_quantity,
    normalize_text,
    normalize_unit,
)


_NUMBER_WORDS = {
    "один": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
}

_QUANTITY_RE = re.compile(
    r"(?<!\w)(?P<quantity>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>кг|кило|килограмм(?:а|ов)?|г|гр|грамм(?:а|ов)?|"
    r"мл|миллилитр(?:а|ов)?|л|литр(?:а|ов)?|шт\.?|штук(?:а|и)?)\b",
    re.IGNORECASE,
)
_HALF_KILO_RE = re.compile(r"\b(?:пол\s*(?:кг|кило|килограмма)|половина\s+(?:кг|килограмма))\b")
_BARE_KG_RE = re.compile(r"\bкг\b")
_CONSTRAINT_RE = re.compile(
    r"\b(?:(?:на|для|до|за|только)\s+)?\d+(?:[.,]\d+)?\s*"
    r"(?:порци\w*|человек\w*|люд\w*|минут\w*|час\w*)\b",
    re.IGNORECASE,
)
_UNSIZED_CONTAINER_RE = re.compile(
    r"\b(?:\d+(?:[.,]\d+)?\s+|пол\s*|половин\w*\s+|треть\s+|четверт\w*\s+)"
    r"(?:бан\w*|бутыл\w*|пакет\w*|упаков\w*|стакан\w*|пач\w*|короб\w*)\b",
    re.IGNORECASE,
)
_EMPTY_PANTRY_RE = re.compile(
    r"\b(?:(?:дома|у меня) (?:ничего|продуктов) нет|(?:ничего|продуктов) нет дома|"
    r"дома нет (?:ничего|продуктов)|(?:дома|у меня) (?:пусто|нет запасов))\b"
)
_STOCK_START_RE = re.compile(r"[,;:]\s*(?=(?:(?:дома|у меня)(?:\s+есть)?|есть)\b)", re.IGNORECASE)
_ALLOW_RE = re.compile(r"^(?:(?:теперь|снова)\s+)?(?:(?:можно|разрешаю)\s+(.+)|(.+?)\s+(?:(?:снова|теперь)\s+)?можно)$")


@dataclass(frozen=True)
class ParsedCookRequest:
    pantry: tuple[PantryItem, ...]
    ambiguous_quantities: tuple[str, ...]
    replace_pantry: bool
    portions: int | None
    time_limit_minutes: int | None
    equipment: tuple[str, ...]
    no_oven: bool
    avoid: tuple[str, ...]
    replacement: tuple[str, str] | None
    empty_pantry: bool = False
    allow: tuple[str, ...] = ()
    additive: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


def parse_cook_request(text: str) -> ParsedCookRequest:
    normalized = normalize_text(text)
    replacement = _parse_replacement(normalized)
    empty_pantry = bool(_EMPTY_PANTRY_RE.search(normalized))
    replace_pantry = empty_pantry or bool(
        re.search(r"\b(?:дома|у меня)\s+есть\b", normalized)
        or re.search(r"\b(?:дома|у меня)\s*:", text, re.IGNORECASE)
        or re.search(r"(?:^|[.!?,;\n]\s*)(?:дома\s+|у меня\s+)?есть\b", text, re.IGNORECASE)
    ) and not bool(
        re.search(r"\b(?:еще|дополнительно)\b", normalized)
    )
    portions = _parse_portions(normalized)
    time_limit = _parse_time_limit(text.casefold())
    no_oven = bool(re.search(r"без\s+духовк|нет\s+духовк", normalized))
    equipment: list[str] = []
    if "плита" in normalized or no_oven:
        equipment.append("плита")
    if "микроволнов" in normalized:
        equipment.append("микроволновка")
    if "мультиварк" in normalized:
        equipment.append("мультиварка")
    if "духовк" in normalized and not no_oven:
        equipment.append("духовка")

    avoid: list[str] = []
    for match in re.finditer(r"\b(не\s+ем|не\s+хочу|без|исключить)\s+([^,.!?;\n]+)", text.casefold()):
        for value in re.split(r"\s+и\s+", match.group(2)):
            value = normalize_text(value)
            if "духов" in value:
                continue
            canonical = canonical_ingredient(value)
            if match.group(1) == "не хочу" and canonical not in INGREDIENT_ALIASES:
                continue
            if canonical:
                avoid.append(canonical)
    allow = []
    for clause in re.split(r"[,;.!?\n]", text):
        match = _ALLOW_RE.fullmatch(normalize_text(clause))
        if match:
            value = match[1] or match[2]
            for ingredient, aliases in INGREDIENT_ALIASES.items():
                if value in {normalize_text(alias) for alias in aliases}:
                    allow.append(ingredient)

    # Commas and the conjunction "и" usually delimit separate stock items in
    # natural Russian lists ("3 яйца и 200 г моркови"). Splitting here prevents
    # the first number in a clause from being assigned to both ingredients.
    sentences = re.split(r"(?<!\d)\.|\.(?!\d)|[!?\n]+", text)
    sentences = [part for sentence in sentences for part in _STOCK_START_RE.split(sentence)]
    requests = r"^(?:приготовь|сделай|предложи|хочу|давай)\b"
    clauses = [
        clause
        for sentence in sentences if not re.match(requests, normalize_text(sentence))
        for clause in re.split(
            r"(?<!\d),|,(?!\d)|;|\s+и\s+|\s+(?=банк\w*\s+(?:с\s+)?гор(?:ох|ош))",
            sentence, flags=re.IGNORECASE,
        )
    ]
    items: dict[str, PantryItem] = {}
    ambiguous_quantities: set[str] = set()
    additive: set[str] = set()
    removed: set[str] = set()
    for clause in clauses:
        clause_normalized = normalize_text(clause)
        if not clause_normalized:
            continue
        if _ALLOW_RE.fullmatch(clause_normalized) or re.match(r"^(?:без|не ем|не хочу|исключить|приготовь|сделай|предложи|хочу|давай)\b", clause_normalized):
            continue
        absent = re.fullmatch(r"(?:дома |у меня )?(?:(?:теперь |больше )?нет (.+)|(.+?) (?:больше |теперь |уже )?нет|(.+?) законч\w*)", clause_normalized)
        if absent:
            value = next(group for group in absent.groups() if group)
            for ingredient, aliases in INGREDIENT_ALIASES.items():
                if value in {normalize_text(alias) for alias in aliases}:
                    removed.add(ingredient)
            continue
        if re.search(r"\b(?:нет|докупить|купить)\b", clause_normalized):
            continue
        clause_normalized = re.split(
            r"\b(?:на|до|за|только)\s+\d+\s*(?:порци\w*|человек\w*|минут\w*|час\w*)\b",
            clause_normalized, maxsplit=1,
        )[0]
        if re.search(r"\b(?:порци|человек|минут|час)\w*\b", clause_normalized):
            # A clause can still contain an ingredient before the constraint, so
            # skip only when no known ingredient is present.
            if not any(
                any(normalize_text(alias) in clause_normalized for alias in aliases)
                for aliases in INGREDIENT_ALIASES.values()
            ):
                continue
        quantity_text = _CONSTRAINT_RE.sub(" ", clause.casefold().replace("ё", "е"))
        for canonical, aliases in INGREDIENT_ALIASES.items():
            if not any(normalize_text(alias) in clause_normalized for alias in aliases):
                continue
            if canonical == "курица" and "яйц" in clause_normalized and not re.search(
                r"\b(?:куриц\w*|цыплен\w*|филе|грудк\w*)\b", clause_normalized
            ):
                continue  # "куриные яйца" are eggs, not a second chicken stock item.
            quantity_assumed = False
            ambiguous_quantities.discard(canonical)
            if _UNSIZED_CONTAINER_RE.search(quantity_text):
                quantity = None
                unit = normalize_unit(None, canonical)
                ambiguous_quantities.add(canonical)
            elif quantity_match := _QUANTITY_RE.search(quantity_text):
                quantity = float(quantity_match.group("quantity").replace(",", "."))
                unit = normalize_unit(quantity_match.group("unit"), canonical)
                quantity, unit = normalize_quantity(quantity, unit)
            elif _HALF_KILO_RE.search(quantity_text):
                quantity, unit = 500, "g"
            else:
                quantity = _bare_quantity_before_ingredient(quantity_text, aliases)
                unit = normalize_unit(None, canonical)
                if quantity is not None and canonical in APPROX_PIECE_WEIGHTS_G:
                    unit = "pcs"
                if quantity is None and _BARE_KG_RE.search(quantity_text):
                    quantity, unit, quantity_assumed = 1000, "g", True
            items[canonical] = PantryItem(canonical, quantity, unit, quantity_assumed)
            if quantity is not None and re.search(r"\b(?:еще|дополнительно)\b", clause_normalized) and not re.search(r"\b(?:всего|итого|осталось)\b", clause_normalized):
                additive.add(canonical)

    return ParsedCookRequest(
        tuple(items.values()),
        tuple(sorted(ambiguous_quantities)),
        replace_pantry,
        portions,
        time_limit,
        tuple(dict.fromkeys(equipment)),
        no_oven,
        tuple(dict.fromkeys(avoid)),
        replacement,
        empty_pantry,
        tuple(dict.fromkeys(allow)),
        tuple(sorted(additive)),
        tuple(sorted(removed)),
    )


def _bare_quantity_before_ingredient(text: str, aliases: tuple[str, ...]) -> float | None:
    """Accept a unitless count only when it directly describes the ingredient."""
    number_words = "|".join(_NUMBER_WORDS)
    for alias in aliases:
        normalized_alias = normalize_text(alias)
        pattern = (
            rf"(?<!\w)(\d+(?:[.,]\d+)?|{number_words})\s+"
            r"(?:[а-яa-z]+\s+){0,2}"
            + re.escape(normalized_alias)
            + r"\b"
        )
        if match := re.search(pattern, text):
            value = match.group(1)
            return _NUMBER_WORDS[value] if value in _NUMBER_WORDS else float(value.replace(",", "."))
    return None


def merge_pantry(
    previous: tuple[PantryItem, ...] | list[PantryItem],
    updates: tuple[PantryItem, ...] | list[PantryItem],
    replacement: tuple[str, str] | None = None,
    replace_unknown: tuple[str, ...] = (),
    additive: tuple[str, ...] = (),
    removed: tuple[str, ...] = (),
) -> tuple[PantryItem, ...]:
    merged = {canonical_ingredient(item.ingredient): item for item in previous}
    if replacement:
        old, new = replacement
        merged.pop(canonical_ingredient(old), None)
        if canonical_ingredient(new) not in merged:
            merged[canonical_ingredient(new)] = PantryItem(
                canonical_ingredient(new), None, normalize_unit(None, new)
            )
    for item in updates:
        key = canonical_ingredient(item.ingredient)
        if replacement and key == canonical_ingredient(replacement[0]):
            continue
        old = merged.get(key)
        if item.quantity is None and old is not None and not replacement and key not in replace_unknown:
            continue
        if key in additive and old is not None:
            if old.quantity is None or old.unit != item.unit:
                item = PantryItem(key, None, item.unit)
            else:
                item = PantryItem(key, old.quantity + item.quantity, item.unit, old.quantity_assumed or item.quantity_assumed)
        merged[key] = PantryItem(key, item.quantity, item.unit, item.quantity_assumed)
    for key in removed:
        merged.pop(key, None)
    return tuple(merged.values())


def _parse_portions(text: str) -> int | None:
    numeric = re.search(r"(?:(?:на|для)\s+)?(\d+)\s*(?:порци\w*|человек\w*|люд\w*)", text)
    if numeric:
        return max(1, min(20, int(numeric.group(1))))
    for word, value in _NUMBER_WORDS.items():
        if re.search(rf"\b{word}\s+(?:порци\w*|человек\w*)", text):
            return value
    return None


def _parse_time_limit(text: str) -> int | None:
    minute = re.search(r"(?:до\s+|за\s+|только\s+)?(\d+)\s*минут", text)
    if minute:
        return max(1, min(24 * 60, int(minute.group(1))))
    hour = re.search(r"(?:до\s+|за\s+)?(\d+(?:[.,]\d+)?)\s*час", text)
    if hour:
        return max(1, min(24 * 60, round(float(hour.group(1).replace(",", ".")) * 60)))
    return None


def _parse_replacement(text: str) -> tuple[str, str] | None:
    if "вместо" not in text and "замени" not in text:
        return None
    positions: list[tuple[int, str]] = []
    for canonical, aliases in INGREDIENT_ALIASES.items():
        indexes = [text.find(normalize_text(alias)) for alias in aliases]
        indexes = [index for index in indexes if index >= 0]
        if indexes:
            positions.append((min(indexes), canonical))
    positions.sort()
    unique = list(dict.fromkeys(value for _, value in positions))
    if len(unique) >= 2:
        return unique[0], unique[1]
    return None
