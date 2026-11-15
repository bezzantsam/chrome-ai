"""Unattended, shadow-only 2027 Chinook forecasts from the immutable cloud model.

The runner reads the *existing* fixed model bytes from private Supabase, fetches
new NOAA astronomical predictions, and atomically appends a new forecast vintage
and its exact source/ledger/manifest bytes. It NEVER fits a model, changes a
prior issuance, uses 2027 outcomes, or publishes fishing advice.

The 7-calendar-day primary scoring horizon is fixed before the 2027 season.
For each target date, the first successful accepted issuance made seven local
calendar days earlier is the prospective vintage; missed days stay missing.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .cloud_import import (
    PROJECT_REF, _artifact_key, _insert_artifacts, _verify_existing,
)
from .forecast_attestation import verify_issuance
from .shadow_forecast import (
    LOCAL_TZ, build_shadow_predictions, issue, select_primary_scoring_record,
)
from .shadow_model import MODEL_ID, load_spec

YEAR = 2027
HORIZON_DAYS = 7
FIRST_RUN_DAY = date(2027, 7, 25)
LAST_RUN_DAY = date(2027, 8, 24)
MODEL_SHA = "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
POOLER_HOST = "aws-0-us-west-1.pooler.supabase.com"
WRITER_ROLE = "chrome_ai_forecast_writer"
ENV_NAME = "CHROME_AI_FORECAST_DATABASE_URL"


def primary_target(local_day: date) -> date | None:
    """Return exactly seven-day-ahead August date; never backfill missed dates."""
    if not FIRST_RUN_DAY <= local_day <= LAST_RUN_DAY:
        return None
    target = local_day + timedelta(days=HORIZON_DAYS)
    if target.year != YEAR or target.month != 8:
        raise ValueError("Invalid predeclared 2027 seven-day horizon")
    return target


def validate_writer_connection(conninfo: str) -> None:
    """Only the dedicated private least-privilege role may perform scheduled writes."""
    if not conninfo:
        raise ValueError(f"Missing required GitHub Actions secret: {ENV_NAME}")
    from psycopg.conninfo import conninfo_to_dict

    params = conninfo_to_dict(conninfo)
    if (params.get("host", "").lower() != POOLER_HOST
            or params.get("user", "") != f"{WRITER_ROLE}.{PROJECT_REF}"
            or str(params.get("port", "5432")) != "5432"
            or params.get("dbname", "postgres") != "postgres"
            or params.get("sslmode", "require") not in
            ("require", "verify-ca", "verify-full")):
        raise ValueError(
            "Expected Chrome-AI's dedicated least-privilege Session pooler URI"
        )


def read_frozen_model(conn) -> bytes:
    """Read only the attested, preapproved frozen model version; do not train."""
    identity = conn.execute(
        "select project_ref from chrome_ai.project_identity"
    ).fetchall()
    if identity != [(PROJECT_REF,)]:
        raise ValueError("Incorrect Chrome-AI database identity")

    row = conn.execute(
        """
        select m.model_id, m.model_artifact_storage_key, a.artifact_type,
               a.content
          from chrome_ai.model_versions m
          join chrome_ai.private_artifacts a on a.sha256 = m.model_sha256
         where m.model_sha256 = %s
        """,
        (MODEL_SHA,),
    ).fetchone()
    if row is None:
        raise ValueError("The original frozen cloud model is missing")
    model_id, object_key, kind, raw = row
    blob = bytes(raw)
    if (model_id != MODEL_ID or object_key != _artifact_key(MODEL_SHA)
            or kind != "frozen_model_json"
            or hashlib.sha256(blob).hexdigest() != MODEL_SHA):
        raise ValueError("Frozen model identity or content was altered")
    return blob


def archive_new_vintage(conn, folder: Path, model_path: Path) -> dict:
    """Hash-check original issuance and atomically append, then verify the DB."""
    evidence = verify_issuance(folder, model_path)
    manifest = evidence["issuance"]
    if manifest["target_year"] != YEAR or evidence["model_sha256"] != MODEL_SHA:
        raise ValueError("Unexpected model/version during scheduled issuance")
    rows = [
        json.loads(line)
        for line in (folder / "issued_shadow_predictions.jsonl").read_text().splitlines()
    ]
    model, _ = load_spec(model_path)
    source_bytes = (folder / "noaa_issued_predicted_tides.csv").read_bytes()
    replay = build_shadow_predictions(
        model, source_bytes, forecast_year=YEAR,
        issued_at_utc=datetime.fromisoformat(manifest["issued_at_utc"]),
        model_sha256=MODEL_SHA, source_sha256=evidence["source_sha256"],
    )
    if rows != replay:
        raise ValueError("Frozen model replay disagrees with new forecast ledger")

    blobs = {
        "noaa_predictions_csv": source_bytes,
        "shadow_predictions_jsonl":
            (folder / "issued_shadow_predictions.jsonl").read_bytes(),
        "issuance_manifest_json": (folder / "issuance_manifest.json").read_bytes(),
    }
    digests = {
        "noaa_predictions_csv": evidence["source_sha256"],
        "shadow_predictions_jsonl": evidence["ledger_sha256"],
        "issuance_manifest_json": evidence["manifest_sha256"],
    }
    for kind, blob in blobs.items():
        if hashlib.sha256(blob).hexdigest() != digests[kind]:
            raise ValueError(f"Original cloud vintage checksum mismatch: {kind}")

    payload = {
        "manifest": manifest, "model_sha256": MODEL_SHA,
        "expected_hashes": digests, "rows": rows, "blobs": blobs,
    }
    with conn.transaction():
        db_now = conn.execute("select clock_timestamp()").fetchone()[0]
        claimed = datetime.fromisoformat(manifest["issued_at_utc"])
        delay = (db_now - claimed).total_seconds()
        if delay < -30 or delay > 600:
            raise ValueError("Untrustworthy or stale issuance clock; refuse backdating")
        conn.execute(
            "select pg_advisory_xact_lock(hashtext(%s))", (manifest["run_id"],)
        )
        _insert_artifacts(conn, payload)
        existing = _verify_existing(conn, payload)
        if existing:
            return existing

        conn.execute(
            """
            insert into chrome_ai.forecast_issuances (
              run_id, forecast_year, claimed_issued_at_utc, model_sha256,
              noaa_sha256, prediction_ledger_sha256, local_manifest_sha256,
              source_object_key, predictions_object_key, forecast_count,
              first_forecast_date, last_forecast_date
            ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (manifest["run_id"], YEAR, manifest["issued_at_utc"], MODEL_SHA,
             digests["noaa_predictions_csv"], digests["shadow_predictions_jsonl"],
             digests["issuance_manifest_json"],
             _artifact_key(digests["noaa_predictions_csv"]),
             _artifact_key(digests["shadow_predictions_jsonl"]),
             len(rows), manifest["first_forecast_date"],
             manifest["last_forecast_date"]),
        )
        for row in rows:
            conn.execute(
                """
                insert into chrome_ai.forecast_predictions (
                  prediction_id, run_id, forecast_date_local,
                  predicted_retained_chinook_cpue,
                  fixed_seasonal_baseline_cpue,
                  tide_high_ft, tide_low_ft, tide_range_ft, regulation_status
                ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (row["prediction_id"], manifest["run_id"],
                 row["forecast_date_local"],
                 row["predicted_retained_chinook_cpue"],
                 row["fixed_seasonal_baseline_cpue"],
                 row["tide_high_ft"], row["tide_low_ft"],
                 row["tide_range_ft"], row["regulation_status"]),
            )

        verified = _verify_existing(conn, payload)
        if verified is None or verified["prediction_rows"] != len(rows):
            raise ValueError("Remote archive verification failed")
        return {**verified, "status": "imported_and_verified"}


def run(*, preflight: bool = False, clock=None) -> dict:
    """GitHub runner entry point. Preflight is read-only and makes no forecast."""
    now = (clock or (lambda: datetime.now(timezone.utc)))()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("A timezone-aware issue clock is mandatory")
    day = now.astimezone(LOCAL_TZ).date()
    target = primary_target(day)
    if not preflight and target is None:
        return {"status": "outside_predeclared_window_no_write", "date": day.isoformat()}

    conninfo = os.environ.get(ENV_NAME, "")
    validate_writer_connection(conninfo)
    import psycopg
    with psycopg.connect(conninfo, connect_timeout=15,
                         application_name="chrome_ai_shadow_issuer") as conn:
        model_blob = read_frozen_model(conn)
    if preflight:
        return {"status": "preflight_model_verified_no_write", "model_sha256": MODEL_SHA}

    with tempfile.TemporaryDirectory(prefix="chrome_ai_shadow_") as tmp:
        root = Path(tmp)
        model_path = root / "frozen_model.json"
        model_path.write_bytes(model_blob)
        # Seal the horizon inside the first manifest write. Do not rewrite it.
        # The 2026-11-11 issuance used issue() without this horizon and stays
        # untouched; only scheduled runs inside the predeclared window pass it.
        result = issue(
            model_path, root / "issued", year=YEAR,
            clock=lambda: now, primary_horizon_days=HORIZON_DAYS,
        )
        folder = Path(result["saved_to"])
        manifest_path = folder / "issuance_manifest.json"
        sealed = manifest_path.read_bytes()
        manifest = json.loads(sealed)
        issued = datetime.fromisoformat(manifest["issued_at_utc"])
        if issued.astimezone(LOCAL_TZ).date() != day:
            raise ValueError("Issue crossed local midnight; skip rather than backdate")
        if (manifest.get("primary_scoring_horizon_calendar_days") != HORIZON_DAYS
                or manifest.get("primary_scoring_target_date") != target.isoformat()):
            raise ValueError("Primary scoring horizon was not sealed at issuance")
        rows = [
            json.loads(line) for line in
            (folder / "issued_shadow_predictions.jsonl").read_text().splitlines()
        ]
        selected = select_primary_scoring_record(
            rows, issued, horizon_days=HORIZON_DAYS,
        )
        if selected["forecast_date_local"] != target.isoformat():
            raise ValueError("Missing exact primary scoring horizon from issued rows")
        if manifest_path.read_bytes() != sealed:
            raise ValueError("Issuance manifest changed after it was sealed")
        with psycopg.connect(conninfo, connect_timeout=15,
                             application_name="chrome_ai_shadow_issuer") as conn:
            if conn.execute(
                "select project_ref from chrome_ai.project_identity"
            ).fetchall() != [(PROJECT_REF,)]:
                raise ValueError("Project changed before archival")
            result = archive_new_vintage(conn, folder, model_path)
        return {
            **result, "primary_target": target.isoformat(),
            "primary_horizon_days": HORIZON_DAYS,
            "notice": "Shadow only; not a prospective skill claim",
        }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true",
                      help="Verify private DB and frozen model only; no NOAA or writes")
    mode.add_argument("--issue", action="store_true",
                      help="Run only within the predeclared 2027 window")
    args = parser.parse_args(argv)
    result = run(preflight=args.preflight)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
