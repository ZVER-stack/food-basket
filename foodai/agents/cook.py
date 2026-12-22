"""Connect the team's recipe agent to the common catalog and user session."""
from functools import lru_cache
from pathlib import Path
import sys

from foodai.models import AgentResult
from foodai.presentation import store_name, package_size

# The standalone agent also has its own entry point and test suite.
recipe_root = Path(__file__).resolve().parents[2] / 'agents' / 'recipe_bot'
if str(recipe_root) not in sys.path:
    sys.path.insert(0, str(recipe_root))

from recipe_bot.agents.cook import CookAgent, nutrition_summary, render_basket_details
from recipe_bot.services.catalog import Catalog as RecipeCatalog
from recipe_bot.services.llm import GroqRecipeGenerator, RuleBasedRecipeGenerator
from recipe_bot.models import Product as RecipeProduct


RECIPE = '📖 Рецепт'
DETAILS = '📋 Товары и цены'
REVISE = 'Изменить блюдо'
BUTTONS = [RECIPE, DETAILS, REVISE, 'Главное меню', 'Изменить адрес']


class UnifiedCookAgent:
    def __init__(self, catalog, settings):
        self.catalog = catalog
        self.generator = (GroqRecipeGenerator(settings.groq_api_key, model=settings.model_name,
                          base_url=settings.groq_base_url) if settings.llm_mode == 'groq' and settings.groq_api_key
                          else RuleBasedRecipeGenerator())

    @lru_cache(maxsize=2)
    def _zone_agent(self, zone):
        stores = set(self.catalog.storefronts(zone))
        products = (RecipeProduct(sku=p.sku, service=store_name(p.storefront_id, p.service),
                    storefront_id=p.storefront_id, zone_id=p.zone_id, name=p.name,
                    package_qty=float(p.package_qty), package_unit=p.package_unit,
                    price_rub=float(p.price_rub), available=p.available, brand=p.brand,
                    category=p.category, captured_at=p.captured_at, product_url=p.product_url, price_basis=p.price_basis)
                    for p in self.catalog.by_zone[zone] if p.storefront_id in stores and p.available is True)
        catalog = RecipeCatalog(products, address={'kind': 'multi_snapshot'},
                                notice='Цены из выгрузок, без доставки.')
        return CookAgent(catalog, recipe_generator=self.generator)

    async def run(self, text, context):
        session = context.setdefault('agent_state', {})
        previous = session.get('last_result', {})
        if text == REVISE:
            return AgentResult('Напишите, что изменить. Например, «Теперь на 4 порции».', 'need_clarification', buttons=BUTTONS)
        if text in (RECIPE, DETAILS, '/recipe', '/basket'):
            recipe = previous.get('recipe')
            if not recipe:
                return AgentResult('Сначала напишите, что хотите приготовить.', 'need_clarification')
            if text in (DETAILS, '/basket'):
                comparison = previous['comparison']
                answer = render_basket_details(comparison) if previous['deficits']['deficits'] else 'Все ингредиенты есть дома.'
            else:
                ingredients = '\n'.join(f"• {i['ingredient']} — {package_size(i['quantity'], i['unit'])}" for i in recipe['ingredients'])
                steps = '\n'.join(f'{index}. {step}' for index, step in enumerate(recipe['steps'], 1))
                answer = f"🍳 {recipe['name']}\n{recipe['portions']} порц. · {recipe['time_minutes']} мин\n\nИнгредиенты\n{ingredients}\n\n{steps}\n\n{nutrition_summary(previous['nutrition'])}"
            return AgentResult(answer, 'ok', previous, BUTTONS)
        zone = context['zone_id']
        result = await self._zone_agent(zone).run(text, {'cook_session': session,
            'zone_ids': [zone], 'resolved_storefronts': self.catalog.storefronts(zone)})
        if result['structured'].get('recipe'):
            result['buttons'] = BUTTONS
        if self.catalog.demo:
            result['text'] = 'ТЕСТОВЫЕ цены и товары.\n' + result['text']
        return result
