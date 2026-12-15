"""Source routing. Java's closed RAW bar wins for each individual stock/day."""
from __future__ import annotations

import asyncio
import functools
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import polars as pl
from fastapi import APIRouter
from . import storage

LOG=logging.getLogger(__name__)
CN=ZoneInfo("Asia/Shanghai")
SYMBOL_PATTERN = r"^(?:(?:60|68)\d{4}\.SH|(?:00|30)\d{4}\.SZ|(?:[48]\d{5}|920\d{3})\.BJ)$"
SYMBOL = re.compile(SYMBOL_PATTERN)
router=APIRouter(prefix="/api/shared-stock",tags=["shared-stock"])
BENCHMARKS = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000680.SH": "科创综指",
}
STATE={"last_capture":None,"capture_error":None}

def enabled():
    return bool(os.environ.get("STOCK_SHARED_DSN"))

CATALOG_PATH = "ext_data/ashare_listings/part.parquet"


def equity_universe():
    with storage.connect() as conn:
        rows = conn.execute("SELECT symbol FROM tickflow.extension_record WHERE path=%s ORDER BY symbol", (CATALOG_PATH,)).fetchall()
        if not rows:
            rows = conn.execute("SELECT code || '.' || exchange FROM tickflow.stock_master ORDER BY 1")
        return sorted({symbol for (symbol,) in rows if SYMBOL.fullmatch(symbol)})


def service_pages(client, path, **params):
    total = fetched_at = None
    rows = []
    for page in range(1,1001):
        response = client.get(path, params=dict(params,page=page,size=500))
        response.raise_for_status()
        doc = response.json()
        if total is None:
            total, fetched_at = int(doc["total"]), doc["meta"]["fetchedAt"]
        if total != doc["total"] or fetched_at != doc["meta"]["fetchedAt"]:
            raise ValueError("行情服务分页快照已变化")
        rows.extend(doc["items"])
        if len(rows) == total:
            return rows, doc["meta"]
        if not doc["items"] or len(rows) > total:
            break
    raise ValueError("行情服务分页不完整")


def sync_catalog(repo, now):
    from app.services.ext_data import ExtConfig,ExtConfigStore,ExtField
    root = repo.store.data_dir
    path = root / CATALOG_PATH
    with storage.connect() as conn:
        conn.autocommit = True
        checkpoint = conn.execute("SELECT recorded_at FROM tickflow.file_state WHERE path=%s",(CATALOG_PATH,)).fetchone()
        if path.exists() and checkpoint and checkpoint[0].astimezone(CN).date() == now.date():
            return
        with service_client(base_url=service_url(conn), timeout=15) as client:
            raw, meta = service_pages(client,"/api/v2/stocks/list",scope="all")
        exchange = {"SSE":"SH","SZSE":"SZ","BSE":"BJ"}
        rows = []
        for item in raw:
            code = item["code"]
            symbol = code+"."+exchange[item["exchange"]]
            if not SYMBOL.fullmatch(symbol) or not item["name"]:
                raise ValueError("A 股目录代码或名称无效")
            rows.append(dict(symbol=symbol,code=code,exchange=exchange[item["exchange"]],market="cn",type="stock",
                             region="CN",name=item["name"],board=item["board"]))
        if not rows or len({r["symbol"] for r in rows}) != len(rows):
            raise ValueError("A 股目录为空或有重复代码")
        frame=pl.from_dicts(rows)
        # Java remains the owner of its stock master. Only store missing instrument metadata.
        with conn.transaction():
            conn.execute("""INSERT INTO tickflow.instrument_extra(dataset,symbol,attributes)
                SELECT 'instruments',r->>'symbol',r FROM jsonb_array_elements(%s::jsonb) r
                WHERE NOT EXISTS(SELECT FROM public.stock_basic b WHERE b.code=r->>'code')
                ON CONFLICT(dataset,symbol) DO UPDATE SET attributes=tickflow.instrument_extra.attributes || excluded.attributes""",
                (frame.write_json(),))
        store=ExtConfigStore(root)
        if not store.get("ashare_listings"):
            store.upsert(ExtConfig("ashare_listings","A 股上市目录","snapshot",[ExtField(k) for k in frame.columns]))
        # Publish the active list and complete projection before marking this catalog current in PostgreSQL.
        storage.publish(path,frame)
        refresh_master(root)
        repo._refresh_instruments()
        storage.capture_file(conn,root,path,{})
    return frame.height


