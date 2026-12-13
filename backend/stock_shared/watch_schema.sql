CREATE TABLE IF NOT EXISTS alpha_forge.watch_group (
    id text PRIMARY KEY, name text NOT NULL, color text NOT NULL, position integer NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS watch_group_name ON alpha_forge.watch_group(lower(name));
CREATE SEQUENCE IF NOT EXISTS alpha_forge.watch_position;
CREATE TABLE IF NOT EXISTS alpha_forge.watch_detail (
    symbol text PRIMARY KEY, note text NOT NULL DEFAULT '', added_at text
);
ALTER TABLE alpha_forge.watch_detail ADD COLUMN IF NOT EXISTS position bigint;
CREATE TABLE IF NOT EXISTS alpha_forge.watch_member (
    symbol text NOT NULL REFERENCES alpha_forge.watch_detail(symbol) ON DELETE CASCADE,
    group_id text NOT NULL REFERENCES alpha_forge.watch_group(id) ON DELETE CASCADE,
    PRIMARY KEY (symbol,group_id)
);
CREATE INDEX IF NOT EXISTS watch_member_group ON alpha_forge.watch_member(group_id,symbol);
CREATE TABLE IF NOT EXISTS alpha_forge.watch_migration (
    version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
);
