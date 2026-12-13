from datetime import datetime

from stock_shared import limit_up_skill as skill
from stock_shared.trend_reviews import reconcile


DAY = datetime(2026, 11, 11).date()
RULES = dict(skill.DEFAULT_RULES)


def row(symbol, pct, amount=80_000_000, name="示例"):
    return {"symbol": symbol, "name": name, "pct": pct, "amount": amount, "price": 10}


def test_screen_keeps_names_close_to_the_limit_and_drops_st_and_far_names():
    picks = skill.screen([
        row("000001.SZ", 8.5),
        row("000002.SZ", 2),
        row("600000.SH", 9.5, name="ST示例"),
        row("300001.SZ", 18),
    ], RULES, DAY)
    assert [item["symbol"] for item in picks] == ["000001.SZ", "300001.SZ"]
    assert picks[0]["score"] >= picks[1]["score"]


def test_weak_hit_rate_tightens_the_skill_rule():
    reviewed = [{"limit_up_hit": False, "distance": 3.5} for _ in range(5)]
    revised, notes = skill.tighten(RULES, reviewed)
    assert revised["maxDistanceToLimit"] == 3.5
    assert revised["minScore"] == 65
    assert notes


def test_small_sample_does_not_upgrade():
    revised, notes = skill.tighten(RULES, [{"limit_up_hit": False, "distance": 3}])
    assert revised == RULES and notes == []


def test_close_review_uses_source_move_against_the_limit():
    record = {"snapshot": {"rule": {"objective": "limit_up", "limitPct": 10}}, "target_date": DAY}
    quote = {"close": 11, "volume": 1, "turnover": 1, "price_version": "v", "source_pct": 10}
    now = datetime(2026, 11, 11, 16, tzinfo=skill.market.CN)
    state, outcome = reconcile(record, quote, now)
    assert state == "REVIEWED" and outcome["limit_up_hit"] is True
    quote["source_pct"] = 6
    state, outcome = reconcile(record, quote, now)
    assert outcome["limit_up_hit"] is False