def persist_daily(fetch, symbols, repo, count, start_date, end_date, on_chunk_done):
    end = end_date or datetime.now(CN)
    start = start_date or end - timedelta(days=365)
    failed = []
    data = fetch(symbols, count=count, start_time=start, end_time=end,
                 on_chunk_done=on_chunk_done, failed_out=failed)
    if data.height:
        repo.append_daily(data)
        repo.store._register_views()
    if failed:
        raise RuntimeError(f"共享日线已保留成功记录，{len(failed)} 只缺失行情待重试")
    return data.height

# 老狗数据：控制台/注册仍走域名 https://www.laogoudata.cn/（正规门面）；
# 行情接口直连广州腾讯云后端 http://134.175.45.143:9000/api/v2/...（不绕 CF）
DEFAULT_QUOTE_ORIGIN = "http://134.175.45.143:9000"


def normalize_quote_origin(url: str) -> str:
    """Accept https://host or https://host/api; callers append /api/v2/..."""
    raw = (url or "").strip().rstrip("/")
    if raw.endswith("/api"):
        raw = raw[:-4].rstrip("/")
    return raw


def service_url(conn):
    override = os.environ.get("STOCK_QUOTE_BASE_URL", "").strip()
    if override:
        return normalize_quote_origin(override)
    row = conn.execute("SELECT base_url FROM public.quote_source WHERE id=1").fetchone() if conn is not None else None
    if row and row[0]:
        return normalize_quote_origin(row[0])
    return DEFAULT_QUOTE_ORIGIN


def service_headers():
    try:
        from app import secrets_store
        key = secrets_store.get_quote_api_key()
    except Exception:
        key = os.environ.get("STOCK_QUOTE_API_KEY", "").strip()
    return {"X-Api-Key": key} if key else {}


def service_client(**kwargs):
    headers = service_headers()
    headers.update(kwargs.pop("headers", None) or {})
    kwargs.setdefault("trust_env", False)
    return httpx.Client(headers=headers, **kwargs)

def allowed_service_url(url):
    from urllib.parse import urlsplit
    target = urlsplit(url)
    with storage.connect() as conn:
        origin = urlsplit(service_url(conn))
    return (target.scheme, target.netloc) == (origin.scheme, origin.netloc) and target.path.startswith("/api/")


def java_history(base, symbol, start, end):
    if not SYMBOL.fullmatch(symbol):
        raise ValueError("需要明确的 A 股证券代码")
    with service_client(base_url=base, timeout=12) as client:
        raw,meta=service_pages(client,"/api/v2/stocks/kline",symbol=symbol[:6],period="daily",fqt=0,
                               start_date=start.strftime("%Y%m%d"),end_date=end.strftime("%Y%m%d"))
    if meta.get("symbol") != symbol[:6] or meta.get("adjustment") != "RAW" or meta.get("period") != "daily":
        raise ValueError("不复权日线来源口径不匹配")
    stamp=datetime.fromisoformat(meta["fetchedAt"]).astimezone(CN)
    seen=set()
    rows=[]
    for item in raw:
        day=date.fromisoformat(item["at"][:10])
        if item["code"] != symbol[:6] or day in seen or not start<=day<=end:
            raise ValueError("证券代码或交易日期不匹配")
        seen.add(day)
        if day>stamp.date() or (day==stamp.date() and stamp.hour<15):
            continue
        if item["ohlcStatus"]!="VALID":
            continue
        values=[item[k] for k in ("open","high","low","close","volumeLots","turnoverYuan")]
        if not all(v is not None and math.isfinite(v) for v in values) or min(values[:4])<=0 or min(values[4:])<0:
            continue
        rows.append(dict(symbol=symbol,date=day,open=values[0],high=values[1],low=values[2],close=values[3],
                         volume=values[4],amount=values[5]))
    if not rows:
        return pl.DataFrame()
    from app.data_providers.normalizer import normalize_daily
    return normalize_daily(pl.from_dicts(rows))


def minute_history(symbol, day):
    with storage.connect() as conn:
        base = service_url(conn)
    with service_client(timeout=18) as client:
        response = client.get(base + "/api/v2/stocks/kline",params={"symbol":symbol[:6],"period":"1m",
            "start_date":day.strftime("%Y%m%d"),"end_date":day.strftime("%Y%m%d"),"fqt":1,"size":500})
        response.raise_for_status()
        doc = response.json()
    if doc["meta"].get("adjustment") != "QFQ" or doc["meta"].get("symbol") != symbol[:6] or doc["total"] != len(doc["items"]):
        raise ValueError("分钟行情口径或行数不匹配")
    rows = []
    for row in doc["items"]:
        at = datetime.fromisoformat(row["at"])
        if row["code"] != symbol[:6] or at.date() != day:
            raise ValueError("分钟行情代码或交易日期不匹配")
        if row["ohlcStatus"] == "VALID":
            rows.append(dict(symbol=symbol,datetime=at,open=row["open"],high=row["high"],low=row["low"],
                             close=row["close"],volume=row["volumeLots"],amount=row["turnoverYuan"]))
    return pl.from_dicts(rows, infer_schema_length=None) if rows else pl.DataFrame()


