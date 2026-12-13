"""Provider registry."""
from __future__ import annotations

from app.data_providers.stock_provider import StockProvider

_PROVIDERS = {
    "stock": StockProvider,
}


def get_provider(name: str = "stock"):
    provider_cls = _PROVIDERS.get((name or "stock").lower())
    if provider_cls is None:
        raise ValueError(f"Unsupported data provider: {name}")
    return provider_cls()
