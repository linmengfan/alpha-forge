"""Point-in-time screens over the panel's closed A-share partitions."""

from datetime import date, datetime, timedelta
from functools import lru_cache
import json
from pathlib import Path

import polars as pl
from fastapi import HTTPException

from app.indicators.pipeline import compute_indicators
from app.parquet import scan_enriched_parquet
from . import ash_market_style, market, storage

VERSION = "ashare-python-v1"
TECH = ("bullish_alignment", "trend_breakout", "volume_price_surge")
RULES = {
    "bullish_alignment": ("均线多头", "5、10、20、60 日均线依次排列，20 日动量为正。"),
    "trend_breakout": (
        "放量创新高",
        "收盘高于 60 日均线并创或平 60 日收盘新高，成交量至少为此前 5 日均量的 2 倍。",
    ),
    "volume_price_surge": (
        "放量上穿均线",
        "当日收阳，上穿 20 日均线，成交量至少为此前 5 日均量的 2 倍。",
    ),
    "small_float": (
        "小盘观察",
        "原始收盘价和成交股数推算的流通市值不超过 150 亿元，量额单位和换手率均通过校验。",
    ),
    "small_float_strong_flow": (
        "小盘强势资金观察",
        "符合小盘观察，收盘日源涨幅超过 5%，主力净流入为正。",
    ),
    **ash_market_style.SCREEN_RULES,
}
ASH_OBSERVE = tuple(ash_market_style.SCREEN_RULES)
METRICS = [
    ("raw_close", "收盘价", "元"),
    ("momentum_pct", "20 日动量", "%"),
    ("vol_ratio_5d", "相对前五日量比", "倍"),
    ("amount_yi", "成交额", "亿元"),
    ("float_yi", "估算流通市值", "亿元"),
    ("flow_yi", "主力净流入", "亿元"),
]
SCOPE = "当前沪深京上市目录，排除 ST、退市标记和当日一字行情。历史查询沿用当前证券目录。"
LIMITATION = "规则用于观察。收益、成交可行性及公司行动口径尚未完成跨市场阶段验证。"


@lru_cache(maxsize=1)
def evaluation():
    return json.loads(
        Path(__file__).with_name("research_evaluation.json").read_text(encoding="utf-8")
    )


def approved(day):
    audit = evaluation()
    if audit["version"] != VERSION or day.isoformat() <= audit["folds"]["holdout"]["end"]:
        return []
    rules = []
    for key in RULES:
        folds = [
            audit["folds"][period]["rules"].get(key, {}) for period in ("validation", "holdout")
        ]
        supported = all(
            r.get("days", 0) >= 30 and r.get("block95Pp") and r["block95Pp"][0] > 0 for r in folds
        )
        if supported and key in audit.get("executionVerifiedRules", []):
            rules.append(key)
    return rules


def audit_note(key):
    audit = evaluation()
    metric = audit["folds"]["holdout"]["rules"].get(key or "technical_any")
    if not metric or "excessPp" not in metric:
        return LIMITATION
    model = audit.get("costModel")
    if model:
        gross = metric.get("grossExcessPp")
        gross_text = f"；毛超额 {gross:+.3f} 个百分点" if isinstance(gross, (int, float)) else ""
        return (
            f"历史留出段五日收盘收益（已按佣金 {model['commissionPct'] * 10000:.1f}bp/边、"
            f"卖出印花税 {model['stampTaxPct'] * 10000:.1f}bp、滑点 {model['slippageBps']:.1f}bp/边 扣费）"
            f"相对同日样本 {metric['excessPp']:+.3f} 个百分点{gross_text}。"
        )
    return (
        f"历史留出段五日收盘收益相对同日样本 {metric['excessPp']:+.3f} 个百分点，"
        "尚未计入交易成本（旧口径审计文件）。"
    )


def listings(root):
    listed = pl.read_parquet(root / market.CATALOG_PATH, columns=["symbol", "name"])
    master = pl.read_parquet(
        root / "instruments" / "instruments.parquet", columns=["symbol", "industry"]
    )
    return (
        listed.filter(pl.col("symbol").str.contains(market.SYMBOL_PATTERN))
        .join(master.unique("symbol"), on="symbol", how="left")
        .filter(~pl.col("name").str.to_uppercase().str.contains("ST|退"))
    )


def partitions(root, cutoff=None):
    now = datetime.now(market.CN)
    ceiling = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    if cutoff and cutoff > ceiling:
        raise HTTPException(422, "请选择已收盘的交易日期")
    files = sorted((root / "kline_daily_enriched").glob("date=*/part.parquet"))
    files = [p for p in files if p.parent.name[5:] <= (cutoff or ceiling).isoformat()]
    if not files or (cutoff and files[-1].parent.name[5:] != cutoff.isoformat()):
        raise HTTPException(404, "该日期没有已发布的收盘分区")
    return files


