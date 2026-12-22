from decimal import Decimal

from foodai.services.savings_presentation import replacement_actions, missing_pack_size


def source(sku, name, role):
    return {'product': {'sku':sku, 'name':name, 'package_qty':'100'},
            'quantity':Decimal('100'), 'unit':'g', 'role':role}


def target(sku, name, role, qty='100'):
    return {'sku':sku, 'product':{'sku':sku,'name':name,'package_qty':'100','package_unit':'g'},
            'quantity':qty, 'unit':'g','packages':1,'role':role}


def test_pairs_follow_optimizer_association_instead_of_position_in_two_lists():
    before=[source('ribs','Рёбрышки','same:ribs'),source('steak','Стейк','same:steak')]
    after=[target('pork','Стейк свиной','same:steak'),target('cutlets','Котлеты','same:ribs')]
    text='\n'.join(replacement_actions(before,after))
    assert '• Рёбрышки\n  → Котлеты' in text
    assert '• Стейк\n  → Стейк свиной' in text


def test_joint_protein_and_fat_replacement_stays_one_connected_instruction():
    before=[source('beef','Говядина','raw_protein'),source('turkey','Индейка','raw_protein')]
    after=[target('chicken','Грудка','raw_protein'),target('oil','Масло','fat','20')]
    text='\n'.join(replacement_actions(before,after))
    assert 'Говядина + Индейка\n  → Грудка' in text and '\n  + Масло' in text
    assert 'Добавить:' not in text


def test_unchanged_items_are_omitted_and_portion_change_is_attached_to_same_product():
    before=[source('cream','Сметана','same:cream'),source('unknown','Огурцы','same:unknown')]
    after=[target('cream','Сметана','same:cream','99'),target('unknown','Огурцы','unchanged')]
    text='\n'.join(replacement_actions(before,after))
    assert 'Сметана\n  → Сметана' in text and 'порция 99 г' in text
    assert 'Огурцы' not in text


def test_missing_pack_size_is_visible_without_repeating_equivalent_inline_units():
    assert missing_pack_size({'name':'Молоко 3,2%','package_qty':'1000','package_unit':'ml'})==' по 1 л'
    assert missing_pack_size({'name':'Молоко 3,2%, 1 л','package_qty':'1000','package_unit':'ml'})==''
    assert missing_pack_size({'name':'Творог 5%, 0,2 кг','package_qty':'200','package_unit':'g'})==''
