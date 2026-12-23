"""Conservative identity checks for basic ingredients, shared by search and pricing."""
import re
from decimal import Decimal


def normalized(text):
    return str(text).casefold().replace('ё', 'е')


def brand_key(text):
    key = re.sub(r'[^\w]', '', normalized(text))
    return 'lays' if key in ('lays', 'лейс', 'лэйс') else key


def sugar_free(text):
    return bool(re.search(r'\b(?:без\s+сахара|zero|зеро|sugar[- ]?free|0\s*сахара)\b', normalized(text)))


def no_added_sugar(text):
    return bool(re.search(r'\bбез\s+(?:добавлен\w*\s+сахар\w*|сахар\w*\s+добавлен\w*)',normalized(text)))


def lactose_free(text):
    return bool(re.search(r'\bбез\s*лактоз', normalized(text)))


MILK_WORD = r'\bмолок[оа]\b'
SKIM_MILK = r'обезжиренн\w*|без\s+жира|нулев\w*\s+жирност\w*'
LOW_FAT_MILK = r'нежирн\w*|маложирн\w*|низкожирн\w*|с\s+низк\w*\s+содержани\w*\s+жира'
FAT_NUMBER = r'\d+(?:[.,]\d+)?'
FAT_REQUEST = rf'(?:(?:с\s+)?жирност\w*\s*)?(?:(до|не более|не выше|от|не менее)\s+)?({FAT_NUMBER})\s*%(?:\s*жирност\w*)?'


def milk_fat_constraints(text):
    text = normalized(text)
    result = []
    if re.search(rf'\b(?:{SKIM_MILK})\b', text):
        result.append(('max', Decimal('0.5')))
    if re.search(rf'\b(?:{LOW_FAT_MILK})\b', text):
        result.append(('max', Decimal('1.5')))
    span = re.search(rf'({FAT_NUMBER})\s*[-–—]\s*({FAT_NUMBER})\s*%', text)
    match = re.search(FAT_REQUEST, text)
    if span:
        low, high = sorted(Decimal(value.replace(',', '.')) for value in span.groups())
        result.extend((('min', low), ('max', high)))
    elif match:
        mode = 'max' if match[1] in ('до', 'не более', 'не выше') else 'min' if match[1] else 'exact'
        result.append((mode, Decimal(match[2].replace(',', '.'))))
    return result


def canonical_milk_query(text):
    """Recognize plain milk with explicit fat and/or lactose preferences."""
    text = normalized(text).strip()
    if not re.search(MILK_WORD, text):
        return None
    rest = re.sub(MILK_WORD, ' ', text, count=1)
    lactose = lactose_free(rest)
    rest = re.sub(r'\bбез\s*лактоз\w*', ' ', rest) if lactose else rest
    rest = re.sub(r'\s+', ' ', rest).strip(' ,')
    if re.fullmatch(rf'(?:{SKIM_MILK})', rest):
        rest = 'обезжиренное'
    elif re.fullmatch(rf'(?:{LOW_FAT_MILK})', rest):
        rest = 'нежирное'
    elif rest:
        match = re.fullmatch(FAT_REQUEST, rest)
        if not match:
            return None
        rest = ' '.join(filter(None, (match[1], match[2].replace(',', '.') + '%')))
    return ' '.join(filter(None, ('молоко', 'безлактозное' if lactose else '', rest)))


def milk_fat_matches(query, name):
    """Use explicit fat on the product name; a range must satisfy the whole request."""
    constraints = milk_fat_constraints(query)
    if not constraints:
        return True
    name = normalized(name)
    span = re.search(rf'({FAT_NUMBER})\s*[-–—]\s*({FAT_NUMBER})\s*%', name)
    if span:
        low, high = sorted(Decimal(value.replace(',', '.')) for value in span.groups())
    else:
        values = {Decimal(value.replace(',', '.')) for value in re.findall(rf'({FAT_NUMBER})\s*%', name)}
        values = {value for value in values if 0 <= value <= 10}
        if len(values) == 1:
            low = high = next(iter(values))
        elif not values and re.search(rf'\b(?:{SKIM_MILK})\b', name):
            low, high = Decimal(0), Decimal('0.5')
        elif not values and re.search(rf'\b(?:{LOW_FAT_MILK})\b', name):
            low, high = Decimal(0), Decimal('1.5')
        else:
            return False
    return all(high <= wanted if mode == 'max' else low >= wanted if mode == 'min' else low == high == wanted
               for mode, wanted in constraints)


