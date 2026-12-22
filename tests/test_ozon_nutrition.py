from copy import deepcopy
import json

import pytest

from foodai.services.ozon_nutrition import confirmed_nutrition,apply_ozon_nutrition
from foodai.import_team_catalogs import convert_ozon
from foodai.services.macro_optimizer import verified_macros


DESCRIPTION=('Пищевая ценность в 100 г: жиров 5,0 г, белков 5,8 г, углеводов 13,9 г '
             '(в том числе сахарозы 8,7 г). Энергетическая ценность 520 кДж/120 ккал.')


def raw(**changes):
    return {'service':'ozon_fresh','product_id':'123','name':'Йогурт Манго и семена чиа 5% 130 г, Epica',
            'amount':'130 г','price':'55','in_stock':True,'parsed_at':'2026-11-25 12:00:00',
            'kcal':'120','protein':'5.80','fat':'5','carbs':'13.90','description':DESCRIPTION,
            'extra':{'ordinary_price_verified_for_address':True,'ordinary_price_inferred':False,
                     'delivery_address':'Москва, Тестовая улица, 1'},**changes}


def test_real_description_proves_100g_without_using_130g_pack_as_a_basis():
    row=raw();before=deepcopy(row);proof=confirmed_nutrition(row)
    assert row==before
    assert proof['nutrition_per']=='100_g'
    assert proof['values']=={'kcal':'120','protein':'5.8','fat':'5.0','carbs':'13.9'}
    assert proof['source']=='product_description'
    product=convert_ozon(row,'msk_01',row['extra']['delivery_address'],'')
    assert verified_macros(product) and product['package_qty']=='130'
    assert product['protein']=='5.80' and product['price_rub']=='55'


def test_explicit_100ml_keeps_ml_without_guessing_density():
    row=raw(description=DESCRIPTION.replace('100 г','100 мл'),amount='1 л')
    product=convert_ozon(row,'msk_01',row['extra']['delivery_address'],'')
    assert product['nutrition_per']=='100_ml' and product['package_unit']=='ml'
    assert verified_macros(product)
    row['description']=DESCRIPTION
    product=convert_ozon(row,'msk_01',row['extra']['delivery_address'],'')
    assert product['nutrition_per']=='100_g' and not verified_macros(product)


def test_actual_snapshot_omits_service_and_keeps_extra_as_json():
    row=raw();address=row['extra']['delivery_address']
    row.pop('service');row['extra']=json.dumps(row['extra'])
    product=convert_ozon(row,'msk_04',address,'')
    assert product['service']=='ozon_fresh' and product['nutrition_per']=='100_g'
    assert verified_macros(product)


@pytest.mark.parametrize('bad',[
    'serving','no_basis','two_recipes','mixed_units','raw_conflict','missing_metric','missing_raw',
    'range','minimum','calorie_conflict','out_of_range','energy_basis_only',
])
def test_ambiguous_values_remain_unknown(bad):
    row=raw()
    if bad=='serving':row['description']=DESCRIPTION.replace('в 100 г','на одну порцию')
    if bad=='no_basis':row['description']=DESCRIPTION.replace('в 100 г','')
    if bad=='two_recipes':row['description']+=DESCRIPTION
    if bad=='mixed_units':row['description']+=' Энергетическая ценность на 100 мл: 120 ккал.'
    if bad=='raw_conflict':row['kcal']='325'
    if bad=='missing_metric':row['description']=DESCRIPTION.replace('белков 5,8 г, ','')
    if bad=='missing_raw':row['protein']=None
    if bad=='range':row['description']=DESCRIPTION.replace('белков 5,8','белков 5,8–6,5')
    if bad=='minimum':row['description']=DESCRIPTION.replace('белков 5,8','белков не менее 5,8')
    if bad=='calorie_conflict':row['description']+=' Ранее указано 130 ккал.'
    if bad=='out_of_range':row['protein']='-5.8'
    if bad=='energy_basis_only':row['description']=DESCRIPTION.replace('в 100 г','').replace('520 кДж','на 100 г 520 кДж')
    assert confirmed_nutrition(row) is None
    product={'nutrition_per':'unknown','nutrition_source':'unknown','protein':row['protein']}
    before=deepcopy(product)
    assert apply_ozon_nutrition(product,row) is None and product==before


def test_zero_is_used_only_when_explicit_and_never_filled_for_missing_text():
    row=raw(protein='0',description=DESCRIPTION.replace('белков 5,8','белков 0'))
    assert confirmed_nutrition(row)['values']['protein']=='0'
    row['description']=row['description'].replace('белков 0 г, ','')
    assert confirmed_nutrition(row) is None


def test_serving_characteristics_and_pack_serving_count_do_not_imply_100g():
    row=raw(description='',amount='180 г',kcal='82',protein='2',fat='6',carbs='4')
    row['extra']['product_characteristics']={
        'Энергетическая ценность: ккал в 1 порции':['82'],'Белок: грамм в 1 порции':['2'],
        'Жиры: грамм в 1 порции':['6'],'Углеводы: грамм в 1 порции':['4'],'Количество порций':['12']}
    assert confirmed_nutrition(row) is None


def test_explicit_per100_characteristic_values_can_fill_missing_generic_columns():
    row=raw(description='',kcal=None,protein=None,fat=None,carbs=None)
    row['extra']['product_characteristics']={
        'Энергетическая ценность, ккал/100 г':['120'],'Белки, г/100 г':['5.8'],
        'Жиры, г/100 г':['5'],'Углеводы, г/100 г':['13.9']}
    product=convert_ozon(row,'msk_01',row['extra']['delivery_address'],'')
    assert product['nutrition_per']=='100_g' and verified_macros(product)
    row['extra']['product_characteristics']['Жиры, г/100 мл']=['5']
    assert confirmed_nutrition(row) is None


def test_repeated_equal_calories_do_not_create_a_second_recipe():
    row=raw(description=DESCRIPTION+' Энергетическая ценность на 100 г: 120 ккал.')
    assert confirmed_nutrition(row)['values']['kcal']=='120'


@pytest.mark.parametrize(('old','bad'),[
    ('Энергетическая ценность, ккал/100 г','Энергетическая ценность, кДж/100 г'),
    ('Белки, г/100 г','Белки, мг/100 г'),
])
def test_characteristic_numerator_units_are_not_reinterpreted(old,bad):
    row=raw(description='',kcal=None,protein=None,fat=None,carbs=None)
    table={'Энергетическая ценность, ккал/100 г':['120'],'Белки, г/100 г':['5.8'],
           'Жиры, г/100 г':['5'],'Углеводы, г/100 г':['13.9']}
    table[bad]=table.pop(old)
    row['extra']['product_characteristics']=table
    assert confirmed_nutrition(row) is None


def test_conflicting_product_numbers_or_other_sku_cannot_receive_verified_basis():
    row=raw()
    for product in ({'service':'ozon_fresh','sku':'different'},
                    {'service':'ozon_fresh','sku':'123','kcal':'500'}):
        before=deepcopy(product)
        assert apply_ozon_nutrition(product,row) is None and product==before


def test_equal_characteristic_and_description_decimals_have_one_basis():
    row=raw()
    row['extra']['product_characteristics']={
        'Энергетическая ценность, ккал/100 г':['120'],'Белки, г/100 г':['5.8'],
        'Жиры, г/100 г':['5'],'Углеводы, г/100 г':['13.9']}
    assert confirmed_nutrition(row)['nutrition_per']=='100_g'
