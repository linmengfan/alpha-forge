from datetime import date, datetime, timedelta
import inspect
from unittest.mock import Mock

import pytest
from stock_shared import intraday_board as b

D = date(2026, 11, 6)


def at(hour, minute):
    return datetime(2026, 11, 6, hour, minute, tzinfo=b.market.CN)


def test_lunch_reopening_and_holidays(monkeypatch):
    monkeypatch.setattr(
        b,
        "calendar",
        lambda *args: {D: True, D - timedelta(days=1): True, D + timedelta(days=1): False},
    )
    assert b.session("stock", at(9, 29)) == ("before", D - timedelta(days=1))
    assert b.session("stock", at(9, 30)) == ("morning", D)
    assert b.session("stock", at(11, 30)) == ("lunch", D)
    assert b.session("stock", at(13, 0)) == ("afternoon", D)
    assert b.session("stock", at(15, 0)) == ("closed", D)
    assert b.session("stock", at(12, 0) + timedelta(days=1)) == ("holiday", D)
    assert b.fresh(at(11, 29), D, "lunch", at(12, 20))
    assert not b.fresh(at(12, 59), D, "afternoon", at(13, 1))
    assert not b.fresh(at(13, 2), D, "afternoon", at(13, 1))
    assert not b.fresh(at(13, 0), D, "afternoon", at(13, 4))


def test_market_coverage_gaps_units_and_index_identity():
    codes = ["000001", "600000", "920000", "600001", "600002", "600003"]
    universe = {
        k: {
            "name": k,
            "symbol": k + (".SZ" if k == "000001" else ".BJ" if k == "920000" else ".SH"),
            "industry": "设备",
        }
        for k in codes
    }
    rows = [
        {
            "code": code,
            "price": 10,
            "changePct": pct,
            "turnoverYuan": amount,
            "quoteTime": at(10, 0).isoformat(),
        }
        for code, pct, amount in zip(codes, [5, -3, 0, 1, 2, -2], [22, None, 33, 10, 11, 12])
    ]
    rows[3]["quoteTime"] = at(9, 50).isoformat()
    rows[4]["price"] = 0
    rows.append(rows[5])
    rows.append({**rows[0], "code": "AAPL"})
    indices = [
        {
            "symbol": "000001.SH",
            "price": 3670.1,
            "changePct": -1.15,
            "quoteTime": at(10, 1).isoformat(),
        }
    ]
    p = b.summarize(universe, rows, indices, D, "morning", at(10, 1))
    assert p["coverage"] == 3 and (p["stale"], p["invalid"], p["missing"]) == (1, 1, 1)
    assert (p["up"], p["flat"], p["down"]) == (1, 1, 1)
    assert p["amount"] == 55 and p["amountCount"] == 2
    assert p["indices"][0]["price"] == 3670.1 and p["gainers"][0]["symbol"] == "000001.SZ"
    assert sum(x["count"] for x in p["distribution"]) == 3
    assert [x["symbol"] for x in p["active"]] == ["920000.BJ", "000001.SZ"]
    with pytest.raises(ValueError):
        b.summarize(universe, rows[:1], indices, D, "morning", at(10, 1))


def test_bad_source_contract_rejected(monkeypatch):
    payload = {
        "meta": {
            "schemaVersion": "health-snapshot-v1",
            "timeField": "f124",
            "units": {"turnoverYuan": "万元", "changeRate": "%"},
        },
        "items": [],
        "total": 0,
    }

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            response = Mock()
            response.raise_for_status = Mock()
            response.json.return_value = payload
            return response

    monkeypatch.setattr(b, "_http_client", lambda timeout=80: FakeClient())
    with pytest.raises(ValueError):
        b.fetch_market("http://stock")
    client = Mock()
    client.get.return_value.json.return_value = {
        "meta": {"timeField": "f124"},
        "items": [{"code": "000001"}],
    }
    with pytest.raises(ValueError):
        b.batch_quotes(client, "http://stock", ["600000"])


def test_turnover_uses_real_records_once_per_slot():
    archive = [
        {"minute": 570, "amount": 10, "count": 90, "source": "archive", "asOf": "t0"},
        {"minute": 600, "amount": 20, "count": 90, "source": "archive", "asOf": "t1"},
    ]
    data = b.turnover_series(100, archive, [(600, 21, 95, "t2"), (601, 22, 20, "t3")])
    assert [p["amount"] for p in data] == [10, 21]
    assert [p["source"] for p in data] == ["archive", "minute"]


