"""Connect the meal planner to the common ten-zone catalog and Telegram session."""
from collections import defaultdict
from functools import lru_cache
import re

from foodai.agents import meal_plan
from foodai.models import AgentResult, jsonable
from foodai.services.matching import matches_ingredient, normalized
from foodai.services.meal_demo_model import DemoModel
from foodai.services.meal_form import QUESTIONS, meal_request, parse_answer
from foodai.services.meal_nutrition import BASIS, NUTRIENTS, get_reference_nutrition
from foodai.services.meal_validation import EXCLUSION_PATTERNS, RUBLE_UNIT


INGREDIENTS = (
    ('oats', 'овсяные хлопья', 'dry', r'^(?:хлопья овсян|овсяные хлопья|геркулес|овсянка)'),
    ('rice', 'рис', 'dry', r'^(?:рис\b|крупа рисов)'),
    ('buckwheat', 'гречка', 'dry', r'^(?:гречк|гречневая крупа|крупа гречнев|ядрица)'),
    ('cottage_cheese', 'творог', 'ready', r'^(?:творог\b|творог натуральный)'),
    ('tomato', 'помидоры томаты', 'raw', r'^(?:томаты\b|томат\b|помидоры\b)'),
    ('turkey_breast', 'филе грудки индейки', 'raw', r'^(?:филе грудки индей|грудка индей|филе индей)'),
    ('chicken_breast', 'куриная грудка', 'raw', r'^(?:филе (?:курин|грудк|цыплен)|грудка курин|куриная грудка)'),
    ('banana', 'бананы', 'raw', r'^(?:из [^:]+:\s*)?банан(?:ы|а)?\b'),
    ('sunflower_oil', 'масло подсолнечное', 'ready', r'^масло подсолнечное\b'),
)
EXCLUDED = re.compile(r'готовая еда|детское питание|корм|маринад|копчен|жарен|обжар|су[ -]?вид|варен|отвар|тушен|соус|десерт|печенье|сухар|суп|смесь|ассорти|протерт|консерв|вялен|сушен|порошок|для собак|для кошек')


def ingredient_for(product):
    name = normalized(product.name)
    if product.package_unit not in ('g', 'ml') or EXCLUDED.search(name + ' ' + normalized(product.category)):
        return None
    for code, label, state, pattern in INGREDIENTS:
        if not re.search(pattern, name):
            continue
        if code in ('rice', 'buckwheat', 'cottage_cheese', 'banana', 'chicken_breast') and not matches_ingredient(label, product.name, product.category):
            continue
        if code in ('rice', 'buckwheat') and re.search(r'\bс\b|овощ|кукуруз|эдамаме|гриб|заморож|\bзам\b|готов', name):
            continue
        if code == 'turkey_breast' and (not re.search(r'грудк', name) or re.search(r'фарш|котлет|стейк|спец|прян|гриль|бедр|слайс|нарезк|мрамор', name)):
            continue
        if code == 'oats' and re.search(r'молок|фрукт|ягод|шоколад|банан|сахар|мед|рисов|гречнев|пшенич|ржан|протеин', name):
            continue
        if code == 'cottage_cheese' and (product.package_unit != 'g' or re.search(r'детск|творожок|агуш|фрутонян|месяц', name)):
            continue
        if code == 'sunflower_oil' and re.search(r'оливков|рапсов|льнян|трюфел|чеснок|перец|спец', name):
            continue
        return code, label, state
    return None


def locally_understood(text):
    """Only use a local menu after a provider failure for explicit, supported requests."""
    quantity = r'\d+(?:[.,]\d+)?'
    exclusion = '|'.join(EXCLUSION_PATTERNS.values()) + r'|духовк\w*'
    patterns = (
        r'(?:тогда\s+)?(?:на\s+)?(?:один|1)\s+день',
        rf'(?:(?:не менее|не более|до|от)\s+)?{quantity}\s*ккал(?:\s+в день)?',
        rf'(?:бел(?:ки|ка|ок|ков)|жир(?:ы|а|ов)?|углевод(?:ы|ов|а)?)\s+(?:(?:не менее|не более|до|от)\s+)?{quantity}\s*г',
        rf'(?:теперь\s+)?(?:бюджет\s+)?(?:(?:до|не более)\s+)?{quantity}\s*{RUBLE_UNIT}',
        rf'(?:только\s+|теперь\s+|на\s+)?{quantity}\s+порци\w*',
        rf'(?:теперь\s+)?(?:без|убери|исключи|не ем)\s+(?:{exclusion})',
        r'плита', r'до\s+\d+\s+минут\w*',
    )
    parts = [part.strip(' .!?') for part in re.split(r'[,;](?!\d)', normalized(text))]
    return bool(parts) and all(any(re.fullmatch(pattern, part) for pattern in patterns) for part in parts)


