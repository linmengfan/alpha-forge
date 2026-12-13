"""Store market data in stock; publish bounded Parquet projections for Polars."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

import polars as pl
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .db_names import RewritingConnection, ident, rewrite_shared_sql

LOG = logging.getLogger(__name__)
BAR = ["symbol", "date", "open", "high", "low", "close", "volume", "amount", "quote_ts"]
DERIVED = BAR[:-1] + ["raw_close", "raw_high", "raw_low", "turnover_rate", "consecutive_limit_ups", "consecutive_limit_downs", "quote_ts"]
AUX = {"kline_minute":"minute_bar","kline_etf_minute":"minute_bar","adj_factor":"adjustment_factor","adj_factor_etf":"adjustment_factor",
       "financials":"financial_report","depth5":"depth_snapshot","ext_data":"extension_record","instruments_ext":"extension_record",
       "kline_ext":"extension_record","pools":"pool_member","backtest_results":"research_result","screener_results":"research_result",
       "regime_history":"market_indicator","mainline_history":"market_indicator",
       "market_regime":"market_indicator","market_mainline":"market_indicator","user_data":"watchlist_entry"}
DAILY = {"kline_daily", "kline_daily_hk", "kline_daily_us", "kline_index_daily", "kline_index_daily_hk", "kline_index_daily_us", "kline_etf_daily"}
INSTRUMENTS = {"instruments","instruments_index","instruments_etf","instruments_index_hk","instruments_index_us"}
ENRICHED = {"kline_daily_enriched","kline_daily_enriched_hk","kline_daily_enriched_us","kline_index_enriched","kline_etf_enriched"}
ROOT = Path(os.environ.get("DATA_DIR","/app/data"))
ALL = DAILY | INSTRUMENTS | ENRICHED | AUX.keys()

def connect():
    raw = psycopg.connect(os.environ["STOCK_SHARED_DSN"], application_name="tickflow_shared", connect_timeout=5,
                          options="-c statement_timeout=90000 -c lock_timeout=3500")
    return RewritingConnection(raw)

def frame(cur, query, args=()):
    cur.execute(rewrite_shared_sql(query) if isinstance(query, str) else query, args)
    names = [col.name for col in cur.description]
    return pl.DataFrame(cur.fetchall(), schema=names, orient="row", infer_schema_length=None)

def daily(cur, start, end, symbols=None, dataset="kline_daily"):
    params = {"dataset":dataset,"start":start,"end":end,"syms":symbols}
    extra = """SELECT symbol,date,open,high,low,close,volume,amount,quote_ts FROM tickflow.daily_extra
               WHERE dataset=%(dataset)s AND date BETWEEN %(start)s AND %(end)s"""
    if symbols is not None: extra += " AND symbol=ANY(%(syms)s)"
    if dataset == "kline_daily":
        base = """SELECT symbol,recorded_at::date AS date,open,high,low,close,volume,amount,NULL::bigint AS quote_ts
                  FROM tickflow.java_close WHERE recorded_at >= %(start)s::date AND recorded_at < %(end)s::date+1"""
        if symbols is not None: base += " AND symbol=ANY(%(syms)s)"
        query = f"""WITH j AS MATERIALIZED ({base}), x AS ({extra})
                 SELECT * FROM j UNION ALL SELECT x.* FROM x WHERE NOT EXISTS
                 (SELECT 1 FROM j WHERE j.symbol=x.symbol AND j.date=x.date)"""
    elif dataset=="kline_index_daily":
        query = f"""WITH x AS ({extra}) SELECT x.symbol,x.date,x.open,x.high,x.low,
          CASE WHEN i.points BETWEEN x.low-0.01 AND x.high+0.01 THEN i.points::float8 ELSE x.close END AS close,
          coalesce(i.volume::float8/100,x.volume) AS volume,coalesce(i.turnover::float8*10000,x.amount) AS amount,x.quote_ts
          FROM x LEFT JOIN public.market_index i ON i.code=split_part(x.symbol,'.',1) AND i.recorded_at=x.date+time '15:00'
          AND x.symbol IN ('000001.SH','399001.SZ','399006.SZ')"""
    else:
        query=extra
    return frame(cur,query,params)

def instruments(cur, dataset="instruments"):
    cur.execute("SELECT attributes FROM tickflow.instrument_extra WHERE dataset=%s ORDER BY symbol",(dataset,))
    rows={r[0]["symbol"]:r[0] for r in cur.fetchall()}
    if dataset=="instruments":
        cur.execute("""SELECT code,name,industry,board FROM public.stock_basic
                       WHERE code ~ '^((60|68|00|30)[0-9]{4}|[48][0-9]{5}|920[0-9]{3})$'""")
        for code,name,industry,board in cur:
            ex="SH" if code.startswith(("60","68")) else "SZ" if code.startswith(("00","30")) else "BJ"
            sym=code+"."+ex
            row=rows.setdefault(sym,{"symbol":sym,"code":code,"exchange":ex,"market":"cn","type":"stock","region":"CN"})
            row.update(name=name,industry=industry,board=board)
    return pl.from_dicts(list(rows.values()),infer_schema_length=None) if rows else pl.DataFrame()

def csv_copy(cur, table, df):
    cols=sql.SQL(",").join(map(sql.Identifier,df.columns))
    query=sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT CSV, NULL '\\N')").format(table,cols)
    with cur.copy(query) as cp:
        cp.write(df.write_csv(include_header=False,null_value=r"\N"))

def encode_schema(df):
    return {"arrow":base64.b64encode(df.clear().write_ipc(None).getvalue()).decode(),"names":df.columns}

def fit(df, schema):
    # PostgreSQL has no unsigned integer or all-null field type. Restore the original Arrow schema.
    if df.is_empty():
        return pl.DataFrame(schema=schema)
    for name,dtype in schema.items():
        if name not in df.columns: df=df.with_columns(pl.lit(None,dtype=dtype).alias(name))
    return df.select([pl.col(name).cast(dtype,strict=False) for name,dtype in schema.items()])

def copy_bars(cur, dataset, df):
    derived=dataset in ENRICHED
    target="enriched_bar" if derived else "daily_extra"
    cols=DERIVED if derived else BAR
    missing=set(df.columns)-set(cols)
    if missing: raise ValueError(f"Unknown market columns in {dataset}: {missing}")
    for name in cols:
        if name not in df.columns: df=df.with_columns(pl.lit(None).alias(name))
    df=df.select(cols).with_columns(pl.lit(dataset).alias("dataset"))
    stage=sql.Identifier("tf_stage_"+target)
    table=ident(target)
    cur.execute(sql.SQL("CREATE TEMP TABLE IF NOT EXISTS {} (LIKE {}) ON COMMIT DELETE ROWS").format(stage,table))
    csv_copy(cur,stage,df)
    names=sql.SQL(",").join(map(sql.Identifier,df.columns))
    assignments=sql.SQL(",").join(sql.SQL("{}=excluded.{}").format(sql.Identifier(c),sql.Identifier(c))
                                  for c in cols if c not in ("symbol","date"))
    select=sql.SQL("SELECT {} FROM {}").format(names,stage)
    args=()
    if dataset=="kline_daily":
        # The Java service owns its rows. Persist just the gaps, never import over Java observations.
        select=sql.SQL("""WITH j AS MATERIALIZED (SELECT symbol,recorded_at::date AS date FROM """) + ident("java_close") + sql.SQL("""
          WHERE recorded_at >= %s::date AND recorded_at < %s::date+1)
          SELECT {} FROM {} s WHERE NOT EXISTS(SELECT 1 FROM j WHERE j.symbol=s.symbol AND j.date=s.date)""").format(names,stage)
        args=(df["date"].min(),df["date"].max())
    cur.execute(sql.SQL("INSERT INTO {} ({}) ").format(table,names)+select+
                sql.SQL(" ON CONFLICT(dataset,date,symbol) DO UPDATE SET {}").format(assignments),args)

def capture_file(conn, root, path, states):
    rel=path.relative_to(root).as_posix(); dataset=rel.split("/")[0]
    first=path.stat()
    if states.get(rel)==(first.st_mtime_ns,first.st_size):return False
    data=path.read_bytes()
    second=path.stat()
    if (first.st_mtime_ns,first.st_size)!=(second.st_mtime_ns,second.st_size):return False
    digest=hashlib.sha256(data).hexdigest()
    df=pl.read_parquet(io.BytesIO(data))
    with conn.transaction(),conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4))",(rel,))
        current = path.stat()
        if (current.st_mtime_ns, current.st_size) != (first.st_mtime_ns, first.st_size):
            return False
        cur.execute("SELECT digest FROM tickflow.file_state WHERE path=%s",(rel,))
        old=cur.fetchone()
        if not old or old[0]!=digest:
            if dataset in DAILY|ENRICHED and df.height: copy_bars(cur,dataset,df)
            elif dataset in INSTRUMENTS and df.height:
                cur.execute("""INSERT INTO tickflow.instrument_extra(dataset,symbol,attributes)
                  SELECT %s,r->>'symbol',r FROM jsonb_array_elements(%s::jsonb) r
                  ON CONFLICT(dataset,symbol) DO UPDATE SET attributes=excluded.attributes
                  WHERE tickflow.instrument_extra.attributes IS DISTINCT FROM excluded.attributes""",(dataset,df.write_json()))
            elif dataset in AUX:
                table=ident(AUX[dataset])
                cur.execute(sql.SQL("DELETE FROM {} WHERE path=%s").format(table),(rel,))
                cur.execute(sql.SQL("""INSERT INTO {}(path,ordinal,symbol,record) SELECT %s,n,r->>'symbol',r
                  from jsonb_array_elements(%s::jsonb) WITH ORDINALITY a(r,n)""").format(table),(rel,df.write_json()))
        cur.execute("""INSERT INTO tickflow.file_state(path,dataset,mtime_ns,bytes,digest,columns_json,rows)
          VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns,bytes=excluded.bytes,
          digest=excluded.digest,columns_json=excluded.columns_json,rows=excluded.rows,recorded_at=now()""",
          (rel,dataset,first.st_mtime_ns,first.st_size,digest,Jsonb(encode_schema(df)),df.height))
    return True

def capture(root=ROOT):
    with connect() as conn:
        conn.autocommit=True
        states={p:(t,s) for p,t,s in conn.execute("SELECT path,mtime_ns,bytes FROM tickflow.file_state")}
        changed=0
        for domain in sorted(ALL):
            for path in sorted((root/domain).rglob("*.parquet")):
                if any(part.startswith(".") for part in path.relative_to(root).parts):continue
                if domain=="user_data" and "watchlist" not in path.name:continue
                if capture_file(conn,root,path,states):changed+=1
            if changed and not states:LOG.info("Captured %s; %s partitions recorded",domain,changed)
        return changed

def publish(path,df):
    path.parent.mkdir(parents=True,exist_ok=True)
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile(dir=path.parent,suffix=".tmp",delete=False) as handle:
        tmp=Path(handle.name)
    try:
        df.write_parquet(tmp); os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def restore(root=ROOT,refresh_daily=False):
    from .db_names import is_standalone
    with connect() as conn,conn.cursor() as cur:
        conn.autocommit=True
        cur.execute("SELECT path,dataset,columns_json FROM tickflow.file_state ORDER BY path")
        manifests=cur.fetchall()
        if not manifests:
            if is_standalone():
                LOG.info("standalone af_file_state empty; skip restore")
                return 0
            raise RuntimeError("Shared market database has not been initialized")
        for rel,dataset,meta in manifests:
            path=(root/rel).resolve()
            if not path.is_relative_to(root.resolve()):raise ValueError(rel)
            if path.exists() and not (refresh_daily and dataset in {"kline_daily","kline_index_daily","instruments"}):continue
            schema=pl.read_ipc(io.BytesIO(base64.b64decode(meta["arrow"]))).schema
            if dataset in DAILY|ENRICHED:
                day=date.fromisoformat(path.parent.name.removeprefix("date="))
                if dataset in DAILY:df=daily(cur,day,day,dataset=dataset)
                else:df=frame(cur,"SELECT * FROM tickflow.enriched_bar WHERE dataset=%s AND date=%s",(dataset,day))
            elif dataset in INSTRUMENTS:df=instruments(cur,dataset)
            else:
                cur.execute(sql.SQL("SELECT record FROM {} WHERE path=%s ORDER BY ordinal").format(
                    ident(AUX[dataset])),(rel,))
                rows=[r[0] for r in cur.fetchall()]
                df=pl.from_dicts(rows,infer_schema_length=None) if rows else pl.DataFrame()
            publish(path,fit(df,schema))
            # Restoring cache files never mutates Java tables. A later capture recognizes their content.
        return len(manifests)

