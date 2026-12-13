BEGIN;
SELECT pg_advisory_xact_lock(506150120261105);
CREATE TABLE IF NOT EXISTS tickflow.ashare_sync_run (
    slot timestamptz NOT NULL,
    job_key text NOT NULL DEFAULT '',
    trigger_type text NOT NULL CHECK (trigger_type IN ('startup','scheduled','manual','pipeline_schedule')),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    status text NOT NULL CHECK (status IN ('running','succeeded','unchanged','partial','failed','skipped')),
    mode text,
    data_date date,
    received integer NOT NULL DEFAULT 0,
    changed integer NOT NULL DEFAULT 0,
    missing integer NOT NULL DEFAULT 0,
    detail text,
    PRIMARY KEY(slot, job_key)
);
GRANT SELECT, INSERT, UPDATE ON tickflow.ashare_sync_run TO tf_market_app;
COMMIT;
