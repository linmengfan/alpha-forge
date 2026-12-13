from copy import deepcopy
from datetime import date
from unittest.mock import MagicMock

import pytest

from stock_shared import trend_learning as learning


def record(expected=1., actual=2., state='REVIEWED', **snap):
    return {'job_id':'job', 'symbol':'000001.SZ', 'as_of':date(2026,11,6), 'target_date':date(2026,11,9), 'state':state,
            'snapshot':{'profile':'daily', 'frozen_at':'2026-11-08T20:00:00+08:00', 'requested_at':'2026-11-08T19:00:00+08:00',
                        'rule':{'referenceMovePct':expected,'direction':'偏涨'}, **snap},
            'outcome':{'actual_pct':actual,'eligible':True,'direction_match':actual is not None and actual>0}}


def test_aggregate_pairs_the_same_sample_and_preserves_zero():
    rows=[record(1,2),record(-1,-2),record(0,0),record(9,None,'PENDING'),record(None,3)]
    rows[1]['outcome']['direction_match']=True
    rows[2]['outcome']['eligible']=False
    m=learning.summarize(rows)
    assert m['total']==5 and m['reviewed']==4 and m['review_rate']==80
    assert m['paired']==3 and m['paired_expected_pct']==0 and m['mean_actual_pct']==0
    assert m['mae_pp']==.6667 and m['mean_expected_pct']==2.25
    assert m['up']==2 and m['down']==1 and m['flat']==1 and m['positive_rate']==50
    assert m['eligible']==3 and m['matched']==3 and m['direction_match_rate']==100
    assert m['target_days']==1


@pytest.mark.parametrize('patch',[{'profile':'intraday'},{'parent_id':'original'},
    {'frozen_at':'2026-11-09T09:30:00+08:00'},{'requested_at':'2026-11-09T16:00:00+08:00'},
    {'frozen_at':None},{'frozen_at':'2026-11-08T20:00:00'}, {'requested_at':'bad'}])
def test_historical_followup_intraday_and_unverifiable_times_excluded(patch):
    m=learning.summarize([record(**patch)])
    assert m['reviewed']==1 and m['excluded']==1
    assert m['paired']==0 and m['eligible']==0 and m['mean_actual_pct'] is None
    assert m['direction_match_rate'] is None


@pytest.mark.parametrize('state',['PENDING','WAITING_DATA','BASIS_MISMATCH','UNAVAILABLE'])
def test_pending_invalid_and_basis_mismatch_do_not_become_success_or_zero(state):
    m=learning.summarize([record(actual=5,state=state)])
    assert m['paired']==0 and m['prospective']==0 and m['mean_actual_pct'] is None
    assert m['review_rate']==0
    assert learning.record_view(record(state=state))['error_pp'] is None


def test_missing_reference_not_treated_as_zero_and_neutral_has_return_but_not_direction():
    row=record(0,0);row['outcome']['eligible']=False
    m=learning.summarize([row,record(None,2)])
    assert m['paired']==1 and m['mae_pp']==0 and m['mean_actual_pct']==0
    assert m['eligible']==1
    m=learning.summarize([])
    assert m['review_rate'] is None and m['mean_expected_pct'] is None


def test_record_view_signed_percentage_point_deviation():
    assert learning.record_view(record(1,-2))['error_pp']==-3
    assert learning.record_view(record(None,0))['error_pp'] is None


@pytest.mark.parametrize('score',[0,40,50,60,73,100])
def test_frozen_score_is_visible_before_close_without_recalculation(score):
    row=record(state='PENDING',actual=None,rule={'score':score,'direction':'偏涨','referenceMovePct':9.9,'version':'original-v1'})
    before=deepcopy(row)
    view=learning.record_view(row)
    assert view['score']==score and view['score_version']=='original-v1'
    assert view['actual_pct'] is None and row==before


