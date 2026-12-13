"""Resolve explicit scope and freeze local observations; no automatic paid data fetches."""
from datetime import date, datetime, timedelta
import json
import re

import polars as pl
from fastapi import HTTPException

from . import market, storage, stock_list, research_engine, trading_calendar
from .trend_contract import assess_move_style, score
from .trend_store import digest
from .trend_intent import CLARIFY, plan


def resolve(message, scope, symbols, catalog):
    by_code = {r["symbol"][:6]: r for r in catalog if r["listed"]}
    explicit = symbols or re.findall(r"(?<!\d)\d{6}(?:\.(?:SH|SZ|BJ))?(?!\d)", message.upper())
    if re.search(r"不要|排除|不分析|除了", message) and not symbols:
        raise ValueError("问题含排除条件，请在股票代码栏明确填写最终分析范围")
    if not explicit:
        explicit = [r["symbol"] for r in catalog if r["listed"] and r["name"] and r["name"] in message]
    if explicit:
        rows = []
        for value in dict.fromkeys(explicit):
            row = by_code.get(value[:6])
            if not row or ("." in value and value != row["symbol"]):
                raise ValueError(f"无法定位当前 A 股：{value}")
            rows.append(row)
    else:
        if scope == "explicit":
            if "持有" in message or "持仓" in message:
                scope = "holding"
            elif "自选" in message:
                scope = "watchlisted"
            else:
                raise ValueError(CLARIFY)
        rows = sorted([r for r in catalog if r["listed"] and r.get(scope)], key=lambda r: r["symbol"])
    if not rows:
        raise ValueError("该范围暂无股票")
    if len(rows) > 10:
        raise ValueError(f"范围含 {len(rows)} 只股票；每轮最多 10 只，请明确代码缩小范围")
    return rows


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float):
        import math
        return value if math.isfinite(value) else None
    return value