def test_live_radar_uses_only_accepted_quotes_and_handles_legacy_samples():
    symbols = ["600001.SH", "600002.SH", "600003.SH", "920001.BJ", "920002.BJ"]
    universe = {s[:6]: {"symbol": s, "name": s, "industry": "设备"} for s in symbols}
    raw = [
        {
            "code": s[:6],
            "price": 10,
            "turnoverYuan": 100,
            "quoteTime": at(10, 0).isoformat(),
            "changePct": pct,
            "volumeRatio": ratio,
        }
        for s, pct, ratio in zip(symbols, [5, 1, 0, -5, 8], [2, 1, 0, None, 500])
    ]
    raw[-1]["quoteTime"] = at(9, 32).isoformat()
    indices = [
        {
            "symbol": "000001.SH",
            "price": 3000,
            "pct": 9,
            "changePct": 2.5,
            "quoteTime": at(10, 0).isoformat(),
        },
        {
            "symbol": "399001.SZ",
            "price": 10000,
            "changePct": 2.5,
            "quoteTime": at(10, 0).isoformat(),
        },
    ]
    p = b.summarize(universe, raw, indices, D, "morning", at(10, 1))
    result = b.radar(p)
    axes = {a["key"]: a["value"] for a in result["axes"]}
    assert p["emotionInputs"]["volumeCount"] == 3
    assert p["emotionInputs"]["meanVolumeRatio"] == 1
    assert axes["money"] == 53 and axes["index"] == 100 and axes["speculation"] == 50
    assert result["used"] == 6 and result["score"] == round(sum(axes.values()) / 6)
    p["emotionInputs"]["volumeCount"] = 1
    assert b.radar(p)["axes"][2]["value"] is None
    del p["emotionInputs"]
    old = b.radar(p)
    assert old["used"] == 4 and old["axes"][2]["value"] is None and old["axes"][5]["value"] is None
    p["indices"] = []
    assert b.radar(p)["score"] is None


def test_groups_are_scored_and_limit_picks_must_reach_the_board_limit():
    symbols = {
        "000001.SZ": 10.0,
        "600000.SH": 9.0,
        "300001.SZ": 19.9,
        "688001.SH": 12.0,
        "920001.BJ": 29.9,
    }
    universe = {}
    raw = []
    for symbol, change in symbols.items():
        code = symbol[:6]
        universe[code] = {"symbol": symbol, "name": "ST示例" if symbol.startswith("600") else symbol, "industry": "设备", "concepts": ["算力", "设备"]}
        raw.append({"code": code, "price": 10, "changePct": change, "turnoverYuan": 100, "quoteTime": at(10, 0).isoformat()})
    for code, change in (("000002", 3), ("000003", 2), ("000004", 1)):
        universe[code] = {"symbol": code + ".SZ", "name": code, "industry": "银行", "concepts": ["银行"]}
        raw.append({"code": code, "price": 10, "changePct": change, "turnoverYuan": 50, "quoteTime": at(10, 0).isoformat()})
    point = b.summarize(universe, raw, [], D, "morning", at(10, 1))
    assert point["sectors"][0]["name"] == "设备"
    assert point["sectors"][0]["score"] > point["sectors"][1]["score"]
    assert {item["name"] for item in point["concepts"]} == {"算力", "设备", "银行"}
    assert [item["symbol"] for item in point["limitUps"]] == ["000001.SZ", "300001.SZ", "920001.BJ"]
    sealed = b.publish_limits(point["limitUps"], {"000001.SZ": {"sealed": True}, "300001.SZ": {"sealed": False}})
    assert [item["symbol"] for item in sealed] == ["000001.SZ"]
    assert sealed[0]["seal"] == "sealed"
    industries, concepts = b.bucket_flow(
        [{"code": "000001", "industry": "设备", "morning": 20000, "afternoon": -5000, "close": 10000}],
        {"000001": ("算力",)},
    )
    assert industries["morning"][0] == {"name": "设备", "value": 2}
    assert concepts["afternoon"][0] == {"name": "算力", "value": -0.5}
    shift = b.session_shift([{"name": "设备", "pct": 1.2}], [{"name": "设备", "pct": -0.4}])
    assert shift[0]["flipped"] is True and shift[0]["delta"] == -1.6
    assert "DO UPDATE" not in inspect.getsource(b.save_tape)
    assert "DO NOTHING" in inspect.getsource(b.save_tape)
