from datetime import date
from unittest.mock import MagicMock
from app.services import kline_sync
from stock_shared import market


def test_stock_minute_uses_the_requested_shanghai_trading_date(monkeypatch):
    monkeypatch.setattr(market.storage,"connect",MagicMock())
    monkeypatch.setattr(market,"service_url",lambda conn: "http://stock")
    client=MagicMock()
    monkeypatch.setattr(market.httpx,"Client",client)
    get=client.return_value.__enter__.return_value.get
    get.return_value.json.return_value={"items":[],"total":0,"meta":{"symbol":"600000","adjustment":"QFQ"}}
    assert kline_sync.fetch_minute_single("600000.SH",date(2026,8,14)).is_empty()
    get.assert_called_once_with("http://stock/api/v2/stocks/kline",params={
        "symbol":"600000","period":"1m","start_date":"20260814","end_date":"20260814","fqt":1,"size":500})
