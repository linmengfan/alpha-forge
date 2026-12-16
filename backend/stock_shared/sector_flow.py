"""板块资金流向网图：读写共用库 sector_flow_* / industry_flow_*，采集走行情服务。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException, Query
from stock_shared import market, storage

LOG = logging.getLogger(__name__)
CN = ZoneInfo("Asia/Shanghai")
CODE_RE = re.compile(r"^(?:00|30|60|68)\d{4}$")
BK_RE = re.compile(r"^BK\d{4,6}$")
VERSION = "sector-flow-graph-v1"
DEFINITION = "行业主力净额按成分股当日累计净流入汇总；连线仅表示相对市场净流入/流出方向，不表示行业间转账。"
HIST_SOURCE = "eastmoney.industry-fund-history"
HIST_VERSION = "industry-flow-history-v1"
PERIODS = frozenset({"LIVE", "AM", "PM", "DAY"})

_sync_lock = threading.Lock()
_sync_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="industry-flow")
_roster_fallback_logged = False


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(CN)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN)
    return dt.astimezone(CN).isoformat(timespec="seconds")


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        v = float(v)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _quote_base(conn) -> str:
    return market.service_url(conn)


def _require_key() -> None:
    if not market.service_headers().get("X-Api-Key"):
        raise HTTPException(400, "尚未配置行情 API Key，请到设置 → 数据源填写后再采集或补采。")


def _fetch_json(route: str, **params):
    _require_key()
    with storage.connect() as conn:
        base = _quote_base(conn)
    with market.service_client(timeout=httpx.Timeout(100, connect=8)) as client:
        r = client.get(f"{base}/api/v2/{route}", params=params or None)
        r.raise_for_status()
        return r.json()


def _universe(conn, day: date, period: str) -> list[dict]:
    if period != "AM":
        am = conn.execute(
            """SELECT m.code, m.stock_name, m.sector_name
               FROM sector_flow_member m
               JOIN sector_flow_frame f ON f.id=m.frame_id
               WHERE f.trading_date=%s AND f.period='AM' AND f.status IN ('READY','PARTIAL')
               ORDER BY f.captured_at DESC""",
            (day,),
        ).fetchall()
        if am:
            seen = set()
            rows = []
            for code, name, sector in am:
                if code in seen:
                    continue
                seen.add(code)
                rows.append({"code": code, "name": name or code, "industry": sector or "未分类"})
            return rows
    rows = _roster_rows(conn)
    return [{"code": c, "name": n, "industry": ind} for c, n, ind in rows]


def _roster_rows(conn) -> list[tuple]:
    """股票池优先复用生产「股票研究室」的 stock_basic 名单（同机 FDW 视图 prod_roster）。

    两套档案来源不同（akshare catalog 全量同步 vs tickflow instruments 维表），
    新股/退市/吸收合并会有几只出入；视图缺失时回退到本库 stock_master，保证可部署性。
    """
    try:
        rows = conn.execute(
            """SELECT code, coalesce(nullif(btrim(name), ''), code), industry
               FROM prod_roster
               WHERE code ~ '^(00|30|60|68)[0-9]{4}$'
               ORDER BY code"""
        ).fetchall()
        if rows:
            return [(c, n, (ind or "").strip() or "未分类") for c, n, ind in rows]
    except Exception:
        global _roster_fallback_logged
        if not _roster_fallback_logged:
            _roster_fallback_logged = True
            LOG.info("prod_roster 不可用，回退本库 stock_master 股票池", exc_info=True)
    return conn.execute(
        """SELECT s.code, coalesce(nullif(btrim(s.name), ''), s.code),
                  coalesce(nullif(btrim(s.industry), ''), '未分类')
           FROM tickflow.stock_master s
           WHERE s.code ~ '^(00|30|60|68)[0-9]{4}$'
           ORDER BY s.code"""
    ).fetchall()


def _latest_quote_time(items: list[dict]) -> datetime | None:
    """快照里最新一条逐股 quoteTime（用于把采集时点对齐到快照之后）。"""
    latest = None
    for it in items:
        raw = it.get("quoteTime")
        if not raw:
            continue
        try:
            qt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if qt.tzinfo is None:
            qt = qt.replace(tzinfo=CN)
        qt = qt.astimezone(CN)
        if latest is None or qt > latest:
            latest = qt
    return latest


def _member_gap(quote_time, captured, period, price, amount, flow) -> str | None:
    if quote_time is None or quote_time.date() != captured.date() or quote_time > captured:
        return "行情时间未知、非当日或超前"
    t = quote_time.timetz().replace(tzinfo=None) if hasattr(quote_time, "timetz") else quote_time.time()
    ct = captured.time()
    if period == "AM":
        if not (datetime.strptime("11:29", "%H:%M").time() <= t <= datetime.strptime("11:31", "%H:%M").time()):
            return "行情不在所需采集窗口"
    elif period == "DAY":
        # 东财等源收盘附近常打 14:57–14:59 戳，不能只认 15:00 整点
        if not (datetime.strptime("14:55", "%H:%M").time() <= t <= datetime.strptime("15:05", "%H:%M").time()):
            return "行情不在所需采集窗口"
    elif period == "LIVE":
        session = (
            datetime.strptime("09:30", "%H:%M").time() <= t <= datetime.strptime("11:30", "%H:%M").time()
            or datetime.strptime("13:00", "%H:%M").time() <= t <= datetime.strptime("15:00", "%H:%M").time()
        )
        if not session or quote_time < captured - timedelta(minutes=5):
            return "行情不在所需采集窗口"
    if price is None or price <= 0 or amount is None or amount <= 0:
        return "价格或成交额缺失无效"
    if flow is None:
        return "资金缺失"
    if abs(flow) > amount:
        return "资金净额超过同口径成交额"
    return None


def _aggregate(frame_id: str, period: str, captured: datetime, source: str, members: list[dict],
               warning: str, day: date, reference_id: str | None = None, end_id: str | None = None) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for m in members:
        groups[m["sector"]].append(m)
    nodes, edges = [], []
    for name in sorted(groups.keys()):
        all_m = groups[name]
        available = [m for m in all_m if m.get("gap") is None]
        expected, valid = len(all_m), len(available)
        coverage = round(10000 * valid / expected) / 100 if expected else 0.0
        nets = [m["netYuan"] for m in available if m.get("netYuan") is not None]
        amts = [m["amountYuan"] for m in available if m.get("amountYuan") is not None]
        net = round(sum(nets), 2) if nets else None
        amount = round(sum(amts), 2) if amts else None
        ratio = round(100 * net / amount, 4) if net is not None and amount and amount != 0 else None
        pos = round(sum(n for n in nets if n > 0), 2) if nets else None
        neg = round(sum(n for n in nets if n < 0), 2) if nets else None
        changes = [m["changePct"] for m in available if m.get("changePct") is not None]
        med = round(float(median(changes)), 4) if changes else None
        inflow = sum(1 for n in nets if n > 0)
        outflow = sum(1 for n in nets if n < 0)
        key = _hash(name)
        if valid == 0:
            status = "NO_DATA"
        elif coverage < 80:
            status = "INSUFFICIENT"
        elif valid == expected:
            status = "COMPLETE"
        else:
            status = "PARTIAL"
        node = {
            "key": key, "name": name, "status": status, "expected": expected, "valid": valid,
            "coveragePct": coverage, "netYuan": net, "amountYuan": amount, "netRatioPct": ratio,
            "positiveNetYuan": pos, "negativeNetYuan": neg, "medianChangePct": med,
            "inflowStocks": inflow, "outflowStocks": outflow,
            "firstQuoteAt": _iso(min((m["quoteTime"] for m in available if m.get("quoteTime")), default=None)),
            "lastQuoteAt": _iso(max((m["quoteTime"] for m in available if m.get("quoteTime")), default=None)),
        }
        nodes.append(node)
        if valid > 0 and coverage >= 80 and net is not None and net != 0:
            if net > 0:
                edges.append({"sectorKey": key, "from": "market", "to": key, "direction": "INFLOW",
                              "amountYuan": abs(net), "netYuan": net})
            else:
                edges.append({"sectorKey": key, "from": key, "to": "market", "direction": "OUTFLOW",
                              "amountYuan": abs(net), "netYuan": net})
    valid_total = sum(1 for m in members if m.get("gap") is None)
    expected_total = len(members)
    coverage_total = 100 * valid_total / expected_total if expected_total else 0
    if valid_total == 0 or coverage_total < 50:
        frame_status = "INSUFFICIENT"
    elif valid_total == expected_total:
        frame_status = "READY"
    else:
        frame_status = "PARTIAL"
    last = max((m["quoteTime"] for m in members if m.get("gap") is None and m.get("quoteTime")), default=None)
    cohort = _hash("|".join(sorted(f"{m['code']}:{m['sector']}" for m in members)))
    input_hash = _hash("\n".join(sorted(
        f"{m['code']}|{m['sector']}|{m.get('netYuan')}|{m.get('amountYuan')}|{m.get('gap')}" for m in members
    )))
    info = {
        "id": frame_id, "version": VERSION, "date": day.isoformat(), "period": period,
        "status": frame_status, "source": source, "capturedAt": _iso(captured),
        "quoteEndAt": _iso(last), "referenceId": reference_id, "endId": end_id,
        "cohortHash": cohort, "inputHash": input_hash,
        "expected": expected_total, "valid": valid_total, "warning": warning, "definition": DEFINITION,
    }
    return {"info": info, "nodes": nodes, "edges": edges, "members": members}


def _save_frame(conn, frame: dict, owner: str | None = None):
    info = frame["info"]
    fid = info["id"]
    captured = datetime.fromisoformat(info["capturedAt"])
    if owner:
        n = conn.execute(
            """UPDATE sector_flow_frame SET captured_at=%s, source=%s, status=%s, reference_id=%s, end_id=%s,
                   cohort_hash=%s, input_hash=%s, expected=%s, valid=%s, payload=%s, lease_until=NULL
                WHERE id=%s AND owner=%s AND status='RUNNING' AND lease_until > now()""",
            (captured, info["source"], info["status"], info.get("referenceId"), info.get("endId"),
             info.get("cohortHash"), info.get("inputHash"), info["expected"], info["valid"],
             json.dumps(info, ensure_ascii=False), fid, owner),
        ).rowcount
        if n != 1:
            raise HTTPException(409, "采集租约失效或帧已被其他任务占用")
    else:
        conn.execute(
            """INSERT INTO sector_flow_frame(id,trading_date,period,captured_at,source,status,reference_id,end_id,
                   cohort_hash,input_hash,expected,valid,payload)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""",
            (fid, date.fromisoformat(info["date"]), info["period"], captured, info["source"], info["status"],
             info.get("referenceId"), info.get("endId"), info.get("cohortHash"), info.get("inputHash"),
             info["expected"], info["valid"], json.dumps(info, ensure_ascii=False)),
        )
        exists = conn.execute("SELECT status FROM sector_flow_frame WHERE id=%s", (fid,)).fetchone()
        if exists and exists[0] not in ("RUNNING",) and exists[0] != info["status"]:
            # 已有完成帧则跳过写入子表
            if exists[0] in ("READY", "PARTIAL", "INSUFFICIENT"):
                return False
        conn.execute(
            """UPDATE sector_flow_frame SET captured_at=%s, source=%s, status=%s, reference_id=%s, end_id=%s,
                   cohort_hash=%s, input_hash=%s, expected=%s, valid=%s, payload=%s, lease_until=NULL
                WHERE id=%s""",
            (captured, info["source"], info["status"], info.get("referenceId"), info.get("endId"),
             info.get("cohortHash"), info.get("inputHash"), info["expected"], info["valid"],
             json.dumps(info, ensure_ascii=False), fid),
        )
    conn.execute("DELETE FROM sector_flow_edge WHERE frame_id=%s", (fid,))
    conn.execute("DELETE FROM sector_flow_member WHERE frame_id=%s", (fid,))
    conn.execute("DELETE FROM sector_flow_node WHERE frame_id=%s", (fid,))
    for n in frame["nodes"]:
        conn.execute(
            """INSERT INTO sector_flow_node(frame_id,sector_key,sector_name,status,expected,valid,coverage_pct,net_yuan,amount_yuan,payload)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (fid, n["key"], n["name"], n["status"], n["expected"], n["valid"], n["coveragePct"],
             n["netYuan"], n["amountYuan"], json.dumps(n, ensure_ascii=False)),
        )
    for e in frame["edges"]:
        conn.execute(
            """INSERT INTO sector_flow_edge(frame_id,sector_key,from_key,to_key,direction,amount_yuan,net_yuan)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (fid, e["sectorKey"], e["from"], e["to"], e["direction"], e["amountYuan"], e["netYuan"]),
        )
    for m in frame["members"]:
        conn.execute(
            """INSERT INTO sector_flow_member(frame_id,code,sector_key,sector_name,stock_name,price,change_pct,
                   net_yuan,amount_yuan,quote_time,gap)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (fid, m["code"], _hash(m["sector"]), m["sector"], m["name"], m.get("price"), m.get("changePct"),
             m.get("netYuan"), m.get("amountYuan"), m.get("quoteTime"), m.get("gap")),
        )
    return True


