import asyncio
from copy import deepcopy
from datetime import date, timedelta
import json
from unittest.mock import MagicMock

import pytest

from stock_shared import trend_contract as c, trend_runtime as rt, trend_store as store
from stock_shared.trend_evidence import resolve


def artifact(**kw):
    definition = c.Skill(name="test-skill", description="核对冻结证据", body="只解释已有冻结数据，不能执行额外工具。", **kw).model_dump()
    return {"name":"test-skill", "version":1, "digest":store.digest(definition), "definition":definition}


def item():
    return {"symbol":"000001.SZ","name":"平安银行","as_of":"2026-11-06","rule":{"score":50},
            "evidence":[{"id":"000001.SZ:daily","bars":[]}],"status":"PENDING"}


def report():
    return {"sections":{d:{"finding":"已有证据不足以推断持续性", "evidence":["000001.SZ:daily"], "gap":"缺少对应完整资料"} for d in c.DIMENSIONS}}


def call(name, args, ident="t1"):
    return {"id":ident,"type":"function","function":{"name":name,"arguments":json.dumps(args,ensure_ascii=False)}}


def test_scope_preserves_explicit_stocks_and_rejects_exclusion_and_overlimit():
    stocks=[dict(symbol="000001.SZ",name="平安银行",listed=True,holding=True,watchlisted=True),dict(symbol="600000.SH",name="浦发银行",listed=True,holding=False)]
    assert [r['symbol'] for r in resolve("比较600000与000001","holding",[],stocks)]==["600000.SH","000001.SZ"]
    assert resolve("分析持有","explicit",[],stocks)==stocks[:1]
    with pytest.raises(ValueError):resolve("不要000001","explicit",[],stocks)
    with pytest.raises(ValueError):resolve("000001.SH","explicit",[],stocks)
    with pytest.raises(ValueError):resolve("陌生公司","explicit",[],stocks)
    with pytest.raises(ValueError):resolve("自选","watchlisted",[],stocks[:1]*11)


def test_import_is_data_and_cannot_add_execution_permissions():
    s=c.import_markdown('---\nname: sample\ndescription: 财务证据核对\ndisable-model-invocation: true\n---\n只使用当前证据，缺失必须如实说明。')
    assert not s.model_invocable and s.user_invocable
    with pytest.raises(ValueError):c.import_markdown('---\nname: sample\nallowed-tools: [shell]\n---\n任意执行')
    with pytest.raises(ValueError):c.Skill(name='bad',description='测试描述内容',body='测试正文足够长度内容',resources={'../../secret':'no'})


def test_frozen_skill_versions_permissions_resources_and_scope():
    old=artifact(resources={'notes':'A'*4000})
    new=deepcopy(old);new['definition']['body']='changed'
    i=item()
    with pytest.raises(ValueError):rt.invoke('skill_resource_read',{'name':'test-skill','resource_id':'notes'},i,[old])
    value=rt.invoke('skill_load',{'name':'test-skill'},i,[old])
    assert value['body']!=new['definition']['body'] and value['version']==1
    value=rt.invoke('skill_resource_read',{'name':'test-skill','resource_id':'notes'},i,[old])
    assert len(value['text'])==3000 and value['next_offset']==3000
    with pytest.raises(ValueError):rt.invoke('evidence_read',{'evidence_id':'600000.SH:daily'},i,[old])
    with pytest.raises(ValueError):rt.invoke('shell',{'command':'x'},i,[old])
    with pytest.raises(ValueError):rt.invoke('skill_load',{'name':'test-skill'},item(),[artifact(model_invocable=False)])


def test_query_stock_flow_identifies_inflow_for_the_current_stock_only(monkeypatch):
    monkeypatch.setattr(rt, "read_stock_flow", lambda symbol: {"net_yuan": 1.5e8, "as_of": "2026-12-11", "source": "laogou.quote"})
    row = item()
    card = rt.invoke("query_stock_flow", {}, row, [])
    assert card["symbol"] == "000001.SZ" and card["direction"] == "流入" and card["net_yi"] == 1.5
    assert row["evidence"][-1]["id"] == "000001.SZ:flow"
    with pytest.raises(ValueError):
        rt.invoke("query_stock_flow", {"symbol": "600000.SH"}, item(), [])


def _closes(values):
    return [{"date": f"2026-01-{index+1:02d}", "raw_close": price, "close": price, "volume": 100} for index, price in enumerate(values)]


def test_one_day_spike_that_is_given_back_is_not_repeated_main_force():
    closes = [10] * 12 + [10.8, 10.25]
    result = c.assess_move_style(_closes(closes), [{"net_yuan": 1e6}])
    assert result["label"] == "一日游"


