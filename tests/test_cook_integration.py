from dataclasses import replace
from foodai.application import MODES
from foodai.bootstrap import build
from foodai.config import Settings
from foodai.agents.cook import RECIPE, DETAILS, REVISE


async def test_cook_uses_shared_zone_and_persists_recipe_controls(tmp_path):
    settings = replace(Settings.load(), llm_mode='mock', catalog_path='fixtures/catalog.json',
                       database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    await app.handle(12, '/start')
    await app.handle(12, 'msk_center')
    await app.handle(12, MODES['cook'])
    first = await app.handle(12, 'Хочу жареный рис с яйцом и морковью на 4 порции. Дома: 150 г риса, 4 яйца и 1 морковка.')
    assert first.status in ('ok', 'partial')
    assert first.structured['recipe']['portions'] == 4
    assert first.structured['address_resolution']['zone_ids'] == ['msk_center']
    assert set(first.structured['address_resolution']['storefront_ids']) == set(app.addresses.catalog.storefronts('msk_center'))
    assert RECIPE in first.buttons and DETAILS in first.buttons
    recipe = await app.handle(12, RECIPE)
    assert 'Ингредиенты' in recipe.text and '4 порц.' in recipe.text
    details = await app.handle(12, DETAILS)
    assert 'Товары и цены' in details.text
    assert (await app.handle(12, REVISE)).status == 'need_clarification'
    next_result = await app.handle(12, 'Теперь на 2 порции')
    assert next_result.structured['recipe']['portions'] == 2
    await app.handle(12, '/menu')
    await app.handle(12, MODES['cook'])
    assert '2 порц.' in (await app.handle(12, '/recipe')).text
    await app.handle(12, 'Изменить адрес')
    assert not app.storage.get(12).get('agent_states')


async def test_pancakes_keep_flour_and_same_recipe_after_milk_clarification(tmp_path):
    settings = replace(Settings.load(), llm_mode='mock', catalog_path='fixtures/catalog.json',
                       database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    await app.handle(12, 'msk_center')
    await app.handle(12, MODES['cook'])
    first = await app.handle(12, 'Хочу блины на 2 порции. Дома полбанки молока, 2 яйца, 200 г муки.')
    assert first.structured['recipe']['name'] == 'Блины на молоке'
    assert any(p['ingredient'] == 'мука пшеничная' and p['quantity'] == 200 for p in first.structured['pantry'])
    assert 'молоко' in first.structured['deficits']['unknown_quantities']
    second = await app.handle(12, 'Молока 250 мл')
    assert second.structured['recipe']['ingredients'] == first.structured['recipe']['ingredients']
    assert not any(i['ingredient'] in ('молоко', 'мука пшеничная') for i in second.structured['deficits']['deficits'])
    third = await app.handle(12, 'Теперь на 4 порции')
    assert third.structured['recipe']['portions'] == 4
    assert any(i['ingredient'] == 'мука пшеничная' and i['quantity'] == 100 for i in third.structured['deficits']['deficits'])


async def test_cook_excluded_ingredients_persist_and_invalid_model_recipe_rejected(tmp_path):
    from recipe_bot.models import Ingredient, Recipe
    settings = replace(Settings.load(), llm_mode='mock', catalog_path='fixtures/catalog.json',
                       database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    class BadGenerator:
        def generate(self, *args, **kwargs):
            return [Recipe('Омлет', 'Быстро', kwargs['portions'], 15, ('плита',),
                           (Ingredient('яйцо', 2, 'pcs'),), ('Смешать', 'Жарить', 'Подать'))]
    app.agents['cook'].generator = BadGenerator()
    await app.handle(12, 'msk_center')
    await app.handle(12, MODES['cook'])
    for text in ['Дома: 200 г курицы, 300 г картошки, 2 яйца. Что приготовить на 2 порции за 20 минут? Без духовки, не ем яйца.',
                 'Теперь без курицы']:
        result = await app.handle(12, text)
        assert result.status == 'need_clarification'
        assert not result.structured.get('recipe')
        assert 'яйцо' in app.storage.get(12)['agent_states']['cook']['avoid']


async def test_empty_pantry_portions_and_new_dish_without_eggs(tmp_path):
    settings = replace(Settings.load(), llm_mode='mock', catalog_path='fixtures/catalog.json',
                       database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    await app.handle(12, 'msk_center')
    await app.handle(12, MODES['cook'])
    first = await app.handle(12, 'Дома ничего нет. Хочу омлет на 3 порции, без духовки.')
    assert first.structured['recipe']['name'] == 'Омлет с молоком'
    second = await app.handle(12, 'Теперь на 1 порцию')
    assert second.structured['recipe']['portions'] == 1
    assert second.structured['pantry'] == []
    third = await app.handle(12, 'Не хочу яйца, предложи другое блюдо')
    assert 'яйцо' in app.storage.get(12)['agent_states']['cook']['avoid']
    assert all(i['ingredient'] != 'яйцо' for i in third.structured.get('recipe', {}).get('ingredients', []))
    fourth = await app.handle(12, 'Теперь яйца можно, хочу омлет на 2 порции')
    assert fourth.structured['recipe']['name'] == 'Омлет с молоком'
    assert fourth.structured['recipe']['portions'] == 2
    assert 'яйцо' not in app.storage.get(12)['agent_states']['cook']['avoid']


async def test_pantry_addition_removal_and_sugarless_requested_dish(tmp_path):
    settings = replace(Settings.load(), llm_mode='mock', catalog_path='fixtures/catalog.json',
                       database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    await app.handle(12, 'msk_center')
    await app.handle(12, MODES['cook'])
    await app.handle(12, 'Дома 200 г риса, 2 яйца и 100 г моркови. Хочу жареный рис с яйцом и морковью на 4 порции')
    await app.handle(12, 'Дома нашлось ещё 50 г риса')
    state = app.storage.get(12)['agent_states']['cook']
    assert next(p['quantity'] for p in state['pantry'] if p['ingredient']=='рис') == 250
    await app.handle(12, 'Риса осталось всего 100 г')
    state = app.storage.get(12)['agent_states']['cook']
    assert next(p['quantity'] for p in state['pantry'] if p['ingredient']=='рис') == 100
    await app.handle(12, 'Риса больше нет')
    state = app.storage.get(12)['agent_states']['cook']
    assert not any(p['ingredient']=='рис' for p in state['pantry'])
    result = await app.handle(12, 'Хочу блины на 2 порции, дома есть 250 мл молока, 2 яйца и 200 г муки. Не ем сахар.')
    assert result.structured['recipe']['name'] == 'Блины без сахара'
    assert all(i['ingredient'] != 'сахар' for i in result.structured['recipe']['ingredients'])
