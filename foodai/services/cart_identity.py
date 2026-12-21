"""Recognize an original product; this deliberately does not search for substitutes."""
import re
from rapidfuzz.fuzz import WRatio, ratio
from foodai.services.matching import normalized, matches_ingredient, matches_required_term
from foodai.services.food_rules import egg_grade

ANIMALS = (r'говяж|говядин|миньон|рибай', r'свин', r'курин|куриц|цыпл',
           r'индей', r'утен|утк', r'лосос', r'тунец|тунц', r'минта[йяюе]', r'треск')
STOP = {'из', 'для', 'без', 'со', 'на', 'от', 'шт', 'г', 'мл', 'л', 'кг'}
FLAVOURS = ('персик', 'малин', 'клубник', 'земляник', 'черник', 'вишн', 'манго', 'банан', 'дын',
            'ананас', 'кокос', 'абрикос', 'ежевик', 'груш', 'яблок', 'ванил', 'карамел',
            'какао', 'шоколад', 'кофей|кофе', 'кориц', 'апельсин', 'лимон', 'миндал',
            'фундук', 'фисташ', 'арахис', 'грецк', 'трюфел', 'чеснок|чесноч',
            'сырн|сыром', 'сметан', 'зелен', 'кревет', 'краб', 'барбекю|bbq',
            'паприк', 'чили', 'лайм', 'бекон', 'гриб')


def name_tokens(name):
    text = normalized(name)
    text = re.sub(r'говяж\w*|говядин\w*', 'говядина', text)
    return [t[:5] if re.search('[а-я]', t) else t for t in re.findall(r'[а-яa-z]+', text) if t not in STOP]


def identifiable(name):
    words = set(name_tokens(name))
    return len(words) >= 2 or bool(words and re.search(r'\d+(?:[.,]\d+)?\s*%', name))


def visible_name(name):
    text = normalized(name).strip()
    text = re.sub(r'\bбез\s*лактоз\w*', 'безлактозное', text)
    # These words carry no flavour information when the flavour itself is hidden.
    return re.sub(r'(?:[,;]?\s*(?:со вкусом|с ароматом))?\s*(?:\.{2,}|…)\s*$', '', text).strip(' ,;')


def identity_match(query, product, exact_sku=False, price_match=False, truncated=False):
    truncated = truncated or bool(re.search(r'\.{2,}|…',query))
    q, name = visible_name(query), visible_name(product['name'])
    # A long shared dairy description must not outweigh an explicit flavour.
    # Price can separate SKUs of the same flavour, not peach/raspberry from
    # strawberry/blueberry at the same price.
    for flavour in FLAVOURS:
        if re.search(r'\b(?:' + flavour + ')', q) and not re.search(r'\b(?:' + flavour + ')', name):
            return False
    # A fully visible flavour combination is not a different combination with
    # one extra fruit. A truncated name may still hide that extra ingredient.
    if (not truncated and re.search(r'йогурт|кефир|напиток|коктейль|сырок|творог',name)
            and any(re.search(r'\b(?:'+f+')',q) for f in FLAVOURS)):
        if any(re.search(r'\b(?:'+f+')',name) and not re.search(r'\b(?:'+f+')',q) for f in FLAVOURS):
            return False
    if re.search(r'йогурт|кефир|напиток|коктейль|сырок|творог', q):
        for base in ('миндал', 'овсян', 'соев', 'рисов'):
            if re.search(r'\b' + base, q) and not re.search(r'\b' + base, name):
                return False
    if egg_grade(q) and egg_grade(q) != egg_grade(name):
        return False
    if not matches_ingredient(q, name, product.get('category', '')):
        return False
    if any(not matches_required_term(p + '%', name) for p in re.findall(r'(\d+(?:[.,]\d+)?)\s*%', q)):
        return False
    if any(re.search(animal, q) and not re.search(animal, name) for animal in ANIMALS):
        return False
    for cut in (r'филе[- ]?миньон|filet[- ]?mignon', r'рибай|ribeye', r'стриплойн|striploin'):
        if re.search(cut, q) and not re.search(cut, name):
            return False
    if not identifiable(query):
        return exact_sku
    words = set(name_tokens(q)); actual = set(name_tokens(name))
    coverage = len(words & actual) / len(words)
    # Long names can have one OCR spelling error; a common word such as
    # "стейк" cannot outweigh a missing cut, brand or product designation.
    approximate = sum(any(w == a or min(len(w), len(a)) >= 4 and ratio(w, a) >= 80
                          for a in actual) for w in words) / len(words)
    similarity = sum(max((ratio(w, a) for a in actual), default=0) for w in words) / len(words)
    return (coverage >= 0.9 or coverage >= 0.75 and WRatio(q, name) >= 92
            or approximate >= 0.95 and WRatio(q, name) >= 85
            or price_match and similarity >= 85 and WRatio(q, name) >= 80)


def name_prefix(query, name):
    """Only a visible leading fragment, not arbitrary fuzzy uncertainty."""
    clean = lambda text: ' '.join(re.findall(r'[а-яa-z0-9]+', normalized(text)))
    q, n = clean(visible_name(query)), clean(name)
    return identifiable(query) and q != n and n.startswith(q)
