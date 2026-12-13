"""Stock market clients. Domestic prices come from the configured quote service."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache

import httpx
import pandas as pd

from stock_shared import market, storage


def _code_to_symbol(code: str) -> str | None:
    if not code or not str(code).isdigit():
        return None
    code = str(code)
    if code.startswith(("60", "68")):
        return f"{code}.SH"
    if code.startswith(("00", "30")):
        return f"{code}.SZ"
    if code.startswith(("4", "8")) or code.startswith("920"):
        return f"{code}.BJ"
    return None


def _item_to_record(item: dict, symbol: str) -> dict | None:
    price = item.get("price")
    quote_time = item.get("quoteTime") or item.get("updatedAt")
    if price is None or not quote_time:
        return None
    timestamp = datetime.fromisoformat(quote_time)
    if timestamp.tzinfo is None or item.get("status") in {"TIME_UNKNOWN", "TIME_INVALID"}:
        return None
    change = item.get("changePct")
    if change is None:
        change = item.get("changeRate")
    turnover = item.get("turnoverPct")
    return {
        "symbol": symbol,
        "name": item.get("name"),
        "last_price": price,
        "prev_close": item.get("previousClose"),
        "open": item.get("open"),
        "high": item.get("high"),
        "low": item.get("low"),
        "volume": item.get("volumeLots"),
        "amount": item.get("turnoverYuan"),
        "timestamp": int(timestamp.timestamp() * 1000),
        "ext": {
            "change_pct": change / 100 if change is not None else None,
            "turnover_rate": turnover / 100 if turnover is not None else None,
            "main_net_inflow": item.get("mainNetInflowYuan"),
        },
    }


class StockQuotes:
    @staticmethod
    def _service_base():
        if market.enabled():
            with storage.connect() as conn:
                return market.service_url(conn)
        return market.service_url(None)

    @staticmethod
    def _client(timeout):
        return httpx.Client(timeout=timeout, headers=market.service_headers(), trust_env=False)

    @staticmethod
    def _fetch_index_api(indices: dict[str, str]) -> list[dict]:
        """Prefer intraday-quotes; fall back to indices/quotes."""
        base = StockQuotes._service_base()
        wanted = set(indices.values())
        with StockQuotes._client(30) as client:
            for route, params in (
                ("indices/intraday-quotes", None),
                ("indices/quotes", {"group": "major", "page": 1, "size": 100}),
            ):
                try:
                    response = client.get(base + "/api/v2/" + route, params=params)
                    response.raise_for_status()
                    doc = response.json()
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    continue
                if route == "indices/intraday-quotes" and doc.get("meta", {}).get("timeField") != "f124":
                    continue
                records = []
                for item in doc.get("items") or []:
                    symbol = item.get("symbol") or indices.get(str(item.get("code") or ""))
                    if symbol not in wanted:
                        continue
                    record = _item_to_record(item, symbol)
                    if record:
                        record["name"] = record.get("name") or market.BENCHMARKS.get(symbol)
                        records.append(record)
                if records:
                    return records
        return []

    @staticmethod
    def index_records(symbols):
        indices = {s[:6]: s for s in symbols if s in market.BENCHMARKS}
        if not indices:
            return []
        if market.enabled():
            today = datetime.now(market.CN).date()
            with storage.connect() as conn:
                rows = conn.execute(
                    """
                    SELECT DISTINCT ON (code) code, name, points, change_points, volume, turnover, recorded_at
                    FROM public.market_index WHERE code=ANY(%s) AND points>0
                    AND recorded_at >= %s::date AND recorded_at < %s::date+1
                    ORDER BY code, recorded_at DESC
                    """,
                    (list(indices), today, today),
                ).fetchall()
            if rows:
                return [
                    {
                        "symbol": indices[code],
                        "name": name,
                        "last_price": float(points),
                        "prev_close": float(points - change) if change is not None else None,
                        "volume": float(volume) / 100 if volume is not None else None,
                        "amount": float(amount) * 10000 if amount is not None else None,
                        "timestamp": int(at.replace(tzinfo=market.CN).timestamp() * 1000),
                        "ext": {},
                    }
                    for code, name, points, change, volume, amount, at in rows
                ]
        return StockQuotes._fetch_index_api(indices)

    def get(self, symbols, as_dataframe=False):
        requested = {symbol[:6]: symbol for symbol in symbols if market.SYMBOL.fullmatch(symbol)}
        records = self.index_records(symbols)
        if requested:
            base = self._service_base()
            codes = list(requested)
            with self._client(15) as client:
                for i in range(0, len(codes), 100):
                    chunk = codes[i : i + 100]
                    response = client.get(base + "/api/v2/stocks/quotes", params={"symbols": ",".join(chunk)})
                    response.raise_for_status()
                    for item in response.json()["items"]:
                        symbol = requested.get(item["code"])
                        if not symbol:
                            continue
                        record = _item_to_record(item, symbol)
                        if record:
                            records.append(record)
        return pd.json_normalize(records) if as_dataframe else records

    def get_by_universes(self, universes=None, as_dataframe=False, **_kwargs):
        """Full-market quotes via health-snapshot + indices (market/quotes is disabled upstream)."""
        universes = set(universes or [])
        records: list[dict] = []
        if "CN_Equity_A" in universes:
            base = self._service_base()
            with self._client(httpx.Timeout(100, connect=5)) as client:
                response = client.get(base + "/api/v2/market/health-snapshot")
                response.raise_for_status()
                data = response.json()
                meta = data.get("meta") or {}
                items = data.get("items") or []
                if (
                    meta.get("schemaVersion") != "health-snapshot-v1"
                    or meta.get("timeField") != "f124"
                    or data.get("total") != len(items)
                ):
                    raise ValueError("全市场健康快照口径不一致")
                for item in items:
                    symbol = _code_to_symbol(str(item.get("code") or ""))
                    if not symbol or not market.SYMBOL.fullmatch(symbol):
                        continue
                    record = _item_to_record(item, symbol)
                    if record:
                        records.append(record)
        if "CN_Index" in universes:
            records.extend(self.index_records(list(market.BENCHMARKS)))
        return pd.json_normalize(records) if as_dataframe else records


class StockQuoteClient:
    quotes = StockQuotes()


@lru_cache(maxsize=1)
def get_realtime_client():
    return StockQuoteClient()


@lru_cache(maxsize=1)
def get_client():
    return get_realtime_client()


def current_mode():
    return "stock"


def current_endpoint():
    return "/api/shared-stock/status"
