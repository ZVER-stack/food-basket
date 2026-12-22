from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog,macro_state
from test_screenshot_cart import review,extraction
from foodai.agents.macro_savings import MacroSavingsAgent,options_from_text
from foodai.services.savings_mock import SavingsMockLLM
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.handlers.bot import navigation


@pytest.mark.parametrize('text',['продолжи','Допуск 0%','Допуск 10%','Допуск 30%'])
def test_typed_or_stored_tolerance_cannot_change_agent_policy(text):
    opts=options_from_text(text,{'tolerance_pct':'20','budget':'500','cross_products':False})
    assert opts=={'tolerance_pct':'5','budget':'500','cross_products':False,'practical_quantities':True}


async def test_existing_confirmed_cart_uses_five_percent_and_new_keyboard(macro_catalog):
    s=macro_state(macro_catalog)
    s.update(engine='macro_v1',macro_options={'tolerance_pct':'10'})
    baseline=deepcopy(s['baseline'])
    result=await MacroSavingsAgent(macro_catalog,SavingsMockLLM(macro_catalog)).run(
        'Допуск 0%',{'zone_id':s['zone_id'],'agent_state':s})
    assert s['baseline']==baseline and s['macro_options']['tolerance_pct']=='5'
    assert result.structured['bounds']['fat']=={'min':'19.00','max':'21.00'}
    assert result.structured['bounds']['protein']=={'min':'40','max':'42.00'}
    assert all(not b.text.startswith('Допуск') for row in navigation(result.buttons).keyboard for b in row)
    assert 'изменить допуск' not in result.text


async def test_old_screenshot_review_and_strategy_normalize_saved_tolerance(macro_catalog):
    flow=ScreenshotCart(macro_catalog,AsyncMock())
    s,_=await review(flow,extraction())
    s['screenshot_cart']['options']['tolerance_pct']='0'
    flow.handle_text(s,f"scart:{s['screenshot_cart']['id']}:confirm")
    assert s['agent_states']['savings']['macro_options']['tolerance_pct']=='5'
    s['agent_states']['savings']['macro_options']['tolerance_pct']='10'
    flow.handle_text(s,f"scart:{s['screenshot_cart']['id']}:mode:flexible")
    assert s['agent_states']['savings']['macro_options']['tolerance_pct']=='5'
