"""Scales shared by closing and intraday market sentiment. All scores range from 0 to 100."""


def linear_score(value: float, low: float, high: float) -> int:
    if high <= low:
        return 50
    return max(0, min(100, round((value - low) / (high - low) * 100)))


def profit_score(up_pct, average_return, median_return, strong_spread_pct):
    # Returns are fractions; breadth and strong-stock spread are percentage points.
    return round(
        linear_score(up_pct, 20, 80) * 0.45
        + linear_score(average_return, -0.02, 0.02) * 0.25
        + linear_score(median_return, -0.02, 0.02) * 0.20
        + linear_score(strong_spread_pct, -8, 8) * 0.10
    )


def resilience_score(down_pct, strong_down_pct):
    return 100 - round(
        linear_score(down_pct, 20, 80) * 0.55 + linear_score(strong_down_pct, 1, 12) * 0.45
    )


def activity_score(mean_ratio, active_pct):
    return round(linear_score(mean_ratio, 0.6, 1.8) * 0.70 + linear_score(active_pct, 2, 12) * 0.30)


def leadership_score(top_return, coverage_pct):
    return round(
        linear_score(top_return, -0.005, 0.03) * 0.65 + linear_score(coverage_pct, 1, 12) * 0.35
    )


def sentiment_label(score):
    for minimum, label in ((70, "强势"), (55, "偏暖"), (45, "震荡"), (30, "偏冷")):
        if score >= minimum:
            return label
    return "冰点"
