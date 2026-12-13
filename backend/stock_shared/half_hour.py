"""Shanghai half-hour market refresh. PostgreSQL owns the schedule ledger."""
import logging
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from datetime import date, datetime, time, timedelta

import httpx
import polars as pl
from fastapi import Query, Request
from psycopg.rows import dict_row

from app.services.pipeline_jobs import try_acquire_run_slot, release_run_slot
from . import market, storage, trading_calendar

LOG = logging.getLogger(__name__)
JOB = "ashare_half_hour"
LOCK = 6712053001
COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]


def slot_for(now):
    local = now.astimezone(market.CN)
    return local.replace(minute=(local.minute // 30) * 30, second=0, microsecond=0)


def last_session(base, now):
    """Use the same exchange calendar as Java, including holidays and year boundaries."""
    now = trading_calendar.local_now(now)
    today = now.date()
    days = trading_calendar.calendar(base, now.year)
    if days.get(today) is None:
        raise ValueError("数据服务未确认今日交易日历")
    closed = [day for day, active in days.items() if active and (day < today or (day == today and now.hour >= 15))]
    if not closed:
        closed = [day for day, active in trading_calendar.calendar(base, now.year - 1).items() if active]
    if not closed:
        raise ValueError("找不到已收盘的交易日")
    return bool(days[today]), max(closed)


def changes(rows, prior):
    if prior.is_empty():
        return rows
    return rows.join(prior.select(COLS), on=COLS, how="anti", nulls_equal=True)


def supplement_close(base, missing, day, slot):
    # Rotate a bounded sample of gaps; suspended or delisted historical symbols may have no bar.
    if not missing:
        return pl.DataFrame(), 0
    offset = int(slot.timestamp() // 1800) * 61 % len(missing)
    ordered = missing[offset:] + missing[:offset]
    deadline = monotonic() + 480
    def fetch(symbol):
        try:
            return market.java_history(base,symbol,day,day), False
        except (ValueError, KeyError, httpx.HTTPError):
            return pl.DataFrame(), True

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = []
        for pos in range(0,len(ordered),9):
            group = list(pool.map(fetch,ordered[pos:pos+9]))
            results.extend(group)
            if monotonic() >= deadline or all(failed for _,failed in group):
                break
    pieces = [df for df,_ in results if df.height]
    return (pl.concat(pieces,how="diagonal_relaxed") if pieces else pl.DataFrame(),
            sum(failed for _,failed in results))


def refresh_close_environment(repo, day, revised_dates):
    """The shared close verifier can finish before, or after, the daily pipeline."""
    from app.jobs.daily_pipeline import update_market_regime
    from app.services import market_mainline, preferences

    if not preferences.get_pipeline_regime_enabled():
        return
    for kind in ("concept", "industry"):
        market_mainline.compute_mainline_incremental(
            repo, repo.store.data_dir, today=day, kind=kind, revised_dates=revised_dates
        )
    update_market_regime(repo, as_of=day)


def refresh_close(conn, repo, day, slot, stats):
    from app.indicators.pipeline import run_pipeline
    from app.api.data import invalidate_data_cache
    from app.api.overview import invalidate_overview_cache

    root = repo.store.data_dir
    # Resume from the last verified close. A new deployment starts at its last enriched day.
    previous = conn.execute("""SELECT max(data_date) FROM tickflow.ashare_sync_run
        WHERE mode='close' AND (status IN ('succeeded','unchanged') OR (status='partial' AND received>0))""").fetchone()[0]
    if previous is None:
        latest = repo.latest_enriched_date("stock")
        previous = min(day, latest + timedelta(days=1)) if latest else day
    universe = sorted(set(market.equity_universe()))
    if not universe:
        raise ValueError("A 股股票目录为空")
    errors = 0
    dates = [r[0] for r in conn.execute("""SELECT DISTINCT recorded_at::date FROM public.market_index
        WHERE recorded_at >= %s AND recorded_at < %s::date+1 ORDER BY 1""", (min(day, previous), day))]
    to_rebuild = {}
    for target in sorted(set(dates) | {day}):
        with conn.cursor() as cur:
            source = storage.daily(cur, target, target)
            rows = source.filter(
                pl.col("symbol").is_in(universe)
                & (pl.col("open")>0) & (pl.col("low")>0) & (pl.col("close")>0)
                & (pl.col("high")>=pl.max_horizontal("open","close")) & (pl.col("low")<=pl.min_horizontal("open","close"))
                & (pl.col("quote_ts").is_null() | (pl.from_epoch(pl.col("quote_ts").cast(pl.Int64), time_unit="ms")
                    .dt.replace_time_zone("UTC").dt.convert_time_zone("Asia/Shanghai").dt.time() >= time(15)))
            ).select(COLS)
        if target == day:
            missing = sorted(set(universe) - set(rows["symbol"]))
            supplemental, errors = supplement_close(market.service_url(conn), missing, day, slot)
            if supplemental.height:
                repo.append_daily(supplemental)
                stats["changed"] += supplemental.height
                rows = pl.concat([rows, supplemental.select(COLS)], how="vertical_relaxed")
            stats["missing"] = len(universe) - rows.height
        if rows.is_empty():
            raise ValueError(f"{target} 的共享库尚无已确认收盘数据")
        # An intraday quote saved by an older client must never become a confirmed close.
        cache = root / "kline_daily" / f"date={target}" / "part.parquet"
        before = pl.read_parquet(cache) if cache.exists() else pl.DataFrame()
        # Cast source decimals and prior Parquet integer volumes to the same units and types.
        rows = rows.with_columns(pl.col(COLS[2:]).cast(pl.Float64))
        if not before.is_empty():
            before = before.with_columns(pl.col(COLS[2:]).cast(pl.Float64))
        delta = changes(rows, before)
        if target == day:
            stats["received"] = rows.height
        if delta.height:
            repo.append_daily(delta)
            stats["changed"] += delta.height
        enriched = root / "kline_daily_enriched" / f"date={target}" / "part.parquet"
        if delta.height or not enriched.exists():
            to_rebuild[target.isoformat()] = rows
        else:
            # Recover if a previous run wrote raw bars and then failed before publishing indicators.
            stored = pl.read_parquet(enriched, columns=["symbol", "raw_close","raw_low","raw_high","amount","volume"])
            check = rows.select("symbol",pl.col("close").alias("raw_close"),pl.col("low").alias("raw_low"),
                                pl.col("high").alias("raw_high"),"amount","volume")
            stored = stored.with_columns(pl.exclude("symbol").cast(pl.Float64))
            if check.join(stored,on=check.columns,how="anti",nulls_equal=True).height:
                to_rebuild[target.isoformat()] = rows
    if to_rebuild:
        repo.wait_for_warmup()
        with repo._lock:
            repo.store._register_views()
        run_pipeline(root, new_dates_only=True, verified_daily=to_rebuild)
        with repo._lock:
            repo.store._register_views()
        repo.refresh_cache()
        invalidate_data_cache()
        invalidate_overview_cache()
    try:
        refresh_close_environment(repo, day, [date.fromisoformat(key) for key in to_rebuild])
    except Exception as exc:
        LOG.exception("市场环境收盘更新失败，下个时段重试")
        stats["detail"] = f"收盘行情已核验；环境计算待重试（{type(exc).__name__}），行情缺口 {stats['missing']} 只"
        return "partial"
    if stats["missing"]:
        stats["detail"] = f"目录中 {stats['missing']} 只无已核验收盘记录" + (f"，本轮补查 {errors} 个请求失败" if errors else "")
        return "partial"
    return "succeeded" if to_rebuild else "unchanged"


def _accept_intraday_records(records, symbols, slot):
    quotes = []
    seen = set()
    captured = datetime.now(market.CN)
    for record in records:
        symbol = record.get("symbol")
        if symbol not in symbols or symbol in seen or record.get("timestamp") is None:
            continue
        stamp = datetime.fromtimestamp(record["timestamp"] / 1000, market.CN)
        if stamp.date() != slot.date() or stamp > captured or stamp < slot - timedelta(minutes=5):
            continue
        seen.add(symbol)
        quotes.append({
            "symbol": symbol, "code": symbol[:6], "quote_time": stamp.isoformat(),
            "price": record["last_price"], "volume_lots": record.get("volume"), "amount_yuan": record.get("amount"),
        })
    return quotes


def refresh_intraday(repo, slot, stats):
    from app.market_data.client import get_realtime_client
    from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField

    symbols = set(market.equity_universe())
    if not symbols:
        raise ValueError("A 股股票目录为空")
    client = get_realtime_client()
    quotes = []
    try:
        records = client.quotes.get_by_universes(universes=["CN_Equity_A"]) or []
        quotes = _accept_intraday_records(records, symbols, slot)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        LOG.warning("半小时 health-snapshot 失败，回退分批报价: %s", type(exc).__name__)
        consecutive_failures = 0
        ordered = sorted(symbols)
        for pos in range(0, len(ordered), 100):
            batch = ordered[pos:pos + 100]
            try:
                quotes.extend(_accept_intraday_records(client.quotes.get(batch) or [], symbols, slot))
                consecutive_failures = 0
            except (httpx.HTTPError, ValueError, KeyError) as batch_exc:
                LOG.warning("A股同步批次 %d 失败: %s", pos // 100 + 1, type(batch_exc).__name__)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    break
    stats.update(received=len(quotes), missing=len(symbols) - len(quotes))
    if not quotes:
        raise ValueError("行情服务未返回可核验的本时段报价")
    frame = pl.from_dicts(quotes, infer_schema_length=None)
    ident = "ashare_half_hour_quotes"
    cfgs = ExtConfigStore(repo.store.data_dir)
    if not cfgs.get(ident):
        cfgs.upsert(ExtConfig(id=ident,label="A 股半小时行情",mode="timeseries",
            fields=[ExtField(k,"float" if k in {"price","volume_lots","amount_yuan"} else "string",k) for k in frame.columns]))
    root = repo.store.data_dir
    path = root / "ext_data" / ident / "slots" / f"date={slot.date()}" / f"slot-{slot:%H%M}.parquet"
    latest = root / "ext_data" / ident / "timeseries" / f"date={slot.date()}" / "part.parquet"
    storage.publish(path, frame)
    with storage.connect() as conn:
        conn.autocommit = True
        storage.capture_file(conn, root, path, {})
        storage.publish(latest, frame)
        storage.capture_file(conn, root, latest, {})
    stats["changed"] = frame.height
    if stats["missing"]:
        stats["detail"] = "部分标的缺少本时段可核验报价"
        return "partial"
    return "succeeded"


def run(repo, trigger="scheduled", now=None):
    from .market_fetch import load_plan
    if trigger != "manual" and load_plan()["cadence"] == "off":
        return
    now = (now or datetime.now(market.CN)).astimezone(market.CN)
    slot = slot_for(now)
    # A manual click must run even when this half-hour already finished.
    job_key = f"manual-{int(now.timestamp())}" if trigger == "manual" else ""
    with storage.connect() as conn:
        conn.autocommit = True
        if not conn.execute("SELECT pg_try_advisory_lock(%s)",(LOCK,)).fetchone()[0]:
            # Record a crossed slot without overwriting the owner of an existing slot.
            conn.execute("""INSERT INTO tickflow.ashare_sync_run(slot,job_key,trigger_type,status,finished_at,detail)
                VALUES(%s,%s,%s,'skipped',clock_timestamp(),'上一时段仍在同步') ON CONFLICT DO NOTHING""",(slot,job_key or f"busy-{int(now.timestamp())}",trigger))
            return
        conn.execute("""UPDATE tickflow.ashare_sync_run SET status='failed',finished_at=clock_timestamp(),
            detail='进程中断，本时段未完成' WHERE status='running' AND job_key=''""")
        if trigger == "startup":
            conn.execute("""UPDATE tickflow.ashare_sync_run SET job_key='attempt-' || extract(epoch FROM started_at)::text
                WHERE slot=%s AND job_key='' AND status='failed'""",(slot,))
        claimed = conn.execute("""INSERT INTO tickflow.ashare_sync_run(slot,job_key,trigger_type,status)
            VALUES(%s,%s,%s,'running') ON CONFLICT DO NOTHING RETURNING slot""",(slot, job_key, trigger)).fetchone()
        if not claimed:
            return
        stats = dict(mode=None, data_date=None, received=0, changed=0, missing=0, detail=None)
        status = "failed"
        owner = JOB + slot.isoformat()
        held = try_acquire_run_slot(owner)
        try:
            # A closed date must never fall through to the previous close and fetch its gaps.
            reason = trading_calendar.block_reason(now)
            if reason:
                status, stats["detail"] = "skipped", reason
            elif slot.hour >= 18 and trigger != "manual":
                status, stats["detail"] = "skipped", "收盘后 18:00 起暂停自动同步"
            elif not held:
                status, stats["detail"] = "skipped", "已有数据任务占用写入槽"
            else:
                catalog_warning = None
                try:
                    market.sync_catalog(repo,now)
                except (ValueError,KeyError,httpx.HTTPError) as exc:
                    LOG.warning("当日股票目录刷新失败: %s",type(exc).__name__)
                    catalog_warning = "目录服务暂不可用，沿用共享库目录"
                is_open, day = last_session(market.service_url(conn), now)
                live = is_open and (time(9,30) <= slot.time() <= time(11,30) or time(13) <= slot.time() < time(15))
                stats.update(mode="intraday" if live else "close", data_date=now.date() if live else day)
                conn.execute("""UPDATE tickflow.ashare_sync_run SET mode=%s,data_date=%s WHERE slot=%s AND job_key=%s""",
                             (stats["mode"],stats["data_date"],slot,job_key))
                if not live:
                    status = refresh_close(conn, repo, day, slot, stats)
                else:
                    from .market_fetch import load_plan
                    if load_plan()["scope"] == "full":
                        status = refresh_intraday(repo, slot, stats)
                    else:
                        status, stats["detail"] = "skipped", "当前为自选刷新，跳过全市场半小时报价"
                if catalog_warning:
                    stats["detail"] = "；".join(filter(None,(stats["detail"],catalog_warning)))
                    status = "partial"
        except Exception as exc:
            LOG.exception("半小时同步失败")
            stats["detail"] = str(exc)[:350] if isinstance(exc, ValueError) else type(exc).__name__
        finally:
            if held:
                release_run_slot(owner)
            conn.execute("""UPDATE tickflow.ashare_sync_run SET finished_at=clock_timestamp(),status=%(status)s,
                mode=%(mode)s,data_date=%(data_date)s,received=%(received)s,changed=%(changed)s,
                missing=%(missing)s,detail=%(detail)s WHERE slot=%(slot)s AND job_key=%(job_key)s""",
                         dict(stats,status=status,slot=slot,job_key=job_key))


def record_pipeline(job):
    """Mirror the existing manual and daily job lifecycle without overwriting a timed slot."""
    if not market.enabled():
        return
    when = job.get("started_at") or job.get("finished_at")
    result = job.get("result") or {}
    with storage.connect() as conn:
        conn.execute("""INSERT INTO tickflow.ashare_sync_run
            (slot,job_key,trigger_type,started_at,finished_at,status,mode,changed,detail)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(slot,job_key) DO UPDATE SET finished_at=excluded.finished_at,
            status=excluded.status,changed=excluded.changed,detail=excluded.detail""",
            (when,job["id"],job.get("trigger_type","manual"),when,job.get("finished_at"),
             job["status"],job.get("task_type","pipeline"),result.get("daily_rows",0) if isinstance(result,dict) else 0,
             (job.get("error") or "")[:350] or None))


def schedule_trigger():
    from apscheduler.triggers.cron import CronTrigger
    return CronTrigger(day_of_week="mon-fri", hour="0-17", minute="0,30", timezone=market.CN)


def install(scheduler, repo):
    # The app's process lock ensures unfinished manual jobs belong to the previous process.
    with storage.connect() as conn:
        conn.execute("""UPDATE tickflow.ashare_sync_run SET status='failed',finished_at=clock_timestamp(),
            detail='进程中断，任务未完成' WHERE job_key<>'' AND status='running'""")

    scheduler.add_job(run, schedule_trigger(), args=[repo],
        id=JOB, coalesce=True, misfire_grace_time=240, max_instances=2, replace_existing=True)
    scheduler.add_job(run, "date", args=[repo,"startup"], id=JOB+"_startup", misfire_grace_time=240)


@market.router.get("/sync-runs")
def history(request: Request, limit: int = Query(24, ge=1, le=200)):
    scheduler = request.app.state.scheduler
    job = scheduler.get_job(JOB) if scheduler and scheduler.running else None
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM tickflow.ashare_sync_run WHERE trigger_type IN ('startup','scheduled') ORDER BY slot DESC,started_at DESC LIMIT %s",(limit,))
        rows = cur.fetchall()
        base = market.service_url(conn)
    now = trading_calendar.local_now()
    reason = trading_calendar.block_reason(now, base)
    return {"timezone":"Asia/Shanghai", "next_run":trading_calendar.next_half_hour(now, base) if job and job.next_run_time else None,
            "paused":bool(reason), "pause_reason":reason, "runs":rows}

