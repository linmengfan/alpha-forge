"""_resolve_universe 指数过滤测试。"""
import pytest
import polars as pl

from app.jobs import daily_pipeline
from app.market_data.repository import DataStore, KlineRepository


@pytest.fixture()
def repo(tmp_path):
    return KlineRepository(DataStore(tmp_path))


def test_resolve_universe_excludes_index_symbols(repo, monkeypatch, tmp_path):
    """自选里的指数不进入股票日K/分钟K同步池。"""
    class _Capset:
        def has(self, cap):
            return False

    monkeypatch.setattr(
        daily_pipeline, "get_pool",
        lambda name, refresh=False: ["600000.SH", "000001.SH"] if name == "watchlist" else [],
    )
    monkeypatch.setattr(daily_pipeline, "DEMO_SYMBOLS", [])
    monkeypatch.setattr(daily_pipeline.settings, "data_dir", tmp_path)
    monkeypatch.setattr(repo, "get_index_symbol_set", lambda: {"000001.SH"})

    universe = daily_pipeline._resolve_universe(_Capset(), repo)
    assert "600000.SH" in universe
    assert "000001.SH" not in universe


@pytest.mark.parametrize("pool_result", ["disabled", "empty", "error"])
def test_cn_fallback_excludes_foreign_instruments_and_watchlist(repo, monkeypatch, tmp_path, pool_result):
    class _Capset:
        def has(self, cap):
            return pool_result != "disabled"

    def get_pool(name, refresh=False):
        if name == "watchlist":
            return ["AAPL.US", "00700.HK", "000001.SH", "510300.SH"]
        if pool_result == "error":
            raise RuntimeError("pool unavailable")
        return []

    (tmp_path / "instruments").mkdir(exist_ok=True)
    pl.DataFrame({"symbol": ["600000.SH", "000001.SZ", "920344.BJ", "00700.HK", "AAPL.US"]}).write_parquet(
        tmp_path / "instruments" / "instruments.parquet"
    )
    monkeypatch.setattr(daily_pipeline, "get_pool", get_pool)
    monkeypatch.setattr(daily_pipeline, "DEMO_SYMBOLS", [])
    monkeypatch.setattr(daily_pipeline.settings, "data_dir", tmp_path)
    monkeypatch.setattr(repo, "get_index_symbol_set", lambda: {"000001.SH"})
    assert daily_pipeline._resolve_universe(_Capset(), repo) == [
        "000001.SZ", "510300.SH", "600000.SH", "920344.BJ"
    ]


def test_cn_pool_response_cannot_include_foreign_symbols(monkeypatch):
    class _Capset:
        def has(self, cap):
            return True

    monkeypatch.setattr(daily_pipeline, "get_pool", lambda *args, **kwargs: ["600000.SH", "00700.HK", "AAPL.US"])
    assert daily_pipeline._resolve_universe(_Capset()) == ["600000.SH"]
