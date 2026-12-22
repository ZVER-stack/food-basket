"""Bounded offline language support and trusted guards for explicit quantities."""
from copy import deepcopy
import re
from foodai.services.local_input import prepare_items, QUANTITY
from foodai.services.matching import normalized

SOURCE_PATTERNS = {
    'vkusvill': r'\b(?:вкус\s*вилл|vkusvill)\b',
    'samokat': r'\b(?:самокат[ае]?|samokat)\b',
    'ozon_fresh': r'\b(?:ozon(?:\s*fresh)?|озон(?:\s*фреш)?)\b',
    'lavka_big': r'\b(?:больш\w+\s+лавк[аие]|lavka_big)\b',
    'lavka_small': r'\b(?:лавк[аие]\s+у\s+дома|обычн\w+\s+лавк[аие]|lavka_small)\b',
    'lavka': r'\b(?:(?:яндекс[ .-]*)?лавк[аие]|lavka)\b',
}

LOCK_EXPRESSION = r'\b(?:не\s+(?:(?:за)?меня|трог|измен)\w*|нельзя\s+(?:(?:за)?меня|трог|измен)\w*|зафиксир\w*)'


def input_clauses(text):
    return [part.strip() for part in re.split(r'[;\n]|[,\.!?](?!\d)', text) if part.strip()]


def has_lock_request(text):
    return bool(re.search(LOCK_EXPRESSION, text, re.I))


def lock_targets(text, requirements, require_instruction=True):
    """Resolve named positions within the prohibition clause, not the whole list."""
    clauses = [part for part in input_clauses(text) if not require_instruction or has_lock_request(part)]
    indices = set()
    ordinals = ('перв', 'втор', 'трет', 'четверт', 'пят', 'шест', 'седьм', 'восьм', 'девят', 'десят')
    for clause in clauses:
        value = normalized(clause)
        if re.search(r'\bпоследн\w*\s+(?:продукт|товар|позици|строк)\w*\b', value) or value.strip() in ('последний', 'последнюю'):
            if requirements:
                indices.add(len(requirements) - 1)
        for index, stem in enumerate(ordinals):
            if re.search(rf'\b{stem}\w*\s+(?:продукт|товар|позици|строк)\w*\b', value):
                indices.add(index)
        for match in re.finditer(r'\b(?:позици\w*|строк\w*|товар\w*)\s*(?:№\s*)?(\d+)\b', value):
            indices.add(int(match[1]) - 1)
    result = []
    for index, req in enumerate(requirements):
        query = without_source_service(req['query'], req.get('source_service') or source_service(req['query']))
        if req.get('brand'):
            query = normalized(query).replace(normalized(req['brand']), '')
        stems = [token[:5] for token in re.findall(r'[а-яa-z]{4,}', normalized(query))]
        short = {'рис': r'\bрис(?:а|у|ом|е)?\b', 'сыр': r'\bсыр(?:а|у|ом|е)?\b',
                 'чай': r'\bча(?:й|я|ю|ем|е)\b', 'лук': r'\bлук(?:а|у|ом|е)?\b',
                 'сок': r'\bсок(?:а|у|ом|е)?\b'}
        short_match = any(re.search(pattern, normalized(query)) and re.search(pattern, normalized(clause))
                          for pattern in short.values() for clause in clauses)
        if index in indices or short_match or any(stem in normalized(clause) for stem in stems for clause in clauses):
            result.append(req)
    return result


def source_service(text):
    text = normalized(text)
    found = {service for service, pattern in SOURCE_PATTERNS.items() if re.search(pattern, text)}
    if found & {'lavka_big', 'lavka_small'}:
        found.discard('lavka')
    return next(iter(found)) if len(found) == 1 else None


def service_matches(source, actual):
    return source == actual or source == 'lavka' and actual in ('lavka_small', 'lavka_big')


def without_source_service(query, service):
    if not service:
        return query
    pattern = SOURCE_PATTERNS[service]
    query = re.sub(r'\b(?:из|в|от)\s+(?:' + pattern + ')', ' ', normalized(query))
    query = re.sub(pattern, ' ', query)
    return re.sub(r'\s+', ' ', query).strip(' ,.:;-')


