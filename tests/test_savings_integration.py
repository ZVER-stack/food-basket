import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import Update
import pytest

from foodai.agents.basket import BasketAgent
from foodai.agents.savings import SavingsAgent
from foodai.application import Application, MODES
from foodai.handlers.bot import make_router
from foodai.services.address import AddressService
from foodai.services.catalog import Catalog
from foodai.services.llm import MockLLM
from foodai.services.savings_mock import SavingsMockLLM
from foodai.storage import Storage

ROOT=Path(__file__).parents[1]
QUERY='Филе курицы Эталон 1 кг, йогурт Эталон 500 г, творог Эталон 5% 400 г; белок нельзя уменьшать'


async def test_savings_sentence_boundary_keeps_list_and_protein_constraint(tmp_path):
    app, _ = application(tmp_path)
    await app.handle(15, 'msk_center')
    await app.handle(15, MODES['savings'])
    first = await app.handle(15, 'Подтвердить корзину')
    assert first.status == 'need_clarification'
    assert not app.storage.get(15)['agent_states']['savings'].get('requirements')
    await app.handle(15, QUERY.replace('; белок', '. Белок'))
    state = app.storage.get(15)['agent_states']['savings']
    assert len(state['requirements']) == 3
    assert state['constraints']['preserve_protein']


async def test_explicit_basic_request_cannot_be_reinterpreted_as_piece_of_milk(tmp_path):
    catalog=Catalog(ROOT/'fixtures/catalog.json')
    driver=SavingsMockLLM(catalog)
    llm=AsyncMock()
    async def complete(messages,tools):
        assert json.loads(messages[1]['content'])['phase'] != 'request'
        return await driver.complete(messages,tools)
    llm.complete.side_effect=complete
    agent=SavingsAgent(catalog,llm)
    context={'zone_id':'msk_center'}
    result=await agent.run('молоко 1 л, яйца 10 шт',context)
    assert result.status=='need_clarification'
    assert result.structured['needs_baseline_confirmation']
    assert [(r['query'],r['quantity'],r['unit']) for r in context['agent_state']['requirements']]==[
        ('молоко','1000','ml'),('яйца','10','pcs')]
    assert llm.complete.call_count==0
    assert len(result.structured['tool_trace'])==3


async def test_basic_missing_quantity_survives_followup_without_model_reparse(tmp_path):
    catalog=Catalog(ROOT/'fixtures/catalog.json')
    agent=SavingsAgent(catalog,SavingsMockLLM(catalog))
    context={'zone_id':'msk_center'}
    first=await agent.run('молоко',context)
    assert first.status=='need_clarification' and context['_usage']['model_calls']==0
    result=await agent.run('1 л',context)
    assert result.structured['needs_baseline_confirmation']
    assert context['agent_state']['requirements'][0]['quantity']=='1000'


def test_basic_baseline_omitted_items_are_completed_before_user_confirmation():
    catalog=Catalog(ROOT/'fixtures/catalog.json')
    agent=SavingsAgent(catalog,None)
    state={'zone_id':'msk_center','constraints':{},'requirements':[
        {'id':'m','query':'молоко','quantity':'1000','unit':'ml'},
        {'id':'e','query':'яйца','quantity':'10','unit':'pcs'}]}
    agent._search({},state,False)
    result=agent._calculate({'baskets':[{'storefront_id':'samokat:msk_center','items':[
        {'requirement_id':'m','sku':'samokat_milk'}]}]},state)
    assert state['baseline']['basket']['complete']
    assert not state['confirmed']
    assert state['baseline']['source']=='awaiting_confirmation'
    assert any(len(b['lines'])==2 for b in result['baskets'])


def test_baseline_search_respects_excluded_brand():
    catalog = Catalog(ROOT/'fixtures/catalog.json')
    agent = SavingsAgent(catalog, None)
    state = {'zone_id': 'msk_center', 'constraints': {}, 'requirements': [
        {'id': 'm', 'query': 'молоко', 'quantity': '1000', 'unit': 'ml'}]}
    rows = agent._search({}, state, False)['results']['m']
    brand = next(p['brand'] for products in rows.values() for p in products if p.get('brand'))
    state['constraints']['exclude_brands'] = [brand]
    result = agent._search({}, state, False)['results']['m']
    assert all(p.get('brand') != brand for products in result.values() for p in products)


