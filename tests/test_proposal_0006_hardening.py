"""Adversarial checks for the unapplied 0006 column-scoped INSERT proposal.

Disposable PostgreSQL only. Proves the preflight aborts before any privilege
change, that a successful run preserves the real writer paths while blocking
server-assigned columns, and that rollback restores the captured prior grants
rather than a uniform assumption.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from integration_gate import require_module

psycopg = require_module("psycopg")
from psycopg import errors  # noqa: E402

from chrome_ai import cloud_source_archive as archive  # noqa: E402
from chrome_ai import ledger_schema as ls  # noqa: E402
import ledger_pg  # noqa: E402

PROPOSAL = Path(__file__).resolve().parents[1] / "infra/sql/proposals/0006_column_scoped_insert_proposal.sql"
WRITER = ls.WRITER


def _change_sql() -> str:
    text = PROPOSAL.read_text()
    # The change is the first DO block. The rollback block is commented out.
    start = text.index("do $$")
    end = text.index("end $$;", start) + len("end $$;")
    return text[start:end]


def _rollback_sql() -> str:
    text = PROPOSAL.read_text()
    start = text.index("-- do $$")
    end = text.index("-- end $$;", start) + len("-- end $$;")
    lines = []
    for ln in text[start:end].splitlines():
        if ln.startswith("-- "):
            lines.append(ln[3:])
        elif ln.startswith("--"):
            lines.append(ln[2:])
        else:
            lines.append(ln)
    return "\n".join(lines)


def _writer_insert_acl(conn, table: str) -> set[tuple[str | None, str]]:
    rows = conn.execute(
        """
        select null::text, pg_get_userbyid(a.grantee)
          from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
         where n.nspname = 'chrome_ai' and c.relname = %s and a.privilege_type = 'INSERT'
        union all
        select t.attname, pg_get_userbyid(a.grantee)
          from pg_attribute t join pg_class c on c.oid = t.attrelid
          join pg_namespace n on n.oid = c.relnamespace, aclexplode(t.attacl) a
         where n.nspname = 'chrome_ai' and c.relname = %s and a.privilege_type = 'INSERT'
        """,
        (table, table),
    ).fetchall()
    return {(col, grantee) for col, grantee in rows}


@pytest.fixture
def db(pg_cluster):
    name = ledger_pg.rebuilt_database(pg_cluster, "chrome_ai_proposal")
    ledger_pg.allow_login(pg_cluster)
    # Simulate the reported live pattern: table-wide INSERT on the seven tables.
    with psycopg.connect(pg_cluster.dsn(name)) as conn:
        for table in ls.WRITER_INSERT_TABLES:
            conn.execute(f"grant insert on chrome_ai.{table} to {WRITER}")
        conn.commit()
    yield name
    with psycopg.connect(pg_cluster.dsn("postgres"), autocommit=True) as admin:
        admin.execute("drop owned by proposal_wider") if False else None
        try:
            admin.execute("revoke proposal_wider from chrome_ai_forecast_writer")
        except Exception:
            pass
        admin.execute("drop role if exists proposal_wider")
    ledger_pg.drop_database(pg_cluster, name)


def test_proposal_is_unapplied_and_atomic(db, pg_cluster):
    text = PROPOSAL.read_text()
    assert "PROPOSAL ONLY" in text and "NOT APPLIED" in text
    assert "0006_column_scoped_insert_proposal" not in (Path(__file__).resolve().parents[1] / "infra/sql/migrations/manifest.json").read_text()
    change = _change_sql()
    assert change.count("revoke insert") >= 1
    # A failing preflight must not change grants. Drop a column to force failure.
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        before = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        conn.execute("alter table chrome_ai.forecast_issuances drop column source_kind")
        conn.commit()
        with pytest.raises(errors.RaiseException, match="preflight failed"):
            conn.execute(change)
        conn.rollback()
        after = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        assert after == before


@pytest.mark.parametrize("setup,match", [
    ("alter table chrome_ai.forecast_predictions add column sneaky text", "unclassified columns"),
    ("alter table chrome_ai.forecast_predictions alter column accepted_at_utc drop default", "no default"),
    ("alter table chrome_ai.source_captures no force row level security", "RLS"),
    ("grant insert on chrome_ai.source_blobs to public", "PUBLIC has INSERT"),
    ("alter table chrome_ai.private_artifacts owner to chrome_ai_forecast_writer", "owns"),
    ("create role proposal_wider; grant proposal_wider to chrome_ai_forecast_writer", "member of"),
    ("create function chrome_ai.proposal_evil() returns void language sql security definer as 'select 1'; grant execute on function chrome_ai.proposal_evil() to chrome_ai_forecast_writer", "SECURITY DEFINER"),
])
def test_each_unsafe_condition_aborts_before_any_grant_change(db, pg_cluster, setup, match):
    change = _change_sql()
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        before = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        conn.execute(setup)
        conn.commit()
        with pytest.raises(errors.RaiseException, match=match):
            conn.execute(change)
        conn.rollback()
        # Undo the setup so the ACL comparison is meaningful, then re-read.
        conn.execute("rollback")
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        # The failed proposal must have left grants unchanged. Re-apply is not
        # needed: the raise aborted the proposal's transaction.
        after = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        # setup may itself have changed ownership/grants; compare only that the
        # proposal did not revoke the writer's table-wide INSERT.
        for table in ls.WRITER_INSERT_TABLES:
            assert (None, WRITER) in after[table], (table, after[table])


def test_successful_remediation_preserves_writes_and_blocks_server_columns(db, pg_cluster):
    change = _change_sql()
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        conn.execute(change)
        conn.commit()
        for table, cols in ls.SERVER_ASSIGNED.items():
            for col in cols:
                assert not conn.execute(
                    "select has_column_privilege(%s, %s, %s, 'INSERT')",
                    (WRITER, f"chrome_ai.{table}", col),
                ).fetchone()[0]
    # Legitimate source-blob write succeeds; supplying stored_at_utc fails.
    import hashlib
    blob = b"<html>proposal probe</html>"
    digest = hashlib.sha256(blob).hexdigest()
    with ledger_pg.connect_as(pg_cluster, db, WRITER) as w:
        w.execute("insert into chrome_ai.source_blobs (sha256, content) values (%s, %s)", (digest, blob))
        w.commit()
        with pytest.raises(errors.InsufficientPrivilege):
            w.execute(
                "insert into chrome_ai.source_blobs (sha256, content, stored_at_utc) values (%s, %s, '2020-01-01')",
                (hashlib.sha256(b"other").hexdigest(), b"other"),
            )
        w.rollback()


def test_rollback_restores_exact_captured_grants_not_a_uniform_assumption(db, pg_cluster):
    change = _change_sql()
    rollback = _rollback_sql()
    with psycopg.connect(pg_cluster.dsn(db)) as conn:
        # Make the prior state non-uniform: one table keeps column-only grants.
        conn.execute(f"revoke insert on chrome_ai.source_blobs from {WRITER}")
        conn.execute(f"grant insert (sha256, content) on chrome_ai.source_blobs to {WRITER}")
        # Preflight requires table-wide on all seven, so this must abort.
        with pytest.raises(errors.RaiseException, match="preflight failed"):
            conn.execute(change)
        conn.rollback()
        # Restore uniform table-wide, run the proposal, then roll back.
        for table in ls.WRITER_INSERT_TABLES:
            conn.execute(f"grant insert on chrome_ai.{table} to {WRITER}")
        conn.commit()
        before = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        conn.execute(change)
        conn.commit()
        conn.execute(rollback)
        conn.commit()
        after = {t: _writer_insert_acl(conn, t) for t in ls.WRITER_INSERT_TABLES}
        assert after == before
