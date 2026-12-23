"""Small offline fallback with explicit quantity clarification, not an LLM."""
import re
from foodai.services.units import normalize_quantity
from foodai.services.matching import canonical_milk_query

UNITS = r'(?:килограмм(?:а|ов)?|кило|кг|грам(?:м(?:а|ов)?)?|г|миллилитр(?:а|ов)?|мл|литр(?:а|ов)?|л|пачк(?:а|и|у|ок)|упаков(?:ка|ки|ку|ок)|буханк(?:а|и|у|ок)|штук(?:а|и)?|шт\.?)'
NUMBERS = {'один': '1', 'одна': '1', 'одну': '1', 'два': '2', 'две': '2', 'три': '3', 'полтора': '1.5',
           'полторы': '1.5', 'половина': '0.5', 'половину': '0.5', 'пол-': '0.5', 'пол': '0.5'}
QUANTITY = rf'(?<!\w)(?:(?P<qty>[-−]?\d+(?:[.,]\d+)?|{"|".join(NUMBERS)})\s*)?(?P<unit>{UNITS})(?!\w)'
BASIC_ALIASES = {'молоко': 'молоко', 'молока': 'молоко', 'яйца': 'яйца', 'яиц': 'яйца',
                 'сыра': 'сыр', 'куриной грудки': 'куриная грудка', 'куриную грудку': 'куриная грудка',
                 'безлактозное молоко': 'молоко безлактозное', 'безлактозного молока': 'молоко безлактозное',
                 'молоко безлактозное': 'молоко безлактозное', 'молока безлактозного': 'молоко безлактозное',
                 'гречка': 'гречка', 'гречки': 'гречка', 'гречку': 'гречка', 'рис': 'рис', 'риса': 'рис',
                 'хлеб': 'хлеб', 'хлеба': 'хлеб', 'бананы': 'бананы', 'бананов': 'бананы',
                 'банан': 'бананы', 'банана': 'бананы', 'салат': 'салат', 'салата': 'салат',
                 'капуста': 'капуста', 'капусты': 'капуста', 'чипсы': 'чипсы', 'чипсов': 'чипсы',
                 'кола': 'кола', 'колу': 'кола', 'колы': 'кола',
                 'кола без сахара': 'кола без сахара', 'колу без сахара': 'кола без сахара', 'колы без сахара': 'кола без сахара',
                 'чай': 'чай', 'чая': 'чай', 'чай черный': 'чай черный', 'черный чай': 'чай черный',
                 'макароны': 'макароны', 'макарон': 'макароны'}


def is_cart_reset(text):
    value = re.sub(r'\s+', ' ', (text or '').casefold().replace('ё', 'е')).strip(' 🗑️.!?')
    value = re.sub(r'^(?:пожалуйста[, ]+)|(?:[, ]+пожалуйста)$', '', value).strip(' ,')
    return bool(re.fullmatch(
        r'/clear(?:_cart)?|(?:очисти(?:ть)?|сбрось|сбросить) (?:всю )?(?:корзину|список(?: покупок)?)|'
        r'(?:убери|удали) все(?: товары| продукты| из корзины)?|новая корзина|начать новую корзину|новый список', value))


def clean_product_query(query):
    query = query.casefold().replace('ё', 'е')
    query = re.sub(QUANTITY, ' ', query)
    query = re.sub(r'\b(?:хочу|купи|купить|нужен|нужна|нужно|мне|пожалуйста)\b', ' ', query)
    return re.sub(r'\s+', ' ', query).strip(' ,.!?:;-')


def basic_query(query):
    milk = canonical_milk_query(clean_product_query(query))
    if milk:
        return milk
    if clean_product_query(query) in ('сыр', 'колбаса', 'куриная грудка', 'грудка куриная'):
        return 'куриная грудка' if clean_product_query(query) == 'грудка куриная' else clean_product_query(query)
    return BASIC_ALIASES.get(clean_product_query(query))


def parsed_quantity(match):
    qty = match['qty'] or '1'
    qty = NUMBERS.get(qty, qty).replace('−', '-')
    unit = match['unit']
    if unit.startswith(('кило', 'кг')):
        unit = 'кг'
    elif unit.startswith(('грамм', 'г')):
        unit = 'г'
    elif unit.startswith(('миллилитр', 'мл')):
        unit = 'мл'
    elif unit.startswith(('литр', 'л')):
        unit = 'л'
    elif unit.startswith(('пач', 'упаков', 'буханк')):
        unit = 'pack'
    else:
        unit = 'шт'
    value, unit = normalize_quantity(qty, unit)
    return {'quantity': str(value), 'unit': unit}


def prepare_items(text, pending=None):
    text = text.casefold().replace('ё', 'е').strip().rstrip('!?')
    items = [dict(item) for item in pending or []]
    if items and re.fullmatch(r'\d+(?:[.,]\d+)?', text):
        return [], 'Уточните единицу: литры, граммы или штуки. Например: «' + text + ' л». Список сохранён.', items
    quantity_parts = [re.fullmatch(QUANTITY, part.strip()) for part in re.split(r'\s+и\s+|[,;](?!\d)', text)]
    missing_items = [item for item in items if item.get('quantity') is None or not item.get('unit')]
    if items and not missing_items and all(quantity_parts):
        return [], 'Все количества уже указаны. Напишите название позиции, которую нужно изменить.', items
    if missing_items and all(quantity_parts) and len(quantity_parts) <= len(missing_items):
        for item, match in zip(missing_items, quantity_parts):
            item.update(parsed_quantity(match))
    else:
        text = re.sub(r'^(?:(?:пожалуйста|мне|нужно|нужны|надо|хочу|купи|купить|найди|найти)\s+)+', '', text)
        text = re.sub(r'\s*,?\s*пожалуйста$', '', text)
        items = []
        # A flavour such as "сметана и зелень" belongs to one product.
        text = re.sub(r'сметан(а|ой)\s+и\s+зелен(ь|ью)', r'сметан\1 зелен\2', text)
        for index, part in enumerate(re.split(r'[,;\n](?!\d)|\s+и\s+', text)):
            part = part.strip()
            if not part:
                continue
            match = re.search(QUANTITY, part)
            query = (part[:match.start()] + ' ' + part[match.end():]).strip(' .:-') if match else part
            if not query or not re.search('[а-яa-z]', query):
                return [], 'Напишите, что хотите купить. Например: «Купи молоко и яйца».', []
            item = {'id': f'item_{index}', 'query': query, 'required_terms': [], 'exclude_terms': [], 'exclude_brands': []}
            if match:
                item.update(parsed_quantity(match))
            items.append(item)
    if not items or len(items) > 15:
        return [], 'Напишите список от 1 до 15 продуктов.', []
    missing = next((item for item in items if item.get('quantity') is None or not item.get('unit')), None)
    if missing:
        names = ', '.join(item['query'] for item in items)
        return [], (f'Запомнил список: {names}.\nУкажите количество для позиции «{missing["query"]}». '
                    'Можно ответить «1 л», «500 г» или «10 шт.». Остальные позиции сохранены.'), items
    return items, '', []
