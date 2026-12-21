import json
import pytest
from foodai.import_project_catalogs import zone_mapping
from foodai.agents.basket import BasketAgent
from foodai.services.llm import MockLLM
from foodai.services.pricing import calculate_basket, compare_stores


def test_missing_stores_are_compared_without_another_model_request(catalog):
    agent = BasketAgent(catalog, MockLLM())
    zone = 'msk_center'
    stores = catalog.storefronts(zone)
    reqs = [{'id': 'milk', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]
    state = {'zone_id': zone, 'requirements': reqs, 'baskets': [
        calculate_basket(reqs, [], stores[0], catalog, zone)]}
    agent.include_all_storefronts(state)
    assert {b['storefront_id'] for b in state['baskets']} == set(stores)
    assert len(state['baskets']) == len(stores)
    assert any(b['lines'] for b in state['baskets'][1:])
    agent.include_all_storefronts(state)
    assert len(state['baskets']) == len(stores)


def test_geographic_mapping_uses_house_point_and_rejects_outside(tmp_path):
    zones = tmp_path/'zones.json'
    zones.write_text(json.dumps({'features': [{'properties': {'zone_id': 'msk_center'},
        'geometry': {'type': 'Polygon', 'coordinates': [[[0,0],[2,0],[2,2],[0,2],[0,0]]]}}]}))
    houses = tmp_path/'houses.csv'
    houses.write_text('h3_index,address_lat,address_lon\ninside,1,1\noutside,3,3\n')
    assert zone_mapping(houses, zones) == {'inside': 'msk_center'}


@pytest.mark.asyncio
async def test_catalog_update_keeps_address_but_drops_stale_totals(app):
    await app.handle(123, 'msk_center')
    state = app.storage.get(123)
    state['basket_state'] = {'obsolete_total': 100}
    state['last_result'] = {'obsolete_total': 100}
    state['catalog_revision'] = 'old'
    app.storage.save(123, state)
    await app.handle(123, '/menu')
    saved = app.storage.get(123)
    assert saved['zone_id'] == 'msk_center'
    assert not saved.get('basket_state')
    assert not saved.get('last_result')
