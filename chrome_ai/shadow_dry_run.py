"""Local-only 2027 Chinook shadow-forecast dry run.

The run freezes a synthetic issuance from bytes already in hand. It does not
download agency data, open a database, or score real 2027 fishing. WDFW
retained CPUE is the only target. That rate is not a probability of catch,
and ODFW encounter CPUE is refused.

Default clock for the acceptance record:
2027-07-25T20:00:00+00:00 (13:00 America/Los_Angeles), primary date 2027-08-01.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path

import pandas as pd

from .shadow_forecast import LOCAL_TZ, canonical_bytes, issue, sha
from .shadow_model import FEATURES, TARGET, create_spec
from .staging import SourceFormatError

SCHEMA = "chrome-ai-local-shadow-dry-run-v1"
EVAL_SCHEMA = "chrome-ai-local-shadow-dry-run-evaluation-v1"
PRIMARY_HORIZON_DAYS = 7
MAX_OBSERVATION_AGE = timedelta(hours=48)
DEFAULT_AS_OF = "2027-07-25T20:00:00+00:00"
PINNED_RESEARCH_CANDIDATE_SHA256 = (
    "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
)
MAIN_CHECKOUT = Path("/Users/sambezzant/chrome-ai")
COMMAND = (
    "python -m chrome_ai.shadow_dry_run "
    "--output-root <local-dir> "
    "--summary-json research_results/shadow_dry_run_acceptance.json"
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
) -> dict:
    """Freeze one local shadow issuance, or raise before any forecast file exists.

    ``source_raw`` is the exact snapshot bytes. Predicted tides are the only
    model inputs. Attached observations are checked and then left unused.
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
    rows = list(attached_rows or [])
    _check_attached(rows, as_of, max_observation_age)
    primary = _primary_date(as_of)

    output_root.mkdir(parents=True, exist_ok=True)
    synthetic = model_path is None
    if synthetic:
        model_path = output_root / "synthetic_candidate_model.json"
    model_path = Path(model_path)
    try:
        if synthetic:
            with model_path.open("x", encoding="utf-8") as handle:
                json.dump(synthetic_model(), handle, indent=2, allow_nan=False)
                handle.write("\n")
        issued = issue(
            model_path,
            output_root / "issued",
            year=2027,
            fetch=lambda _url: source_raw,
            clock=lambda: as_of,
        )
    except FileExistsError as exc:
        raise DryRunError("Frozen record already exists") from exc
    except SourceFormatError as exc:
        if "Duplicate" in str(exc):
            raise DryRunError("Duplicate natural key") from exc
        raise DryRunError(str(exc)) from exc

    folder = Path(issued["saved_to"])
    manifest_path = folder / "issuance_manifest.json"
    ledger_path = folder / "issued_shadow_predictions.jsonl"
    source_path = folder / "noaa_issued_predicted_tides.csv"
    manifest_bytes = manifest_path.read_bytes()
    predictions = _ledger(ledger_path)
    for row in predictions:
        if "actual_cpue" in row or "observed_cpue" in row:
            raise DryRunError("Issued row contains an outcome")
        if row.get("observations_used_from_forecast_year") is not False:
            raise DryRunError("Issued row used forecast-year observations")
    chosen = [row for row in predictions if row["forecast_date_local"] == primary.isoformat()]
    if len(chosen) != 1:
        raise DryRunError("Missing exact primary scoring horizon")
    ledger_text = ledger_path.read_text()
    for row in rows:
        marker = row.get("marker")
        if marker and marker in ledger_text:
            raise DryRunError("Observation contaminated forecast inputs")

    model_hash = sha(model_path.read_bytes())
    body = {
        "schema": SCHEMA,
        "synthetic_acceptance": synthetic,
        "synthetic_model_matches_pinned_research_candidate": (
            model_hash == PINNED_RESEARCH_CANDIDATE_SHA256
        ),
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "cpue_is_catch_probability": False,
        "approved_for_paid_forecasts": False,
        "target": TARGET,
        "target_series": "wdfw_retained_cpue",
        "odfw_encounter_cpue_used": False,
        "wdfw_retained_cpue_only": True,
        "as_of_utc": as_of.isoformat(),
        "issued_at_utc": issued["issued_at_utc"],
        "source_retrieved_at_utc": retrieved.isoformat(),
        "source_kind": source_kind,
        "primary_horizon_calendar_days": PRIMARY_HORIZON_DAYS,
        "primary_scoring_target_date": primary.isoformat(),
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
            "the fishing date. Missing and closed days stay missing."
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
) -> dict:
    """Score a sealed dry run from later WDFW outcomes. Does not edit the seal."""
    folder = Path(folder)
    dest = None
    if evaluation_output is not None:
        dest = _guard_output(evaluation_output)
        if folder.resolve() == dest or folder.resolve() in dest.parents:
            raise DryRunError("Evaluation must not rewrite the frozen record")
    payload = json.loads((folder / "dry_run_seal.json").read_text())
    body = payload["body"]
    if sha(canonical_bytes(body)) != payload["seal_sha256"]:
        raise DryRunError("Frozen record changed")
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
            if value == 0 or value == 0.0:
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
        "synthetic_acceptance": body["synthetic_acceptance"],
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "cpue_is_catch_probability": False,
        "target": body["target"],
        "target_series": "wdfw_retained_cpue",
        "primary_scoring_target_date": primary,
        "scored_primary_days": len(errors),
        "missing_primary_days": missing,
        "non_primary_outcomes_ignored": ignored,
        "mae": None if not errors else sum(errors) / len(errors),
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
        with dest.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, allow_nan=False)
            handle.write("\n")
        for key, path in (
            ("issuance_manifest_sha256", manifest_path),
            ("prediction_ledger_sha256", ledger_path),
            ("source_sha256", source_path),
        ):
            if sha(path.read_bytes()) != before[key]:
                raise DryRunError("Frozen record changed")
    return report


