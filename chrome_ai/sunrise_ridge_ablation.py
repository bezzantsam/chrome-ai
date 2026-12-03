"""Exploratory sunrise-tide augmentation of Chrome AI's historical Chinook Ridge.

Explicit experiment: Does adding high-tide-within-60-minutes-of-sunrise or
low-tide-within-60-minutes-of-sunrise improve Ridge beyond NOAA daily predicted
high/low/range and day-of-August? Compare on EXACT same source/day/year folds.

This is a NEW retrospective, post-hoc exploratory window. The independently
frozen 2027 +/-150-minute sunrise HIGH/LOW/NEITHER protocol is NEVER changed.
Do not use this test to alter the prospective hypothesis or claim causal skill.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from math import sin, cos, tan, acos, asin, atan, radians, degrees, floor
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models
from .provisional_eval import (
    MIN_TRAIN_YEARS, load_audited_views, select_audited_august
)
from .tide_backfill import STATION, _is_resumable
from .year_block_robustness import load_seasonal_evaluation
from .yearly_diagnostics import EvaluationReportError

WINDOW_MINUTES = 60
SUNRISE_LAT = 46.1879
SUNRISE_LON = -123.8313
BASE = tuple(FEATURE_SETS["season_tides"])
EXTRA = ("high_within_60m", "low_within_60m")
PLUS = BASE + EXTRA
INTERACTIONS = ("high60_x_tide_range", "low60_x_tide_range")
PLUS_INTERACTIONS = PLUS + INTERACTIONS
EXPECTED_YEARS = tuple(range(2014, 2027))


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sunrise_local_astoria(day: str) -> pd.Timestamp:
    """Approximate August Buoy 10 sunrise, station-local PDT using legacy method.

    Ported from existing exploratory model_chinook_sunrise_slack.py, not a
    new selected timing algorithm. August 2014–2026 is UTC-7 at Astoria.
    Accuracy near +/-60-minute boundaries remains a research limitation.
    """
    dt = pd.Timestamp(day)
    if dt.month != 8 or not 2014 <= dt.year <= 2026:
        raise EvaluationReportError("August sunrise calculation restricted to 2014–2026")
    n = dt.dayofyear
    lng_hour = SUNRISE_LON / 15.
    t = n + ((6 - lng_hour) / 24)
    m = 0.9856 * t - 3.289
    longitude = (
        m + 1.916 * sin(radians(m))
        + 0.020 * sin(radians(2 * m)) + 282.634
    ) % 360
    ra = degrees(atan(0.91764 * tan(radians(longitude)))) % 360
    ra += floor(longitude / 90) * 90 - floor(ra / 90) * 90
    ra /= 15
    sin_dec = 0.39782 * sin(radians(longitude))
    cos_dec = cos(asin(sin_dec))
    cos_hour = (
        cos(radians(90.833))
        - sin_dec * sin(radians(SUNRISE_LAT))
    ) / (cos_dec * cos(radians(SUNRISE_LAT)))
    if not -1 <= cos_hour <= 1:
        raise EvaluationReportError("Impossible astronomical sunrise geometry")
    local_hour = (
        ((360 - degrees(acos(cos_hour))) / 15
         + ra - 0.06571 * t - 6.622 - lng_hour) % 24 - 7
    ) % 24
    minutes = int(round(local_hour * 60)) % 1440
    return dt.normalize() + pd.Timedelta(minutes=minutes)


def load_hashed_predicted_tide_events(
    folder: Path, years: tuple[int, ...] = EXPECTED_YEARS
) -> tuple[pd.DataFrame, dict]:
    """Only event-level NOAA astronomical predictions from SHA-verified years."""
    chunks = []
    provenance = {}
    if not years or any(year not in EXPECTED_YEARS for year in years):
        raise EvaluationReportError("Tide research accepts only 2014–2026 years")
    for year in sorted(set(years)):
        manifest = _is_resumable(Path(folder), year)
        if (manifest is None
                or manifest.get("station") != STATION
                or manifest.get("data_kind") != "astronomical_hilo_predictions"
                or manifest.get("approved_for_training") is not False
                or manifest.get("year") != year):
            raise EvaluationReportError(
                f"{year}: NOAA predicted tide archive incomplete or not verified"
            )
        file = Path(folder) / f"astoria_predicted_hilo_{year}_events.csv"
        table = pd.read_csv(file)
        if not {"datetime_local", "type", "predicted_height_ft"}.issubset(table):
            raise EvaluationReportError(f"{year}: NOAA event columns missing")
        time = pd.to_datetime(table.datetime_local, errors="coerce")
        if (time.isna().any() or not time.dt.year.eq(year).all()
                or table.type.isna().any()
                or not table.type.isin(["H", "L"]).all()
                or time.duplicated().any()):
            raise EvaluationReportError(f"{year}: invalid/duplicate NOAA tide events")
        table["datetime_local"] = time
        chunks.append(table)
        provenance[str(year)] = {
            "raw_sha256": manifest.get("raw_sha256"),
            "events_sha256": digest(file),
            "manifest_sha256": digest(
                Path(folder) / f"astoria_predicted_hilo_{year}_manifest.json"
            ),
            "station": STATION,
        }
    return pd.concat(chunks, ignore_index=True), provenance


def add_sunrise_alignment(
    audited: pd.DataFrame, events: pd.DataFrame
) -> tuple[pd.DataFrame, dict]:
    """Join event-time relative to sunrise; never use catches to derive flags."""
    needed = set(BASE + ("date", "year", "chinook_cpue"))
    if not needed.issubset(audited) or audited.empty:
        raise EvaluationReportError("Missing audited Chinook source/date or tide fields")
    original = audited.copy()
    if original.date.duplicated().any():
        raise EvaluationReportError("Duplicate source catch date")
    evt = events.copy()
    evt["datetime_local"] = pd.to_datetime(
        evt.datetime_local, errors="coerce"
    )
    if evt.datetime_local.isna().any() or not evt.type.isin(["H", "L"]).all():
        raise EvaluationReportError("Unusable tide events")
    evt["date"] = evt.datetime_local.dt.strftime("%Y-%m-%d")
    event_days = dict(tuple(evt.groupby("date", sort=False)))
    features = []
    boundary = []
    for _, row in original.iterrows():
        day = str(row.date)
        timestamp = sunrise_local_astoria(day)
        source = event_days.get(day)
        if source is None or not {"H", "L"}.issubset(set(source.type)):
            raise EvaluationReportError(f"{day}: no high/low tidal events near sunrise")
        result = {"date": day}
        for kind, label in (("H", "high"), ("L", "low")):
            subset = source.loc[source.type.eq(kind)]
            offsets = (
                subset.datetime_local - timestamp
            ).dt.total_seconds() / 60
            nearest = float(offsets.iloc[np.argmin(np.abs(offsets))])
            if not np.isfinite(nearest):
                raise EvaluationReportError(f"{day}: invalid high/low offset")
            result[f"{label}_minutes_from_sunrise"] = nearest
            result[f"{label}_within_60m"] = int(abs(nearest) <= WINDOW_MINUTES)
            # Approximate sunrise can disagree at threshold by a few minutes.
            result[f"{label}_boundary_5m"] = (
                abs(abs(nearest) - WINDOW_MINUTES) <= 5
            )
        if result["high_within_60m"] and result["low_within_60m"]:
            raise EvaluationReportError(
                f"{day}: impossible simultaneous high/low near sunrise"
            )
        if result["high_boundary_5m"] or result["low_boundary_5m"]:
            boundary.append(day)
        features.append(result)
    flags = pd.DataFrame(features)
    joined = original.merge(flags, on="date", how="left", validate="one_to_one")
    if len(joined) != len(original):
        raise EvaluationReportError("A NOAA date was duplicated/dropped")
    joined["high60_x_tide_range"] = (
        joined["high_within_60m"] * joined["tide_range_ft"]
    )
    joined["low60_x_tide_range"] = (
        joined["low_within_60m"] * joined["tide_range_ft"]
    )
    columns = list(PLUS_INTERACTIONS)
    if not np.isfinite(joined[columns].to_numpy(dtype=float)).all():
        raise EvaluationReportError("Non-finite enhanced sunrise features")
    return joined, {
        "august_observed_dates": len(joined),
        "high_within_60_days": int(joined.high_within_60m.sum()),
        "low_within_60_days": int(joined.low_within_60m.sum()),
        "boundary_within_5_minutes_dates": boundary,
        "frozen_2027_sunrise_window_minutes": 150,
        "new_exploratory_window_minutes": WINDOW_MINUTES,
        "separate_from_frozen_2027_test": True,
    }


def historical_sunrise_comparison(
    augmented: pd.DataFrame,
    archived: pd.DataFrame,
    seasonal_daily: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Compare baseline Ridge, two timing flags, and flags x tidal range."""
    rows, predictions = [], []
    target = "chinook_cpue"
    if augmented.date.duplicated().any():
        raise EvaluationReportError("Duplicate source fishing dates")
    for year, train_idx, test_idx in expanding_year_folds(
        augmented.year, min_train_years=MIN_TRAIN_YEARS
    ):
        if len(train_idx) < 15 or len(test_idx) < 3:
            continue
        if not augmented.year.iloc[train_idx].lt(year).all():
            raise EvaluationReportError("Year-forward research training leaked future fish")
        train, test = augmented.iloc[train_idx], augmented.iloc[test_idx]
        for candidate, cols in (
            ("ridge_original", BASE),
            ("ridge_plus_sunrise_60", PLUS),
            ("ridge_plus_sunrise_60_range", PLUS_INTERACTIONS),
        ):
            model = make_models()["ridge"]
            model.fit(train[list(cols)], train[target])
            predicted = np.maximum(0., model.predict(test[list(cols)]))
            actual = test[target].to_numpy(dtype=float)
            rows.append({
                "holdout_year": year,
                "candidate": candidate, "test_days": len(test),
                "train_rows": len(train),
                "mae": float(mean_absolute_error(actual, predicted)),
                "research_only": True,
            })
            for date_value, truth, estimate in zip(test.date, actual, predicted):
                predictions.append({
                    "date": date_value, "holdout_year": int(year),
                    "candidate": candidate,
                    "actual_cpue": float(truth),
                    "predicted_cpue": float(estimate),
                })
    scores = pd.DataFrame(rows)
    daily = pd.DataFrame(predictions)
    if scores.empty:
        raise EvaluationReportError("No eligible historical sunrise holdout folds")
    base = daily.loc[daily.candidate.eq("ridge_original")]
    saved = archived.loc[
        archived.species.eq("chinook") &
        archived.model.eq("ridge") &
        archived.feature_set.eq("season_tides")
    ]
    reference = base.merge(
        saved, on=["date", "holdout_year"], how="outer",
        validate="one_to_one", indicator=True,
        suffixes=("_recomputed", "_archived"),
    )
    if (len(reference) != len(base) or not reference._merge.eq("both").all()
            or not np.allclose(
                reference.actual_cpue_recomputed,
                reference.actual_cpue_archived, atol=1e-8, rtol=0
            ) or not np.allclose(
                reference.predicted_cpue_recomputed,
                reference.predicted_cpue_archived, atol=1e-8, rtol=0
            )):
        raise EvaluationReportError(
            "Original Ridge re-fit does not match prior SHA-verified historical predictions"
        )
    historical = seasonal_daily.loc[seasonal_daily.species.eq("chinook")]
    comparison = base.merge(
        historical[["date", "holdout_year", "actual_cpue",
                    "seasonal_climatology_predicted_cpue"]],
        on=["date", "holdout_year"], how="outer",
        validate="one_to_one", indicator=True,
        suffixes=("_ridge", "_seasonal"),
    )
    if (len(comparison) != len(base) or not comparison._merge.eq("both").all()
            or not np.allclose(
                comparison.actual_cpue_ridge,
                comparison.actual_cpue_seasonal, rtol=0, atol=1e-8
            )):
        raise EvaluationReportError("Seasonal baseline is not on matching fishing dates")
    seasonal_mae = float(mean_absolute_error(
        comparison.actual_cpue_seasonal,
        comparison.seasonal_climatology_predicted_cpue
    ))
    overall = []
    for candidate, frame in daily.groupby("candidate", sort=True):
        mae = float(mean_absolute_error(frame.actual_cpue, frame.predicted_cpue))
        yearly = scores.loc[scores.candidate.eq(candidate)].set_index("holdout_year")
        original = scores.loc[
            scores.candidate.eq("ridge_original")
        ].set_index("holdout_year")
        overall.append({
            "candidate": candidate,
            "pooled_mae": mae,
            "original_ridge_pooled_mae": float(mean_absolute_error(
                base.actual_cpue, base.predicted_cpue
            )),
            "seasonal_baseline_pooled_mae": seasonal_mae,
            "relative_mae_change_vs_original_ridge_pct": (
                100 * (1 - mae / mean_absolute_error(
                    base.actual_cpue, base.predicted_cpue
                ))
            ),
            "skill_vs_seasonal_pct": (
                100 * (1 - mae / seasonal_mae)
                if seasonal_mae > 0 else np.nan
            ),
            "years_beating_original_ridge": int(
                (yearly.mae < original.mae).sum()
            ),
            "holdout_years": len(yearly),
            "test_days": len(frame),
            "experiment_posthoc_unapproved": True,
        })
    return scores, daily, pd.DataFrame(overall).sort_values("candidate")


