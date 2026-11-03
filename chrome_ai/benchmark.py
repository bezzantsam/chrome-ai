"""Reproducible pre-season-feature models evaluated on future calendar years.

Usage:
  python -m chrome_ai.benchmark --input chrome/data/processed/buoy10_model_table.csv \
      --source odfw --species chinook --feature-set season_tides

No model trained here can claim a pristine 2026 holdout: historic experiments
have already examined that season. 2027 is reserved for future prospective work.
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
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeRegressor

from .targets import source_target, standardize_observations

# Inputs allowed at prediction time. Only derived solar/calendar features and
# published NOAA astronomical tide *predictions*. Real-time/historical tide
# readings, completed-day discharge/temperature, and future dam counts are NOT
# part of the deployable benchmark.
FEATURE_SETS = {
    "season": ["august_day"],
    "season_tides": ["august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft"],
}


def make_models() -> dict:
    """Fixed low-capacity configurations; no tuning on the test year."""
    return {
        "training_mean": DummyRegressor(strategy="mean"),
        "ridge": Pipeline([("impute", SimpleImputer(strategy="median")),
                           ("scale", StandardScaler()), ("model", Ridge(alpha=10.0))]),
        "tree_depth_2": Pipeline([("impute", SimpleImputer(strategy="median")),
                                  ("model", DecisionTreeRegressor(
                                      max_depth=2, min_samples_leaf=8, random_state=42))]),
        "tree_depth_3": Pipeline([("impute", SimpleImputer(strategy="median")),
                                  ("model", DecisionTreeRegressor(
                                      max_depth=3, min_samples_leaf=8, random_state=42))]),
        "random_forest": Pipeline([("impute", SimpleImputer(strategy="median")),
                                   ("model", RandomForestRegressor(
                                       n_estimators=200, max_depth=3, min_samples_leaf=8,
                                       max_features=1.0, random_state=42, n_jobs=1))]),
        "gradient_boosting": Pipeline([("impute", SimpleImputer(strategy="median")),
                                      ("model", HistGradientBoostingRegressor(
                                          max_iter=80, learning_rate=0.05, max_leaf_nodes=3,
                                          min_samples_leaf=10, l2_regularization=10.0,
                                          random_state=42))]),
    }


def expanding_year_folds(years: pd.Series, min_train_years: int = 2):
    """Hold out full unseen calendar years, with only prior years in training."""
    unique = sorted(int(year) for year in years.unique())
    for year in unique[min_train_years:]:
        train = np.flatnonzero(years.to_numpy() < year)
        test = np.flatnonzero(years.to_numpy() == year)
        if len(train) and len(test):
            yield year, train, test


def run_benchmark(df: pd.DataFrame, *, source: str = "odfw", species: str = "chinook",
                  feature_set: str = "season", month: int = 8,
                  through_year: int = 2026, min_train_years: int = 2):
    """Return independent-year model comparison and per-day predictions.

    Never trains on later calendar years and never mixes WDFW retained CPUE
    with ODFW kept-plus-released encounter CPUE.
    """
    if feature_set not in FEATURE_SETS:
        raise ValueError(f"Unsupported feature set {feature_set!r}")
    if not 1 <= month <= 12:
        raise ValueError("month must be in 1..12")
    if through_year > 2026:
        raise ValueError("2027+ prospective outcomes are frozen; cannot use for model development")
    if min_train_years < 2:
        raise ValueError("Require at least two training years")
    target = source_target(source, species)
    data = standardize_observations(df, source, species)
    data = data.loc[(data["date"].dt.month == month) & (data["year"] <= through_year)].copy()
    data["august_day"] = data["date"].dt.day  # day-of-month, historically named for the August pilot
    if data.empty:
        raise ValueError("No available observations for selected period")
    feature_cols = FEATURE_SETS[feature_set]
    missing = [col for col in feature_cols if col not in data]
    if missing:
        raise ValueError(f"Missing required pre-known tide-prediction features: {missing}")
    for col in feature_cols:
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data = data.dropna(subset=[target]).sort_values("date").reset_index(drop=True)
    if data["year"].nunique() <= min_train_years:
        raise ValueError("Not enough distinct years for out-of-year evaluation")
    if feature_set == "season_tides" and data[feature_cols[1:]].isna().all().any():
        raise ValueError("No valid predicted-tide values for one or more tide columns")
    if data["august_day"].isna().any():
        raise ValueError("Missing calendar feature")
    X = data[feature_cols]
    y = data[target]
    metrics, predictions = [], []
    for holdout, train_idx, test_idx in expanding_year_folds(data["year"], min_train_years):
        X_train, X_test = X.iloc[train_idx], X.iloc[test_idx]
        y_train, y_test = y.iloc[train_idx], y.iloc[test_idx]
        if len(train_idx) < 15 or len(test_idx) < 3:
            # Avoid reporting unstable folds as meaningful model comparisons.
            continue
        for name, model in make_models().items():
            model.fit(X_train, y_train)
            pred = model.predict(X_test)
            metrics.append({
                "source": source, "species": species, "target": target,
                "holdout_year": holdout, "model": name,
                "feature_set": feature_set, "train_rows": len(train_idx),
                "test_rows": len(test_idx),
                "mae": float(mean_absolute_error(y_test, pred)),
                "rmse": float(np.sqrt(mean_squared_error(y_test, pred))),
                "r2": float(r2_score(y_test, pred)) if len(y_test) > 1 else None,
            })
            for j, estimate in zip(test_idx, pred):
                predictions.append({"date": data.loc[j, "date"].date().isoformat(),
                                    "source": source, "species": species,
                                    "cpue_definition": data.loc[j, "cpue_definition"],
                                    "model": name, "holdout_year": holdout,
                                    "actual_cpue": float(y.iloc[j]), "predicted_cpue": float(estimate)})
    if not metrics:
        raise ValueError("No eligible year folds; check data coverage and selected years")
    return pd.DataFrame(metrics), pd.DataFrame(predictions)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", required=True, help="source-specific prepared daily CSV")
    p.add_argument("--source", choices=sorted(("odfw", "wdfw")), required=True)
    p.add_argument("--species", choices=("chinook", "coho"), default="chinook")
    p.add_argument("--feature-set", choices=sorted(FEATURE_SETS), default="season")
    p.add_argument("--month", type=int, default=8)
    p.add_argument("--through-year", type=int, default=2026)
    p.add_argument("--output-dir", default="outputs/chrome_benchmarks")
    args = p.parse_args(argv)
    path = Path(args.input)
    dataset = pd.read_csv(path)
    metrics, predictions = run_benchmark(dataset, source=args.source, species=args.species,
                                          feature_set=args.feature_set, month=args.month,
                                          through_year=args.through_year)
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    metrics.to_csv(out / "metrics_by_holdout_year.csv", index=False)
    predictions.to_csv(out / "predictions_by_holdout_year.csv", index=False)
    manifest = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "input_file": path.name,
        "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source": args.source, "species": args.species,
        "target_definition": "kept_plus_released_per_angler_trip" if args.source == "odfw" else "retained_catch_per_sampled_angler",
        "feature_set": args.feature_set,
        "features": FEATURE_SETS[args.feature_set],
        "through_year": args.through_year,
        "evaluation": "expanding year holdouts; 2027 outcomes excluded; no contemporaneous environmental features",
        "warning": "Exploratory research: past years including 2026 have been repeatedly inspected; no prospective accuracy claim",
        "trained_models": list(make_models()),
        "number_of_holdout_years": int(metrics["holdout_year"].nunique()),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(metrics.to_string(index=False))
    print(f"Wrote {len(metrics)} score rows and {len(predictions)} predictions to {out}")


if __name__ == "__main__":
    main()