def prepare(root, payload):
    with storage.connect() as conn:
        catalog = stock_list.catalog(conn)
        day = conn.execute("""SELECT max(data_date) FROM tickflow.ashare_sync_run WHERE mode='close'
            AND status IN ('succeeded','unchanged','partial') AND received>0""").fetchone()[0]
        base = market.service_url(conn)
    if not day:
        raise ValueError("尚无已核验的收盘数据")
    if payload.get("as_of"):
        chosen = date.fromisoformat(payload["as_of"])
        if chosen > day:
            raise ValueError(f"最近核验的收盘日期为 {day}")
        day = chosen
    intent = plan(payload, catalog)
    payload["intent"] = intent
    payload["mode"] = intent.get("mode") or ("screen" if intent.get("screen") else "stock")
    if intent.get("mode") == "clarify":
        raise ValueError(CLARIFY)
    if intent.get("mode") == "market":
        from .trend_market import prepare_market
        return prepare_market(root, payload, day, intent)
    if intent["screen"]:
        _, frame, size = research_engine.snapshot(root, cutoff=day)
        if intent["scope"] in ("holding", "watchlisted"):
            allowed = [r["symbol"] for r in catalog if r["listed"] and r.get(intent["scope"])]
            frame = frame.filter(pl.col("symbol").is_in(allowed))
        ranked, unknown = research_engine.select(frame, intent["strategy"])
        picks = ranked.head(intent["limit"])["symbol"].to_list()
        title = research_engine.RULES[intent["strategy"]][0] if intent["strategy"] else "均线多头 / 放量创新高 / 放量上穿，任一满足"
        strategy_snapshot = {"id": intent["strategy"] or "technical_any", "label": title,
                             "version": research_engine.VERSION,
                             "definition": {k: research_engine.RULES[k][1] for k in ([intent["strategy"]] if intent["strategy"] else research_engine.TECH)},
                             "combination": "指定规则" if intent["strategy"] else "任一规则成立",
                             "exclude": "一字涨跌停、所需指标缺失；只使用截止日及以前的已核验收盘分区",
                             "sort": "amount DESC, symbol ASC", "provenance": "研究冻结时记录"}
        strategy_snapshot["digest"] = digest(strategy_snapshot)
        payload["selection"] = {"scanned": size, "matched": ranked.height, "unknown": unknown,
                                "universe": frame.height, "scope": intent["scope"], "requested": intent["limit"],
                                "selected": len(picks), "rule": intent["strategy"] or "technical_any", "rule_label": title,
                                "strategy_snapshot": strategy_snapshot,
                                "sort": "成交额从高到低，同额按代码排序", "as_of": str(day),
                                "note": "筛选结果是待研究候选，不代表已确认买入；逐股解释依据与风险。"}
        if not picks:
            raise ValueError("筛选结果为空，不补足候选数量")
        targets = resolve("", "explicit", picks, catalog)
    else:
        targets = resolve(payload["message"], intent["scope"], payload["symbols"], catalog)
    files = research_engine.partitions(root, day)[-61:]
    all_bars = research_engine.load_bars(files).filter(pl.col("symbol").is_in([r["symbol"] for r in targets]))
    closes = research_engine.close_fields(day)
    flow_map = {r["code"]: r for r in closes.to_dicts()}
    next_day = None
    try:
        for offset in range(1, 31):
            future = day + timedelta(days=offset)
            if trading_calendar.calendar(base, future.year).get(future) is True:
                next_day = str(future)
                break
    except ValueError:
        pass
    frozen = []
    for target in targets:
        symbol = target["symbol"]
        bars = all_bars.filter(pl.col("symbol") == symbol).unique("date").sort("date").to_dicts()
        current = bool(bars and bars[-1]["date"] == day)
        source = flow_map.get(symbol[:6], {})
        consistent = current and source.get("source_close") is not None and abs(source["source_close"]-bars[-1]["raw_close"]) < .005
        flow = source.get("flow_yi") if consistent else None
        result = score(bars if current else [], flow)
        if not current:
            result["missing"].append("该股缺少指定收盘日行情，旧行情未用于趋势评分")
        evidence = [{"id": f"{symbol}:daily", "source": "stock 共享库核验后的本地收盘分区",
                     "as_of": str(day), "price_basis": "技术计算使用复权序列，raw_close 为原始收盘价",
                     "bars": bars, "flow_yi": flow, "industry": target.get("industry"), "holding": target["holding"]}]
        flows = None
        if current:
            try:
                from .trend_runtime import recent_flows
                flows = recent_flows(symbol)
            except Exception:  # noqa: BLE001
                flows = None
        evidence.append({"id": f"{symbol}:move-style", "as_of": str(day), "symbol": symbol,
                         **assess_move_style(bars if current else [], flows)})
        if payload["profile"] == "intraday":
            with storage.connect() as conn:
                row = conn.execute("""SELECT record FROM tickflow.extension_record WHERE symbol=%s
                    AND path LIKE 'ext_data/ashare_half_hour_quotes/timeseries/%%' ORDER BY path DESC LIMIT 1""", (symbol,)).fetchone()
            evidence.append({"id": f"{symbol}:intraday", "source": "半小时行情归档（未发起新采集）", "snapshot": row[0] if row else None,
                             "limitation": "归档不保证此刻实时；单次快照不能证明持续转强"})
            result = {"version": "alpha-intraday-observation-v1", "score": None, "direction": "盘中观察", "action": "无法建议", "missing": ["需核对快照时间，未生成收盘或次日评分"]}
        frozen.append(clean({"symbol": symbol, "name": target["name"], "as_of": str(day), "target_date": next_day,
                             "rule": result, "evidence": evidence, "status": "PENDING"}))
    payload["items"] = frozen
    payload["evidence_hash"] = digest(frozen)
    payload["frozen_at"] = datetime.now(market.CN).isoformat()
    payload["time_note"] = "研究使用本次冻结的数据版本；不证明是历史当时已知版本。目标日仅按行情截止日顺延，过期研究不视为事前预测。"
    return payload
