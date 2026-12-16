"""Freeze local market evidence packs for trend-dialogue market briefs."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import index_closes, market, sector_flow
from .trend_evidence import clean
from .trend_store import digest

MAIN_INDICES = (
    "000001.SH",
    "399001.SZ",
    "399006.SZ",
    "000300.SH",
    "000905.SH",
    "000852.SH",
    "000016.SH",
    "000688.SH",
)


def _clip(value, limit=12000):
    text = str(value)
    return text if len(text) <= limit else text[: limit - 20] + "…(截断)"


def _sector_usable(data) -> bool:
    graph = (data or {}).get("graph") or {}
    info = graph.get("info") or {}
    if not graph:
        return False
    valid = info.get("valid")
    if valid is not None and int(valid or 0) <= 0:
        return False
    status = str(info.get("status") or "").upper()
    return status not in {"INSUFFICIENT", "FAILED", "RUNNING"}


def _sector_day(day):
    """未指定日期时，盘中优先取当天已入库的资金快照，而不是上一交易日收盘。"""
    today = datetime.now(market.CN).date()
    if day >= today:
        return day
    for period in ("LIVE", "AM", "PM", "DAY"):
        try:
            if _sector_usable(sector_flow.view(day=today, period=period)):
                return today
        except Exception:  # noqa: BLE001 - probe today's frames only
            continue
    return day


def _sector_pack(day):
    gaps = []
    data = None
    chosen = None
    today = datetime.now(market.CN).date()
    periods = ("LIVE", "DAY", "AM", "PM") if day >= today else ("DAY", "LIVE", "PM", "AM")
    for period in periods:
        try:
            candidate = sector_flow.view(day=day, period=period)
        except Exception as exc:  # noqa: BLE001 - evidence pack must degrade, not abort other topics
            gaps.append(f"板块资金 {period} 快照不可用：{type(exc).__name__}")
            continue
        if _sector_usable(candidate):
            data = candidate
            chosen = period
            if period != periods[0]:
                gaps.append(f"{periods[0]} 证据不足，已改用 {period} 快照")
            break
        info = ((candidate or {}).get("graph") or {}).get("info") or {}
        gaps.append(
            f"{period} 快照不可用：status={info.get('status')} valid={info.get('valid')}/{info.get('expected')}"
        )
        if data is None:
            data = candidate
    if data is None:
        return {"summary": "尚无可用板块资金快照", "data": {"gaps": gaps}, "gaps": gaps}
    graph = (data or {}).get("graph")
    interpretation = (data or {}).get("interpretation") or {}
    breadth = (data or {}).get("breadth") or []
    if not graph:
        gaps.append("当日尚无已保存的板块资金快照")
    elif not _sector_usable(data):
        gaps.append(f"已选时段 {chosen or data.get('period')} 仍证据不足")
    inflow = interpretation.get("inflowSectors") or []
    outflow = interpretation.get("outflowSectors") or []
    top_breadth = sorted(
        [b for b in breadth if b.get("netYuan") is not None],
        key=lambda b: abs(b.get("netYuan") or 0),
        reverse=True,
    )[:8]
    summary = (
        f"资金日 {data.get('date')} · {interpretation.get('label') or '未判定'}；"
        f"净流入前部 {('、'.join(inflow) or '无')}；净流出前部 {('、'.join(outflow) or '无')}"
    )
    payload = {
        "date": data.get("date"),
        "period": data.get("period"),
        "interpretation": {
            "state": interpretation.get("state"),
            "label": interpretation.get("label"),
            "basis": interpretation.get("basis"),
            "inflowSectors": inflow,
            "outflowSectors": outflow,
            "limitation": interpretation.get("limitation"),
        },
        "info": (graph or {}).get("info"),
        "breadth_top": top_breadth,
        "gaps": gaps,
    }
    return {"summary": summary, "data": payload, "gaps": gaps}


def _regime_pack(root):
    gaps = []
    try:
        from app.services import regime_builder
    except Exception as exc:  # noqa: BLE001
        return {"summary": "市场环境模块不可用", "data": {"gaps": [str(exc)[:200]]}, "gaps": [str(exc)[:200]]}
    df = regime_builder.load_regime_history(Path(root))
    if df.is_empty():
        gaps.append("尚无市场环境历史")
        return {"summary": "尚无市场环境历史", "data": {"gaps": gaps}, "gaps": gaps}
    row = df.sort("date", descending=True).head(1).to_dicts()[0]
    label = regime_builder.STATE_LABELS.get(row.get("state"), row.get("state"))
    keep = {
        k: row.get(k)
        for k in (
            "date", "state", "score", "emotion_score", "phase", "max_consecutive",
            "first_board", "ge2_count", "promo_rate", "seal_rate", "up_pct", "down_pct",
        )
        if k in row
    }
    if hasattr(keep.get("date"), "isoformat"):
        keep["date"] = keep["date"].isoformat()
    summary = f"环境日 {keep.get('date')} · 状态 {label or '未知'}"
    return {"summary": summary, "data": {"row": keep, "label": label, "gaps": gaps}, "gaps": gaps}


def _indices_pack(day):
    gaps = []
    try:
        rows = index_closes.read_index_closes(MAIN_INDICES, as_of=day)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"指数收盘读取失败：{type(exc).__name__}")
        return {"summary": "指数收盘不可用", "data": {"gaps": gaps}, "gaps": gaps}
    if not rows:
        gaps.append("指定日期尚无指数收盘")
    summary = "；".join(
        f"{r['symbol']} {None if r.get('change_pct') is None else round(r['change_pct'], 2)}%"
        for r in rows[:6]
    ) or "无指数点位"
    return {"summary": summary, "data": {"as_of": str(day), "rows": rows, "gaps": gaps}, "gaps": gaps}


def _overview_pack(root, day):
    gaps = []
    try:
        from app.market_data.repository import DataStore, KlineRepository
        from app.services.market_overview_builder import build_market_overview
        repo = KlineRepository(DataStore(Path(root)))
        raw = build_market_overview(repo=repo, quote_service=None, depth_service=None, as_of=day)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"市场总览不可用：{type(exc).__name__}")
        return {"summary": "市场总览不可用", "data": {"gaps": gaps}, "gaps": gaps}
    breadth = raw.get("breadth") or {}
    emotion = raw.get("emotion") or {}
    limit = raw.get("limit") or {}
    summary = (
        f"总览日 {raw.get('as_of')} · 上涨 {breadth.get('up')} / 下跌 {breadth.get('down')} · "
        f"情绪 {emotion.get('label')} · 涨停 {limit.get('limit_up')}"
    )
    payload = {
        "as_of": raw.get("as_of"),
        "breadth": breadth,
        "amount": raw.get("amount"),
        "limit": limit,
        "emotion": emotion,
        "trend": raw.get("trend"),
        "industry_rank": {
            "leading": ((raw.get("industry_rank") or {}).get("leading") or [])[:5],
            "lagging": ((raw.get("industry_rank") or {}).get("lagging") or [])[:5],
        },
        "concept_rank": {
            "leading": ((raw.get("concept_rank") or {}).get("leading") or [])[:5],
            "lagging": ((raw.get("concept_rank") or {}).get("lagging") or [])[:5],
        },
        "gaps": gaps,
    }
    return {"summary": summary, "data": payload, "gaps": gaps}


def _abnormal_pack(root):
    gaps = []
    try:
        from app.market_data.repository import DataStore, KlineRepository
        from app.services.abnormal_moves import build_overview
        repo = KlineRepository(DataStore(Path(root)))
        raw = build_overview(repo, None, min_closeness=0.7, limit=20)
    except Exception as exc:  # noqa: BLE001
        gaps.append(f"异动总览不可用：{type(exc).__name__}")
        return {"summary": "异动总览不可用", "data": {"gaps": gaps}, "gaps": gaps}
    counts = raw.get("counts") or {}
    rows = (raw.get("rows") or [])[:10]
    summary = (
        f"异动观察 {counts} · 前列 "
        + "、".join(f"{r.get('name') or r.get('symbol')}" for r in rows[:5])
    )
    slim = [{
        "symbol": r.get("symbol"), "name": r.get("name"), "status": r.get("status"),
        "max_closeness": r.get("max_closeness"), "rt_pct": r.get("rt_pct"),
    } for r in rows]
    return {
        "summary": summary,
        "data": {"cache_date": raw.get("cache_date"), "counts": counts, "rows": slim, "gaps": gaps},
        "gaps": gaps,
    }


TOPIC_BUILDERS = {
    "fund_flow": lambda root, day: ("market:fund_flow", "板块资金流向", _sector_pack(day)),
    "sector": lambda root, day: ("market:sector", "板块/行业结构", _sector_pack(day)),
    "regime": lambda root, day: ("market:regime", "市场环境", _regime_pack(root)),
    "indices": lambda root, day: ("market:indices", "主要指数收盘", _indices_pack(day)),
    "abnormal": lambda root, day: ("market:abnormal", "异动边缘观察", _abnormal_pack(root)),
}


def collect_evidence(root, day, topics, allow_intraday=False):
    ordered = list(dict.fromkeys(topics or ["fund_flow", "regime", "indices"]))
    # Broad market questions also get overview breadth once.
    if any(t in ordered for t in ("regime", "sector", "fund_flow")) and "overview" not in ordered:
        ordered.append("overview")
    evidence = []
    all_gaps = []
    for topic in ordered:
        topic_day = _sector_day(day) if allow_intraday and topic in ("fund_flow", "sector") else day
        if topic == "overview":
            eid, source, pack = "market:overview", "市场涨跌与情绪总览", _overview_pack(root, day)
        else:
            builder = TOPIC_BUILDERS.get(topic)
            if not builder:
                continue
            eid, source, pack = builder(root, topic_day)
        all_gaps.extend(pack.get("gaps") or [])
        evidence.append(clean({
            "id": eid,
            "kind": topic if topic != "overview" else "overview",
            "source": source,
            "as_of": str(topic_day),
            "summary": pack["summary"],
            "data": pack["data"],
        }))
    # Cap total serialized size.
    blob = str(evidence)
    if len(blob) > 60000:
        for item in evidence:
            item["data"] = {"note": "证据过大已压缩", "summary_only": item.get("summary"), "gaps": (item.get("data") or {}).get("gaps")}
    return evidence, list(dict.fromkeys(all_gaps))


def prepare_market(root, payload, day, intent):
    topics = intent.get("topics") or ["fund_flow", "regime", "indices"]
    # 用户没有指定日期时，盘中资金/板块证据取当天最新快照；显式指定 as_of 时严格按指定日。
    evidence, gaps = collect_evidence(root, day, topics, allow_intraday=not payload.get("as_of"))
    if not evidence:
        raise ValueError("未能冻结任何市场证据；请稍后重试或改问个股/筛选问题")
    payload["mode"] = "market"
    payload["market_topics"] = topics
    payload["items"] = []
    payload["market_evidence"] = evidence
    payload["market_gaps"] = gaps
    payload["evidence_hash"] = digest(evidence)
    payload["frozen_at"] = datetime.now(market.CN).isoformat()
    payload["time_note"] = (
        "市场简报使用本次冻结的本地资金/环境/指数/异动证据；"
        "不接外网新闻，不扩成全市场逐股六维分析。"
    )
    return payload
