"""Import an independently attested CHINOOK shadow run into private Supabase Postgres.

The imported bytes are the ORIGINAL Mac model, NOAA predictions, forecast ledger,
and issuance manifest; no re-training or re-issuance occurs.

For the first import, a local --dry-run needs no credentials. Cloud writes require
CHROME_AI_DATABASE_URL in the local environment; never paste a password into chat
or commit it to Git. All remote writes happen in ONE database transaction.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path

from .forecast_attestation import (
    ATTESTATION_SCHEMA, verify_issuance,
)
from .shadow_forecast import build_shadow_predictions
from .shadow_model import load_spec

PROJECT_REF = "pjwwdqlchncvhssbndwz"
ISSUANCE_DIR = Path(
    "outputs/prospective_shadow/2027/"
    "20261111T083414941082Z-7450d011-fecdac1d"
)
ATTESTATION_FILE = Path(
    "attestations/2027/"
    "20261111T083414941082Z-7450d011-fecdac1d.json"
)
MODEL_FILE = Path("artifacts/shadow_models/chinook_ridge_2027_v1.json")
ARTIFACT_NAMES = {
    "frozen_model_json": "model",
    "noaa_predictions_csv": "noaa",
    "shadow_predictions_jsonl": "ledger",
    "issuance_manifest_json": "manifest",
}
NUMERIC_FIELDS = frozenset({
    "predicted_retained_chinook_cpue",
    "fixed_seasonal_baseline_cpue",
    "tide_high_ft", "tide_low_ft", "tide_range_ft",
})


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _assert_same_forecast(actual: dict, rebuilt: dict) -> None:
    # The original ledger's prediction_id was verified as its canonical
    # content hash by verify_issuance(); do not replace it with a new hash.
    if set(actual) != set(rebuilt):
        raise ValueError("Forecast row schema differs from frozen scorer")
    for key, value in rebuilt.items():
        if key == "prediction_id":
            continue  # Recomputed machine precision may differ by tiny amounts.
        if key in NUMERIC_FIELDS:
            if not math.isclose(float(actual[key]), float(value),
                                rel_tol=0, abs_tol=1e-10):
                raise ValueError(f"Forecast recomputation disagrees: {key}")
        elif actual[key] != value:
            raise ValueError(f"Forecast provenance disagrees: {key}")


def prepare_import(
    model_path: Path = MODEL_FILE,
    issuance_dir: Path = ISSUANCE_DIR,
    attestation_path: Path = ATTESTATION_FILE,
) -> dict:
    """Verify raw bytes, public hash commitment and replayed model calculations."""
    model_path = Path(model_path)
    issuance_dir = Path(issuance_dir)
    attestation_path = Path(attestation_path)
    original = verify_issuance(issuance_dir, model_path)
    manifest = original["issuance"]
    model, model_sha = load_spec(model_path)
    attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
    expected = {
        "schema": ATTESTATION_SCHEMA,
        "status": "public_sha256_commitment_not_performance_validation",
        "run_id": manifest["run_id"],
        "forecast_year": manifest["target_year"],
        "model_id": model["model_id"],
        "model_sha256": model_sha,
        "noaa_source_sha256": original["source_sha256"],
        "prediction_ledger_sha256": original["ledger_sha256"],
        "issuance_manifest_sha256": original["manifest_sha256"],
        "issue_time_claimed_utc": manifest["issued_at_utc"],
        "record_count": len(original["forecast_dates"]),
        "first_forecast_date": original["forecast_dates"][0].isoformat(),
        "last_forecast_date": original["forecast_dates"][-1].isoformat(),
        "contains_forecast_values": False,
        "2027_outcomes_included": False,
        "public_forecast_approval": False,
    }
    for key, value in expected.items():
        if attestation.get(key) != value:
            raise ValueError(f"Attestation mismatch or missing field: {key}")
    if (manifest.get("source_capture_mode") != "live_verified_https_at_issue"
            or manifest.get("source_url", "").split("?")[0]
            != "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
            or model.get("training_rows", 0) < 26):
        raise ValueError("Untrusted source or model provenance")

    blobs = {
        "frozen_model_json": model_path.read_bytes(),
        "noaa_predictions_csv": (
            issuance_dir / "noaa_issued_predicted_tides.csv"
        ).read_bytes(),
        "shadow_predictions_jsonl": (
            issuance_dir / "issued_shadow_predictions.jsonl"
        ).read_bytes(),
        "issuance_manifest_json": (
            issuance_dir / "issuance_manifest.json"
        ).read_bytes(),
    }
    expected_hashes = {
        "frozen_model_json": model_sha,
        "noaa_predictions_csv": original["source_sha256"],
        "shadow_predictions_jsonl": original["ledger_sha256"],
        "issuance_manifest_json": original["manifest_sha256"],
    }
    for name, blob in blobs.items():
        if _sha(blob) != expected_hashes[name] or not (1 <= len(blob) <= 2_000_000):
            raise ValueError(f"Artifact integrity/size mismatch: {name}")

    rows = [json.loads(line) for line in blobs["shadow_predictions_jsonl"].splitlines()]
    issue_time = datetime.fromisoformat(manifest["issued_at_utc"])
    if issue_time.tzinfo is None or issue_time.utcoffset() is None:
        raise ValueError("Issue time must carry timezone")
    if int(manifest["target_year"]) != 2027:
        raise ValueError("First cloud importer is pinned to 2027")
    replayed = build_shadow_predictions(
        model, blobs["noaa_predictions_csv"],
        forecast_year=2027,
        issued_at_utc=issue_time.astimezone(timezone.utc),
        model_sha256=model_sha, source_sha256=original["source_sha256"],
    )
    if len(rows) != len(replayed) or len(rows) != 31:
        raise ValueError("Expected exactly 31 original future-date forecasts")
    for existing, recalculated in zip(rows, replayed):
        _assert_same_forecast(existing, recalculated)
    ids = [r["prediction_id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate forecast identity")

    return {
        "manifest": manifest,
        "model": model,
        "model_sha256": model_sha,
        "rows": rows,
        "blobs": blobs,
        "expected_hashes": expected_hashes,
        "attestation_path": str(attestation_path),
    }


def _check_connection_target(conninfo: str) -> None:
    """Avoid accidental writes into RateMyGuidePNW or another Postgres server."""
    # Imported lazily: dry-run works in the existing research venv.
    from psycopg.conninfo import conninfo_to_dict
    settings = conninfo_to_dict(conninfo)
    host = settings.get("host", "").lower()
    user = settings.get("user", "")
    direct = host == f"db.{PROJECT_REF}.supabase.co" and user == "postgres"
    pooled = (host.endswith(".pooler.supabase.com")
              and user == f"postgres.{PROJECT_REF}")
    if not (direct or pooled):
        raise ValueError("Connection URL does not identify the Chrome-AI project")
    if settings.get("dbname", "postgres") != "postgres":
        raise ValueError("Chrome-AI database must be postgres")
    if settings.get("sslmode", "require") not in ("require", "verify-ca", "verify-full"):
        raise ValueError("TLS is required for the Supabase database connection")


def _artifact_key(digest: str) -> str:
    return f"db:sha256:{digest}"


def _insert_artifacts(conn, payload: dict) -> None:
    for kind, blob in payload["blobs"].items():
        digest = payload["expected_hashes"][kind]
        conn.execute(
            """
            insert into chrome_ai.private_artifacts (sha256, artifact_type, content)
            values (%s, %s, %s)
            on conflict (sha256) do nothing
            """,
            (digest, kind, blob),
        )
        actual = conn.execute(
            """
            select artifact_type, byte_count, encode(
                extensions.digest(content, 'sha256'), 'hex'
            ) from chrome_ai.private_artifacts where sha256 = %s
            """,
            (digest,),
        ).fetchone()
        if actual != (kind, len(blob), digest):
            raise ValueError(f"Remote artifact checksum/type mismatch: {kind}")


def _verify_existing(conn, payload: dict) -> dict | None:
    m = payload["manifest"]
    row = conn.execute(
        """
        select model_sha256, noaa_sha256, prediction_ledger_sha256,
               local_manifest_sha256, forecast_count,
               source_object_key, predictions_object_key
        from chrome_ai.forecast_issuances where run_id = %s
        """,
        (m["run_id"],),
    ).fetchone()
    if row is None:
        return None
    expected = (
        payload["model_sha256"], payload["expected_hashes"]["noaa_predictions_csv"],
        payload["expected_hashes"]["shadow_predictions_jsonl"],
        payload["expected_hashes"]["issuance_manifest_json"], len(payload["rows"]),
        _artifact_key(payload["expected_hashes"]["noaa_predictions_csv"]),
        _artifact_key(payload["expected_hashes"]["shadow_predictions_jsonl"]),
    )
    if tuple(row) != expected:
        raise ValueError("Existing run conflicts with original attested issuance")
    found = conn.execute(
        """
        select prediction_id, forecast_date_local::text,
               predicted_retained_chinook_cpue,
               fixed_seasonal_baseline_cpue
        from chrome_ai.forecast_predictions where run_id = %s
        order by forecast_date_local
        """, (m["run_id"],)
    ).fetchall()
    if len(found) != len(payload["rows"]):
        raise ValueError("Existing cloud run is incomplete")
    for database_row, local in zip(found, payload["rows"]):
        if (database_row[0] != local["prediction_id"]
                or database_row[1] != local["forecast_date_local"]
                or not math.isclose(database_row[2],
                                    local["predicted_retained_chinook_cpue"],
                                    abs_tol=1e-12, rel_tol=0)
                or not math.isclose(database_row[3],
                                    local["fixed_seasonal_baseline_cpue"],
                                    abs_tol=1e-12, rel_tol=0)):
            raise ValueError("Existing cloud predictions differ from attested values")
    return {"status": "already_imported_and_verified",
            "run_id": m["run_id"], "prediction_rows": len(found)}


def upload(payload: dict, conninfo: str) -> dict:
    """All-or-nothing write; unknown existing rows fail closed."""
    if not conninfo:
        raise ValueError("Set CHROME_AI_DATABASE_URL locally, not in this chat")
    _check_connection_target(conninfo)
    import psycopg
    from psycopg.types.json import Jsonb
    # A single transaction protects against partially imported forecasters.
    # Never downgrade a caller's verify-ca / verify-full configuration.
    from psycopg.conninfo import conninfo_to_dict
    tls_mode = conninfo_to_dict(conninfo).get("sslmode", "require")
    with psycopg.connect(conninfo, sslmode=tls_mode,
                         connect_timeout=15, application_name="chrome_ai_import_v1") as conn:
        with conn.transaction():
            marker = conn.execute(
                "select project_ref from chrome_ai.project_identity"
            ).fetchall()
            if marker != [(PROJECT_REF,)]:
                raise ValueError("Remote database is not the designated Chrome-AI project")
            conn.execute("select pg_advisory_xact_lock(hashtext(%s))",
                         (payload["manifest"]["run_id"],))
            _insert_artifacts(conn, payload)
            m = payload["manifest"]
            model = payload["model"]
            conn.execute(
                """
                insert into chrome_ai.model_versions (
                    model_sha256, model_id, target, source,
                    training_through_year, model_artifact_storage_key, metadata
                ) values (%s, %s, %s, %s, %s, %s, %s)
                on conflict (model_sha256) do nothing
                """,
                (
                    payload["model_sha256"], model["model_id"], model["target"],
                    model["source"], model["max_training_year"],
                    _artifact_key(payload["model_sha256"]),
                    Jsonb({"training_years": model["training_years"],
                           "training_rows": model["training_rows"],
                           "source_lineage": model["training_lineage_sha256"],
                           "status": model["status"]}),
                ),
            )
            registered = conn.execute(
                """
                select model_id, target, source, training_through_year,
                       model_artifact_storage_key
                from chrome_ai.model_versions where model_sha256 = %s
                """,
                (payload["model_sha256"],),
            ).fetchone()
            if registered != (
                model["model_id"], model["target"], model["source"],
                model["max_training_year"], _artifact_key(payload["model_sha256"])
            ):
                raise ValueError("Conflicting registered shadow model")
            existing = _verify_existing(conn, payload)
            if existing is not None:
                return existing
            conn.execute(
                """
                insert into chrome_ai.forecast_issuances (
                    run_id, forecast_year, claimed_issued_at_utc,
                    model_sha256, noaa_sha256, prediction_ledger_sha256,
                    local_manifest_sha256, source_object_key,
                    predictions_object_key, forecast_count,
                    first_forecast_date, last_forecast_date
                ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    m["run_id"], m["target_year"], m["issued_at_utc"],
                    payload["model_sha256"],
                    payload["expected_hashes"]["noaa_predictions_csv"],
                    payload["expected_hashes"]["shadow_predictions_jsonl"],
                    payload["expected_hashes"]["issuance_manifest_json"],
                    _artifact_key(payload["expected_hashes"]["noaa_predictions_csv"]),
                    _artifact_key(payload["expected_hashes"]["shadow_predictions_jsonl"]),
                    len(payload["rows"]), m["first_forecast_date"],
                    m["last_forecast_date"],
                ),
            )
            for r in payload["rows"]:
                conn.execute(
                    """
                    insert into chrome_ai.forecast_predictions (
                        prediction_id, run_id, forecast_date_local,
                        predicted_retained_chinook_cpue,
                        fixed_seasonal_baseline_cpue,
                        tide_high_ft, tide_low_ft, tide_range_ft, regulation_status
                    ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        r["prediction_id"], m["run_id"], r["forecast_date_local"],
                        r["predicted_retained_chinook_cpue"],
                        r["fixed_seasonal_baseline_cpue"],
                        r["tide_high_ft"], r["tide_low_ft"], r["tide_range_ft"],
                        r["regulation_status"],
                    ),
                )
            result = _verify_existing(conn, payload)
            if result is None:
                raise ValueError("Inserted cloud run could not be verified")
            return {**result, "status": "imported_and_verified",
                    "artifacts_stored": len(payload["blobs"])}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", type=Path, default=MODEL_FILE)
    p.add_argument("--issuance-dir", type=Path, default=ISSUANCE_DIR)
    p.add_argument("--attestation", type=Path, default=ATTESTATION_FILE)
    p.add_argument("--upload", action="store_true",
                   help="Actually upload after local validation; default is dry-run")
    args = p.parse_args(argv)
    payload = prepare_import(args.model, args.issuance_dir, args.attestation)
    m = payload["manifest"]
    print("CHROME-AI VERIFIED LOCAL CLOUD IMPORT — unchanged existing forecasts")
    print("Run ID:", m["run_id"])
    print("Original claimed issuance UTC:", m["issued_at_utc"])
    print("Original rows:", len(payload["rows"]))
    for name, digest in payload["expected_hashes"].items():
        print(f"{name}: SHA-256 {digest}")
    if args.upload:
        result = upload(payload, os.environ.get("CHROME_AI_DATABASE_URL", ""))
        print("CLOUD:", result["status"])
        print("Cloud prediction rows verified:", result["prediction_rows"])
        print("No source or prediction values were changed.")
        print("Cloud acceptance time is NOT the original forecast issuance time.")
    else:
        print("DRY RUN PASSED. No network/database write attempted.")
        print("To upload, set CHROME_AI_DATABASE_URL in your Mac shell and add --upload.")


if __name__ == "__main__":
    main()