def test_savings_rejects_cheese_flavoured_rusks():
    from foodai.services.substitutions import admissibility
    requirement = {'query': 'сыр', 'quantity': '200', 'unit': 'g'}
    product = {'name': 'Сухарики ржаные «3 корочки» сёмга и сыр', 'category': 'Снеки', 'package_unit': 'g'}
    assert 'Другой вид продукта' in admissibility(requirement, product, {})


def application(tmp_path):
    catalog=Catalog(ROOT/'fixtures/savings_catalog.json')
    savings=SavingsAgent(catalog,SavingsMockLLM(catalog))
    app=Application(Storage(tmp_path/'users.sqlite'),AddressService(catalog),{'savings':savings})
    return app,savings


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent=[]
    async def close(self):
        pass
    async def make_request(self,bot,method,timeout=None):
        self.sent.append(method)
        return True
    async def stream_content(self,*args,**kwargs):
        if False:
            yield b''


async def test_telegram_button_to_confirmation_to_real_calculations_without_network(tmp_path):
    app,_=application(tmp_path)
    session=RecordingSession()
    bot=Bot('123456789:'+'A'*35,session=session)
    dispatcher=Dispatcher()
    dispatcher.include_router(make_router(app))
    for i,text in enumerate(['/start','msk_center',MODES['savings'],QUERY,'Подтвердить корзину','Творог не трогай'],1):
        update=Update.model_validate({'update_id':i,'message':{'message_id':i,
            'date':int(datetime.now(timezone.utc).timestamp()),'chat':{'id':5,'type':'private'},
            'from':{'id':5,'is_bot':False,'first_name':'Tester'},'text':text}})
        await dispatcher.feed_update(bot,update)
    replies=[getattr(method,'text','') or '' for method in session.sent]
    assert any('75 ₽ (15%)' in reply for reply in replies)
    assert any(any(button.text=='Подтвердить корзину' for row in method.reply_markup.keyboard for button in row)
               for method in session.sent if getattr(method,'reply_markup',None))
    assert app.storage.get(5)['mode']=='savings'
    await bot.session.close()


async def test_saved_basket_handoff_does_not_import_another_agent(tmp_path):
    catalog=Catalog(ROOT/'fixtures/catalog.json')
    basket=BasketAgent(catalog,MockLLM())
    context={'zone_id':'msk_center'}
    source=await basket.run('молоко 1 л, яйца 10 шт',context)
    assert source.status=='ok'
    savings=SavingsAgent(catalog,SavingsMockLLM(catalog))
    result=await savings.run('Сэкономь на этой корзине',context)
    assert result.status=='ok'
    assert result.structured['baseline']['source']=='saved_basket'
    assert 'needs_baseline_confirmation' not in result.structured
    source_code=(ROOT/'foodai/agents/savings.py').read_text(encoding='utf-8')
    assert 'from foodai.agents.basket' not in source_code


async def test_basic_saved_basket_calculates_without_network_and_keeps_lock(tmp_path):
    catalog=Catalog(ROOT/'fixtures/catalog.json')
    context={'zone_id':'msk_center'}
    await BasketAgent(catalog,MockLLM()).run('молоко 1 л, яйца 10 шт',context)
    llm=AsyncMock()
    llm.complete.side_effect=AssertionError('No model needed for this calculation')
    agent=SavingsAgent(catalog,llm)
    first=await agent.run('Сэкономь на этой корзине',context)
    assert first.status=='ok'
    locked=await agent.run('Молоко не трогай',context)
    assert locked.status=='ok'
    assert context['agent_state']['constraints']['locked_ids']
    llm.complete.assert_not_called()


async def test_two_concurrent_dialogues_have_separate_confirmation_and_restrictions(tmp_path):
    app,_=application(tmp_path)
    async def user(uid,zone,restriction):
        await app.handle(uid,zone)
        await app.handle(uid,MODES['savings'])
        await app.handle(uid,QUERY)
        await app.handle(uid,'да')
        return await app.handle(uid,restriction)
    first,second=await asyncio.gather(user(1,'msk_center','Творог не трогай'),
                                      user(2,'msk_09','Не покупай бренд Эконом'))
    assert first.structured['constraints']['locked_ids']
    assert not second.structured['constraints']['locked_ids']
    assert 'Эконом' in second.structured['constraints']['exclude_brands']
    assert not first.structured['constraints']['exclude_brands']


