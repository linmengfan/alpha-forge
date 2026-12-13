from stock_shared.market_fetch import estimate


def test_full_market_every_minute_is_tens_of_yuan():
    result = estimate("full", "1m", 20)
    assert result["calls"] == 240
    assert result["points"] == 240 * 143 + 9 * 55 * 5
    assert result["yuan"] == round((result["points"] - 100) / 1000, 2)


def test_turning_auto_update_off_costs_nothing():
    result = estimate("full", "off", 20)
    assert result["calls"] == 0 and result["points"] == 0 and result["yuan"] == 0
    result = estimate("watchlist", "close", 20)
    assert result["calls"] == 1
    assert result["points"] == 5 + 3
    assert result["yuan"] == 0
