"""Retrospective Chinook Ridge vs lagged wave height, NOAA NDBC buoy 46243.

Only archived 2014–2025 ocean data. Waves are UTC daily means and a
three-day calendar lag; historical forecast publication timing is unverified.
Keep WDFW data and the frozen 2027 prospective experiment untouched.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models
from .environment_backfill import verified_cached_year
from .provisional_eval import load_audited_views, select_audited_august

FIRST_YEAR, LAST_YEAR = 2014, 2025
STATION = "46243"
SOURCE = f"ndbc_{STATION}_historical"
FEATURE = "wave_height_lag3d"
LAG_DAYS = 3
BASE_FEATURES = tuple(FEATURE_SETS["season_tides"])
TARGET = "chinook_cpue"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_wave_history(folder: Path) -> tuple[pd.DataFrame, dict]:
    """Validate entire archived years and read buoy-specific dated wave means."""
    folder = Path(folder)
    frames, evidence = [], {}
    for year in range(FIRST_YEAR, LAST_YEAR + 1):
        manifest = verified_cached_year(folder, year)
        if manifest is None:
            raise ValueError(f"{year}: incomplete archive or failed SHA verification")
        entry = manifest["sources"][SOURCE]
        path = folder / f"{SOURCE}_{year}_daily.csv"
        day = pd.read_csv(path, dtype={"station": str})
        required = {"station", "date_utc", "wvht_valid_samples", "wvht_daily_mean"}
        if not required.issubset(day):
            raise ValueError(f"{year}: missing NDBC fields {sorted(required-set(day))}")
        if day.empty or day.station.isna().any() or not day.station.eq(STATION).all():
            raise ValueError(f"{year}: invalid NDBC station")
        day["date"] = pd.to_datetime(day["date_utc"], errors="coerce", utc=True)
        if day.date.isna().any() or not day.date.dt.year.eq(year).all():
            raise ValueError(f"{year}: invalid NDBC dates")
        if day.date.duplicated().any():
            raise ValueError(f"{year}: duplicate NDBC station dates")
        counts = pd.to_numeric(day.wvht_valid_samples, errors="coerce")
        wave = pd.to_numeric(day.wvht_daily_mean, errors="coerce")
        if (counts.isna().any() or counts.lt(0).any()
                or counts.mod(1).ne(0).any()):
            raise ValueError(f"{year}: invalid wave observation counts")
        if (wave.notna() & ~np.isfinite(wave)).any() or (
                wave.notna() & ~wave.between(0, 40)).any():
            raise ValueError(f"{year}: invalid wave height")
        if ((counts.gt(0) != wave.notna())).any():
            raise ValueError(f"{year}: wave availability and values disagree")
        frames.append(pd.DataFrame({
            "date": day["date"].dt.tz_localize(None),
            FEATURE: wave.where(counts.gt(0)).astype(float),
        }))
        evidence[str(year)] = {
            "audit_sha256": sha(folder / f"environment_{year}_audit.json"),
            "daily_sha256": sha(path),
            "source_raw_sha256": entry["sha256"],
            "wave_valid_utc_days": int(counts.gt(0).sum()),
        }
    all_days = pd.concat(frames, ignore_index=True)
    if all_days.date.duplicated().any():
        raise ValueError("Duplicate NDBC dates across archives")
    return all_days, evidence


def attach_wave_lag(fishing: pd.DataFrame, waves: pd.DataFrame) -> pd.DataFrame:
    """Fishing date D receives only UTC-dated source observations on D-3."""
    result = fishing.copy()
    result["date"] = pd.to_datetime(result.date, errors="raise")
    source = waves.copy()
    source["date"] = pd.to_datetime(source.date, errors="raise")
    if result.date.duplicated().any() or source.date.duplicated().any():
        raise ValueError("Duplicate fishing or source dates")
    result["wave_observation_utc_date"] = (
        result["date"] - pd.Timedelta(days=LAG_DAYS)
    )
    source = source.rename(columns={"date": "wave_observation_utc_date"})
    joined = result.merge(source, on="wave_observation_utc_date", how="left",
                          validate="one_to_one")
    if not joined.date.sub(joined.wave_observation_utc_date).dt.days.eq(
        LAG_DAYS
    ).all():
        raise ValueError("Wave lag alignment failed")
    return joined


def score_matched_ridge(joined: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compare fixed Ridge against Ridge+wave on identical eligible dates."""
    data = joined.dropna(subset=[FEATURE]).sort_values("date").reset_index(drop=True)
    cols = list(BASE_FEATURES)
    for name in [TARGET, *cols, FEATURE]:
        if name not in data:
            raise ValueError(f"Missing model column {name}")
        values = pd.to_numeric(data[name], errors="coerce")
        if values.isna().any() or not np.isfinite(values).all():
            raise ValueError(f"Invalid model column {name}")
    if data.empty or data.year.min() < FIRST_YEAR or data.year.max() > LAST_YEAR:
        raise ValueError("Dataset outside 2014–2025 research period")
    yearly, daily = [], []
    for holdout, tr, te in expanding_year_folds(data.year, min_train_years=2):
        train, test = data.iloc[tr], data.iloc[te]
        if len(train) < 15 or len(test) < 3:
            continue
        if train.year.max() >= holdout:
            raise ValueError("Future-year training leakage")
        actual = test[TARGET].to_numpy(dtype=float)
        predictions = {}
        for label, features in (
            ("ridge_original", cols), ("ridge_plus_wave_lag3d", cols+[FEATURE])
        ):
            model = make_models()["ridge"]
            model.fit(train[features], train[TARGET])
            predictions[label] = np.maximum(0, model.predict(test[features]))
        yearly.append({
            "holdout_year": int(holdout),
            "test_days": len(test),
            "ridge_original_mae": float(mean_absolute_error(
                actual, predictions["ridge_original"])),
            "ridge_plus_wave_lag3d_mae": float(mean_absolute_error(
                actual, predictions["ridge_plus_wave_lag3d"])),
        })
        for i, entry in enumerate(test.itertuples(index=False)):
            daily.append({
                "date": pd.Timestamp(entry.date).date().isoformat(),
                "holdout_year": int(holdout),
                "actual_cpue": float(actual[i]),
                "ridge_original_pred": float(predictions["ridge_original"][i]),
                "ridge_plus_wave_lag3d_pred": float(
                    predictions["ridge_plus_wave_lag3d"][i]),
                "wave_observation_utc_date": pd.Timestamp(
                    entry.wave_observation_utc_date).date().isoformat(),
                FEATURE: float(getattr(entry, FEATURE)),
            })
    if len(yearly) < 8:
        raise ValueError("Too few held-out years for environmental research")
    return pd.DataFrame(yearly), pd.DataFrame(daily)


