"""Read-only, chronological diagnostic of the published research rules (not a portfolio simulation).

Excess returns are net of trading costs using the backtest engine's MatcherConfig,
so the numbers are comparable with backtest results. The default A-share profile
is commission 3 bps per side, stamp tax 5 bps on sells only and 5 bps slippage
per side. Gross figures are retained alongside net ones for auditability.
"""

import hashlib
import json
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from app.backtest.engine import MatcherConfig

from . import research_engine as e, storage
from .validation_math import round_trip_net_return

# One shared definition keeps research diagnostics and backtests from silently
# drifting to different cost assumptions.
RESEARCH_COST = MatcherConfig(
    commission_pct=0.0003,
    stamp_tax_pct=0.0005,
    slippage_bps=5.0,
)


def diagnostic(root: Path, cutoff: date, cost: MatcherConfig | None = None):
    cost = cost or RESEARCH_COST
    files = e.partitions(root, cutoff)
    days = [date.fromisoformat(p.parent.name[5:]) for p in files]
    if len(days) < 150:
        raise ValueError("至少需要 150 个市场收盘日")
    pool = e.listings(root).filter(pl.col("symbol").str.slice(0, 6).cast(pl.Int32) % 11 == 1)
    # Fixed deterministic sample of currently listed stocks; historical constituents may differ.
    from app.parquet import scan_enriched_parquet

    bars = (
        scan_enriched_parquet([str(p) for p in files], hive_partitioning=False)
        .filter(pl.col("symbol").is_in(pool["symbol"].to_list()))
        .select("symbol", "date", "open", "high", "low", "close", "raw_close", "volume", "amount")
        .collect()
    )
    history = e.features(bars, days).with_columns(pl.col("symbol").str.slice(0, 6).alias("code"))
    # Read each sampled security's close history in a bounded date range.
    with storage.connect() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        source = storage.frame(
            cur,
            """SELECT b.code,q.recorded_at::date AS date,q.price::float8 AS source_close,
            q.change_rate::float8 AS source_pct,q.net_inflow::float8/10000 AS flow_yi,
            CASE WHEN nullif(trim(q.price_version),'') IS NOT NULL AND q.volume>0 AND q.turnover>0
              AND q.turnover_rate BETWEEN 0.10 AND 100 AND q.low_price>0 AND q.price BETWEEN q.low_price AND q.high_price
              AND q.turnover*10000 BETWEEN (q.low_price-0.02)*q.volume AND (q.high_price+0.02)*q.volume
              THEN (q.price*q.volume/(q.turnover_rate*1000000))::float8 END AS float_yi
            FROM public.stock_basic b JOIN public.stock_quote q ON q.stock_id=b.id
            WHERE b.code=ANY(%s) AND q.recorded_at BETWEEN %s::date AND %s::date+time '15:00'
              AND q.price_basis='RAW' AND q.recorded_at::time=time '15:00'""",
            (pool["symbol"].str.slice(0, 6).to_list(), days[0], days[-1]),
        )
    joined = history.join(source, on=["date", "code"], how="left").sort("symbol", "date")
    frame = e.apply_daily_evidence(joined)
    c = pl.col
    quality = (~c("basis_conflict")) & c("source_pct").is_not_null()
    frame = frame.with_columns(
        pl.all_horizontal(
            [quality.shift(-i).over("symbol").fill_null(False) for i in range(6)]
        ).alias("checked"),
        (c("close").shift(-5).over("symbol") / c("close") - 1).alias("ret"),
        c("session").shift(-5).over("symbol").alias("exit_session"),
        pl.any_horizontal(*e.TECH).alias("technical_any"),
    )
    start = 59
    cuts = [
        start,
        start + (len(days) - start) // 2,
        start + 3 * (len(days) - start) // 4,
        len(days),
    ]
    scope = frame.filter(
        c("unlocked")
        & (c("exit_session") == c("session") + 5)
        & c("checked")
        & c("ret").is_finite()
    )
    digest = hashlib.sha256(
        frame.select("symbol", "date", "raw_close", "amount", "source_pct", "float_yi", "flow_yi")
        .hash_rows(seed=904)
        .to_numpy()
        .tobytes()
    ).hexdigest()
    result = {
        "version": e.VERSION,
        "sampleUniverse": pool.height,
        "dataDigest": digest,
        "costModel": {
            "source": "app.backtest.engine.MatcherConfig",
            "commissionPct": cost.commission_pct,
            "stampTaxPct": cost.stamp_tax_pct,
            "slippageBps": cost.slippage_bps,
            "buyCostPct": round(cost.buy_cost_pct(), 8),
            "sellCostPct": round(cost.sell_cost_pct(), 8),
        },
        "folds": {},
    }
    buy, sell = cost.buy_cost_pct(), cost.sell_cost_pct()
    for name, lo, hi in zip(("development", "validation", "holdout"), cuts, cuts[1:]):
        part = scope.filter((c("session") >= lo) & (c("exit_session") < hi))
        groups = {}
        for key in ("baseline", "technical_any", *e.RULES):
            sel = part if key == "baseline" else part.filter(c(key))
            daily = (
                sel.group_by("date")
                .agg(
                    c("ret").mean().alias("r"),
                    (c("ret") > 0).mean().alias("win"),
                    (c("ret") >= 0.1).mean().alias("up10"),
                    (c("ret") <= -0.1).mean().alias("down10"),
                )
                .sort("date")
            )
            if daily.is_empty():
                groups[key] = {"observations": 0, "days": 0}
                continue
            base = part.group_by("date").agg(c("ret").mean().alias("b"))
            d = daily.join(base, on="date").sort("date")
            gross_r = d["r"].to_numpy()
            gross_b = d["b"].to_numpy()
            gross_excess = gross_r - gross_b
            net_r = np.array([round_trip_net_return(v, buy, sell) for v in gross_r])
            net_b = np.array([round_trip_net_return(v, buy, sell) for v in gross_b])
            excess = net_r - net_b
            # Paired five-session blocks address overlapping five-session return labels.
            rng = np.random.default_rng(904)
            ci = None
            if len(excess) >= 10:
                starts = rng.integers(0, len(excess), size=(1000, (len(excess) + 4) // 5))
                sample = excess[(starts[:, :, None] + np.arange(5)) % len(excess)].reshape(
                    1000, -1
                )[:, : len(excess)]
                ci = [
                    round(float(x) * 100, 3)
                    for x in np.quantile(sample.mean(axis=1), [0.025, 0.975])
                ]
            groups[key] = {
                "observations": sel.height,
                "days": d.height,
                **{k: round(float(d[k].mean()) * 100, 3) for k in ("r", "win", "up10", "down10")},
                "rNetPp": round(float(net_r.mean()) * 100, 3),
                "winNet": round(float((net_r > 0).mean()) * 100, 3),
                "grossExcessPp": round(float(gross_excess.mean()) * 100, 3),
                "excessPp": round(float(excess.mean()) * 100, 3),
                "block95Pp": ci,
            }
        result["folds"][name] = {"start": str(days[lo]), "end": str(days[hi - 1]), "rules": groups}
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 11, 5))
    parser.add_argument("--commission-bps", type=float, default=3.0)
    parser.add_argument("--stamp-tax-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    args = parser.parse_args()
    cost = MatcherConfig(
        commission_pct=args.commission_bps / 10_000.0,
        stamp_tax_pct=args.stamp_tax_bps / 10_000.0,
        slippage_bps=args.slippage_bps,
    )
    print(json.dumps(diagnostic(storage.ROOT, args.as_of, cost), ensure_ascii=False))