def close_fields(day):
    # Select only signal-day RAW observations. All amount/volume conversions are explicit.
    with storage.connect() as conn, conn.cursor() as cur:
        data = storage.frame(
            cur,
            """SELECT b.code, q.price::float8 AS source_close,
            q.turnover_rate::float8 AS rate, q.change_rate::float8 AS source_pct,
            q.net_inflow::float8 / 10000 AS flow_yi,
            CASE WHEN nullif(trim(q.price_version),'') IS NOT NULL AND q.volume>0
              AND q.turnover_rate BETWEEN 0.10 AND 100 AND q.turnover>0 AND q.low_price>0
              AND q.price BETWEEN q.low_price AND q.high_price
              AND q.turnover*10000 BETWEEN (q.low_price-0.02)*q.volume AND (q.high_price+0.02)*q.volume
              THEN (q.price*q.volume/(q.turnover_rate*1000000))::float8 END AS float_yi
            FROM public.stock_quote q JOIN public.stock_basic b ON b.id=q.stock_id
            WHERE q.recorded_at=%s::date+time '15:00' AND q.price_basis='RAW'""",
            (day,),
        )
    return data.cast({"code": pl.String, **{k: pl.Float64 for k in data.columns if k != "code"}})


def features(bars, days):
    """A trading gap or an invalid bar invalidates the affected lookback."""
    numbers = ["open", "high", "low", "close", "raw_close", "volume", "amount"]
    valid = pl.all_horizontal([pl.col(k).is_finite() & (pl.col(k) > 0) for k in numbers])
    bars = bars.filter(
        valid
        & (pl.col("low") <= pl.min_horizontal("open", "close"))
        & (pl.col("high") >= pl.max_horizontal("open", "close"))
    )
    if bars.is_empty():
        raise HTTPException(422, "缺少可核验的收盘行情")
    order = pl.DataFrame({"date": days, "session": list(range(len(days)))})
    bars = bars.join(order, on="date").sort("symbol", "date")
    frame = compute_indicators(
        bars,
        needed={"ma5", "ma10", "ma20", "ma60", "momentum_20d", "vol_ratio_5d", "high_60d"},
        assume_sorted=True,
    )
    c = pl.col

    def complete(length):
        return (c("session") - c("session").shift(length - 1).over("symbol")) == length - 1

    return frame.with_columns(
        pl.when(complete(60))
        .then(
            (c("ma5") > c("ma10"))
            & (c("ma10") > c("ma20"))
            & (c("ma20") > c("ma60"))
            & (c("momentum_20d") > 0)
        )
        .alias(TECH[0]),
        pl.when(complete(60))
        .then((c("close") > c("ma60")) & (c("close") >= c("high_60d")) & (c("vol_ratio_5d") >= 2))
        .alias(TECH[1]),
        pl.when(complete(21))
        .then(
            (c("close") > c("ma20"))
            & (c("close") > c("open"))
            & (c("close").shift(1).over("symbol") <= c("ma20").shift(1).over("symbol"))
            & (c("vol_ratio_5d") >= 2)
        )
        .alias(TECH[2]),
        pl.when(complete(21)).then(c("momentum_20d") * 100).alias("momentum_pct"),
        (c("amount") / 1e8).alias("amount_yi"),
        (c("high") > c("low")).alias("unlocked"),
        pl.when(complete(2))
        .then((c("raw_close") / c("raw_close").shift(1).over("symbol") - 1) * 100)
        .alias("raw_pct"),
        pl.when(complete(6))
        .then((c("raw_close") / c("raw_close").shift(5).over("symbol") - 1) * 100)
        .alias("prior5_pct"),
        pl.when(complete(11))
        .then((c("raw_close") / c("raw_close").shift(10).over("symbol") - 1) * 100)
        .alias("prior10_pct"),
        c("symbol").cum_count().over("symbol").alias("observations"),
    )


def load_bars(files, symbol=None):
    frame = scan_enriched_parquet([str(p) for p in files], hive_partitioning=False)
    if symbol:
        frame = frame.filter(pl.col("symbol") == symbol)
    return frame.select(
        "symbol", "date", "open", "high", "low", "close", "raw_close", "volume", "amount"
    ).collect()


def snapshot(root: Path, cutoff=None, symbol=None, industry=None):
    files = partitions(root, cutoff)[-61:]
    days = [date.fromisoformat(p.parent.name[5:]) for p in files]
    pool = listings(root)
    if symbol:
        pool = pool.filter(pl.col("symbol") == symbol)
        if pool.is_empty():
            raise HTTPException(404, "该股票不在当前 A 股研究目录")
    if industry:
        pool = pool.filter(pl.col("industry") == industry)
    bars = load_bars(files, symbol)
    frame = (
        features(bars, days).filter(pl.col("date") == days[-1]).join(pool, on="symbol", how="inner")
    )
    frame = frame.with_columns(pl.col("symbol").str.slice(0, 6).alias("code")).join(
        close_fields(days[-1]), on="code", how="left"
    )
    frame = apply_daily_evidence(frame)
    if symbol and frame.is_empty():
        raise HTTPException(404, "该股在所选收盘日缺少有效行情")
    return days[-1], frame, pool.height


