"""Built-in stock market provider."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

import polars as pl

from app.data_providers.base import AssetType, ProviderCapabilities
from app.data_providers.normalizer import normalize_adj_factors, normalize_daily, normalize_instruments
from app.market_data.client import get_realtime_client
from stock_shared import storage, market

logger = logging.getLogger(__name__)

_EXCHANGES = ["SH", "SZ", "BJ"]


class StockProvider:
    name = "stock"
    capabilities = ProviderCapabilities(
        instruments=True,
        daily=True,
        adj_factor=False,
        minute=False,
        realtime=True,
        financial=False,
    )

    def get_instruments(self, asset_type: AssetType) -> pl.DataFrame:
        if asset_type != "stock":
            return pl.DataFrame()
        with storage.connect() as conn, conn.cursor() as cur:
            return storage.instruments(cur).filter(pl.col("symbol").str.contains(market.SYMBOL_PATTERN))

    def get_daily(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType,  # noqa: ARG002
    ) -> pl.DataFrame:
        if not symbols:
            return pl.DataFrame()
        from app.services.kline_sync import sync_daily_batch
        return sync_daily_batch(symbols, start_time=start_time, end_time=end_time, batch_size=100)

    def get_adj_factors(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType,  # noqa: ARG002
    ) -> pl.DataFrame:
        return pl.DataFrame()

    def get_minute(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: AssetType = "stock",  # noqa: ARG002
        freq: str = "1m",  # noqa: ARG002
        on_chunk_done: Callable[[int, int], None] | None = None,  # noqa: ARG002
    ) -> pl.DataFrame:
        # Existing minute sync remains in app.services.kline_sync for now.
        return pl.DataFrame()

    def get_realtime(
        self,
        universes: list[str] | None = None,
        symbols: list[str] | None = None,
    ) -> pl.DataFrame:
        if universes:
            raise ValueError("股票行情服务按股票代码查询实时行情")
        return pl.from_dicts(get_realtime_client().quotes.get(symbols or []), infer_schema_length=None)
