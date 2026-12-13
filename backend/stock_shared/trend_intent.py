"""Resolve screening / stock / market intents without charging a model."""
import re

DIGITS = dict(zip("零一二三四五六七八九", range(10))) | {"两": 2}

CLARIFY = (
    "请说明研究范围：可问资金去向、板块轮动、市场环境、指数表现或异动；"
    "也可填写股票代码/完整名称、选择持有/自选，或直接说“筛选十只股票”。"
)

TOPIC_PATTERNS = [
    ("fund_flow", r"资金|流入|流出|净流入|净流出|跑哪|去哪|主力|北向|南向|吸金|出逃"),
    ("sector", r"板块|行业|概念|轮动|主线|赛道|风格|防御|成长|周期"),
    ("regime", r"市场环境|风险偏好|大盘情绪|情绪周期|涨跌家数|市场怎么|大盘怎么|行情怎么|市场强弱"),
    ("indices", r"指数|上证|深证|沪深300|中证500|中证1000|创业板指|科创50|上证50|沪指|深成指"),
    ("abnormal", r"异动|涨停|跌停|连板|炸板|封板|打板|龙虎"),
]


def count(text):
    if text.isdecimal():
        return int(text)
    if text in DIGITS:
        return DIGITS[text]
    if text == "十":
        return 10
    # Larger values are recognised only to give an explicit bound error.
    if "十" in text and len(text) <= 3:
        left, right = text.split("十")
        return DIGITS.get(left, 1) * 10 + DIGITS.get(right, 0)
    return 100


def detect_topics(message):
    return [name for name, pattern in TOPIC_PATTERNS if re.search(pattern, message)]


def _base(scope, limit, strategy, mode, topics=None):
    return {
        "screen": mode == "screen",
        "mode": mode,
        "scope": scope,
        "limit": limit,
        "strategy": strategy,
        "topics": topics or [],
    }


def plan(payload, catalog):
    message = payload["message"]
    scope = payload.get("scope", "explicit")
    limit = payload.get("limit", 3)
    strategy = payload.get("strategy", "")
    explicit = payload.get("symbols") or re.findall(r"(?<!\d)\d{6}(?:\.(?:SH|SZ|BJ))?(?!\d)", message.upper())
    named = any(r.get("listed") and r.get("name") and r["name"] in message for r in catalog)
    if explicit or named or payload.get("parent_id"):
        return _base(scope, limit, strategy, "stock")
    if scope == "explicit":
        if re.search("持仓|持有", message):
            scope = "holding"
        elif "自选" in message:
            scope = "watchlisted"
    inferred = bool(re.search(
        r"筛选|选股|选出|挑选|推荐.{0,20}(?:股|标的)|找(?:出|到|几|[一二两三四五六七八九十\d]).{0,20}(?:股|标的)|(?:给我|帮我找).{0,20}(?:股票|个股|买入股|标的)",
        message,
    ))
    screen = scope == "screen" or inferred
    if screen and re.search(r"不要|排除|不分析|除了|(?:不|别)(?:要)?(?:筛选|选股|推荐)", message):
        raise ValueError("本轮筛选暂不自动解释排除条件，请明确股票代码或使用研究选项设置范围")
    if screen:
        amounts = re.findall(r"([\d零一二两三四五六七八九十百]+)\s*(?:只|个|支|家)", message)
        amounts += re.findall(r"(?:前|TOP\s*)([\d零一二两三四五六七八九十百]+)(?![\d零一二两三四五六七八九十百日天年])", message, re.I)
        counts = {count(value) for value in amounts}
        if len(counts) > 1:
            raise ValueError("问题中有多个候选数量，请明确本次要筛选几只股票")
        limit = counts.pop() if counts else payload.get("limit", 3)
        if not 1 <= limit <= 10:
            raise ValueError("每轮支持筛选 1–10 只候选，请调整数量；不会静默截断")
        strategy = payload.get("strategy", "")
        if not strategy:
            for pattern, key in [
                ("小盘.*(?:资金|流入)", "small_float_strong_flow"),
                ("小盘.*(?:涨后|震荡)|涨后震荡", "ash_small_after_run"),
                ("小盘|小市值", "small_float"),
                ("科技.*(?:回补|回流|机会)|科技股", "ash_tech_rebound"),
                ("白酒|地产|基建|滞后.*(?:轮动|避险)|避险轮动", "ash_lagged_refuge"),
                ("多头排列|均线多头", "bullish_alignment"),
                ("放量.*(?:创新高|突破)", "trend_breakout"),
                ("放量.*上穿", "volume_price_surge"),
            ]:
                if re.search(pattern, message):
                    strategy = key
                    break
        return _base("screen" if scope == "explicit" else scope, limit, strategy, "screen")
    if scope in ("holding", "watchlisted"):
        return _base(scope, limit, strategy, "stock")
    topics = detect_topics(message)
    if topics:
        return _base(scope, limit, strategy, "market", topics)
    return _base(scope, limit, strategy, "clarify")