def _fail_frame(conn, fid: str, owner: str, error: str):
    conn.execute(
        """UPDATE sector_flow_frame SET status='FAILED', error=%s, lease_until=NULL
            WHERE id=%s AND owner=%s AND status='RUNNING'""",
        (error[:1000], fid, owner),
    )


def _claim_frame(fid: str, day: date, period: str, owner: str) -> tuple[bool, str | None]:
    """独立连接占帧，避免 INSERT 冲突污染外层事务。返回 (ok, existing_status|None)。"""
    lease = _now() + timedelta(minutes=3)
    with storage.connect() as conn:
        conn.autocommit = True
        existing = conn.execute("SELECT status, valid FROM sector_flow_frame WHERE id=%s", (fid,)).fetchone()
        if existing and existing[0] in ("READY", "PARTIAL") and (existing[1] or 0) > 0:
            return False, existing[0]
        if existing and existing[0] in ("FAILED", "INSUFFICIENT", "RUNNING"):
            n = conn.execute(
                """UPDATE sector_flow_frame SET status='RUNNING', owner=%s, lease_until=%s, attempts=attempts+1, error=NULL
                    WHERE id=%s AND (
                      status IN ('FAILED','INSUFFICIENT')
                      OR (status='RUNNING' AND (lease_until IS NULL OR lease_until < now()))
                    )""",
                (owner, lease, fid),
            ).rowcount
            return (n == 1), existing[0]
        try:
            conn.execute(
                """INSERT INTO sector_flow_frame(id,trading_date,period,captured_at,source,status,owner,lease_until)
                   VALUES (%s,%s,%s,%s,'pending','RUNNING',%s,%s)""",
                (fid, day, period, _now(), owner, lease),
            )
            return True, None
        except Exception:
            existing = conn.execute("SELECT status FROM sector_flow_frame WHERE id=%s", (fid,)).fetchone()
            return False, existing[0] if existing else None


