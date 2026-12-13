import polars as pl

from stock_shared import ash_market_style as ash
from stock_shared import research_engine as e


def test_observe_tech_rebound_and_lagged_refuge():
    tech = ash.observe(
        industry="半导体",
        float_yi=80,
        prior5_pct=-8,
        prior10_pct=-3,
        net_inflow_positive=True,
        week_trading_days=3,
        week_red_days=2,
        week_green_days=1,
    )
    assert tech["industryBucket"] == "TECH"
    assert "TECH_REBOUND" in tech["themes"]
    assert "WEEK_CALENDAR" in tech["themes"]
    assert tech["scoreNeutral"] is True

    liquor = ash.observe(
        industry="白酒",
        float_yi=200,
        prior5_pct=-1,
        prior10_pct=-6,
        net_inflow_positive=True,
    )
    assert liquor["industryBucket"] == "LIQUOR"
    assert "LAGGED_REFUGE" in liquor["themes"]


def test_ash_observe_rules_are_catalogued_but_not_execution_verified():
    for key in e.ASH_OBSERVE:
        assert key in e.RULES
    assert "ash_tech_rebound" not in e.evaluation().get("executionVerifiedRules", [])


def test_apply_daily_evidence_marks_ash_columns():
    seeded = pl.DataFrame(
        {
            "symbol": ["300750.SZ"],
            "date": ["2026-11-13"],
            "industry": ["半导体"],
            "raw_close": [10.0],
            "source_close": [10.0],
            "source_pct": [1.0],
            "float_yi": [80.0],
            "flow_yi": [0.5],
            "prior5_pct": [-7.0],
            "prior10_pct": [12.0],
            "raw_pct": [1.0],
            "unlocked": [True],
            "amount": [1e8],
            "bullish_alignment": [True],
            "trend_breakout": [False],
            "volume_price_surge": [False],
        }
    )
    out = e.apply_daily_evidence(seeded)
    assert out["ash_tech_rebound"][0] is True
    assert out["ash_small_after_run"][0] is True
    selected, _ = e.select(out, "ash_tech_rebound")
    assert selected.height == 1
