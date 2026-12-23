import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from foodai.application import MODES
from foodai.bootstrap import build
from foodai.config import Settings
from foodai.agents.unified_meal import ingredient_for, locally_understood
from foodai.services.meal_catalog import calculate_baskets
from foodai.services.meal_demo_model import DemoModel


async def test_meal_is_available_in_common_bot_and_reuses_verified_selected_zone(tmp_path):
    root = Path(__file__).parents[1]
    sample = json.loads((root / 'fixtures/retail_msk_center.json').read_text(encoding='utf-8'))
    products = []
    for row in sample['products']:
        product = {key: value for key, value in row.items() if key not in ('ingredient_id', 'state', 'ingredient_name', 'tags')}
        product['nutrition_source'] = 'product' if row.get('nutrition_per') == '100_g' else 'unknown'
        products.append(product)
    stores = {p['storefront_id']: p['service'] for p in products}
    path = tmp_path / 'catalog.json'
    path.write_text(json.dumps({'demo': False, 'products': products, 'coverage': [
        {'zone_id': 'msk_center', 'storefront_id': store, 'service': service, 'status': 'complete'}
        for store, service in stores.items()]}), encoding='utf-8')
    settings = replace(Settings.load(), llm_mode='mock', catalog_path=str(path), database_path=str(tmp_path/'users.sqlite'), zones_path='', geojson_path='')
    app = build(settings)
    await app.handle(17, 'msk_center')
    app.storage.save(19, {'mode': 'meal_plan', 'zone_id': 'msk_center'})
    unsupported = await app.handle(19, 'Составь рацион на 3 дня, 2200 ккал, бюджет 3000 руб.')
    assert unsupported.status == 'need_clarification' and 'один день' in unsupported.text
    start = await app.handle(17, MODES['meal_plan'])
    assert 'КБЖУ' in start.text
    assert 'все порции' in (await app.handle(17, '2200 ккал, белка не менее 140 г')).text
    assert 'от 1 до 8' in (await app.handle(17, '900 ₽')).text
    assert 'аэрогриль' in (await app.handle(17, '1')).text
    result = await app.handle(17, 'плита и аэрогриль')
    assert result.structured['profile']['equipment'] == ['плита', 'аэрогриль']
    assert 'Бюджет на день за все порции — 900 ₽' in result.text
    assert result.status in ('ok', 'partial') and result.structured.get('recipes')
    assert result.structured['zone_ids'] == ['msk_center']
    assert 'Цены на ' not in result.text
    for basket in result.structured['baskets']:
        for item in basket['items']:
            assert item['name'] in result.text
            assert f" · {item['sku']}" not in result.text
    assert 'Рецепты рациона' in result.buttons and 'Замена ингредиента' in result.buttons
    recipes = await app.handle(17, 'Рецепты рациона')
    assert recipes.status == 'ok' and 'Завтрак' in recipes.text
    assert 'Какой ингредиент' in (await app.handle(17, 'Замена ингредиента')).text
    updated = await app.handle(17, 'Убери геркулес')
    assert updated.structured.get('recipes')
    assert all(item['ingredient_id'] != 'oats' for recipe in updated.structured['recipes'] for item in recipe['ingredients'])
    app.agents['meal_plan'].settings = replace(settings, llm_mode='groq')
    from unittest.mock import patch
    with patch('foodai.agents.meal_plan.Groq', side_effect=AssertionError('Simple revision should not call Groq')):
        no_curds = await app.handle(17, 'Теперь без творога')
    assert no_curds.structured.get('recipes')
    assert 'cottage_cheese' in no_curds.structured['profile']['excluded']
    assert all(item['ingredient_id'] not in {'cottage_cheese','oats'} for recipe in no_curds.structured['recipes'] for item in recipe['ingredients'])
    after = {recipe['meal']: recipe for recipe in no_curds.structured['recipes']}
    for recipe in updated.structured['recipes']:
        if all(item['ingredient_id'] != 'cottage_cheese' for item in recipe['ingredients']):
            assert [{k: v for k, v in i.items() if k != 'name'} for i in after[recipe['meal']]['ingredients']] == [
                {k: v for k, v in i.items() if k != 'name'} for i in recipe['ingredients']]
    with patch('foodai.agents.meal_plan.Groq', side_effect=AssertionError('Explicit revision should not call Groq')):
        revised = await app.handle(17, 'Теперь бюджет 1100 ₽, белка не менее 130 г')
    assert revised.structured.get('recipes')
    profile = revised.structured['profile']
    assert profile['budget'] == 1100
    assert profile['targets']['protein'] == {'value': 130, 'mode': 'min'}
    assert profile['targets']['kcal'] == no_curds.structured['profile']['targets']['kcal']
    assert profile['excluded'] == no_curds.structured['profile']['excluded']
    assert profile['servings'] == no_curds.structured['profile']['servings']
    app.agents['meal_plan'].settings = replace(settings, llm_mode='mock')
    app.storage.save(18, {'mode': 'meal_plan', 'zone_id': 'msk_center'})
    capped = await app.handle(18, '2000ккал, белка не менее 80г, жиров не более 60г, 3 порции без рыбы до 1000р')
    assert capped.structured['profile']['servings'] == 3
    assert capped.structured['profile']['budget'] == 1000
    assert capped.status == 'partial'
    assert 'Превышение бюджета' in capped.text


def test_offline_fallback_only_accepts_supported_explicit_constraints():
    assert locally_understood('Тогда на один день, 2000 ккал, бюджет 1200 руб., без рыбы')
    assert locally_understood('Теперь без творога')
    assert not locally_understood('1800 ккал, веганский рацион')
    assert not locally_understood('1800 ккал, аллергия на орехи')


def test_local_meal_preserves_model_exclusions_written_in_russian():
    model = DemoModel(retail=True, available={'oats', 'rice', 'banana', 'cottage_cheese', 'chicken_breast', 'turkey_breast'})
    recipes = model.adaptive_menu({'excluded': ['рыба', 'творог'], 'allergies': ['курица'], 'equipment': ['плита']})
    assert recipes
    identifiers = {item['ingredient_id'] for recipe in recipes for item in recipe['ingredients']}
    assert 'turkey_breast' in identifiers
    assert identifiers.isdisjoint({'fish', 'cottage_cheese', 'chicken_breast'})


def test_meal_never_matches_prepared_or_flavoured_product_as_raw_ingredient(catalog):
    original = next(iter(catalog.products.values()))
    tomato = replace(original, name='Томаты Черри, 250 г', category='Овощи', package_unit='g', package_qty=Decimal(250))
    assert ingredient_for(tomato)[0] == 'tomato'
    assert ingredient_for(replace(tomato, name='Томаты Pomi протертые')) is None
    assert ingredient_for(replace(tomato, name='Творог детский с бананом')) is None


def test_meal_prices_weighted_products_by_actual_weight():
    offer = {'ingredient_id':'tomato', 'state':'raw', 'package_unit':'g','package_qty':1000,
             'price_basis':'kg','price_rub':200,'sku':'tomato','storefront_id':'vkusvill:msk_center', 'name':'Помидоры'}
    items = [{'ingredient_id':'tomato','state':'raw','unit':'g','quantity':350}]
    result = calculate_baskets(items, [offer], [offer['storefront_id']])[0]
    assert result['total_rub'] == 70 and result['items'][0]['packages'] == 0.35
