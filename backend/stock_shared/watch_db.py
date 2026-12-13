"""Shared A-share list. Java owns stock flags; Alpha Forge owns notes and groups."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from psycopg import sql

from . import market, storage
from .db_names import apply_ddl, is_shared

LOCK = 6712053017
SCHEMA = Path(__file__).with_name("watch_schema.sql")
FLAGS = {"watchlisted", "pinned", "holding"}
SYMBOL_SQL = """b.code || CASE WHEN b.code ~ '^(60|68)' THEN '.SH'
    WHEN b.code ~ '^(00|30)' THEN '.SZ' ELSE '.BJ' END"""
A_CODES = r"^((60|68|00|30)[0-9]{4}|[48][0-9]{5}|920[0-9]{3})$"


@dataclass
class Session:
    conn: object
    original: dict | None = None


current = ContextVar("watch_session", default=None)


@contextmanager
def session(write=True):
    with storage.connect() as conn:
        if write:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        state = Session(conn)
        token = current.set(state)
        try:
            yield state
        finally:
            current.reset(token)


def groups(conn):
    rows = conn.execute("SELECT id,name,color FROM alpha_forge.watch_group ORDER BY position,id")
    return [dict(zip(("id", "name", "color"), row)) for row in rows]


def save_groups(conn, values):
    ids = [group["id"] for group in values]
    conn.execute("DELETE FROM alpha_forge.watch_group WHERE NOT (id=ANY(%s))", (ids,))
    for position, group in enumerate(values):
        conn.execute("""INSERT INTO alpha_forge.watch_group(id,name,color,position) VALUES (%s,%s,%s,%s)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,color=excluded.color,position=excluded.position""",
            (group["id"], group["name"], group["color"], position))


def entries(state):
    result = state.conn.execute(f"""SELECT {SYMBOL_SQL}, coalesce(d.added_at,b.created_at::text,''),
        coalesce(d.note,''), ARRAY(SELECT m.group_id FROM alpha_forge.watch_member m
            JOIN alpha_forge.watch_group g ON g.id=m.group_id
            WHERE m.symbol=d.symbol ORDER BY g.position,g.id)
        FROM public.stock_basic b LEFT JOIN alpha_forge.watch_detail d ON d.symbol={SYMBOL_SQL}
        WHERE b.watchlisted AND b.code ~ %s ORDER BY b.pinned DESC,d.position DESC NULLS LAST,b.code""", (A_CODES,))
    rows = [dict(zip(("symbol", "added_at", "note", "group_ids"), row)) for row in result]
    state.original = {r["symbol"]: r for r in rows}
    return rows


def set_flag(conn, symbol, flag, value):
    if flag not in FLAGS or not market.SYMBOL.fullmatch(symbol):
        raise ValueError("无效的股票或标记")
    suffix = ".SH" if symbol.startswith(("60","68")) else ".SZ" if symbol.startswith(("00","30")) else ".BJ"
    if not symbol.endswith(suffix):
        raise ValueError("交易所与证券代码不符")
    column = sql.Identifier(flag)
    update = sql.SQL("UPDATE public.stock_basic SET {}=%s WHERE code=%s").format(column)
    if not conn.execute(update, (value, symbol[:6])).rowcount:
        # Register an action on a catalog-only stock using Java's own master and identity.
        item = conn.execute("""SELECT record->>'name',record->>'board' FROM tickflow.extension_record
            WHERE path=%s AND symbol=%s LIMIT 1""", (market.CATALOG_PATH, symbol)).fetchone()
        if not item:
            raise ValueError("股票不在 A 股目录中")
        conn.execute("""INSERT INTO public.stock_basic(code,name,board,pinned,holding,watchlisted)
            VALUES (%s,%s,%s,false,false,false) ON CONFLICT(code) DO NOTHING""",
            (symbol[:6], *item))
        conn.execute(update, (value, symbol[:6]))
    if flag == "watchlisted" and not value:
        conn.execute("DELETE FROM alpha_forge.watch_detail WHERE symbol=%s", (symbol,))


def promote(conn, symbols):
    for symbol in symbols:
        conn.execute("""INSERT INTO alpha_forge.watch_detail(symbol,position)
            VALUES (%s,nextval('alpha_forge.watch_position')) ON CONFLICT(symbol) DO UPDATE
            SET position=excluded.position""", (symbol,))


def save_entries(state, rows):
    before = state.original
    if before is None:
        raise RuntimeError("Watchlist must be read before editing")
    conn = state.conn
    after = {r["symbol"]: r for r in rows}
    for symbol in before.keys() - after.keys():
        set_flag(conn, symbol, "watchlisted", False)
    for symbol, row in after.items():
        prior = before.get(symbol)
        if prior == row:
            continue
        if prior is None:
            set_flag(conn, symbol, "watchlisted", True)
        conn.execute("""INSERT INTO alpha_forge.watch_detail(symbol,note,added_at) VALUES (%s,%s,%s)
            ON CONFLICT(symbol) DO UPDATE SET note=excluded.note,added_at=excluded.added_at""",
            (symbol, row.get("note") or "", row.get("added_at") or None))
        old = set((prior or {}).get("group_ids") or [])
        new = set(row.get("group_ids") or [])
        if old - new:
            conn.execute("DELETE FROM alpha_forge.watch_member WHERE symbol=%s AND group_id=ANY(%s)",
                         (symbol, list(old - new)))
        for gid in new - old:
            conn.execute("""INSERT INTO alpha_forge.watch_member(symbol,group_id)
                VALUES (%s,%s) ON CONFLICT DO NOTHING""", (symbol, gid))
    state.original = after


def initialize():
    from app.services import watchlist

    with session() as state:
        conn = state.conn
        if is_shared() and not conn.execute("SELECT to_regnamespace('alpha_forge') IS NOT NULL").fetchone()[0]:
            conn.execute("CREATE SCHEMA alpha_forge")
        conn.execute(apply_ddl(SCHEMA.read_text(encoding="utf-8")))
        if not conn.execute("""INSERT INTO alpha_forge.watch_migration(version) VALUES (1)
                ON CONFLICT DO NOTHING RETURNING version""").fetchone():
            return
        # Import once. Keep the original files and all existing Java favorites.
        legacy_groups = watchlist._read_file_groups()
        rows = watchlist._read_file_entries().to_dicts()
        existing = groups(conn)
        by_name = {g["name"].casefold(): g["id"] for g in existing}
        mapped = {}
        for group in legacy_groups:
            gid = by_name.get(group["name"].casefold(), group["id"])
            mapped[group["id"]] = gid
            if all(g["id"] != gid for g in existing):
                existing.append(group)
                by_name[group["name"].casefold()] = gid
        save_groups(conn, existing)
        for row in rows:
            row["group_ids"] = [mapped[g] for g in (row["group_ids"] or []) if g in mapped]
        state.original = {}
        save_entries(state, rows)
        promote(conn, [r["symbol"] for r in reversed(rows)])

