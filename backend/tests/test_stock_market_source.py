from unittest.mock import MagicMock

from app.market_data import client, policy
from app.market_data.capabilities import Cap
from app.services import preferences


def test_existing_provider_preferences_and_vendor_secret(monkeypatch):
    monkeypatch.setenv("TICKFLOW_API_KEY", "unused")
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setattr(preferences, "load", lambda: {"daily_data_provider": "tickflow"})
    monkeypatch.setattr(preferences, "_allowed_data_providers", lambda: {"stock"})
    assert preferences.get_daily_data_provider() == "stock"
    assert client.current_mode() == "stock"
    caps = policy.detect_capabilities()
    assert caps.has(Cap.KLINE_DAILY_BATCH) and caps.has(Cap.QUOTE_BY_SYMBOL)
    assert not caps.has(Cap.WEBSOCKET)


def test_quote_mapping_excludes_the_index_with_the_same_code(monkeypatch):
    monkeypatch.delenv("TICKFLOW_API_KEY", raising=False)
    connection = MagicMock()
    connection.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(client.storage, "connect", connection)
    monkeypatch.setattr(client.market, "service_url", lambda connection: "http://stock-service")
    monkeypatch.setattr(client.market, "enabled", lambda: False)
    http = MagicMock()
    monkeypatch.setattr(client.httpx, "Client", http)
    get = http.return_value.__enter__.return_value.get
    get.return_value.json.return_value = {"items": [{
        "code": "000001", "price": 10, "changePct": 1.25, "turnoverPct": 2,
        "volumeLots": 8, "turnoverYuan": 8000, "quoteTime": "2026-11-04T15:00:00+08:00",
    }]}
    rows = client.StockQuotes().get(["000001.SZ", "000001.SH"])
    get.assert_called_once_with("http://stock-service/api/v2/stocks/quotes", params={"symbols": "000001"})
    assert len(rows) == 1 and rows[0]["symbol"] == "000001.SZ"
    assert rows[0]["ext"]["change_pct"] == 0.0125
    assert rows[0]["ext"]["turnover_rate"] == 0.02
    assert rows[0]["volume"] == 8 and rows[0]["amount"] == 8000


def test_get_by_universes_uses_health_snapshot(monkeypatch):
    monkeypatch.setattr(client.market, "enabled", lambda: False)
    monkeypatch.setattr(client.market, "service_url", lambda connection: "http://stock-service")
    http = MagicMock()
    monkeypatch.setattr(client.httpx, "Client", http)
    get = http.return_value.__enter__.return_value.get
    get.return_value.json.return_value = {
        "total": 1,
        "items": [{
            "code": "600519", "price": 100, "changeRate": 1.5,
            "turnoverYuan": 1e8, "quoteTime": "2026-11-04T15:00:00+08:00",
        }],
        "meta": {"schemaVersion": "health-snapshot-v1", "timeField": "f124"},
    }
    rows = client.StockQuotes().get_by_universes(universes=["CN_Equity_A"])
    get.assert_called_once_with("http://stock-service/api/v2/market/health-snapshot")
    assert len(rows) == 1 and rows[0]["symbol"] == "600519.SH"
    assert client.get_client() is client.get_realtime_client()
