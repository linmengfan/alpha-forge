"""Read confirmed index closes from the shared database, without Parquet lag.

market_index is Java's closing-price table, not an OHLC source. Do not fabricate
candles from its points column. Python's existing full bars only fill its gaps.
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row

from . import storage

CN = ZoneInfo("Asia/Shanghai")

CLOSE_QUOTES_SQL = """
WITH java AS (
    SELECT code || CASE WHEN code LIKE '399%%' THEN '.SZ' ELSE '.SH' END AS symbol,
           recorded_at::date AS date, points::float8 AS close,
           change_rate::float8 AS change_pct, change_points::float8 AS change_amount,
           'stock.public.market_index'::text AS source
    FROM public.market_index
    WHERE code = ANY(%(codes)s) AND recorded_at::time = time '15:00'
      AND recorded_at < %(cutoff)s::date + 1 AND points > 0
), extra AS (
    SELECT symbol, date, close, NULL::float8 AS change_pct, NULL::float8 AS change_amount,
           'stock.tickflow.daily_extra'::text AS source
    FROM tickflow.daily_extra
    WHERE dataset = 'kline_index_daily' AND symbol = ANY(%(symbols)s)
      AND date <= %(cutoff)s AND close > 0
      AND (quote_ts IS NULL OR
           (to_timestamp(quote_ts / 1000.0) AT TIME ZONE 'Asia/Shanghai') >= date + time '15:00')
), core AS (
    SELECT * FROM java UNION ALL
    SELECT x.* FROM extra x WHERE NOT EXISTS (
        SELECT 1 FROM java j WHERE j.symbol = x.symbol AND j.date = x.date
    )
), target AS (
    SELECT coalesce(%(as_of)s::date, max(date)) AS day FROM core
), previous AS (
    SELECT * FROM core WHERE date = (SELECT max(date) FROM core WHERE date < (SELECT day FROM target))
)
SELECT c.symbol, c.date, c.close AS last_price,
       coalesce(c.change_pct, (c.close - p.close) / nullif(p.close, 0) * 100) AS change_pct,
       coalesce(c.change_amount, c.close - p.close) AS change_amount, c.source
FROM core c LEFT JOIN previous p ON p.symbol = c.symbol
WHERE c.date = (SELECT day FROM target)
"""


def read_index_closes(symbols: tuple[str, ...], as_of: date | None = None,
                      *, now: datetime | None = None) -> list[dict]:
    local = (now or datetime.now(CN)).astimezone(CN)
    cutoff = local.date() if local.time() >= time(15) else local.date() - timedelta(days=1)
    # An explicit future/unclosed session must remain empty, never use yesterday.
    if as_of is not None and as_of > cutoff:
        return []
    if as_of is not None:
        cutoff = as_of
    with storage.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(CLOSE_QUOTES_SQL, {"symbols": list(symbols), "codes": [s.split('.')[0] for s in symbols],
                                      "cutoff": cutoff, "as_of": as_of})
        return [dict(row, date=row["date"].isoformat()) for row in cur.fetchall()]