def _members_from_snapshot(items: list[dict], universe: list[dict], captured: datetime, period: str) -> list[dict]:
    by_code = {}
    for it in items:
        code = str(it.get("code") or "")
        if code in by_code:
            raise ValueError("行情快照代码重复")
        by_code[code] = it
    members = []
    for u in universe:
        code = u["code"]
        if not CODE_RE.match(code):
            continue
        it = by_code.get(code)
        sector = u["industry"] or "未分类"
        name = u["name"]
        price = amount = flow = change = None
        qt = None
        if it:
            price = _num(it.get("price"))
            amount = _num(it.get("turnoverYuan"))
            flow = _num(it.get("mainNetInflowYuan"))
            change = _num(it.get("changeRate") if "changeRate" in it else it.get("changePct"))
            raw_t = it.get("quoteTime")
            if raw_t:
                try:
                    qt = datetime.fromisoformat(str(raw_t).replace("Z", "+00:00")).astimezone(CN)
                except ValueError:
                    qt = None
        gap = _member_gap(qt, captured, period, price, amount, flow)
        members.append({
            "code": code, "name": name, "sector": sector, "price": price, "changePct": change,
            "netYuan": round(flow, 2) if flow is not None else None,
            "amountYuan": round(amount, 2) if amount is not None else None,
            "quoteTime": qt, "gap": gap,
        })
    return members


def _members_from_quote_table(conn, day: date, universe: list[dict]) -> list[dict]:
    """收盘后兜底：用 stock_quote 15:00 的 net_inflow（万元）转元。"""
    rows = conn.execute(
        """SELECT b.code, q.price, q.change_rate, q.net_inflow, q.recorded_at
           FROM public.stock_quote q
           JOIN public.stock_basic b ON b.id=q.stock_id
           WHERE q.price_basis='RAW' AND q.recorded_at >= %s AND q.recorded_at < %s::date + 1
             AND q.recorded_at::time BETWEEN time '14:55' AND time '15:05'
             AND q.net_inflow IS NOT NULL""",
        (day, day),
    ).fetchall()
    by_code = {r[0]: r for r in rows}
    captured = datetime.combine(day, datetime.strptime("15:00", "%H:%M").time(), CN)
    members = []
    for u in universe:
        code = u["code"]
        if not CODE_RE.match(code):
            continue
        r = by_code.get(code)
        if not r:
            members.append({
                "code": code, "name": u["name"], "sector": u["industry"] or "未分类",
                "price": None, "changePct": None, "netYuan": None, "amountYuan": None,
                "quoteTime": None, "gap": "资金缺失",
            })
            continue
        _, price, change, net_wan, recorded = r
        # net_inflow 为万元 → 元；stock_quote 无成交额列，用净额绝对值作金额占位以便聚合
        net = _num(net_wan)
        net_yuan = round(net * 10000, 2) if net is not None else None
        amount_yuan = abs(net_yuan) if net_yuan else None
        qt = recorded if isinstance(recorded, datetime) else captured
        if qt.tzinfo is None:
            qt = qt.replace(tzinfo=CN)
        gap = None if net_yuan is not None else "资金缺失"
        members.append({
            "code": code, "name": u["name"], "sector": u["industry"] or "未分类",
            "price": _num(price), "changePct": _num(change),
            "netYuan": net_yuan, "amountYuan": amount_yuan,
            "quoteTime": qt, "gap": gap,
        })
    return members


def _build_from_health(period: str, day: date, captured: datetime) -> dict:
    data = _fetch_json("market/health-snapshot")
    meta = data.get("meta") or {}
    units = meta.get("units") or {}
    if (
        meta.get("schemaVersion") != "health-snapshot-v1"
        or units.get("turnoverYuan") != "元"
        or units.get("mainNetInflowYuan") != "元"
        or data.get("total") != len(data.get("items") or [])
        or len(data.get("items") or []) > 10000
        or not meta.get("source")
    ):
        raise ValueError("全市场资金快照口径不一致")
    with storage.connect() as conn:
        universe = _universe(conn, day, period)
    members = _members_from_snapshot(data["items"], universe, captured, period)
    warning = ""
    return _aggregate(f"SFG:{period}:{day.isoformat() if period != 'LIVE' else ''}", period, captured,
                      str(meta["source"]), members, warning, day)


def _frame_id(period: str, now: datetime) -> str:
    if period == "LIVE":
        bucket = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0).isoformat(timespec="seconds")
        return f"SFG:LIVE:{bucket}"
    return f"SFG:{period}:{now.date().isoformat()}"


