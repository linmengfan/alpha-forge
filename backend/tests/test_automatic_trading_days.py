from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from stock_shared import half_hour, intraday_board, market, trading_calendar as cal


@pytest.fixture(autouse=True)
def calendar_cache(monkeypatch):
    monkeypatch.setattr(cal, "_cache", {})


def at(day, hour=10):
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=market.CN)


def mock_calendar(monkeypatch, items):
    response = MagicMock()
    response.json.return_value = {"items": [{"date": day, "isTradingDay": active} for day, active in items.items()]}
    fetch = MagicMock(return_value=response)
    monkeypatch.setattr(cal.httpx, "get", fetch)
    return fetch


def test_weekend_makes_no_calendar_or_database_request_even_on_makeup_day(monkeypatch):
    fetch = MagicMock(side_effect=AssertionError("unexpected network"))
    connect = MagicMock(side_effect=AssertionError("unexpected database"))
    monkeypatch.setattr(cal.httpx, "get", fetch)
    monkeypatch.setattr(cal.storage, "connect", connect)
    assert cal.block_reason(at("2026-11-07")) == cal.HOLIDAY
    # Administrative make-up Sunday stays closed for A shares.
    assert cal.block_reason(at("2026-09-20")) == cal.HOLIDAY
    # UTC Friday evening is already Shanghai Saturday.
    assert cal.block_reason(datetime(2026, 11, 6, 17, tzinfo=timezone.utc)) == cal.HOLIDAY
    fetch.assert_not_called()
    connect.assert_not_called()


def test_holiday_unknown_and_trading_day_share_cached_calendar(monkeypatch):
    fetch = mock_calendar(monkeypatch, {"2026-10-01": False, "2026-10-08": True, "2026-10-09": None})
    assert cal.block_reason(at("2026-10-01"), "feed") == cal.HOLIDAY
    assert cal.block_reason(at("2026-10-08"), "feed") is None
    assert cal.block_reason(at("2026-10-09"), "feed") == cal.UNKNOWN
    assert cal.block_reason(at("2026-11-09"), "feed") == cal.UNKNOWN
    assert fetch.call_count == 1


def test_calendar_outage_fails_closed_and_does_not_retry_each_poll(monkeypatch):
    fetch = MagicMock(side_effect=httpx.ReadTimeout("offline"))
    monkeypatch.setattr(cal.httpx, "get", fetch)
    for _ in range(3):
        assert cal.block_reason(at("2026-11-09"), "feed") == cal.UNKNOWN
    assert fetch.call_count == 1


def test_next_sync_skips_weekends_holidays_and_year_boundary(monkeypatch):
    mock_calendar(monkeypatch, {"2026-11-09": True, "2026-10-01": False, "2026-10-02": False,
                               "2026-10-05": False, "2026-10-06": False, "2026-10-07": False,
                               "2026-10-08": True, "2027-01-01": False, "2027-01-04": True})
    assert cal.next_half_hour(at("2026-11-07"), "feed") == at("2026-11-09", 0)
    assert cal.next_half_hour(at("2026-10-01"), "feed") == at("2026-10-08", 0)
    assert cal.next_half_hour(at("2026-11-09"), "feed") == at("2026-11-09").replace(minute=30)
    assert cal.next_half_hour(at("2026-12-31", 23).replace(minute=59), "feed") == at("2027-01-04", 0)
    assert cal.next_half_hour(at("2027-01-05"), "feed") is None


def test_evening_sync_waits_until_the_next_morning(monkeypatch):
    mock_calendar(monkeypatch, {"2026-11-09": True, "2026-11-10": True})
    assert cal.next_half_hour(at("2026-11-09", 17).replace(minute=40), "feed") == at("2026-11-10", 0)
    assert cal.next_half_hour(at("2026-11-09", 22), "feed") == at("2026-11-10", 0)


def test_half_hour_after_18_is_recorded_without_fetch(monkeypatch):
    mock_calendar(monkeypatch, {"2026-11-09": True})
    db = MagicMock()
    monkeypatch.setattr(half_hour.storage, "connect", MagicMock(return_value=db))
    monkeypatch.setattr(market, "service_url", lambda conn: "feed")
    monkeypatch.setattr(half_hour, "try_acquire_run_slot", lambda owner: True)
    monkeypatch.setattr(half_hour, "release_run_slot", lambda owner: None)
    catalog, close, live = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(market, "sync_catalog", catalog)
    monkeypatch.setattr(half_hour, "refresh_close", close)
    monkeypatch.setattr(half_hour, "refresh_intraday", live)
    half_hour.run(MagicMock(), now=at("2026-11-09", 22))
    catalog.assert_not_called()
    close.assert_not_called()
    live.assert_not_called()
    result = db.__enter__.return_value.execute.call_args.args[1]
    assert result["status"] == "skipped"
    assert result["detail"] == "收盘后 18:00 起暂停自动同步"


