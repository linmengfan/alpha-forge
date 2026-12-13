"""Standalone schema bootstrap helpers."""
from __future__ import annotations

import pytest

from stock_shared import schema_bootstrap


@pytest.fixture(autouse=True)
def _clear_mode(monkeypatch):
    monkeypatch.delenv("AF_SCHEMA_MODE", raising=False)
    monkeypatch.delenv("STOCK_SHARED_DSN", raising=False)
    yield


def test_script_strips_begin_commit():
    script = schema_bootstrap._script()
    assert script
    assert not script.lstrip().upper().startswith("BEGIN")
    assert not script.rstrip().upper().endswith("COMMIT;")
    assert "CREATE TABLE IF NOT EXISTS public.stock_basic" in script
    assert "CREATE TABLE IF NOT EXISTS public.af_file_state" in script
    assert "CREATE TABLE IF NOT EXISTS public.quote_source" in script


def test_statements_keep_dollar_do_block():
    script = schema_bootstrap._script()
    stmts = schema_bootstrap._statements(script)
    assert len(stmts) > 20
    do_blocks = [s for s in stmts if s.lstrip().upper().startswith("DO")]
    assert do_blocks, "expected DO $tables$ block as one statement"
    assert "FOREACH t IN ARRAY" in do_blocks[0]
    assert "af_minute_bar" in do_blocks[0] or "minute_bar" in do_blocks[0]


def test_initialize_noop_without_dsn(monkeypatch):
    monkeypatch.delenv("STOCK_SHARED_DSN", raising=False)
    schema_bootstrap.initialize()  # must not raise / connect


def test_initialize_skips_shared(monkeypatch):
    monkeypatch.setenv("STOCK_SHARED_DSN", "postgresql://x/y")
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    schema_bootstrap.initialize()  # must not connect


def test_initialize_runs_statements(monkeypatch):
    monkeypatch.setenv("STOCK_SHARED_DSN", "postgresql://x/y")
    monkeypatch.delenv("AF_SCHEMA_MODE", raising=False)
    executed: list[str] = []

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params=None, **kwargs):
            executed.append(query if isinstance(query, str) else str(query))

    monkeypatch.setattr(
        "stock_shared.storage.connect",
        lambda: FakeConn(),
    )
    schema_bootstrap.initialize()
    assert any("pg_advisory_xact_lock" in q for q in executed)
    assert any("stock_basic" in q for q in executed)
    assert any("af_file_state" in q for q in executed)
    assert sum(1 for q in executed if q.strip().upper().startswith("CREATE")) >= 10
