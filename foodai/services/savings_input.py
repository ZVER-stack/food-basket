"""Bounded offline language support and trusted guards for explicit quantities."""
from copy import deepcopy
import re
from foodai.services.local_input import prepare_items
from foodai.services.matching import normalized


def split_constraints(text):
    parts = re.split(r'[;\n]|,(?!\d)|(?<!\d)\.(?=\s+)|\.(?=\s+[А-ЯA-Z])', text)
    food, conditions = [], []
    for part in parts:
        if re.search(r'бел[оак]|кбжу|не\s+(?:меня|трог|покуп)|нельзя|аллерг|вегетар|бренд|не более|не менее', part, re.I):
            conditions.append(part)
        else:
            food.append(part)
    return ', '.join(food).strip(), ' '.join(conditions)


def local_request(text, pending=None):
    food, _ = split_constraints(text)
    food = re.sub(r'^(?:сэкономь|удешеви|моя корзина|корзина|список)\s*:?\s*', '', food, flags=re.I)
    pending = [{key: value for key, value in row.items() if value is not None} for row in pending or []]
    return prepare_items(food, pending)


def trusted_constraints(text, requirements, old=None, brands=()):
    result = deepcopy(old or {})
    result.setdefault('locked_ids', [])
    result.setdefault('exclude_brands', [])
    lower = normalized(text)
    if re.search(r'бел(?:ок|ка)\s+(?:нельзя\s+|не\s+)(?:уменьш|снижа)|(?:сохрани|не уменьшай|не снижай)\w*\s+бел', lower):
        result['preserve_protein'] = True
    if re.search(r'сохран\w*\s+(?:кбжу|пищев\w* ценност)', lower):
        result['preserve_nutrition'] = True
    if re.search(r'не\s+(?:меня|трог)|нельзя\s+меня|зафиксир', lower):
        for req in requirements:
            stems = [token[:5] for token in re.findall(r'[а-яa-z]{4,}', normalized(req['query']))]
            if stems and any(stem in lower for stem in stems):
                if req['id'] not in result['locked_ids']:
                    result['locked_ids'].append(req['id'])
    if re.search(r'не\s+покуп|запрет|исключ|не\s+(?:предлаг|использ)', lower):
        for brand in brands:
            if brand and normalized(brand) in lower and brand not in result['exclude_brands']:
                result['exclude_brands'].append(brand)
        match = re.search(r'(?:бренд\s+[«"\']?)([^,;.!?«»"\']+)', text, re.I)
        if match:
            name = re.sub(r'\s+(?:не покупай|не предлагай|запрещен|исключи).*', '', match[1], flags=re.I).strip()
            if name and name not in result['exclude_brands']:
                result['exclude_brands'].append(name)
    no_allergies = bool(re.search(r'нет\s+аллерги\w*|аллерги\w*\s+(?:нет|отсутствуют)', lower))
    if no_allergies:
        result['allergens'] = []
    elif 'аллерг' in lower:
        allergens = result.setdefault('allergens', [])
        for word, label in [('орех', 'орехи'), ('арахис', 'арахис'), ('молок', 'молоко'), ('лактоз', 'лактоза'),
                            ('яйц', 'яйца'), ('яиц', 'яйца'), ('глютен', 'глютен'), ('кунжут', 'кунжут'),
                            ('рыб', 'рыба'), ('горчиц', 'горчица'), ('сельдер', 'сельдерей')]:
            if word in lower and label not in allergens:
                allergens.append(label)
        if not allergens:
            allergens.append('неуточнённый аллерген')
    if re.search(r'не\s+вегетариан\w*|вегетарианство\s+не\s+(?:нужно|требуется)', lower):
        result['vegetarian'] = False
    elif 'вегетар' in lower:
        result['vegetarian'] = True
    return result
