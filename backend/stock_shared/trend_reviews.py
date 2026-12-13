"""Post-close reconciliation of frozen research, using only verified shared quotes."""
import asyncio
from datetime import datetime, time
import logging
import math

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import market, storage, trading_calendar

LOG = logging.getLogger(__name__)
VERSION = "next-close-direction-v1"


def number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


def materialize(conn, job_id, payload):
    for item in payload.get("items", []):
        bars = next((e.get("bars", []) for e in item.get("evidence", []) if e.get("id") == item["symbol"]+":daily"), [])
        baseline = next((b.get("raw_close") for b in reversed(bars) if str(b.get("date")) == item["as_of"]), None)
        snap = {"name": item["name"], "message": payload["message"], "rule": item["rule"],
                "profile": payload["profile"], "model": payload.get("model"), "parent_id": payload.get("parent_id"),
                "frozen_at": payload.get("frozen_at"), "requested_at": payload.get("requested_at"),
                "evidence_hash": payload.get("evidence_hash"), "baseline_close": baseline,
                "review_rule": VERSION}
        conn.execute("""INSERT INTO alpha_forge.trend_research_record(job_id,symbol,as_of,target_date,snapshot)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(job_id,symbol) DO NOTHING""",
            (job_id, item["symbol"], item["as_of"], item.get("target_date"), Jsonb(snap)))
    from .trend_learning import materialize as materialize_batch
    materialize_batch(conn, job_id, payload)


