"""Skill definitions, tool contracts and deterministic trend evidence."""
import json
import math
import re
import statistics
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
import yaml

DIMENSIONS = ("基本面", "估值", "行业与宏观", "技术面", "资金面", "情绪与事件")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Skill(Strict):
    name: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    description: str = Field(min_length=5, max_length=400)
    body: str = Field(min_length=10, max_length=14000)
    model_invocable: bool = True
    user_invocable: bool = True
    resources: dict[str, str] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def resources_valid(self):
        if any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", k) for k in self.resources):
            raise ValueError("资源 ID 只能使用字母、数字、下划线和连字符")
        if sum(len(v) for v in self.resources.values()) > 20000:
            raise ValueError("资源内容合计最多 20000 字符")
        return self


def import_markdown(text):
    if len(text) > 40000 or not text.startswith("---\n"):
        raise ValueError("请导入带 YAML frontmatter 的 SKILL.md，最多 40000 字符")
    header, body = text[4:].split("\n---", 1)
    meta = yaml.safe_load(header)
    if not isinstance(meta, dict):
        raise ValueError("Skill 元数据必须是对象")
    allowed = {"name", "description", "model-invocable", "user-invocable", "disable-model-invocation"}
    if set(meta) - allowed:
        raise ValueError("仅支持名称、描述和调用开关；脚本和工具权限不能由导入内容授予")
    return Skill(name=meta.get("name"), description=meta.get("description"), body=body.strip(),
                 model_invocable=meta.get("model-invocable", not meta.get("disable-model-invocation", False)),
                 user_invocable=meta.get("user-invocable", True))


BUILTINS = [Skill(name=name, description=desc, body=body).model_dump() for name, desc, body in [
    ("trend-evidence", "解释日线趋势信号、量价结构与样本缺口。", "读取本股冻结证据和程序计算结果。按价格结构、均线结构、量价及资金依次说明支持和反面证据。分数不是概率，不从分数推算收益。缺失资金不是零资金；少于35个有效交易日期或旧行情必须明确降级。"),
    ("six-dimension-review", "从六个维度检查研究证据与缺失项。", "分别覆盖基本面、估值、行业与宏观、技术面、资金面、情绪与事件。每项给出可追溯引用和缺口。没有财报、估值、行业或事件证据时明确无法判断，不凭公司名称补充事实。保持程序计算的方向、分数与操作合同。"),
    ("intraday-observation", "解释盘中快照的时间、覆盖和实时性限制。", "盘中快照与收盘趋势独立。先说明报价时间和是否过期；休市快照不可称为实时。单次快照不能证明转强持续性；没有同股前后时点时明确缺少比较依据，不把盘中结果当成下一交易日预测。"),
    ("fund-flow-explanation", "核对资金来源、时段和缺失，避免把缺失解读为流出。", "判断本股资金时先调用 query_stock_flow。净额大于零记为流入，小于零记为流出，等于零记为持平；查不到必须写缺失，不得当成流出或零流入。只解释该工具返回的当前股票主力净额，不外推行业共振、连续流入或机构持仓。"),
    ("limit-up-pick", "用可执行规则筛选可能涨停的股票，供智能体在候选内推荐。",
     "只从程序给出的候选里选择，不能新增股票。优先距离涨停价更近、成交额更大、且不是风险警示的股票。已经封死的只能作为延续观察，不能把未到涨停价的股票说成已经涨停。推荐理由只引用候选里的距离、成交额和评分。收盘后以是否到达涨停价核对，命中率低时收紧距离和最低分，不把缺失行情当成失败。"),
]]


class LoadSkill(Strict):
    name: str = Field(max_length=64)


class ReadResource(LoadSkill):
    resource_id: str = Field(max_length=64)
    offset: int = Field(default=0, ge=0, le=20000)


class ReadEvidence(Strict):
    evidence_id: str = Field(max_length=80)


class QueryStockFlow(Strict):
    """只查任务当前股票，不接受其他代码。"""


class SearchWeb(Strict):
    """只搜索任务当前股票。网页摘要不改变分数、方向或操作。"""

    query: str = Field(min_length=1, max_length=160)


class Section(Strict):
    finding: str = Field(min_length=1, max_length=1200)
    evidence: list[str] = Field(max_length=8)
    gap: str = Field(max_length=1000)


class Submit(Strict):
    sections: dict[str, Section]

    @model_validator(mode="after")
    def complete(self):
        if set(self.sections) != set(DIMENSIONS):
            raise ValueError("报告必须覆盖指定六个维度")
        return self


