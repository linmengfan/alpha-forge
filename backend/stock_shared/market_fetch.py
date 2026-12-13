"""Chosen market-data cadence and the points it spends at the data center."""
from time import monotonic

SESSION_SECONDS = 4 * 3600
CADENCE_SECONDS = {"1s": 1, "30s": 30, "1m": 60, "5m": 300, "30m": 1800, "1h": 3600, "close": None, "off": None}
SCOPES = ("full", "watchlist")
# Align with laogou apidocs: health-snapshot=15, stocks/quotes=2, indices≈2.
PRICES = {"snapshot": 15, "quote_batch": 2, "indices": 2, "batch": 100}
BJ_COUNT = 400
HALF_HOUR_SLOTS = 9
DAILY_GRANT = 100
POINTS_PER_YUAN = 1000
_last_mono = 0.0
_last_close = None


def normalize(scope, cadence):
    scope = scope if scope in SCOPES else "full"
    cadence = cadence if cadence in CADENCE_SECONDS else "1m"
    return {"scope": scope, "cadence": cadence}


def load_plan():
    try:
        from app.services import preferences
        return normalize(preferences.get_market_fetch_scope(), preferences.get_market_fetch_cadence())
    except Exception:
        return normalize("full", "1m")


def calls_per_day(cadence):
    if cadence == "off":
        return 0
    step = CADENCE_SECONDS.get(cadence)
    if step is None:
        return 1
    return max(1, SESSION_SECONDS // step)


def estimate(scope, cadence, watchlist_count=20):
    plan = normalize(scope, cadence)
    calls = calls_per_day(plan["cadence"])
    batches = 1 if plan["scope"] == "watchlist" else 0
    if plan["scope"] == "watchlist":
        batches = max(1, -(-max(0, watchlist_count) // PRICES["batch"]))
        per_call = batches * PRICES["quote_batch"] + PRICES["indices"]
        extra = 0
    else:
        per_call = PRICES["snapshot"] + PRICES["indices"] + -(-BJ_COUNT // PRICES["batch"]) * PRICES["quote_batch"]
        # half_hour 现走一次 health-snapshot，不再按全市场 100 只分批计价
        extra = 0 if plan["cadence"] in {"close", "off"} else HALF_HOUR_SLOTS * PRICES["snapshot"]
    points = calls * per_call + extra
    payable = max(0, points - DAILY_GRANT)
    return {
        **plan,
        "watchlistCount": watchlist_count,
        "calls": calls,
        "points": points,
        "grant": DAILY_GRANT,
        "payable": payable,
        "yuan": round(payable / POINTS_PER_YUAN, 2),
        "pointsPerYuan": POINTS_PER_YUAN,
    }


def due(now):
    global _last_mono, _last_close
    plan = load_plan()
    if plan["cadence"] == "off":
        return False
    if plan["cadence"] == "close":
        if now.hour < 15:
            return False
        return _last_close != now.date()
    step = CADENCE_SECONDS[plan["cadence"]]
    return _last_mono == 0 or monotonic() - _last_mono >= step


def mark(now):
    global _last_mono, _last_close
    _last_mono = monotonic()
    if load_plan()["cadence"] == "close":
        _last_close = now.date()


def fast(plan=None):
    step = CADENCE_SECONDS[(plan or load_plan())["cadence"]]
    return step is not None and step < 60
