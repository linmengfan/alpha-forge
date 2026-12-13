"""Paginated A-share stock list with the same stock flags as the Java application."""
from collections import Counter
from functools import lru_cache
from math import isfinite
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.services.screener import ScreenerService
from . import market, storage, watch_db

router = APIRouter(prefix="/api/shared-stock/list", tags=["shared-stock"])
Sort = Literal["code", "name", "price", "pct", "amount", "turnover"]


def board_type(symbol):
    if symbol.endswith(".BJ"):
        return "北交所"
    if symbol.startswith("68"):
        return "科创板"
    if symbol.startswith("30"):
        return "创业板"
    return "主板"


def catalog(conn):
    rows = conn.execute(f"""WITH listing AS (
        SELECT symbol,record->>'name' AS name,split_part(symbol,'.',1) AS code
        FROM tickflow.extension_record WHERE path=%s
    ), basic AS (SELECT *, {watch_db.SYMBOL_SQL} AS symbol FROM public.stock_basic b WHERE b.code ~ %s)
    SELECT coalesce(l.symbol,b.symbol),coalesce(l.name,b.name),b.industry,
           coalesce(b.watchlisted,false),coalesce(b.pinned,false),coalesce(b.holding,false),
           coalesce(m.ids,ARRAY[]::text[]), l.symbol IS NOT NULL
    FROM listing l FULL JOIN basic b ON b.symbol=l.symbol
    LEFT JOIN (SELECT symbol,array_agg(group_id ORDER BY group_id) AS ids
               FROM alpha_forge.watch_member GROUP BY symbol) m ON m.symbol=coalesce(l.symbol,b.symbol)
    """, (market.CATALOG_PATH, watch_db.A_CODES))
    columns = ("symbol", "name", "industry", "watchlisted", "pinned", "holding", "groups", "listed")
    return [dict(zip(columns, row)) for row in rows]


@lru_cache(maxsize=2)
def close_quotes(repo, day, stamp):
    frame = ScreenerService(repo)._load_enriched_for_date(day)
    if frame.is_empty():
        return {}
    fields = [k for k in ("symbol", "raw_close", "change_pct", "amount", "turnover_rate") if k in frame.columns]
    def number(value):
        return float(value) if value is not None and isfinite(value) else None
    result = {}
    for r in frame.select(fields).iter_rows(named=True):
        change = number(r.get("change_pct"))
        result[r["symbol"]] = dict(price=number(r.get("raw_close")), pct=change * 100 if change is not None else None,
                                   amount=number(r.get("amount")), turnover=number(r.get("turnover_rate")))
    return result


def list_page(rows, quotes, *, scope, group, exchange, board, flag, move, keyword, sort, direction, page, size):
    matched = []
    counts = Counter()
    grouped = 0
    keyword = keyword.strip().casefold()
    for row in rows:
        symbol = row["symbol"]
        code, venue = symbol.split(".")
        board_name = board_type(symbol)
        groups = row["groups"] if row["watchlisted"] else []
        if row["watchlisted"]:
            counts.update(groups or ["ungrouped"])
            grouped += bool(groups)
        if scope == "all" and not row["listed"]:
            continue
        if scope == "watch" and not row["watchlisted"]:
            continue
        if scope == "groups" and (not row["watchlisted"] or
                (group == "all" and not groups) or (group == "ungrouped" and groups) or
                (group not in {"all","ungrouped"} and group not in groups)):
            continue
        if exchange and venue != exchange or board and board != board_name:
            continue
        if flag and not row[flag]:
            continue
        if keyword and keyword not in (symbol+" "+row["name"]+" "+(row["industry"] or "")).casefold():
            continue
        q = quotes.get(symbol, {})
        pct = q.get("pct")
        if move and move != ("missing" if pct is None else "up" if pct > 0 else "down" if pct < 0 else "flat"):
            continue
        matched.append({**row, "groups":groups, "board":board_name, "exchange":venue, "code":code,
                        **{k:q.get(k) for k in ("price","pct","amount","turnover")}})
    # Stable secondary keys keep ties and missing prices deterministic across pages.
    matched.sort(key=lambda r:r["symbol"])
    valid = sorted((r for r in matched if r[sort] is not None), key=lambda r:r[sort], reverse=direction=="desc")
    ordered = valid + [r for r in matched if r[sort] is None]
    ordered.sort(key=lambda r:not r["pinned"])
    last = max(1, (len(ordered)+size-1)//size)
    page = min(page, last)
    return dict(rows=ordered[(page-1)*size:page*size], total=len(ordered), page=page, pages=last,
                counts=dict(counts), grouped=grouped)


@router.get("")
def browse(request: Request, scope: Literal["all","watch","groups"]="all", group: str="all",
           exchange: Literal["","SH","SZ","BJ"]="", board: Literal["","主板","创业板","科创板","北交所"]="",
           flag: Literal["","holding","pinned"]="", move: Literal["","up","down","flat","missing"]="",
           keyword: str=Query("",max_length=80), sort: Sort="code", direction: Literal["asc","desc"]="asc",
           page: int=Query(1,ge=1), size: int=Query(30,ge=1,le=100)):
    repo = request.app.state.repo
    day = repo.latest_enriched_date("stock")
    quotes = {}
    if day:
        path = repo.store.data_dir / "kline_daily_enriched" / f"date={day}" / "part.parquet"
        if path.is_file():
            quotes = close_quotes(repo, day, path.stat().st_mtime_ns)
    with storage.connect() as conn:
        rows = catalog(conn)
    return {**list_page(rows, quotes, scope=scope, group=group, exchange=exchange, board=board, flag=flag,
                        move=move,keyword=keyword,sort=sort,direction=direction,page=page,size=size), "date":day}


class Mark(BaseModel):
    flag: Literal["pinned","holding","watchlisted"]
    value: bool


@router.put("/{symbol}/mark")
def mark(symbol: str, body: Mark):
    from app.services import watchlist
    try:
        with watch_db.session() as state:
            watch_db.set_flag(state.conn, symbol, body.flag, body.value)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    watchlist.notify_changed()
    return {"symbol":symbol, "flag":body.flag,"value":body.value}