def bind_source_services(text, proposed, previous, supplied):
    """The user's food list, not model inference, binds the original shop."""
    parsed, _, pending = local_request(text)
    raw_items = parsed or pending
    old = {row['id']: row for row in previous}
    new_list = starts_new_request(text)
    can_change_brands = bool(re.search(
        r'(?:бренд\w*|марк\w*)\s+(?:можно|разрешено)\s+(?:менять|заменять)|'
        r'(?:можно|разрешаю|разрешено)\s+(?:менять|заменять)\s+(?:бренд\w*|марк\w*)|'
        r'(?:бренд\w*|марк\w*)\s+(?:менять|заменять)\s+(?:можно|разрешено)|'
        r'(?:можно|разрешено)\s+(?:заменить|заменять)\b[^.!?;]*\b(?:другими|иными)\s+(?:брендами|марками)', text, re.I))
    result = []
    for i, original in enumerate(proposed):
        row = dict(original)
        source = source_service(raw_items[i]['query']) if len(raw_items) == len(proposed) else None
        if not source and not new_list:
            source = old.get(row['id'], {}).get('source_service')
        requested = supplied.get(row['id'])
        if requested and (not source or not (service_matches(source, requested) or service_matches(requested, source))):
            raise ValueError('Сервис исходной корзины не подтверждён сообщением пользователя')
        row.pop('source_service', None)
        if source:
            row['source_service'] = source
            row['query'] = without_source_service(row['query'], source)
            if not row['query']:
                raise ValueError('Укажите продукт, а не только название сервиса')
            if row.get('required_terms'):
                row['required_terms'] = [term for term in row['required_terms'] if source_service(term) != source]
            # A network name specifies where the original basket is from;
            # it is not an immutable manufacturer filter for alternatives.
            if source_service(row.get('brand', '')) == source and (can_change_brands or not row.get('brand_locked')):
                row.pop('brand', None)
        if can_change_brands:
            row['brand_locked'] = False
        result.append(row)
    return result


def split_constraints(text):
    # A constraint in the next sentence must not swallow the preceding food.
    # Decimal points/commas in quantities remain part of the number.
    food, conditions = [], []
    for part in input_clauses(text):
        # Commands may follow the food list, including a standalone
        # "Сэкономь, но яйца не заменяй" sentence.
        part = re.sub(r'^(?:сэкономь|удешеви)\b\s*:?\s*', '', part, flags=re.I).strip()
        if not part:
            continue
        if has_lock_request(part) or re.search(r'\bбел(?:ок|ка|ки|ков)\b|кбжу|допуск|бюджет|не дороже|уложи\w*\s+в|виды продуктов|только бренды|не\s+покуп|нельзя|аллерг|вегетар|бренд|не более|не менее', part, re.I) or (
                re.search(r'жирност\w*', part, re.I) and re.search(r'сохран\w*|остав\w*|не\s+измен\w*', part, re.I)):
            conditions.append(part)
        else:
            food.append(part)
    return ', '.join(food).strip(), ' '.join(conditions)


def local_request(text, pending=None):
    food, _ = split_constraints(text)
    food = re.sub(r'^(?:сэкономь|удешеви|моя корзина|корзина|список)\s*:?\s*', '', food, flags=re.I)
    pending = [{key: value for key, value in row.items() if value is not None} for row in pending or []]
    return prepare_items(food, pending)


def starts_new_request(text):
    """An incomplete new list must not be interpreted as an old basket edit."""
    parsed, _, pending = local_request(text)
    if parsed:
        return True
    food, _ = split_constraints(text)
    if re.match(r'^\s*(?:покажи|почему|сколько|где|как|сравни)\b', food, re.I):
        return False
    explicit = re.match(r'^\s*(?:моя корзина|новая корзина|корзина|список)\b', text, re.I)
    return bool(pending and (len(pending) > 1 or explicit))


def local_clarification(text, requirements):
    food, _ = split_constraints(text)
    if (not requirements or not any(r.get('quantity') is None or not r.get('unit') for r in requirements)
            or not re.fullmatch(QUANTITY, normalized(food).strip(' .'))):
        return None
    parsed, _, pending = local_request(text, requirements)
    return [dict(r, quantity=r.get('quantity'), unit=r.get('unit')) for r in parsed or pending] or None


def trusted_constraints(text, requirements, old=None, brands=()):
    result = deepcopy(old or {})
    result.setdefault('locked_ids', [])
    result.setdefault('exclude_brands', [])
    lower = normalized(text)
    # Explicit user permission must override inferred model constraints as
    # well as restrictions retained from an earlier request.
    if re.search(r'кбжу\s+не\s+ограничива\w*|(?:без\s+ограничений\s+по\s+кбжу)|кбжу\s+без\s+ограничений', lower):
        for key in ('preserve_protein', 'preserve_nutrition', 'nutrition_limits'):
            result.pop(key, None)
    if re.search(r'бел(?:ок|ка)\s+(?:нельзя\s+|не\s+)(?:уменьш|снижа)|(?:сохрани|не уменьшай|не снижай)\w*\s+бел', lower):
        result['preserve_protein'] = True
    if re.search(r'сохран\w*\s+(?:кбжу|пищев\w* ценност)', lower):
        result['preserve_nutrition'] = True
    for req in lock_targets(text, requirements):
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