def _load_frame(conn, fid: str, with_members: bool = True) -> dict | None:
    row = conn.execute(
        """SELECT id, trading_date, period, captured_at, source, status, reference_id, end_id,
                  cohort_hash, input_hash, expected, valid, payload, error
           FROM sector_flow_frame WHERE id=%s""",
        (fid,),
    ).fetchone()
    if not row or not row[12]:
        return None
    info = row[12] if isinstance(row[12], dict) else json.loads(row[12])
    nodes = []
    for n in conn.execute(
        "SELECT payload, sector_key, sector_name, status, expected, valid, coverage_pct, net_yuan, amount_yuan FROM sector_flow_node WHERE frame_id=%s",
        (fid,),
    ).fetchall():
        payload = n[0] if isinstance(n[0], dict) else (json.loads(n[0]) if n[0] else {})
        if not payload:
            payload = {
                "key": n[1], "name": n[2], "status": n[3], "expected": n[4], "valid": n[5],
                "coveragePct": float(n[6] or 0), "netYuan": _num(n[7]), "amountYuan": _num(n[8]),
            }
        nodes.append(payload)
    edges = [
        {"sectorKey": e[0], "from": e[1], "to": e[2], "direction": e[3],
         "amountYuan": _num(e[4]), "netYuan": _num(e[5])}
        for e in conn.execute(
            "SELECT sector_key, from_key, to_key, direction, amount_yuan, net_yuan FROM sector_flow_edge WHERE frame_id=%s",
            (fid,),
        ).fetchall()
    ]
    members = []
    if with_members:
        for m in conn.execute(
            """SELECT code, sector_key, sector_name, stock_name, price, change_pct, net_yuan, amount_yuan, quote_time, gap
               FROM sector_flow_member WHERE frame_id=%s""",
            (fid,),
        ).fetchall():
            members.append({
                "code": m[0], "sector": m[2], "name": m[3], "price": _num(m[4]), "changePct": _num(m[5]),
                "netYuan": _num(m[6]), "amountYuan": _num(m[7]), "quoteTime": m[8], "gap": m[9],
            })
    return {"info": info, "nodes": nodes, "edges": edges, "members": members}


def _latest_id(conn, day: date, period: str) -> str | None:
    row = conn.execute(
        """SELECT id FROM sector_flow_frame
           WHERE trading_date=%s AND period=%s AND status IN ('READY','PARTIAL','INSUFFICIENT')
             AND payload IS NOT NULL
           ORDER BY CASE WHEN status IN ('READY','PARTIAL') AND valid > 0 THEN 0 ELSE 1 END,
                    captured_at DESC
           LIMIT 1""",
        (day, period),
    ).fetchone()
    return row[0] if row else None


def _history(conn, day: date, period: str) -> list[dict]:
    rows = conn.execute(
        """SELECT id, status, captured_at, error FROM sector_flow_frame
           WHERE trading_date=%s AND period=%s ORDER BY captured_at DESC LIMIT 30""",
        (day, period),
    ).fetchall()
    return [{"id": r[0], "status": r[1], "capturedAt": _iso(r[2]), "error": r[3]} for r in rows]


def _interpret(frame: dict, morning: dict | None = None) -> dict:
    nodes = [n for n in frame["nodes"] if n.get("coveragePct", 0) >= 80 and n.get("netYuan") is not None]
    inflow = sorted([n for n in nodes if (n.get("netYuan") or 0) > 0], key=lambda n: -n["netYuan"])[:5]
    outflow = sorted([n for n in nodes if (n.get("netYuan") or 0) < 0], key=lambda n: n["netYuan"])[:5]
    state = "MIXED"
    if not nodes:
        state = "INSUFFICIENT"
    label = {"INSUFFICIENT": "证据不足", "MIXED": "多空交织", "DEFENSIVE_TILT": "偏防御", "GROWTH_RETURN": "偏成长"}.get(state, state)
    basis = [
        f"有效行业 {len(nodes)} 个；净流入前部：{('、'.join(n['name'] for n in inflow) or '无')}",
        f"净流出前部：{('、'.join(n['name'] for n in outflow) or '无')}",
    ]
    changes = []
    if morning and frame["info"].get("period") == "PM":
        am_map = {n["key"]: n for n in morning["nodes"]}
        for n in nodes:
            a = am_map.get(n["key"])
            if not a or a.get("netYuan") is None:
                continue
            am_net, pm_net = a["netYuan"], n["netYuan"]
            if am_net < 0 < pm_net:
                direction = "OUT_TO_IN"
            elif am_net > 0 > pm_net:
                direction = "IN_TO_OUT"
            elif am_net > 0 and pm_net > 0:
                direction = "CONTINUES_IN"
            elif am_net < 0 and pm_net < 0:
                direction = "CONTINUES_OUT"
            else:
                direction = "FLAT_OR_ZERO"
            changes.append({
                "key": n["key"], "name": n["name"], "direction": direction,
                "matched": n.get("valid", 0), "expected": n.get("expected", 0),
                "coveragePct": n.get("coveragePct"), "morningNetYuan": am_net, "afternoonNetYuan": pm_net,
            })
    return {
        "state": state, "label": label, "basis": basis,
        "styles": [{"name": n["name"], "expected": n.get("expected"), "valid": n.get("valid"),
                    "coveragePct": n.get("coveragePct"), "netYuan": n.get("netYuan"),
                    "positiveSharePct": None, "medianChangePct": n.get("medianChangePct")} for n in nodes[:12]],
        "changes": changes,
        "inflowSectors": [n["name"] for n in inflow],
        "outflowSectors": [n["name"] for n in outflow],
        "comparisonNote": "下午为累计快照减去上午边界的差分。" if changes else "",
        "limitation": "覆盖不足的行业不参与方向判断；金额单位为元。",
        "defensiveDestinations": [], "counterEvidence": [],
    }


def _breadth(frame: dict) -> list[dict]:
    by_sector: dict[str, list[dict]] = defaultdict(list)
    for m in frame.get("members") or []:
        by_sector[m["sector"]].append(m)
    out = []
    for name, members in sorted(by_sector.items()):
        flow_ok = [m for m in members if m.get("gap") is None]
        price_ok = [m for m in members if m.get("changePct") is not None]
        inflow = sum(1 for m in flow_ok if (m.get("netYuan") or 0) > 0)
        outflow = sum(1 for m in flow_ok if (m.get("netYuan") or 0) < 0)
        rising = sum(1 for m in price_ok if (m.get("changePct") or 0) > 0)
        falling = sum(1 for m in price_ok if (m.get("changePct") or 0) < 0)
        joint = sum(1 for m in members if m.get("gap") is None and (m.get("netYuan") or 0) > 0 and (m.get("changePct") or 0) > 0)
        nets = [m["netYuan"] for m in flow_ok if m.get("netYuan") is not None]
        net = round(sum(nets), 2) if nets else None
        pos = sorted([n for n in nets if n > 0], reverse=True)
        without = round(sum(pos[1:]), 2) if len(pos) > 1 else (0.0 if pos else None)
        share = round(100 * pos[0] / sum(pos), 2) if pos and sum(pos) else None
        expected = len(members)
        valid = len(flow_ok)
        cov = round(100 * valid / expected, 2) if expected else 0
        status = "INSUFFICIENT" if cov < 80 else ("BROAD_PARTICIPATION" if inflow >= max(3, expected * 0.4) else "NARROW_PARTICIPATION")
        out.append({
            "key": _hash(name), "name": name, "expected": expected, "flowValid": valid, "priceValid": len(price_ok),
            "inflowStocks": inflow, "outflowStocks": outflow, "risingStocks": rising, "fallingStocks": falling,
            "jointPositiveStocks": joint, "flowCoveragePct": cov,
            "priceCoveragePct": round(100 * len(price_ok) / expected, 2) if expected else 0,
            "inflowPct": round(100 * inflow / valid, 2) if valid else None,
            "risingPct": round(100 * rising / len(price_ok), 2) if price_ok else None,
            "jointPositivePct": round(100 * joint / expected, 2) if expected else None,
            "netYuan": net, "netWithoutLargestInflowYuan": without, "largestInflowSharePct": share,
            "status": status, "note": "等权家数统计，不代表金额结构。",
        })
    return out


