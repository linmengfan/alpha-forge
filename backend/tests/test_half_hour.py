from datetime import date, datetime, timezone
from unittest.mock import MagicMock

import httpx
import polars as pl
import pytest
from apscheduler.triggers.cron import CronTrigger

from stock_shared import half_hour, market, trading_calendar
from app.services.ext_data import ExtConfigStore


def test_customer_gateway_overrides_the_java_source(monkeypatch):
    monkeypatch.setenv("STOCK_QUOTE_BASE_URL", "http://center:9000/")
    monkeypatch.setenv("STOCK_QUOTE_API_KEY", "secret")
    assert market.service_url(None) == "http://center:9000"
    monkeypatch.setenv("STOCK_QUOTE_BASE_URL", "https://www.laogoudata.cn/api")
    assert market.service_url(None) == "https://www.laogoudata.cn"
    assert market.normalize_quote_origin("https://www.laogoudata.cn/api/") == "https://www.laogoudata.cn"
    assert market.service_headers() == {"X-Api-Key": "secret"}
    monkeypatch.delenv("STOCK_QUOTE_API_KEY")
    assert market.service_headers() == {}


def test_saved_quote_key_is_used_for_requests(monkeypatch, tmp_path):
    from app.config import settings
    from app import secrets_store
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setenv("STOCK_QUOTE_API_KEY", "from-env")
    secrets_store.save({"quote_api_key": "from-ui-key"})
    assert market.service_headers() == {"X-Api-Key": "from-ui-key"}
    now = datetime(2026, 11, 5, 2, 49, tzinfo=timezone.utc)
    assert half_hour.slot_for(now).isoformat() == "2026-11-05T10:30:00+08:00"
    trigger = CronTrigger(minute="0,30", timezone=market.CN)
    nxt = trigger.get_next_fire_time(None, now)
    assert nxt.isoformat() == "2026-11-05T11:00:00+08:00"


def test_calendar_preserves_last_close_over_holiday(monkeypatch):
    monkeypatch.setattr(trading_calendar, "_cache", {})
    response = MagicMock()
    response.json.return_value = {"items":[{"date":"2026-09-30","isTradingDay":True},
                                          {"date":"2026-10-01","isTradingDay":False}]}
    monkeypatch.setattr(httpx,"get",lambda *a,**kw:response)
    assert half_hour.last_session("http://stock",datetime(2026,10,1,18,tzinfo=market.CN)) == (False,date(2026,9,30))
    response.json.return_value["items"][-1]["isTradingDay"] = None
    trading_calendar._cache.clear()
    with pytest.raises(ValueError):
        half_hour.last_session("http://stock",datetime(2026,10,1,18,tzinfo=market.CN))


def test_close_corrections_compare_actual_prices():
    bars = pl.from_dicts([dict(symbol="000001.SZ",date=date(2026,11,5),open=10.,high=11.,low=9.,close=10.,volume=3.,amount=30.)])
    assert half_hour.changes(bars,bars).height == 0
    assert half_hour.changes(bars,bars.with_columns(pl.lit(10.5).alias("close"))).height == 1


def test_failed_quote_batches_never_publish_false_success(monkeypatch, tmp_path):
    from app.market_data import client
    monkeypatch.setattr(market,"equity_universe",lambda:["000001.SZ"])
    fake = MagicMock()
    fake.quotes.get.side_effect = httpx.ReadTimeout("timeout")
    monkeypatch.setattr(client,"get_realtime_client",lambda:fake)
    stats = {}
    with pytest.raises(ValueError):
        half_hour.refresh_intraday(MagicMock(), half_hour.slot_for(datetime.now(market.CN)),stats)
    assert stats == {"received":0, "missing":1}


