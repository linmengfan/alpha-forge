from datetime import date
from unittest.mock import Mock

import duckdb
import pytest

from app.services.market_overview_builder import _index_quotes


def test_close_indices_use_the_selected_session_and_same_previous_session(monkeypatch):
    monkeypatch.delenv("STOCK_SHARED_DSN", raising=False)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE kline_index_daily(symbol VARCHAR, date DATE, close DOUBLE)")
        db.execute("""
            INSERT INTO kline_index_daily VALUES
            ('000001.SH', '2026-11-05', 100), ('000001.SH', '2026-11-06', 98),
            ('000680.SH', '2026-11-04', 115), ('000680.SH', '2026-11-05', 125),
            ('399006.SZ', '2026-11-04', 120), ('399006.SZ', '2026-11-06', 100)
        """)
        repo = Mock()
        repo.execute_all.side_effect = lambda query, params: db.execute(query, params).fetchall()
        for as_of in (date(2026, 11, 6), None):
            rows = {r["symbol"]: r for r in _index_quotes(repo, None, as_of)}
            assert rows["000001.SH"]["change_pct"] == pytest.approx(-2)
            assert rows["000680.SH"]["last_price"] is None
            assert rows["000680.SH"]["change_pct"] is None
            assert rows["399006.SZ"]["last_price"] == 100
            assert rows["399006.SZ"]["change_pct"] is None
        assert all(r["last_price"] is None for r in _index_quotes(repo, None, date(2026, 11, 7)))


def test_shared_close_needs_no_local_partition_and_sees_java_correction(monkeypatch):
    from stock_shared import index_closes
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    reader = Mock(side_effect=[
        [dict(symbol="000001.SH", date="2026-11-09", last_price=3660.79, change_pct=.32,
              change_amount=11.61, source="stock.public.market_index")],
        [dict(symbol="000001.SH", date="2026-11-09", last_price=3661.79, change_pct=.35,
              change_amount=12.61, source="stock.public.market_index")],
    ])
    monkeypatch.setattr(index_closes, "read_index_closes", reader)
    repo = Mock()
    first = _index_quotes(repo, None, date(2026, 11, 9))
    second = _index_quotes(repo, None, date(2026, 11, 9))
    assert first[0]["last_price"] == 3660.79
    assert first[0]["change_pct"] == .32
    assert second[0]["last_price"] == 3661.79
    assert first[-1]["status"] == "missing"
    assert first[-1]["message"]
    repo.execute_all.assert_not_called()


@pytest.mark.parametrize("failure", [False, True])
def test_shared_missing_or_failure_does_not_fall_back_to_stale_local_data(monkeypatch, failure):
    from stock_shared import index_closes
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    reader = Mock(return_value=[], side_effect=RuntimeError("database unavailable") if failure else None)
    monkeypatch.setattr(index_closes, "read_index_closes", reader)
    repo = Mock()
    rows = _index_quotes(repo, None, date(2026, 11, 9))
    assert all(r["last_price"] is None for r in rows)
    assert all(r["status"] == ("unavailable" if failure else "missing") for r in rows)
    repo.execute_all.assert_not_called()


def test_standalone_falls_back_to_live_when_shared_closes_empty(monkeypatch):
    import polars as pl
    from stock_shared import index_closes
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "standalone")
    monkeypatch.setattr(index_closes, "read_index_closes", Mock(return_value=[]))
    repo = Mock()
    repo.execute_all.return_value = []
    live = Mock()
    live.get_index_quotes.return_value = pl.from_dicts([
        dict(symbol="000001.SH", last_price=3688.0, change_pct=0.5, name="上证指数"),
    ])
    rows = {r["symbol"]: r for r in _index_quotes(repo, live, date(2026, 12, 11))}
    assert rows["000001.SH"]["last_price"] == 3688.0
    assert rows["000001.SH"]["change_pct"] == 0.5
    assert rows["000001.SH"]["status"] == "available"


def test_standalone_unwraps_ext_change_pct_from_upstream(monkeypatch):
    from stock_shared import index_closes
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "standalone")
    monkeypatch.setattr(index_closes, "read_index_closes", Mock(return_value=[]))
    repo = Mock()
    repo.execute_all.return_value = []
    live = Mock()
    live.get_index_quotes.return_value = __import__("polars").DataFrame()
    fake = Mock(return_value=[{
        "symbol": "000001.SH",
        "name": "上证指数",
        "last_price": 3629.1,
        "prev_close": None,
        "ext": {"change_pct": -0.0032},
    }])
    monkeypatch.setattr("app.market_data.client.StockQuotes.index_records", fake)
    rows = {r["symbol"]: r for r in _index_quotes(repo, live, date(2026, 12, 11))}
    assert rows["000001.SH"]["last_price"] == 3629.1
    assert rows["000001.SH"]["change_pct"] == pytest.approx(-0.32)


def test_explicit_close_ignores_live_quotes(monkeypatch):
    import polars as pl
    from stock_shared import index_closes
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    reader = Mock(return_value=[])
    monkeypatch.setattr(index_closes, "read_index_closes", reader)
    live = Mock()
    live.get_index_quotes.return_value = pl.from_dicts([dict(symbol="000001.SH", last_price=3688.)])
    assert all(r["last_price"] is None for r in _index_quotes(None, live, date(2026, 11, 9)))
    live.get_index_quotes.assert_not_called()
    assert _index_quotes(None, live)[0]["last_price"] == 3688.
    assert reader.call_count == 1


def test_no_read_of_unclosed_or_future_session(monkeypatch):
    from datetime import datetime
    from stock_shared import index_closes
    connect = Mock()
    monkeypatch.setattr(index_closes.storage, "connect", connect)
    assert index_closes.read_index_closes(("000001.SH",), date(2026, 11, 9),
        now=datetime(2026, 11, 9, 14, 59, tzinfo=index_closes.CN)) == []
    assert index_closes.read_index_closes(("000001.SH",), date(2026, 11, 10),
        now=datetime(2026, 11, 9, 16, 0, tzinfo=index_closes.CN)) == []
    connect.assert_not_called()


def test_shared_default_overview_never_uses_cached_intraday_indices(monkeypatch):
    from stock_shared import index_closes
    from app.services import market_overview_builder as builder
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    screener = Mock()
    screener.latest_date.return_value = None
    monkeypatch.setattr(builder, "ScreenerService", Mock(return_value=screener))
    reader = Mock(return_value=[dict(symbol="000001.SH", last_price=3660.79, date="2026-11-09")])
    monkeypatch.setattr(index_closes, "read_index_closes", reader)
    live = Mock()
    result = builder.build_market_overview(Mock(), live)
    live.get_index_quotes.assert_not_called()
    assert result["indices"][0]["last_price"] == 3660.79
