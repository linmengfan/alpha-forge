#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
test ! -f shared.env
umask 077
pg() { sudo -n -u postgres psql -XAt -v ON_ERROR_STOP=1 -d stock "$@"; }
test "$(pg -c "SELECT to_regnamespace('tickflow') IS NULL AND NOT EXISTS(SELECT FROM pg_roles WHERE rolname='tf_market_app')")" = t
sudo -n -u postgres pg_dump --schema-only --no-owner -d stock | gzip > before-schema.sql.gz
pg -c "SELECT relname,oid FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p') ORDER BY 1" > public-before.txt
pg < schema.sql
python3 - <<'PY'
import pathlib,secrets,subprocess
secret=secrets.token_urlsafe(40)
script=f"""BEGIN;
CREATE ROLE tf_market_app LOGIN PASSWORD '{secret}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT CONNECT,TEMP ON DATABASE stock TO tf_market_app;
GRANT USAGE ON SCHEMA tickflow,public TO tf_market_app;
GRANT SELECT ON public.stock_basic,public.stock_quote,public.market_index,public.industry_flow_catalog,public.industry_flow_daily TO tf_market_app;
GRANT SELECT(base_url,id) ON public.quote_source TO tf_market_app;
GRANT SELECT ON ALL TABLES IN SCHEMA tickflow TO tf_market_app;
GRANT INSERT,UPDATE ON tickflow.file_state,tickflow.instrument_extra,tickflow.daily_extra,tickflow.enriched_bar TO tf_market_app;
GRANT INSERT,DELETE ON tickflow.minute_bar,tickflow.adjustment_factor,tickflow.financial_report,tickflow.depth_snapshot,tickflow.extension_record,tickflow.research_result,tickflow.pool_member,tickflow.market_indicator,tickflow.watchlist_entry TO tf_market_app;
COMMIT;"""
subprocess.run(['sudo','-n','-u','postgres','psql','-Xq','-v','ON_ERROR_STOP=1','-d','stock'],input=script,text=True,check=True,stdout=subprocess.DEVNULL)
p=pathlib.Path('shared.env');p.write_text('STOCK_SHARED_DSN=postgresql://tf_market_app:'+secret+'@127.0.0.1:5432/stock\n');p.chmod(0o600)
PY
pg < views.sql
pg < half_hour.sql
pg < watch_access.sql
echo 'Additive stock schema and restricted service role initialized'

