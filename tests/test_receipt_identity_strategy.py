from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from test_macro_optimizer import macro_catalog
from test_screenshot_cart import extraction, state, review
from foodai.services.screenshot_cart import ScreenshotCart
from foodai.services.cart_identity import identity_match
from foodai.agents.macro_savings import MacroSavingsAgent
from foodai.services.savings_mock import SavingsMockLLM
from foodai.services.macro_optimizer import optimize_macros


@pytest.mark.parametrize('name', ['Стейк из желтоперого тунца', 'Стейк из свиной шейки', 'Говяжьи рёбрышки Мясо есть!'])
def test_fillet_mignon_identity_is_not_a_cheaper_alternative(name):
    assert not identity_match('Стейк Филе-миньон Мясо есть!', {'name': name})
    assert identity_match('Стейк Филе-миньон Мясо есть!', {
        'name': 'Стейк Филе-миньон Мясо есть! Choice, из говядины, охлаждённый, 300 г'})


async def test_catalog_identity_from_another_zone_never_fabricates_local_inventory(macro_catalog):
    original = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    remote = replace(original, sku='mignon', name='Стейк Филе-миньон Мясо есть! Choice, из говядины',
                     zone_id='msk_01', storefront_id='vkusvill:remote')
    macro_catalog.products[remote.storefront_id, remote.zone_id, remote.sku] = remote
    macro_catalog.by_zone[remote.zone_id].append(remote)
    vision = AsyncMock(); payload = extraction(); payload['items'][0].update(name='Стейк Филе-миньон Мясо есть!', sku=None)
    vision.extract.return_value = payload
    flow = ScreenshotCart(macro_catalog, vision)
    s, result = await review(flow)
    assert s['screenshot_cart']['rows'][0]['selected'] == 0
    assert s['screenshot_cart']['rows'][0]['candidates'][0]['catalog_zone'] == 'msk_01'
    flow.commit(s)
    macro = s['agent_states']['savings']
    assert macro['receipt_scope']['storefront_id'] == 'vkusvill:test'
    assert macro['receipt_products']['photo_0']['zone_id'] == 'msk_01'
    assert macro_catalog.get_product_details('mignon', 'vkusvill:test', 'msk_center') is None
    computed = optimize_macros(macro_catalog, macro, {'tolerance_pct': '0'})
    assert computed['best']
    assert all(l['sku'] != 'mignon' for l in computed['best']['lines'])
    assert all(l['product']['zone_id'] == 'msk_center' for l in computed['best']['lines'])


async def test_short_name_requests_only_one_crop_and_preserves_other_rows(macro_catalog):
    vision = AsyncMock(); payload = extraction(); payload['items'][0].update(name='Стейк', sku=None)
    vision.extract.return_value = payload
    flow = ScreenshotCart(macro_catalog, vision)
    s, result = await review(flow)
    assert not s['screenshot_cart']['rows'][0]['candidates']
    nonce = s['screenshot_cart']['id']
    flow.handle_text(s, f'scart:{nonce}:clarify:0')
    sharper = extraction(); sharper['items'][0].update(packs=None, unit_price=None, line_total=None, name='Стейк говяжий', sku=None)
    vision.extract.return_value = sharper
    await flow.receive(s, b'crop')
    row = s['screenshot_cart']['rows'][0]
    assert len(s['screenshot_cart']['rows']) == 1 and row['selected'] == 0
    assert row['packs'] == '1' and row['line_total'] == '1000'


async def test_excess_total_is_only_excluded_with_explicit_user_confirmation(macro_catalog):
    vision = AsyncMock(); vision.extract.return_value = extraction(goods_total='1059')
    flow = ScreenshotCart(macro_catalog, vision); s, result = await review(flow)
    assert '59' in result.text and flow.errors(s)
    flow.handle_text(s, f"scart:{s['screenshot_cart']['id']}:subtotal")
    assert not flow.errors(s)
    flow.commit(s)
    assert s['agent_states']['savings']['baseline']['basket']['total'] == '1000'


async def test_unverified_nutrition_allows_macro_mode_and_preserves_product(macro_catalog):
    old = macro_catalog.products['vkusvill:test', 'msk_center', 'beef']
    unknown = replace(old, nutrition_per='unknown')
    macro_catalog.products[old.storefront_id, old.zone_id, old.sku] = unknown
    macro_catalog.by_zone[old.zone_id] = [unknown if p.sku == old.sku else p for p in macro_catalog.by_zone[old.zone_id]]
    cheap = replace(unknown, sku='budget_beef', name='Стейк говяжий Бюджет', price_rub=Decimal('200'))
    macro_catalog.products[cheap.storefront_id, cheap.zone_id, cheap.sku] = cheap
    macro_catalog.by_zone[cheap.zone_id].append(cheap)
    vision = AsyncMock(); vision.extract.return_value = extraction()
    flow = ScreenshotCart(macro_catalog, vision); s, _ = await review(flow)
    result = flow.handle_text(s, f"scart:{s['screenshot_cart']['id']}:confirm")
    assert s['screenshot_cart']['phase'] == 'strategy'
    assert any(':mode:flexible' in a['data'] for a in result.structured['screen_actions'])
    assert 'Не хватает' not in result.text
    assert flow.handle_text(s, f"scart:{s['screenshot_cart']['id']}:mode:flexible") == 'продолжи'
    agent = MacroSavingsAgent(macro_catalog, SavingsMockLLM(macro_catalog))
    ctx = {'zone_id': 'msk_center', 'agent_state': s['agent_states']['savings']}
    result = await agent.run('продолжи', ctx)
    assert result.structured['best'] is None
    assert result.structured['unchanged_items'][0]['quantity'] == '300'
    assert 'нет полных' not in result.text