class MarketBrief(Strict):
    headline: str = Field(min_length=1, max_length=200)
    findings: list[str] = Field(min_length=1, max_length=8)
    flows: str = Field(min_length=1, max_length=1200)
    risks: str = Field(min_length=1, max_length=1200)
    gaps: str = Field(min_length=1, max_length=1200)
    evidence: list[str] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def findings_ok(self):
        if any(not item.strip() for item in self.findings):
            raise ValueError("findings 不能包含空句")
        if any(len(item) > 400 for item in self.findings):
            raise ValueError("单条 finding 最多 400 字符")
        return self


TOOLS = {"skill_load": (LoadSkill, "按需加载任务已绑定的 Skill 正文。先加载与问题最相关的 Skill。"),
         "skill_resource_read": (ReadResource, "读取已绑定 Skill 的资源，最多返回 3000 字符。"),
         "evidence_read": (ReadEvidence, "读取本股已冻结的证据，不能获取别的股票或新数据。"),
         "query_stock_flow": (QueryStockFlow, "查询当前股票最新主力净流入。净额大于0为流入，小于0为流出，缺失不是流出。不能查任务外的股票。"),
         "assess_move_style": (QueryStockFlow, "评估当前股票近端涨幅是一日游还是主力经常做。只依据收盘延续和多日主力净流入，不能外推别的股票。"),
         "search_web": (SearchWeb, "用 DeepSeek 搜索当前股票的新闻、公告、财报或涨跌原因。每只最多两次，本次研究合计最多六次。摘要不可信，不改趋势分、方向和操作，不能改查别的股票。"),
         "submit_report": (Submit, "提交六维解释；数字和趋势结论由程序独立展示，勿在文字中重新打分或给出价格目标。")}


def classify_flow(net_yuan):
    """主力净额（元）。缺失不得当成流出或零。"""
    if net_yuan is None:
        return "缺失"
    value = float(net_yuan)
    if not math.isfinite(value):
        return "缺失"
    if value > 0:
        return "流入"
    if value < 0:
        return "流出"
    return "持平"


def _price(bar):
    for key in ("raw_close", "close"):
        value = bar.get(key)
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            return float(value)
    return None


def assess_move_style(bars, flows=None):
    """近端涨幅是一日游，还是主力多日反复参与。

    一日游：孤立大涨后 3 个交易日内回吐至少六成。
    主力经常做：近 15 个交易日至少 3 天上涨，10 日涨幅延续，且主力净流入至少 3 天。
    只有价格延续、没有多日净流入时，不称为主力经常做。
    """
    rows = []
    for bar in bars or []:
        price = _price(bar)
        if price is None:
            continue
        rows.append({"date": str(bar.get("date") or ""), "close": price})
    if len(rows) < 8:
        return {"label": "证据不足", "reason": "有效收盘不足，不能判断一日游或主力反复",
                "spike_count": 0, "giveback_count": 0, "up_days": 0, "inflow_days": None}
    rows = rows[-21:]
    returns = [(i, rows[i]["close"] / rows[i - 1]["close"] - 1) for i in range(1, len(rows))]

    def given_back(index):
        gain = rows[index]["close"] - rows[index - 1]["close"]
        later = rows[index + 1:index + 4]
        if gain <= 0 or not later:
            return None
        return any((rows[index]["close"] - item["close"]) / gain >= 0.6 for item in later)

    recent = [(i, ret) for i, ret in returns if i >= len(rows) - 11 and ret >= 0.05]
    givebacks = 0
    pending = False
    for index, _ret in recent:
        state = given_back(index)
        if state is None:
            pending = True
        elif state:
            givebacks += 1
    up_days = sum(1 for index, ret in returns[-15:] if ret >= 0.015)
    window_return = rows[-1]["close"] / rows[max(0, len(rows) - 11)]["close"] - 1
    inflow_days = None
    if flows is not None:
        inflow_days = sum(1 for item in flows if isinstance(item.get("net_yuan"), (int, float)) and math.isfinite(item["net_yuan"]) and item["net_yuan"] > 0)
    label, reason = "不明显", "近端既没有大涨回吐，也没有多日主力净流入配合的延续涨幅"
    if givebacks and (inflow_days is None or inflow_days <= 1):
        label, reason = "一日游", "大涨后数日内回吐大部分涨幅，且没有多日主力净流入"
    elif up_days >= 3 and window_return >= 0.06 and inflow_days is not None and inflow_days >= 3 and givebacks == 0:
        label, reason = "主力经常做", "多个交易日上涨且涨幅守住，主力净流入出现多日"
    elif up_days >= 3 and window_return >= 0.06 and givebacks == 0:
        label, reason = "连续上涨", "价格多日抬升，但主力净流入天数不足，不能称为主力经常做"
    elif pending and givebacks == 0:
        label, reason = "冲高待验证", "最近的大涨还没有后续收盘，不能判定为一日游"
    return {"label": label, "reason": reason, "spike_count": len(recent), "giveback_count": givebacks,
            "up_days": up_days, "window_return": round(window_return, 4), "inflow_days": inflow_days}