def apply_daily_evidence(frame):
    same = (pl.col("source_close") - pl.col("raw_close")).abs() < 0.005
    frame = frame.with_columns(
        [
            pl.when(same & pl.col(k).is_finite()).then(pl.col(k)).alias(k)
            for k in ("float_yi", "flow_yi", "source_pct")
        ]
    )
    conflict = ((pl.col("raw_pct") - pl.col("source_pct")).abs() > 0.5) | (
        pl.col("source_close").is_not_null() & ~same
    )
    frame = frame.with_columns(conflict.fill_null(False).alias("basis_conflict"))
    frame = frame.with_columns(
        [pl.when(~pl.col("basis_conflict")).then(pl.col(k)).alias(k) for k in TECH]
    )
    small = pl.col("float_yi") <= 150
    frame = frame.with_columns(
        small.alias("small_float"),
        (
            small
            & pl.when(~pl.col("basis_conflict")).then(pl.col("source_pct") > 5)
            & (pl.col("flow_yi") > 0)
        ).alias("small_float_strong_flow"),
    )
    if not ash_market_style.enabled():
        return frame.with_columns(
            pl.lit(False).alias("ash_small_after_run"),
            pl.lit(False).alias("ash_tech_rebound"),
            pl.lit(False).alias("ash_lagged_refuge"),
        )
    if "industry" not in frame.columns:
        frame = frame.with_columns(pl.lit(None).cast(pl.String).alias("industry"))
    if "prior5_pct" not in frame.columns:
        frame = frame.with_columns(pl.lit(None).cast(pl.Float64).alias("prior5_pct"))
    if "prior10_pct" not in frame.columns:
        frame = frame.with_columns(pl.lit(None).cast(pl.Float64).alias("prior10_pct"))
    industry = pl.col("industry").fill_null("")
    tech = industry.is_in(list(ash_market_style.TECH)) | industry.str.contains(
        "半导体|软件|计算机|通信|电子|芯片"
    )
    lagged = industry.is_in(
        list(ash_market_style.LIQUOR | ash_market_style.PROPERTY | ash_market_style.INFRA)
    ) | industry.str.contains("白酒|酿酒|房地产|地产|基建|建筑|水泥|钢铁")
    return frame.with_columns(
        (
            small
            & pl.col("prior10_pct").is_between(10, 40, closed="both")
            & ~pl.col("basis_conflict")
        ).alias("ash_small_after_run"),
        (
            tech
            & (pl.col("prior5_pct") < -5)
            & (pl.col("flow_yi") > 0)
            & ~pl.col("basis_conflict")
        ).alias("ash_tech_rebound"),
        (
            lagged
            & (pl.col("prior10_pct") < 0)
            & (pl.col("flow_yi") > 0)
            & ~pl.col("basis_conflict")
        ).alias("ash_lagged_refuge"),
    )


def select(frame, strategy):
    if strategy and strategy != "verified" and strategy not in RULES:
        raise HTTPException(422, "未知研究规则")
    if strategy == "verified":
        keys = approved(frame["date"][0]) if frame.height else []
        rule = pl.any_horizontal(*keys) if keys else pl.lit(False)
    else:
        rule = pl.col(strategy) if strategy else pl.any_horizontal(*TECH)
    eligible = frame.filter(pl.col("unlocked"))
    ranked = eligible.filter(rule).sort(["amount", "symbol"], descending=[True, False])
    return ranked, eligible.filter(rule.is_null()).height


def report(row):
    warnings = [LIMITATION]
    if row["basis_conflict"]:
        warnings.append("原始价格变化与行情涨跌幅不一致，当日技术信号待核验。")
    if not row["unlocked"]:
        warnings.append("当日一字行情，已排除出观察名单。")
    if row["float_yi"] is None:
        warnings.append("换手率、价格版本或量额核验不足，小盘条件未知。")
    if row["flow_yi"] is None:
        warnings.append("当日主力资金未核验。")
    ash = None
    if ash_market_style.enabled():
        ash = ash_market_style.observe(
            industry=row.get("industry"),
            float_yi=row.get("float_yi"),
            prior5_pct=row.get("prior5_pct"),
            prior10_pct=row.get("prior10_pct"),
            net_inflow_positive=None if row.get("flow_yi") is None else row["flow_yi"] > 0,
        )
        warnings.append(ash_market_style.note(ash))
    return {
        "asOf": str(row["date"]),
        "version": VERSION,
        "observations": row["observations"],
        "warnings": warnings,
        "ashMarketStyle": ash,
        "strategies": [
            {"name": name, "rule": desc, "matched": row.get(k)} for k, (name, desc) in RULES.items()
        ],
        "metrics": [
            {
                "key": k,
                "name": name,
                "value": round(row[k], 4) if row[k] is not None else None,
                "unit": unit,
            }
            for k, name, unit in METRICS
        ]
        + [
            {
                "key": "prior5_pct",
                "name": "近5日涨幅",
                "value": round(row["prior5_pct"], 4) if row.get("prior5_pct") is not None else None,
                "unit": "%",
            },
            {
                "key": "prior10_pct",
                "name": "近10日涨幅",
                "value": round(row["prior10_pct"], 4) if row.get("prior10_pct") is not None else None,
                "unit": "%",
            },
        ],
    }
