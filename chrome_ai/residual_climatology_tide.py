"""Pre-registered Chinook residual: seasonal climatology plus predicted tides.

Question, fixed before scoring: after removing the predeclared ±5-day prior-year
seasonal climatology, do NOAA predicted Astoria tide high, low, and range still
reduce held-out-year MAE?

Retrospective, post-selection-aware, and unapproved. This is not the frozen
August 2027 sunrise HIGH/LOW/NEITHER hypothesis, and it does not save a model
or publish a forecast. CPUE is WDFW retained fish per sampled angler.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.dummy import DummyRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models
from .provisional_eval import (
    MIN_TRAIN_YEARS,
    load_audited_views,
    select_audited_august,
)
from .seasonal_climatology import (
    MIN_LOCAL_SAMPLES,
    WINDOW_DAYS,
    previous_year_seasonal_mean,
)

# Archived WDFW August Chinook controls. Reproduction must match before a claim.
ARCHIVED_SEASONAL_MAE = 0.11163023523215948
ARCHIVED_RIDGE_MAE = 0.10138168633020607
RELATIVE_TOLERANCE = 1e-6
ARCHIVED_HOLDOUT_YEARS = tuple(range(2016, 2027))
ARCHIVED_TEST_DAYS = 275

TARGET = "chinook_cpue"
TIDE_FEATURES = ("tide_high_ft", "tide_low_ft", "tide_range_ft")
ORIGINAL_RIDGE_FEATURES = tuple(FEATURE_SETS["season_tides"])
# Same fold screen as provisional_eval.historical_comparison.
MIN_TRAIN_ROWS = 15
MIN_TEST_ROWS = 3
BOOTSTRAP_REPLICATES = 4000
BOOTSTRAP_SEED = 42
MIN_YEARS_BETTER = 8
EXPECTED_HOLDOUT_YEARS = 11
PARENT_CHECKOUT = Path("/Users/sambezzant/chrome-ai")

ARM_SEASONAL = "seasonal_climatology"
ARM_RIDGE = "residual_ridge"
ARM_HGB = "residual_gradient_boosting"
ARM_INTERCEPT = "residual_intercept_only"
ARM_ORIGINAL = "original_ridge_season_tides"
PREDICTION_COLUMNS = {
    ARM_SEASONAL: "seasonal_climatology_pred",
    ARM_RIDGE: "residual_ridge_pred",
    ARM_HGB: "residual_gradient_boosting_pred",
    ARM_INTERCEPT: "residual_intercept_only_pred",
    ARM_ORIGINAL: "original_ridge_pred",
}
RESIDUAL_ARMS = (ARM_RIDGE, ARM_HGB, ARM_INTERCEPT)
SCORED_ARMS = (ARM_SEASONAL, ARM_RIDGE, ARM_HGB, ARM_INTERCEPT)

HGB_LOCKED = {
    "max_iter": 80,
    "learning_rate": 0.05,
    "max_leaf_nodes": 3,
    "min_samples_leaf": 10,
    "l2_regularization": 10.0,
    "random_state": 42,
}


class ResidualExperimentError(ValueError):
    """The residual-climatology experiment cannot be scored as specified."""


def relative_error(got: float, expected: float) -> float:
    if not np.isfinite(got) or not np.isfinite(expected) or expected == 0:
        raise ResidualExperimentError("Relative error needs finite nonzero reference")
    return abs(float(got) - float(expected)) / abs(float(expected))


def within_relative_tolerance(got: float, expected: float, tol: float = RELATIVE_TOLERANCE) -> bool:
    return relative_error(got, expected) <= tol


def assert_worktree_output(path: Path) -> Path:
    """Read-only parent checkout: never write artifacts back into it."""
    resolved = Path(path).expanduser().resolve()
    parent = PARENT_CHECKOUT.resolve()
    if resolved == parent or parent in resolved.parents:
        raise ResidualExperimentError(
            f"Refusing to write into the parent checkout: {resolved}"
        )
    return resolved


def _locked_estimators() -> None:
    if WINDOW_DAYS != 5 or MIN_LOCAL_SAMPLES != 5:
        raise ResidualExperimentError(
            "Seasonal climatology window drifted from the predeclared ±5 days"
        )
    if tuple(ORIGINAL_RIDGE_FEATURES) != (
        "august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft"
    ):
        raise ResidualExperimentError("Original Ridge feature set drifted")
    ridge = make_models()["ridge"]
    if float(ridge.named_steps["model"].alpha) != 10.0:
        raise ResidualExperimentError("Ridge alpha drifted from 10")
    if ridge.named_steps["impute"].strategy != "median":
        raise ResidualExperimentError("Ridge imputer is not train-fold median")
    if type(ridge.named_steps["scale"]).__name__ != "StandardScaler":
        raise ResidualExperimentError("Ridge scaler is not StandardScaler")
    boosting = make_models()["gradient_boosting"].named_steps["model"]
    for key, value in HGB_LOCKED.items():
        if getattr(boosting, key) != value:
            raise ResidualExperimentError(
                f"Gradient boosting {key} drifted from the benchmark setting"
            )


def _skill_pct(model_mae: float, baseline_mae: float) -> float:
    if not np.isfinite(model_mae) or not np.isfinite(baseline_mae) or baseline_mae <= 0:
        raise ResidualExperimentError("Skill baseline MAE must be positive and finite")
    return float(100.0 * (1.0 - model_mae / baseline_mae))


def _regression_scores(actual: np.ndarray, predicted: np.ndarray) -> dict:
    if len(actual) != len(predicted) or len(actual) == 0:
        raise ResidualExperimentError("Cannot score an empty or misaligned prediction")
    if not np.isfinite(actual).all() or not np.isfinite(predicted).all():
        raise ResidualExperimentError("Nonfinite CPUE or prediction in a scored fold")
    return {
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(np.sqrt(mean_squared_error(actual, predicted))),
        "n_days": int(len(actual)),
    }


def prepare_frame(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Keep WDFW retained Chinook rows. Never zero-fill missing CPUE or tides."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        raise ResidualExperimentError("Empty Chinook frame")
    _locked_estimators()
    work = frame.copy()
    if "source_dataset" not in work.columns:
        raise ResidualExperimentError(
            "source_dataset is required; ODFW and WDFW targets must not be concatenated"
        )
    sources = set(work["source_dataset"].astype(str).str.strip().str.lower())
    if sources != {"wdfw"}:
        raise ResidualExperimentError(
            "Only WDFW retained Chinook CPUE is allowed; refusing mixed or non-WDFW sources"
        )
    if (
        "chinook_encounter_cpue" in work.columns
        and work["chinook_encounter_cpue"].notna().any()
    ):
        raise ResidualExperimentError(
            "ODFW encounter CPUE cannot be pooled with WDFW retained CPUE"
        )
    required = {"date", "year", TARGET, *TIDE_FEATURES}
    missing = required - set(work.columns)
    if missing:
        raise ResidualExperimentError(f"Missing fields {sorted(missing)}")
    dates = pd.to_datetime(work["date"], errors="coerce")
    if dates.isna().any():
        raise ResidualExperimentError("Invalid fishing dates")
    year_values = pd.to_numeric(work["year"], errors="coerce")
    if year_values.isna().any():
        raise ResidualExperimentError("Invalid year values")
    if (year_values > 2026).any() or (dates.dt.year > 2026).any():
        raise ResidualExperimentError(
            "2027 rows are rejected; prospective labels stay out of training"
        )
    if not dates.dt.year.eq(year_values).all():
        raise ResidualExperimentError("Year column does not match the fishing date")
    if not dates.dt.month.eq(8).all():
        raise ResidualExperimentError("This experiment scores August days only")
    if dates.duplicated().any():
        raise ResidualExperimentError("Duplicate fishing dates")
    work["date"] = dates.dt.strftime("%Y-%m-%d")
    work["year"] = year_values.astype(int)
    work["august_day"] = dates.dt.day.to_numpy()
    work[TARGET] = pd.to_numeric(work[TARGET], errors="coerce")
    for column in TIDE_FEATURES:
        work[column] = pd.to_numeric(work[column], errors="coerce")
    observed = work[TARGET]
    if (observed.notna() & ~np.isfinite(observed)).any() or (observed < 0).any():
        raise ResidualExperimentError("Invalid retained CPUE; refusing to zero-fill")
    tide_matrix = work.loc[:, list(TIDE_FEATURES)].to_numpy(dtype=float)
    tide_complete = np.isfinite(tide_matrix).all(axis=1)
    missing_cpue = observed.isna()
    reasons = np.full(len(work), "", dtype=object)
    reasons[missing_cpue & ~tide_complete] = "missing_cpue_and_tide"
    reasons[missing_cpue & tide_complete] = "missing_cpue"
    reasons[~missing_cpue & ~tide_complete] = "missing_tide"
    excluded = work.loc[reasons != ""].copy()
    excluded["exclusion_reason"] = reasons[reasons != ""]
    for column in PREDICTION_COLUMNS.values():
        excluded[column] = np.nan
    scorable = (
        work.loc[reasons == ""]
        .sort_values("date")
        .reset_index(drop=True)
    )
    if scorable.empty:
        raise ResidualExperimentError(
            "No eligible retained-CPUE days with complete predicted tides"
        )
    if not np.isfinite(scorable.loc[:, [TARGET, *TIDE_FEATURES]].to_numpy(dtype=float)).all():
        raise ResidualExperimentError("Scorable rows still contain missing tides or CPUE")
    return scorable, excluded.reset_index(drop=True)


def _prior_year_residuals(train: pd.DataFrame) -> pd.DataFrame:
    """Residual target uses climatology from strictly earlier years in this fold."""
    blocks = []
    for year in sorted(int(value) for value in train.year.unique()):
        prior = train.loc[train.year < year]
        current = train.loc[train.year.eq(year)]
        if prior.empty:
            continue
        if int(prior.year.max()) >= year or int(current.year.min()) != year:
            raise ResidualExperimentError("Prior-year residual split leaked the target year")
        climatology = previous_year_seasonal_mean(prior, current, target=TARGET)
        observed = current[TARGET].to_numpy(dtype=float)
        block = current.loc[:, ["date", "year", *TIDE_FEATURES]].copy()
        block["residual"] = observed - climatology
        blocks.append(block)
    if not blocks:
        raise ResidualExperimentError("Training fold has no prior-year residual rows")
    residuals = pd.concat(blocks, ignore_index=True)
    residual_years = {int(value) for value in residuals.year.unique()}
    train_years = {int(value) for value in train.year.unique()}
    if not residual_years or not residual_years.issubset(train_years):
        raise ResidualExperimentError("Residual rows escaped the training fold")
    if not np.isfinite(residuals["residual"].to_numpy(dtype=float)).all():
        raise ResidualExperimentError("Nonfinite training residual")
    if residuals.loc[:, list(TIDE_FEATURES)].isna().any().any():
        raise ResidualExperimentError("Missing tide entered residual training")
    return residuals


def _fit_residual_model(kind: str, train_x: pd.DataFrame, residual: np.ndarray, test_x: pd.DataFrame) -> np.ndarray:
    if list(train_x.columns) != list(TIDE_FEATURES) or list(test_x.columns) != list(TIDE_FEATURES):
        raise ResidualExperimentError("Residual model received features other than the three tides")
    if "august_day" in train_x.columns:
        raise ResidualExperimentError("august_day is not allowed in the residual model")
    model = make_models()[kind]
    # Imputer and scaler see this training fold only. Test tides are complete.
    model.fit(train_x, residual)
    learned = int(model.named_steps["model"].n_features_in_)
    if learned != len(TIDE_FEATURES):
        raise ResidualExperimentError("Residual estimator did not stay on the three tide columns")
    predicted = np.asarray(model.predict(test_x), dtype=float)
    if predicted.shape != (len(test_x),) or not np.isfinite(predicted).all():
        raise ResidualExperimentError("Nonfinite residual prediction")
    return predicted


def _zero_residual(n_train: int, residual: np.ndarray, n_test: int) -> np.ndarray:
    """Negative control: no tide columns and a residual of exactly zero.

    A free mean would be a level shift, not a tide effect, and would not match
    climatology. Ridge and boosting keep the benchmark intercepts.
    """
    if n_train != len(residual) or n_train < 1 or not np.isfinite(residual).all():
        raise ResidualExperimentError("Invalid residual target for the negative control")
    control = DummyRegressor(strategy="constant", constant=0.0)
    unused = np.zeros((n_train, 1))
    control.fit(unused, residual)
    predicted = np.asarray(control.predict(np.zeros((n_test, 1))), dtype=float)
    if not np.array_equal(predicted, np.zeros(n_test)):
        raise ResidualExperimentError("Intercept-only residual drifted from zero")
    return predicted


def _clip_nonnegative(seasonal: np.ndarray, residual_hat: np.ndarray) -> np.ndarray:
    # Same nonnegative CPUE clip as the archived Ridge comparison. Not tuned.
    return np.maximum(0.0, np.asarray(seasonal, dtype=float) + residual_hat)


def year_cluster_skill_interval(
    yearly: pd.DataFrame,
    model_mae_column: str,
    *,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = BOOTSTRAP_SEED,
) -> dict:
    """Bootstrap whole holdout years. Not a prospective confidence interval."""
    if replicates < BOOTSTRAP_REPLICATES or not isinstance(seed, int):
        raise ResidualExperimentError(
            "Year-cluster bootstrap requires at least 4000 replicates and an integer seed"
        )
    if yearly.empty or yearly.holdout_year.duplicated().any():
        raise ResidualExperimentError("Holdout years are missing or duplicated")
    days = yearly.test_days.to_numpy(dtype=float)
    seasonal_error = yearly.seasonal_climatology_mae.to_numpy(dtype=float) * days
    model_error = yearly[model_mae_column].to_numpy(dtype=float) * days
    if (days <= 0).any() or (seasonal_error <= 0).any() or not np.isfinite(model_error).all():
        raise ResidualExperimentError(
            "Year-cluster bootstrap requires positive seasonal error on every year"
        )
    generator = np.random.default_rng(seed)
    n_years = len(yearly)
    drawn = generator.integers(0, n_years, size=(replicates, n_years))
    baseline = seasonal_error[drawn].sum(axis=1)
    alternative = model_error[drawn].sum(axis=1)
    if (baseline <= 0).any():
        raise ResidualExperimentError("Zero seasonal error inside a year resample")
    skills = 100.0 * (1.0 - alternative / baseline)
    low, median, high = (float(value) for value in np.percentile(skills, [2.5, 50.0, 97.5]))
    return {
        "replicates": int(replicates),
        "seed": int(seed),
        "resampling_unit": "entire_holdout_year",
        "skill_pct_ci95_low": low,
        "skill_pct_median": median,
        "skill_pct_ci95_high": high,
        "excludes_zero_on_skill_positive_side": bool(low > 0.0),
        "spans_zero": bool(low <= 0.0 <= high),
        "not_a_prospective_confidence_interval": True,
    }


def apply_decision_rule(
    *,
    pooled_mae: float,
    years_better: int,
    n_years: int,
    ci_low: float,
    ci_high: float,
    ridge_reference_mae: float,
) -> dict:
    """Support residual Ridge only when every pre-registered check holds."""
    checks = {
        "bootstrap_ci_excludes_zero_on_skill_positive_side": bool(
            np.isfinite(ci_low) and np.isfinite(ci_high) and ci_low > 0.0 and ci_high > 0.0
        ),
        "at_least_8_of_11_years_better_than_seasonal": bool(
            n_years == EXPECTED_HOLDOUT_YEARS and years_better >= MIN_YEARS_BETTER
        ),
        "pooled_mae_strictly_better_than_original_ridge": bool(
            np.isfinite(pooled_mae)
            and np.isfinite(ridge_reference_mae)
            and pooled_mae < ridge_reference_mae
        ),
    }
    return {
        "supported": bool(all(checks.values())),
        "checks": checks,
        "ridge_reference_mae": float(ridge_reference_mae),
        "keep_existing_ridge": not bool(all(checks.values())),
        "approved_for_modeling": False,
        "production_model_saved": False,
    }


def evaluate(
    frame: pd.DataFrame,
    *,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = BOOTSTRAP_SEED,
    ridge_reference_mae: float = ARCHIVED_RIDGE_MAE,
) -> dict:
    """Score the four pre-registered arms on identical eligible days."""
    scorable, exclusions = prepare_frame(frame)
    folds = []
    daily_rows = []
    for holdout, train_idx, test_idx in expanding_year_folds(
        scorable.year, min_train_years=MIN_TRAIN_YEARS
    ):
        if len(train_idx) < MIN_TRAIN_ROWS or len(test_idx) < MIN_TEST_ROWS:
            continue
        train = scorable.iloc[train_idx]
        test = scorable.iloc[test_idx]
        train_years = sorted(int(value) for value in train.year.unique())
        if not train_years or train_years[-1] >= int(holdout):
            raise ResidualExperimentError("Future year entered training")
        if int(test.year.nunique()) != 1 or int(test.year.iloc[0]) != int(holdout):
            raise ResidualExperimentError("Holdout fold is not a single future year")
        if int(holdout) > 2026:
            raise ResidualExperimentError("2027 holdout is rejected")
        seasonal = previous_year_seasonal_mean(train, test, target=TARGET)
        residuals = _prior_year_residuals(train)
        residual_years = sorted(int(value) for value in residuals.year.unique())
        if not residual_years or residual_years[-1] >= int(holdout):
            raise ResidualExperimentError("Residual training saw the holdout year or a later year")
        if set(residual_years) - set(train_years):
            raise ResidualExperimentError("Residual training years are outside the training fold")
        train_x = residuals.loc[:, list(TIDE_FEATURES)]
        test_x = test.loc[:, list(TIDE_FEATURES)]
        residual_target = residuals.residual.to_numpy(dtype=float)
        ridge_hat = _fit_residual_model("ridge", train_x, residual_target, test_x)
        boosting_hat = _fit_residual_model(
            "gradient_boosting", train_x, residual_target, test_x
        )
        intercept_hat = _zero_residual(len(residuals), residual_target, len(test))
        original = make_models()["ridge"]
        original.fit(train.loc[:, list(ORIGINAL_RIDGE_FEATURES)], train[TARGET])
        original_hat = np.maximum(
            0.0, np.asarray(original.predict(test.loc[:, list(ORIGINAL_RIDGE_FEATURES)]), dtype=float)
        )
        predictions = {
            ARM_SEASONAL: np.asarray(seasonal, dtype=float),
            ARM_RIDGE: _clip_nonnegative(seasonal, ridge_hat),
            ARM_HGB: _clip_nonnegative(seasonal, boosting_hat),
            ARM_INTERCEPT: _clip_nonnegative(seasonal, intercept_hat),
            ARM_ORIGINAL: original_hat,
        }
        if not np.allclose(
            predictions[ARM_INTERCEPT], predictions[ARM_SEASONAL], rtol=0, atol=1e-12
        ):
            raise ResidualExperimentError("Negative control diverged from climatology")
        actual = test[TARGET].to_numpy(dtype=float)
        for column in predictions.values():
            if len(column) != len(test) or not np.isfinite(column).all():
                raise ResidualExperimentError("Arm predictions are not on the identical eligible days")
        for offset, row in enumerate(test.itertuples(index=False)):
            daily_rows.append({
                "date": str(row.date),
                "holdout_year": int(holdout),
                "actual_cpue": float(actual[offset]),
                "tide_high_ft": float(getattr(row, "tide_high_ft")),
                "tide_low_ft": float(getattr(row, "tide_low_ft")),
                "tide_range_ft": float(getattr(row, "tide_range_ft")),
                "scored": True,
                "approval_status": "retrospective_post_selection_aware_unapproved",
                **{
                    PREDICTION_COLUMNS[name]: float(values[offset])
                    for name, values in predictions.items()
                },
            })
        folds.append({
            "holdout_year": int(holdout),
            "train_years": train_years,
            "train_year_max": int(train_years[-1]),
            "residual_train_years": residual_years,
            "residual_train_year_max": int(residual_years[-1]),
            "n_train": int(len(train)),
            "n_residual_train": int(len(residuals)),
            "n_test": int(len(test)),
            "mean_training_residual": float(np.mean(residual_target)),
        })
    if not daily_rows:
        raise ResidualExperimentError("No eligible expanding-year holdouts")
    daily = pd.DataFrame(daily_rows)
    if daily.date.duplicated().any():
        raise ResidualExperimentError("A fishing day was scored more than once")
    yearly_rows = []
    for year, block in daily.groupby("holdout_year", sort=True):
        actual = block.actual_cpue.to_numpy(dtype=float)
        row = {"holdout_year": int(year), "test_days": int(len(block))}
        for name, column in PREDICTION_COLUMNS.items():
            scores = _regression_scores(actual, block[column].to_numpy(dtype=float))
            row[f"{name}_mae"] = scores["mae"]
            row[f"{name}_rmse"] = scores["rmse"]
        yearly_rows.append(row)
    yearly = pd.DataFrame(yearly_rows)
    arms = {}
    seasonal_mae = _regression_scores(
        daily.actual_cpue, daily[PREDICTION_COLUMNS[ARM_SEASONAL]]
    )["mae"]
    original_mae = _regression_scores(
        daily.actual_cpue, daily[PREDICTION_COLUMNS[ARM_ORIGINAL]]
    )["mae"]
    for name, column in PREDICTION_COLUMNS.items():
        if name == ARM_ORIGINAL:
            continue
        scores = _regression_scores(daily.actual_cpue, daily[column])
        year_mae = yearly[f"{name}_mae"]
        better = int((year_mae < yearly.seasonal_climatology_mae).sum())
        arms[name] = {
            "mae": scores["mae"],
            "rmse": scores["rmse"],
            "n_days": scores["n_days"],
            "n_years": int(yearly.holdout_year.nunique()),
            "holdout_years": [int(value) for value in yearly.holdout_year.tolist()],
            "years_better_than_seasonal": better,
            "years_worse_or_tied_than_seasonal": int(len(yearly) - better),
            "skill_vs_seasonal_pct": _skill_pct(scores["mae"], seasonal_mae),
            "skill_vs_original_ridge_pct": _skill_pct(scores["mae"], original_mae),
        }
    intervals = {
        name: year_cluster_skill_interval(
            yearly, f"{name}_mae", replicates=replicates, seed=seed
        )
        for name in RESIDUAL_ARMS
    }
    gain = yearly.seasonal_climatology_mae - yearly.residual_ridge_mae
    worst_index = int(gain.idxmin())
    worst = yearly.loc[worst_index]
    ridge_arm = arms[ARM_RIDGE]
    decision = apply_decision_rule(
        pooled_mae=ridge_arm["mae"],
        years_better=ridge_arm["years_better_than_seasonal"],
        n_years=ridge_arm["n_years"],
        ci_low=intervals[ARM_RIDGE]["skill_pct_ci95_low"],
        ci_high=intervals[ARM_RIDGE]["skill_pct_ci95_high"],
        ridge_reference_mae=ridge_reference_mae,
    )
    decision.update({
        "arm": ARM_RIDGE,
        "worst_year_by_absolute_mae_gain": int(worst.holdout_year),
        "worst_year_seasonal_mae": float(worst.seasonal_climatology_mae),
        "worst_year_residual_ridge_mae": float(worst.residual_ridge_mae),
        "worst_year_absolute_mae_gain": float(gain.loc[worst_index]),
        "bootstrap": intervals[ARM_RIDGE],
        "label": "retrospective_post_selection_aware_unapproved",
    })
    return {
        "daily": daily,
        "yearly": yearly,
        "folds": folds,
        "exclusions": exclusions,
        "arms": arms,
        "bootstrap": intervals,
        "decision": decision,
        "reproduction_controls": {
            "seasonal_climatology_pooled_mae": float(seasonal_mae),
            "original_ridge_pooled_mae": float(original_mae),
            "original_ridge_pooled_rmse": _regression_scores(
                daily.actual_cpue, daily[PREDICTION_COLUMNS[ARM_ORIGINAL]]
            )["rmse"],
            "test_days": int(len(daily)),
            "holdout_years": [int(value) for value in yearly.holdout_year.tolist()],
        },
        "spec": {
            "question": (
                "After removing the predeclared ±5-day prior-year seasonal "
                "climatology, do NOAA predicted Astoria tide high, low, and range "
                "still reduce held-out-year MAE?"
            ),
            "window_days": int(WINDOW_DAYS),
            "min_local_samples": int(MIN_LOCAL_SAMPLES),
            "min_train_years": int(MIN_TRAIN_YEARS),
            "min_train_rows": MIN_TRAIN_ROWS,
            "min_test_rows": MIN_TEST_ROWS,
            "residual_features": list(TIDE_FEATURES),
            "august_day_in_residual_model": False,
            "original_ridge_features": list(ORIGINAL_RIDGE_FEATURES),
            "ridge_alpha": 10.0,
            "imputer": "median_fit_on_train_fold_only",
            "scaler": "StandardScaler",
            "gradient_boosting": HGB_LOCKED,
            "intercept_only_predicted_residual": 0.0,
            "nonnegative_prediction_clip": True,
            "bootstrap_replicates": int(replicates),
            "bootstrap_seed": int(seed),
            "target": "wdfw_retained_chinook_cpue",
            "cpue_is_not_a_catch_probability": True,
            "frozen_2027_sunrise_hypothesis_changed": False,
            "labels_after_2026_used": False,
        },
    }


def _jsonable(value):
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (np.floating,)):
        number = float(value)
        if not np.isfinite(number):
            return None
        return number
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _archived_ridge_row(path: Path) -> dict:
    table = pd.read_csv(path)
    matched = table.loc[
        table.species.eq("chinook")
        & table.feature_set.eq("season_tides")
        & table.model.eq("ridge")
    ]
    if len(matched) != 1:
        raise ResidualExperimentError("Archived Chinook season_tides Ridge row is missing")
    row = matched.iloc[0]
    return {
        "seasonal_climatology_pooled_mae": float(row.seasonal_climatology_pooled_mae),
        "model_pooled_mae": float(row.model_pooled_mae),
        "test_days": int(row.test_days),
        "holdout_years": int(row.holdout_years),
        "years_beating_seasonal": int(row.years_beating_seasonal),
    }


def run_local(
    model_views_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
    output_dir: Path,
    summary_path: Path,
    archived_summary_path: Path | None = None,
) -> dict:
    """Reproduce the controls, then score the pre-registered residual arms."""
    output_dir = assert_worktree_output(output_dir)
    summary_path = assert_worktree_output(summary_path)
    view, qa, hashes = load_audited_views(model_views_dir, quality_dir, historical_dir)
    selected, coverage = select_audited_august(view, qa, "chinook")
    if coverage.get("species") != "chinook":
        raise ResidualExperimentError("Refusing to score a non-Chinook target")
    archived = None
    archived_ok = True
    archived_error = None
    if archived_summary_path is not None:
        try:
            archived = _archived_ridge_row(archived_summary_path)
            archived_ok = (
                within_relative_tolerance(
                    archived["seasonal_climatology_pooled_mae"], ARCHIVED_SEASONAL_MAE
                )
                and within_relative_tolerance(
                    archived["model_pooled_mae"], ARCHIVED_RIDGE_MAE
                )
                and archived["test_days"] == ARCHIVED_TEST_DAYS
                and archived["holdout_years"] == EXPECTED_HOLDOUT_YEARS
            )
        except (OSError, ValueError, KeyError, ResidualExperimentError) as exc:
            archived_ok = False
            archived_error = str(exc)
    result = evaluate(selected)
    controls = result["reproduction_controls"]
    seasonal_error = relative_error(
        controls["seasonal_climatology_pooled_mae"], ARCHIVED_SEASONAL_MAE
    )
    ridge_error = relative_error(
        controls["original_ridge_pooled_mae"], ARCHIVED_RIDGE_MAE
    )
    reproduced = (
        seasonal_error <= RELATIVE_TOLERANCE
        and ridge_error <= RELATIVE_TOLERANCE
        and controls["test_days"] == ARCHIVED_TEST_DAYS
        and tuple(controls["holdout_years"]) == ARCHIVED_HOLDOUT_YEARS
        and archived_ok
    )
    decision = dict(result["decision"])
    if not reproduced:
        # Stop the claim. Do not retune features, windows, or hyperparameters.
        decision["supported"] = False
        decision["keep_existing_ridge"] = True
        decision["reproduction_failed"] = True
        decision["status"] = "reproduction_failed_new_claim_stopped"
    else:
        decision["reproduction_failed"] = False
        decision["status"] = (
            "supported_retrospective_unapproved"
            if decision["supported"]
            else "not_supported"
        )
    claim = (
        "Pre-registered residual Ridge rule fired. The result stays retrospective, "
        "post-selection-aware, and unapproved. No production model was saved."
        if decision["supported"]
        else (
            "Reproduction failed; the new residual claim is stopped and nothing was tuned."
            if not reproduced
            else (
                "Residual Ridge is not supported. Keep the existing season-plus-tides "
                "Ridge. Do not promote the residual model."
            )
        )
    )
    import sklearn

    summary = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": decision["status"],
        "label": "retrospective_post_selection_aware_unapproved",
        "claim": claim,
        "do_not_merge": True,
        "approved_for_modeling": False,
        "trained_model_artifacts_saved": False,
        "production_predictions_published": False,
        "shadow_forecasts_written": False,
        "frozen_2027_sunrise_hypothesis_changed": False,
        "labels_after_2026_used": False,
        "historical_tides_are_not_issuance_vintage": True,
        "cpue_definition": "wdfw_retained_fish_per_sampled_angler",
        "cpue_is_not_a_catch_probability": True,
        "runtime": {
            "numpy": np.__version__,
            "sklearn": sklearn.__version__,
            "pandas": pd.__version__,
        },
        "inputs_sha256": hashes,
        "selection": coverage,
        "spec": result["spec"],
        "reproduction": {
            "matched": bool(reproduced),
            "relative_tolerance": RELATIVE_TOLERANCE,
            "seasonal_climatology_pooled_mae": controls["seasonal_climatology_pooled_mae"],
            "archived_seasonal_climatology_pooled_mae": ARCHIVED_SEASONAL_MAE,
            "seasonal_relative_error": seasonal_error,
            "original_ridge_pooled_mae": controls["original_ridge_pooled_mae"],
            "original_ridge_pooled_rmse": controls["original_ridge_pooled_rmse"],
            "archived_original_ridge_pooled_mae": ARCHIVED_RIDGE_MAE,
            "original_ridge_relative_error": ridge_error,
            "test_days": controls["test_days"],
            "holdout_years": controls["holdout_years"],
            "archived_summary_checked": archived_summary_path is not None,
            "archived_summary_ok": bool(archived_ok),
            "archived_summary_row": archived,
            "archived_summary_error": archived_error,
        },
        "arms": result["arms"] if reproduced else None,
        "bootstrap": result["bootstrap"] if reproduced else None,
        "yearly": (
            result["yearly"].to_dict(orient="records") if reproduced else None
        ),
        "folds": result["folds"] if reproduced else None,
        "decision": decision,
        "excluded_incomplete_rows_after_audit": int(len(result["exclusions"])),
        "diagnostic_mean_training_residual_by_holdout": (
            [
                {
                    "holdout_year": fold["holdout_year"],
                    "mean_training_residual": fold["mean_training_residual"],
                    "n_residual_train": fold["n_residual_train"],
                }
                for fold in result["folds"]
            ]
            if reproduced else None
        ),
        "negative_control": (
            "Climatology plus a zero intercept-only residual. A free mean residual "
            "is not a tide effect and is not an arm. It is reported only so the "
            "nonzero training residual is visible."
        ),
        "limitations": [
            "Retrospective and post-selection-aware: these years were examined before this question was scored.",
            "The year-cluster interval is a resampling sensitivity, not a prospective confidence interval.",
            "Staged historical tide predictions are not proof of original NOAA issuance vintage.",
            "Retained CPUE is not a probability that an angler catches a fish.",
            "ODFW encounter CPUE was not concatenated with the WDFW target.",
            "Days inside a year are serially correlated; 275 days are not 275 independent trials.",
            "Adjacent years can share salmon cohorts, so year blocks are not fully independent either.",
            "Ridge keeps its benchmark intercept, which can absorb a nonzero mean residual. The negative control does not.",
            "Final predictions are clipped at zero, matching the archived Ridge comparison. The clip was not tuned.",
            "Missing, closed, and zero-effort days stay excluded. Missing CPUE and missing tides were not filled with zero.",
            "No production model, shadow forecast, or parent-repo artifact was written.",
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    daily_path = output_dir / "residual_climatology_tide_daily.csv"
    yearly_path = output_dir / "residual_climatology_tide_yearly.csv"
    result["daily"].to_csv(daily_path, index=False)
    result["yearly"].to_csv(yearly_path, index=False)
    summary["output_sha256"] = {
        "daily_csv": _digest(daily_path),
        "yearly_csv": _digest(yearly_path),
    }
    text = json.dumps(_jsonable(summary), indent=2) + "\n"
    summary_path.write_text(text)
    (output_dir / "residual_climatology_tide_summary.json").write_text(text)
    summary["summary_sha256"] = _digest(summary_path)
    return summary


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-views-dir", type=Path, default=Path("artifacts/model_views"))
    parser.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    parser.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    parser.add_argument(
        "--output-dir", type=Path, default=Path("outputs/residual_climatology_tide")
    )
    parser.add_argument(
        "--summary-path",
        type=Path,
        default=Path("research_results/residual_climatology_tide_summary.json"),
    )
    parser.add_argument("--archived-summary", type=Path, default=None)
    args = parser.parse_args(argv)
    summary = run_local(
        args.model_views_dir,
        args.quality_dir,
        args.historical_dir,
        args.output_dir,
        args.summary_path,
        args.archived_summary,
    )
    print("CHROME AI — RESIDUAL CLIMATOLOGY PLUS TIDES")
    print(summary["label"])
    print("Reproduction matched:", summary["reproduction"]["matched"])
    print(
        "Seasonal MAE:",
        f"{summary['reproduction']['seasonal_climatology_pooled_mae']:.14f}",
    )
    print(
        "Original Ridge MAE:",
        f"{summary['reproduction']['original_ridge_pooled_mae']:.14f}",
    )
    if summary["arms"]:
        for name, arm in summary["arms"].items():
            print(
                f"{name}: MAE {arm['mae']:.14f}  "
                f"skill_vs_seasonal {arm['skill_vs_seasonal_pct']:.4f}%  "
                f"years_better {arm['years_better_than_seasonal']}/{arm['n_years']}"
            )
        ridge_boot = summary["bootstrap"][ARM_RIDGE]
        print(
            "Residual Ridge year-bootstrap 95% skill:",
            f"{ridge_boot['skill_pct_ci95_low']:.4f} to {ridge_boot['skill_pct_ci95_high']:.4f}",
        )
    print("Decision:", summary["decision"]["status"], "supported=", summary["decision"]["supported"])
    print(summary["claim"])
    print("Summary:", args.summary_path)


if __name__ == "__main__":
    main()
