"""Prepare a public, checksum-only attestation for an existing shadow issuance.

Commit the generated JSON to GitHub to independently timestamp the hashes.
This attests EXISTENCE of local forecast bytes, not forecast correctness.
It never includes daily prediction values, original source bytes, or secrets.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path

from .shadow_model import load_spec
from .shadow_forecast import SCHEMA, LOCAL_TZ, canonical_bytes, sha


ATTESTATION_SCHEMA = "chrome-ai-public-shadow-issuance-attestation-v1"


def sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_issuance(folder: Path, model_path: Path) -> dict:
    folder = Path(folder)
    manifest_file = folder / "issuance_manifest.json"
    source_file = folder / "noaa_issued_predicted_tides.csv"
    ledger_file = folder / "issued_shadow_predictions.jsonl"
    for path in (manifest_file, source_file, ledger_file):
        if not path.is_file():
            raise ValueError(f"Missing required issuance file: {path.name}")
    manifest = json.loads(manifest_file.read_text())
    model, model_hash = load_spec(model_path)
    if (manifest.get("schema") != SCHEMA
            or manifest.get("status") != "issued_shadow_not_public_or_validated"
            or manifest.get("run_id") != folder.name
            or manifest.get("model_artifact_sha256") != model_hash
            or manifest.get("model_id") != model["model_id"]
            or manifest.get("model_train_through_year") != 2026
            or manifest.get("target_outcomes_ingested") is not False
            or manifest.get("frozen_2027_sunrise_hypothesis_modified") is not False
            or manifest.get("allow_automatic_retraining") is not False
            or manifest.get("public_advice_enabled") is not False
            or manifest.get("billing_enabled") is not False):
        raise ValueError("Issuance metadata or model identity/safety flags invalid")
    if (manifest.get("source_sha256") != sha_file(source_file)
            or manifest.get("prediction_ledger_sha256") != sha_file(ledger_file)):
        raise ValueError("NOAA or prediction ledger checksum mismatch")
    issued = datetime.fromisoformat(manifest["issued_at_utc"])
    if issued.tzinfo is None or issued.utcoffset() is None:
        raise ValueError("Issuance time must carry UTC offset")
    issued = issued.astimezone(timezone.utc)
    forecast_year = int(manifest["target_year"])
    if forecast_year < 2027 or forecast_year > 2100:
        raise ValueError("Shadow issuance year out of range")
    if folder.parent.name != str(forecast_year):
        raise ValueError("Folder year and declared forecast year differ")
    records = []
    for line in ledger_file.read_text().splitlines():
        if not line.strip():
            raise ValueError("Blank or invalid forecast ledger line")
        row = json.loads(line)
        record_hash = row.pop("prediction_id", None)
        if record_hash != sha(canonical_bytes(row)):
            raise ValueError("Shadow prediction digest mismatch")
        if (row.get("schema") != SCHEMA
                or row.get("issued_at_utc") != manifest["issued_at_utc"]
                or row.get("model_id") != model["model_id"]
                or row.get("model_artifact_sha256") != model_hash
                or row.get("noaa_predicted_tides_sha256") != manifest["source_sha256"]
                or row.get("mode") != "shadow_not_public"
                or row.get("observations_used_from_forecast_year") is not False
                or row.get("regulation_status") != "not_verified_for_fishing_date"
                or "actual_cpue" in row):
            raise ValueError("Forecast row provenance or safety flags invalid")
        d = date.fromisoformat(row["forecast_date_local"])
        if (d.year != forecast_year or d.month != 8
                or d <= issued.astimezone(LOCAL_TZ).date()
                or row.get("forecast_year") != forecast_year
                or row.get("august_day") != d.day):
            raise ValueError("Forecast is not strictly future as of issuance")
        records.append(d)
    if (not records or len(records) != len(set(records))
            or records != sorted(records)
            or len(records) != manifest["prediction_rows"]
            or records[0].isoformat() != manifest["first_forecast_date"]
            or records[-1].isoformat() != manifest["last_forecast_date"]):
        raise ValueError("Missing, duplicate, out-of-order or mismatched issued dates")
    return {
        "issuance": manifest, "model_sha256": model_hash,
        "manifest_sha256": sha_file(manifest_file),
        "source_sha256": sha_file(source_file),
        "ledger_sha256": sha_file(ledger_file),
        "forecast_dates": records,
    }


def prepare_attestation(issuance_dir: Path, model_path: Path,
                        output_root: Path, *, now=None) -> Path:
    evidence = verify_issuance(issuance_dir, model_path)
    m = evidence["issuance"]
    at = (now or datetime.now(timezone.utc))
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("Attestation clock must have timezone")
    attestation = {
        "schema": ATTESTATION_SCHEMA,
        "status": "public_sha256_commitment_not_performance_validation",
        "created_locally_utc": at.astimezone(timezone.utc).isoformat(),
        "issue_time_claimed_utc": m["issued_at_utc"],
        "run_id": m["run_id"],
        "forecast_year": m["target_year"],
        "model_id": m["model_id"],
        "model_sha256": evidence["model_sha256"],
        "noaa_source_sha256": evidence["source_sha256"],
        "prediction_ledger_sha256": evidence["ledger_sha256"],
        "issuance_manifest_sha256": evidence["manifest_sha256"],
        "record_count": len(evidence["forecast_dates"]),
        "first_forecast_date": evidence["forecast_dates"][0].isoformat(),
        "last_forecast_date": evidence["forecast_dates"][-1].isoformat(),
        "contains_forecast_values": False,
        "contains_private_api_credentials": False,
        "2027_outcomes_included": False,
        "public_forecast_approval": False,
        "independent_timestamp": (
            "NONE in this file; only the GitHub server timestamp of the "
            "external commit can independently corroborate existence"
        ),
        "warning": (
            "Hash-only archival commitment, not verified predictive skill, "
            "regulatory guidance, or proof of the truth of the claimed "
            "local issue timestamp. Save original ledger and inputs separately."
        ),
    }
    output = (Path(output_root) / str(m["target_year"]) /
              f"{m['run_id']}.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(attestation, handle, indent=2, allow_nan=False)
        handle.write("\n")
    return output


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--issuance-dir", required=True, type=Path)
    p.add_argument("--model", type=Path, default=Path(
        "artifacts/shadow_models/chinook_ridge_2027_v1.json"))
    p.add_argument("--output-root", type=Path, default=Path("attestations"))
    args = p.parse_args(argv)
    path = prepare_attestation(args.issuance_dir, args.model, args.output_root)
    print("PUBLIC CHECKSUM-ONLY SHADOW FORECAST COMMITMENT")
    print("Saved:", path)
    print("Next: commit this file and push it to GitHub.")
    print("Raw forecasts remain on your Mac, never in this attestation.")
    print("The GitHub server commit time, not this file alone, provides remote evidence.")


if __name__ == "__main__":
    main()
