import asyncio
from copy import deepcopy
from datetime import date, datetime
from unittest.mock import MagicMock

import pytest

from stock_shared import market, trend_reviews as r


def record(**snapshot):
    return {"target_date": date(2026,11,9), "snapshot": {"baseline_close":10., "profile":"daily",
        "frozen_at":"2026-11-08T20:00:00+08:00", "requested_at":"2026-11-08T19:59:00+08:00",
        "rule":{"direction":"偏涨","score":70,"referenceMovePct":1.}, **snapshot}}


def quote(**kw):
    return {"close":10.2,"volume":10000.,"turnover":100.,"source_pct":2.,"price_version":"verified-test",**kw}


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=market.CN)


def test_future_close_never_leaks_into_before_close_review():
    state, result=r.reconcile(record(),quote(),at('2026-11-09T14:59:00'))
    assert state=='PENDING' and 'actual_pct' not in result


@pytest.mark.parametrize('q',[None,quote(volume=0),quote(close=None),quote(price_version=''),quote(turnover=0)])
def test_missing_invalid_or_suspended_quote_waits_instead_of_zero_return(q):
    state,result=r.reconcile(record(),q,at('2026-11-09T16:00:00'))
    assert state=='WAITING_DATA' and not result['eligible'] and 'actual_pct' not in result


def test_direction_match_mismatch_and_formula_deviation_are_actual_not_model_values():
    state,result=r.reconcile(record(),quote(),at('2026-11-09T16:00:00'))
    assert state=='REVIEWED' and result['eligible'] and result['direction_match']
    assert result['actual_pct']==2. and result['reference_error_pp']==1.
    _,result=r.reconcile(record(),quote(close=9.8,source_pct=-2),at('2026-11-09T16:00:00'))
    assert result['eligible'] and not result['direction_match']
    _,result=r.reconcile(record(),quote(close=10,source_pct=0),at('2026-11-09T16:00:00'))
    assert not result['direction_match'] and result['actual_direction']=='持平'


@pytest.mark.parametrize('snap',[
    {'parent_id':'old-job'}, {'profile':'intraday'},
    {'frozen_at':'2026-11-09T09:30:00+08:00'}, {'requested_at':'2026-11-09T16:00:00+08:00'},
    {'frozen_at':None}, {'rule':{'direction':'震荡','score':50}},
    {'rule':{'direction':'证据不足','score':None}},
])
def test_followups_hindsight_intraday_and_unclear_direction_are_not_exante_hits(snap):
    state,result=r.reconcile(record(**snap),quote(),at('2026-11-09T16:00:00'))
    assert state=='REVIEWED' and result['actual_pct']==2.
    assert not result['eligible'] and 'direction_match' not in result


def test_raw_price_and_source_return_mismatch_excluded_for_company_action_or_revision():
    state,result=r.reconcile(record(),quote(close=5.,source_pct=0.),at('2026-11-09T16:00:00'))
    assert state=='BASIS_MISMATCH' and not result['eligible']


def test_no_baseline_or_calendar_keeps_original_gap():
    item=record();item['target_date']=None
    assert r.reconcile(item,quote(),at('2026-11-09T16:00:00'))[0]=='UNAVAILABLE'
    assert r.reconcile(record(baseline_close=None),quote(),at('2026-11-09T16:00:00'))[0]=='UNAVAILABLE'


def test_materialization_freezes_exact_day_raw_close_and_cannot_overwrite_original(monkeypatch):
    from stock_shared import trend_learning
    batch = MagicMock()
    monkeypatch.setattr(trend_learning, 'materialize', batch)
    conn=MagicMock()
    payload={'message':'测试','profile':'daily','items':[{'symbol':'000001.SZ','name':'平安银行','as_of':'2026-11-06',
        'target_date':'2026-11-09','rule':{'direction':'偏涨'},'evidence':[{'id':'000001.SZ:daily','bars':[
            {'date':'2026-11-05','raw_close':9},{'date':'2026-11-06','raw_close':10}]}]}]}
    original=deepcopy(payload)
    r.materialize(conn,'job',payload)
    sql,args=conn.execute.call_args.args
    assert 'ON CONFLICT(job_id,symbol) DO NOTHING' in sql
    assert args[-1].obj['baseline_close']==10 and payload==original
    batch.assert_called_once_with(conn, 'job', payload)


def test_automatic_review_never_runs_on_calendar_blocked_days(monkeypatch):
    run=MagicMock(side_effect=AssertionError('review must not run'))
    monkeypatch.setattr(r,'run_review',run)
    class Clock:
        @staticmethod
        def now(tz):return at('2026-11-08T16:00:00')
    monkeypatch.setattr(r,'datetime',Clock)
    monkeypatch.setattr(r.trading_calendar,'block_reason',lambda now:'非交易日')
    async def stop(_):raise asyncio.CancelledError()
    monkeypatch.setattr(r.asyncio,'sleep',stop)
    with pytest.raises(asyncio.CancelledError):asyncio.run(r.worker())
    run.assert_not_called()