def test_repeated_inflow_with_held_gain_is_main_force():
    price = 10.0
    closes = [price]
    for _ in range(15):
        price *= 1.02
        closes.append(round(price, 4))
    flows = [{"net_yuan": 2e6}, {"net_yuan": 1e6}, {"net_yuan": 3e6}, {"net_yuan": -1e6}]
    assert c.assess_move_style(_closes(closes), flows)["label"] == "主力经常做"
    assert c.assess_move_style(_closes(closes), [{"net_yuan": 2e6}])["label"] == "连续上涨"


def test_unfinished_spike_is_not_called_a_one_day_move():
    assert c.assess_move_style(_closes([10] * 10 + [10.8]), None)["label"] == "冲高待验证"
    assert c.assess_move_style(_closes([10, 10.2, 10.1]), None)["label"] == "证据不足"


def test_missing_stock_flow_is_not_treated_as_outflow(monkeypatch):
    monkeypatch.setattr(rt, "read_stock_flow", lambda symbol: {"net_yuan": None, "as_of": None, "source": "missing"})
    assert rt.invoke("query_stock_flow", {}, item(), [])["direction"] == "缺失"
    assert c.classify_flow(-2) == "流出" and c.classify_flow(0) == "持平"


def test_report_requires_six_dimensions_valid_refs_and_no_numeric_rewrite():
    valid=report();assert c.validate_report(valid,item()['evidence'])==valid
    invalid=deepcopy(valid);invalid['sections']['技术面']['evidence']=['other']
    with pytest.raises(ValueError):c.validate_report(invalid,item()['evidence'])
    invalid=deepcopy(valid);invalid['sections']['技术面']['finding']='趋势分99'
    with pytest.raises(ValueError):c.validate_report(invalid,item()['evidence'])
    invalid=deepcopy(valid);del invalid['sections']['估值']
    with pytest.raises(ValueError):c.validate_report(invalid,item()['evidence'])


def test_deterministic_rule_sample_and_missing_funds_are_not_actual_zero():
    rows=[dict(date=str(date(2026,1,1)+timedelta(days=i)),close=10+i/20,high=11+i/20,low=9+i/20,volume=100.) for i in range(40)]
    assert c.score(rows[:34])['score'] is None
    result=c.score(rows)
    assert 0<=result['score']<=100 and result['signals']['funds']==0
    assert any('资金缺失' in w for w in result['missing'])
    assert 'referenceMovePct' in result and result['action']=='无法建议'


def runtime_store(monkeypatch, payload):
    state={'id':'j','status':'RUNNING','payload':deepcopy(payload)};events=[]
    monkeypatch.setattr(store,'get_job',lambda _:deepcopy(state))
    def checkpoint(ident,payload,status='RUNNING'):
        if state['status']!='RUNNING':return False
        state.update(payload=deepcopy(payload),status=status);return True
    monkeypatch.setattr(store,'checkpoint',checkpoint)
    monkeypatch.setattr(store,'event',lambda kind,payload,*args:events.append((kind,deepcopy(payload))))
    return state,events


def test_loop_loads_skill_handles_every_tool_call_and_checkpoints(monkeypatch,tmp_path):
    payload={'message':'分析','model':{},'time_note':'冻结','evidence_hash':'frozen','skills':[artifact()],'items':[item()]}
    state,events=runtime_store(monkeypatch,payload)
    responses=[{'role':'assistant','content':'','tool_calls':[call('skill_load',{'name':'test-skill'}),call('evidence_read',{'evidence_id':'000001.SZ:daily'},'t2'),call('shell',{},'t3'),call('skill_load',{'name':'test-skill'},'t4')]},
               {'role':'assistant','content':'','tool_calls':[call('submit_report',report())]}]
    async def model(*args):return responses.pop(0),None
    monkeypatch.setattr(rt,'model_step',model)
    asyncio.run(rt.run(state,tmp_path))
    assert state['status']=='COMPLETED'
    stock=state['payload']['items'][0]
    assert stock['calls']==2 and stock['loaded']==['test-skill']
    tools=[p for k,p in events if k=='tool_result']
    assert len(tools)==5 and tools[2]['status']==tools[3]['status']=='ERROR'
    assert state['payload']['coverage']=={'total':1,'completed':1,'failed':0}


def test_resume_reuses_completed_items_and_never_resets_call_budget(monkeypatch,tmp_path):
    done=item();done.update(status='COMPLETED',report=report(),calls=2)
    exhausted=item();exhausted.update(calls=6,status='FAILED')
    payload={'message':'继续','model':{},'time_note':'冻结','evidence_hash':'frozen','skills':[artifact()],'items':[done,exhausted]}
    state,_=runtime_store(monkeypatch,payload)
    model=MagicMock(side_effect=AssertionError('must not call model'))
    monkeypatch.setattr(rt,'model_step',model)
    asyncio.run(rt.run(state,tmp_path))
    model.assert_not_called();assert state['status']=='PARTIAL'
    assert state['payload']['items'][0]['report']==report()