def run_local(model_dir: Path, quality_dir: Path, historical_dir: Path,
              environment_dir: Path, output_dir: Path) -> dict:
    view, qa, source_lineage = load_audited_views(
        model_dir, quality_dir, historical_dir
    )
    selected, selection_audit = select_audited_august(view, qa, "chinook")
    selected = selected.loc[selected.year.le(LAST_YEAR)].copy()
    waves, ocean_lineage = load_wave_history(environment_dir)
    joined = attach_wave_lag(selected, waves)
    absent = joined.loc[joined[FEATURE].isna(), "date"]
    yearly, daily = score_matched_ridge(joined)
    original = float(np.mean(abs(daily.actual_cpue - daily.ridge_original_pred)))
    candidate = float(np.mean(abs(
        daily.actual_cpue - daily.ridge_plus_wave_lag3d_pred
    )))
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_unapproved",
        "source": "WDFW retained Chinook CPUE + NDBC 46243 wave height",
        "source_view_hashes": source_lineage,
        "selection": selection_audit,
        "environment": ocean_lineage,
        "years": yearly.holdout_year.astype(int).tolist(),
        "evaluation_days": len(daily),
        "missing_lagged_wave_dates": [
            pd.Timestamp(t).date().isoformat() for t in absent],
        "lag_days": LAG_DAYS,
        "wave_feature": FEATURE,
        "wave_unit": "meters",
        "wave_observation_dates": "UTC, not local fishing day",
        "model": "unchanged Ridge(alpha=10), StandardScaler in training pipeline",
        "baseline_mae": original,
        "wave_candidate_mae": candidate,
        "wave_candidate_gain_vs_matched_ridge_pct": 100*(1-candidate/original),
        "years_improved": int((
            yearly.ridge_plus_wave_lag3d_mae < yearly.ridge_original_mae).sum()),
        "forecast_issue_source_availability_verified": False,
        "historical_vintage_values_verified": False,
        "approved_for_modeling": False,
        "production_model_modified": False,
        "prospective_2027_modified": False,
        "caveat": (
            "D-3 UTC daily ocean wave average is a retrospective candidate. "
            "No forecast-issue timestamp or historical record vintage has "
            "been verified. Sources, benchmark and future trial unmodified."
        ),
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    yearly.to_csv(out/"yearly_matched_ridge_wave.csv", index=False)
    daily.to_csv(out/"daily_matched_ridge_wave.csv", index=False)
    (out/"wave_ablation_manifest.json").write_text(
        json.dumps(report, indent=2, allow_nan=False)+"\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path,
                        default=Path("artifacts/model_views"))
    parser.add_argument("--quality-dir", type=Path,
                        default=Path("artifacts/quality_audit"))
    parser.add_argument("--historical-dir", type=Path,
                        default=Path("artifacts/historical"))
    parser.add_argument("--environment-dir", type=Path,
                        default=Path("artifacts/environment"))
    parser.add_argument("--output-dir", type=Path,
                        default=Path("outputs/wave_height_lag3d_ablation"))
    args = parser.parse_args(argv)
    result = run_local(args.model_dir, args.quality_dir,
                       args.historical_dir, args.environment_dir,
                       args.output_dir)
    print("CHROME AI — NOAA 46243 WAVE HEIGHT D-3 / CHINOOK RIDGE")
    print("Retrospective holdouts:", result["years"])
    print("Matched fishing days:", result["evaluation_days"])
    print("Original Ridge MAE:", round(result["baseline_mae"],5))
    print("Ridge + D-3 waves MAE:", round(result["wave_candidate_mae"],5))
    print("Change vs matched Ridge (%):", round(
        result["wave_candidate_gain_vs_matched_ridge_pct"],3))
    print("Years improved:", result["years_improved"])
    print("Missing wave-lag days:", len(result["missing_lagged_wave_dates"]))
    print("Research only. Forecast-time availability NOT verified; 2027 untouched.")
    print("Outputs:", args.output_dir)


if __name__ == "__main__":
    main()
