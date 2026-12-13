"""AF_SCHEMA_MODE table-name resolution."""
from __future__ import annotations

import pytest

from stock_shared import db_names


@pytest.fixture(autouse=True)
def _clear_mode(monkeypatch):
    monkeypatch.delenv("AF_SCHEMA_MODE", raising=False)
    yield
    monkeypatch.delenv("AF_SCHEMA_MODE", raising=False)


def test_default_standalone(monkeypatch):
    monkeypatch.delenv("AF_SCHEMA_MODE", raising=False)
    assert db_names.schema_mode() == "standalone"
    assert db_names.t("trend_job") == "af_trend_job"
    assert db_names.t("file_state") == "af_file_state"
    assert db_names.t("java_close") == "af_java_close"
    assert db_names.seq("watch_position") == "af_watch_position"


def test_shared_mode(monkeypatch):
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    assert db_names.t("trend_job") == "alpha_forge.trend_job"
    assert db_names.t("file_state") == "tickflow.file_state"
    assert db_names.t("stock_industry") == "tickflow.stock_industry"
    assert db_names.seq("watch_position") == "alpha_forge.watch_position"


def test_rewrite_shared_sql(monkeypatch):
    monkeypatch.setenv("AF_SCHEMA_MODE", "standalone")
    sql = "SELECT * FROM alpha_forge.trend_job j JOIN tickflow.ashare_sync_run r ON true"
    assert db_names.rewrite_shared_sql(sql) == (
        "SELECT * FROM af_trend_job j JOIN af_ashare_sync_run r ON true"
    )
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    assert db_names.rewrite_shared_sql(sql) == sql


def test_apply_ddl_strips_schema_create(monkeypatch):
    monkeypatch.setenv("AF_SCHEMA_MODE", "standalone")
    ddl = """
    CREATE SCHEMA IF NOT EXISTS alpha_forge AUTHORIZATION tf_market_app;
    CREATE TABLE IF NOT EXISTS alpha_forge.watch_group (id text PRIMARY KEY);
    """
    out = db_names.apply_ddl(ddl)
    assert "CREATE SCHEMA" not in out.upper()
    assert "af_watch_group" in out
    assert "alpha_forge." not in out


def test_unknown_relation():
    with pytest.raises(KeyError):
        db_names.t("not_a_real_table")


def test_ident_composable(monkeypatch):
    from psycopg import sql as psql

    monkeypatch.setenv("AF_SCHEMA_MODE", "standalone")
    assert isinstance(db_names.ident("daily_extra"), psql.Composable)
    monkeypatch.setenv("AF_SCHEMA_MODE", "shared")
    assert isinstance(db_names.ident("daily_extra"), psql.Composable)


def test_rewriting_connection_forwards_autocommit():
    class FakeConn:
        def __init__(self):
            self.autocommit = False

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    raw = FakeConn()
    wrapped = db_names.RewritingConnection(raw)
    wrapped.autocommit = True
    assert raw.autocommit is True
    assert wrapped.autocommit is True
