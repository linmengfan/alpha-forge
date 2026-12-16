"""Resolve tickflow/alpha_forge relation names for shared vs standalone installs.

AF_SCHEMA_MODE=standalone (default): public.af_<table>
AF_SCHEMA_MODE=shared: tickflow.<table> / alpha_forge.<table> (Java 共库现网)
"""
from __future__ import annotations

import os
import re
from contextlib import contextmanager

from psycopg import sql

# Historical tickflow relations (tables + views).
TICKFLOW = frozenset({
    "file_state", "daily_extra", "instrument_extra", "enriched_bar",
    "minute_bar", "adjustment_factor", "financial_report", "depth_snapshot",
    "extension_record", "research_result", "pool_member", "market_indicator",
    "watchlist_entry", "ashare_sync_run",
    "java_close", "stock_industry", "industry_flow", "stock_flow",
    "stock_daily", "stock_master",
})

# Historical alpha_forge relations (tables + sequences).
ALPHA_FORGE = frozenset({
    "research_skill", "research_skill_artifact", "trend_job", "agent_step_event",
    "trend_research_record", "trend_review_run", "trend_research_batch",
    "trend_skill_use", "trend_batch_review", "trend_skill_feedback",
    "watch_group", "watch_detail", "watch_member", "watch_migration",
    "watch_position",
})

_ALL = TICKFLOW | ALPHA_FORGE

_SCHEMA_CREATE = re.compile(
    r"CREATE\s+SCHEMA\s+IF\s+NOT\s+EXISTS\s+(?:tickflow|alpha_forge)\b[^;]*;",
    re.IGNORECASE,
)
_QUALIFIED = re.compile(r"\b(tickflow|alpha_forge)\.([A-Za-z_][A-Za-z0-9_]*)")


def schema_mode() -> str:
    raw = (os.environ.get("AF_SCHEMA_MODE") or "standalone").strip().lower()
    return "shared" if raw == "shared" else "standalone"


def is_shared() -> bool:
    return schema_mode() == "shared"


def is_standalone() -> bool:
    return not is_shared()


def t(name: str) -> str:
    """SQL relation reference suitable for interpolation into query text."""
    if name not in _ALL:
        raise KeyError(f"unknown relation: {name}")
    if is_shared():
        schema = "alpha_forge" if name in ALPHA_FORGE else "tickflow"
        return f"{schema}.{name}"
    return f"af_{name}"


def seq(name: str) -> str:
    """Sequence reference for nextval(...)."""
    return t(name)


def ident(name: str) -> sql.Composable:
    """psycopg Identifier for COPY / dynamic SQL."""
    if name not in _ALL:
        raise KeyError(f"unknown relation: {name}")
    if is_shared():
        schema = "alpha_forge" if name in ALPHA_FORGE else "tickflow"
        return sql.Identifier(schema, name)
    return sql.Identifier(f"af_{name}")


def rewrite_shared_sql(text: str) -> str:
    """Rewrite a shared-mode SQL string to the active mode (no-op when shared)."""
    if is_shared() or not isinstance(text, str):
        return text
    if "tickflow." not in text and "alpha_forge." not in text:
        return text
    return _QUALIFIED.sub(lambda m: f"af_{m.group(2)}", text)


def apply_ddl(text: str) -> str:
    """Rewrite shared-schema DDL for the active mode."""
    if is_shared():
        return text
    out = _SCHEMA_CREATE.sub("", text)
    return rewrite_shared_sql(out)


def _rewrite_query(query):
    if isinstance(query, str):
        return rewrite_shared_sql(query)
    return query


class RewritingCursor:
    __slots__ = ("_cur",)

    def __init__(self, cur):
        self._cur = cur

    def execute(self, query, params=None, **kwargs):
        query = _rewrite_query(query)
        if params is None:
            return self._cur.execute(query, **kwargs)
        return self._cur.execute(query, params, **kwargs)

    def executemany(self, query, params_seq, **kwargs):
        return self._cur.executemany(_rewrite_query(query), params_seq, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cur, name)

    def __iter__(self):
        return iter(self._cur)

    def __next__(self):
        return next(self._cur)

    def __enter__(self):
        self._cur.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cur.__exit__(*exc)


class RewritingConnection:
    """Wrap psycopg connection so shared-schema SQL works in standalone mode."""

    __slots__ = ("_conn",)

    def __init__(self, conn):
        self._conn = conn

    def execute(self, query, params=None, **kwargs):
        query = _rewrite_query(query)
        if params is None:
            return self._conn.execute(query, **kwargs)
        return self._conn.execute(query, params, **kwargs)

    def cursor(self, *args, **kwargs):
        return RewritingCursor(self._conn.cursor(*args, **kwargs))

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)

    @contextmanager
    def transaction(self):
        with self._conn.transaction():
            yield

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        if name == "_conn" or name in type(self).__slots__:
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)
