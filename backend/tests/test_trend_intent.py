from contextlib import contextmanager
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import polars as pl
import pytest

from stock_shared import trend_intent as intent, trend_evidence as ev, trend_api as api

CATALOG = [{"name":"平安银行","symbol":"000001.SZ","listed":True}]


def payload(message, **kw):
    return {"message":message,"scope":"explicit","symbols":[],"limit":3,"strategy":"","profile":"daily",**kw}


@pytest.mark.parametrize('message,n', [('筛选出十个买入股',10),('筛选10只股票',10),('推荐三只股票',3),('找出两只股票',2),('选股 TOP 5',5),('选股前十',10),('给我十个买入股',10),('根据前20日走势筛选十只股票',10)])
def test_recognizes_screen_and_requested_quantity(message,n):
    result=intent.plan(payload(message),CATALOG)
    assert result['screen'] and result['limit']==n and result['scope']=='screen'


@pytest.mark.parametrize('message', ['筛选十一只股票','筛选20只股票','筛选零只股票','从十只股票中选出三只','不要推荐股票'])
def test_ambiguous_or_out_of_bounds_requests_do_not_silently_truncate(message):
    with pytest.raises(ValueError):intent.plan(payload(message),CATALOG)


@pytest.mark.parametrize('message,extra', [('筛选000001的买点',{}),('推荐平安银行吗',{}),('筛选十只股票',{'symbols':['000001.SZ']}),('筛选十只股票',{'parent_id':'original'})])
def test_explicit_stocks_and_frozen_followups_never_expand_to_entire_market(message,extra):
    assert not intent.plan(payload(message,**extra),CATALOG)['screen']


def test_holding_watchlist_and_explicit_controls_preserve_universe():
    assert intent.plan(payload('从自选股筛选十只'),CATALOG)['scope']=='watchlisted'
    assert intent.plan(payload('从持仓筛选两只'),CATALOG)['scope']=='holding'
    assert intent.plan(payload('筛选三只',scope='holding'),CATALOG)['scope']=='holding'
    assert intent.plan(payload('看看持有的股票'),CATALOG)['screen'] is False
    assert intent.plan(payload('看看持有的股票'),CATALOG)['mode']=='stock'
    assert intent.plan(payload('研究候选',scope='screen',limit=7),CATALOG)['limit']==7
    assert intent.plan(payload('筛选十只均线多头股票'),CATALOG)['strategy']=='bullish_alignment'


def test_market_fund_flow_question_routes_without_stock_scope():
    result=intent.plan(payload('今天资金都跑哪里去了'),CATALOG)
    assert result['mode']=='market' and not result['screen']
    assert 'fund_flow' in result['topics']


def test_market_regime_question_routes():
    result=intent.plan(payload('现在市场环境怎么样'),CATALOG)
    assert result['mode']=='market' and 'regime' in result['topics']


def test_stock_code_still_beats_market_keywords():
    result=intent.plan(payload('000001资金怎么样'),CATALOG)
    assert result['mode']=='stock' and not result['screen']


def test_screen_still_beats_fund_keywords():
    result=intent.plan(payload('筛选十只资金流入较强的股票'),CATALOG)
    assert result['mode']=='screen' and result['screen']


def test_unclear_question_asks_for_clarify():
    assert intent.plan(payload('帮我看看情况'),CATALOG)['mode']=='clarify'


def test_prepare_market_freezes_evidence_without_stock_items(monkeypatch,tmp_path):
    day=date(2026,11,6)
    conn=MagicMock();conn.execute.return_value.fetchone.return_value=(day,)
    @contextmanager
    def connect():yield conn
    monkeypatch.setattr(ev.storage,'connect',connect)
    monkeypatch.setattr(ev.stock_list,'catalog',lambda _:CATALOG)
    monkeypatch.setattr(ev.market,'service_url',lambda _:'http://unused')
    from stock_shared import trend_market as tm
    monkeypatch.setattr(tm,'collect_evidence',lambda root,d,topics,**kw:([{
        'id':'market:fund_flow','kind':'fund_flow','source':'板块资金流向','as_of':str(d),
        'summary':'净流入前部 银行','data':{'inflow':['银行']},
    }], []))
    prepared=ev.prepare(tmp_path,payload('今天资金都跑哪里去了'))
    assert prepared['mode']=='market'
    assert prepared['items']==[]
    assert prepared['market_evidence'][0]['id']=='market:fund_flow'
    assert prepared['evidence_hash']


