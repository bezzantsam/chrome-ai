"""Recompute the archived Chinook Ridge holdout. This does not fit a new model.

The 9.18% figure is the expanding-year Ridge (calendar + predicted tides)
against the ±5-day prior-year seasonal climatology. It is retrospective and
post-selected. It is not the skill of the single 2014–2026 shadow fit, and it
is not a 2027 prospective claim.

The frozen shadow file, when present, is compared in memory with a refit on
the same audited rows. That refit is not written back.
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

from .provisional_eval import load_audited_views, select_audited_august
from .shadow_model import create_spec
from .year_block_robustness import BOOTSTRAP_REPLICATES, BOOTSTRAP_SEED

PINNED_SHADOW_SHA256 = (
    "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
)
COMPARISON_KEYS = (
    "coefficients_standardized",
    "scaler_means",
    "scaler_scales",
    "imputer_medians",
    "seasonal_reference_by_august_day",
)


class HoldoutAuditError(ValueError):
    """The archived holdout cannot be recomputed as published."""


def skill_pct(model_mae: float, seasonal_mae: float) -> float:
    """Percent MAE reduction. Positive means the model has lower error."""
    model = float(model_mae)
    seasonal = float(seasonal_mae)
    if not np.isfinite(model) or not np.isfinite(seasonal) or model < 0 or seasonal <= 0:
        raise HoldoutAuditError("Skill needs a nonnegative model MAE and a positive seasonal MAE")
    return float(100.0 * (1.0 - model / seasonal))


def assert_expanding_counts(metrics: pd.DataFrame) -> None:
    """Train-row counts must grow by the previous holdout's test rows.

    This checks the expanding window's size. It does not name the training
    years, because the archived prediction file does not store them.
    """
    ordered = metrics.sort_values("holdout_year")
    if ordered.empty or ordered.holdout_year.duplicated().any():
        raise HoldoutAuditError("Holdout metrics are empty or duplicated")
    years = [int(year) for year in ordered.holdout_year]
    if years != sorted(years) or years[0] < 2016 or years[-1] > 2026:
        raise HoldoutAuditError("Holdout years are outside 2016–2026")
    if any(year >= 2027 for year in years):
        raise HoldoutAuditError("2027 outcomes are in the holdout metrics")
    train = ordered.train_rows.to_numpy()
    test = ordered.test_rows.to_numpy()
    if (train <= 0).any() or (test <= 0).any():
        raise HoldoutAuditError("Train and test row counts must be positive")
    for index in range(1, len(ordered)):
        if int(train[index]) != int(train[index - 1]) + int(test[index - 1]):
            raise HoldoutAuditError(
                "Train rows do not expand by the previous holdout's test rows"
            )


def audit_joined_frames(
    predictions: pd.DataFrame,
    seasonal_daily: pd.DataFrame,
    metrics: pd.DataFrame,
    *,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = BOOTSTRAP_SEED,
) -> dict:
    """Recompute pooled MAE, skill, the expanding-count check, and a year bootstrap."""
    if replicates < 1000 or not isinstance(seed, int):
        raise HoldoutAuditError("Year bootstrap needs at least 1000 draws and an integer seed")
    required_pred = {
        "date", "source", "species", "model", "feature_set",
        "holdout_year", "actual_cpue", "predicted_cpue",
    }
    required_daily = {
        "date", "species", "holdout_year", "actual_cpue",
        "seasonal_climatology_predicted_cpue",
    }
    required_metrics = {"species", "model", "feature_set", "holdout_year", "train_rows", "test_rows", "mae"}
    if not required_pred.issubset(predictions) or not required_daily.issubset(seasonal_daily):
        raise HoldoutAuditError("Prediction files are missing required columns")
    if not required_metrics.issubset(metrics):
        raise HoldoutAuditError("Metrics file is missing required columns")
    pred = predictions.loc[
        predictions.source.eq("wdfw")
        & predictions.species.eq("chinook")
        & predictions.model.eq("ridge")
        & predictions.feature_set.eq("season_tides")
    ].copy()
    daily = seasonal_daily.loc[seasonal_daily.species.eq("chinook")].copy()
    metric = metrics.loc[
        metrics.species.eq("chinook")
        & metrics.model.eq("ridge")
        & metrics.feature_set.eq("season_tides")
    ].copy()
    if pred.empty or daily.empty or metric.empty:
        raise HoldoutAuditError("Chinook Ridge season-tides rows are missing")
    if pred.duplicated(["species", "holdout_year", "date"]).any():
        raise HoldoutAuditError("Duplicate Chinook Ridge predictions")
    joined = pred.merge(
        daily, on=["species", "holdout_year", "date"],
        how="inner", validate="one_to_one", suffixes=("_model", "_seasonal"),
    )
    if len(joined) != len(pred) or len(joined) != len(daily):
        raise HoldoutAuditError("Ridge predictions and seasonal rows do not cover the same days")
    dates = pd.to_datetime(joined.date, errors="coerce")
    if dates.isna().any() or not dates.dt.year.eq(joined.holdout_year).all():
        raise HoldoutAuditError("Holdout year does not match the fishing-date year")
    if not dates.dt.month.eq(8).all() or int(dates.dt.year.max()) > 2026:
        raise HoldoutAuditError("Scored dates are not historical August days")
    if not np.allclose(joined.actual_cpue_model, joined.actual_cpue_seasonal, rtol=0, atol=1e-9):
        raise HoldoutAuditError("Model and seasonal files disagree on the observed CPUE")
    assert_expanding_counts(metric)
    model_mae = float(mean_absolute_error(joined.actual_cpue_model, joined.predicted_cpue))
    seasonal_mae = float(mean_absolute_error(
        joined.actual_cpue_seasonal, joined.seasonal_climatology_predicted_cpue,
    ))
    published_metric_mae = float(
        np.average(metric.mae, weights=metric.test_rows)
    )
    if abs(published_metric_mae - model_mae) > 1e-8:
        raise HoldoutAuditError("Year metrics do not reproduce the daily model MAE")
    year_rows = []
    for year, frame in joined.groupby("holdout_year", sort=True):
        year_rows.append({
            "holdout_year": int(year),
            "test_days": int(len(frame)),
            "model_mae": float(mean_absolute_error(frame.actual_cpue_model, frame.predicted_cpue)),
            "seasonal_mae": float(mean_absolute_error(
                frame.actual_cpue_seasonal, frame.seasonal_climatology_predicted_cpue,
            )),
        })
    years = pd.DataFrame(year_rows)
    days = years.test_days.to_numpy(dtype=float)
    model_errors = years.model_mae.to_numpy(dtype=float) * days
    season_errors = years.seasonal_mae.to_numpy(dtype=float) * days
    generator = np.random.default_rng(seed)
    drawn = generator.integers(0, len(years), size=(replicates, len(years)))
    baseline = season_errors[drawn].sum(axis=1)
    alternative = model_errors[drawn].sum(axis=1)
    if (baseline <= 0).any():
        raise HoldoutAuditError("A year resample has zero seasonal error")
    skills = 100.0 * (1.0 - alternative / baseline)
    low, median, high = (float(value) for value in np.percentile(skills, [2.5, 50.0, 97.5]))
    return {
        "species": "chinook",
        "source": "wdfw",
        "model": "ridge",
        "feature_set": "season_tides",
        "baseline": "prior_year_seasonal_climatology_pm5_august_day",
        "split": "expanding_calendar_year",
        "test_days": int(len(joined)),
        "holdout_years": [int(year) for year in years.holdout_year],
        "model_mae": model_mae,
        "seasonal_mae": seasonal_mae,
        "skill_vs_seasonal_pct": skill_pct(model_mae, seasonal_mae),
        "years_model_mae_lower": int((years.model_mae < years.seasonal_mae).sum()),
        "expanding_train_counts_match_previous_test_counts": True,
        "train_year_names_present": False,
        "holdout_year_matches_fishing_date": True,
        "outcomes_after_2026_present": False,
        "year_bootstrap": {
            "replicates": int(replicates),
            "seed": int(seed),
            "resampling_unit": "entire_holdout_year",
            "skill_pct_ci95_low": low,
            "skill_pct_median": median,
            "skill_pct_ci95_high": high,
            "spans_zero": bool(low <= 0.0 <= high),
            "not_a_prospective_confidence_interval": True,
        },
        "posthoc_selected": True,
        "prospective_skill": False,
        "approved_for_paid_forecasts": False,
        "shadow_model_changed": False,
    }


def compare_frozen_spec(frozen: dict, refit: dict) -> dict:
    """Compare a stored shadow spec with an in-memory refit. Do not write either."""
    diffs = {}
    for key in COMPARISON_KEYS:
        left = np.asarray(frozen.get(key, []), dtype=float)
        right = np.asarray(refit.get(key, []), dtype=float)
        if left.shape != right.shape or not np.isfinite(left).all() or not np.isfinite(right).all():
            diffs[key] = None
        else:
            diffs[key] = float(np.max(np.abs(left - right)))
    intercept_diff = abs(float(frozen.get("intercept", np.nan)) - float(refit.get("intercept", np.nan)))
    matches = (
        all(value == 0.0 for value in diffs.values())
        and intercept_diff == 0.0
        and int(frozen.get("training_rows", -1)) == int(refit.get("training_rows", -2))
        and frozen.get("max_training_year") == 2026
        and frozen.get("prospective_2027_outcomes_used") is False
        and frozen.get("approved_for_paid_forecasts") is False
    )
    return {
        "matches_in_memory_refit": bool(matches),
        "max_abs_diff": diffs,
        "intercept_abs_diff": float(intercept_diff),
        "frozen_training_rows": frozen.get("training_rows"),
        "refit_training_rows": refit.get("training_rows"),
        "full_sample_fit_is_not_the_expanding_window_skill": True,
    }


def audit_files(
    predictions_path: Path,
    seasonal_daily_path: Path,
    metrics_path: Path,
    *,
    shadow_model_path: Path | None = None,
    model_views_dir: Path | None = None,
    quality_dir: Path | None = None,
    historical_dir: Path | None = None,
) -> dict:
    """Audit on-disk research outputs. Missing optional shadow inputs are reported."""
    report = audit_joined_frames(
        pd.read_csv(predictions_path),
        pd.read_csv(seasonal_daily_path),
        pd.read_csv(metrics_path),
    )
    report["created_utc"] = datetime.now(timezone.utc).isoformat()
    report["inputs"] = {
        "predictions": str(predictions_path),
        "seasonal_daily": str(seasonal_daily_path),
        "metrics": str(metrics_path),
    }
    if shadow_model_path is None:
        report["frozen_shadow_model"] = {"checked": False}
        return report
    raw = Path(shadow_model_path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    frozen = json.loads(raw)
    frozen_report = {
        "checked": True,
        "sha256": digest,
        "sha256_matches_pinned_issuance_model": digest == PINNED_SHADOW_SHA256,
        "written": False,
    }
    if None not in (model_views_dir, quality_dir, historical_dir):
        view, qa, _hashes = load_audited_views(model_views_dir, quality_dir, historical_dir)
        selected, _coverage = select_audited_august(view, qa, "chinook")
        refit = create_spec(
            selected, {"audit": "in_memory_only"},
            created_utc=str(frozen.get("created_utc", "")),
        )
        frozen_report.update(compare_frozen_spec(frozen, refit))
    report["frozen_shadow_model"] = frozen_report
    report["shadow_model_changed"] = False
    return report


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--seasonal-daily", type=Path, required=True)
    parser.add_argument("--metrics", type=Path, required=True)
    parser.add_argument("--shadow-model", type=Path, default=None)
    parser.add_argument("--model-views-dir", type=Path, default=None)
    parser.add_argument("--quality-dir", type=Path, default=None)
    parser.add_argument("--historical-dir", type=Path, default=None)
    parser.add_argument("--summary-json", type=Path, required=True)
    args = parser.parse_args(argv)
    report = audit_files(
        args.predictions, args.seasonal_daily, args.metrics,
        shadow_model_path=args.shadow_model,
        model_views_dir=args.model_views_dir,
        quality_dir=args.quality_dir,
        historical_dir=args.historical_dir,
    )
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.write_text(json.dumps(report, indent=2) + "\n")
    print(
        f"Chinook Ridge MAE {report['model_mae']:.14f} "
        f"seasonal {report['seasonal_mae']:.14f} "
        f"skill {report['skill_vs_seasonal_pct']:.6f}% "
        f"days {report['test_days']} prospective={report['prospective_skill']}"
    )
    frozen = report["frozen_shadow_model"]
    if frozen.get("checked"):
        print(
            "Frozen SHA matches pin:",
            frozen["sha256_matches_pinned_issuance_model"],
            "refit match:",
            frozen.get("matches_in_memory_refit"),
        )


if __name__ == "__main__":
    main()
