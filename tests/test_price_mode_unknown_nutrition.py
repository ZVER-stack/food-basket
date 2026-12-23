from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from test_macro_optimizer import macro_catalog
from foodai.services.pricing import calculate_basket
from foodai.services.price_alternatives import optimize_price
from foodai.services.savings_presentation import price_text
from foodai.agents.macro_savings import MacroSavingsAgent
from foodai.services.savings_mock import SavingsMockLLM


def offer(c,sku,name,price):
    template=next(iter(c.products.values()))
    p=replace(template,sku=sku,name=name,price_rub=Decimal(price),package_qty=Decimal(100),
              nutrition_per='unknown',nutrition_source='unknown',kcal=None,protein=None,fat=None,carbs=None)
    c.products[p.storefront_id,p.zone_id,sku]=p
    c.by_zone[p.zone_id].append(p)
    return p


def source(c,items):
    reqs=[{'id':str(i),'query':p.name,'quantity':'100','unit':'g'} for i,p in enumerate(items)]
    choices=[{'requirement_id':str(i),'sku':p.sku} for i,p in enumerate(items)]
    return {'engine':'macro_v1','version':1,'zone_id':'msk_center','confirmed':True,'constraints':{},
            'requirements':reqs,'macro_options':{'economy_mode':'price_only'},
            'baseline':{'basket':calculate_basket(reqs,choices,'vkusvill:test',c,'msk_center'),'selections':choices},
            'receipt_scope':{'service':'vkusvill','storefront_id':'vkusvill:test'}}


def test_price_only_can_compare_real_cards_without_nutrition_and_merge_packs(macro_catalog):
    a=offer(macro_catalog,'a','Творог 5% Дорогой А','100')
    b=offer(macro_catalog,'b','Творог 5% Дорогой Б','120')
    offer(macro_catalog,'cheap','Творог 5% Бюджет','20')
    state=source(macro_catalog,[a,b]);before=deepcopy(state)
    result=optimize_price(macro_catalog,state,{'economy_mode':'price_only'})
    assert state==before and result['best']
    assert result['best']['total']=='40' and result['saving']=='180'
    assert result['nutrition_verified'] is False
    text=price_text(dict(state,price_result=result))
    assert text.count('→ Творог 5% Бюджет')==1
    assert '2 уп.' in text


def test_price_only_preserves_user_locked_unknown_card(macro_catalog):
    a=offer(macro_catalog,'a','Творог 5% Дорогой А','100')
    b=offer(macro_catalog,'b','Творог 5% Дорогой Б','120')
    offer(macro_catalog,'cheap','Творог 5% Бюджет','20')
    state=source(macro_catalog,[a,b]);state['constraints']['locked_ids']=['0']
    result=optimize_price(macro_catalog,state,{})
    assert result['best']['total']=='120'
    assert {l['sku'] for l in result['best']['lines']}=={'a','cheap'}


def test_price_reply_counts_retained_locked_packs_and_extra_same_sku_together(macro_catalog):
    a=offer(macro_catalog,'a','Творог 5% Марка А','100')
    b=offer(macro_catalog,'b','Творог 5% Марка Б','120')
    state=source(macro_catalog,[a,b]);state['constraints']['locked_ids']=['0']
    result=optimize_price(macro_catalog,state,{})
    assert result['best']['total']=='200'
    text=price_text(dict(state,price_result=result))
    assert text.count('→ Творог 5% Марка А')==1
    assert '→ Творог 5% Марка А — 2 уп. по 100 г' in text


@pytest.mark.parametrize(('original','wrong','right'), [
    ('Йогурт греческий персик Дорогой','Йогурт греческий клубника','Йогурт греческий персик'),
    ('Йогурт греческий Дорогой','Йогурт греческий черника','Йогурт греческий'),
    ('Йогурт с персиком и маракуйей','Йогурт с персиком','Йогурт с персиком и маракуйей Бюджет'),
])
def test_price_only_keeps_dairy_flavour_when_switching_brands(macro_catalog,original,wrong,right):
    a=offer(macro_catalog,'a',original,'100')
    offer(macro_catalog,'wrong',wrong,'1')
    offer(macro_catalog,'right',right,'50')
    result=optimize_price(macro_catalog,source(macro_catalog,[a]),{})
    assert result['best']['lines'][0]['sku']=='right'


async def test_all_unknown_macro_cart_offers_price_comparison_without_claiming_macros(macro_catalog):
    a=offer(macro_catalog,'a','Творог 5% Дорогой','100')
    offer(macro_catalog,'cheap','Творог 5% Бюджет','20')
    state=source(macro_catalog,[a]);state['macro_options']['economy_mode']='macros'
    agent=MacroSavingsAgent(macro_catalog,SavingsMockLLM(macro_catalog))
    result=await agent.run('продолжи',{'zone_id':state['zone_id'],'agent_state':state})
    assert result.structured['best'] is None
    assert result.structured.get('reason')=='no_verified_nutrition'
    alternative = result.structured['price_alternative']
    assert alternative['best']['total']=='20' and alternative['saving']=='80'
    assert alternative['nutrition_verified'] is False
    assert 'КБЖУ исходной корзины не удалось подтвердить' in result.text
    assert 'Экономия: 80 ₽' in result.text