def matches_required_term(term, name):
    percent = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*%\s*', term)
    if percent:
        wanted = Decimal(percent[1].replace(',', '.'))
        return any(Decimal(value.replace(',', '.')) == wanted
                   for value in re.findall(r'(\d+(?:[.,]\d+)?)\s*%', name))
    if re.search(MILK_WORD, normalized(name)) and milk_fat_constraints(term):
        return milk_fat_matches(term, name)
    return sugar_free(name) if sugar_free(term) else normalized(term) in normalized(name)


def can_select_without_model(query):
    # Extra varieties, brands or dietary restrictions require semantic selection.
    if canonical_milk_query(query):
        return True
    return normalized(query).strip() in {
        'яйца', 'яиц', 'яйцо', 'куриные яйца', 'сыр', 'колбаса', 'куриная грудка', 'грудка куриная',
        'гречка', 'гречки', 'крупа гречневая', 'гречневая крупа', 'гречневая ядрица',
        'рис', 'риса', 'салат', 'листовой салат', 'салат листовой', 'айсберг', 'романо', 'салат айсберг', 'салат романо',
        'молоко', 'молока', 'молоко безлактозное', 'чипсы', 'чипсов',
        'картофельные чипсы', 'чипсы картофельные', 'чипсы сметана зелень',
        'чай', 'чай черный', 'черный чай', 'макароны', 'салат греческий', 'греческий салат',
        'кола', 'кола без сахара', 'кола zero', 'кола зеро', 'хлеб', 'хлеба', 'бананы', 'банан', 'бананов'}


def ingredient_kind(query):
    query = normalized(query)
    if re.match(r'^(?:(?:курин\w*|перепел\w*|утин\w*|гусин\w*|страус\w*|цесар\w*)\s+)?(?:яйц\w*|яиц)\b', query):
        return 'eggs'
    if re.search(r'\b(?:пеппер[- ]?)?стейк\w*|\b(?:pepper[- ]?)?steak\b', query) and not re.search(r'сухар|чипс|соус|приправ|снек|снэк', query):
        return 'steak'
    if re.match(r'^(?:(?:черн\w*|ржан\w*|бел\w*)\s+)?хлеб(?:а)?\b', query):
        return 'bread'
    if query == 'сыр':
        return 'cheese'
    if query == 'колбаса':
        return 'sausage'
    if re.fullmatch(r'банан(?:ы|ов|а)?', query):
        return 'banana'
    if query in ('куриная грудка', 'грудка куриная'):
        return 'chicken_breast'
    if re.search(r'\bчай\b', query):
        return 'tea'
    if re.fullmatch(r'макарон\w*', query):
        return 'pasta'
    if re.fullmatch(r'салат греческий|греческий салат', query):
        return 'greek_salad'
    if re.search(r'\bкол[ауы]\b|\b(?:coca[- ]?cola|coolcola|cola)\b', query):
        return 'cola'
    if re.fullmatch(r'чипс(?:ы|ов)|(?:картофельные чипсы|чипсы картофельные)|чипсы сметана зелень', query) or re.search(r"\b(?:lay['’]?s|лейс|лэйс)\b", query):
        return 'potato_chips'
    if canonical_milk_query(query):
        return 'milk'
    if re.fullmatch(r'(?:салат|салата|(?:листовой|зеленый) салат|салат (?:листовой|зеленый)|листья салата|(?:салат )?(?:айсберг|романо))', query):
        return 'leaf_salad'
    # Explicit derivatives and prepared recipes remain distinct requests.
    if re.search(r'\b(?:мук\w*|хлопь\w*|хлеб\w*|лапш\w*|макарон\w*|каш\w*|готов\w*|варен\w*|тушен\w*|молоч\w*|суп\w*)\b', query):
        return None
    if re.search(r'\b(?:гречк\w*|гречнев\w*|гречих\w*|ядриц\w*|продел\w*)\b', query) and not re.search(r'\bс\b', query):
        return 'buckwheat'
    if re.search(r'\bрис(?:а)?\b', query) and not re.search(r'\bс\b', query):
        return 'rice'
    return None