def run_local(
    model_views_dir: Path, quality_dir: Path, historical_dir: Path,
    tide_events_dir: Path, first_results_dir: Path,
    seasonal_dir: Path, output_dir: Path,
) -> dict:
    view, qa, hashes = load_audited_views(
        model_views_dir, quality_dir, historical_dir
    )
    _, archived, _, original_manifest, seasonal_daily = load_seasonal_evaluation(
        first_results_dir, seasonal_dir
    )
    if original_manifest.get("inputs_sha256") != hashes:
        raise EvaluationReportError("Original model inputs differ from current audited source")
    selected, selected_qa = select_audited_august(view, qa, "chinook")
    events, tide_provenance = load_hashed_predicted_tide_events(
        tide_events_dir, years=EXPECTED_YEARS
    )
    enhanced, sunrise_qa = add_sunrise_alignment(selected, events)
    yearly, daily, summary = historical_sunrise_comparison(
        enhanced, archived, seasonal_daily
    )
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "years": out / "sunrise_ridge_yearly.csv",
        "predictions": out / "sunrise_ridge_predictions.csv",
        "summary": out / "sunrise_ridge_summary.csv",
    }
    for key, result in (
        ("years", yearly), ("predictions", daily), ("summary", summary)
    ):
        result.to_csv(files[key], index=False)
    provenance = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_sunrise_research_only",
        "source": "wdfw_retained_chinook_cpue",
        "years": list(EXPECTED_YEARS),
        "tide_station": STATION,
        "tide_events_sha256_by_year": tide_provenance,
        "original_source_sha256": hashes,
        "prior_research_manifest_sha256": digest(
            Path(first_results_dir) / "research_manifest.json"
        ),
        "prior_seasonal_manifest_sha256": digest(
            Path(seasonal_dir) / "seasonal_comparison_manifest.json"
        ),
        "sunrise_features_qa": sunrise_qa,
        "predeclared_comparisons": [
            "ridge_original", "ridge_plus_sunrise_60",
            "ridge_plus_sunrise_60_range"
        ],
        "output_sha256": {k: digest(path) for k, path in files.items()},
        "source_data_approved_for_modeling": False,
        "automated_training_approved": False,
        "deployment_approved": False,
        "2027_outcomes_used": False,
        "frozen_2027_protocol_changed": False,
        "warning": (
            "The +/-60-minute high/low sunrise window was one of several "
            "windows previously explored on 2023–2026 ODFW encounter data. "
            "This WDFW retained-CPUE test is post-hoc and must not be called "
            "a preregistered, prospectively independent discovery. The "
            "legacy approximate sunrise calculation is minute-sensitive "
            "near the +/-60-minute thresholds. No future fishing forecast "
            "or independently validated causal result is produced."
        ),
    }
    (out / "sunrise_ridge_manifest.json").write_text(
        json.dumps(provenance, indent=2) + "\n"
    )
    return {"summary": summary, "yearly": yearly, "manifest": provenance}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-views-dir", type=Path,
                   default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path,
                   default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path,
                   default=Path("artifacts/historical"))
    p.add_argument("--tide-events-dir", type=Path,
                   default=Path("artifacts/tides_historical"))
    p.add_argument("--first-results-dir", type=Path,
                   default=Path("outputs/first_historical_comparison"))
    p.add_argument("--seasonal-dir", type=Path,
                   default=Path("outputs/seasonal_baseline_comparison"))
    p.add_argument("--output-dir", type=Path,
                   default=Path("outputs/sunrise_ridge_ablation"))
    args = p.parse_args(argv)
    report = run_local(
        args.model_views_dir, args.quality_dir, args.historical_dir,
        args.tide_events_dir, args.first_results_dir,
        args.seasonal_dir, args.output_dir,
    )
    print("CHROME AI — CHINOOK RIDGE + SUNRISE HIGH/LOW WITHIN 60 MINUTES")
    print("Exploratory 2014–2026 year-ahead folds; ODFW encounter target not pooled.")
    print(report["summary"][[
        "candidate", "pooled_mae", "relative_mae_change_vs_original_ridge_pct",
        "skill_vs_seasonal_pct", "years_beating_original_ridge",
        "holdout_years",
    ]].to_string(index=False, float_format=lambda x: f"{x:.4f}"))
    print("No prospective 2027 trial modified, no fishing forecast deployed.")
    print("Saved:", args.output_dir)


if __name__ == "__main__":
    main()
