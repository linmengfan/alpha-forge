"""Run against PostgreSQL: fixtures are session-local temporary tables only."""
from datetime import date, datetime

from psycopg.rows import dict_row

from stock_shared import storage
from stock_shared.index_closes import CLOSE_QUOTES_SQL, CN, read_index_closes

SYMBOLS = ("000001.SH", "399001.SZ", "399006.SZ", "000680.SH")


def verify_query(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""CREATE TEMP TABLE verify_java_index (
            code text, recorded_at timestamp, points float8, change_rate float8, change_points float8);
            CREATE TEMP TABLE verify_extra_index (
            dataset text DEFAULT 'kline_index_daily', symbol text, date date, close float8, quote_ts bigint);
            INSERT INTO verify_java_index VALUES
            ('000001', '2026-11-06 15:00', 100, -1, -1),
            ('000001', '2026-11-09 15:00', 102, 2, 2),
            ('399001', '2026-11-09 14:59', 999, 99, 99),
            ('399006', '2026-11-05 15:00', 120, 1, 1),
            ('000001', '2026-11-10 15:00', 103, 1, 1);
            INSERT INTO verify_extra_index(symbol,date,close) VALUES
            ('000001.SH', '2026-11-09', 8888),
            ('000680.SH', '2026-11-05', 50),
            ('399006.SZ', '2026-11-09', 100);
        """)
        query = CLOSE_QUOTES_SQL.replace("public.market_index", "pg_temp.verify_java_index").replace(
            "tickflow.daily_extra", "pg_temp.verify_extra_index")
        params = {"symbols": list(SYMBOLS), "codes": [s[:6] for s in SYMBOLS],
                  "cutoff": date(2026, 11, 9), "as_of": date(2026, 11, 9)}

        def rows():
            cur.execute(query, params)
            return {r["symbol"]: r for r in cur.fetchall()}

        first = rows()
        assert first["000001.SH"]["last_price"] == 102  # Java-only partition, beats local extra.
        assert first["000001.SH"]["change_pct"] == 2
        assert first["399006.SZ"]["change_pct"] is None  # No matching previous session.
        assert "000680.SH" not in first  # Don't reuse stale data.
        assert "399001.SZ" not in first  # Intraday is not closing data.
        cur.execute("UPDATE verify_java_index SET points=104,change_rate=4 WHERE code='000001' AND recorded_at='2026-11-09 15:00'")
        assert rows()["000001.SH"]["last_price"] == 104  # No rebuild/cache refresh required.
        params["as_of"] = None
        assert rows()["000001.SH"]["date"] == date(2026, 11, 9)  # Future rows excluded.
        params["as_of"] = date(2026, 11, 7)
        assert rows() == {}  # Explicit missing day stays empty.
        params["as_of"] = date(2026, 11, 9)
        stamp = int(datetime(2026, 11, 9, 14, 59, tzinfo=CN).timestamp() * 1000)
        cur.execute("INSERT INTO verify_extra_index(symbol,date,close,quote_ts) VALUES ('000680.SH','2026-11-09',55,%s)", (stamp,))
        assert "000680.SH" not in rows()
        cur.execute("UPDATE verify_extra_index SET quote_ts=%s WHERE date='2026-11-09' AND symbol='000680.SH'", (stamp + 60000,))
        assert rows()["000680.SH"]["last_price"] == 55
        assert rows()["000680.SH"]["change_pct"] is None  # Missing common previous session.
    conn.rollback()


if __name__ == "__main__":
    with storage.connect() as conn:
        verify_query(conn)
        expected = {code: (float(price), float(pct)) for code, price, pct in conn.execute(
            "SELECT code,points,change_rate FROM public.market_index WHERE recorded_at='2026-11-09 15:00'")}
    actual = read_index_closes(SYMBOLS, date(2026, 11, 9))
    for row in actual:
        code = row["symbol"][:6]
        if code in expected:
            assert (row["last_price"], row["change_pct"]) == expected[code]
            assert row["source"] == "stock.public.market_index"
    assert {"000001", "399001", "399006"} <= {r["symbol"][:6] for r in actual}
    print("PASS: temporary SQL fixtures rolled back; shared production closes match Java:", actual)