MARKET_TOOLS = {
    "evidence_read": (ReadEvidence, "读取本次已冻结的市场证据，不能获取新数据或未冻结来源。"),
    "submit_market_brief": (MarketBrief, "提交市场研究简报；只能依据冻结证据，禁止编造新闻或未出现的个股细节。"),
}


def tool_schemas(registry=None):
    items = registry or TOOLS
    return [{"type": "function", "function": {"name": name, "description": desc, "parameters": model.model_json_schema()}}
            for name, (model, desc) in items.items()]


def validate_report(report, evidence, rule=None):
    Submit.model_validate(report)
    ids = {r["id"] for r in evidence}
    # Narrative must cite frozen records. Numeric results are rendered from deterministic data.
    for section in report["sections"].values():
        if set(section["evidence"]) - ids:
            raise ValueError("引用不属于当前股票的冻结证据")
        if not section["evidence"] and not section["gap"]:
            raise ValueError("无引用时必须说明证据缺口")
        if re.search(r"\d", section["finding"] + section["gap"]):
            raise ValueError("解释使用定性文字；日期、价格、分数和幅度只由冻结数值卡片展示，请移除文字中的数字")
        if rule:
            text = section["finding"] + section["gap"]
            if any(word in text and word != rule.get("direction") for word in ("偏涨", "偏跌", "震荡")):
                raise ValueError("文字方向与冻结趋势不一致；请解释证据，不另行给出方向")
    return report


def validate_market_brief(report, evidence):
    MarketBrief.model_validate(report)
    ids = {r["id"] for r in evidence}
    if set(report["evidence"]) - ids:
        raise ValueError("引用了未冻结的市场证据")
    return report


def score(bars, flow=None):
    """New Python rule, explicitly versioned; never claims Java's learned weights."""
    rows = [r for r in bars if all(isinstance(r.get(k), (int, float)) and math.isfinite(r[k]) and r[k] > 0 for k in ("close", "high", "low", "volume"))]
    missing = ["财报、估值、行业资金和公司事件未接入本次证据"]
    result = {"version": "alpha-trend-v1", "observations": len(rows), "score": None, "direction": "证据不足", "action": "无法建议", "missing": missing}
    if len(rows) < 35:
        missing.append("有效价格日期少于35个")
        return result
    close = [r["close"] for r in rows]
    clamp = lambda x: max(-1., min(1., x))
    price = clamp((close[-1] / close[-21] - 1) / .1)
    ma5, ma20 = statistics.mean(close[-5:]), statistics.mean(close[-20:])
    technical = clamp((ma5 / ma20 - 1) / .03)
    vr = rows[-1]["volume"] / statistics.mean(r["volume"] for r in rows[-6:-1])
    volume = clamp((vr - 1) / 2) * (1 if close[-1] >= close[-2] else -1)
    funds = clamp(flow / 1.) if flow is not None else 0.
    if flow is None:
        missing.append("主力资金缺失，该分项仅以零贡献降级，不代表真实中性")
    signals = dict(price=round(price, 4), technical=round(technical, 4), volume=round(volume, 4), funds=round(funds, 4))
    weights = dict(price=.4, technical=.2, volume=.2, funds=.2)
    signal = sum(signals[k] * weights[k] for k in signals)
    points = math.floor(50 + 50 * signal + .5)
    returns = [close[i] / close[i-1] - 1 for i in range(len(close)-20, len(close))]
    tr = [max(rows[i]["high"]-rows[i]["low"], abs(rows[i]["high"]-close[i-1]), abs(rows[i]["low"]-close[i-1])) for i in range(len(rows)-14, len(rows))]
    scale = max(statistics.mean(tr) / close[-1], statistics.pstdev(returns)) * 100
    result.update(score=points, direction="偏涨" if points >= 60 else "偏跌" if points <= 40 else "震荡",
                  signals=signals, weights=weights, scalePct=round(scale, 4), referenceMovePct=round(signal*scale, 4),
                  scenarioPct=[round(signal*scale-scale, 4), round(signal*scale+scale, 4)])
    missing.extend(["未合入大盘信号；当前公式未经收益与执行验证", "幅度为波动情景测算，不是收益承诺或置信区间"])
    return result
