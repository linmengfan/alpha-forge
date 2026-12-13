-- Run once as the stock database owner before deploying the shared application.
BEGIN;
CREATE SCHEMA IF NOT EXISTS alpha_forge AUTHORIZATION tf_market_app;
GRANT USAGE, CREATE ON SCHEMA alpha_forge TO tf_market_app;
DO $upgrade$
BEGIN
    IF (SELECT count(*) FROM pg_attribute WHERE attrelid='public.stock_basic'::regclass
        AND attname IN ('watchlisted','holding','pinned') AND NOT attisdropped) < 3 THEN
        ALTER TABLE public.stock_basic
            ADD COLUMN IF NOT EXISTS watchlisted boolean NOT NULL DEFAULT true,
            ADD COLUMN IF NOT EXISTS holding boolean NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS pinned boolean NOT NULL DEFAULT false;
    END IF;
END
$upgrade$;
GRANT UPDATE (watchlisted,holding,pinned), INSERT (code,name,board,watchlisted,holding,pinned)
    ON public.stock_basic TO tf_market_app;
GRANT USAGE ON SEQUENCE public.stock_basic_id_seq TO tf_market_app;
COMMIT;
