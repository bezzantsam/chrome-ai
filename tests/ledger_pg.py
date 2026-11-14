"""Helpers for tests that need the REAL ledger schema in a throwaway PostgreSQL (rebuilt from the pinned migrations)."""
from __future__ import annotations

from itertools import count
import json

import psycopg
from psycopg.types.json import Jsonb

from chrome_ai import ledger_schema
from chrome_ai.shadow_model import MODEL_ID

_names = count(1)
ROLES = ("anon", "authenticated", ledger_schema.WRITER)


def new_database(pg, prefix: str = "chrome_ai_rebuild") -> str:
    name = f"{prefix}_{next(_names)}"
    with psycopg.connect(pg.dsn("postgres"), autocommit=True) as admin:
        admin.execute(f"create database {name}")
    return name


def drop_database(pg, name: str) -> None:
    with psycopg.connect(pg.dsn("postgres"), autocommit=True) as admin:
        admin.execute(f"drop database if exists {name} with (force)")


def rebuilt_database(pg, prefix: str = "chrome_ai_rebuild") -> str:
    name = new_database(pg, prefix)
    with psycopg.connect(pg.dsn(name)) as conn:
        ledger_schema.apply_migrations(conn)
    return name


def allow_login(pg) -> None:
    """The three application roles are NOLOGIN in the migrations; the throwaway cluster trusts local connections, so tests may log in."""
    with psycopg.connect(pg.dsn("postgres"), autocommit=True) as admin:
        for role in ROLES:
            admin.execute(f"alter role {role} login")


def connect_as(pg, database: str, role: str, **kw):
    return psycopg.connect(f"postgresql://{role}@127.0.0.1:{pg.port}/{database}", **kw)


ARTIFACT_KIND = ("noaa_sha256", "noaa_predictions_csv"), ("prediction_ledger_sha256", "shadow_predictions_jsonl"), \
    ("local_manifest_sha256", "issuance_manifest_json")


def insert_snapshot(conn, snapshot, model_sha: str) -> dict[str, int]:
    """Insert a synthetic ledger snapshot as the OWNER (like a restore: server timestamps are supplied explicitly). Idempotent."""
    kinds = {model_sha: "frozen_model_json"}
    for issuance in snapshot.issuances:
        for field, kind in ARTIFACT_KIND:
            kinds.setdefault(issuance[field], kind)
    conn.execute("insert into chrome_ai.model_versions (model_sha256, model_id, target, source, training_through_year, model_artifact_storage_key) "
                 "values (%s, %s, 'sampled_legal_retained_chinook_per_sampled_angler', 'wdfw', 2026, %s) on conflict do nothing",
                 (model_sha, MODEL_ID, f"db:sha256:{model_sha}"))
    for sha, blob in snapshot.artifacts.items():
        conn.execute("insert into chrome_ai.private_artifacts (sha256, artifact_type, content) values (%s,%s,%s) on conflict do nothing",
                     (sha, kinds.get(sha, "noaa_predictions_csv"), blob))
    for sha, blob in snapshot.blobs.items():
        conn.execute("insert into chrome_ai.source_blobs (sha256, content) values (%s,%s) on conflict do nothing", (sha, blob))
    for c in snapshot.captures:
        conn.execute("insert into chrome_ai.source_captures (capture_id, source_key, source_url, sha256, retrieved_at_utc, accepted_at_utc, data_status, metadata) "
                     "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                     (c["capture_id"], c["source_key"], c["source_url"], c["sha256"], c["retrieved_at_utc"], c["accepted_at_utc"],
                      c["data_status"], Jsonb(c.get("metadata", {}))))
    for i in snapshot.issuances:
        conn.execute("insert into chrome_ai.forecast_issuances (run_id, forecast_year, claimed_issued_at_utc, accepted_at_utc, model_sha256, noaa_sha256, "
                     "prediction_ledger_sha256, local_manifest_sha256, source_object_key, predictions_object_key, forecast_count, first_forecast_date, last_forecast_date) "
                     "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                     (i["run_id"], i["forecast_year"], i["claimed_issued_at_utc"], i["accepted_at_utc"], i["model_sha256"], i["noaa_sha256"],
                      i["prediction_ledger_sha256"], i["local_manifest_sha256"], f"db:sha256:{i['noaa_sha256']}",
                      f"db:sha256:{i['prediction_ledger_sha256']}", i["forecast_count"], i["first_forecast_date"], i["last_forecast_date"]))
    accepted = {i["run_id"]: i["accepted_at_utc"] for i in snapshot.issuances}
    for p in snapshot.predictions:
        conn.execute("insert into chrome_ai.forecast_predictions (prediction_id, run_id, forecast_date_local, predicted_retained_chinook_cpue, "
                     "fixed_seasonal_baseline_cpue, tide_high_ft, tide_low_ft, tide_range_ft, regulation_status, accepted_at_utc) "
                     "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                     (p["prediction_id"], p["run_id"], p["forecast_date_local"], p["predicted_retained_chinook_cpue"], p["fixed_seasonal_baseline_cpue"],
                      p["tide_high_ft"], p["tide_low_ft"], p["tide_range_ft"], p["regulation_status"], accepted[p["run_id"]]))
    accepted_capture = {c["capture_id"]: c["accepted_at_utc"] for c in snapshot.captures}
    for d in snapshot.candidates:
        conn.execute("insert into chrome_ai.wdfw_2027_daily_candidates (candidate_id, capture_id, forecast_date_local, parser_version, source_strata, "
                     "sampled_strata, sample_status, chinook_kept, sampled_anglers, observed_retained_cpue, scoring_approved, accepted_at_utc) "
                     "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                     (d["candidate_id"], d["capture_id"], d["forecast_date_local"], d["parser_version"], d["source_strata"], d["sampled_strata"],
                      d["sample_status"], d["chinook_kept"], d["sampled_anglers"], d["observed_retained_cpue"], d["scoring_approved"],
                      accepted_capture[d["capture_id"]]))
    for s in snapshot.snapshots:
        conn.execute("insert into chrome_ai.provisional_2027_evaluation_snapshots (snapshot_id, evaluation_version, model_sha256, scoring_status, scoring_approved, "
                     "coverage_days, eligible_forecast_days, observed_candidate_days, paired_diagnostic_days, revision_conflict_days, provisional_model_mae, "
                     "provisional_baseline_mae, evidence) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                     (s["snapshot_id"], s["evaluation_version"], s["model_sha256"], s["scoring_status"], s["scoring_approved"], s["coverage_days"],
                      s["eligible_forecast_days"], s["observed_candidate_days"], s["paired_diagnostic_days"], s["revision_conflict_days"],
                      s["provisional_model_mae"], s["provisional_baseline_mae"], Jsonb(json.loads(json.dumps(s["evidence"])))))
    return {t: conn.execute(f"select count(*) from chrome_ai.{t}").fetchone()[0] for t in ledger_schema.TABLES}
