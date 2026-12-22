from copy import deepcopy
from decimal import Decimal as D
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog,macro_state
from test_screenshot_cart import review,extraction
from foodai.agents.macro_savings import options_from_text,MacroSavingsAgent
from foodai.services.macro_optimizer import optimize_macros
from foodai.services.practical_quantities import checked_portion
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.savings_mock import SavingsMockLLM
from foodai.services.pricing import calculate_basket


def test_practical_solver_keeps_five_percent_and_prices_whole_oil_pack(macro_catalog):
    result=optimize_macros(macro_catalog,macro_state(macro_catalog),{'practical_quantities':True})
    best=result['best'];assert best and best['total']=='150' and best['saving']=='450'
    lines={l['sku']:l for l in best['lines']}
    assert lines['chicken']['quantity']=='200'
    assert D(lines['oil']['quantity'])%5==0
    assert lines['oil']['packages']==1 and lines['oil']['subtotal']=='50'
    for metric,bound in result['bounds'].items():
        value=D(best['nutrition']['totals'][metric])
        assert D(bound['min'])<=value<=D(bound['max'])
    assert D(best['nutrition']['totals']['protein'])>=40


def test_rounding_cannot_replace_an_infeasible_exact_macro_plan(macro_catalog):
    # Exact KBJU require 16 g of oil, which is not on the convenient 5 g grid.
    result=optimize_macros(macro_catalog,macro_state(macro_catalog),
                           {'practical_quantities':True,'tolerance_pct':'0'})
    assert result['best'] is None
    feasible=[r for r in result['stores'] if r['status']=='verified']
    assert feasible and feasible[0]['lines'][0]['sku']=='beef'
    assert feasible[0]['nutrition']['totals']==result['baseline_nutrition']['totals']


def test_locked_fractional_source_portion_stays_exact(macro_catalog):
    state=macro_state(macro_catalog)
    state['requirements'][0]['quantity']='203.5'
    state['constraints']['locked_ids']=['steak']
    state['baseline']['basket']=calculate_basket(state['requirements'],state['baseline']['selections'],
                                                'vkusvill:test',macro_catalog,'msk_center')
    result=optimize_macros(macro_catalog,state,{'practical_quantities':True})
    assert result['best'] is None
    line=next(r for r in result['stores'] if r['status']=='verified')['lines'][0]
    assert line['quantity']=='203.5' and line['packages']==1


@pytest.mark.parametrize(('value','size','group','original','expected'),[
    ('347','500','raw_protein','0',None),
    ('350.000001','500','raw_protein','0','350'),
    ('125','125','same:x','0','125'),
    ('250','125','same:x','0','250'),
    ('347','500','raw_protein','347','347'),
    ('15','100','fat','0','15'),
    ('16','100','fat','0',None),
])
def test_only_grid_whole_packs_or_unchanged_source_are_accepted(value,size,group,original,expected):
    actual=checked_portion(value,{'package_qty':size,'package_unit':'g'},group,D(original))
    assert actual==(D(expected) if expected is not None else None)


@pytest.mark.parametrize(('text','cross'),[('Привычная корзина',False),('Больше экономии',True)])
def test_two_named_strategies_always_preserve_macros_and_practical_portions(text,cross):
    options=options_from_text(text,{'tolerance_pct':'20','practical_quantities':False,'economy_mode':'price_only'})
    assert options=={'tolerance_pct':'5','cross_products':cross,'practical_quantities':True}


async def test_strategy_has_two_choices_and_rejects_old_price_button(macro_catalog):
    flow=ScreenshotCart(macro_catalog,AsyncMock());state,_=await review(flow,extraction())
    result=flow.handle_text(state,f"scart:{state['screenshot_cart']['id']}:confirm")
    labels=[a['label'] for a in result.structured['screen_actions']]
    assert labels==['Привычная корзина','Больше экономии','Исправить исходную корзину']
    old=deepcopy(state['agent_states']['savings']['macro_options'])
    result=flow.handle_text(state,f"scart:{state['screenshot_cart']['id']}:mode:price")
    assert result.status=='need_clarification' and state['screenshot_cart']['phase']=='strategy'
    assert state['agent_states']['savings']['macro_options']==old
    assert 'без проверки' not in result.text
    assert flow.handle_text(state,'Привычная корзина')=='продолжи'
    assert state['agent_states']['savings']['macro_options']['cross_products'] is False


async def test_legacy_price_only_session_cannot_skip_verified_macros(macro_catalog):
    state=macro_state(macro_catalog);state.update(engine='macro_v1',macro_options={'economy_mode':'price_only'})
    result=await MacroSavingsAgent(macro_catalog,SavingsMockLLM(macro_catalog)).run(
        'продолжи',{'zone_id':state['zone_id'],'agent_state':state})
    assert 'price_result' not in state and result.structured['options']['practical_quantities'] is True
    assert result.structured['bounds']['protein']['min']=='40'


async def test_visible_strategy_buttons_can_switch_after_a_result(macro_catalog):
    flow=ScreenshotCart(macro_catalog,AsyncMock());state,_=await review(flow,extraction())
    flow.handle_text(state,f"scart:{state['screenshot_cart']['id']}:confirm")
    nonce=state['screenshot_cart']['id']
    for mode,cross in [('gentle',False),('flexible',True),('gentle',False)]:
        assert flow.handle_text(state,f'scart:{nonce}:mode:{mode}')=='продолжи'
        assert state['screenshot_cart']['phase']=='confirmed'
        assert state['agent_states']['savings']['macro_options']['cross_products'] is cross


@pytest.mark.parametrize('mode',['price','flexible'])
async def test_obsolete_callback_returns_current_choices_without_changing_strategy(macro_catalog,mode):
    flow=ScreenshotCart(macro_catalog,AsyncMock());state,_=await review(flow,extraction())
    flow.handle_text(state,f"scart:{state['screenshot_cart']['id']}:confirm")
    flow.handle_text(state,'Привычная корзина')
    result=flow.handle_text(state,f'scart:0000000000:mode:{mode}')
    assert result.status=='need_clarification' and state['screenshot_cart']['phase']=='strategy'
    assert state['agent_states']['savings']['macro_options']['cross_products'] is False