def test_partial_slot_publishes_only_verified_rows(monkeypatch,tmp_path):
    from app.market_data import client
    now = datetime.now(market.CN)
    slot = half_hour.slot_for(now)
    fake = MagicMock()
    fake.quotes.get.return_value = [
        {"symbol":"000001.SZ","timestamp":int(now.timestamp()*1000),"last_price":10,"volume":9,"amount":11},
        {"symbol":"600000.SH","timestamp":int(now.timestamp()*1000)-86400000, "last_price":7},
    ]
    monkeypatch.setattr(client,"get_realtime_client",lambda:fake)
    monkeypatch.setattr(market,"equity_universe",lambda:["000001.SZ","600000.SH"])
    monkeypatch.setattr(half_hour.storage,"connect",MagicMock())
    capture = MagicMock()
    monkeypatch.setattr(half_hour.storage,"capture_file",capture)
    repo=MagicMock()
    repo.store.data_dir=tmp_path
    stats={}
    assert half_hour.refresh_intraday(repo,slot,stats) == "partial"
    assert stats["missing"] == stats["received"] == stats["changed"] == 1
    assert capture.call_count == 2
    assert list((tmp_path/"ext_data"/"ashare_half_hour_quotes"/"timeseries").rglob("part.parquet"))
    assert ExtConfigStore(tmp_path).get("ashare_half_hour_quotes")
    assert pl.read_parquet(next(tmp_path.rglob("*.parquet")))["symbol"].to_list() == ["000001.SZ"]


def test_schedule_stops_firing_at_18():
    now = datetime(2026, 11, 9, 17, 40, tzinfo=market.CN)
    nxt = half_hour.schedule_trigger().get_next_fire_time(None, now)
    assert nxt.isoformat() == "2026-11-10T00:00:00+08:00"


def test_confirmed_history_requires_qualified_code_and_closed_session(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(market.httpx,"Client",fake)
    response = fake.return_value.__enter__.return_value.get.return_value
    meta={"symbol":"920000","period":"daily","adjustment":"RAW","fetchedAt":"2026-11-05T14:32:00+08:00"}
    row=dict(code="920000",at="2026-11-05",open=11.0,high=12.0,low=10.8,close=11.2,
             volumeLots=40,turnoverYuan=44800,ohlcStatus="VALID")
    response.json.return_value={"total":1,"items":[row],"meta":meta}
    day=date(2026,11,5)
    assert market.java_history("http://stock","920000.BJ",day,day).is_empty()
    meta["fetchedAt"]="2026-11-05T16:05:00+08:00"
    assert market.java_history("http://stock","920000.BJ",day,day)["symbol"].to_list()==["920000.BJ"]
    row["code"]="000001"
    with pytest.raises(ValueError):
        market.java_history("http://stock","920000.BJ",day,day)


def test_list_pagination_rejects_mixed_snapshots():
    api=MagicMock()
    pages=[{"total":2,"items":[1],"meta":{"fetchedAt":"first"}},
           {"total":2,"items":[2],"meta":{"fetchedAt":"second"}}]
    api.get.return_value.json.side_effect=pages
    with pytest.raises(ValueError):
        market.service_pages(api,"/api/v2/stocks/list",scope="all")


def test_close_verifier_updates_environment_only_on_closed_dates(monkeypatch):
    from app.jobs import daily_pipeline
    from app.services import market_mainline, preferences
    repo = MagicMock()
    day = date(2026, 11, 5)
    update = MagicMock()
    mainline = MagicMock()
    monkeypatch.setattr(daily_pipeline, "update_market_regime", update)
    monkeypatch.setattr(market_mainline, "compute_mainline_incremental", mainline)
    monkeypatch.setattr(preferences, "get_pipeline_regime_enabled", lambda: False)
    half_hour.refresh_close_environment(repo, day, [day])
    update.assert_not_called()
    mainline.assert_not_called()
    monkeypatch.setattr(preferences, "get_pipeline_regime_enabled", lambda: True)
    half_hour.refresh_close_environment(repo, day, [day])
    update.assert_called_once_with(repo, as_of=day)
    assert [c.kwargs for c in mainline.call_args_list] == [
        {"today": day, "kind": k, "revised_dates": [day]} for k in ("concept", "industry")]
