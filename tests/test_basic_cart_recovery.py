import pytest
import json
from pathlib import Path
from dataclasses import replace
from decimal import Decimal
from foodai.services.matching import matches_ingredient, can_select_without_model
from foodai.agents.basket import BasketAgent
from foodai.services.llm import MockLLM
from foodai.services.catalog import Catalog


@pytest.mark.parametrize('query,good,bad', [
    ('яйца', 'Яйцо куриное С1, 10 шт', 'Перепелиное яйцо, 20 шт'),
    ('сыр', 'Сыр Гауда 200 г', 'Сырный соус 200 г'),
    ('сыр', 'Сыр Гауда 200 г', 'Сухарики ржаные «3 корочки» сёмга и сыр'),
    ('сыр', 'Сыр Гауда 200 г', 'Вкусный арахис в глазури Микс 1кг - Краб, Мексикано, Сыр'),
    ('макароны', 'Макароны Barilla Пенне 450 г', 'Приправа «Паста карбонара по-итальянски»'),
    ('макароны', 'Спагетти 400 г', 'Лапша быстрого приготовления Роллтон Домашний бульон с курицей'),
    ('макароны', 'Макароны Makfa витки, 400 г', 'Макарон «Кленовый пекан» в наборе, кафе'),
    ('кола без сахара', 'Добрый Кола без сахара, 1,5 л', 'Кола Черноголовка Dragon Fruit, без сахара, 1,5 л'),
    ('обезжиренного молока', 'Молоко Viola питьевое UHT 0,05%, 971 мл', 'Молоко Вологжанка 3,2%, 1 л'),
    ('молоко обезжиренное', 'Молоко 0,5% Parmalat Dietalat', 'Йогурт питьевой обезжиренный 0,5%'),
    ('молоко 0,5%', 'Молоко безлактозное 0,5%', 'Молоко 0,05%'),
    ('молоко до 1,5%', 'Молоко 1,5%, 1 л', 'Молоко 1,5–3,2%, 1 л'),
    ('молоко безлактозное обезжиренное', 'Молоко без лактозы 0,05%', 'Молоко 0,5%'),
    ('сыр', 'Сыр Голландский', 'Сыр Тофу классический соевый'),
    ('сыр', 'Сыр Гауда', 'Плавленый сыр шоколадный'),
    ('колбаса', 'Колбаса Докторская', 'Колбаса шоколадная веган'),
    ('куриная грудка', 'Филе грудки цыпленка охлажденное', 'Куриная грудка гриль с гречкой'),
    ('куриная грудка', 'Грудка куриная охлажденная', 'Шницель куриный рубленый из филе грудки'),
    ('куриная грудка', 'Филе грудки куриной охлажденное', 'Сосиски из филе грудки куриной с цукини Ozon fresh, 240 г'),
    ('куриная грудка', 'Филе куриной грудки охлажденное', 'Филе куриной грудки с прованскими травами 182 г, Ozon fresh'),
    ('гречка', 'Крупа гречневая ядрица', 'Крупа Славянская гречневая+ржаная'),
    ('бананы', 'Бананы, 1 кг', 'Мармелад жевательный бананы'),
    ('бананы', 'Из Эквадора: Бананы, 4 шт.', 'Творог детский Яблоко-банан'),
    ('бананы', 'Бананы', 'Гранола протеиновая RawLife кокос и банан'),
    ('хлеб', 'Хлеб пшеничный, 400 г', 'Сухари панировочные из хлеба'),
    ('хлеб', 'Мини-чиабатта 130 г', 'Лаваш Армянский «Нижегородский хлеб»'),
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


def test_removal_is_exact_and_keeps_ambiguous_requests_for_interpretation():
    draft = [{'id': 'm', 'query': 'молоко'}, {'id': 's', 'query': 'колбаса'}]
    assert BasketAgent.removal_reply('убери колбасу!', draft) == [draft[0]]
    assert BasketAgent.removal_reply('убери молоко и колбасу', draft) == []
    assert BasketAgent.removal_reply('убери молоко и добавь яйца', draft) is None
    assert BasketAgent.removal_reply('убери хлеб', draft) == draft


def test_cart_natural_edits_preserve_unmentioned_items():
    draft = [{'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'},
             {'id': 'g', 'query': 'гречка', 'quantity': '500', 'unit': 'g'},
             {'id': 'h', 'query': 'хлеб', 'quantity': '1', 'unit': 'pack'}]
    added = BasketAgent.addition_reply('добавь ещё 0,5 л молока', draft)
    assert added == [draft[0] | {'quantity': '1500.0'}]
    assert BasketAgent.quantity_reply('молока теперь 3 литра', draft) == [draft[0] | {'quantity': '3000'}]
    assert BasketAgent.removal_reply('хлеба не надо', draft) == draft[:2]
    assert BasketAgent.replacement_reply('замени гречку на рис', draft) == [draft[0], draft[1] | {'query': 'рис'}, draft[2]]


def test_half_quantities_and_common_product_cases_are_read_locally():
    rows = BasketAgent.explicit_list('полкило сыра и две пачки макарон и пол-литра молока')
    assert [(r['query'], Decimal(r['quantity']), r['unit']) for r in rows] == [
        ('сыр', Decimal(500), 'g'), ('макароны', Decimal(2), 'pack'), ('молоко', Decimal(500), 'ml')]
    assert BasketAgent.explicit_list('1 кг куриной грудки')[0]['query'] == 'куриная грудка'


def test_milk_fat_preference_and_followup_keep_quantity_and_lactose():
    row = BasketAgent.explicit_list('Купи литр обезжиренного молока')[0]
    assert row['query'] == 'молоко обезжиренное' and Decimal(row['quantity']) == 1000
    draft = [{'id': 'm', 'query': 'молоко безлактозное 3.2%', 'quantity': '1000', 'unit': 'ml', 'required_terms': ['3.2%']}]
    update = BasketAgent.milk_fat_reply('молоко обезжиренное', draft)[0]
    assert update['query'] == 'молоко безлактозное обезжиренное'
    assert update['quantity'] == '1000' and update['required_terms'] == []
    assert BasketAgent.quantity_reply('молока теперь 2 литра', [update])[0]['query'] == update['query']
    added = BasketAgent.addition_reply('добавь ещё литр молока', [update])
    assert len(added) == 1 and added[0]['query'] == update['query'] and Decimal(added[0]['quantity']) == 2000
    assert not matches_ingredient(row['query'], 'Молоко питьевое, 1 л')
    assert not matches_ingredient(row['query'], 'Ряженка из молока 0,5%')


async def test_milk_basket_rejects_high_fat_even_if_cheaper(catalog):
    base = catalog.products[('samokat:msk_center', 'msk_center', 'samokat_milk')]
    for sku, name, price in (('regular_milk', 'Молоко 3,2% 1 л', '30'),
                             ('skim_milk', 'Молоко 0,5% 1 л', '100'),
                             ('fat_free_yogurt', 'Йогурт питьевой 0,1% из молока', '20')):
        product = replace(base, sku=sku, name=name, price_rub=Decimal(price))
        catalog.products[(product.storefront_id, product.zone_id, sku)] = product
        catalog.by_zone[product.zone_id].append(product)
    agent = BasketAgent(catalog, MockLLM())
    context = {'zone_id': 'msk_center'}
    result = await agent.run('обезжиренное молоко', context)
    assert result.status == 'need_clarification'
    result = await agent.run('1 литр', context)
    assert result.structured['comparison']['winner'] == base.storefront_id
    lines = result.structured['comparison']['full'][0]['lines']
    assert [line['sku'] for line in lines] == ['skim_milk']
    result = await agent.run('молоко 0,05%', context)
    assert not result.structured['comparison']['full']


def test_model_cannot_drop_user_milk_fat_constraint(catalog):
    state = {'_turn_milk_query': 'молоко обезжиренное', '_allow_replace': True}
    agent = BasketAgent(catalog, MockLLM())
    result = agent._execute('set_requirements', {'replace_all': True, 'items': [
        {'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml', 'required_terms': ['3,2%']},
        {'id': 'other', 'query': 'камамбер', 'quantity': '200', 'unit': 'g'},
    ]}, state, 'msk_center', {})
    milk = result['requirements'][0]
    assert milk['query'] == 'молоко обезжиренное' and milk['required_terms'] == []


def test_replacement_merges_existing_ingredient_and_relative_quantity_preserves_variety():
    draft = [{'id':'milk','query':'молоко безлактозное','quantity':'2500','unit':'ml'},
             {'id':'gr','query':'гречка','quantity':'500','unit':'g'},
             {'id':'rice','query':'рис','quantity':'1000','unit':'g'}]
    replaced = BasketAgent.replacement_reply('Замени гречку на рис', draft)
    assert replaced == [draft[0], draft[2] | {'quantity':'1500'}]
    halved = BasketAgent.quantity_reply('Уменьши молоко вдвое', replaced)
    assert halved[0]['query'] == 'молоко безлактозное' and Decimal(halved[0]['quantity']) == 1250


async def test_variable_weight_banana_package_uses_minimum_for_required_weight(tmp_path):
    source = Path(__file__).parents[1] / 'fixtures' / 'catalog.json'
    data = json.loads(source.read_text(encoding='utf-8'))
    product = next(p for p in data['products'] if p['sku'] == 'samokat_milk' and p['zone_id'] == 'msk_center')
    product.update(name='Из Эквадора: Бананы, 4 шт., 400-900 г', package_qty='900',
                   package_unit='g', price_rub='189')
    path = tmp_path / 'catalog.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    agent = BasketAgent(Catalog(path), MockLLM())
    result = await agent.run('бананы 1 кг', {'zone_id': 'msk_center'})
    line = result.structured['comparison']['full'][0]['lines'][0]
    assert line['packages'] == 3 and line['subtotal'] == '567'
    assert '400 г–900 г' in result.text


def test_raw_breast_rejects_delicatessen_even_when_name_looks_like_fillet():
    assert not matches_ingredient('куриная грудка',
        'Филе куриной грудки с оливковым маслом 182 г, Ozon fresh',
        'ПРОДУКТЫ > Колбасы и деликатесы')
    assert matches_ingredient('куриная грудка', 'Филе куриной грудки охлажденное',
        'ПРОДУКТЫ > Мясо и птица')
    assert not matches_ingredient('куриная грудка',
        'Смесь приправ Maggi На второе для нежного филе куриной грудки с томатами и базиликом, 29,8 г')


def test_brand_does_not_erase_chip_flavour_or_product_type():
    query = 'lays сметана и зелень'
    assert matches_ingredient(query, "Чипсы картофельные Lay's Сметана и зелень")
    assert not matches_ingredient(query, "Чипсы картофельные Lay's Из печи Сливочный сыр-Зелень, 81 г")
    assert not matches_ingredient(query, "Соус Lay's Сметана и зелень")


def test_remove_generic_cola_matches_unique_sugar_free_request():
    draft = [{'id': 'c', 'query': 'кола без сахара'}, {'id': 'm', 'query': 'молоко'}]
    assert BasketAgent.removal_reply('убери колу', draft) == [draft[1]]
    assert BasketAgent.removal_reply('убери колу', draft + [{'id': 'c2', 'query': 'кола zero'}]) is None


def test_empty_store_is_not_presented_as_a_zero_ruble_basket(catalog):
    state = {'zone_id': 'msk_center', 'requirements': [
        {'id': 'chips', 'query': 'чипсы', 'quantity': '3', 'unit': 'pack'}]}
    result = BasketAgent(catalog, MockLLM()).render(state, [])
    assert 'подходящие товары не найдены' in result.text
    assert '— 0 ₽' not in result.text
    assert 'Стоимость доставки' not in result.text


@pytest.mark.parametrize('brand', [None, 'ExpensiveBrand'])
def test_model_selection_cannot_overpay_for_basic_item_or_lose_brand(catalog, brand):
    base = catalog.products[('samokat:msk_center', 'msk_center', 'samokat_milk')]
    expensive = replace(base, sku='expensive_milk', price_rub=Decimal('999'), brand='ExpensiveBrand')
    catalog.products[(expensive.storefront_id, expensive.zone_id, expensive.sku)] = expensive
    catalog.by_zone[expensive.zone_id].append(expensive)
    req = {'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}
    if brand:
        req['brand'] = brand
    state = {'zone_id': 'msk_center', 'requirements': [req], 'baskets': [
        {'storefront_id': base.storefront_id, 'lines': [
            {'sku': expensive.sku, 'requirement_ids': ['m']}]}]}
    BasketAgent(catalog, MockLLM()).include_all_storefronts(state)
    basket = next(b for b in state['baskets'] if b['storefront_id'] == base.storefront_id)
    assert basket['lines'][0]['sku'] == (expensive.sku if brand else base.sku)
