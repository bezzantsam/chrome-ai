"""Issue reproducible, timestamped *shadow* Chinook forecasts for future August dates.

Downloads NOAA astronomical PREDICTIONS, not observed tides; writes one
new, never-overwritten local issuance directory. No catch outcomes, training,
public forecast, subscription or model promotion is triggered.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .refresh_sources import download_bytes
from .shadow_model import FEATURES, TARGET, load_spec, shadow_predict
from .staging import parse_noaa_predictions

NOAA_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
STATION = "9439040"
LOCAL_TZ = ZoneInfo("America/Los_Angeles")
SCHEMA = "chrome-ai-shadow-forecast-issuance-v1"
PRIMARY_HORIZON_DAYS = 7
LIVE_SOURCE_CAPTURE = "live_verified_https_at_issue"
SYNTHETIC_SOURCE_CAPTURE = "synthetic_fixture_not_a_live_capture"
REPLAY_SOURCE_CAPTURE = "previously_captured_bytes_replayed_under_simulated_clock"
SOURCE_CAPTURE_MODES = {
    LIVE_SOURCE_CAPTURE,
    SYNTHETIC_SOURCE_CAPTURE,
    REPLAY_SOURCE_CAPTURE,
}


def canonical_bytes(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def tide_url(year: int) -> str:
    if year < 2027 or year > 2100:
        raise ValueError("Only future 2027+ August shadow forecasts are supported")
    args = {
        "product": "predictions", "application": "chrome_ai_shadow",
        "begin_date": f"{year}0801", "end_date": f"{year}0831",
        "datum": "MLLW", "station": STATION, "time_zone": "lst_ldt",
        "units": "english", "interval": "hilo", "format": "csv",
    }
    return NOAA_URL + "?" + urlencode(args)


def validate_noaa_august(raw: bytes, year: int) -> pd.DataFrame:
    """Reject missing dates, observed tide datasets and inconsistent heights."""
    if not isinstance(raw, bytes) or not raw.strip():
        raise ValueError("Missing NOAA forecast source bytes")
    _, daily = parse_noaa_predictions(raw)
    required = {"date", "tide_high_ft", "tide_low_ft", "tide_range_ft"}
    if not required.issubset(daily):
        raise ValueError("Incomplete NOAA predicted-tide data")
    expected = [f"{year}-08-{day:02d}" for day in range(1, 32)]
    if daily.date.duplicated().any() or sorted(daily.date.tolist()) != expected:
        raise ValueError("NOAA August predicted tides are incomplete or out-of-year")
    for col in ("tide_high_ft", "tide_low_ft", "tide_range_ft"):
        daily[col] = pd.to_numeric(daily[col], errors="coerce")
    x = daily[["tide_high_ft", "tide_low_ft", "tide_range_ft"]].to_numpy()
    if not np.isfinite(x).all() or np.any(np.abs(x) > 40):
        raise ValueError("Invalid NOAA tide heights")
    if (daily.tide_high_ft.lt(daily.tide_low_ft).any()
            or not np.allclose(daily.tide_range_ft,
                               daily.tide_high_ft - daily.tide_low_ft,
                               atol=1e-6)):
        raise ValueError("NOAA tide heights/range disagree")
    return daily.sort_values("date").reset_index(drop=True)


def select_primary_scoring_record(
    records: list[dict], issued_at_utc: datetime, *, horizon_days: int = PRIMARY_HORIZON_DAYS,
) -> dict:
    """Return the single row issued exactly ``horizon_days`` local days ahead.

    Extra rows in a batch are not the scoring vintage. A missing horizon stays
    missing. Same-day and earlier dates, and any carried outcome, are refused.
    """
    if horizon_days != PRIMARY_HORIZON_DAYS:
        raise ValueError("Primary scoring horizon is fixed at 7 calendar days")
    if issued_at_utc.tzinfo is None or issued_at_utc.utcoffset() is None:
        raise ValueError("Issuance time must be timezone-aware")
    issue_local = issued_at_utc.astimezone(LOCAL_TZ).date()
    target = issue_local + timedelta(days=horizon_days)
    chosen = None
    for row in records:
        if "actual_cpue" in row or "observed_cpue" in row:
            raise ValueError("Issued row contains an outcome")
        if row.get("observations_used_from_forecast_year") is not False:
            raise ValueError("Issued row used forecast-year observations")
        fishing_day = date.fromisoformat(str(row["forecast_date_local"]))
        if fishing_day <= issue_local:
            raise ValueError("Forecast is not strictly future as of issuance")
        if fishing_day == target:
            if chosen is not None:
                raise ValueError("Duplicate primary scoring date")
            chosen = row
    if chosen is None:
        raise ValueError("Missing exact primary scoring horizon")
    return chosen


def build_shadow_predictions(
    model: dict, source_raw: bytes, *,
    forecast_year: int, issued_at_utc: datetime,
    model_sha256: str, source_sha256: str,
) -> list[dict]:
    if issued_at_utc.tzinfo is None or issued_at_utc.utcoffset() is None:
        raise ValueError("Issuance time must be timezone-aware")
    issued = issued_at_utc.astimezone(timezone.utc)
    issue_date_local = issued.astimezone(LOCAL_TZ).date()
    tide = validate_noaa_august(source_raw, forecast_year)
    tide = tide.loc[
        pd.to_datetime(tide.date).dt.date.gt(issue_date_local)
    ].copy()
    if tide.empty:
        raise ValueError("No unobserved future fishing dates: refuse retrospective issuance")
    tide["august_day"] = pd.to_datetime(tide.date).dt.day
    x = tide[list(FEATURES)]
    pred = shadow_predict(model, x, year=forecast_year)
    baseline = np.asarray(model["seasonal_reference_by_august_day"], dtype=float)
    rows = []
    for (row, value) in zip(tide.itertuples(index=False), pred):
        d = str(row.date)
        attrs = {
            "schema": SCHEMA,
            "issued_at_utc": issued.isoformat(),
            "forecast_date_local": d,
            "station_time_zone": "America/Los_Angeles",
            "forecast_year": forecast_year,
            "model_id": model["model_id"],
            "model_artifact_sha256": model_sha256,
            "noaa_predicted_tides_sha256": source_sha256,
            "target_definition": TARGET,
            "mode": "shadow_not_public",
            "predicted_retained_chinook_cpue": float(value),
            "fixed_seasonal_baseline_cpue": float(
                baseline[int(row.august_day)-1]
            ),
            "august_day": int(row.august_day),
            "tide_high_ft": float(row.tide_high_ft),
            "tide_low_ft": float(row.tide_low_ft),
            "tide_range_ft": float(row.tide_range_ft),
            "regulation_status": "not_verified_for_fishing_date",
            "observations_used_from_forecast_year": False,
        }
        attrs["prediction_id"] = sha(canonical_bytes(attrs))
        rows.append(attrs)
    return rows


def issue(
    model_path: Path, output_root: Path, *,
    year: int = 2027, fetch=download_bytes,
    clock=lambda: datetime.now(timezone.utc),
    primary_horizon_days: int | None = None,
    source_capture_mode: str = LIVE_SOURCE_CAPTURE,
) -> dict:
    if source_capture_mode not in SOURCE_CAPTURE_MODES:
        raise ValueError("Unknown source capture mode")
    model, model_hash = load_spec(model_path)
    url = tide_url(year)
    raw = fetch(url)
    if not isinstance(raw, bytes):
        raise ValueError("NOAA source fetch must return original raw bytes")
    now = clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Issue timestamp requires an aware UTC clock")
    issued = now.astimezone(timezone.utc)
    source_hash = sha(raw)
    records = build_shadow_predictions(
        model, raw, forecast_year=year, issued_at_utc=issued,
        model_sha256=model_hash, source_sha256=source_hash,
    )
    primary = None
    if primary_horizon_days is not None:
        # Identify the scoring row before any file is written. Other future
        # rows may remain in the ledger; they are not this vintage.
        primary = select_primary_scoring_record(
            records, issued, horizon_days=primary_horizon_days,
        )
    # A distinct issuance folder per run; no same-name overwrites.
    run_id = (issued.strftime("%Y%m%dT%H%M%S%fZ")
              + "-" + model_hash[:8] + "-" + source_hash[:8])
    folder = Path(output_root) / str(year) / run_id
    folder.mkdir(parents=True, exist_ok=False)
    tide_file = folder / "noaa_issued_predicted_tides.csv"
    prediction_file = folder / "issued_shadow_predictions.jsonl"
    tide_file.write_bytes(raw)
    with prediction_file.open("x", encoding="utf-8") as handle:
        for row in records:
            handle.write(canonical_bytes(row).decode("utf-8") + "\n")
    result = {
        "schema": SCHEMA,
        "status": "issued_shadow_not_public_or_validated",
        "run_id": run_id,
        "issued_at_utc": issued.isoformat(),
        "target_year": year,
        "source_url": url,
        "source_kind": "NOAA forecast astronomical high-low tides",
        "source_sha256": source_hash,
        "model_id": model["model_id"],
        "model_artifact_sha256": model_hash,
        "model_train_through_year": model["max_training_year"],
        "prediction_rows": len(records),
        "first_forecast_date": records[0]["forecast_date_local"],
        "last_forecast_date": records[-1]["forecast_date_local"],
        "prediction_ledger_sha256": sha(prediction_file.read_bytes()),
        "source_capture_mode": source_capture_mode,
        "target_outcomes_ingested": False,
        "frozen_2027_sunrise_hypothesis_modified": False,
        "allow_automatic_retraining": False,
        "allow_model_promotion": False,
        "public_advice_enabled": False,
        "billing_enabled": False,
        "remote_immutable_storage_verified": False,
        "primary_scoring_horizon_calendar_days": (
            None if primary is None else primary_horizon_days
        ),
        "primary_scoring_target_date": (
            None if primary is None else primary["forecast_date_local"]
        ),
        "non_primary_rows_are_not_the_scoring_vintage": primary is not None,
        "caveat": (
            "Forward-date model outputs preserved in a SHA-audited local "
            "shadow ledger. Data remain unapproved for paid advice. Local "
            "files alone are not tamper-proof; archive issuance to an "
            "independent time-stamped remote store before prospective claims."
        ),
    }
    manifest = folder / "issuance_manifest.json"
    with manifest.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, allow_nan=False)
        handle.write("\n")
    return {**result, "saved_to": str(folder)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int, default=2027)
    p.add_argument("--model", type=Path, default=Path(
        "artifacts/shadow_models/chinook_ridge_2027_v1.json"))
    p.add_argument("--output-root", type=Path,
                   default=Path("outputs/prospective_shadow"))
    args = p.parse_args(argv)
    report = issue(args.model, args.output_root, year=args.year)
    print("CHROME-AI FUTURE-DATE SHADOW ISSUANCE — RESEARCH ONLY")
    print("Issued UTC:", report["issued_at_utc"])
    print("Forecast dates:", report["first_forecast_date"], "to",
          report["last_forecast_date"])
    print("Predictions archived:", report["prediction_rows"])
    print("Model SHA-256:", report["model_artifact_sha256"])
    print("NOAA SHA-256:", report["source_sha256"])
    print("Saved:", report["saved_to"])
    print("No 2027 outcomes; no public guidance; no automatic retraining.")
    print("Local copies must be timestamped off-device to establish independent proof.")


if __name__ == "__main__":
    main()