async def test_cost_question_uses_verified_result_without_new_llm_calls(tmp_path):
    app,agent=application(tmp_path)
    await app.handle(1,'msk_center')
    await app.handle(1,MODES['savings'])
    await app.handle(1,QUERY)
    first=await app.handle(1,'да')
    agent.llm=AsyncMock()
    again=await app.handle(1,'Сколько сэкономлю?')
    assert again.text==first.text and again.structured['usage']['model_calls']==0
    agent.llm.complete.assert_not_called()


async def test_no_list_prompts_for_a_basket_instead_of_looping(tmp_path):
    app,_=application(tmp_path)
    await app.handle(1,'msk_center')
    await app.handle(1,MODES['savings'])
    result=await app.handle(1,'Сэкономь')
    assert result.status=='need_clarification' and 'количеств' in result.text
    assert len(result.structured['tool_trace'])==1


@pytest.mark.parametrize('wait_notice', [False, True])
async def test_wait_notice_saves_pending_request_and_resume_restores_it(tmp_path, wait_notice):
    from foodai.models import AgentResult
    from foodai.services.usage import progress_callback
    app, _ = application(tmp_path)
    await app.handle(1, 'msk_center')
    await app.handle(1, MODES['savings'])
    notices, received = [], []

    async def notice(text):
        notices.append(text)
        saved = app.storage.get(1)
        assert saved['agent_states']['savings']['draft_count'] == 4
        assert saved['pending_request']['text'] == 'молоко 1 л'

    class WaitingAgent:
        async def run(self, text, context):
            received.append(text)
            if len(received) == 1:
                context['agent_state']['draft_count'] = 4
                if wait_notice:
                    await progress_callback.get()('Подожду и продолжу автоматически')
                return AgentResult('Temporary provider interruption', 'error')
            assert context['agent_state']['draft_count'] == 4
            return AgentResult('Готово', 'ok')

    app.agents['savings'] = WaitingAgent()
    await app.handle(1, 'молоко 1 л', on_progress=notice)
    assert len(notices) == int(wait_notice) and progress_callback.get() is None
    result = await app.handle(1, 'продолжи')
    assert result.status == 'ok' and received == ['молоко 1 л', 'молоко 1 л']
    assert 'pending_request' not in app.storage.get(1)


async def test_user_can_leave_menu_during_provider_wait_without_losing_saved_cart(tmp_path):
    from foodai.services.usage import progress_callback
    app, _ = application(tmp_path)
    await app.handle(1, 'msk_center')
    await app.handle(1, MODES['savings'])
    waiting = asyncio.Event()

    class WaitingAgent:
        async def run(self, text, context):
            context['agent_state']['draft_count'] = 4
            await progress_callback.get()('Waiting for provider')
            waiting.set()
            await asyncio.Event().wait()

    app.agents['savings'] = WaitingAgent()
    task = asyncio.create_task(app.handle(1, 'молоко 1 л'))
    await waiting.wait()
    result = await app.handle(1, '/menu')
    with pytest.raises(asyncio.CancelledError):
        await task
    assert result.status == 'ok' and app.storage.get(1)['mode'] == 'MAIN_MENU'
    assert app.storage.get(1)['agent_states']['savings']['draft_count'] == 4


async def test_supplied_original_sku_is_read_from_catalog_and_never_invented(tmp_path):
    _,agent=application(tmp_path)
    state={'zone_id':'msk_center','constraints':{}}
    text='Йогурт 500 г, исходный артикул lavka_small_yogurt'
    req={'id':'a','query':'йогурт','quantity':'500','unit':'g',
         'source_sku':'lavka_small_yogurt','source_storefront_id':'lavka_small:msk_center'}
    agent._set_request({'items':[req],'replace_all':True},state,text)
    result=agent._search({},state,False)
    assert [p['sku'] for p in result['results']['a']['lavka_small:msk_center']]==['lavka_small_yogurt']
    assert not result['results']['a']['samokat:msk_center']
    with pytest.raises(ValueError):
        agent._set_request({'items':[req|{'source_sku':'unmentioned'}],'replace_all':True},state,text)


def test_current_product_data_unknown_nutrition_stays_unknown(tmp_path):
    app,agent=application(tmp_path)
    product=agent.catalog.get_product_details('lavka_small_yogurt','lavka_small:msk_center','msk_center')
    from foodai.services.nutrition import calculate_nutrition
    product['nutrition_source']='unknown'
    result=calculate_nutrition([{'product':product,'quantity':'500','unit':'g'}])
    assert result['totals']['protein'] is None
