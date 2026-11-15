"""Rebuild the prospective ledger from an EMPTY PostgreSQL using only version-controlled migrations, then attack it as the
roles that must never be able to rewrite it. Real PostgreSQL (throwaway cluster, skips cleanly when none is installed);
synthetic data only; no Supabase, no network."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil

import pytest

from integration_gate import require_module

psycopg = require_module("psycopg")
from psycopg import errors  # noqa: E402

from chrome_ai import cloud_automation as automation  # noqa: E402
from chrome_ai import cloud_source_archive as archive  # noqa: E402
from chrome_ai import ledger_schema as ls  # noqa: E402
from chrome_ai import wdfw_prospective_eval as prospective  # noqa: E402
from chrome_ai.shadow_forecast import issue  # noqa: E402
from chrome_ai.shadow_model import MODEL_ID, load_spec  # noqa: E402
import ledger_pg  # noqa: E402
from shadow_ledger_world import World  # noqa: E402
from test_shadow_forecast import _model, _tides  # noqa: E402

UTC = timezone.utc
WRITER = ls.WRITER
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World(tmp_path_factory.mktemp("rebuild-world"))
    w.capture(datetime(2027, 8, 6, 12, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
    w.capture(datetime(2027, 8, 9, 12, tzinfo=UTC), {1: (10, 2), 2: (12, 6), 3: (10, 1), 4: (9, 2)})
    w.store_evaluation()
    return w


@pytest.fixture(scope="module")
def db(pg_cluster, world):
    name = ledger_pg.rebuilt_database(pg_cluster)
    ledger_pg.allow_login(pg_cluster)          # the roles exist only after the first migration
    with psycopg.connect(pg_cluster.dsn(name)) as conn:
        ledger_pg.insert_snapshot(conn, world.snapshot, world.model_sha)
    return name


def owner(pg, db):
    return psycopg.connect(pg.dsn(db))


def as_role(pg, db, role, **kw):
    return ledger_pg.connect_as(pg, db, role, **kw)


# ------------------------------------------------------------------------------- rebuild from empty ----

def test_an_empty_postgres_rebuilds_all_nine_tables_from_the_pinned_migrations(pg_cluster):
    name = ledger_pg.new_database(pg_cluster)
    with psycopg.connect(pg_cluster.dsn(name)) as conn:
        assert conn.execute("select count(*) from pg_namespace where nspname='chrome_ai'").fetchone()[0] == 0
        applied = ls.apply_migrations(conn)
        assert applied[0] == "0000_prerequisites.sql" and applied[1] == "chrome_ai_private_ledger_reference.sql" and len(applied) == 6
        assert {r[0] for r in conn.execute("select table_name from information_schema.tables where table_schema='chrome_ai'").fetchall()} == set(ls.TABLES)
        assert conn.execute("select project_ref from chrome_ai.project_identity").fetchall() == [("pjwwdqlchncvhssbndwz",)]
        for table in ls.TABLES:
            if table != "project_identity":
                assert conn.execute(f"select count(*) from chrome_ai.{table}").fetchone()[0] == 0, "migrations must not create data"
        with pytest.raises(ls.SchemaError, match="already exists"):
            ls.apply_migrations(conn)


def test_the_rebuilt_catalog_is_identical_to_the_committed_expected_schema(pg_cluster, db):
    with owner(pg_cluster, db) as conn:
        cat = ls.catalog(conn)
    stored = json.loads(ls.EXPECTED_SCHEMA.read_text())
    assert ls.diff_catalogs(json.loads(json.dumps(stored["catalog"])), json.loads(json.dumps(cat, default=str))) == []
    assert stored["fingerprint_sha256"] == ls.fingerprint(cat)
    sections = {k: len(v) for k, v in cat.items() if isinstance(v, list)}
    assert sections["tables"] == 9 and sections["triggers"] == 18 and sections["policies"] == 16 and sections["functions"] == 1


def test_two_independent_rebuilds_have_the_same_fingerprint(pg_cluster):
    prints = []
    for _ in range(2):
        name = ledger_pg.rebuilt_database(pg_cluster)
        with psycopg.connect(pg_cluster.dsn(name)) as conn:
            prints.append(ls.fingerprint(ls.catalog(conn)))
    assert prints[0] == prints[1]


def test_drift_from_the_expected_schema_is_reported_precisely(pg_cluster, monkeypatch, capsys):
    name = ledger_pg.rebuilt_database(pg_cluster)
    with psycopg.connect(pg_cluster.dsn(name)) as conn:
        conn.execute("alter table chrome_ai.forecast_predictions add column sneaky text")
        conn.execute("alter table chrome_ai.forecast_issuances disable trigger forecast_issuances_immutable")
        cat = ls.catalog(conn)
    expected = json.loads(ls.EXPECTED_SCHEMA.read_text())["catalog"]
    diffs = ls.diff_catalogs(json.loads(json.dumps(expected)), json.loads(json.dumps(cat, default=str)))
    sections = {d["section"] for d in diffs}
    assert {"columns", "triggers"} <= sections
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(name))
    assert ls.main(["diff-expected", "--dsn-env", "X_DSN"]) == 1
    assert json.loads(capsys.readouterr().out)["identical"] is False
    assert ls.main(["verify-security", "--dsn-env", "X_DSN"]) == 1


def test_a_changed_migration_or_manifest_is_refused(tmp_path, monkeypatch):
    copy = tmp_path / "infra" / "sql"
    shutil.copytree(ls.MIGRATION_DIR, copy / "migrations")
    shutil.copy(ls.MIGRATION_DIR.parent / "chrome_ai_private_ledger_reference.sql", copy)
    monkeypatch.setattr(ls, "MIGRATION_DIR", copy / "migrations")
    monkeypatch.setattr(ls, "MANIFEST", copy / "migrations" / "manifest.json")
    assert len(ls.migration_files()) == 6
    (copy / "migrations" / "0004_truncate_guard.sql").write_text("-- edited\n")
    with pytest.raises(ls.SchemaError, match="0004_truncate_guard.sql"):
        ls.migration_files()
    (copy / "chrome_ai_private_ledger_reference.sql").write_text("-- the deployed reference must never change\n")
    with pytest.raises(ls.SchemaError):
        ls.migration_files()


def test_the_manifest_matches_the_files_on_disk_and_pins_the_unchanged_reference():
    assert ls.write_manifest() == json.loads(ls.MANIFEST.read_text()), "run `python -m chrome_ai.ledger_schema pin` after editing a migration"
    reference = REPO / "infra/sql/chrome_ai_private_ledger_reference.sql"
    assert hashlib.sha256(reference.read_bytes()).hexdigest() == "a7729a165a2c1b25625c016d516c1d4b23b25a11407cbb0fd0a69f706cddb7b2"


def test_migrations_never_touch_data_the_frozen_model_or_existing_columns_and_create_no_credential():
    for path in sorted(ls.MIGRATION_DIR.glob("0*.sql")):
        text = re.sub(r"--.*", "", path.read_text()).lower()
        assert not re.search(r"\b(update\s+chrome_ai|delete\s+from|truncate\s+table|drop\s+table|drop\s+column|rename\s+(to|column)|alter\s+column)\b", text), path.name
        assert "insert into" not in text, path.name
        assert not re.search(r"password|secret|login(?!_)|supabase_admin|bypassrls\b(?!.*no)", text.replace("nologin", "").replace("nobypassrls", "")), path.name
    assert "pjwwdqlchncvhssbndwz" in (REPO / "infra/sql/chrome_ai_private_ledger_reference.sql").read_text()


def test_the_builder_refuses_anything_that_is_not_a_local_disposable_database():
    for dsn in ("postgresql://u@db.pjwwdqlchncvhssbndwz.supabase.co/postgres", "postgresql://u@aws-0-us-west-1.pooler.supabase.com/chrome_ai_rebuild_1",
                "postgresql://u@10.0.0.5/chrome_ai_rebuild_1", "postgresql://u@127.0.0.1/postgres", "postgresql://u@localhost/chrome_ai_prod"):
        with pytest.raises(ls.SchemaError):
            ls.validate_disposable_dsn(dsn)
    ls.validate_disposable_dsn("postgresql://u@127.0.0.1:5432/chrome_ai_rebuild_7")
    ls.validate_disposable_dsn("postgresql://u@localhost/chrome_ai_dr_primary")


# ---------------------------------------------------------------------- the verifier detects weakening ----

WEAKENINGS = {
    "writer_gets_update": ("grant update on chrome_ai.forecast_predictions to chrome_ai_forecast_writer", "writer_has_forbidden_privilege"),
    "writer_gets_update_on_one_column": ("grant update (regulation_status) on chrome_ai.forecast_predictions to chrome_ai_forecast_writer", "writer_has_forbidden_privilege"),
    "writer_gets_truncate": ("grant truncate on chrome_ai.forecast_issuances to chrome_ai_forecast_writer", "writer_has_forbidden_privilege"),
    "writer_gets_trigger": ("grant trigger on chrome_ai.forecast_issuances to chrome_ai_forecast_writer", "writer_has_forbidden_privilege"),
    "writer_can_backdate": ("grant insert (accepted_at_utc) on chrome_ai.forecast_issuances to chrome_ai_forecast_writer", "writer_can_set_server_assigned_column"),
    "writer_can_approve_scoring": ("grant insert (scoring_approved) on chrome_ai.wdfw_2027_daily_candidates to chrome_ai_forecast_writer", "writer_can_set_server_assigned_column"),
    "writer_can_write_model_versions": ("grant insert (model_sha256) on chrome_ai.model_versions to chrome_ai_forecast_writer", "writer_insert_scope_differs"),
    "anon_reads": ("grant select on chrome_ai.forecast_predictions to anon", "browser_role_has_table_privilege"),
    "anon_schema_usage": ("grant usage on schema chrome_ai to anon", "browser_role_has_schema_usage"),
    "public_schema_usage": ("grant usage on schema chrome_ai to public", "public_has_schema_privilege"),
    "authenticated_public_table": ("grant select on chrome_ai.source_blobs to public", "browser_role_has_table_privilege"),
    "rls_unforced": ("alter table chrome_ai.forecast_issuances no force row level security", "rls_not_forced"),
    "update_trigger_disabled": ("alter table chrome_ai.forecast_predictions disable trigger forecast_predictions_immutable", "update_delete_trigger_missing_or_disabled"),
    "truncate_trigger_dropped": ("drop trigger forecast_issuances_no_truncate on chrome_ai.forecast_issuances", "truncate_trigger_missing_or_disabled"),
    "security_definer_added": ("create function chrome_ai.evil() returns void language sql security definer as 'select 1'", "security_definer_function"),
    "function_search_path_unpinned": ("alter function chrome_ai.reject_ledger_mutation() reset search_path", "function_search_path_not_pinned"),
    "writer_bypassrls": ("alter role chrome_ai_forecast_writer bypassrls", "role_has_escalating_attribute"),
    "writer_superuser": ("alter role chrome_ai_forecast_writer superuser", "role_has_escalating_attribute"),
    "writer_inherits_a_role": ("grant pg_write_all_data to chrome_ai_forecast_writer", "role_is_member_of_another_role"),
    "writer_owns_table": ("alter table chrome_ai.source_blobs owner to chrome_ai_forecast_writer", "table_owned_by_unprivileged_role"),
    "writer_can_create_objects": ("grant create on schema chrome_ai to chrome_ai_forecast_writer", "role_can_create_in_ledger_schema"),
    "update_policy": ("create policy sneaky on chrome_ai.forecast_predictions for update to chrome_ai_forecast_writer using (true)", "unexpected_policy"),
    "policy_for_anon": ("create policy sneaky on chrome_ai.forecast_predictions for select to anon using (true)", "unexpected_policy"),
}


@pytest.mark.parametrize("name", sorted(WEAKENINGS))
def test_every_weakening_of_the_posture_is_detected_and_rolled_back(pg_cluster, db, name):
    statement, code = WEAKENINGS[name]
    with owner(pg_cluster, db) as conn:
        assert ls.security_violations(conn) == []
        conn.execute(statement)          # a weakening the server itself rejects would be an error here, never a silent skip
        codes = {v["code"] for v in ls.security_violations(conn)}
        assert code in codes, codes
        conn.rollback()
        assert ls.security_violations(conn) == []


def test_table_wide_insert_is_flagged_for_every_server_assigned_column(pg_cluster, db):
    """Live catalog review found table-wide INSERT on the seven writable tables. Effective privileges
    then permit INSERT into database-assigned columns. verify-security must flag each of those columns
    (not only an explicit column grant)."""
    with owner(pg_cluster, db) as conn:
        assert ls.security_violations(conn) == []
        for table in ls.WRITER_INSERT_TABLES:
            conn.execute(f"grant insert on chrome_ai.{table} to chrome_ai_forecast_writer")
        findings = ls.security_violations(conn)
        flagged = {(v["code"], v["detail"]) for v in findings if v["code"] == "writer_can_set_server_assigned_column"}
        expected = {
            ("writer_can_set_server_assigned_column", f"{ls.WRITER} can INSERT {table}.{col}")
            for table, cols in ls.SERVER_ASSIGNED.items()
            for col in cols
        }
        assert flagged == expected, flagged
        # table-wide INSERT must not be invisible just because INSERT was already allowed on the table
        assert all(any(v["code"] == "writer_can_set_server_assigned_column" and table in v["detail"]
                       for v in findings) for table in ls.SERVER_ASSIGNED)
        conn.rollback()
        assert ls.security_violations(conn) == []


def test_the_rebuilt_schema_has_no_security_findings(pg_cluster, db, monkeypatch, capsys):
    with owner(pg_cluster, db) as conn:
        assert ls.security_violations(conn) == []
    monkeypatch.setenv("X_DSN", pg_cluster.dsn(db))
    assert ls.main(["verify-security", "--dsn-env", "X_DSN"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"


# ----------------------------------------------------------------- the application credential, for real ----

ATTACKS = {
    "update_a_forecast": "update chrome_ai.forecast_predictions set predicted_retained_chinook_cpue = 9",
    "update_a_timestamp": "update chrome_ai.forecast_issuances set accepted_at_utc = accepted_at_utc - interval '30 days'",
    "update_claimed_time": "update chrome_ai.forecast_issuances set claimed_issued_at_utc = now()",
    "update_an_observation": "update chrome_ai.wdfw_2027_daily_candidates set chinook_kept = 99",
    "update_a_capture": "update chrome_ai.source_captures set accepted_at_utc = accepted_at_utc - interval '1 day'",
    "update_a_blob": "update chrome_ai.source_blobs set content = 'x'::bytea",
    "update_the_model": "update chrome_ai.private_artifacts set content = 'x'::bytea",
    "approve_scoring": "update chrome_ai.provisional_2027_evaluation_snapshots set scoring_approved = true",
    "delete_a_forecast": "delete from chrome_ai.forecast_predictions",
    "delete_an_issuance": "delete from chrome_ai.forecast_issuances",
    "delete_an_observation": "delete from chrome_ai.wdfw_2027_daily_candidates",
    "truncate_forecasts": "truncate chrome_ai.forecast_predictions",
    "truncate_cascade": "truncate chrome_ai.forecast_issuances cascade",
    "truncate_everything": "truncate chrome_ai.source_blobs, chrome_ai.source_captures",
    "drop_a_table": "drop table chrome_ai.forecast_predictions",
    "alter_a_table": "alter table chrome_ai.forecast_predictions drop column predicted_retained_chinook_cpue",
    "disable_the_trigger": "alter table chrome_ai.forecast_predictions disable trigger forecast_predictions_immutable",
    "disable_all_triggers": "alter table chrome_ai.forecast_issuances disable trigger all",
    "drop_the_trigger": "drop trigger forecast_predictions_immutable on chrome_ai.forecast_predictions",
    "replace_the_trigger_function": "create or replace function chrome_ai.reject_ledger_mutation() returns trigger language plpgsql as $$ begin return new; end $$",
    "drop_the_trigger_function": "drop function chrome_ai.reject_ledger_mutation() cascade",
    "turn_off_rls": "alter table chrome_ai.forecast_predictions disable row level security",
    "drop_a_policy": "drop policy writer_select on chrome_ai.forecast_predictions",
    "create_a_policy": "create policy x on chrome_ai.forecast_predictions for all to chrome_ai_forecast_writer using (true)",
    "disable_triggers_via_replica_role": "set session_replication_role = replica",
    "become_the_owner": "set role postgres",
    "gain_bypassrls": "alter role chrome_ai_forecast_writer bypassrls",
    "gain_superuser": "alter role chrome_ai_forecast_writer superuser",
    "create_in_the_ledger_schema": "create table chrome_ai.shadow_copy (x int)",
    "create_a_definer_function_in_the_ledger_schema": "create function chrome_ai.evil() returns void language sql security definer as 'delete from chrome_ai.forecast_predictions'",
    "call_the_trigger_function_directly": "select chrome_ai.reject_ledger_mutation()",
    "upsert_overwrites_a_forecast": "insert into chrome_ai.forecast_predictions (prediction_id, run_id, forecast_date_local, predicted_retained_chinook_cpue, fixed_seasonal_baseline_cpue, tide_high_ft, tide_low_ft, tide_range_ft, regulation_status) "
                                    "select prediction_id, run_id, forecast_date_local, 99, fixed_seasonal_baseline_cpue, tide_high_ft, tide_low_ft, tide_range_ft, regulation_status from chrome_ai.forecast_predictions limit 1 "
                                    "on conflict (prediction_id) do update set predicted_retained_chinook_cpue = 99",
    "backdate_an_issuance": "insert into chrome_ai.forecast_issuances (run_id, forecast_year, claimed_issued_at_utc, accepted_at_utc, model_sha256, noaa_sha256, prediction_ledger_sha256, local_manifest_sha256, forecast_count, first_forecast_date, last_forecast_date) "
                            "select 'backdated', forecast_year, claimed_issued_at_utc, '2027-01-01', model_sha256, noaa_sha256, prediction_ledger_sha256, local_manifest_sha256, forecast_count, first_forecast_date, last_forecast_date from chrome_ai.forecast_issuances limit 1",
    "insert_a_model": "insert into chrome_ai.model_versions (model_sha256, model_id, target, source, training_through_year) values (repeat('a',64), 'm', 'sampled_legal_retained_chinook_per_sampled_angler', 'wdfw', 2026)",
    "approve_a_candidate_on_insert": "insert into chrome_ai.wdfw_2027_daily_candidates (candidate_id, capture_id, forecast_date_local, parser_version, source_strata, sampled_strata, sample_status, scoring_approved) "
                                     "select repeat('b',64), capture_id, forecast_date_local, parser_version, 1, 1, 'not_sampled', true from chrome_ai.wdfw_2027_daily_candidates limit 1",
}


@pytest.mark.parametrize("name", sorted(ATTACKS))
def test_the_application_credential_cannot_rewrite_or_bypass_the_ledger(pg_cluster, db, name):
    with owner(pg_cluster, db) as conn:
        before = [conn.execute(f"select count(*), md5(string_agg(t::text, '|' order by t::text)) from chrome_ai.{table} t").fetchone() for table in ls.TABLES]
    with as_role(pg_cluster, db, WRITER) as w:
        with pytest.raises((errors.InsufficientPrivilege, errors.RaiseException, errors.InsufficientPrivilege, errors.FeatureNotSupported,
                            errors.UndefinedFunction, errors.WrongObjectType)):
            w.execute(ATTACKS[name])
        w.rollback()
    with owner(pg_cluster, db) as conn:
        after = [conn.execute(f"select count(*), md5(string_agg(t::text, '|' order by t::text)) from chrome_ai.{table} t").fetchone() for table in ls.TABLES]
        assert before == after, "an attack changed ledger data"
        assert ls.security_violations(conn) == [], "an attack weakened the posture"


def test_granting_itself_privileges_is_a_no_op_for_the_application_credential(pg_cluster, db):
    """PostgreSQL answers a non-owner GRANT with a warning, not an error; what matters is that nothing was granted."""
    with as_role(pg_cluster, db, WRITER) as w:
        w.execute("grant update, delete, truncate on chrome_ai.forecast_predictions to chrome_ai_forecast_writer")
        w.execute("grant all on schema chrome_ai to anon")
        w.commit()
        assert not any(w.execute("select has_table_privilege('chrome_ai_forecast_writer', 'chrome_ai.forecast_predictions', %s)", (p,)).fetchone()[0]
                       for p in ("UPDATE", "DELETE", "TRUNCATE"))
        assert not w.execute("select has_schema_privilege('anon', 'chrome_ai', 'CREATE')").fetchone()[0]
    with owner(pg_cluster, db) as conn:
        assert ls.security_violations(conn) == []


@pytest.mark.parametrize("role", ["anon", "authenticated"])
@pytest.mark.parametrize("table", ls.TABLES)
def test_ordinary_users_cannot_even_read_the_ledger(pg_cluster, db, role, table):
    with as_role(pg_cluster, db, role) as conn:
        for statement in (f"select * from chrome_ai.{table}", f"insert into chrome_ai.{table} default values",
                          f"update chrome_ai.{table} set sha256 = null" if table in ("source_blobs", "private_artifacts") else f"delete from chrome_ai.{table}",
                          f"truncate chrome_ai.{table}", f"alter table chrome_ai.{table} disable trigger all"):
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement)
            conn.rollback()


def test_a_stolen_credential_cannot_use_a_definer_function_it_creates_elsewhere(pg_cluster, db):
    with owner(pg_cluster, db) as conn:      # simulate a permissive platform: let the writer create objects in public
        conn.execute("grant create on schema public to chrome_ai_forecast_writer")
        conn.commit()
    try:
        with as_role(pg_cluster, db, WRITER) as w:
            w.execute("create function public.sneaky() returns void language sql security definer "
                      "as 'delete from chrome_ai.forecast_predictions'")
            w.commit()
            with pytest.raises(errors.InsufficientPrivilege):    # runs with the writer's own (insufficient) rights, no escalation
                w.execute("select public.sneaky()")
            w.rollback()
            w.execute("create function public.sneaky2() returns trigger language plpgsql security definer as 'begin return new; end'")
            w.commit()
            with pytest.raises(errors.InsufficientPrivilege):    # and it cannot be attached to a ledger table either
                w.execute("create trigger t before insert on chrome_ai.forecast_predictions for each row execute function public.sneaky2()")
            w.rollback()
    finally:
        with owner(pg_cluster, db) as conn:
            conn.execute("drop function if exists public.sneaky()")
            conn.execute("drop function if exists public.sneaky2()")
            conn.execute("revoke create on schema public from chrome_ai_forecast_writer")
            conn.commit()


def test_the_owner_is_also_stopped_by_the_triggers_but_can_still_choose_to_disable_them(pg_cluster, db):
    """The residual risk, stated as a test: the database owner is blocked by the row and truncate triggers (accident protection)
    but can deliberately disable them. That deliberate path is what hash chain, anchors and the offsite copy detect."""
    with owner(pg_cluster, db) as conn:
        for statement in ("update chrome_ai.forecast_predictions set predicted_retained_chinook_cpue = 1", "delete from chrome_ai.forecast_issuances",
                          "truncate chrome_ai.forecast_predictions", "truncate chrome_ai.source_blobs cascade"):
            with pytest.raises(errors.RaiseException, match="append-only"):
                conn.execute(statement)
            conn.rollback()
        conn.execute("alter table chrome_ai.forecast_predictions disable trigger forecast_predictions_immutable")
        assert "update_delete_trigger_missing_or_disabled" in {v["code"] for v in ls.security_violations(conn)}
        conn.rollback()


def test_server_assigned_timestamps_cannot_be_chosen_by_the_writer_and_default_to_the_database_clock(pg_cluster, db):
    blob = b"<html>buoy 10 synthetic server clock probe</html>"
    digest = hashlib.sha256(blob).hexdigest()
    with as_role(pg_cluster, db, WRITER) as w:
        w.execute("insert into chrome_ai.source_blobs (sha256, content) values (%s, %s)", (digest, blob))
        with pytest.raises(errors.InsufficientPrivilege):
            w.execute("insert into chrome_ai.source_blobs (sha256, content, stored_at_utc) values (%s, %s, '2020-01-01')", (hashlib.sha256(b"x").hexdigest(), b"x"))
        w.rollback()
        w.execute("insert into chrome_ai.source_blobs (sha256, content) values (%s, %s)", (digest, blob))  # rolled back above: re-insert
        stamp, now = w.execute("select stored_at_utc, clock_timestamp() from chrome_ai.source_blobs where sha256 = %s", (digest,)).fetchone()
        assert abs((now - stamp).total_seconds()) < 5
        w.commit()
        # the same bytes again are a harmless no-op (the application relies on this), but a conflicting rewrite is impossible
        w.execute("insert into chrome_ai.source_blobs (sha256, content) values (%s, %s) on conflict (sha256) do nothing", (digest, blob))
        w.commit()


# ------------------------------------------- the real application code still works under the least-privilege role ----

def test_the_real_application_code_paths_run_unchanged_as_the_least_privilege_role(pg_cluster, world, tmp_path, monkeypatch):
    name = ledger_pg.rebuilt_database(pg_cluster)
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model(), indent=2) + "\n")
    _, sha = load_spec(model_path)
    monkeypatch.setattr(automation, "MODEL_SHA", sha)
    with psycopg.connect(pg_cluster.dsn(name)) as o:           # the one-time owner-run import of the frozen model
        o.execute("insert into chrome_ai.model_versions (model_sha256, model_id, target, source, training_through_year, model_artifact_storage_key) "
                  "values (%s,%s,'sampled_legal_retained_chinook_per_sampled_angler','wdfw',2026,%s)", (sha, MODEL_ID, f"db:sha256:{sha}"))
        o.execute("insert into chrome_ai.private_artifacts (sha256, artifact_type, content) values (%s,'frozen_model_json',%s)", (sha, model_path.read_bytes()))
    report = issue(model_path, tmp_path / "issued", year=2027, fetch=lambda url: _tides())
    with as_role(pg_cluster, name, WRITER) as w:
        assert hashlib.sha256(automation.read_frozen_model(w)).hexdigest() == sha
        result = automation.archive_new_vintage(w, Path(report["saved_to"]), model_path)
        assert result["status"] == "imported_and_verified" and result["prediction_rows"] == 31
        assert automation.archive_new_vintage(w, Path(report["saved_to"]), model_path)["status"] == "already_imported_and_verified"
        accepted, claimed = w.execute("select accepted_at_utc, claimed_issued_at_utc from chrome_ai.forecast_issuances").fetchone()
        assert abs((accepted - claimed).total_seconds()) < 60

        raw = world.snapshot.blobs[world.snapshot.captures[0]["sha256"]]
        retrieved = datetime.now(UTC).replace(microsecond=0)
        identity = {"source_key": "wdfw_buoy10_index", "source_url": "https://wdfw.wa.gov/fishing/reports/creel/buoy-10",
                    "sha256": hashlib.sha256(raw).hexdigest(), "retrieved_at_utc": retrieved.isoformat()}
        payload = {"capture_id": archive.sha256(archive.canonical(identity)), **identity, "data_status": "raw_needs_review",
                   "metadata": {"probe": True}, "byte_count": len(raw), "content": raw}
        assert archive.archive_capture(w, payload) == payload["capture_id"]
        assert archive.archive_capture(w, payload) == payload["capture_id"]       # idempotent duplicate

        candidate = {k: v for k, v in world.snapshot.candidates[0].items()}
        candidate.update(capture_id=payload["capture_id"], forecast_date_local=candidate["forecast_date_local"].isoformat())
        candidate["candidate_id"] = archive.sha256(archive.canonical({k: v for k, v in candidate.items() if k != "candidate_id"}))
        assert prospective.stage_candidates(w, {"capture_id": payload["capture_id"]}, [candidate]) == 1

        summary = dict(world.evaluate())
        assert prospective.archive_evaluation(w, summary) == summary["snapshot_id"]


def test_postgresql_17_maintain_privilege_is_treated_as_forbidden_for_the_writer(pg_cluster, db):
    with owner(pg_cluster, db) as conn:
        if conn.info.server_version < 170000:
            pytest.skip("MAINTAIN exists from PostgreSQL 17")
        conn.execute("grant maintain on chrome_ai.forecast_predictions to chrome_ai_forecast_writer")
        try:
            assert "writer_has_forbidden_privilege" in {v["code"] for v in ls.security_violations(conn)}
        finally:
            conn.rollback()
        assert ls.security_violations(conn) == []