@pytest.mark.parametrize("trigger", ["startup", "scheduled"])
@pytest.mark.parametrize("day,active", [("2026-11-07", False), ("2026-10-01", False), ("2026-10-09", None)])
def test_half_hour_skip_is_recorded_without_catalog_quotes_or_gap_fetch(monkeypatch, trigger, day, active):
    mock_calendar(monkeypatch, {day: active})
    db = MagicMock()
    monkeypatch.setattr(half_hour.storage, "connect", MagicMock(return_value=db))
    monkeypatch.setattr(market, "service_url", lambda conn: "feed")
    monkeypatch.setattr(half_hour, "try_acquire_run_slot", lambda owner: True)
    monkeypatch.setattr(half_hour, "release_run_slot", lambda owner: None)
    catalog, close, live = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(market, "sync_catalog", catalog)
    monkeypatch.setattr(half_hour, "refresh_close", close)
    monkeypatch.setattr(half_hour, "refresh_intraday", live)
    half_hour.run(MagicMock(), trigger, at(day))
    catalog.assert_not_called()
    close.assert_not_called()
    live.assert_not_called()
    result = db.__enter__.return_value.execute.call_args.args[1]
    assert result["status"] == "skipped"
    assert result["received"] == result["changed"] == 0
    assert result["mode"] is result["data_date"] is None
    assert result["detail"] == (cal.UNKNOWN if active is None else cal.HOLIDAY)


@pytest.mark.parametrize("hour,expected", [(10, "intraday"), (16, "close")])
def test_trading_day_retains_intraday_and_close_sync(monkeypatch, hour, expected):
    mock_calendar(monkeypatch, {"2026-11-05": True, "2026-11-06": True})
    db = MagicMock()
    monkeypatch.setattr(half_hour.storage, "connect", MagicMock(return_value=db))
    monkeypatch.setattr(market, "service_url", lambda conn: "feed")
    monkeypatch.setattr(half_hour, "try_acquire_run_slot", lambda owner: True)
    monkeypatch.setattr(half_hour, "release_run_slot", lambda owner: None)
    monkeypatch.setattr(market, "sync_catalog", MagicMock())
    close, live = MagicMock(return_value="succeeded"), MagicMock(return_value="succeeded")
    monkeypatch.setattr(half_hour, "refresh_close", close)
    monkeypatch.setattr(half_hour, "refresh_intraday", live)
    half_hour.run(MagicMock(), now=at("2026-11-06", hour))
    result = db.__enter__.return_value.execute.call_args.args[1]
    assert result["mode"] == expected and result["status"] == "succeeded"
    assert (live.call_count, close.call_count) == ((1, 0) if expected == "intraday" else (0, 1))


def test_intraday_sampler_never_bootstraps_old_quotes_on_weekend(monkeypatch):
    monkeypatch.setattr(intraday_board, "cn_now", lambda: at("2026-11-07"))
    collect = MagicMock()
    monkeypatch.setattr(intraday_board, "collect", collect)
    intraday_board.sample(MagicMock())
    collect.assert_not_called()


def test_scheduled_pipeline_and_auto_repair_skip_before_job_creation(monkeypatch):
    from app.jobs import daily_pipeline
    from app.services import data_integrity, pipeline_jobs
    monkeypatch.setattr(cal.market, "enabled", lambda: True)
    monkeypatch.setattr(cal, "block_reason", lambda *args: cal.HOLIDAY)
    create = MagicMock()
    monkeypatch.setattr(pipeline_jobs.job_store, "create", create)
    task = MagicMock()
    assert not daily_pipeline._run_tracked(task, "daily_pipeline")
    assert data_integrity.launch_integrity_repair(SimpleNamespace(), date(2026, 11, 6), "boot") == (None, False)
    create.assert_not_called()
    task.assert_not_called()


def test_realtime_polling_and_depth_also_honor_exchange_holidays(monkeypatch):
    from app.services import quote_service, depth_service
    monkeypatch.setattr(cal.market, "enabled", lambda: True)
    monkeypatch.setattr(cal, "block_reason", lambda *args: cal.HOLIDAY)
    monkeypatch.setattr(quote_service, "cn_now", lambda: at("2026-10-01"))
    monkeypatch.setattr(depth_service, "cn_now", lambda: at("2026-10-01"))
    assert quote_service.QuoteService._market_phase() == "closed"
    assert not quote_service.QuoteService._is_continuous_trading()
    assert not depth_service.DepthService._is_trading_hours()
    assert not depth_service.DepthService._is_continuous_trading()
