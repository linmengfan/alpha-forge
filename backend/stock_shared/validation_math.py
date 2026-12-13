"""Pure validation math for research diagnostics. No I/O and no database access.

The caller must supply forward returns that are already aligned: the row dated T
carries the return realised from T to T+N. This module never shifts rows, so it
cannot introduce look-ahead by itself. Cross-sections smaller than the configured
minimum are skipped rather than silently scored.
"""

from __future__ import annotations

import numpy as np
import polars as pl


def round_trip_net_return(gross: float, buy_cost: float, sell_cost: float) -> float:
    """Convert a gross holding return to net after two-legged proportional costs.

    Costs are decimal fractions, for example 0.0007 for 7 bps. The multiplicative
    form is used instead of ``gross - buy_cost - sell_cost`` so the result stays
    correct for large moves and for negative gross returns.
    """
    return (1.0 + gross) * (1.0 - buy_cost) * (1.0 - sell_cost) - 1.0


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 2 or len(y) < 2 or len(x) != len(y):
        return None
    frame = pl.DataFrame({"x": x.tolist(), "y": y.tolist()}).with_columns(
        pl.col("x").rank(method="average").alias("rx"),
        pl.col("y").rank(method="average").alias("ry"),
    )
    value = frame.select(pl.corr("rx", "ry")).item()
    return float(value) if value is not None and np.isfinite(value) else None


def rank_ic(
    frame: pl.DataFrame,
    factor: str = "factor",
    ret: str = "forward_return",
    date: str = "date",
    min_cross_section: int = 5,
) -> pl.DataFrame:
    """Daily cross-sectional Spearman IC. Returns columns ``date`` and ``ic``."""
    rows: list[tuple[object, float]] = []
    for (day,), group in frame.group_by(date):
        clean = group.filter(pl.col(factor).is_finite() & pl.col(ret).is_finite())
        if clean.height < min_cross_section:
            continue
        value = _spearman(clean[factor].to_numpy(), clean[ret].to_numpy())
        if value is not None:
            rows.append((day, value))
    return pl.DataFrame(rows, schema=[date, "ic"], orient="row")


def ic_summary(ics: pl.DataFrame, date: str = "date") -> dict | None:
    """Mean IC, standard deviation, IR and directional hit rate."""
    values = ics["ic"].to_numpy() if ics.height else np.array([], dtype=float)
    if values.size == 0:
        return None
    mean = float(values.mean())
    std = float(values.std(ddof=1)) if values.size > 1 else 0.0
    return {
        "days": int(values.size),
        "icMean": round(mean, 6),
        "icStd": round(std, 6),
        "ir": round(mean / std, 6) if std > 0 else None,
        "positiveRate": round(float((values > 0).mean()), 6),
    }


def layered_returns(
    frame: pl.DataFrame,
    factor: str = "factor",
    ret: str = "forward_return",
    date: str = "date",
    layers: int = 5,
    min_cross_section: int = 10,
) -> dict | None:
    """Equal-weight mean forward return per factor quintile, averaged over days."""
    if layers < 2:
        raise ValueError("layers must be at least 2")
    per_day: list[np.ndarray] = []
    for (_day,), group in frame.group_by(date):
        clean = group.filter(pl.col(factor).is_finite() & pl.col(ret).is_finite())
        if clean.height < min_cross_section:
            continue
        ranked = clean.with_columns(
            (
                (pl.col(factor).rank(method="average") / pl.col(factor).count() * layers)
                .ceil()
                .clip(1, layers)
                - 1
            )
            .cast(pl.Int32)
            .alias("layer")
        )
        means = ranked.group_by("layer").agg(pl.col(ret).mean().alias("r")).sort("layer")
        if means.height != layers:
            continue
        per_day.append(means["r"].to_numpy())
    if not per_day:
        return None
    layer_means = np.vstack(per_day).mean(axis=0)
    diffs = np.diff(layer_means)
    return {
        "days": len(per_day),
        "layerMeans": [round(float(x), 6) for x in layer_means],
        "spread": round(float(layer_means[-1] - layer_means[0]), 6),
        "monotone": bool(np.all(diffs >= 0) or np.all(diffs <= 0)),
    }


def walk_forward_degradation(
    ics: pl.DataFrame, split: object, date: str = "date"
) -> dict | None:
    """Compare IC before and after a chronological split; never shuffles dates."""
    inside = ic_summary(ics.filter(pl.col(date) <= split), date)
    outside = ic_summary(ics.filter(pl.col(date) > split), date)
    if inside is None or outside is None or not inside["icMean"]:
        return None
    return {
        "inSample": inside,
        "outOfSample": outside,
        "degradation": round(
            abs(outside["icMean"] - inside["icMean"]) / abs(inside["icMean"]), 6
        ),
    }