def _capture_sync(period: str) -> dict:
    if period not in ("AM", "DAY", "LIVE"):
        raise HTTPException(400, "period 仅支持 AM / DAY / LIVE")
    now = _now()
    day = now.date()
    fid = _frame_id(period, now)
    owner = str(uuid.uuid4())
    claimed, existing_status = _claim_frame(fid, day, period, owner)
    if not claimed:
        if existing_status in ("READY", "PARTIAL", "INSUFFICIENT", "RUNNING"):
            return {"id": fid, "status": existing_status or "READY", "reused": True}
        raise HTTPException(409, "无法占用采集任务，请稍后重试")
    try:
        warning = ""
        source = ""
        members: list[dict] = []
        try:
            data = _fetch_json("market/health-snapshot")
            meta = data.get("meta") or {}
            units = meta.get("units") or {}
            if (
                meta.get("schemaVersion") != "health-snapshot-v1"
                or units.get("turnoverYuan") != "元"
                or units.get("mainNetInflowYuan") != "元"
                or data.get("total") != len(data.get("items") or [])
                or not meta.get("source")
            ):
                raise ValueError("全市场资金快照口径不一致")
            with storage.connect() as conn:
                universe = _universe(conn, day, period)
            # 采集时点必须取在快照返回之后：快照里逐股 quoteTime 可晚于请求开始时刻，
            # 若用请求前的 now，会被误判为「超前」而整批个股失效（曾一次丢失 1080/5227）。
            cap = _now()
            latest_qt = _latest_quote_time(data["items"])
            if latest_qt and cap <= latest_qt and latest_qt - cap <= timedelta(seconds=120):
                cap = latest_qt + timedelta(seconds=1)
            # 盘后 DAY：放宽窗口，用快照时间当作 15:00 边界
            if period == "DAY" and now.time() > datetime.strptime("15:10", "%H:%M").time():
                cap = datetime.combine(day, datetime.strptime("15:00:30", "%H:%M:%S").time(), CN)
                warning = "盘后按收盘快照入库；采集窗口已放宽。"
            members = _members_from_snapshot(data["items"], universe, cap, period)
            # 若 DAY 且有效资金过少，改用 stock_quote
            if period == "DAY" and sum(1 for m in members if m.get("gap") is None) < max(100, len(members) * 0.2):
                raise ValueError("健康快照有效资金不足，改用收盘报价表")
            source = str(meta["source"])
            captured = cap
        except Exception as snap_err:
            if period != "DAY":
                raise
            LOG.warning("health-snapshot 采集失败，改用 stock_quote: %s", snap_err)
            with storage.connect() as conn:
                universe = _universe(conn, day, period)
                members = _members_from_quote_table(conn, day, universe)
            source = "alpha-forge.stock-quote-close"
            captured = datetime.combine(day, datetime.strptime("15:00", "%H:%M").time(), CN)
            warning = f"已用共用库收盘报价汇总。原因：{snap_err}"
        frame = _aggregate(fid, period, captured, source, members, warning, day)
        with storage.connect() as conn:
            conn.autocommit = False
            _save_frame(conn, frame, owner=owner)
            conn.commit()
        try:
            if period in ("DAY", "LIVE") and captured.time() > datetime.strptime("13:00", "%H:%M").time():
                with storage.connect() as conn:
                    am_id = _latest_id(conn, day, "AM")
                    am = _load_frame(conn, am_id, True) if am_id else None
                    if am:
                        pm = _derive_pm(frame, am)
                        conn.autocommit = False
                        _save_frame(conn, pm, owner=None)
                        conn.commit()
        except Exception:
            LOG.warning("PM 差分未写入，全天帧已保存", exc_info=True)
        return {"id": fid, "status": frame["info"]["status"], "reused": False}
    except Exception as e:
        LOG.exception("sector-flow capture failed")
        with storage.connect() as conn:
            _fail_frame(conn, fid, owner, str(e))
            conn.commit()
        raise HTTPException(502, f"资金采集失败：{e}") from e


def _as_cn(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=CN)
    return dt.astimezone(CN)


def _derive_pm(end: dict, morning: dict) -> dict:
    am_map = {m["code"]: m for m in morning["members"]}
    members = []
    for cur in end["members"]:
        am = am_map.get(cur["code"])
        sector = cur["sector"]
        if not am or am.get("gap") or cur.get("gap"):
            members.append({**cur, "gap": "缺少同日上午边界快照", "netYuan": None, "amountYuan": None})
            continue
        cur_t, am_t = _as_cn(cur.get("quoteTime")), _as_cn(am.get("quoteTime"))
        if not cur_t or not am_t or cur_t <= am_t:
            members.append({**cur, "gap": "缺少同日上午边界快照", "netYuan": None, "amountYuan": None})
            continue
        d_amt = (cur.get("amountYuan") or 0) - (am.get("amountYuan") or 0)
        d_net = (cur.get("netYuan") or 0) - (am.get("netYuan") or 0)
        if d_amt <= 0 or abs(d_net) > d_amt:
            members.append({**cur, "gap": "下午差分不可比", "netYuan": None, "amountYuan": None})
            continue
        chg = None
        if cur.get("price") and am.get("price") and am["price"] > 0:
            chg = round(100 * (cur["price"] / am["price"] - 1), 4)
        members.append({
            "code": cur["code"], "name": cur["name"], "sector": sector,
            "price": cur.get("price"), "changePct": chg,
            "netYuan": round(d_net, 2), "amountYuan": round(d_amt, 2),
            "quoteTime": cur.get("quoteTime"), "gap": None,
        })
    end_info = end["info"]
    day = date.fromisoformat(end_info["date"])
    captured = datetime.fromisoformat(end_info["capturedAt"])
    pm_id = "SFG:PM:" + _hash(end_info["id"])
    return _aggregate(pm_id, "PM", captured, end_info["source"], members, "", day,
                      reference_id=morning["info"]["id"], end_id=end_info["id"])


# ── HTTP ──────────────────────────────────────────────────────────────