def test_cancellation_wins_over_inflight_model_result(monkeypatch,tmp_path):
    payload={'message':'分析','model':{},'time_note':'冻结','evidence_hash':'frozen','skills':[artifact()],'items':[item()]}
    state,events=runtime_store(monkeypatch,payload)
    async def model(*args):
        state['status']='CANCELLED'
        return {'role':'assistant','content':'','tool_calls':[call('submit_report',report())]},None
    monkeypatch.setattr(rt,'model_step',model)
    with pytest.raises(asyncio.CancelledError):asyncio.run(rt.run(state,tmp_path))
    assert state['status']=='CANCELLED' and not any(k=='tool_result' for k,p in events)


def test_search_web_uses_deepseek_for_the_current_stock_and_keeps_scores(monkeypatch):
    secret = "sk-search-secret"
    sent = []

    def fetch(key, query):
        sent.append((key, query))
        return {"results": [
            {"title": "公司公告", "url": "https://www.cninfo.com.cn/notice", "site_name": "巨潮资讯",
             "summary": "公司回应", "content": "正文片段", "date": "2026-12-11"},
            {"title": "脚本", "url": "javascript:alert(1)", "summary": "不能进入证据"},
            {"title": "转载", "url": "https://www.cninfo.com.cn/notice", "summary": "同一链接"},
            {"title": "媒体", "url": "https://news.example.com/a", "summary": "转述", "content": "另一片段"},
        ]}

    monkeypatch.setattr(rt, "search_credentials", lambda item: secret)
    monkeypatch.setattr(rt, "fetch_deepseek_search", fetch)
    row = item()
    budget = {"used": 0}
    card = rt.invoke("search_web", {"query": "最新公告"}, row, [], budget)
    assert card["status"] == "AVAILABLE" and card["id"] == "000001.SZ:web:1"
    assert card["items"][0]["official_domain"] is True and card["items"][1]["official_domain"] is False
    assert len(card["items"]) == 2 and sent == [(secret, "000001 平安银行 最新公告")]
    assert secret not in json.dumps(card, ensure_ascii=False)
    assert row["rule"]["score"] == 50 and row["evidence"][-1]["id"] == card["id"] and budget["used"] == 1
    with pytest.raises(ValueError):
        rt.invoke("search_web", {"query": "公告", "symbol": "600000.SH"}, item(), [])


def test_search_web_stops_at_stock_and_job_limits_without_calling_deepseek(monkeypatch):
    monkeypatch.setattr(rt, "fetch_deepseek_search", lambda *args: (_ for _ in ()).throw(AssertionError("不应发起搜索")))
    monkeypatch.setattr(rt, "search_credentials", lambda item: "sk-search-secret")
    blocked = item()
    blocked["web_searches"] = 2
    assert rt.invoke("search_web", {"query": "业绩"}, blocked, [], {"used": 0})["status"] == "BUDGET"
    job = item()
    assert rt.invoke("search_web", {"query": "业绩"}, job, [], {"used": 6})["status"] == "BUDGET"
    assert job.get("web_searches", 0) == 0


def test_search_web_reports_missing_deepseek_and_failed_requests(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(rt, "search_credentials", lambda item: None if calls["n"] == 0 else "sk-search-secret")
    monkeypatch.setattr(rt, "fetch_deepseek_search", lambda *args: (_ for _ in ()).throw(TimeoutError("offline")))
    missing = rt.invoke("search_web", {"query": "为什么下跌"}, item(), [], {"used": 0})
    assert missing["status"] == "NOT_CONFIGURED" and missing["items"] == []
    calls["n"] = 1
    budget = {"used": 0}
    failed = item()
    card = rt.invoke("search_web", {"query": "年报"}, failed, [], budget)
    assert card["status"] == "FAILED" and failed["web_searches"] == 1 and budget["used"] == 1
    long_query = "公告" * 80
    monkeypatch.setattr(rt, "fetch_deepseek_search", lambda key, query: sent.append(query) or {"results": []})
    sent = []
    clipped = item()
    result = rt.invoke("search_web", {"query": long_query}, clipped, [], {"used": 0})
    assert result["query_truncated"] is True and len(sent[0]) == 128 and result["status"] == "EMPTY"
    assert "search_web" in {tool["function"]["name"] for tool in c.tool_schemas()}
    assert "search_web" not in {tool["function"]["name"] for tool in c.tool_schemas(c.MARKET_TOOLS)}


def test_interrupted_tool_batch_completes_protocol_without_reexecuting_tools():
    messages=[{'role':'assistant','tool_calls':[call('skill_load',{},'a'),call('evidence_read',{},'b')]},
              {'role':'tool','tool_call_id':'a','content':'{}'}]
    rt.repair_interrupted_tools(messages)
    assert messages[-1]['tool_call_id']=='b' and 'ERROR' in messages[-1]['content']
    rt.repair_interrupted_tools(messages)
    assert len(messages)==3
