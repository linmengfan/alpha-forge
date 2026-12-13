"""Offline tests for the shared research validation math. No database needed."""

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from stock_shared import research_engine
from stock_shared.validation_math import (
    ic_summary,
    layered_returns,
    rank_ic,
    round_trip_net_return,
    walk_forward_degradation,
)


def _panel(coef: float, days: int = 12, n: int = 20, seed: int = 7) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    start = date(2026, 1, 1)
    rows = []
    for d in range(days):
        factor = rng.normal(size=n)
        ret = coef * factor + rng.normal(scale=0.15, size=n)
        for i in range(n):
            rows.append(
                {
                    "date": start + timedelta(days=d),
                    "symbol": f"{i:06d}",
                    "factor": float(factor[i]),
                    "forward_return": float(ret[i]),
                }
            )
    return pl.DataFrame(rows)


def test_round_trip_cost_is_multiplicative():
    buy, sell = 0.0007, 0.0012
    expected = (1 + 0.02) * (1 - buy) * (1 - sell) - 1
    assert round_trip_net_return(0.02, buy, sell) == pytest.approx(expected)
    negative = round_trip_net_return(-0.05, buy, sell)
    assert negative < -0.05
    assert round_trip_net_return(0.0, 0.0, 0.0) == pytest.approx(0.0)


def test_rank_ic_respects_direction():
    positive = ic_summary(rank_ic(_panel(1.0)))
    negative = ic_summary(rank_ic(_panel(-1.0)))
    assert positive["icMean"] > 0.7
    assert negative["icMean"] < -0.7
    assert positive["positiveRate"] == pytest.approx(1.0)


def test_small_cross_sections_are_skipped():
    frame = _panel(1.0, days=3).head(3)
    frame = frame.with_columns(pl.lit("2026-01-01").str.to_date().alias("date"))
    assert rank_ic(frame, min_cross_section=5).height == 0


def test_layered_returns_are_monotone_for_strong_factor():
    result = layered_returns(_panel(1.0), layers=5, min_cross_section=10)
    assert result["days"] == 12
    assert result["monotone"] is True
    assert result["spread"] > 0
    assert len(result["layerMeans"]) == 5


def test_walk_forward_split_is_chronological():
    ics = rank_ic(_panel(1.0))
    result = walk_forward_degradation(ics, date(2026, 1, 7))
    assert result["inSample"]["days"] == 7
    assert result["outOfSample"]["days"] == 5
    assert result["degradation"] >= 0


def test_audit_note_uses_cost_model_when_present(monkeypatch):
    payload = {
        "folds": {
            "holdout": {
                "rules": {"technical_any": {"excessPp": -0.702, "grossExcessPp": -0.4}}
            }
        },
        "costModel": {
            "commissionPct": 0.0003,
            "stampTaxPct": 0.0005,
            "slippageBps": 5.0,
        },
    }
    monkeypatch.setattr(research_engine, "evaluation", lambda: payload)
    note = research_engine.audit_note("technical_any")
    assert "已按佣金" in note
    assert "尚未计入交易成本" not in note
    assert "-0.702" in note


def test_audit_note_keeps_legacy_wording_for_old_audit_file(monkeypatch):
    payload = {
        "folds": {"holdout": {"rules": {"technical_any": {"excessPp": 1.23}}}}
    }
    monkeypatch.setattr(research_engine, "evaluation", lambda: payload)
    note = research_engine.audit_note("technical_any")
    assert "尚未计入交易成本" in note