@market.router.get("/sector-flow")
def view(
    day: date | None = None,
    period: str = Query("DAY", pattern="^(LIVE|AM|PM|DAY)$"),
    id: str | None = None,
):
    target = day or _now().date()
    with storage.connect() as conn:
        fid = id or _latest_id(conn, target, period)
        selected = _load_frame(conn, fid, True) if fid else None
        morning = None
        if selected and selected["info"].get("referenceId"):
            morning = _load_frame(conn, selected["info"]["referenceId"], False)
        hist = _history(conn, target, period)
    graph = None
    interpretation = None
    breadth = []
    if selected:
        info = selected["info"]
        graph = {"info": {
            "id": info["id"], "date": info.get("date") or target.isoformat(), "period": info.get("period", period),
            "status": info.get("status"), "source": info.get("source"), "capturedAt": info.get("capturedAt"),
            "quoteEndAt": info.get("quoteEndAt"), "referenceId": info.get("referenceId"), "endId": info.get("endId"),
            "expected": info.get("expected"), "valid": info.get("valid"), "warning": info.get("warning") or "",
            "definition": info.get("definition") or DEFINITION,
        }, "nodes": selected["nodes"], "edges": selected["edges"]}
        interpretation = _interpret(selected, morning)
        breadth = _breadth(selected)
    return {
        "enabled": True,
        "date": target.isoformat(),
        "period": period,
        "serverTime": _iso(_now()),
        "schedule": "可手动采集 AM / DAY / LIVE；下午 PM 由全天减上午差分得到。",
        "graph": graph,
        "interpretation": interpretation,
        "breadth": breadth,
        "history": hist,
    }


@market.router.post("/sector-flow/capture")
def capture(period: str = Query("DAY", pattern="^(AM|DAY|LIVE)$")):
    return _capture_sync(period)


@market.router.get("/sector-flow/members")
def members(
    id: str = Query(min_length=3),
    sectorKey: str = Query(min_length=8),
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=100),
):
    with storage.connect() as conn:
        total = conn.execute(
            "SELECT count(*) FROM sector_flow_member WHERE frame_id=%s AND sector_key=%s",
            (id, sectorKey),
        ).fetchone()[0]
        rows = conn.execute(
            """SELECT code, stock_name, price, change_pct, net_yuan, amount_yuan, quote_time, gap
               FROM sector_flow_member WHERE frame_id=%s AND sector_key=%s
               ORDER BY net_yuan DESC NULLS LAST, code
               OFFSET %s LIMIT %s""",
            (id, sectorKey, (page - 1) * size, size),
        ).fetchall()
    items = [{
        "code": r[0], "name": r[1], "price": _num(r[2]), "changePct": _num(r[3]),
        "netYuan": _num(r[4]), "amountYuan": _num(r[5]),
        "quoteTime": _iso(r[6]) if isinstance(r[6], datetime) else (str(r[6]) if r[6] else None),
        "gap": r[7],
    } for r in rows]
    return {"items": items, "total": total, "page": page, "size": size}


def _sequence(daily: list[dict]) -> dict:
    runs = []
    cur = None
    for d in daily:
        net = d.get("netYuan")
        status = d.get("status")
        if status != "READY" or net is None or net == 0:
            cur = None
            continue
        direction = "INFLOW" if net > 0 else "OUTFLOW"
        if cur and cur["direction"] == direction:
            cur["endDate"] = d["date"]
            cur["tradingDays"] += 1
            cur["netYuan"] = round(cur["netYuan"] + net, 2)
        else:
            cur = {"direction": direction, "startDate": d["date"], "endDate": d["date"],
                   "tradingDays": 1, "netYuan": net, "startReason": "符号变化或区间起点"}
            runs.append(cur)
    text = "；".join(
        f"{'流入' if r['direction']=='INFLOW' else '流出'} {r['startDate']}→{r['endDate']}共{r['tradingDays']}日"
        for r in runs[-5:]
    ) or "尚无连续流入/流出片段"
    return {"version": "sector-flow-sequence-v1", "text": text, "trailingGap": False, "runs": runs}


@market.router.get("/sector-flow/range")
def range_view(
    startDate: date = Query(...),
    endDate: date = Query(...),
    period: str = Query("DAY", pattern="^(DAY|AM|PM)$"),
    source: str | None = None,
):
    if endDate < startDate or (endDate - startDate).days > 400:
        raise HTTPException(400, "日期区间无效或超过 400 天")
    with storage.connect() as conn:
        frames = conn.execute(
            """SELECT DISTINCT ON (trading_date) id, trading_date, status, captured_at, source, expected, valid
               FROM sector_flow_frame
               WHERE trading_date BETWEEN %s AND %s AND period=%s
                 AND status IN ('READY','PARTIAL') AND payload IS NOT NULL
               ORDER BY trading_date, captured_at DESC""",
            (startDate, endDate, period),
        ).fetchall()
        frame_ids = [f[0] for f in frames]
        node_rows = []
        if frame_ids:
            node_rows = conn.execute(
                """SELECT frame_id, sector_key, sector_name, status, expected, valid, coverage_pct, net_yuan, amount_yuan
                   FROM sector_flow_node WHERE frame_id = ANY(%s)""",
                (frame_ids,),
            ).fetchall()
    by_day = {f[1].isoformat(): f for f in frames}
    days = []
    d = startDate
    while d <= endDate:
        key = d.isoformat()
        f = by_day.get(key)
        days.append({
            "date": key, "calendar": "UNKNOWN", "status": f[2] if f else "MISSING",
            "frameId": f[0] if f else None, "capturedAt": _iso(f[3]) if f else None,
            "netYuan": None, "includedSectors": 0, "excludedSectors": 0,
            "reason": None if f else "无已存快照",
        })
        d += timedelta(days=1)
    sectors_map: dict[str, dict] = {}
    frame_date = {f[0]: f[1].isoformat() for f in frames}
    for fr, key, name, status, expected, valid, cov, net, amt in node_rows:
        day = frame_date[fr]
        slot = sectors_map.setdefault(key, {
            "node": {"key": key, "name": name, "status": status, "expected": expected, "valid": valid,
                     "coveragePct": float(cov or 0), "netYuan": None, "amountYuan": None,
                     "netRatioPct": None, "positiveNetYuan": None, "negativeNetYuan": None,
                     "medianChangePct": None, "inflowStocks": 0, "outflowStocks": 0,
                     "firstQuoteAt": None, "lastQuoteAt": None},
            "includedDays": 0, "missingDays": 0, "excludedDays": 0,
            "inflowDays": 0, "outflowDays": 0, "inflowDayNetYuan": 0.0, "outflowDayNetYuan": 0.0,
            "daily": [],
        })
        net_f = _num(net)
        st = "READY" if status in ("COMPLETE", "PARTIAL") and cov and float(cov) >= 80 and net_f is not None else "EXCLUDED"
        slot["daily"].append({"date": day, "frameId": fr, "status": st, "netYuan": net_f, "amountYuan": _num(amt), "reason": None})
        if st == "READY":
            slot["includedDays"] += 1
            if net_f > 0:
                slot["inflowDays"] += 1
                slot["inflowDayNetYuan"] = round(slot["inflowDayNetYuan"] + net_f, 2)
            elif net_f < 0:
                slot["outflowDays"] += 1
                slot["outflowDayNetYuan"] = round(slot["outflowDayNetYuan"] + net_f, 2)
            slot["node"]["netYuan"] = round((slot["node"]["netYuan"] or 0) + net_f, 2)
        else:
            slot["excludedDays"] += 1
    sectors = []
    for slot in sectors_map.values():
        slot["daily"].sort(key=lambda x: x["date"])
        slot["sequence"] = _sequence(slot["daily"])
        sectors.append(slot)
    sectors.sort(key=lambda s: (-abs(s["node"].get("netYuan") or 0), s["node"]["name"]))
    sources: dict[str, int] = defaultdict(int)
    for f in frames:
        sources[f[4] or "unknown"] += 1
    return {
        "version": "sector-flow-range-v1",
        "startDate": startDate.isoformat(), "endDate": endDate.isoformat(), "period": period,
        "source": source, "sources": [{"source": k, "dates": v} for k, v in sources.items()],
        "calendarDays": (endDate - startDate).days + 1,
        "tradingDays": len(frames), "unknownCalendarDays": (endDate - startDate).days + 1 - len(frames),
        "savedDays": len(frames), "includedDays": len(frames),
        "days": days, "sectors": sectors,
        "warning": "" if frames else "区间内尚无已保存的资金快照，请先在单日视图采集。",
        "defensiveHistory": [],
    }


