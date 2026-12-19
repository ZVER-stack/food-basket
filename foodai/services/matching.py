"""Conservative identity checks for basic ingredients, shared by search and pricing."""
import re


def normalized(text):
    return str(text).casefold().replace('ё', 'е')


def brand_key(text):
    key = re.sub(r'[^\w]', '', normalized(text))
    return 'lays' if key in ('lays', 'лейс', 'лэйс') else key


def sugar_free(text):
    return bool(re.search(r'\b(?:без\s+сахара|zero|зеро|sugar[- ]?free|0\s*сахара)\b', normalized(text)))


def matches_required_term(term, name):
    return sugar_free(name) if sugar_free(term) else normalized(term) in normalized(name)


def can_select_without_model(query):
    # Extra varieties, brands or dietary restrictions require semantic selection.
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
    if re.fullmatch(r'яйца|яиц|яйцо|куриные яйца', query):
        return 'eggs'
    if query == 'сыр':
        return 'cheese'
    if query == 'колбаса':
        return 'sausage'
    if re.fullmatch(r'банан(?:ы|ов|а)?', query):
        return 'banana'
    if query in ('хлеб', 'хлеба'):
        return 'bread'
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
    if re.fullmatch(r'молок[оа](?: безлактозное)?', query):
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
    kind = ingredient_kind(query)
    if sugar_free(query) and not sugar_free(name):
        return False
    if 'безлактоз' in normalized(query) and 'безлактоз' not in normalized(name):
        return False
    if kind is None:
        return True
    name, category = normalized(name), normalized(category)
    if kind == 'banana':
        return bool(re.search(r'^(?:из [^:]+:\s*)?банан(?:ы|ов|а)?\b', name)) and not re.search(
            r'мармелад|конфет|шоколад|десерт|печенье|йогурт|творог|творож|сок|смузи|напиток|нектар|пюре|сушен|вялен|чипс|заморож|морожен|кекс|каша|гранол|батончик|микс|ассорти|корм|вкусом|аромат|детск', name)
    if kind == 'bread':
        return bool(re.search(r'^(?:мини[- ]|свежий |пшеничный |ржаной )?(?:хлеб|батон|буханка|чиабатта)\b', name)) and not re.search(
            r'сухар|хлебц|крекер|чипс|смесь|квас|паниров|сэндвич|бутерброд|батончик|морожен|посуда|форма для|корм', name)
    if kind == 'eggs':
        return bool(re.search(r'\bяйц[аоы]\b', name)) and not re.search(
            r'перепел|шоколад|салат|варен|пашот|порошок|жидк|игруш', name + ' ' + category)
    if kind == 'cheese':
        return bool(re.search(r'\bсыр\b', name)) and not re.search(
            r'соус|крекер|сухар|гренк|чипс|лепеш|пицц|улитк|сырник|десерт|сырок|растительн|сырный продукт|с сыром|шоколад|сладк|творожн|плавлен|рикотт|тофу|соев', name)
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
        return bool(re.search(r'макарон|спагетти|пенне|фузилли|вермишел|лапша|паста', name)) and not re.search(
            r'готовая еда|бытовая|зубн|чистящ|арахис|шоколад|томатн', name + ' ' + category)
    if kind == 'greek_salad':
        return bool(re.search(r'\bсалат\b', name) and 'греческ' in name) and not re.search(r'сыр|для салата', name)
    if kind == 'cola':
        return bool(re.search(r'\bкола\b|\b(?:coca[- ]?cola|coolcola|cola)\b', name)) and not re.search(
            r'конфет|мармелад|шоколад|морожен|жевател', name + ' ' + category)
    if kind == 'potato_chips':
        return bool(re.search(r'\bчипс\w*\b', name) and re.search(r'картофел', name)) and all(
            stem not in normalized(query) or stem in name for stem in ('сметан', 'зелень'))
    if kind == 'milk':
        return bool(re.search(r'\bмолок[оа]\b', name)) and not re.search(
            r'растительн|миндаль|кокос|овсян|соев|сухое|сгущенн', name)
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
