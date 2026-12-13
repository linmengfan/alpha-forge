from contextlib import contextmanager
from datetime import date, timedelta
from uuid import uuid4

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from stock_shared import research as api, research_engine as e


def frame():
    days = [date(2025, 4, 1) + timedelta(days=i) for i in range(61)]
    data = []
    for symbol in ("600000.SH", "920001.BJ"):
        for i, d in enumerate(days):
            price = 10.0 + i / 20
            data.append(
                dict(
                    symbol=symbol,
                    date=d,
                    open=price - 0.1,
                    high=price + 0.1,
                    low=price - 0.2,
                    close=price,
                    raw_close=price,
                    amount=1e8,
                    volume=300.0 if i == 60 else 100.0,
                )
            )
    return days, pl.from_dicts(data)


def daily():
    days, bars = frame()
    latest = (
        e.features(bars, days)
        .filter(pl.col("date") == days[-1])
        .with_columns(
            pl.col("symbol").str.slice(0, 6).alias("code"),
            pl.lit("样本").alias("name"),
            pl.lit("设备").alias("industry"),
            pl.col("raw_close").alias("source_close"),
            pl.lit(0.39).alias("source_pct"),
            pl.lit(0.5).alias("flow_yi"),
            pl.lit(150.0).alias("float_yi"),
        )
    )
    return e.apply_daily_evidence(latest)


def test_forward_only_indicators_and_market_scoped_tie_break():
    latest = daily()
    selected, _ = e.select(latest, "trend_breakout")
    assert selected["symbol"].to_list() == ["600000.SH", "920001.BJ"]
    assert selected["vol_ratio_5d"].to_list() == [3.0, 3.0]
    assert selected["small_float"].to_list() == [True, True]
    assert selected["small_float_strong_flow"].to_list() == [False, False]
    days, bars = frame()
    before = e.features(bars.filter(pl.col("date") != days[-1]), days[:-1])
    full = e.features(bars, days).filter(pl.col("date") != days[-1])
    assert before.select(*e.TECH).equals(full.select(*e.TECH))
    gap = e.features(bars.filter(pl.col("date") != days[30]), days).filter(
        pl.col("date") == days[-1]
    )
    assert gap["bullish_alignment"].null_count() == 2
    assert e.select(latest.with_columns(pl.lit(False).alias("unlocked")), "")[0].is_empty()


def test_unknown_funding_and_inconsistent_source_are_not_signals():
    rows = e.apply_daily_evidence(
        daily().with_columns(
            pl.lit(7.0).alias("source_pct"), pl.lit(None).cast(pl.Float64).alias("flow_yi")
        )
    )
    assert rows["small_float_strong_flow"].null_count() == 2
    assert rows["bullish_alignment"].null_count() == 2
    assert e.select(rows, "")[1] == 2
    with pytest.raises(Exception, match="未知研究规则"):
        e.select(rows, "made-up")


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    db = {}

    @contextmanager
    def locked(key):
        yield None

    monkeypatch.setattr(api, "locked", locked)
    monkeypatch.setattr(api.storage, "connect", lambda: locked(None))
    monkeypatch.setattr(api, "events", lambda conn, key: db.get(key, []))
    monkeypatch.setattr(
        api, "append", lambda conn, key, index, event: db.setdefault(key, []).append(dict(event))
    )
    monkeypatch.setattr(api, "snapshot", lambda req, **kw: (date(2025, 5, 31), daily(), 2))
    monkeypatch.setattr(api.ai_provider, "ai_configured", lambda: True)
    return TestClient(app), db


def test_snapshot_preserves_parameters_facts_and_retry_identity(client, monkeypatch):
    http, db = client
    key = str(uuid4())
    args = {
        "kind": "candidates",
        "request_id": key,
        "strategy": "bullish_alignment",
        "industry": "设备",
        "as_of": "2025-05-31",
    }
    a = http.post("/api/stock-research/jobs", json=args)
    assert a.status_code == 200
    b = http.post("/api/stock-research/jobs", json=args)
    assert a.json() == b.json() and len(db[api.PREFIX + key]) == 1
    assert a.json()["parameters"]["as_of"] == "2025-05-31"
    assert http.post("/api/stock-research/jobs", json={**args, "limit": 50}).status_code == 409
    assert (
        http.post(
            "/api/stock-research/jobs", json={**args, "kind": "stock", "symbol": "AAPL.US"}
        ).status_code
        == 422
    )
    calls = []

    async def invalid(*args, **kwargs):
        calls.append(1)
        return '{"items":[{"symbol":"AAPL.US","facts":["imaginary"],"risk":"r0"}]}'

    monkeypatch.setattr(api.ai_provider, "generate_ai_text", invalid)
    payload = {"request_id": str(uuid4())}
    url = f"/api/stock-research/jobs/{key}/interpret"
    assert http.post(url, json=payload).json()["status"] == "running"
    assert db[api.PREFIX + key][-1]["status"] == "failed"
    assert http.post(url, json=payload).json()["status"] == "failed" and len(calls) == 1

    async def valid(*args, **kwargs):
        return '{"items":[{"symbol":"600000.SH","facts":["m0"],"risk":"r0","assessment":"不足","reason":"单一价格缺少趋势证据","watch":"观察下一交易日量价能否确认"},{"symbol":"920001.BJ","facts":["s0"],"risk":"r0","assessment":"一致","reason":"均线方向保持一致","watch":"观察后续量能能否延续"}]}'

    monkeypatch.setattr(api.ai_provider, "generate_ai_text", valid)
    assert http.post(url, json={"request_id": str(uuid4())}).json()["status"] == "running"
    result = db[api.PREFIX + key][-1]
    assert result["status"] == "completed" and result["digest"] == a.json()["digest"]
    assert result["items"][1]["facts"] == ["均线多头 · 命中"]
    assert [x["symbol"] for x in a.json()["stocks"]] == ["600000.SH", "920001.BJ"]


def test_recommendation_requires_out_of_time_and_execution_evidence(monkeypatch):
    sample = {"days": 42, "block95Pp": [0.1, 0.3]}
    research = {
        "version": e.VERSION,
        "folds": {
            "validation": {"rules": {"trend_breakout": sample}},
            "holdout": {"end": "2026-11-05", "rules": {"trend_breakout": sample}},
        },
    }
    monkeypatch.setattr(e, "evaluation", lambda: research)
    assert e.approved(date(2026, 11, 6)) == []
    research["executionVerifiedRules"] = ["trend_breakout"]
    assert e.approved(date(2026, 11, 5)) == []
    assert e.approved(date(2026, 11, 6)) == ["trend_breakout"]
    research["folds"]["validation"]["rules"]["trend_breakout"] = {
        "days": 42,
        "block95Pp": [-0.02, 0.3],
    }
    assert e.approved(date(2026, 11, 6)) == []