# ── 行业历史 ──────────────────────────────────────────────────────────

def _job_row(conn, jid: str) -> dict:
    row = conn.execute(
        """SELECT id, status, owner, lease_until, row_count, error, available_from, available_to, last_success_at, updated_at
           FROM industry_flow_sync WHERE id=%s""",
        (jid,),
    ).fetchone()
    if not row:
        return {"id": jid, "status": "IDLE", "rowCount": 0, "error": None,
                "availableFrom": None, "availableTo": None, "lastSuccessAt": None}
    status = row[1]
    if status == "RUNNING" and row[3] and row[3] < _now().replace(tzinfo=None) and row[3].tzinfo is None:
        # naive compare
        if row[3] < datetime.now():
            status = "FAILED"
    elif status == "RUNNING" and row[3] is not None:
        lease = row[3]
        if lease.tzinfo is None:
            lease = lease.replace(tzinfo=CN)
        if lease < _now():
            status = "FAILED"
    return {
        "id": row[0], "status": status, "rowCount": row[4] or 0, "error": row[5],
        "availableFrom": row[6].isoformat() if row[6] else None,
        "availableTo": row[7].isoformat() if row[7] else None,
        "lastSuccessAt": _iso(row[8]) if row[8] else None,
    }


def _claim_sync(conn, jid: str, owner: str) -> bool:
    lease = datetime.now() + timedelta(minutes=15)
    now = datetime.now()
    try:
        conn.execute(
            """INSERT INTO industry_flow_sync(id,status,owner,lease_until,updated_at)
               VALUES (%s,'RUNNING',%s,%s,%s)""",
            (jid, owner, lease, now),
        )
        return True
    except Exception:
        n = conn.execute(
            """UPDATE industry_flow_sync SET status='RUNNING', owner=%s, lease_until=%s, updated_at=%s, error=NULL
                WHERE id=%s AND (status<>'RUNNING' OR lease_until IS NULL OR lease_until<=%s)""",
            (owner, lease, now, jid, now),
        ).rowcount
        return n == 1


def _finish_sync(conn, jid: str, owner: str, status: str, row_count: int = 0, error: str | None = None,
                 available_from=None, available_to=None):
    conn.execute(
        """UPDATE industry_flow_sync SET status=%s, row_count=%s, error=%s, available_from=%s, available_to=%s,
               last_success_at=CASE WHEN %s IN ('SUCCEEDED','EMPTY') THEN now() ELSE last_success_at END,
               lease_until=NULL, updated_at=now()
            WHERE id=%s AND owner=%s AND status='RUNNING'""",
        (status, row_count, error, available_from, available_to, status, jid, owner),
    )


def _run_catalog(owner: str):
    try:
        data = _fetch_json("industry-flow/catalog")
        meta = data.get("meta") or {}
        if meta.get("source") != HIST_SOURCE or meta.get("schemaVersion") != HIST_VERSION:
            raise ValueError("行业目录合同不一致")
        items = data.get("items") or []
        now = datetime.now()
        with storage.connect() as conn:
            conn.autocommit = False
            n = 0
            for it in items:
                code, name = str(it.get("code") or ""), str(it.get("name") or "")
                if not BK_RE.match(code) or not name:
                    continue
                updated = conn.execute(
                    "UPDATE industry_flow_catalog SET name=%s, fetched_at=%s WHERE code=%s",
                    (name, now, code),
                ).rowcount
                if not updated:
                    conn.execute(
                        "INSERT INTO industry_flow_catalog(code,name,fetched_at) VALUES (%s,%s,%s)",
                        (code, name, now),
                    )
                n += 1
            _finish_sync(conn, "CATALOG", owner, "SUCCEEDED", n)
            conn.commit()
    except Exception as e:
        LOG.exception("catalog sync failed")
        with storage.connect() as conn:
            _finish_sync(conn, "CATALOG", owner, "FAILED", error=str(e)[:500])
            conn.commit()