@pytest.mark.parametrize('score',[None,True,False,'73',float('nan'),float('inf'),-1,101])
def test_missing_or_invalid_score_is_not_invented_or_counted_as_zero(score):
    row=record(rule={'score':score,'direction':'偏涨','referenceMovePct':2.})
    assert learning.record_view(row)['score'] is None
    m=learning.summarize([row])
    assert m['score_count']==0 and m['mean_score'] is None


def test_average_score_uses_only_original_scored_records_including_zero():
    rows=[record(rule={'score':score,'direction':'震荡'}) for score in (0,70,100,None)]
    m=learning.summarize(rows)
    assert m['score_count']==3 and m['mean_score']==56.6667
    assert '平均评估分 56.7 / 100' in '\n'.join(learning.review_text(m,{'label':'测试'}))
    assert learning.summarize([])['mean_score'] is None


def test_batch_freezes_existing_strategy_without_inventing_legacy_version():
    payload={'message':'筛选十只','scope':'screen','selection':{'rule':'technical_any','rule_label':'原规则'},
             'items':[{'symbol':'000001.SZ','rule':{'version':'original'}}],
             'skills':[{'name':'trend-evidence','version':2,'digest':'frozen','definition':{'body':'private instructions'}}]}
    before=deepcopy(payload)
    batch=learning.batch_snapshot(payload)
    assert batch['strategy']['version'] is None and '历史任务' in batch['strategy']['provenance']
    assert batch['bound_skills']==[{'name':'trend-evidence','version':2,'digest':'frozen'}]
    assert batch['score_versions']==['original'] and payload==before
    strategy={'id':'technical_any','version':'v2','digest':'new','label':'规则'}
    payload['selection']['strategy_snapshot']=strategy
    assert learning.batch_snapshot(payload)['strategy']==strategy


def test_actual_skill_usage_does_not_credit_unused_catalog(monkeypatch):
    monkeypatch.setattr(learning,'persist_summary',MagicMock())
    conn=MagicMock()
    payload={'message':'测试','items':[{'symbol':'000001.SZ','loaded':['used','used','unknown']}],
             'skills':[{'name':name,'version':2,'digest':name} for name in ['used','unused']]}
    learning.materialize(conn,'job',payload)
    inserts=[c for c in conn.execute.call_args_list if 'INSERT INTO alpha_forge.trend_skill_use' in c.args[0]]
    assert len(inserts)==1 and inserts[0].args[1]==('job','000001.SZ','used',2,'used')


def test_summary_and_feedback_do_not_claim_success_without_reviewed_evidence():
    m=learning.summarize([record(state='PENDING',actual=None)])
    text='\n'.join(learning.review_text(m,{'label':'筛选'}))
    assert '尚无可配对' in text and '0%' in text
    assert learning.feedback(m)['status']=='待观察'
    m=learning.summarize([record(actual=-2)])
    assert learning.feedback(m)['status']=='待验证'
    assert any('出现偏差' in line for line in learning.feedback(m)['suggestions'])


@pytest.mark.parametrize('new_records',[False,True])
def test_overview_latest_research_never_uses_an_older_batch(new_records,monkeypatch):
    from contextlib import contextmanager
    conn,cur=MagicMock(),MagicMock()
    conn.cursor.return_value.__enter__.return_value=cur
    jobs=[{'id':'new','status':'COMPLETED' if new_records else 'QUEUED','created_at':'2026-11-08'},
          {'id':'job','status':'COMPLETED','created_at':'2026-11-07'}]
    rows=[record() for _ in range(10)]
    if new_records:
        new=record(actual=-2);new['job_id']='new';rows.append(new)
    cur.execute.side_effect=[MagicMock(fetchall=MagicMock(return_value=value)) for value in [jobs,rows,[],[]]]
    @contextmanager
    def connection():yield conn
    monkeypatch.setattr(learning.storage,'connect',connection)
    data=learning.overview()
    assert data['latest_batch']['id']=='new'
    assert data['latest_batch']['metrics']['total']==int(new_records)
    assert data['latest_batch']['metrics']['direction_match_rate']==(0 if new_records else None)
    assert data['metrics']['matched']==10
