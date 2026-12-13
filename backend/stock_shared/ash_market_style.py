"""China A-share style observations for Python selection/research.

Aligned with Java ash-market-style-v1 (2026-11-15 remote verification):
week calendar is descriptive; small-after-run / tech rebound / lagged refuge
are observe-only and must not change scores or verified execution rules.
"""

from __future__ import annotations

import os
from typing import Any

VERSION = "ash-market-style-v1"
ENABLED = os.environ.get("ASH_MARKET_STYLE_ENABLED", "true").lower() not in {
    "0",
    "false",
    "no",
    "off",
}

RULES = (
    "当前特色观察口径（2026-11-15 远程库核验）："
    "1) 小盘≤150亿且近10日约10–40%涨幅后，测试段续涨≥10%比例高于基准，但训练段偏弱，故标涨后核对、不默认追高也不默认必震；"
    "2) 科技代理落后后再净流入，在2026测试段次日等权未优于单纯落后组，仅作实时机会观察；"
    "3) 周内红约2.6日、红2–3约占61–76%，作周历窗口说明；"
    "4) 白酒/地产滞后流入未见稳定优势；基建滞后流入仅测试段次日略强，整体作轮动避险观察。"
    "不改趋势分、候选排序或买入准入，可关闭回退。"
)

TECH = {
    "半导体",
    "软件开发",
    "计算机设备",
    "计算机应用",
    "通信设备",
    "消费电子",
    "电子元件",
    "元件",
    "互联网服务",
    "电子信息",
    "通信",
    "芯片",
    "人工智能",
}
LIQUOR = {"白酒", "酿酒行业", "白酒制造", "酿酒"}
PROPERTY = {"房地产", "房地产开发", "房产"}
INFRA = {
    "建筑装饰",
    "建筑工程",
    "基建工程",
    "水泥",
    "钢铁",
    "建材",
    "装修装饰",
    "园林工程",
    "基础建设",
}

SCREEN_RULES = {
    "ash_small_after_run": (
        "小盘涨后核对",
        "估算流通市值≤150亿且近10日涨幅约10–40%；涨后核对，不默认追高也不默认必震。",
    ),
    "ash_tech_rebound": (
        "科技回补观察",
        "科技代理行业近5日明显落后后出现主力净流入；实时机会观察，测试段未晋级。",
    ),
    "ash_lagged_refuge": (
        "滞后轮动避险观察",
        "白酒/地产/基建代理近10日落后且当日净流入为正；轮动观察，不因标签加分。",
    ),
}


def enabled() -> bool:
    return ENABLED


def bucket(industry: str | None) -> str:
    if not industry:
        return "OTHER"
    if industry in LIQUOR or "白酒" in industry or "酿酒" in industry:
        return "LIQUOR"
    if industry in PROPERTY or "房地产" in industry or "地产" in industry:
        return "PROPERTY"
    if (
        industry in INFRA
        or "基建" in industry
        or "建筑" in industry
        or "水泥" in industry
        or "钢铁" in industry
    ):
        return "INFRA"
    if (
        industry in TECH
        or "半导体" in industry
        or "软件" in industry
        or "计算机" in industry
        or "通信" in industry
        or "电子" in industry
        or "芯片" in industry
    ):
        return "TECH"
    return "OTHER"


def observe(
    *,
    industry: str | None = None,
    float_yi: float | None = None,
    prior5_pct: float | None = None,
    prior10_pct: float | None = None,
    net_inflow_positive: bool | None = None,
    week_trading_days: int | None = None,
    week_red_days: int | None = None,
    week_green_days: int | None = None,
) -> dict[str, Any]:
    industry_bucket = bucket(industry)
    themes: list[str] = []
    notes: list[str] = []
    small = None if float_yi is None else float_yi <= 150

    if small and prior10_pct is not None and 10 <= prior10_pct <= 40:
        themes.append("SMALL_AFTER_RUN")
        notes.append(
            f"小盘估算约{float_yi:.2f}亿，近10日约{prior10_pct:.1f}%，进入涨后震荡观察，不默认继续追高"
        )
    elif small:
        themes.append("SMALL_FLOAT")
        notes.append(f"小盘观察：估算流通市值约{float_yi:.2f}亿元（≤150亿界线）")

    if industry_bucket == "TECH" and prior5_pct is not None and prior5_pct < -5:
        if net_inflow_positive:
            themes.append("TECH_REBOUND")
            notes.append(
                f"科技代理行业近5日约{prior5_pct:.1f}%落后后出现主力净流入，标为实时回补机会观察（2026测试段未优于落后组，不晋级）"
            )
        else:
            themes.append("TECH_LAGGING")
            notes.append(f"科技代理行业近5日约{prior5_pct:.1f}%落后，尚无净流入确认，保持观望")

    if industry_bucket in {"LIQUOR", "PROPERTY", "INFRA"}:
        if prior10_pct is not None and prior10_pct < 0 and net_inflow_positive:
            themes.append("LAGGED_REFUGE")
            notes.append(
                f"滞后轮动代理（{industry_bucket}）近10日约{prior10_pct:.1f}%且当日净流入为正，标为避险轮动观察（白酒/地产未稳；基建仅测试段略强，不晋级）"
            )
        else:
            themes.append("LAGGED_SECTOR")
            notes.append("行业落入白酒/地产/基建代理组，仅作轮动背景，不因标签加分")

    if week_trading_days and week_trading_days > 0:
        themes.append("WEEK_CALENDAR")
        red = week_red_days or 0
        green = week_green_days or 0
        remain = max(0, 3 - red)
        notes.append(
            f"本周已交易{week_trading_days}日、红{red}、绿{green}；描述性周历常见红2–3日，剩余红日窗口约≤{remain}（不改分）"
        )

    if not themes:
        notes.append("未命中小盘涨后、科技回补或滞后避险主题；仅保留通用说明")
    notes.append("本层不改趋势分、候选排序与买入准入；" + RULES)

    if "TECH_REBOUND" in themes or "LAGGED_REFUGE" in themes:
        status = "OPPORTUNITY_WATCH"
    elif "SMALL_AFTER_RUN" in themes:
        status = "OSCILLATION_WATCH"
    elif themes:
        status = "CONTEXT"
    else:
        status = "IDLE"

    return {
        "version": VERSION,
        "status": status,
        "industryBucket": industry_bucket,
        "smallFloat": small,
        "estimatedFloatYi": None if float_yi is None else round(float_yi, 4),
        "prior5Pct": None if prior5_pct is None else round(prior5_pct, 4),
        "prior10Pct": None if prior10_pct is None else round(prior10_pct, 4),
        "netInflowPositive": net_inflow_positive,
        "themes": themes,
        "notes": notes,
        "policy": RULES,
        "scoreNeutral": True,
    }


def note(evidence: dict[str, Any] | None) -> str:
    if not evidence:
        return ""
    status = evidence.get("status") or ""
    head = {
        "OPPORTUNITY_WATCH": "A股特色：出现实时机会观察标签",
        "OSCILLATION_WATCH": "A股特色：小盘涨后震荡观察",
        "CONTEXT": "A股特色：行情背景已标注",
    }.get(status, "A股特色：未触发专项主题")
    return head + "；" + "；".join(evidence.get("notes") or [])


def week_calendar(index_changes: list[float]) -> dict[str, int]:
    """index_changes: this natural week's closes up to as-of, chronological."""
    red = sum(1 for x in index_changes if x is not None and x > 0)
    green = sum(1 for x in index_changes if x is not None and x < 0)
    return {
        "weekTradingDays": len(index_changes),
        "weekRedDays": red,
        "weekGreenDays": green,
    }
