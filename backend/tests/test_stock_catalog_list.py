from stock_shared.stock_list import list_page


def browse(rows, quotes, **overrides):
    options = dict(scope="all", group="all", exchange="", board="", flag="", move="",
                   keyword="", sort="pct", direction="desc", page=1, size=30)
    return list_page(rows, quotes, **(options | overrides))


def item(symbol, **marks):
    return dict(symbol=symbol, name=symbol, industry="行业", listed=True, watchlisted=False, holding=False,
                pinned=False, groups=[]) | marks


def test_sort_and_pin_across_pages_and_keep_missing_quotes():
    rows = [item("600001.SH"),item("688001.SH"),item("300001.SZ", pinned=True),item("920001.BJ")]
    quotes = {"600001.SH":{"pct":5}, "688001.SH":{"pct":2}, "300001.SZ":{"pct":-4}}
    assert [r["symbol"] for r in browse(rows,quotes,size=2)["rows"]] == ["300001.SZ","600001.SH"]
    assert [r["symbol"] for r in browse(rows,quotes,size=2,page=2)["rows"]] == ["688001.SH","920001.BJ"]
    assert browse(rows,quotes,move="missing")["rows"][0]["price"] is None
    assert browse(rows,quotes,sort="pct",direction="asc")["rows"][-1]["symbol"]=="920001.BJ"


def test_group_watch_and_exchange_are_independent():
    rows = [item("688001.SH",watchlisted=True,groups=["a","b"],holding=True),
            item("000001.SZ",watchlisted=True), item("300001.SZ",groups=["a"]),item("600001.SH")]
    r=browse(rows,{},scope="groups",group="a",exchange="SH",board="科创板",flag="holding")
    assert r["total"]==1 and r["counts"]=={"a":1,"b":1,"ungrouped":1}
    assert browse(rows,{},scope="groups",group="ungrouped")["rows"][0]["symbol"]=="000001.SZ"
    assert browse(rows,{},scope="watch",exchange="SZ",board="创业板")["total"]==0
    assert browse(rows,{},exchange="SZ",board="创业板",keyword="300001")["total"]==1


def test_preserve_archived_favorites_without_counting_them_in_listed_market():
    rows = [item("600001.SH",listed=False,watchlisted=True)]
    assert browse(rows,{},scope="all")["total"]==0
    assert browse(rows,{},scope="watch")["total"]==1

