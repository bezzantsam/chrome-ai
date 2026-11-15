"""Local-only 2027 Chinook shadow-forecast rehearsal.

Two modes stay separate:

* ``synthetic`` freezes a deterministic fixture. Its model, tides, outputs,
  and metrics are synthetic acceptance evidence.
* ``frozen_candidate`` loads the existing pinned Ridge artifact read-only,
  checks its SHA-256 before inference, and replays an existing
  source-attributed tide snapshot under an injected clock.

Neither mode is a forecast that was issued in the past, and neither is a
prospective skill claim. The rehearsal does not download agency data, open a
database, refit the candidate, or write the pinned model.

Default clock for both records:
2027-07-25T20:00:00+00:00 (13:00 America/Los_Angeles), primary date 2027-08-01.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sys

import pandas as pd

from .shadow_forecast import (
    LOCAL_TZ, REPLAY_SOURCE_CAPTURE, STATION, SYNTHETIC_SOURCE_CAPTURE,
    canonical_bytes, issue, select_primary_scoring_record, sha,
)
from .shadow_model import FEATURES, TARGET, create_spec, load_spec
from .staging import SourceFormatError

SCHEMA = "chrome-ai-local-shadow-dry-run-v1"
EVAL_SCHEMA = "chrome-ai-local-shadow-dry-run-evaluation-v1"
REHEARSAL_SCHEMA = "chrome-ai-shadow-release-rehearsal-v1"
PRIMARY_HORIZON_DAYS = 7
MAX_OBSERVATION_AGE = timedelta(hours=48)
DEFAULT_AS_OF = "2027-07-25T20:00:00+00:00"
MODE_SYNTHETIC = "synthetic"
MODE_FROZEN = "frozen_candidate"
PINNED_RESEARCH_CANDIDATE_SHA256 = (
    "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
)
PINNED_MODEL_ID = "chinook-wdfw-ridge-2014-2026-shadow-v1"
MAIN_CHECKOUT = Path("/Users/sambezzant/chrome-ai")
DATUM = "MLLW"
TIDE_UNITS = "feet"
STATION_TIME_ZONE = "America/Los_Angeles"
_HORIZON_ERRORS = {
    "Missing exact primary scoring horizon",
    "Primary scoring horizon is fixed at 7 calendar days",
    "Issued row contains an outcome",
    "Duplicate primary scoring date",
    "Forecast is not strictly future as of issuance",
    "Issued row used forecast-year observations",
}
COMMAND = (
    "python -m chrome_ai.shadow_dry_run "
    "--output-root <local-dir> "
    "--summary-json research_results/shadow_dry_run_acceptance.json"
)
REHEARSAL_COMMAND = (
    "python -m chrome_ai.shadow_dry_run --mode rehearsal "
    "--model <read-only-ridge-json> "
    "--tide-snapshot <read-only-noaa-csv> "
    "--tide-manifest <read-only-issuance-manifest> "
    "--output-root <local-dir> "
    "--summary-json research_results/shadow_release_rehearsal.json"
)


class DryRunError(ValueError):
    """The local dry run refused to freeze or score a forecast."""


def _aware(value: datetime, message: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DryRunError(message)
    return value.astimezone(timezone.utc)


def _guard_output(path: Path) -> Path:
    resolved = Path(path).expanduser().resolve()
    if "artifacts" in resolved.parts:
        raise DryRunError("Dry run refuses to write under artifacts")
    try:
        resolved.relative_to(MAIN_CHECKOUT.resolve())
    except ValueError:
        return resolved
    raise DryRunError("Dry run refuses to write inside the main Chrome.ai checkout")


def _is_zero(value: object) -> bool:
    if value == 0 or value == 0.0:
        return True
    return isinstance(value, str) and value.strip() in {"0", "0.0", "0.00"}


def require_source_provenance(
    provenance: dict | None, source_raw: bytes, as_of: datetime,
) -> dict:
    """Check an existing tide capture. Does not download or rewrite it."""
    if not isinstance(provenance, dict):
        raise DryRunError("Missing source-attributed tide snapshot")
    required = (
        "source_url", "captured_at", "source_sha256",
        "station", "datum", "units", "timezone",
    )
    if any(provenance.get(key) in (None, "") for key in required):
        raise DryRunError("Missing source-attributed tide snapshot")
    captured = _aware(
        provenance.get("captured_at"),
        "Tide snapshot captured_at must be timezone-aware",
    )
    if captured > as_of:
        raise DryRunError("Tide snapshot was captured after the forecast as-of")
    if provenance.get("source_sha256") != sha(source_raw):
        raise DryRunError("Checksum mismatch")
    url = str(provenance["source_url"])
    if (
        "api.tidesandcurrents.noaa.gov" not in url
        or "station=9439040" not in url
        or "datum=MLLW" not in url
        or "units=english" not in url
    ):
        raise DryRunError("Missing source-attributed tide snapshot")
    if (
        provenance.get("station") != STATION
        or provenance.get("datum") != DATUM
        or provenance.get("units") not in {TIDE_UNITS, "english"}
        or provenance.get("timezone") != STATION_TIME_ZONE
    ):
        raise DryRunError("Missing source-attributed tide snapshot")
    return {
        "source_url": url,
        "captured_at": captured.isoformat(),
        "source_sha256": str(provenance["source_sha256"]),
        "station": STATION,
        "datum": DATUM,
        "units": TIDE_UNITS,
        "timezone": STATION_TIME_ZONE,
    }


def provenance_from_capture(manifest: dict, source_raw: bytes) -> dict:
    """Read provenance from an existing issuance manifest. Does not rewrite it."""
    if not isinstance(manifest, dict) or not manifest.get("issued_at_utc"):
        raise DryRunError("Missing source-attributed tide snapshot")
    if manifest.get("source_sha256") != sha(source_raw):
        raise DryRunError("Checksum mismatch")
    if manifest.get("model_artifact_sha256") != PINNED_RESEARCH_CANDIDATE_SHA256:
        raise DryRunError("Frozen Ridge candidate SHA-256 mismatch")
    try:
        captured = datetime.fromisoformat(str(manifest["issued_at_utc"]))
    except ValueError as exc:
        raise DryRunError("Tide snapshot captured_at must be timezone-aware") from exc
    return require_source_provenance({
        "source_url": manifest.get("source_url"),
        "captured_at": captured,
        "source_sha256": manifest.get("source_sha256"),
        "station": STATION,
        "datum": DATUM,
        "units": TIDE_UNITS,
        "timezone": STATION_TIME_ZONE,
    }, source_raw, captured)


def directory_hashes(folder: Path) -> dict[str, str]:
    folder = Path(folder)
    if not folder.is_dir():
        raise DryRunError(f"Missing source-attributed tide snapshot: {folder}")
    hashes = {
        path.name: sha(path.read_bytes())
        for path in sorted(folder.iterdir())
        if path.is_file()
    }
    if "noaa_issued_predicted_tides.csv" not in hashes or "issuance_manifest.json" not in hashes:
        raise DryRunError("Missing source-attributed tide snapshot")
    return hashes


def synthetic_tides() -> bytes:
    """Astronomical high/low fixture. These are not observed water levels."""
    lines = ["Date Time,Prediction,Type"]
    for day in range(1, 32):
        lines.append(f"2027-08-{day:02d} 06:00,{8 + day / 100:.2f},H")
        lines.append(f"2027-08-{day:02d} 12:00,{-1 + day / 100:.2f},L")
    return ("\n".join(lines) + "\n").encode("utf-8")


def synthetic_model() -> dict:
    """Small Ridge fixture that satisfies the shadow schema.

    The coefficients are fit inside this process on made-up rows. They are
    not the pinned 2014–2026 research candidate.
    """
    rows = []
    for year in range(2014, 2027):
        for day in (1, 10, 20, 30):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "year": year,
                "august_day": day,
                "tide_high_ft": 8 + year % 2 + day / 100,
                "tide_low_ft": -1 + day / 200,
                "tide_range_ft": 9 + year % 2 + day / 200,
                "chinook_cpue": 0.1 + 0.005 * day + 0.003 * (year - 2014),
            })
    return create_spec(
        pd.DataFrame(rows),
        {"fixture_sha256": "a" * 64, "synthetic_acceptance_fixture": True},
        created_utc="2026-11-11T08:00:00+00:00",
    )


def _primary_date(as_of: datetime) -> date:
    local = as_of.astimezone(LOCAL_TZ).date()
    target = local + timedelta(days=PRIMARY_HORIZON_DAYS)
    if target.year != 2027 or target.month != 8 or target <= local:
        raise DryRunError("Missing exact primary scoring horizon")
    return target


def _reject_other_target(row: dict) -> None:
    source = str(row.get("source", "")).lower()
    target = str(row.get("target", "")).lower()
    if source == "odfw" or "encounter" in target or ("cpue" in target and source != "wdfw"):
        raise DryRunError("ODFW encounter CPUE is a different target")


def _check_attached(rows: list[dict], as_of: datetime, max_age: timedelta) -> None:
    as_of_local = as_of.astimezone(LOCAL_TZ).date()
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        _reject_other_target(row)
        key = (str(row.get("source", "")), str(row.get("target", "")), str(row.get("date", "")))
        if not all(key):
            raise DryRunError("Observation row is missing a natural key")
        if key in seen:
            raise DryRunError("Duplicate natural key")
        seen.add(key)
        sample_day = date.fromisoformat(key[2])
        if sample_day > as_of_local:
            raise DryRunError("Future observation")
        if sample_day == as_of_local:
            raise DryRunError("Same-day observation is not a completed outcome")
        available = _aware(
            row.get("available_at"),
            "Observation available_at must be timezone-aware",
        )
        if available > as_of:
            raise DryRunError("Future observation")
        if as_of - available > max_age:
            raise DryRunError("Stale observation")
        marker = row.get("marker")
        if marker is not None and not isinstance(marker, str):
            raise DryRunError("Observation marker must be text")


def _ledger(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            raise DryRunError("Frozen record changed")
        rows.append(json.loads(line))
    return rows


def _prepare_frozen_inputs(
    *,
    source_raw: bytes,
    model_path: Path | None,
    source_provenance: dict | None,
    as_of: datetime,
) -> tuple[Path, bytes, dict]:
    """Validate the pinned model and the captured tides before any write."""
    if source_raw == synthetic_tides():
        raise DryRunError(
            "Synthetic tide fixture cannot satisfy a frozen-candidate replay"
        )
    provenance = require_source_provenance(source_provenance, source_raw, as_of)
    if model_path is None:
        raise DryRunError("Missing frozen Ridge candidate: None")
    model_path = Path(model_path)
    if not model_path.is_file():
        raise DryRunError(f"Missing frozen Ridge candidate: {model_path}")
    model_bytes = model_path.read_bytes()
    if sha(model_bytes) != PINNED_RESEARCH_CANDIDATE_SHA256:
        raise DryRunError("Frozen Ridge candidate SHA-256 mismatch")
    return model_path, model_bytes, provenance


def run_local_dry_run(
    *,
    source_raw: bytes | None,
    claimed_sha256: str,
    retrieved_at: datetime,
    as_of: datetime,
    output_root: Path,
    reference_clock: datetime | None = None,
    attached_rows: list[dict] | None = None,
    source_kind: str = "astronomical_prediction",
    max_observation_age: timedelta = MAX_OBSERVATION_AGE,
    model_path: Path | None = None,
    mode: str = MODE_SYNTHETIC,
    source_provenance: dict | None = None,
) -> dict:
    """Freeze one local shadow issuance, or raise before any forecast file exists.

    ``source_raw`` is the exact snapshot bytes. Predicted tides are the only
    model inputs. Attached observations are checked and then left unused.
    ``mode="synthetic"`` writes a fixture model. ``mode="frozen_candidate"``
    reads an existing pinned model and does not replace it.
    """
    output_root = _guard_output(output_root)
    as_of = _aware(as_of, "Forecast as-of must be timezone-aware")
    if reference_clock is not None:
        reference = _aware(reference_clock, "Reference clock must be timezone-aware")
        if as_of > reference:
            raise DryRunError("Forecast as-of is after the reference clock")
    if not isinstance(source_raw, bytes) or not source_raw.strip():
        raise DryRunError("Missing source snapshot")
    if sha(source_raw) != claimed_sha256:
        raise DryRunError("Checksum mismatch")
    retrieved = _aware(retrieved_at, "Snapshot retrieved_at must be timezone-aware")
    if retrieved > as_of:
        raise DryRunError("Snapshot retrieved after the forecast as-of")
    if source_kind not in {"astronomical_prediction", "observation"}:
        raise DryRunError("Unknown source kind")
    if source_kind == "observation":
        if as_of - retrieved > max_observation_age:
            raise DryRunError("Stale observation")
        raise DryRunError("Observation snapshot cannot supply Ridge features")
    if mode not in {MODE_SYNTHETIC, MODE_FROZEN}:
        raise DryRunError("Unknown dry-run mode")
    rows = list(attached_rows or [])
    _check_attached(rows, as_of, max_observation_age)
    primary = _primary_date(as_of)

    frozen_bytes = None
    provenance = None
    synthetic = mode == MODE_SYNTHETIC
    if mode == MODE_FROZEN:
        model_path, frozen_bytes, provenance = _prepare_frozen_inputs(
            source_raw=source_raw,
            model_path=model_path,
            source_provenance=source_provenance,
            as_of=as_of,
        )
        capture_mode = REPLAY_SOURCE_CAPTURE
    else:
        if model_path is not None and Path(model_path).is_file():
            if sha(Path(model_path).read_bytes()) == PINNED_RESEARCH_CANDIDATE_SHA256:
                raise DryRunError(
                    "Synthetic acceptance cannot use the frozen Ridge candidate"
                )
        capture_mode = SYNTHETIC_SOURCE_CAPTURE

    output_root.mkdir(parents=True, exist_ok=True)
    if synthetic and model_path is None:
        model_path = output_root / "synthetic_candidate_model.json"
    model_path = Path(model_path)
    try:
        if synthetic and not model_path.exists():
            with model_path.open("x", encoding="utf-8") as handle:
                json.dump(synthetic_model(), handle, indent=2, allow_nan=False)
                handle.write("\n")
        elif synthetic and model_path.exists():
            raise DryRunError("Frozen record already exists")
        issued = issue(
            model_path,
            output_root / "issued",
            year=2027,
            fetch=lambda _url: source_raw,
            clock=lambda: as_of,
            primary_horizon_days=PRIMARY_HORIZON_DAYS,
            source_capture_mode=capture_mode,
        )
    except FileExistsError as exc:
        raise DryRunError("Frozen record already exists") from exc
    except SourceFormatError as exc:
        if "Duplicate" in str(exc):
            raise DryRunError("Duplicate natural key") from exc
        raise DryRunError(str(exc)) from exc
    except ValueError as exc:
        if str(exc) in _HORIZON_ERRORS:
            raise DryRunError(str(exc)) from exc
        raise

    if frozen_bytes is not None and model_path.read_bytes() != frozen_bytes:
        raise DryRunError("Frozen Ridge candidate changed during replay")
    spec, model_hash = load_spec(model_path)
    if list(spec.get("features_in_order")) != list(FEATURES):
        raise DryRunError("Feature order does not match the frozen Ridge candidate")
    if mode == MODE_FROZEN:
        if model_hash != PINNED_RESEARCH_CANDIDATE_SHA256:
            raise DryRunError("Frozen Ridge candidate SHA-256 mismatch")
        if spec.get("model_id") != PINNED_MODEL_ID:
            raise DryRunError("Frozen Ridge candidate SHA-256 mismatch")
        if spec.get("approved_for_paid_forecasts") is not False:
            raise DryRunError("Frozen Ridge candidate changed during replay")

    folder = Path(issued["saved_to"])
    manifest_path = folder / "issuance_manifest.json"
    ledger_path = folder / "issued_shadow_predictions.jsonl"
    source_path = folder / "noaa_issued_predicted_tides.csv"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    predictions = _ledger(ledger_path)
    for row in predictions:
        if "actual_cpue" in row or "observed_cpue" in row:
            raise DryRunError("Issued row contains an outcome")
        if row.get("observations_used_from_forecast_year") is not False:
            raise DryRunError("Issued row used forecast-year observations")
        if set(FEATURES) - set(row):
            raise DryRunError("Feature order does not match the frozen Ridge candidate")
    try:
        designated = select_primary_scoring_record(
            predictions, as_of, horizon_days=PRIMARY_HORIZON_DAYS,
        )
    except ValueError as exc:
        raise DryRunError(str(exc)) from exc
    chosen = [
        row for row in predictions
        if row["forecast_date_local"] == primary.isoformat()
    ]
    if (
        len(chosen) != 1
        or designated["forecast_date_local"] != primary.isoformat()
        or manifest.get("primary_scoring_target_date") != primary.isoformat()
        or manifest.get("primary_scoring_horizon_calendar_days") != PRIMARY_HORIZON_DAYS
        or manifest.get("non_primary_rows_are_not_the_scoring_vintage") is not True
        or manifest.get("source_capture_mode") != capture_mode
    ):
        raise DryRunError("Missing exact primary scoring horizon")
    ledger_text = ledger_path.read_text()
    if "observed_cpue" in ledger_text or "actual_cpue" in ledger_text:
        raise DryRunError("Observation contaminated forecast inputs")
    for row in rows:
        marker = row.get("marker")
        if marker and marker in ledger_text:
            raise DryRunError("Observation contaminated forecast inputs")

    if provenance is None:
        source_captured_at = retrieved.isoformat()
        source_url = issued["source_url"]
        capture_is_agency = False
    else:
        source_captured_at = provenance["captured_at"]
        source_url = provenance["source_url"]
        capture_is_agency = True
    replay_label = "frozen_candidate_replay" if mode == MODE_FROZEN else "synthetic"
    body = {
        "schema": SCHEMA,
        "mode": replay_label,
        "synthetic_acceptance": synthetic,
        "synthetic_model_matches_pinned_research_candidate": (
            model_hash == PINNED_RESEARCH_CANDIDATE_SHA256
        ),
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "historical_forecast_issuance": False,
        "simulated_clock": True,
        "cpue_is_catch_probability": False,
        "approved_for_paid_forecasts": False,
        "target": TARGET,
        "target_series": "wdfw_retained_cpue",
        "odfw_encounter_cpue_used": False,
        "wdfw_retained_cpue_only": True,
        "model_id": spec["model_id"],
        "as_of_utc": as_of.isoformat(),
        "issued_at_utc": issued["issued_at_utc"],
        "source_retrieved_at_utc": retrieved.isoformat(),
        "source_captured_at_utc": source_captured_at,
        "source_captured_at_is_agency_capture": capture_is_agency,
        "source_capture_is_the_simulated_as_of": False,
        "source_capture_mode": capture_mode,
        "source_kind": source_kind,
        "source_url": source_url,
        "station": STATION,
        "datum": DATUM,
        "tide_height_units": TIDE_UNITS,
        "station_time_zone": STATION_TIME_ZONE,
        "primary_horizon_calendar_days": PRIMARY_HORIZON_DAYS,
        "primary_scoring_target_date": primary.isoformat(),
        "designated_scoring_records": 1,
        "non_primary_rows_are_not_the_scoring_vintage": True,
        "prediction_rows": len(predictions),
        "feature_columns": list(FEATURES),
        "observation_rows_supplied": len(rows),
        "observation_rows_used_as_features": 0,
        "model_artifact_sha256": model_hash,
        "source_sha256": sha(source_path.read_bytes()),
        "prediction_ledger_sha256": sha(ledger_path.read_bytes()),
        "issuance_manifest_sha256": sha(manifest_bytes),
        "later_observation_boundary": (
            "An outcome can be scored only after its available_at is later "
            "than the frozen issuance and on a later Pacific local date than "
            "the fishing date. Missing, closed, unsampled, and zero-effort "
            "days stay missing and are not stored as zero catch."
        ),
        "remote_immutable_storage_verified": False,
        "issuance_manifest_rewritten": False,
    }
    digest = sha(canonical_bytes(body))
    seal_path = folder / "dry_run_seal.json"
    with seal_path.open("x", encoding="utf-8") as handle:
        json.dump(
            {"body": body, "seal_sha256": digest},
            handle, indent=2, allow_nan=False,
        )
        handle.write("\n")
    if manifest_path.read_bytes() != manifest_bytes:
        raise DryRunError("Issuance manifest changed after it was sealed")
    return {
        "saved_to": str(folder),
        "model_path": str(model_path),
        "run_id": issued["run_id"],
        "seal": body,
        "seal_sha256": digest,
        "primary_row": {
            "forecast_date_local": chosen[0]["forecast_date_local"],
            "predicted_retained_chinook_cpue": chosen[0]["predicted_retained_chinook_cpue"],
            "fixed_seasonal_baseline_cpue": chosen[0]["fixed_seasonal_baseline_cpue"],
            "august_day": chosen[0]["august_day"],
            "tide_high_ft": chosen[0]["tide_high_ft"],
            "tide_low_ft": chosen[0]["tide_low_ft"],
            "tide_range_ft": chosen[0]["tide_range_ft"],
        },
    }


def evaluate_later(
    folder: Path,
    outcomes: list[dict],
    *,
    evaluated_at: datetime,
    evaluation_output: Path | None = None,
    outcome_provenance: str = "synthetic_fixture",
) -> dict:
    """Score a sealed dry run from a later outcome. Does not edit the seal.

    This rehearsal accepts only an explicitly synthetic outcome. A live WDFW
    result is not scored here and cannot be labeled as prospective skill.
    """
    if outcome_provenance != "synthetic_fixture":
        raise DryRunError(
            "Synthetic results cannot be presented as real-candidate or prospective performance"
        )
    folder = Path(folder)
    dest = None
    if evaluation_output is not None:
        dest = _guard_output(evaluation_output)
        if folder.resolve() == dest or folder.resolve() in dest.parents:
            raise DryRunError("Evaluation must not rewrite the frozen record")
    seal_path = folder / "dry_run_seal.json"
    seal_bytes = seal_path.read_bytes()
    payload = json.loads(seal_bytes)
    body = payload["body"]
    if sha(canonical_bytes(body)) != payload["seal_sha256"]:
        raise DryRunError("Frozen record changed")
    if (
        body.get("real_fisheries_performance")
        or body.get("prospective_skill_claim")
        or body.get("historical_forecast_issuance")
        or body.get("cpue_is_catch_probability")
        or body.get("approved_for_paid_forecasts")
    ):
        raise DryRunError(
            "Synthetic results cannot be presented as real-candidate or prospective performance"
        )
    if body.get("synthetic_acceptance") and body.get("mode") != "synthetic":
        raise DryRunError(
            "Synthetic results cannot be presented as real-candidate or prospective performance"
        )
    if body.get("mode") == "frozen_candidate_replay" and body.get("synthetic_acceptance"):
        raise DryRunError(
            "Synthetic results cannot be presented as real-candidate or prospective performance"
        )
    manifest_path = folder / "issuance_manifest.json"
    ledger_path = folder / "issued_shadow_predictions.jsonl"
    source_path = folder / "noaa_issued_predicted_tides.csv"
    current = {
        "issuance_manifest_sha256": sha(manifest_path.read_bytes()),
        "prediction_ledger_sha256": sha(ledger_path.read_bytes()),
        "source_sha256": sha(source_path.read_bytes()),
    }
    for key, digest in current.items():
        if digest != body[key]:
            raise DryRunError("Frozen record changed")
    before_manifest = manifest_path.read_bytes()
    before_ledger = ledger_path.read_bytes()
    before_source = source_path.read_bytes()
    evaluated = _aware(evaluated_at, "Evaluation time must be timezone-aware")
    issued = _aware(
        datetime.fromisoformat(body["issued_at_utc"]),
        "Forecast as-of must be timezone-aware",
    )
    if evaluated < issued:
        raise DryRunError("Evaluation before the forecast was frozen")
    by_date = {}
    for row in _ledger(ledger_path):
        day = row["forecast_date_local"]
        if day in by_date:
            raise DryRunError("Duplicate natural key")
        by_date[day] = row
    primary = body["primary_scoring_target_date"]
    seen: set[str] = set()
    errors: list[float] = []
    ignored = 0
    missing = 0
    for outcome in outcomes:
        _reject_other_target(outcome)
        day = str(outcome.get("forecast_date_local", ""))
        if day in seen:
            raise DryRunError("Duplicate natural key")
        seen.add(day)
        if day not in by_date:
            raise DryRunError("Unknown forecast date")
        if day != primary:
            ignored += 1
            continue
        status = outcome.get("sample_status")
        value = outcome.get("observed_cpue", None)
        if status != "observed_retained_cpue":
            if value is not None or _is_zero(value):
                raise DryRunError("Closed or missing catch is not a zero")
            missing += 1
            continue
        available = _aware(
            outcome.get("available_at"),
            "Observation available_at must be timezone-aware",
        )
        if available <= issued:
            raise DryRunError("Outcome available before the frozen forecast")
        if available.astimezone(LOCAL_TZ).date() <= date.fromisoformat(day):
            raise DryRunError("Same-day observation is not a completed outcome")
        if evaluated < available:
            raise DryRunError("Evaluation before the observation was available")
        if value is None or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise DryRunError("Observed retained CPUE is missing")
        errors.append(abs(float(by_date[day]["predicted_retained_chinook_cpue"]) - float(value)))
    report = {
        "schema": EVAL_SCHEMA,
        "mode": body.get("mode"),
        "synthetic_acceptance": body["synthetic_acceptance"],
        "outcome_provenance": "synthetic_fixture",
        "outcome_is_synthetic_fixture": True,
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "historical_forecast_issuance": False,
        "simulated_clock": body.get("simulated_clock"),
        "cpue_is_catch_probability": False,
        "target": body["target"],
        "target_series": "wdfw_retained_cpue",
        "primary_scoring_target_date": primary,
        "scored_primary_days": len(errors),
        "missing_primary_days": missing,
        "non_primary_outcomes_ignored": ignored,
        "mae": None if not errors else sum(errors) / len(errors),
        "mae_is_synthetic_fixture": True,
        "approved_for_paid_forecasts": False,
        "frozen_record_modified": False,
    }
    if dest is not None:
        before = {key: sha(path.read_bytes()) for key, path in (
            ("issuance_manifest_sha256", manifest_path),
            ("prediction_ledger_sha256", ledger_path),
            ("source_sha256", source_path),
        )}
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with dest.open("x", encoding="utf-8") as handle:
                json.dump(report, handle, indent=2, allow_nan=False)
                handle.write("\n")
        except FileExistsError as exc:
            raise DryRunError("Frozen record already exists") from exc
        for key, path in (
            ("issuance_manifest_sha256", manifest_path),
            ("prediction_ledger_sha256", ledger_path),
            ("source_sha256", source_path),
        ):
            if sha(path.read_bytes()) != before[key]:
                raise DryRunError("Frozen record changed")
    if (
        seal_path.read_bytes() != seal_bytes
        or manifest_path.read_bytes() != before_manifest
        or ledger_path.read_bytes() != before_ledger
        or source_path.read_bytes() != before_source
    ):
        raise DryRunError("Evaluation changed the sealed forecast")
    return report


def acceptance_summary(
    result: dict, *, python_version: str, evaluation: dict | None = None,
    command: str = COMMAND,
) -> dict:
    seal = result["seal"]
    synthetic = bool(seal["synthetic_acceptance"])
    blockers = [
        "Remote immutable storage is not verified.",
        "No live 2027 WDFW outcome is included, so this run has no prospective score.",
        "The production scheduler and live database were not contacted.",
        "PR #22 migrations are a reconstruction, are not fingerprinted against the live project, and must not be applied from this work.",
        "Integration jobs are not established as branch-protection required checks.",
    ]
    if synthetic:
        blockers.insert(1, "This fixture is not the pinned Ridge research candidate.")
    else:
        blockers.insert(
            1,
            "This is a simulated-clock replay of previously captured tide bytes, not a historical issuance and not prospective skill.",
        )
    summary = {
        "schema": SCHEMA,
        "command": command,
        "mode": seal["mode"],
        "model_id": seal["model_id"],
        "as_of_utc": seal["as_of_utc"],
        "source_captured_at_utc": seal["source_captured_at_utc"],
        "source_captured_at_is_agency_capture": seal["source_captured_at_is_agency_capture"],
        "source_capture_is_the_simulated_as_of": False,
        "source_capture_mode": seal["source_capture_mode"],
        "source_url": seal["source_url"],
        "station": seal["station"],
        "datum": seal["datum"],
        "tide_height_units": seal["tide_height_units"],
        "station_time_zone": seal["station_time_zone"],
        "primary_scoring_target_date": seal["primary_scoring_target_date"],
        "primary_horizon_calendar_days": PRIMARY_HORIZON_DAYS,
        "designated_scoring_records": 1,
        "prediction_rows": seal["prediction_rows"],
        "feature_columns": seal["feature_columns"],
        "observation_rows_supplied": seal["observation_rows_supplied"],
        "observation_rows_used_as_features": 0,
        "primary_row": result["primary_row"],
        "model_artifact_sha256": seal["model_artifact_sha256"],
        "pinned_research_candidate_sha256": PINNED_RESEARCH_CANDIDATE_SHA256,
        "synthetic_model_matches_pinned_research_candidate": seal[
            "synthetic_model_matches_pinned_research_candidate"
        ],
        "source_sha256": seal["source_sha256"],
        "prediction_ledger_sha256": seal["prediction_ledger_sha256"],
        "issuance_manifest_sha256": seal["issuance_manifest_sha256"],
        "seal_sha256": result["seal_sha256"],
        "run_id": result["run_id"],
        "synthetic_acceptance": synthetic,
        "historical_forecast_issuance": False,
        "simulated_clock": True,
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "cpue_is_catch_probability": False,
        "target": TARGET,
        "target_series": "wdfw_retained_cpue",
        "odfw_encounter_cpue_used": False,
        "remote_immutable_storage_verified": False,
        "python": python_version,
        "failure_modes_covered_by_tests": [
            "one_seven_day_scoring_record",
            "outcomes_excluded_from_features",
            "missing_closed_unsampled_zero_effort_not_zero_catch",
            "wdfw_retained_separated_from_odfw_encounter",
            "wrong_model_or_input_hash_before_issuance",
            "repeated_or_interrupted_run_cannot_overwrite",
            "evaluation_cannot_modify_seal",
            "tamper_duplicate_and_invalid_timestamp_fail_closed",
            "synthetic_cannot_be_labeled_as_candidate_performance",
            "missing_source",
            "duplicate_natural_key",
            "stale_observation",
            "checksum_mismatch",
            "timestamp_manipulation",
        ],
        "deployment_blockers": blockers,
    }
    if evaluation is not None:
        summary["later_evaluation"] = {
            "outcome_provenance": "synthetic_fixture",
            "outcome_is_synthetic_fixture": True,
            "mae": evaluation["mae"],
            "mae_is_synthetic_fixture": True,
            "scored_primary_days": evaluation["scored_primary_days"],
            "real_fisheries_performance": False,
            "prospective_skill_claim": False,
            "frozen_record_modified": False,
        }
    return summary


def _write_json(path: Path, payload: dict) -> None:
    """Create a summary exclusively. An identical rerun leaves the file unchanged."""
    dest = _guard_output(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if dest.exists():
        if dest.read_bytes() != encoded:
            raise DryRunError("Frozen record already exists")
        return
    try:
        with dest.open("xb") as handle:
            handle.write(encoded)
    except FileExistsError as exc:
        if not dest.is_file() or dest.read_bytes() != encoded:
            raise DryRunError("Frozen record already exists") from exc


def _synthetic_later_outcome(primary: str) -> dict:
    fishing = date.fromisoformat(primary)
    available = datetime(
        fishing.year, fishing.month, fishing.day, 18, tzinfo=LOCAL_TZ,
    ) + timedelta(days=1)
    return {
        "source": "wdfw",
        "target": "retained_cpue",
        "forecast_date_local": primary,
        "sample_status": "observed_retained_cpue",
        "observed_cpue": 0.25,
        "available_at": available.astimezone(timezone.utc),
    }


def _score_synthetic_outcome(result: dict, output_root: Path, name: str) -> dict:
    outcome = _synthetic_later_outcome(result["seal"]["primary_scoring_target_date"])
    return evaluate_later(
        Path(result["saved_to"]),
        [outcome],
        evaluated_at=outcome["available_at"] + timedelta(hours=1),
        evaluation_output=Path(output_root) / "evaluations" / f"{name}.json",
        outcome_provenance="synthetic_fixture",
    )


def _run_frozen_replay(
    *, model: Path, tide_snapshot: Path, tide_manifest: Path,
    output_root: Path, as_of: datetime,
) -> dict:
    model = Path(model)
    snapshot = Path(tide_snapshot)
    manifest_path = Path(tide_manifest)
    if not snapshot.is_file() or not manifest_path.is_file():
        raise DryRunError("Missing source-attributed tide snapshot")
    capture_dir = manifest_path.parent
    before = directory_hashes(capture_dir)
    if not model.is_file():
        raise DryRunError(f"Missing frozen Ridge candidate: {model}")
    model_before = model.read_bytes()
    raw = snapshot.read_bytes()
    manifest = json.loads(manifest_path.read_text())
    provenance = provenance_from_capture(manifest, raw)
    try:
        captured_at = datetime.fromisoformat(provenance["captured_at"])
    except ValueError as exc:
        raise DryRunError("Tide snapshot captured_at must be timezone-aware") from exc
    provenance = {**provenance, "captured_at": captured_at}
    result = run_local_dry_run(
        source_raw=raw,
        claimed_sha256=sha(raw),
        retrieved_at=captured_at,
        as_of=as_of,
        reference_clock=as_of,
        output_root=output_root,
        mode=MODE_FROZEN,
        model_path=model,
        source_provenance=provenance,
    )
    if directory_hashes(capture_dir) != before or model.read_bytes() != model_before:
        raise DryRunError("Frozen Ridge candidate changed during replay")
    result["original_capture"] = {
        "run_id": manifest.get("run_id"),
        "issued_at_utc": manifest.get("issued_at_utc"),
        "source_capture_mode": manifest.get("source_capture_mode"),
        "source_sha256": manifest.get("source_sha256"),
        "model_artifact_sha256": manifest.get("model_artifact_sha256"),
        "rehearsal_is_that_issuance": False,
        "note": (
            "Previously captured NOAA bytes. This rehearsal did not re-download "
            "them and did not issue them on the original capture timestamp."
        ),
    }
    return result


def _run_synthetic(output_root: Path, as_of: datetime) -> dict:
    raw = synthetic_tides()
    return run_local_dry_run(
        source_raw=raw,
        claimed_sha256=sha(raw),
        retrieved_at=as_of - timedelta(hours=1),
        as_of=as_of,
        reference_clock=as_of,
        output_root=output_root,
        mode=MODE_SYNTHETIC,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=("synthetic", "frozen-candidate", "rehearsal"),
        default="synthetic",
    )
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    parser.add_argument("--as-of", default=DEFAULT_AS_OF)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--tide-snapshot", type=Path)
    parser.add_argument("--tide-manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        as_of = datetime.fromisoformat(args.as_of)
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise DryRunError("Forecast as-of must be timezone-aware")
        import platform
        python_version = platform.python_version()
        if args.mode == "synthetic":
            result = _run_synthetic(args.output_root, as_of)
            evaluation = _score_synthetic_outcome(result, args.output_root, "synthetic")
            summary = acceptance_summary(
                result, python_version=python_version, evaluation=evaluation,
            )
            _write_json(args.summary_json, summary)
        else:
            if args.model is None:
                raise DryRunError("Missing frozen Ridge candidate: None")
            if args.tide_snapshot is None or args.tide_manifest is None:
                raise DryRunError("Missing source-attributed tide snapshot")
            # Check the pinned model and capture before either half writes.
            # A rehearsal must not leave a synthetic issuance behind when the
            # frozen candidate cannot be replayed.
            if not args.model.is_file():
                raise DryRunError(f"Missing frozen Ridge candidate: {args.model}")
            if sha(args.model.read_bytes()) != PINNED_RESEARCH_CANDIDATE_SHA256:
                raise DryRunError("Frozen Ridge candidate SHA-256 mismatch")
            if not args.tide_snapshot.is_file() or not args.tide_manifest.is_file():
                raise DryRunError("Missing source-attributed tide snapshot")
            if args.mode == "frozen-candidate":
                result = _run_frozen_replay(
                    model=args.model,
                    tide_snapshot=args.tide_snapshot,
                    tide_manifest=args.tide_manifest,
                    output_root=args.output_root,
                    as_of=as_of,
                )
                evaluation = _score_synthetic_outcome(result, args.output_root, "frozen")
                summary = acceptance_summary(
                    result, python_version=python_version, evaluation=evaluation,
                    command=REHEARSAL_COMMAND,
                )
                summary["original_capture"] = result["original_capture"]
                _write_json(args.summary_json, summary)
            else:
                synthetic_result = _run_synthetic(args.output_root / "synthetic", as_of)
                synthetic_eval = _score_synthetic_outcome(
                    synthetic_result, args.output_root / "synthetic", "synthetic",
                )
                frozen_result = _run_frozen_replay(
                    model=args.model,
                    tide_snapshot=args.tide_snapshot,
                    tide_manifest=args.tide_manifest,
                    output_root=args.output_root / "frozen",
                    as_of=as_of,
                )
                frozen_eval = _score_synthetic_outcome(
                    frozen_result, args.output_root / "frozen", "frozen",
                )
                synthetic_summary = acceptance_summary(
                    synthetic_result, python_version=python_version,
                    evaluation=synthetic_eval,
                )
                frozen_summary = acceptance_summary(
                    frozen_result, python_version=python_version,
                    evaluation=frozen_eval, command=REHEARSAL_COMMAND,
                )
                frozen_summary["original_capture"] = frozen_result["original_capture"]
                if synthetic_summary["synthetic_acceptance"] is not True:
                    raise DryRunError(
                        "Synthetic results cannot be presented as real-candidate or prospective performance"
                    )
                if (
                    synthetic_summary["model_artifact_sha256"]
                    == PINNED_RESEARCH_CANDIDATE_SHA256
                    or frozen_summary["synthetic_acceptance"] is not False
                    or frozen_summary["model_artifact_sha256"]
                    != PINNED_RESEARCH_CANDIDATE_SHA256
                    or frozen_summary["real_fisheries_performance"] is not False
                    or frozen_summary["prospective_skill_claim"] is not False
                ):
                    raise DryRunError(
                        "Synthetic results cannot be presented as real-candidate or prospective performance"
                    )
                summary = {
                    "schema": REHEARSAL_SCHEMA,
                    "command": REHEARSAL_COMMAND,
                    "real_fisheries_performance": False,
                    "prospective_skill_claim": False,
                    "historical_forecast_issuance": False,
                    "simulated_clock": True,
                    "synthetic_acceptance": synthetic_summary,
                    "frozen_candidate_replay": frozen_summary,
                }
                _write_json(args.summary_json, summary)
    except DryRunError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if summary.get("schema") == REHEARSAL_SCHEMA:
        synthetic_section = summary["synthetic_acceptance"]
        frozen_section = summary["frozen_candidate_replay"]
        print(
            "rehearsal synthetic_primary={synthetic_primary} "
            "frozen_primary={frozen_primary} frozen_model={frozen_model} "
            "frozen_source={frozen_source} captured_at={captured} "
            "as_of={as_of} real_fisheries_performance=False "
            "prospective_skill_claim=False".format(
                synthetic_primary=synthetic_section["primary_scoring_target_date"],
                frozen_primary=frozen_section["primary_scoring_target_date"],
                frozen_model=frozen_section["model_artifact_sha256"],
                frozen_source=frozen_section["source_sha256"],
                captured=frozen_section["source_captured_at_utc"],
                as_of=frozen_section["as_of_utc"],
            )
        )
        return
    print(
        "mode={mode} synthetic={synthetic} primary={primary} "
        "model={model} real_fisheries_performance={real} "
        "prospective_skill_claim={skill}".format(
            mode=summary["mode"],
            synthetic=summary["synthetic_acceptance"],
            primary=summary["primary_scoring_target_date"],
            model=summary["model_artifact_sha256"],
            real=summary["real_fisheries_performance"],
            skill=summary["prospective_skill_claim"],
        )
    )


if __name__ == "__main__":
    main()
