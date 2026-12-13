BEGIN;
SELECT pg_advisory_xact_lock(506150120261105);
CREATE SCHEMA IF NOT EXISTS tickflow;
CREATE TABLE IF NOT EXISTS tickflow.file_state (
  path text PRIMARY KEY, dataset text NOT NULL, mtime_ns bigint NOT NULL, bytes bigint NOT NULL,
  digest text NOT NULL, columns_json jsonb NOT NULL, rows bigint NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now()
);
-- Only keys without a usable Java RAW close need an additional A-share bar.
CREATE TABLE IF NOT EXISTS tickflow.daily_extra (
  dataset text NOT NULL, symbol text NOT NULL, date date NOT NULL,
  open double precision NOT NULL, high double precision NOT NULL, low double precision NOT NULL,
  close double precision NOT NULL, volume double precision, amount double precision, quote_ts bigint,
  PRIMARY KEY(dataset,date,symbol)
);
CREATE INDEX IF NOT EXISTS tf_daily_symbol ON tickflow.daily_extra(dataset,symbol,date);
CREATE TABLE IF NOT EXISTS tickflow.instrument_extra (
  dataset text NOT NULL, symbol text NOT NULL, attributes jsonb NOT NULL,
  PRIMARY KEY(dataset,symbol)
);
CREATE TABLE IF NOT EXISTS tickflow.enriched_bar (
  dataset text NOT NULL, symbol text NOT NULL, date date NOT NULL,
  open double precision, high double precision, low double precision, close double precision,
  volume double precision, amount double precision, raw_close double precision, raw_high double precision,
  raw_low double precision, turnover_rate double precision, consecutive_limit_ups bigint,
  consecutive_limit_downs bigint, quote_ts bigint, PRIMARY KEY(dataset,date,symbol)
);
CREATE INDEX IF NOT EXISTS tf_enriched_symbol ON tickflow.enriched_bar(dataset,symbol,date);
-- Optional datasets have source-specific fields. Preserve their columns and types
-- in the manifest, and the complete rows in independently queryable relations.
DO $tables$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['minute_bar','adjustment_factor','financial_report','depth_snapshot','extension_record','research_result','pool_member','market_indicator','watchlist_entry'] LOOP
    EXECUTE format('CREATE TABLE IF NOT EXISTS tickflow.%I(path text NOT NULL, ordinal integer NOT NULL, symbol text, record jsonb NOT NULL, PRIMARY KEY(path,ordinal))',t);
  END LOOP;
END $tables$;
CREATE OR REPLACE VIEW tickflow.java_close AS
SELECT b.code || CASE WHEN b.code ~ '^(60|68)' THEN '.SH' WHEN b.code ~ '^(00|30)' THEN '.SZ' ELSE '.BJ' END AS symbol,
 q.recorded_at, q.open_price::float8 AS open, q.high_price::float8 AS high, q.low_price::float8 AS low,
 q.price::float8 AS close, q.volume::float8 / 100 AS volume, q.turnover::float8 * 10000 AS amount
FROM public.stock_quote q JOIN public.stock_basic b ON b.id=q.stock_id
WHERE b.code ~ '^((60|68|00|30)[0-9]{4}|[48][0-9]{5}|920[0-9]{3})$'
 AND q.price_basis='RAW' AND q.recorded_at::time=time '15:00'
 AND q.open_price>0 AND q.price>0 AND q.low_price>0 AND q.high_price>=greatest(q.open_price,q.price)
 AND q.low_price<=least(q.open_price,q.price) AND q.volume>=0 AND q.turnover>=0;
CREATE OR REPLACE VIEW tickflow.stock_industry AS
 SELECT code,name,industry FROM public.stock_basic WHERE nullif(btrim(industry),'') IS NOT NULL
 AND industry NOT IN ('未知','未分类','--','-');
CREATE OR REPLACE VIEW tickflow.industry_flow AS
 SELECT c.code,c.name,d.trading_date,d.net_yuan,d.fetched_at FROM public.industry_flow_daily d JOIN public.industry_flow_catalog c USING(code);
CREATE OR REPLACE VIEW tickflow.stock_flow AS
 SELECT b.code,q.recorded_at,q.net_inflow*10000 AS main_net_yuan,q.small_net_inflow*10000 AS small_net_yuan,
 q.mid_net_inflow*10000 AS mid_net_yuan,q.large_net_inflow*10000 AS large_net_yuan,q.huge_net_inflow*10000 AS huge_net_yuan
 FROM public.stock_quote q JOIN public.stock_basic b ON b.id=q.stock_id
 WHERE q.price_basis='RAW' AND q.recorded_at::time=time '15:00';
COMMIT;