def acceptance_summary(result: dict, *, python_version: str) -> dict:
    seal = result["seal"]
    return {
        "schema": SCHEMA,
        "command": COMMAND,
        "as_of_utc": seal["as_of_utc"],
        "primary_scoring_target_date": seal["primary_scoring_target_date"],
        "primary_horizon_calendar_days": PRIMARY_HORIZON_DAYS,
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
        "synthetic_acceptance": seal["synthetic_acceptance"],
        "real_fisheries_performance": False,
        "prospective_skill_claim": False,
        "cpue_is_catch_probability": False,
        "target": TARGET,
        "odfw_encounter_cpue_used": False,
        "remote_immutable_storage_verified": False,
        "python": python_version,
        "failure_modes_covered_by_tests": [
            "missing_source",
            "duplicate_natural_key",
            "stale_observation",
            "checksum_mismatch",
            "timestamp_manipulation",
            "future_observation",
            "same_day_outcome",
            "odfw_encounter_target",
            "closed_day_as_zero",
            "frozen_record_rewrite",
        ],
        "deployment_blockers": [
            "Remote immutable storage is not verified.",
            "This fixture is not the pinned Ridge research candidate.",
            "No 2027 WDFW outcome is included, so this run has no prospective score.",
            "The production scheduler and live database were not contacted.",
            "PR #22 migrations are not fingerprinted against the live project.",
            "PR #23 is still a merge conflict on the readiness stack.",
        ],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    parser.add_argument("--as-of", default=DEFAULT_AS_OF)
    args = parser.parse_args(argv)
    as_of = datetime.fromisoformat(args.as_of)
    raw = synthetic_tides()
    result = run_local_dry_run(
        source_raw=raw,
        claimed_sha256=sha(raw),
        retrieved_at=as_of - timedelta(hours=1),
        as_of=as_of,
        reference_clock=as_of,
        output_root=args.output_root,
    )
    import platform
    summary = acceptance_summary(result, python_version=platform.python_version())
    summary_path = _guard_output(args.summary_json)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with summary_path.open("x", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2, allow_nan=False)
        handle.write("\n")
    print(
        "synthetic={synthetic} primary={primary} rows={rows} "
        "real_fisheries_performance={real}".format(
            synthetic=summary["synthetic_acceptance"],
            primary=summary["primary_scoring_target_date"],
            rows=summary["prediction_rows"],
            real=summary["real_fisheries_performance"],
        )
    )


if __name__ == "__main__":
    main()
