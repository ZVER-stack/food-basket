import pytest
from foodai.services.matching import matches_ingredient, can_select_without_model
from foodai.agents.basket import BasketAgent
from foodai.services.llm import MockLLM


@pytest.mark.parametrize('query,good,bad', [
    ('яйца', 'Яйцо куриное С1, 10 шт', 'Перепелиное яйцо, 20 шт'),
    ('сыр', 'Сыр Гауда 200 г', 'Сырный соус 200 г'),
    ('сыр', 'Сыр Голландский', 'Сыр Тофу классический соевый'),
    ('сыр', 'Сыр Гауда', 'Плавленый сыр шоколадный'),
    ('колбаса', 'Колбаса Докторская', 'Колбаса шоколадная веган'),
    ('куриная грудка', 'Филе грудки цыпленка охлажденное', 'Куриная грудка гриль с гречкой'),
    ('куриная грудка', 'Грудка куриная охлажденная', 'Шницель куриный рубленый из филе грудки'),
    ('гречка', 'Крупа гречневая ядрица', 'Крупа Славянская гречневая+ржаная'),
])
def test_basic_identity(query, good, bad):
    assert can_select_without_model(query)
    assert matches_ingredient(query, good)
    assert not matches_ingredient(query, bad)


def test_partial_model_baskets_are_completed_locally(catalog):
    agent = BasketAgent(catalog, MockLLM())
    state = {'zone_id': 'msk_center', 'requirements': [
        {'id': 'e', 'query': 'яйца', 'quantity': '10', 'unit': 'pcs'}],
        'baskets': [{'storefront_id': catalog.storefronts('msk_center')[0], 'lines': []}]}
    agent.include_all_storefronts(state)
    assert any(b['complete'] for b in state['baskets'])
    assert state['comparison']['winner']