def _run_history(code: str, owner: str):
    try:
        data = _fetch_json("industry-flow/history", code=code)
        meta = data.get("meta") or {}
        if meta.get("source") != HIST_SOURCE or meta.get("schemaVersion") != HIST_VERSION:
            raise ValueError("行业历史合同不一致")
        if meta.get("period") and meta.get("period") != "DAY":
            raise ValueError("仅支持日级历史")
        units = meta.get("units") or {}
        if units.get("netYuan") and units.get("netYuan") != "元":
            raise ValueError("净额单位须为元")
        today = date.today()
        now = datetime.now()
        rows = data.get("items") or data.get("daily") or []
        saved = 0
        dates = []
        with storage.connect() as conn:
            conn.autocommit = False
            # 确保 catalog 有该码
            name = meta.get("name") or code
            if not conn.execute("SELECT 1 FROM industry_flow_catalog WHERE code=%s", (code,)).fetchone():
                conn.execute(
                    "INSERT INTO industry_flow_catalog(code,name,fetched_at) VALUES (%s,%s,%s)",
                    (code, name, now),
                )
            for it in rows:
                d = it.get("tradingDate") or it.get("date") or it.get("trading_date")
                if not d:
                    continue
                day = date.fromisoformat(str(d)[:10])
                if day >= today:
                    continue
                net = _num(it.get("netYuan") if "netYuan" in it else it.get("net_yuan"))
                dates.append(day)
                ins = conn.execute(
                    """INSERT INTO industry_flow_daily(code,trading_date,net_yuan,fetched_at)
                       VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (code, day, net, now),
                ).rowcount
                if not ins:
                    conn.execute(
                        """UPDATE industry_flow_daily SET net_yuan=%s, fetched_at=%s
                            WHERE code=%s AND trading_date=%s AND fetched_at<=%s""",
                        (net, now, code, day, now),
                    )
                saved += 1
            status = "EMPTY" if saved == 0 else "SUCCEEDED"
            _finish_sync(conn, code, owner, status, saved,
                         available_from=min(dates) if dates else None,
                         available_to=max(dates) if dates else None)
            conn.execute(
                "UPDATE industry_flow_batch_item SET status=%s WHERE code=%s",
                (status, code),
            )
            conn.commit()
    except Exception as e:
        LOG.exception("industry history sync failed %s", code)
        with storage.connect() as conn:
            _finish_sync(conn, code, owner, "FAILED", error=str(e)[:500])
            conn.execute(
                "UPDATE industry_flow_batch_item SET status='FAILED' WHERE code=%s",
                (code,),
            )
            conn.commit()


@market.router.get("/sector-flow/industry-history/catalog")
def industry_catalog():
    with storage.connect() as conn:
        items = [{"code": r[0], "name": r[1]} for r in conn.execute(
            "SELECT code, name FROM industry_flow_catalog ORDER BY code"
        ).fetchall()]
        job = _job_row(conn, "CATALOG")
    return {"items": items, "job": job}


@market.router.post("/sector-flow/industry-history/catalog/sync")
def industry_catalog_sync():
    _require_key()
    owner = str(uuid.uuid4())
    with storage.connect() as conn:
        if not _claim_sync(conn, "CATALOG", owner):
            job = _job_row(conn, "CATALOG")
            if job["status"] == "RUNNING":
                return job
            raise HTTPException(409, "目录同步任务占用中")
        conn.commit()
    _sync_pool.submit(_run_catalog, owner)
    with storage.connect() as conn:
        return _job_row(conn, "CATALOG")


@market.router.post("/sector-flow/industry-history/sync")
def industry_history_sync(code: str = Query(..., min_length=4, max_length=16)):
    if not BK_RE.match(code):
        raise HTTPException(400, "行业代码格式无效")
    _require_key()
    owner = str(uuid.uuid4())
    with storage.connect() as conn:
        if not _claim_sync(conn, code, owner):
            job = _job_row(conn, code)
            if job["status"] == "RUNNING":
                return job
            raise HTTPException(409, "补采任务占用中")
        conn.commit()
    _sync_pool.submit(_run_history, code, owner)
    with storage.connect() as conn:
        return _job_row(conn, code)


@market.router.get("/sector-flow/industry-history/job")
def industry_job(id: str = Query(..., min_length=1, max_length=16)):
    with storage.connect() as conn:
        return _job_row(conn, id)


@market.router.get("/sector-flow/industry-history/batch")
def industry_batch_get():
    with storage.connect() as conn:
        rows = conn.execute("SELECT status, count(*) FROM industry_flow_batch_item GROUP BY status").fetchall()
    counts = {r[0]: r[1] for r in rows}
    total = sum(counts.values())
    return {
        "total": total,
        "pending": counts.get("PENDING", 0),
        "succeeded": counts.get("SUCCEEDED", 0),
        "empty": counts.get("EMPTY", 0),
        "failed": counts.get("FAILED", 0),
    }


@market.router.post("/sector-flow/industry-history/batch")
def industry_batch_start():
    _require_key()
    with storage.connect() as conn:
        conn.autocommit = False
        codes = [r[0] for r in conn.execute("SELECT code FROM industry_flow_catalog ORDER BY code").fetchall()]
        for code in codes:
            conn.execute(
                """INSERT INTO industry_flow_batch_item(code,status) VALUES (%s,'PENDING')
                   ON CONFLICT (code) DO UPDATE SET status='PENDING'""",
                (code,),
            )
        conn.commit()
    # 异步逐个补采
    def drain():
        while True:
            with storage.connect() as conn:
                row = conn.execute(
                    "SELECT code FROM industry_flow_batch_item WHERE status='PENDING' ORDER BY code LIMIT 1"
                ).fetchone()
            if not row:
                break
            code = row[0]
            owner = str(uuid.uuid4())
            with storage.connect() as conn:
                if not _claim_sync(conn, code, owner):
                    conn.execute(
                        "UPDATE industry_flow_batch_item SET status='FAILED' WHERE code=%s AND status='PENDING'",
                        (code,),
                    )
                    conn.commit()
                    continue
                conn.commit()
            _run_history(code, owner)
    _sync_pool.submit(drain)
    return industry_batch_get()


@market.router.get("/sector-flow/industry-history")
def industry_history_view(
    code: str = Query(..., min_length=4, max_length=16),
    startDate: date = Query(...),
    endDate: date = Query(...),
):
    if endDate < startDate or (endDate - startDate).days > 400:
        raise HTTPException(400, "日期区间无效")
    with storage.connect() as conn:
        name_row = conn.execute("SELECT name FROM industry_flow_catalog WHERE code=%s", (code,)).fetchone()
        name = name_row[0] if name_row else code
        bounds = conn.execute(
            """SELECT min(trading_date), max(trading_date), count(*) FROM industry_flow_daily WHERE code=%s""",
            (code,),
        ).fetchone()
        rows = conn.execute(
            """SELECT trading_date, net_yuan FROM industry_flow_daily
               WHERE code=%s AND trading_date BETWEEN %s AND %s ORDER BY trading_date""",
            (code, startDate, endDate),
        ).fetchall()
        job = _job_row(conn, code)
    by_day = {r[0]: _num(r[1]) for r in rows}
    daily = []
    included = inflow = outflow = 0
    total = 0.0
    has_total = False
    d = startDate
    while d <= endDate:
        if d in by_day:
            net = by_day[d]
            status = "READY" if net is not None else "MISSING"
            if net is not None:
                included += 1
                total += net
                has_total = True
                if net > 0:
                    inflow += 1
                elif net < 0:
                    outflow += 1
            daily.append({"date": d.isoformat(), "frameId": None, "status": status, "netYuan": net,
                          "amountYuan": None, "reason": None})
        else:
            daily.append({"date": d.isoformat(), "frameId": None, "status": "MISSING", "netYuan": None,
                          "amountYuan": None, "reason": "无记录"})
        d += timedelta(days=1)
    return {
        "code": code, "name": name, "source": HIST_SOURCE,
        "startDate": startDate.isoformat(), "endDate": endDate.isoformat(),
        "savedFrom": bounds[0].isoformat() if bounds and bounds[0] else None,
        "savedTo": bounds[1].isoformat() if bounds and bounds[1] else None,
        "savedRows": int(bounds[2] or 0) if bounds else 0,
        "includedDays": included, "inflowDays": inflow, "outflowDays": outflow,
        "netYuan": round(total, 2) if has_total else None,
        "daily": daily, "sequence": _sequence(daily), "job": job,
        "warning": "" if included else "本地尚无该行业历史，请先补采。",
    }
