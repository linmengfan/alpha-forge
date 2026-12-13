"""Quote API key must be verified before replace."""
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import HTTPException

from app.api import settings as settings_api
from stock_shared import market


def _quote_service(monkeypatch: pytest.MonkeyPatch, response=None, error=None):
    client = MagicMock()
    client.__enter__.return_value = client
    if error is not None:
        client.get.side_effect = error
    else:
        client.get.return_value = response

    def service_client(**kwargs):
        client.service_kwargs = kwargs
        return client

    monkeypatch.setattr(market, "service_client", service_client)
    monkeypatch.setattr(market, "enabled", lambda: False)
    monkeypatch.setenv("STOCK_QUOTE_BASE_URL", "http://quote.test/")
    return client


def test_valid_candidate_key_is_verified_before_saving(monkeypatch):
    response = MagicMock(status_code=200)
    response.json.return_value = {"total": 1, "items": [{"code": "000001"}], "meta": {}}
    client = _quote_service(monkeypatch, response=response)
    stored = {"quote_api_key": "old-valid-key"}
    monkeypatch.setattr(settings_api.secrets_store, "load", lambda: stored)
    monkeypatch.setattr(
        settings_api.secrets_store,
        "save",
        lambda updates: stored.update(updates) or stored,
    )
    monkeypatch.setattr(settings_api.secrets_store, "get_quote_api_key", lambda: stored["quote_api_key"])
    monkeypatch.setattr(settings_api.secrets_store, "mask", lambda key: key[:4] + "…" + key[-4:])

    result = settings_api.save_quote_key(settings_api.QuoteKeyIn(api_key="new-valid-key"))

    assert result["configured"] is True
    assert stored["quote_api_key"] == "new-valid-key"
    request = client.get.call_args
    assert request.args[0] == "http://quote.test/api/v2/stocks/list"
    assert request.kwargs["params"] == {"scope": "all", "page": 1, "size": 1}
    assert client.service_kwargs["headers"] == {"X-Api-Key": "new-valid-key"}


def test_invalid_candidate_key_is_rejected_without_replacing_saved_key(monkeypatch):
    response = MagicMock(status_code=401)
    response.json.return_value = {"code": "KEY_INVALID", "error": "invalid"}
    client = _quote_service(monkeypatch, response=response)
    stored = {"quote_api_key": "old-valid-key"}
    monkeypatch.setattr(settings_api.secrets_store, "load", lambda: stored)
    monkeypatch.setattr(
        settings_api.secrets_store,
        "save",
        lambda updates: stored.update(updates) or stored,
    )

    with pytest.raises(HTTPException) as exc:
        settings_api.save_quote_key(settings_api.QuoteKeyIn(api_key="definitely-wrong"))

    assert exc.value.status_code == 400
    assert "无效" in exc.value.detail
    assert stored["quote_api_key"] == "old-valid-key"
    assert client.get.call_count == 1


def test_validation_timeout_does_not_replace_saved_key(monkeypatch):
    client = _quote_service(monkeypatch, error=httpx.ReadTimeout("timeout"))
    stored = {"quote_api_key": "old-valid-key"}
    monkeypatch.setattr(settings_api.secrets_store, "load", lambda: stored)
    monkeypatch.setattr(
        settings_api.secrets_store,
        "save",
        lambda updates: stored.update(updates) or stored,
    )

    with pytest.raises(HTTPException) as exc:
        settings_api.save_quote_key(settings_api.QuoteKeyIn(api_key="new-unverified-key"))

    assert exc.value.status_code == 503
    assert "暂时无法连接" in exc.value.detail
    assert stored["quote_api_key"] == "old-valid-key"
    assert client.get.call_count == 1