def index_history(symbol, start_time, end_time, count):
    end = min((end_time or datetime.now(CN)).date(), datetime.now(CN).date())
    start = start_time.date() if start_time else end - timedelta(days=int(2 * (count or 250)))
    params = dict(symbol=symbol[:6], start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"), size=500)
    with storage.connect() as conn:
        base = service_url(conn)
    rows = []
    with service_client(timeout=25) as client:
        for page in range(1, 100):
            response = client.get(base + "/api/v2/indices/history", params=dict(params,page=page))
            response.raise_for_status()
            doc = response.json()
            if doc["meta"].get("symbol") != symbol[:6] or doc["meta"].get("adjustment") != "INDEX":
                raise ValueError("指数代码或价格口径不匹配")
            for item in doc["items"]:
                day = date.fromisoformat(str(item["日期"])[:10])
                if not start <= day <= end:
                    raise ValueError("指数日期不匹配")
                rows.append(dict(symbol=symbol,date=day,open=item["开盘"],high=item["最高"],low=item["最低"],
                                 close=item["收盘"],volume=item["成交量"],amount=item["成交额"]))
            if len(rows) >= doc["total"]:
                break
            if not doc["items"]:
                raise ValueError("指数日线分页不完整")
    if len(rows) != doc["total"] or len({r["date"] for r in rows}) != len(rows):
        raise ValueError("指数日线分页异常")
    if not rows:
        return pl.DataFrame()
    from app.data_providers.normalizer import normalize_daily
    result = normalize_daily(pl.from_dicts(rows)).sort("date")
    return result.tail(count) if count and not start_time else result


def prefer_database(upstream):
    @functools.wraps(upstream)
    def fetch(symbols,count=None,batch_size=None,rpm=None,start_time=None,end_time=None,on_chunk_done=None,failed_out=None,adjust="none"):
        if not symbols:
            return pl.DataFrame()
        if adjust != "none" or not enabled():
            raise ValueError("A 股日线需要共享库及不复权口径")
        stocks = [s for s in symbols if SYMBOL.fullmatch(s)]
        others = [s for s in symbols if s not in stocks]
        if others:
            pieces = []
            for symbol in others:
                if symbol not in BENCHMARKS:
                    if failed_out is None:
                        raise ValueError(f"暂不支持该证券: {symbol}")
                    failed_out.append(symbol)
                    continue
                pieces.append(index_history(symbol, start_time, end_time, count))
            if stocks:
                pieces.append(fetch(stocks,count,batch_size,rpm,start_time,end_time,on_chunk_done,failed_out,adjust))
            return pl.concat([p for p in pieces if p.height],how="diagonal_relaxed") if any(p.height for p in pieces) else pl.DataFrame()
        end=(end_time or datetime.now(CN)).date()
        now=datetime.now(CN)
        if end==now.date() and now.hour<15:end-=timedelta(days=1)
        start=start_time.date() if start_time else end-timedelta(days=max(60,int((count or 250)*1.8)))
        if start>end:return pl.DataFrame()
        with storage.connect() as conn,conn.cursor() as cur:
            pieces=[]
            left=start
            while left<=end:
                right=min(end,left+timedelta(days=13))
                part=storage.daily(cur,left,right,symbols)
                if part.height:pieces.append(part)
                left=right+timedelta(days=1)
            java=pl.concat(pieces,how="vertical_relaxed") if pieces else pl.DataFrame()
            cur.execute("""SELECT DISTINCT recorded_at::date FROM public.market_index WHERE code='000001'
                         AND recorded_at >= %s::date AND recorded_at < %s::date+1""",(start,end))
            dates={d[0] for d in cur}
            if end.weekday()<5:dates.add(end)
            base=service_url(conn)
        observed={}
        if java.height:
            for sym,d in java.select("symbol","date").iter_rows():observed.setdefault(sym,set()).add(d)
        missing=[s for s in symbols if not observed.get(s) or dates-observed[s]]
        other=pl.DataFrame()
        if missing:
            # Record individual failures while retaining confirmed PostgreSQL and HTTP rows.
            missing_frames=[]
            def supplement(symbol):
                try:
                    return java_history(base,symbol,start,end)
                except (ValueError, KeyError, httpx.HTTPError) as exc:
                    if failed_out is None:
                        raise
                    LOG.warning("RAW history unavailable for %s: %s",symbol,type(exc).__name__)
                    failed_out.append(symbol)
                    return pl.DataFrame()
            with ThreadPoolExecutor(max_workers=3) as pool:
                for offset in range(0,len(missing),12):
                    chunk=missing[offset:offset+12]
                    for part in pool.map(supplement,chunk):
                        if part.height:missing_frames.append(part)
                    if on_chunk_done:on_chunk_done(offset+len(chunk),len(missing))
                    if failed_out is not None and len(failed_out)>=24:
                        failed_out.extend(missing[offset+len(chunk):])
                        break
            if missing_frames:other=pl.concat(missing_frames,how="diagonal_relaxed")
        elif on_chunk_done:on_chunk_done(1,1)
        if java.height: other=pl.concat([other,java],how="diagonal_relaxed") if other.height else java
        if not other.height:return other
        result=other.unique(subset=["symbol","date"],keep="last").sort(["symbol","date"])
        if count and not start_time:result=result.group_by("symbol",maintain_order=True).tail(count)
        return result
    return fetch

def refresh_master(root):
    from app.services.ext_data import ExtConfigStore,ExtConfig,ExtField
    with storage.connect() as conn,conn.cursor() as cur:
        master=storage.instruments(cur).filter(pl.col("symbol").str.contains(SYMBOL_PATTERN))
        industry=storage.frame(cur,"SELECT code,name,industry FROM tickflow.stock_industry")
        # Independent Java datasets retain their real classification and units.
        cur.execute("SELECT max(recorded_at)::date FROM public.stock_quote WHERE price_basis='RAW'")
        day=cur.fetchone()[0]
        flow=storage.frame(cur,"SELECT * FROM tickflow.stock_flow WHERE recorded_at=%s::date+time '15:00'",(day,)) if day else pl.DataFrame()
    active=root/CATALOG_PATH
    if active.exists():
        master=master.join(pl.read_parquet(active,columns=["symbol"]),on="symbol",how="semi")
    if master.is_empty():raise RuntimeError("Empty shared instrument catalog")
    master=master.with_columns(pl.col("as_of").cast(pl.Date,strict=False)) if "as_of" in master else master
    storage.publish(root/"instruments"/"instruments.parquet",master)
    lookup=master.filter(pl.col("market")=="cn").select("code","symbol").unique("code")
    groups=[("stock_industry","Stock 行业分类",industry.rename({"industry":"所属行业"}),"snapshot"),
            ("stock_flow","Stock 个股收盘资金流（元）",flow,"timeseries")]
    for ident,label,df,mode in groups:
        if df.is_empty():continue
        df=df.join(lookup,on="code",how="inner")
        if mode=="timeseries":df=df.with_columns(pl.lit(day).alias("date"))
        store=ExtConfigStore(root)
        fields=[ExtField(c,"float" if dt.is_numeric() else "string",c) for c,dt in df.schema.items()]
        cfg=ExtConfig(id=ident,label=label,mode=mode,fields=fields,symbol_map={"type":"mapped","col":"symbol"},code_map={"type":"mapped","col":"code"})
        store.upsert(cfg)
        target=root/"ext_data"/ident
        if mode=="timeseries":target=target/"timeseries"/("date="+day.isoformat())
        storage.publish(target/"part.parquet",df)
    return master.height

def run_capture():
    captured=storage.capture()
    STATE.update(last_capture=datetime.now(CN).isoformat(),capture_error=None)
    return captured

async def replication():
    while True:
        try:await asyncio.to_thread(run_capture)
        except Exception as exc:
            STATE["capture_error"]=type(exc).__name__
            LOG.exception("Shared auxiliary storage checkpoint failed; it will be retried")
        await asyncio.sleep(60)

@router.get("/status")
def status():
    with storage.connect() as conn:
        db,stamp=conn.execute("SELECT current_database(),now()").fetchone()
        tracked=conn.execute("SELECT dataset,count(*),sum(rows) FROM tickflow.file_state GROUP BY dataset ORDER BY dataset").fetchall()
    return {"database":db,"as_of":stamp,"datasets":[{"name":n,"partitions":p,"cache_rows":r} for n,p,r in tracked],**STATE}

@router.get("/industry-flow")
def industry_flow(day:date|None=None):
    with storage.connect() as conn,conn.cursor() as cur:
        return storage.frame(cur,"""SELECT * FROM tickflow.industry_flow WHERE trading_date=COALESCE(%s::date,
          (SELECT max(trading_date) FROM public.industry_flow_daily)) ORDER BY net_yuan DESC NULLS LAST""",(day,)).to_dicts()

