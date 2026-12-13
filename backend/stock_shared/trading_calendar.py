"""Exchange-calendar gate for automatic A-share work, before any market-data fetch."""
from datetime import date, datetime, timedelta
from threading import RLock
from time import monotonic

import httpx

from . import market, storage

_cache = {}
_lock = RLock()
HOLIDAY = "非交易日，自动同步已暂停"
UNKNOWN = "交易日历未确认，自动同步已暂停"


def calendar(base: str, year: int) -> dict[date, bool]:
    # Refresh announcements hourly; cache errors briefly so polling cannot hammer a failed feed.
    key = (base, year)
    with _lock:
        item = _cache.get(key)
        if item and item[0] > monotonic():
            if item[1] is None:
                raise ValueError(UNKNOWN)
            return item[1]
        try:
            response = httpx.get(base + "/api/v2/market/calendar", params={"year": year},
                                 headers=market.service_headers(), timeout=12, trust_env=False)
            response.raise_for_status()
            days = {date.fromisoformat(row["date"]): row["isTradingDay"]
                    for row in response.json()["items"] if isinstance(row["isTradingDay"], bool)}
        except Exception as exc:
            _cache[key] = (monotonic() + 300, None)
            raise ValueError(UNKNOWN) from exc
        _cache[key] = (monotonic() + 3600, days)
        return days


def local_now(now=None):
    return (now or datetime.now(market.CN)).astimezone(market.CN)


def block_reason(now=None, base=None):
    """Unknown days fail closed. Weekends need neither a database nor a service request."""
    day = local_now(now).date()
    if day.weekday() >= 5:
        return HOLIDAY
    try:
        if base is None:
            with storage.connect() as conn:
                base = market.service_url(conn)
        active = calendar(base, day.year).get(day)
        return None if active is True else HOLIDAY if active is False else UNKNOWN
    except Exception:
        return UNKNOWN


def automatic_sync_allowed(now=None):
    # Standalone/non-shared installations retain their existing provider behavior.
    return not market.enabled() or block_reason(now) is None


def next_half_hour(now=None, base=None):
    """Next confirmed trading-day slot; never advertise a holiday tick as a sync."""
    now = local_now(now)
    candidate = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0) + timedelta(minutes=30)
    for _ in range(370):
        # Close verification may continue after 15:00, and stops at 18:00.
        if candidate.hour >= 18:
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            continue
        if candidate.weekday() >= 5:
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        reason = block_reason(candidate, base)
        if reason is None:
            return candidate
        if reason == UNKNOWN:
            return None
        candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
    return None