class UnifiedMealAgent:
    def __init__(self, catalog, settings):
        self.catalog = catalog
        self.settings = settings

    @lru_cache(maxsize=2)
    def offers(self, zone):
        groups = defaultdict(list)
        allowed = set(self.catalog.storefronts(zone))
        for product in self.catalog.by_zone[zone]:
            if product.available is not True or product.storefront_id not in allowed:
                continue
            identity = ingredient_for(product)
            if identity is None:
                continue
            code, label, state = identity
            row = self.catalog.get_product_details(product.sku, product.storefront_id, zone)
            row.update(ingredient_id=code, ingredient_name=label, state=state, tags=[])
            if row.get('nutrition_source') not in ('product', 'reference') or row.get('nutrition_per') != BASIS.get(product.package_unit):
                row.update(nutrition_per='unknown', **dict.fromkeys(NUTRIENTS))
            groups[(product.storefront_id, code, state, product.package_unit)].append(row)
        offers = []
        known_by_store, available_by_store = defaultdict(set), defaultdict(set)
        for rows in groups.values():
            verified = [row for row in rows if all(row.get(key) is not None for key in NUTRIENTS)]
            # Prefer products that can actually substantiate the requested macros.
            offers.extend(verified or rows)
            first = rows[0]
            key = first['ingredient_id'], first['state'], first['package_unit']
            store = first['storefront_id']
            available_by_store[store].add(key)
            reference = get_reference_nutrition(key[0], key[1])
            if verified or reference and reference['nutrition_per'] == BASIS.get(key[2]):
                known_by_store[store].add(key)
        if not available_by_store:
            return []
        # A proposed menu must be purchasable in a single store. Select the
        # largest verified ingredient set, then compare the same menu everywhere.
        anchor = max(available_by_store, key=lambda store: (len(known_by_store[store]), len(available_by_store[store]), store))
        keys = known_by_store[anchor] or available_by_store[anchor]
        return sorted((p for p in offers if (p['ingredient_id'], p['state'], p['package_unit']) in keys),
                      key=lambda p: (p['ingredient_id'], p['storefront_id'], float(p['price_rub']), p['sku']))

    @staticmethod
    def start_form(session):
        session['meal_answers'] = {}
        return AgentResult(QUESTIONS['goals'], 'ok', buttons=['Главное меню', 'Изменить адрес'])

    async def run(self, text, context):
        session = context.setdefault('agent_state', {})
        previous = session.get('previous', {})
        navigation = ['Главное меню', 'Изменить адрес']
        buttons = ['Рецепты рациона', 'Замена ингредиента', *navigation]
        form = {}
        if 'meal_answers' in session:
            answers = session['meal_answers']
            field = next(field for field in QUESTIONS if field not in answers)
            answer = parse_answer(field, text)
            if answer is None:
                return AgentResult(QUESTIONS[field], 'need_clarification', buttons=navigation)
            answers[field] = answer
            if field != 'equipment':
                next_field = next(field for field in QUESTIONS if field not in answers)
                return AgentResult(QUESTIONS[next_field], 'ok', buttons=navigation)
            text, form = meal_request(session.pop('meal_answers'))
            previous = {}
        elif text in ('Рецепты рациона', 'Рецепты'):
            recipes = previous.get('recipes', [])
            if not recipes:
                return AgentResult('Сначала попросите составить рацион.', 'need_clarification')
            return AgentResult('\n\n'.join(meal_plan.format_recipe(recipe) for recipe in recipes), 'ok', buttons=buttons)
        elif text == 'Замена ингредиента':
            if not previous.get('recipes'):
                return AgentResult('Сначала попросите составить рацион.', 'need_clarification')
            return AgentResult('Какой ингредиент убрать? Например: «Убери овсянку».', 'ok', buttons=buttons)
        elif text == 'Изменить запрос':
            return AgentResult('Напишите, что изменить: цель, бюджет, количество порций или блюдо.', 'need_clarification', buttons=buttons)
        zone = context['zone_id']
        offers = self.offers(zone)
        available = {offer['ingredient_id'] for offer in offers if offer['package_unit'] == 'g'}
        local_revision = bool(previous.get('profile') and locally_understood(text))
        model = DemoModel(retail=True, available=available) if self.settings.llm_mode == 'mock' or local_revision else None
        request = {'products': offers, 'zone_ids': [zone],
            'storefront_ids': self.catalog.storefronts(zone), 'previous': previous,
            'demo': self.catalog.demo, 'model': model, 'meal_form': form}
        result = await meal_plan.run(text, request)
        if local_revision and self.settings.llm_mode == 'groq' and not result['structured'].get('recipes'):
            result = await meal_plan.run(text, {**request, 'model': None})
        if model is None and result['status'] in ('error', 'partial', 'need_clarification') and not result['structured'].get('recipes') and locally_understood(text):
            fallback = await meal_plan.run(text, {**request, 'model': DemoModel(retail=True, available=available)})
            if fallback['structured'].get('recipes'):
                result = fallback
        if result['structured'].get('recipes') or result['structured'].get('profile'):
            session['previous'] = jsonable(result['structured'])
        has_recipes = result['structured'].get('recipes') or previous.get('recipes')
        result['buttons'] = buttons if has_recipes else navigation
        budget = result['structured'].get('profile', {}).get('budget')
        if budget is not None and result['structured'].get('recipes'):
            result['text'] = f'Бюджет на день за все порции — {budget:g} ₽.\n\n' + result['text']
        return result
