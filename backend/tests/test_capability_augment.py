"""Production capabilities stay bound to the stock service, including after older settings are loaded."""
from unittest.mock import MagicMock
import pytest
from fastapi import HTTPException
from app.api import settings
from app.market_data import policy
from app.market_data.capabilities import Cap
from app.services import preferences


def test_legacy_custom_provider_cannot_activate_new_market_paths(monkeypatch):
    monkeypatch.setenv("STOCK_SHARED_DSN", "configured")
    monkeypatch.setattr(preferences, "load", lambda: {"daily_data_provider":"legacy","financial_data_provider":"legacy"})
    caps = policy.detect_capabilities()
    assert preferences.get_daily_data_provider() == preferences.get_financial_provider() == "stock"
    assert caps.has(Cap.KLINE_DAILY_BATCH) and caps.has(Cap.QUOTE_BY_SYMBOL)
    assert caps.has(Cap.KLINE_MINUTE_BATCH) and caps.has(Cap.FINANCIAL)
    assert not caps.has(Cap.ADJ_FACTOR)


def test_provider_change_rejects_external_source(monkeypatch):
    save = MagicMock()
    monkeypatch.setattr(preferences,"save",save)
    with pytest.raises(HTTPException) as error:
        settings.update_data_providers(settings.DataProvidersIn(daily_data_provider="legacy"), MagicMock())
    assert error.value.status_code == 422
    save.assert_not_called()
