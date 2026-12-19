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
