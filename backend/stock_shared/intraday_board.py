"""Minute observations for the A-share market dashboard, independent of watchlists."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta
from functools import lru_cache
import logging
import math
from statistics import median

import httpx
import polars as pl
from fastapi import HTTPException, Path as ApiPath, Query, Request
from psycopg.types.json import Jsonb

from app.price_limits import is_risk_warning_name, price_limit_pct
from . import market, storage, trading_calendar
from .intraday_emotion import radar

LOG = logging.getLogger(__name__)
PREFIX = "intraday-board/v1/"
LOCK = 6712053012
MAX_AGE = 180
INDICES = {**market.BENCHMARKS, "000680.SH": "科创综指"}
BINS = ("≤−5%", "−5～−3%", "−3～−1%", "−1～0%", "平盘", "0～1%", "1～3%", "3～5%", "≥5%")
PHASES = {
    "morning": "上午交易",
    "afternoon": "下午交易",
    "lunch": "午间休市",
    "closed": "已收盘",
    "before": "开盘前",
    "holiday": "休市日",
}


def cn_now():
    return datetime.now(market.CN)


def calendar(base, year):
    return trading_calendar.calendar(base, year)


def session(base, now):
    days = calendar(base, now.year)
    today = now.date()
    if today not in days:
        raise ValueError("交易日历未确认")
    local = now.time()
    if not days[today] or local < time(9, 30):
        prior = [d for d, open_ in days.items() if open_ and d < today]
        if not prior:
            prior = [d for d, open_ in calendar(base, now.year - 1).items() if open_]
        if not prior:
            raise ValueError("无已核验的前一交易日")
        return ("before" if days[today] else "holiday"), max(prior)
    phase = (
        "morning"
        if local < time(11, 30)
        else "lunch"
        if local < time(13)
        else "afternoon"
        if local < time(15)
        else "closed"
    )
    return phase, today


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(market.CN) if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def fresh(stamp, day, phase, now):
    if not stamp or stamp.date() != day or stamp > now:
        return False
    if phase in ("morning", "afternoon"):
        start = time(9, 30) if phase == "morning" else time(13)
        return stamp.time() >= start and now - stamp <= timedelta(seconds=MAX_AGE)
    floor = time(11, 27) if phase == "lunch" else time(14, 57)
    return stamp.time() >= floor and (phase != "lunch" or stamp.time() < time(13))


def number(value):
    return (
        float(value)
        if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def registry(root):
    concept = root / "ext_data" / "ext_gn_ths" / "part.parquet"
    paths = [root / market.CATALOG_PATH, root / "instruments" / "instruments.parquet", concept]
    return cached_registry(root, tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in paths))


def concept_tables(root):
    path = root / "ext_data" / "ext_gn_ths" / "part.parquet"
    if not path.exists():
        return {}, {}
    try:
        return cached_concept_tables(str(path), path.stat().st_mtime_ns)
    except Exception:
        LOG.warning("概念分类读取失败", exc_info=True)
        return {}, {}


@lru_cache(maxsize=4)
def cached_concept_tables(path, mtime):
    frame = pl.read_parquet(path)
    symbol_col = next((name for name in ("symbol", "股票代码", "code") if name in frame.columns), None)
    label_col = "所属概念" if "所属概念" in frame.columns else None
    by_symbol, by_name = defaultdict(list), defaultdict(set)
    if symbol_col and label_col:
        for symbol, labels in frame.select(symbol_col, label_col).iter_rows():
            text = str(symbol or "").strip().upper()
            keys = {text, text.split(".", 1)[0]} if text else set()
            names = [part.strip() for part in str(labels or "").replace("；", ";").split(";") if part.strip()]
            for key in keys:
                by_symbol[key].extend(name for name in names if name not in by_symbol[key])
            for name in names:
                by_name[name].update(keys)
    return (
        {key: tuple(value) for key, value in by_symbol.items()},
        {key: frozenset(value) for key, value in by_name.items()},
    )


@lru_cache(maxsize=2)
def cached_registry(root, projection_versions):
    items = pl.read_parquet(root / market.CATALOG_PATH, columns=["symbol", "name"])
    sectors = pl.read_parquet(
        root / "instruments" / "instruments.parquet", columns=["symbol", "industry"]
    )
    items = items.join(sectors.unique("symbol"), on="symbol", how="left")
    concepts, _ = concept_tables(root)
    result = {}
    for row in items.to_dicts():
        if not market.SYMBOL.fullmatch(row["symbol"]):
            continue
        row["concepts"] = list(concepts.get(row["symbol"]) or concepts.get(row["symbol"][:6]) or ())
        result[row["symbol"][:6]] = row
    return result


def score_points(pct, up, count):
    breadth = 100 * up / count if count else 0
    return int(max(0, min(100, round((50 + pct * 8) * 0.65 + breadth * 0.35))))


def pack_groups(rows, names_of):
    buckets = defaultdict(list)
    for row in rows:
        for name in names_of(row):
            if name and name not in {"未知", "未分类", "--", "-"}:
                buckets[name].append(row)
    groups = []
    for name, members in buckets.items():
        if len(members) < 3:
            continue
        pcts = [member["pct"] for member in members]
        up = sum(value > 0 for value in pcts)
        avg = sum(pcts) / len(pcts)
        groups.append({
            "name": name,
            "count": len(members),
            "pct": round(avg, 3),
            "up": up,
            "score": score_points(avg, up, len(members)),
        })
    groups.sort(key=lambda item: (-item["pct"], -item["score"], item["name"]))
    return groups


def concept_names(row):
    raw = row.get("concepts") or []
    if isinstance(raw, str):
        return [part.strip() for part in raw.replace("；", ";").split(";") if part.strip()]
    return [str(item).strip() for item in raw if str(item).strip()]


def listed_quote(row):
    return {key: row.get(key) for key in ("symbol", "name", "price", "pct", "at", "amount", "industry")}


def limit_candidates(rows, day):
    picks = []
    for row in rows:
        limit = price_limit_pct(row["symbol"], day, is_risk_warning=is_risk_warning_name(row.get("name"))) * 100
        if row["pct"] < limit - 0.2 or row["pct"] > limit + 1.5:
            continue
        picks.append({
            "symbol": row["symbol"],
            "name": row["name"],
            "pct": row["pct"],
            "amount": row["amount"],
            "industry": row.get("industry") or "",
            "limitPct": round(limit, 2),
        })
    picks.sort(key=lambda item: (-(item["amount"] or 0), item["symbol"]))
    return picks[:16]


def publish_limits(picks, sealed):
    """Price must already sit on the limit. A known unsealed book is not a recommendation."""
    copied = [dict(item) for item in picks]
    if not sealed:
        for item in copied:
            item["seal"] = "price"
        return copied
    kept = []
    for item in copied:
        if (sealed.get(item["symbol"]) or {}).get("sealed") is True:
            item["seal"] = "sealed"
            kept.append(item)
    return kept


_WAN_TO_YI = 10000


def bucket_flow(records, concept_index):
    industries, concepts = defaultdict(lambda: defaultdict(float)), defaultdict(lambda: defaultdict(float))
    for row in records:
        code = str(row.get("code") or "").strip().upper()
        parts = {}
        for key in ("morning", "afternoon", "close"):
            value = row.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            parts[key] = float(value)
        if not parts:
            continue
        industry = str(row.get("industry") or "").strip()
        if industry and industry not in {"未知", "未分类", "--", "-"}:
            for key, value in parts.items():
                industries[industry][key] += value
        for name in concept_index.get(code, concept_index.get(code.split(".", 1)[0], ())):
            for key, value in parts.items():
                concepts[name][key] += value

    def pack(groups):
        packed = {}
        for key in ("morning", "afternoon", "close"):
            ranked = [
                {"name": name, "value": round(values[key] / _WAN_TO_YI, 4)}
                for name, values in groups.items() if values.get(key)
            ]
            ranked.sort(key=lambda item: (-item["value"], item["name"]))
            positive = [item for item in ranked if item["value"] > 0][:40]
            negative = [item for item in ranked if item["value"] < 0][-40:]
            packed[key] = positive + negative
        return packed

    return pack(industries), pack(concepts)


def session_shift(morning, afternoon):
    previous = {item["name"]: item["pct"] for item in morning or [] if item.get("name")}
    current = {item["name"]: item["pct"] for item in afternoon or [] if item.get("name")}
    rows = []
    for name in sorted(set(previous) & set(current)):
        delta = round(current[name] - previous[name], 3)
        if previous[name] == 0 and current[name] == 0:
            continue
        rows.append({
            "name": name,
            "morningPct": previous[name],
            "afternoonPct": current[name],
            "delta": delta,
            "flipped": previous[name] != 0 and current[name] != 0 and (previous[name] > 0) != (current[name] > 0),
        })
    rows.sort(key=lambda item: (-abs(item["delta"]), item["name"]))
    return rows[:40]


def _http_client(timeout=80):
    return httpx.Client(
        timeout=httpx.Timeout(timeout, connect=5),
        headers=market.service_headers(),
        trust_env=False,
    )


def fetch_json(client, base, route, **params):
    r = client.get(base + "/api/v2/" + route, params=params)
    r.raise_for_status()
    return r.json()


def batch_quotes(client, base, codes):
    data = fetch_json(client, base, "stocks/quotes", symbols=",".join(codes))
    if data["meta"].get("timeField") != "f124" or any(
        r["code"] not in codes for r in data["items"]
    ):
        raise ValueError("批量报价来源或代码不一致")
    return data["items"]


def fetch_market(base):
    with _http_client(80) as client:
        data = fetch_json(client, base, "market/health-snapshot")
    m = data["meta"]
    if (
        m.get("schemaVersion") != "health-snapshot-v1"
        or m.get("timeField") != "f124"
        or m.get("units", {}).get("turnoverYuan") != "元"
        or m["units"].get("changeRate") != "%"
        or data["total"] != len(data["items"])
        or len(data["items"]) > 10000
    ):
        raise ValueError("全市场行情口径或数量不一致")
    return [{**r, "changePct": r.get("changeRate")} for r in data["items"]]


def _batch_quotes_isolated(base, codes):
    with _http_client(30) as client:
        return batch_quotes(client, base, codes)


def fetch_market_by_batches(base, codes):
    """Fallback when health-snapshot is unavailable: stocks/quotes in chunks of 100."""
    chunks = [codes[i : i + 100] for i in range(0, len(codes), 100)]
    rows = []
    failures = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_batch_quotes_isolated, base, chunk): chunk for chunk in chunks}
        for future in as_completed(futures):
            try:
                rows.extend(future.result())
                failures = 0
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                failures += 1
                if failures >= 3:
                    for pending in futures:
                        pending.cancel()
                    break
    if not rows:
        raise ValueError("分批报价未返回沪深行情")
    return [{**r, "changePct": r.get("changePct", r.get("changeRate"))} for r in rows]


def fetch_indices(base):
    """Prefer intraday-quotes; fall back to indices/quotes."""
    with _http_client(30) as client:
        try:
            data = fetch_json(client, base, "indices/intraday-quotes")
            if data["meta"].get("timeField") != "f124":
                raise ValueError("指数时间字段缺失")
            return data["items"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            data = fetch_json(client, base, "indices/quotes", group="major", page=1, size=100)
            items = data.get("items") or []
            if not items:
                raise ValueError("指数报价为空")
            return items


def collect(base, universe):
    bj = sorted(k for k, v in universe.items() if v["symbol"].endswith(".BJ"))
    hs = sorted(k for k, v in universe.items() if not v["symbol"].endswith(".BJ"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        market_future = pool.submit(fetch_market, base)
        benchmarks = pool.submit(fetch_indices, base)
        bj_futures = [
            ("北交所", pool.submit(_batch_quotes_isolated, base, bj[i : i + 100]))
            for i in range(0, len(bj), 100)
        ]
        quotes = []
        errors = set()
        try:
            quotes.extend(market_future.result())
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            try:
                quotes.extend(fetch_market_by_batches(base, hs))
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                errors.add("沪深")
        for name, future in bj_futures:
            try:
                quotes.extend(future.result())
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                errors.add(name)
        try:
            indices = benchmarks.result()
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            indices = []
            errors.add("指数")
    return quotes, indices, sorted(errors)


def bin_index(pct):
    if pct <= -5:
        return 0
    if pct <= -3:
        return 1
    if pct <= -1:
        return 2
    if pct < 0:
        return 3
    if pct == 0:
        return 4
    if pct < 1:
        return 5
    if pct < 3:
        return 6
    if pct < 5:
        return 7
    return 8


def summarize(universe, raw, indices, day, phase, now):
    counts = Counter(r.get("code") for r in raw)
    rows = []
    volume_ratios = []
    stale = bad = 0
    for q in raw:
        code = q.get("code")
        if code not in universe:
            continue
        if counts[code] != 1:
            continue
        price, pct = number(q.get("price")), number(q.get("changePct"))
        at = timestamp(q.get("quoteTime"))
        if price is None or price <= 0 or pct is None or at is None:
            bad += 1
            continue
        if not fresh(at, day, phase, now):
            stale += 1
            continue
        ratio = number(q.get("volumeRatio"))
        if ratio is not None and ratio >= 0:
            volume_ratios.append(ratio)
        amount = number(q.get("turnoverYuan"))
        rows.append(
            {
                **universe[code],
                "price": price,
                "pct": pct,
                "at": at.isoformat(),
                "amount": amount if amount is not None and amount >= 0 else None,
            }
        )
    if not rows:
        raise ValueError("没有本时段可核验的个股报价")
    rows.sort(key=lambda r: r["symbol"])
    n = len(rows)
    if n * 2 < len(universe):
        raise ValueError(f"有效覆盖 {n}/{len(universe)}，保留上次完整度较高的观察")
    pct = [r["pct"] for r in rows]
    amounts = [r["amount"] for r in rows if r["amount"] is not None]
    bins = Counter(bin_index(v) for v in pct)
    sectors = pack_groups(rows, lambda row: [row.get("industry") or ""])
    concepts = pack_groups(rows, concept_names)
    by_pct = sorted(rows, key=lambda r: (-r["pct"], r["symbol"]))
    by_amount = sorted(
        (r for r in rows if r["amount"] is not None), key=lambda r: (-r["amount"], r["symbol"])
    )
    tickers = []
    for symbol, name in INDICES.items():
        q = next((r for r in indices if r.get("symbol") == symbol), {})
        at = timestamp(q.get("quoteTime"))
        price = number(q.get("price"))
        valid = bool(price and price > 0 and fresh(at, day, phase, now))
        tickers.append(
            {
                "symbol": symbol,
                "name": name,
                "price": price if valid else None,
                "pct": number(q.get("changePct")) if valid else None,
                "at": at.isoformat() if at else None,
            }
        )
    times = [r["at"] for r in rows]
    return {
        "kind": "sample",
        "emotionInputs": {
            "volumeCount": len(volume_ratios),
            "meanVolumeRatio": sum(volume_ratios) / len(volume_ratios) if volume_ratios else None,
            "highVolumeCount": sum(r >= 1.5 for r in volume_ratios),
            "leadingIndustries": sectors[:3],
        },
        "day": str(day),
        "phase": phase,
        "collected": now.isoformat(timespec="seconds"),
        "sourceFrom": min(times),
        "sourceTo": max(times),
        "universe": len(universe),
        "coverage": n,
        "stale": stale,
        "invalid": bad,
        "missing": len(universe) - n - stale - bad,
        "up": sum(v > 0 for v in pct),
        "down": sum(v < 0 for v in pct),
        "flat": pct.count(0),
        "strong": sum(v >= 3 for v in pct),
        "weak": sum(v <= -3 for v in pct),
        "meanPct": round(sum(pct) / n, 3),
        "medianPct": median(pct),
        "amount": sum(amounts) if amounts else None,
        "amountCount": len(amounts),
        "indices": tickers,
        "distribution": [{"label": label, "count": bins[i]} for i, label in enumerate(BINS)],
        "gainers": [listed_quote(r) for r in by_pct if r["pct"] > 0][:8],
        "losers": [listed_quote(r) for r in reversed(by_pct) if r["pct"] < 0][:8],
        "active": [listed_quote(r) for r in by_amount[:8]],
        "sectors": sectors,
        "sectorsUp": [r for r in sectors if r["pct"] > 0][:12],
        "sectorsDown": [r for r in reversed(sectors) if r["pct"] < 0][:12],
        "concepts": concepts,
        "conceptsUp": [r for r in concepts if r["pct"] > 0][:12],
        "conceptsDown": [r for r in reversed(concepts) if r["pct"] < 0][:12],
        "limitUps": limit_candidates(rows, day),
        "tape": [listed_quote(r) for r in rows],
    }


def newest(conn, group):
    prefix = PREFIX + group + "/"
    row = conn.execute(
        """SELECT record FROM tickflow.market_indicator WHERE path BETWEEN %s AND %s
                        ORDER BY path DESC,ordinal DESC LIMIT 1""",
        (prefix + "0001-01-01", prefix + "9999-12-31"),
    ).fetchone()
    return row[0] if row else None


def save(conn, group, day, slot, data):
    conn.execute(
        """INSERT INTO tickflow.market_indicator(path,ordinal,record) VALUES(%s,%s,%s)
                    ON CONFLICT(path,ordinal) DO NOTHING""",
        (PREFIX + group + "/" + str(day), slot, Jsonb(data)),
    )


def save_tape(conn, day, slot, rows):
    # INSERT only. The app role can insert into market_indicator, not update it.
    conn.execute(
        """INSERT INTO tickflow.market_indicator(path,ordinal,record) VALUES(%s,%s,%s)
                    ON CONFLICT(path,ordinal) DO NOTHING""",
        (PREFIX + "tape/" + str(day), slot, Jsonb({"rows": rows})),
    )


def refresh_watchlist(base):
    from .watch_db import A_CODES
    with storage.connect() as conn:
        codes = [row[0] for row in conn.execute(
            "SELECT code FROM public.stock_basic WHERE watchlisted AND code ~ %s", (A_CODES,))]
    symbols = []
    for code in codes:
        suffix = ".SH" if code.startswith(("60", "68")) else ".SZ" if code.startswith(("00", "30")) else ".BJ"
        if market.SYMBOL.fullmatch(code + suffix):
            symbols.append(code)
    with httpx.Client(timeout=20, headers=market.service_headers(), trust_env=False) as client:
        for pos in range(0, len(symbols), 100):
            batch_quotes(client, base, symbols[pos:pos + 100])


def sample(repo, force=False):
    now = cn_now()
    if trading_calendar.block_reason(now):
        return
    from .market_fetch import due, fast, load_plan, mark
    if not force and not due(now):
        return
    mark(now)
    plan = load_plan()
    minute = now.hour * 60 + now.minute
    with storage.connect() as conn:
        conn.autocommit = True
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            return
        try:
            base = market.service_url(conn)
            phase, day = session(base, now)
            if not force and plan["cadence"] == "close" and phase not in ("closed",):
                return
            if plan["scope"] == "watchlist" and phase in ("morning", "afternoon"):
                refresh_watchlist(base)
                save(conn, "attempts", now.date(), minute, {"at": cn_now().isoformat(), "phase": phase, "error": None})
                return
            phase_slot = "closed" if phase in ("holiday", "before") else phase
            slot = 690 if phase_slot == "lunch" else 900 if phase_slot == "closed" else minute
            prior = newest(conn, "samples")
            if not fast(plan) and prior and prior["day"] == str(day) and prior["minute"] >= slot:
                return
            # Avoid retrying a failed holiday bootstrap every minute when the feed is unavailable.
            if phase not in ("morning", "afternoon") and minute % 5:
                last = newest(conn, "attempts")
                if (
                    last
                    and last["phase"] == phase
                    and now - timestamp(last["at"]) < timedelta(minutes=5)
                ):
                    return
            universe = registry(repo.store.data_dir)
            quotes, indices, errors = collect(base, universe)
            done = cn_now()
            end_phase, end_day = session(base, done)
            if end_day != day:
                return
            if end_phase != phase:
                phase = end_phase
                phase_slot = "closed" if phase in ("holiday", "before") else phase
                slot = (
                    690
                    if phase_slot == "lunch"
                    else 900
                    if phase_slot == "closed"
                    else done.hour * 60 + done.minute
                )
            point = summarize(universe, quotes, indices, day, phase_slot, done)
            tape = point.pop("tape", None)
            point.update(minute=slot, errors=errors)
            if (
                prior
                and prior["day"] == str(day)
                and prior["sourceTo"] > point["sourceTo"]
                and phase_slot == prior["phase"]
            ):
                raise ValueError("源行情时间回退，保留已核验观察")
            with conn.transaction():
                save(conn, "samples", day, slot, point)
                save(
                    conn,
                    "attempts",
                    now.date(),
                    minute,
                    {"at": done.isoformat(), "phase": phase, "error": None},
                )
            if tape is not None:
                try:
                    save_tape(conn, day, slot, tape)
                except Exception:
                    LOG.warning("成分股快照未写入，分钟观察已保留", exc_info=True)
        except Exception as exc:
            LOG.warning("盘中看板采样失败 (%s)", type(exc).__name__, exc_info=True)
            reason = str(exc)[:150] if isinstance(exc, ValueError) else "行情服务或存储暂不可用"
            save(
                conn,
                "attempts",
                now.date(),
                minute,
                {
                    "at": cn_now().isoformat(),
                    "phase": locals().get("phase", "unknown"),
                    "error": reason,
                },
            )


def install(scheduler, repo):
    from apscheduler.triggers.cron import CronTrigger

    scheduler.add_job(
        sample,
        CronTrigger(day_of_week="mon-fri", second="*", timezone=market.CN),
        args=[repo],
        id="intraday_market_board",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=35,
        replace_existing=True,
    )
    scheduler.add_job(
        sample, "date", args=[repo], id="intraday_market_board_start", misfire_grace_time=60
    )


@lru_cache(maxsize=4)
def archived_turnover(day, manifests):
    """Aggregate only archived amounts. Prior closes are absent from these raw slots."""
    if not manifests:
        return ()
    with storage.connect() as conn:
        results = conn.execute(
            """
            SELECT path,count(*),count(DISTINCT symbol),sum((record->>'amount_yuan')::float8),
                   max(record->>'quote_time')
            FROM tickflow.extension_record
            WHERE path=ANY(%s) AND left(record->>'quote_time',10)=%s
              AND jsonb_typeof(record->'amount_yuan')='number'
              AND (record->>'amount_yuan')::numeric>=0 AND (record->>'price')::numeric>0
              AND ((record->>'quote_time')::timestamptz AT TIME ZONE 'Asia/Shanghai')::time>=time '09:30'
            GROUP BY path ORDER BY path
        """,
            ([path for path, _ in manifests], day),
        ).fetchall()
    points = []
    for path, count, unique, amount, at in results:
        if count != unique or amount is None or not math.isfinite(amount):
            continue
        hm = path.rsplit("slot-", 1)[1][:4]
        points.append(
            {
                "minute": int(hm[:2]) * 60 + int(hm[2:]),
                "amount": amount,
                "count": count,
                "asOf": at,
                "source": "archive",
            }
        )
    return tuple(points)


def turnover_series(universe, archives, observations):
    points = {p["minute"]: p for p in archives if p["count"] * 2 >= universe}
    for minute, amount, count, at in observations:
        if amount is not None and count and count * 2 >= universe:
            points[minute] = {
                "minute": minute,
                "amount": amount,
                "count": count,
                "asOf": at,
                "source": "minute",
            }
    return [points[i] for i in sorted(points)]


@market.router.get("/intraday-board")
def board(request: Request):
    now = cn_now()
    with storage.connect() as conn:
        point = newest(conn, "samples")
        attempt = newest(conn, "attempts")
        try:
            phase, day = session(market.service_url(conn), now)
        except (httpx.HTTPError, ValueError, KeyError):
            phase, day = "unknown", now.date()
        trend = []
        turnover = []
        if point:
            data = conn.execute(
                """SELECT ordinal,(record->>'up')::int,(record->>'down')::int,
                (record->>'coverage')::int,record->>'sourceTo',(record->>'amount')::float8,
                (record->>'amountCount')::int FROM tickflow.market_indicator
                WHERE path=%s ORDER BY ordinal""",
                (PREFIX + "samples/" + point["day"],),
            ).fetchall()
            trend = [
                {"minute": m, "up": u, "down": d, "coverage": n, "asOf": at}
                for m, u, d, n, at, _, _ in data
            ]
            prefix = "ext_data/ashare_half_hour_quotes/slots/date=" + point["day"] + "/slot-"
            expected = [
                prefix + hm + ".parquet"
                for hm in ("0930", "1000", "1030", "1100", "1130", "1300", "1330", "1400", "1430")
            ]
            manifests = tuple(
                conn.execute(
                    "SELECT path,digest FROM tickflow.file_state WHERE path=ANY(%s) ORDER BY path",
                    (expected,),
                ).fetchall()
            )
            archives = archived_turnover(point["day"], manifests)
            turnover = turnover_series(
                point["universe"], archives, [(m, a, c, at) for m, _, _, _, at, a, c in data]
            )
    current = bool(
        point
        and phase in ("morning", "afternoon")
        and point["phase"] == phase
        and fresh(timestamp(point["sourceTo"]), day, phase, now)
        and now - timestamp(point["collected"]) <= timedelta(seconds=MAX_AGE)
    )
    sample = None
    if point:
        sample = dict(point)
        sample.pop("tape", None)
        sample["limitUps"] = publish_limits(point.get("limitUps") or [], seal_map(request, point))
    return {
        "phase": phase,
        "phaseLabel": PHASES.get(phase, "日历待核验"),
        "tradingDate": str(day),
        "now": now.isoformat(),
        "live": current,
        "sample": sample,
        "emotion": radar(point) if point else None,
        "trend": trend,
        "turnoverTrend": turnover,
        "attempt": attempt,
        "intervalSeconds": 60,
    }


def seal_map(request, point):
    depth = getattr(request.app.state, "depth_service", None)
    if depth is None or not point.get("day"):
        return {}
    try:
        return depth.get_sealed_map(date.fromisoformat(point["day"]), False)
    except Exception:
        LOG.warning("涨停封单读取失败", exc_info=True)
        return {}


def latest_tape(conn):
    row = conn.execute(
        """SELECT path,record FROM tickflow.market_indicator
           WHERE path LIKE %s ORDER BY path DESC, ordinal DESC LIMIT 1""",
        (PREFIX + "tape/%",),
    ).fetchone()
    if not row:
        return "", []
    record = row[1] or {}
    return row[0].rsplit("/", 1)[-1], record.get("rows") or []


@market.router.get("/intraday-board/members")
def members(
    request: Request,
    kind: str = Query(pattern="^(industry|concept)$"),
    name: str = Query(min_length=1, max_length=80),
):
    with storage.connect() as conn:
        day, rows = latest_tape(conn)
    if kind == "concept":
        _, by_name = concept_tables(request.app.state.repo.store.data_dir)
        allowed = by_name.get(name, frozenset())
        rows = [row for row in rows if row.get("symbol") in allowed or str(row.get("symbol") or "")[:6] in allowed]
    else:
        rows = [row for row in rows if row.get("industry") == name]
    rows = sorted(rows, key=lambda row: (-(row.get("pct") or 0), row.get("symbol") or ""))
    return {"day": day, "kind": kind, "name": name, "count": len(rows), "rows": rows[:80]}


def _quote_flow(conn, day):
    rows = conn.execute(
        """SELECT b.code, i.industry,
                  sum(q.net_inflow) FILTER (WHERE q.recorded_at::time >= time '09:30' AND q.recorded_at::time < time '12:00'),
                  sum(q.net_inflow) FILTER (WHERE q.recorded_at::time >= time '13:00' AND q.recorded_at::time < time '15:00'),
                  sum(q.net_inflow) FILTER (WHERE q.recorded_at::time = time '15:00')
           FROM public.stock_quote q
           JOIN public.stock_basic b ON b.id=q.stock_id
           LEFT JOIN tickflow.stock_industry i ON i.code=b.code
           WHERE q.price_basis='RAW' AND q.recorded_at >= %s AND q.recorded_at < %s::date + 1
             AND q.net_inflow IS NOT NULL
           GROUP BY b.code, i.industry""",
        (day, day),
    ).fetchall()
    return [
        {"code": code, "industry": industry, "morning": morning, "afternoon": afternoon, "close": close}
        for code, industry, morning, afternoon, close in rows
    ]


def _close_industry_flow(conn, day):
    rows = conn.execute(
        """SELECT name, net_yuan FROM tickflow.industry_flow
           WHERE trading_date=%s AND net_yuan IS NOT NULL AND name IS NOT NULL""",
        (day,),
    ).fetchall()
    packed = []
    for name, net in rows:
        value = float(net) / 1e8
        if math.isfinite(value) and value != 0:
            packed.append({"name": name, "value": round(value, 4)})
    packed.sort(key=lambda item: (-item["value"], item["name"]))
    positive = [item for item in packed if item["value"] > 0][:40]
    negative = [item for item in packed if item["value"] < 0][-40:]
    return positive + negative


@market.router.get("/intraday-board/flow")
def flow(request: Request):
    empty = {"morning": [], "afternoon": [], "close": []}
    with storage.connect() as conn:
        point = newest(conn, "samples")
        if not point:
            return {"unit": "亿元", "source": "none", "note": "尚无盘中观察", "industries": empty, "concepts": empty,
                    "shift": {"industry": [], "concept": []}}
        day = date.fromisoformat(point["day"])
        samples = conn.execute(
            """SELECT record FROM tickflow.market_indicator WHERE path=%s ORDER BY ordinal""",
            (PREFIX + "samples/" + point["day"],),
        ).fetchall()
        morning = afternoon = None
        for (record,) in samples:
            if record.get("phase") == "morning":
                morning = record
            elif record.get("phase") == "afternoon":
                afternoon = record
        source, note = "quote", "主力净流入来自共享库报价，单位已换算为亿元。上午为 09:30–12:00，下午为 13:00–15:00，收盘为 15:00。"
        by_symbol = {}
        try:
            by_symbol, _ = concept_tables(request.app.state.repo.store.data_dir)
        except Exception:
            LOG.warning("概念映射不可用，行业资金仍按报价汇总", exc_info=True)
        try:
            industries, concepts = bucket_flow(_quote_flow(conn, day), by_symbol)
        except Exception:
            LOG.warning("报价主力资金汇总失败", exc_info=True)
            industries, concepts = empty, empty
        # 仅有收盘净流入时仍展示 close，避免上午/下午皆空时整块「暂无」
        if not any(industries.values()):
            try:
                close_rows = _close_industry_flow(conn, day)
            except Exception:
                LOG.warning("行业日资金不可用", exc_info=True)
                close_rows = []
            if close_rows:
                industries = {"morning": [], "afternoon": [], "close": close_rows}
                concepts = empty
                source = "industry_flow"
                note = "报价里没有可分上午、下午的主力净流入，图中收盘列使用行业日资金。"
            else:
                source = "none"
                note = "共享库暂无主力资金记录。"
        elif not industries.get("morning") and not industries.get("afternoon") and industries.get("close"):
            note = "今日仅有收盘主力净流入（15:00），上午/下午分时尚未写入；单位亿元。"
    return {
        "unit": "亿元",
        "source": source,
        "note": note,
        "industries": industries,
        "concepts": concepts,
        "shift": {
            "industry": session_shift((morning or {}).get("sectors"), (afternoon or {}).get("sectors")),
            "concept": session_shift((morning or {}).get("concepts"), (afternoon or {}).get("concepts")),
        },
    }


@market.router.get("/intraday-board/stock/{symbol}")
def stock(request: Request, symbol: str = ApiPath(pattern=market.SYMBOL_PATTERN)):
    if symbol[:6] not in registry(request.app.state.repo.store.data_dir):
        raise HTTPException(404, "当前上市目录无此股票")
    with storage.connect() as conn:
        base = market.service_url(conn)
    try:
        with httpx.Client(timeout=20, headers=market.service_headers(), trust_env=False) as client:
            rows = batch_quotes(client, base, [symbol[:6]])
        phase, day = session(base, cn_now())
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "个股报价服务暂不可用") from exc
    if not rows:
        raise HTTPException(404, "行情源缺少该证券的报价")
    q = rows[0]
    at = timestamp(q.get("quoteTime"))
    now = cn_now()
    valid = bool(at and at <= now and (number(q.get("price")) or 0) > 0)
    return {
        "symbol": symbol,
        "name": q.get("name"),
        "at": at.isoformat() if valid else None,
        "price": number(q.get("price")) if valid else None,
        "pct": number(q.get("changePct")) if valid else None,
        "amount": number(q.get("turnoverYuan")) if valid else None,
        "day": str(day),
        "current": valid and fresh(at, day, phase, now),
        "phase": phase,
    }
