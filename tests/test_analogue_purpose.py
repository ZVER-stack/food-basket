from dataclasses import replace
from decimal import Decimal

import pytest

from test_macro_optimizer import macro_catalog
from foodai.models import jsonable
from dataclasses import asdict
from foodai.services.substitutions import admissibility
from foodai.services.macro_optimizer import candidate_allowed


@pytest.mark.parametrize(('original','query','candidate','category'),[
    ('Творог детский классический с 6 месяцев','Творог детский классический с 6 месяцев','Творог классический','Молочные продукты'),
    ('Творог детский с 6 месяцев','Творог детский с 6 месяцев','Творог детский с 8 месяцев','Молочные продукты'),
    ('Стейк Чак ролл, из мраморной говядины, охлаждённый','Стейк Чак ролл, из мраморной говядины, охлаждённый','Стейк из свинины, охлаждённый','Мясо'),
    ('Молоко безлактозное','Молоко','Молоко пастеризованное','Молочные продукты'),
    ('Хлеб безглютеновый','Хлеб','Хлеб пшеничный','Хлеб'),
    ('Филе минтая в панировке','Филе минтая в панировке','Филе минтая','Рыба'),
    ('Рисовые клецки Ozon fresh','Рисовые клецки Ozon fresh','Филе минтая Ozon fresh','Продукты'),
    ('Сметана Домик в деревне, 20%','Сметана Домик в деревне, 20%','Кефир Домик в деревне, 20%','Молочные продукты'),
    ('Йогурт без добавления сахара','Йогурт','Йогурт с сахаром','Молочные продукты'),
    ('Фарш из говядины и индейки','Фарш','Фарш из индейки','Мясо'),
    ('Фарш говяжий','Фарш','Фарш свино-говяжий','Мясо'),
    ('Йогурт клубника','Йогурт','Йогурт персик','Молочные продукты'),
    ('Творог President, 2%, из козьего молока','Творог','Творог Простоквашино, 2%','Молочные продукты'),
    ('Творог коровий','Творог','Творог из козьего молока','Молочные продукты'),
])
def test_analogue_preserves_purpose_not_just_shared_category_or_brand(macro_catalog,original,query,candidate,category):
    base=next(iter(macro_catalog.products.values()))
    a=jsonable(asdict(replace(base,sku='source',name=original,category=category)))
    b=jsonable(asdict(replace(base,sku='candidate',name=candidate,category=category)))
    req={'id':'item','query':query,'quantity':'100','unit':'g'}
    assert admissibility(req,b,{},a)


def test_gentle_mode_does_not_change_beef_to_pork_but_flexible_raw_mode_can(macro_catalog):
    base=next(iter(macro_catalog.products.values()))
    a=jsonable(asdict(replace(base,name='Стейк из мраморной говядины, охлаждённый',category='Мясо')))
    b=jsonable(asdict(replace(base,sku='pork',name='Стейк из свинины, охлаждённый',category='Мясо')))
    source=[{'product':a,'quantity':Decimal('200'),'unit':'g','role':'raw_protein',
             'requirement':{'id':'source','query':a['name'],'unit':'g'}}]
    assert candidate_allowed(b,'raw_protein',source,{},cross_products=True)
    assert not candidate_allowed(b,'raw_protein',source,{},cross_products=False)


@pytest.mark.parametrize(('original','candidate'),[
    ('Творог детский классический с 6 месяцев','Творог детский классический с 6-ти месяцев'),
    ('Йогурт без добавления сахара','Йогурт без добавления сахара Другая марка'),
    ('Молоко безлактозное','Молоко без лактозы Другая марка'),
])
def test_same_purpose_other_brand_remains_a_valid_analogue(macro_catalog,original,candidate):
    base=next(iter(macro_catalog.products.values()))
    a=jsonable(asdict(replace(base,sku='source',name=original,category='Молочные продукты')))
    b=jsonable(asdict(replace(base,sku='target',name=candidate,category='Молочные продукты')))
    assert not admissibility({'id':'i','query':original,'unit':'g'},b,{},a)
