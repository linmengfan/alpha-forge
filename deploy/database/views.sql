BEGIN;
CREATE OR REPLACE VIEW tickflow.stock_daily AS
 SELECT symbol,recorded_at::date AS trade_date,open,high,low,close,volume,amount,'stock_quote'::text AS source
 FROM tickflow.java_close
 UNION ALL
 SELECT e.symbol,e.date,e.open,e.high,e.low,e.close,e.volume,e.amount,'daily_extra'::text
 FROM tickflow.daily_extra e WHERE e.dataset='kline_daily' AND NOT EXISTS
 (SELECT 1 FROM tickflow.java_close j WHERE j.symbol=e.symbol AND j.recorded_at=e.date+time '15:00');
CREATE OR REPLACE VIEW tickflow.stock_master AS
 SELECT b.code,b.name,b.industry,b.board,
 CASE WHEN b.code ~ '^(60|68)' THEN 'SH' WHEN b.code ~ '^(00|30)' THEN 'SZ' ELSE 'BJ' END AS exchange
 FROM public.stock_basic b WHERE b.code ~ '^((60|68|00|30)[0-9]{4}|[48][0-9]{5}|920[0-9]{3})$'
 UNION ALL
 SELECT e.attributes->>'code',e.attributes->>'name',e.attributes->>'industry',e.attributes->>'board',e.attributes->>'exchange'
 FROM tickflow.instrument_extra e WHERE e.dataset='instruments' AND e.attributes->>'market'='cn'
 AND NOT EXISTS (SELECT 1 FROM public.stock_basic b WHERE b.code=e.attributes->>'code');
GRANT SELECT ON tickflow.stock_daily,tickflow.stock_master TO tf_market_app;
COMMIT;

