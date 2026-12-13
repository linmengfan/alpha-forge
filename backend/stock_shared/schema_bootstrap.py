"""Ensure required PostgreSQL relations exist at process start.

Standalone mode applies the full project DDL (CREATE IF NOT EXISTS).
Shared mode leaves Java-owned market tables alone; watch/trend still self-init.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from .db_names import is_shared

LOG = logging.getLogger(__name__)
SCHEMA = Path(__file__).with_name("standalone_schema.sql")
_LOCK_KEY = 6712053040
_BEGIN = re.compile(r"(?im)^\s*BEGIN\s*;\s*")
_COMMIT = re.compile(r"(?im)^\s*COMMIT\s*;\s*$")


def _script() -> str:
    raw = SCHEMA.read_text(encoding="utf-8")
    raw = _BEGIN.sub("", raw, count=1)
    raw = _COMMIT.sub("", raw)
    return raw.strip()


def _statements(script: str) -> list[str]:
    """Split SQL on semicolons, respecting quotes and $tag$ dollar quotes."""
    out: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(script)
    in_single = False
    dollar: str | None = None
    while i < n:
        ch = script[i]
        if dollar is not None:
            if script.startswith(dollar, i):
                buf.append(dollar)
                i += len(dollar)
                dollar = None
                continue
            buf.append(ch)
            i += 1
            continue
        if in_single:
            buf.append(ch)
            i += 1
            if ch == "'" and i < n and script[i] == "'":
                buf.append("'")
                i += 1
            elif ch == "'":
                in_single = False
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == "$":
            m = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", script[i:])
            if m:
                dollar = m.group(0)
                buf.append(dollar)
                i += len(dollar)
                continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def initialize() -> None:
    if not os.environ.get("STOCK_SHARED_DSN"):
        return
    if is_shared():
        LOG.info("AF_SCHEMA_MODE=shared; skip standalone market DDL")
        return
    sql = _script()
    if not sql:
        raise RuntimeError(f"empty schema script: {SCHEMA}")
    stmts = _statements(sql)
    if not stmts:
        raise RuntimeError(f"no statements in schema script: {SCHEMA}")
    # Lazy import: avoid pulling polars when only validating DDL helpers.
    from .storage import connect

    with connect() as conn:
        conn.execute(f"SELECT pg_advisory_xact_lock({_LOCK_KEY})")
        for stmt in stmts:
            try:
                conn.execute(stmt)
            except Exception:
                LOG.exception("standalone DDL failed on statement: %s", stmt[:200])
                raise
    LOG.info("standalone schema ensured (%s statements from %s)", len(stmts), SCHEMA.name)
