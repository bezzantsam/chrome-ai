"""Disposable staging rehearsal for the documented catalog-review differences.

Reproduces the *reported* live pattern (table-wide INSERT on the seven writable
tables) on a throwaway cluster and proves fingerprint / diff-expected /
verify-security detect it. This is a simulation. It is not the production
fingerprint and it does not contact Supabase.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from integration_gate import require_module

psycopg = require_module("psycopg")
from psycopg import errors  # noqa: E402

from chrome_ai import ledger_schema as ls  # noqa: E402
import ledger_pg  # noqa: E402

WRITER = ls.WRITER


@pytest.fixture
def db(pg_cluster):
    name = ledger_pg.rebuilt_database(pg_cluster, "chrome_ai_staging")
    ledger_pg.allow_login(pg_cluster)
    yield name
    ledger_pg.drop_database(pg_cluster, name)


def test_reconstructed_schema_matches_expected_fingerprint_offline(db, pg_cluster):
    """What can be verified without a live connection: the migrations rebuild to the pinned fingerprint."""
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        assert ls.fingerprint(ls.catalog(conn)) == json.loads(ls.EXPECTED_SCHEMA.read_text())["fingerprint_sha256"]
        assert ls.security_violations(conn) == []


def test_cli_commands_refuse_without_a_dsn_and_work_against_a_disposable_one(db, pg_cluster, monkeypatch, capsys):
    monkeypatch.delenv("CHROME_AI_SCHEMA_DSN", raising=False)
    assert ls.main(["fingerprint"]) == 2
    assert ls.main(["diff-expected"]) == 2
    assert ls.main(["verify-security"]) == 2
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(db))
    assert ls.main(["fingerprint", "--dsn-env", "X_DSN"]) == 0
    assert ls.main(["diff-expected", "--dsn-env", "X_DSN"]) == 0
    assert ls.main(["verify-security", "--dsn-env", "X_DSN"]) == 0
    # These three commands are read-only. A live run still needs a separately authorized session-pooler login.
    assert "CHROME_AI_SCHEMA_DSN" in (ls.ROOT / "docs/DB_REPRODUCIBILITY.md").read_text()


def test_simulated_catalog_review_difference_is_detected_and_is_not_the_production_fingerprint(db, pg_cluster, monkeypatch, capsys):
    """Apply the documented table-wide INSERT pattern. Prove the tools flag it. Do not call this the live fingerprint."""
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        for table in ls.WRITER_INSERT_TABLES:
            conn.execute(f"grant insert on chrome_ai.{table} to {WRITER}")
        conn.commit()
        simulated = ls.fingerprint(ls.catalog(conn))
    expected = json.loads(ls.EXPECTED_SCHEMA.read_text())["fingerprint_sha256"]
    assert simulated != expected  # the simulation differs; it is not a claim about production
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(db))
    assert ls.main(["diff-expected", "--dsn-env", "X_DSN"]) == 1
    body = json.loads(capsys.readouterr().out)
    assert body["identical"] is False
    assert any(d["section"] == "table_acl" for d in body["differences"])
    assert ls.main(["verify-security", "--dsn-env", "X_DSN"]) == 1
    violations = json.loads(capsys.readouterr().out)["violations"]
    flagged = {v["detail"] for v in violations if v["code"] == "writer_can_set_server_assigned_column"}
    expected_flags = {f"{WRITER} can INSERT {table}.{col}" for table, cols in ls.SERVER_ASSIGNED.items() for col in cols}
    assert flagged == expected_flags


def test_column_scoped_grants_reject_protected_columns_on_all_seven(db, pg_cluster):
    """On every writable table, naming a server-assigned column is denied. Legitimate writes are covered by the application-path test."""
    with ledger_pg.connect_as(pg_cluster, db, WRITER) as w:
        for table, cols in ls.SERVER_ASSIGNED.items():
            for col in cols:
                with pytest.raises((errors.InsufficientPrivilege, errors.GeneratedAlways)):
                    w.execute(f"insert into chrome_ai.{table} ({col}) values (null)")
                w.rollback()
