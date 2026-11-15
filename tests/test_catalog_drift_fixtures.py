"""Disposable PostgreSQL fixtures for realistic catalog drift.

Each fixture introduces one discrepancy. The CLI must report it and must not
return pass when required catalog objects are absent. No live connection.
"""
from __future__ import annotations

import json

import pytest

from integration_gate import require_module

psycopg = require_module("psycopg")

from chrome_ai import ledger_schema as ls  # noqa: E402
import ledger_pg  # noqa: E402


@pytest.fixture
def db(pg_cluster):
    name = ledger_pg.rebuilt_database(pg_cluster, "chrome_ai_drift")
    yield name
    with psycopg.connect(pg_cluster.dsn("postgres"), autocommit=True) as admin:
        exists = admin.execute("select 1 from pg_roles where rolname = 'drift_member'").fetchone()
        if exists:
            admin.execute("revoke drift_member from chrome_ai_forecast_writer")
            admin.execute("drop role drift_member")
    ledger_pg.drop_database(pg_cluster, name)


def _run(monkeypatch, capsys, pg_cluster, name, command):
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(name))
    code = ls.main([command, "--dsn-env", "X_DSN"])
    return code, json.loads(capsys.readouterr().out)


# Structural drift must fail diff-expected. Security-relevant drift must also fail verify-security.
STRUCTURAL = [
    ("alter table chrome_ai.forecast_predictions alter column predicted_retained_chinook_cpue type numeric", "columns", False),
    ("alter table chrome_ai.forecast_issuances alter column source_kind set default 'other'", "columns", False),
    ("alter table chrome_ai.source_blobs alter column byte_count drop expression", "columns", False),
    ("alter table chrome_ai.forecast_predictions drop constraint forecast_predictions_predicted_retained_chinook_cpue_check", "constraints", False),
]
SECURITY = [
    ("grant insert on chrome_ai.forecast_issuances to chrome_ai_forecast_writer", "table_acl", True),
    ("create role drift_member; grant drift_member to chrome_ai_forecast_writer", "role_memberships", True),
    ("alter table chrome_ai.source_captures no force row level security", "tables", True),
    ("create function chrome_ai.drift_evil() returns void language sql security definer as 'select 1'", "functions", True),
]

@pytest.mark.parametrize("statement,section,security", STRUCTURAL + SECURITY)
def test_each_drift_is_reported_and_does_not_pass(db, pg_cluster, monkeypatch, capsys, statement, section, security):
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        conn.execute(statement)
        conn.commit()
    code, body = _run(monkeypatch, capsys, pg_cluster, db, "diff-expected")
    assert code == 1 and body["identical"] is False
    assert any(d["section"] == section for d in body["differences"]), body
    if security:
        code, body = _run(monkeypatch, capsys, pg_cluster, db, "verify-security")
        assert code == 1 and body["status"] == "fail"


def test_missing_schema_is_incomplete_and_does_not_pass(pg_cluster, monkeypatch, capsys):
    name = ledger_pg.new_database(pg_cluster, "chrome_ai_empty")
    try:
        code, body = _run(monkeypatch, capsys, pg_cluster, name, "diff-expected")
        assert code == 1 and body["identical"] is False and body["incomplete"]
        code, body = _run(monkeypatch, capsys, pg_cluster, name, "verify-security")
        assert code == 1 and body["status"] == "fail" and body["incomplete"]
    finally:
        ledger_pg.drop_database(pg_cluster, name)


def test_connection_error_does_not_print_the_dsn(monkeypatch, capsys):
    monkeypatch.setenv("X_DSN", "postgresql://secret-user:secret-pass@127.0.0.1:1/no_such_db")
    code = ls.main(["fingerprint", "--dsn-env", "X_DSN"])
    err = capsys.readouterr().err
    assert code == 2
    assert "secret-pass" not in err and "secret-user" not in err


def test_fingerprint_output_is_the_hash_only(db, pg_cluster, monkeypatch, capsys):
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(db))
    assert ls.main(["fingerprint", "--dsn-env", "X_DSN"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert set(body) == {"fingerprint_sha256"}
    assert body["fingerprint_sha256"] == json.loads(ls.EXPECTED_SCHEMA.read_text())["fingerprint_sha256"]