def test_validate_market_brief_requires_frozen_ids():
    from stock_shared.trend_contract import validate_market_brief
    evidence=[{'id':'market:fund_flow'}]
    ok=validate_market_brief({
        'headline':'资金偏向银行',
        'findings':['净流入集中在银行'],
        'flows':'银行净流入靠前',
        'risks':'覆盖不足行业未纳入',
        'gaps':'无北向分项',
        'evidence':['market:fund_flow'],
    }, evidence)
    assert ok['headline']
    with pytest.raises(ValueError):
        validate_market_brief({
            'headline':'x','findings':['a'],'flows':'b','risks':'c','gaps':'d','evidence':['market:missing']
        }, evidence)


@pytest.mark.parametrize('size,scope,expected', [(12,'explicit',10),(7,'explicit',7),(12,'holding',2)])
def test_exact_user_prompt_prepares_bounded_candidates_and_freezes_selection(monkeypatch,tmp_path,size,scope,expected):
    day=date(2026,11,6)
    catalog=[{'symbol':f'{600000+i}.SH','name':f'样本股票{i}','listed':True,'holding':i<2,'watchlisted':True} for i in range(size)]
    conn=MagicMock();conn.execute.return_value.fetchone.return_value=(day,)
    @contextmanager
    def connect():yield conn
    monkeypatch.setattr(ev.storage,'connect',connect)
    monkeypatch.setattr(ev.stock_list,'catalog',lambda _:catalog)
    monkeypatch.setattr(ev.market,'service_url',lambda _:'http://unused')
    monkeypatch.setattr(ev.trading_calendar,'calendar',lambda *args:{day+timedelta(days=3):True})
    frame=pl.DataFrame([{'symbol':r['symbol'],'unlocked':True,'amount':float(size-i), 'bullish_alignment':True,'trend_breakout':False,'volume_price_surge':False} for i,r in enumerate(catalog)])
    monkeypatch.setattr(ev.research_engine,'snapshot',lambda *args,**kw:(day,frame,size))
    monkeypatch.setattr(ev.research_engine,'partitions',lambda *args:[tmp_path/'fake.parquet'])
    bars=pl.DataFrame([{'symbol':r['symbol'],'date':day,'close':10.,'raw_close':10.,'high':11.,'low':9.,'volume':100.} for r in catalog])
    monkeypatch.setattr(ev.research_engine,'load_bars',lambda *args:bars)
    monkeypatch.setattr(ev.research_engine,'close_fields',lambda *args:pl.DataFrame({'code':[r['symbol'][:6] for r in catalog],'source_close':[10.]*size,'flow_yi':[1.]*size}))
    prepared=ev.prepare(tmp_path,payload('筛选出十个买入股',scope=scope))
    assert len(prepared['items'])==expected
    assert prepared['selection']['requested']==10 and prepared['selection']['selected']==expected
    assert prepared['selection']['universe']==(2 if scope=='holding' else size)
    assert prepared['evidence_hash'] and all(i['target_date']=='2026-11-09' for i in prepared['items'])


def resume_store(monkeypatch,state):
    conn=MagicMock();conn.execute.return_value.fetchone.return_value=(0,)
    @contextmanager
    def connect():yield conn
    monkeypatch.setattr(api.storage,'connect',connect)
    monkeypatch.setattr(api.store,'get_job',lambda *args:deepcopy(state))
    event=MagicMock();monkeypatch.setattr(api.store,'event',event)
    return conn,event


@pytest.mark.parametrize('status',['QUEUED','RUNNING','COMPLETED'])
def test_resume_is_idempotent_for_stale_clients_and_double_clicks(monkeypatch,status):
    state={'id':str(uuid4()),'status':status,'payload':{'skills':[]}}
    conn,event=resume_store(monkeypatch,state)
    assert api.resume(state['id'])['status']==status
    assert not any('UPDATE' in c.args[0] for c in conn.execute.call_args_list)
    event.assert_not_called()


def test_retry_clears_current_error_but_preserves_previous_error_in_audit(monkeypatch):
    state={'id':str(uuid4()),'status':'FAILED','payload':{'error':'旧范围错误','skills':[],'items':[]}}
    conn,event=resume_store(monkeypatch,state)
    api.resume(state['id'])
    update=next(c for c in conn.execute.call_args_list if 'UPDATE' in c.args[0])
    assert 'error' not in update.args[1][0].obj
    assert event.call_args_list[0].args[:2]==('previous_attempt_error',{'error':'旧范围错误'})