def backfill(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""SELECT j.id,j.payload FROM alpha_forge.trend_job j
            WHERE jsonb_array_length(coalesce(j.payload->'items','[]'::jsonb))>0""").fetchall()
    for row in rows:
        materialize(conn, row["id"], row["payload"])


def reconcile(record, quote, now):
    """Deterministic rules: missing/future quotes never become zero-return or success."""
    snap, target = record["snapshot"], record["target_date"]
    result = {"version": VERSION, "eligible": False}
    if not target:
        return "UNAVAILABLE", {**result, "note": "研究时未确认目标交易日，保留记录但不补造核对日期"}
    deadline = datetime.combine(target, time(15, 30), tzinfo=market.CN)
    if now < deadline:
        return "PENDING", {**result, "note": "等待目标交易日收盘及数据核验"}
    if not quote or not all(number(quote.get(k)) and quote[k] > 0 for k in ("close", "volume", "turnover")) or not quote.get("price_version"):
        return "WAITING_DATA", {**result, "note": "目标日缺少已核验的有效收盘行情，可能停牌或尚未同步；不以旧价代替"}
    if snap.get("rule", {}).get("objective") == "limit_up":
        source_pct = quote.get("source_pct")
        limit = snap["rule"].get("limitPct")
        if not number(source_pct) or not number(limit):
            return "UNAVAILABLE", {**result, "note": "缺少行情源涨幅或推荐时的涨停价，不能判断是否涨停"}
        hit = source_pct >= limit - 0.2
        result.update(actual_close=quote["close"], source_pct=source_pct, eligible=True, direction_match=hit,
                      limit_up_hit=hit, note="收盘涨幅到达涨停价" if hit else "收盘未到达涨停价",
                      source="stock.public.stock_quote · RAW · 15:00 核验收盘", price_version=quote["price_version"])
        return "REVIEWED", result
    baseline = snap.get("baseline_close")
    if not number(baseline) or baseline <= 0:
        return "UNAVAILABLE", {**result, "note": "原研究缺少可核验的基准收盘价"}
    change = (quote["close"] / baseline - 1) * 100
    result.update(baseline_close=baseline, actual_close=quote["close"], actual_pct=round(change, 4),
                  source="stock.public.stock_quote · RAW · 15:00 核验收盘", price_version=quote["price_version"],
                  source_pct=quote.get("source_pct"))
    source_pct = quote.get("source_pct")
    if not number(source_pct) or abs(source_pct-change) > .10:
        return "BASIS_MISMATCH", {**result, "note": "原价差与行情源涨幅口径不一致或缺失，需核对公司行动及数据版本；不纳入方向统计"}
    exclusion = None
    if snap.get("parent_id"):
        exclusion = "原报告追问，不作为新增预测样本"
    elif snap.get("profile") != "daily":
        exclusion = "盘中观察没有次日方向承诺，仅展示收盘事实"
    else:
        opening = datetime.combine(target, time(9, 30), tzinfo=market.CN)
        try:
            times = [datetime.fromisoformat(snap[k]).astimezone(market.CN) for k in ("frozen_at", "requested_at")]
            if any(t >= opening for t in times):
                exclusion = "非目标日盘前留档，按历史回看展示，不计入事前方向统计"
        except (ValueError, TypeError, KeyError):
            exclusion = "缺少研究留档时间，不计入事前方向统计"
    expected = snap["rule"].get("direction")
    actual = "上涨" if change > .0001 else "下跌" if change < -.0001 else "持平"
    result["actual_direction"] = actual
    if exclusion:
        return "REVIEWED", {**result, "note": exclusion}
    if expected not in ("偏涨", "偏跌") or snap["rule"].get("score") is None:
        return "REVIEWED", {**result, "note": "原研究未给出明确涨跌方向，仅核对收盘事实"}
    match = (expected == "偏涨" and change > .0001) or (expected == "偏跌" and change < -.0001)
    reference = snap["rule"].get("referenceMovePct")
    result.update(eligible=True, direction_match=match, note="趋势方向与实际收盘一致" if match else "趋势方向与实际收盘出现偏差")
    if number(reference):
        result["reference_error_pp"] = round(change-reference, 4)
    return "REVIEWED", result


def run_review(trigger="manual", now=None):
    now = (now or datetime.now(market.CN)).astimezone(market.CN)
    counts = {"processed": 0, "reviewed": 0, "waiting": 0, "unavailable": 0}
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        if not conn.execute("SELECT pg_try_advisory_xact_lock(6712053023)").fetchone()[0]:
            return {"busy": True, **counts}
        rows = cur.execute("""SELECT r.* FROM alpha_forge.trend_research_record r
            WHERE state IN ('PENDING','WAITING_DATA','BASIS_MISMATCH')
            AND (target_date IS NULL OR target_date<=%s)
            ORDER BY attempted_at NULLS FIRST,created_at LIMIT 1000""", (now.date(),)).fetchall()
        quotes = {}
        for day in {r["target_date"] for r in rows if r["target_date"] and datetime.combine(r["target_date"], time(15,30), tzinfo=market.CN) <= now}:
            verified = conn.execute("""SELECT 1 FROM tickflow.ashare_sync_run WHERE data_date=%s AND mode='close'
                AND status IN ('succeeded','unchanged','partial') AND received>0 LIMIT 1""", (day,)).fetchone()
            if not verified:
                continue
            codes = list({r["symbol"][:6] for r in rows if r["target_date"] == day})
            values = cur.execute("""SELECT b.code,q.price::float8 AS close,q.change_rate::float8 AS source_pct,
                q.volume::float8 AS volume,q.turnover::float8 AS turnover,q.price_version
                FROM public.stock_quote q JOIN public.stock_basic b ON b.id=q.stock_id
                WHERE q.recorded_at=%s::date+time '15:00' AND q.price_basis='RAW' AND b.code=ANY(%s)""", (day,codes)).fetchall()
            for code in codes:
                matching = [q for q in values if q["code"] == code]
                if len(matching) == 1:
                    quotes[(day,code)] = matching[0]
        for row in rows:
            state, outcome = reconcile(row, quotes.get((row["target_date"],row["symbol"][:6])), now)
            counts["processed"] += 1
            counts["reviewed" if state == "REVIEWED" else "waiting" if state in ("PENDING","WAITING_DATA") else "unavailable"] += 1
            if row["state"] != state or row["outcome"] != outcome:
                conn.execute("""UPDATE alpha_forge.trend_research_record SET state=%s,outcome=%s,attempted_at=%s,
                    checked_at=CASE WHEN %s='REVIEWED' THEN %s ELSE checked_at END WHERE job_id=%s AND symbol=%s""",
                    (state,Jsonb(outcome),now,state,now,row["job_id"],row["symbol"]))
            else:
                conn.execute("UPDATE alpha_forge.trend_research_record SET attempted_at=%s WHERE job_id=%s AND symbol=%s", (now,row["job_id"],row["symbol"]))
        from .trend_learning import persist_summary
        for job_id in sorted({r["job_id"] for r in rows}):
            persist_summary(conn, job_id)
        conn.execute("INSERT INTO alpha_forge.trend_review_run(trigger,result) VALUES(%s,%s)", (trigger,Jsonb(counts)))
    return counts


def listing(limit=100, offset=0):
    from .trend_store import OWNER
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        records = cur.execute("""SELECT r.*,j.status AS job_status FROM alpha_forge.trend_research_record r
            JOIN alpha_forge.trend_job j ON j.id=r.job_id WHERE j.owner=%s ORDER BY r.created_at DESC,r.symbol LIMIT %s OFFSET %s""", (OWNER,limit,offset)).fetchall()
        aggregate = cur.execute("""SELECT count(*) AS total,count(DISTINCT r.symbol) AS stocks,
            count(*) FILTER (WHERE r.state='REVIEWED') AS reviewed,
            count(*) FILTER (WHERE r.state IN ('PENDING','WAITING_DATA')) AS waiting,
            count(*) FILTER (WHERE r.state IN ('UNAVAILABLE','BASIS_MISMATCH')) AS unavailable,
            count(*) FILTER (WHERE (r.outcome->>'eligible')::boolean=true) AS eligible,
            count(*) FILTER (WHERE (r.outcome->>'direction_match')::boolean=true) AS matched,
            count(*) FILTER (WHERE (r.outcome->>'eligible')::boolean=true AND (r.outcome->>'direction_match')::boolean=false) AS mismatched
            FROM alpha_forge.trend_research_record r JOIN alpha_forge.trend_job j ON j.id=r.job_id WHERE j.owner=%s""", (OWNER,)).fetchone()
        last = cur.execute("SELECT * FROM alpha_forge.trend_review_run ORDER BY id DESC LIMIT 1").fetchone()
    summary = [f"已留档 {aggregate['total']} 条研究，涉及 {aggregate['stocks']} 只股票；完成收盘核对 {aggregate['reviewed']} 条。",
               f"盘前留档且方向明确的样本 {aggregate['eligible']} 条，其中方向一致 {aggregate['matched']} 条、出现偏差 {aggregate['mismatched']} 条。",
               f"等待收盘或行情补齐 {aggregate['waiting']} 条，数据或口径待核验 {aggregate['unavailable']} 条。",
               "历史回看、追问及盘中观察不计入事前方向统计；同股多次研究可能相关，以上记录不是独立回测或收益证明。"]
    return {"items": records, "summary": aggregate, "summary_text": summary, "last_run": last,
            "policy": "按研究时确定的下一交易日核对：交易日15:30后每30分钟检查已同步收盘数据，不调用模型、不补采行情。"}


async def worker():
    while True:
        try:
            now = datetime.now(market.CN)
            if now.time() >= time(15, 30) and not await asyncio.to_thread(trading_calendar.block_reason, now):
                await asyncio.to_thread(run_review, "automatic", now)
                from .limit_up_skill import maybe_upgrade
                await asyncio.to_thread(maybe_upgrade)
        except Exception:
            LOG.exception("post-close research review failed; retrying next interval")
        await asyncio.sleep(1800)
