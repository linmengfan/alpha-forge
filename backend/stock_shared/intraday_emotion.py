"""Descriptive sentiment from one dated intraday observation."""

from app.services.emotion_scoring import (
    activity_score,
    leadership_score,
    linear_score,
    profit_score,
    resilience_score,
    sentiment_label,
)


def radar(point):
    n = point["coverage"]
    up_pct = 100 * point["up"] / n
    down_pct = 100 * point["down"] / n
    indices = [
        q["pct"] for q in point["indices"] if q["price"] is not None and q["pct"] is not None
    ]
    index = None
    index_note = f"有效指数 {len(indices)}/4，至少需要 2 个。"
    if len(indices) >= 2:
        average = sum(indices) / len(indices)
        index = linear_score(average, -2.5, 2.5)
        index_note = f"{len(indices)} 个有效指数等权平均涨跌 {average:+.2f}%。"

    inputs = point.get("emotionInputs", {})
    volume_count = inputs.get("volumeCount", 0)
    volume = None
    volume_note = f"有效量比 {volume_count}/{n}，至少需覆盖一半有效报价。"
    if volume_count > 0 and volume_count * 2 >= n:
        average = inputs["meanVolumeRatio"]
        high_pct = inputs["highVolumeCount"] * 100 / volume_count
        volume = activity_score(average, high_pct)
        volume_note = f"{volume_count} 只股票有源端盘中量比，均值 {average:.2f} 倍，达到 1.5 倍的占 {high_pct:.1f}%。"

    # The outer buckets encode actual >=5% / <=-5% moves; they do not represent limit-up seals.
    big_up = point["distribution"][-1]["count"]
    big_down = point["distribution"][0]["count"]
    spread = 100 * (big_up - big_down) / n
    speculation = linear_score(spread, -5, 5)
    mainline = None
    mainline_note = "缺少至少 3 只有效成分股的行业数据。"
    leaders = inputs.get("leadingIndustries", [])
    if leaders:
        top = leaders[0]
        coverage_pct = 100 * max(group["count"] for group in leaders) / n
        mainline = leadership_score(top["pct"] / 100, coverage_pct)
        mainline_note = (
            f"行业等权涨幅最高为{top['name']}（{top['pct']:+.2f}%），"
            f"领先行业中最大成分覆盖 {coverage_pct:.1f}%。"
        )
    axes = [
        {"key": "index", "label": "指数", "value": index, "detail": index_note},
        {
            "key": "profit",
            "label": "赚钱",
            "value": profit_score(
                up_pct,
                point["meanPct"] / 100,
                point["medianPct"] / 100,
                100 * (point["strong"] - point["weak"]) / n,
            ),
            "detail": f"上涨占 {up_pct:.1f}%，平均 {point['meanPct']:+.2f}%，中位数 {point['medianPct']:+.2f}%，并计入强弱家数差。",
        },
        {"key": "money", "label": "量能", "value": volume, "detail": volume_note},
        {
            "key": "speculation",
            "label": "投机",
            "value": speculation,
            "detail": f"涨幅 ≥5% 有 {big_up} 只，跌幅 ≥5% 有 {big_down} 只，两者差占有效报价 {spread:+.2f} 个百分点。",
        },
        {
            "key": "resilience",
            "label": "抗跌",
            "value": resilience_score(down_pct, 100 * point["weak"] / n),
            "detail": f"下跌占 {down_pct:.1f}%，跌幅 ≥3% 有 {point['weak']} 只。",
        },
        {"key": "mainline", "label": "主线", "value": mainline, "detail": mainline_note},
    ]
    values = [axis["value"] for axis in axes if axis["value"] is not None]
    score = round(sum(values) / len(values)) if len(values) >= 4 else None
    return {
        "axes": axes,
        "score": score,
        "used": len(values),
        "label": sentiment_label(score) if score is not None else "数据不足",
    }