def matches_ingredient(query, name, category=''):
    query = normalized(query)
    kind = ingredient_kind(query)
    candidate = normalized(name)
    if 'филе' in query and re.search(r'грудк|бедр|цыплен|курин|индей', query):
        for part in ('грудк', 'бедр'):
            if part in query and part not in candidate:
                return False
        for form in ('фарш', 'слайс', 'стейк', 'котлет', 'шницел', 'нарезк', 'маринад', 'по-домашн'):
            if form not in query and form in candidate:
                return False
    if sugar_free(query) and not sugar_free(name):
        return False
    if no_added_sugar(query) and not (no_added_sugar(name) or sugar_free(name)):
        return False
    if lactose_free(query) and not lactose_free(name):
        return False
    if re.search(MILK_WORD, query) and milk_fat_constraints(query):
        if not re.search(r'\bмолоко\b', candidate) or not milk_fat_matches(query, name):
            return False
        if re.search(r'кефир|ряжен|йогурт|творог|\bсыр\w*|сметан|сливк|коктейл|напиток|сгущенн|сухое|растительн|миндаль|кокос|овсян|соев', candidate):
            return False
    if re.search(r'\b(?:био)?йогурт\w*', query):
        # A broader fuzzy match must not erase a variety explicitly requested
        # by the user, including when the model omits required_terms.
        for variety in ('греческ', 'натуральн'):
            if variety in query and variety not in normalized(name):
                return False
    if re.search(r'\bтворог[а]?\b', query):
        # Plain curd is an ingredient, not a fruit/vanilla curd dessert.
        # Apply this before the search limit so cheap flavoured cards cannot
        # displace the suitable plain offers.
        additions = r'ванил|изюм|черник|клубник|земляник|вишн|малин|персик|абрикос|манго|банан|яблок|груш|киви|ананас|апельсин|лимон|ягод|фрукт|шоколад|какао|кокос|карамел|десерт|глазир|со? сливками'
        if not re.search(additions, query) and re.search(additions, normalized(name)):
            return False
    if kind is None:
        return True
    name, category = normalized(name), normalized(category)
    if kind == 'eggs':
        if not re.search(r'\bяйц\w*|\bяиц\b', name) or re.search(
                r'шоколад|салат|лапш|меланж|яичный белок|жидк|без яиц|омлет|порошок|пашот|игруш', name):
            return False
        for animal in ('перепел', 'утин', 'гусин', 'страус', 'цесар'):
            if (animal in query) != (animal in name):
                return False
        return not any(word in name and word not in query for word in ('варен', 'маринован', 'солен'))
    if kind == 'steak':
        if not re.search(r'\b(?:пеппер[- ]?)?стейк\w*|\b(?:pepper[- ]?)?steak\b', name) or re.search(
                r'сухар|чипс|снек|снэк|соус|приправ|ароматиз|вкусом|корм|игруш', name + ' ' + category):
            return False
        if re.search(r'пеппер|pepper', query) and not re.search(r'пеппер|pepper', name):
            return False
        if re.search(r'перец|перцем|перечн', query) and not re.search(r'пеппер|pepper|перец|перцем|перечн', name):
            return False
        if re.search(r'охлажд|\bохл\b', query) and not re.search(r'охлажд|\bохл\b', name + ' ' + category):
            return False
        return True
    if kind == 'bread':
        loaf = re.search(r'^(?:мини[- ]|свежий |пшеничный |ржаной )?(?:хлеб|батон|буханка|чиабатта)\b|^(?:бородин|дарниц|столичн)', name)
        if not loaf or re.search(r'сухар|хлебц|крекер|чипс|смесь|квас|паниров|сэндвич|бутерброд|батончик|морожен|посуда|форма для|корм', name):
            return False
        if re.search(r'черн|ржан', query) and not re.search(r'ржан|черн|бородин|дарниц|столичн', name):
            return False
        return True
    if kind == 'banana':
        return bool(re.search(r'^(?:из [^:]+:\s*)?банан(?:ы|ов|а)?\b', name)) and not re.search(
            r'мармелад|конфет|шоколад|десерт|печенье|йогурт|творог|творож|сок|смузи|напиток|нектар|пюре|сушен|вялен|чипс|заморож|морожен|кекс|каша|гранол|батончик|микс|ассорти|корм|вкусом|аромат|детск', name)
    if kind == 'cheese':
        return bool(re.search(r'\bсыр\b', name)) and (
            bool(re.match(r'^сыр\b', name)) or bool(re.search(r'\bсыр(?:ы|ов)?\b', category))) and not re.search(
            r'соус|крекер|сухар|гренк|чипс|лепеш|пицц|улитк|сырник|десерт|сырок|растительн|сырный продукт|с сыром|шоколад|сладк|творожн|плавлен|рикотт|тофу|соев|арахис|орех|глазур|снек|снэк|приправ|вкусом', name)
    if kind == 'sausage':
        return bool(re.search(r'\bколбас[ауы]\b', name)) and not re.search(
            r'шоколад|веган|вегетар|растительн|для собак|для кошек|пицц|с колбас', name)
    if kind == 'chicken_breast':
        if re.search(r'готовая еда|колбас|деликатес|приправ|соус|бакале', category) or re.search(r'приправ|смесь|для\s+(?:нежного\s+)?филе|для\s+грудки', name):
            return False
        return bool(re.search(r'грудк', name) and re.search(r'курин|цыплен', name)) and not re.search(
            r'гриль|готов|копчен|варен|су[ -]?вид|жарен|запеч|салат|суп|котлет|фарш|наггет|паниров|кацу|шницел|рублен|биточ|сосиск|сардель|колбас|соус|булгур|гречк|пенне|макарон|картофел|шпинат|фасол|маринад|мексикан|прян|специ|терияки|травами', name)
    if kind == 'tea':
        if not re.search(r'\bчай\b', name) or re.search(r'бытовая|стирк|ополаскиват|детское питание|детский', name + ' ' + category):
            return False
        if 'черн' in normalized(query) and not re.search(r'черн|black', name):
            return False
        return True
    if kind == 'pasta':
        return bool(re.search(r'макарон(?:ы|н\w*)|спагетти|пенне|фузилли|вермишел|лапша|паста|фарфалле|рожки|ракушки', name)) and not re.search(
            r'готовая еда|бытовая|зубн|чистящ|арахис|шоколад|томатн|приправ|соус|бульон|быстрого пригот|быстрое приготовление|карбонара|болоньез|с куриц|с говядин|с кревет|с гриб|с сыром|роллтон|доширак|заправк|кондитер|пирожн|десерт|печенье|сладк|кафе|пекан|крем', name + ' ' + category)
    if kind == 'greek_salad':
        return bool(re.search(r'\bсалат\b', name) and 'греческ' in name) and not re.search(r'сыр|для салата', name)
    if kind == 'cola':
        flavours = (r'dragon\s*fruit|драгон|дракон|питай|питахай', r'cherry|вишн|черешн',
                    r'vanilla|ванил', r'lemon|лимон', r'orange|апельсин', r'малин|raspberry', r'манго|mango')
        if any(re.search(pattern, name) and not re.search(pattern, query) for pattern in flavours):
            return False
        return bool(re.search(r'\bкола\b|\b(?:coca[- ]?cola|coolcola|cola)\b', name)) and not re.search(
            r'конфет|мармелад|шоколад|морожен|жевател', name + ' ' + category)
    if kind == 'potato_chips':
        lays = r"\b(?:lay['’]?s|лейс|лэйс)\b"
        named_lays = (re.search(lays, query) and re.search(lays, name)
                      and not re.search(r'кукуруз|рисов|овощн|нутов', name)
                      and 'картофел' not in query)
        return bool(re.search(r'\bчипс\w*\b', name) and (re.search(r'картофел', name) or named_lays)) and all(
            stem not in query or stem in name for stem in ('сметан', 'зелен'))
    if kind == 'milk':
        return bool(re.search(r'\bмолоко\b', name)) and not re.search(
            r'растительн|миндаль|кокос|овсян|соев|сухое|сгущенн|кефир|ряжен|йогурт|творог|\bсыр\w*|сметан|сливк|коктейл|напиток', name)
    if kind == 'leaf_salad':
        for variety in ('айсберг', 'романо'):
            if variety in normalized(query) and variety not in name:
                return False
        if re.search(r'готовая еда|детское питание|молочн|мясо|рыба|семена', category):
            return False
        return bool(re.search(r'\b(?:салат\w*|латук\w*|айсберг|руккол\w*)\b', name)) and (
            bool(re.search(r'овощ|зелень', category)) or
            bool(re.search(r'листов\w*|горшоч\w*|латук\w*|айсберг|руккол\w*|романо|афицион', name)))
    if re.search(r'готовая еда|детское питание|молочн|хлеб|выпечка|торты|пирожные|мясо|рыба', category):
        return False
    if re.search(r'\b(?:мук\w*|хлопь\w*|хлеб\w*|лапш\w*|макарон\w*|каш\w*|суп\w*|котлет\w*|гуляш\w*|тушен\w*|йогурт\w*|мед|напит\w*|молок\w*|крекер\w*|печень\w*|бисквит\w*)\b', name):
        return False
    if kind == 'buckwheat' and re.search(r'смесь|смешан|ржан|пшен|овся|рисов|булгур|чечев|полб|киноа|ячмен|горох', name):
        return False
    pattern = r'\b(?:гречк\w*|гречнев\w*|гречих\w*|ядриц\w*|продел\w*)\b' if kind == 'buckwheat' else r'\bрис\w*\b'
    return bool(re.search(pattern, name))
