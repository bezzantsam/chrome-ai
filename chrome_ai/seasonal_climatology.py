"""Compare historical Chrome AI predictions to a stronger, year-ahead seasonal baseline.

Uses a fixed ±5-August-day local historical mean from PREVIOUS years only.
This is an exploratory, read-only, post-hoc comparison. It consumes the
SHA-linked historical model run, never trains a deployable model, and does
not alter the production audit gates or the frozen 2027 hypothesis.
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

from .benchmark import expanding_year_folds
from .provisional_eval import (
    MIN_TRAIN_YEARS, SPECIES, load_audited_views, select_audited_august
)
from .yearly_diagnostics import (
    HISTORICAL_CANDIDATES, load_verified_metrics, EvaluationReportError
)

WINDOW_DAYS = 5
MIN_LOCAL_SAMPLES = 5


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def previous_year_seasonal_mean(
    earlier: pd.DataFrame, later: pd.DataFrame,
    *, target: str, window_days: int = WINDOW_DAYS
) -> np.ndarray:
    """Predict August catch using only prior-year catches near each day-of-month."""
    if window_days < 0 or window_days > 14:
        raise EvaluationReportError("Window must be predeclared between zero and 14")
    for field in ("date", "year", target):
        if field not in earlier or field not in later:
            raise EvaluationReportError(f"Missing field {field}")
    if earlier.empty or later.empty:
        raise EvaluationReportError("Historical seasonal baseline needs train and holdout")
    train = earlier.copy()
    test = later.copy()
    train_dates = pd.to_datetime(train.date, errors="coerce")
    test_dates = pd.to_datetime(test.date, errors="coerce")
    if (train_dates.isna().any() or test_dates.isna().any()
            or not train_dates.dt.month.eq(8).all()
            or not test_dates.dt.month.eq(8).all()
            or train_dates.duplicated().any()
            or test_dates.duplicated().any()
            or not train_dates.dt.year.eq(train.year).all()
            or not test_dates.dt.year.eq(test.year).all()
            or train.year.max() >= test.year.min()
            or test.year.nunique() != 1
            or test.year.max() > 2026):
        raise EvaluationReportError(
            "Seasonal baseline requires unique August dates strictly in earlier years"
        )
    y = pd.to_numeric(train[target], errors="coerce")
    if y.isna().any() or not np.isfinite(y).all() or (y < 0).any():
        raise EvaluationReportError("Invalid historical training target")
    overall_mean = float(y.mean())
    training_days = train_dates.dt.day.to_numpy()
    output = []
    for target_day in test_dates.dt.day.to_numpy():
        nearby = np.abs(training_days - target_day) <= window_days
        chosen = y.to_numpy()[nearby]
        # At the edge of years with fewer sampled dates, don't extrapolate a
        # single fish's catch to the whole fleet. Fallback is prior-year mean.
        estimate = float(chosen.mean()) if len(chosen) >= MIN_LOCAL_SAMPLES else overall_mean
        output.append(max(0.0, estimate))
    return np.asarray(output, dtype=float)


def score_against_seasonal_baseline(
    view: pd.DataFrame, qa: pd.DataFrame,
    metrics: pd.DataFrame, predictions: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Score every archived model and fixed seasonal baseline on EXACT same days."""
    years, all_baseline_dates = [], []
    for fish in SPECIES:
        selected, _ = select_audited_august(view, qa, fish)
        target = f"{fish}_cpue"
        available_folds = list(expanding_year_folds(
            selected.year, min_train_years=MIN_TRAIN_YEARS
        ))
        target_folds = {
            int(year): (train_idx, test_idx)
            for year, train_idx, test_idx in available_folds
            if len(train_idx) >= 15 and len(test_idx) >= 3
        }
        actual_folds = set(metrics.loc[metrics.species.eq(fish), "holdout_year"].unique())
        if set(target_folds) != set(actual_folds):
            raise EvaluationReportError(
                f"{fish}: saved models do not match currently eligible year holdouts"
            )
        for year, (train_idx, test_idx) in target_folds.items():
            test = selected.iloc[test_idx].sort_values("date")
            train = selected.iloc[train_idx]
            seasonal_pred = previous_year_seasonal_mean(train, test, target=target)
            for day, observed, predicted in zip(
                test.date, test[target].astype(float), seasonal_pred
            ):
                all_baseline_dates.append({
                    "date": str(day), "species": fish,
                    "holdout_year": year,
                    "actual_cpue": float(observed),
                    "seasonal_climatology_predicted_cpue": float(predicted),
                    "approval_status": "exploratory_unapproved",
                })
            seasonal_error = float(mean_absolute_error(test[target], seasonal_pred))
            for (feature_set, model_name), group in predictions.loc[
                predictions.species.eq(fish) &
                predictions.holdout_year.eq(year)
            ].groupby(["feature_set", "model"], sort=True):
                group = group.sort_values("date")
                if (list(group.date.astype(str)) != list(test.date.astype(str))
                        or not np.allclose(
                            group.actual_cpue.to_numpy(dtype=float),
                            test[target].to_numpy(dtype=float),
                            rtol=0, atol=1e-9,
                        )):
                    raise EvaluationReportError(
                        f"{fish}/{year}/{feature_set}/{model_name}: dates or labels "
                        "differ from strict source-quality holdout"
                    )
                metric = metrics.loc[
                    metrics.species.eq(fish) &
                    metrics.holdout_year.eq(year) &
                    metrics.feature_set.eq(feature_set) &
                    metrics.model.eq(model_name)
                ]
                if len(metric) != 1 or len(group) != int(metric.iloc[0].test_rows):
                    raise EvaluationReportError("Stored model metrics/rows do not match")
                model_mae = float(mean_absolute_error(
                    group.actual_cpue, group.predicted_cpue
                ))
                if abs(model_mae - float(metric.iloc[0].mae)) > 1e-8:
                    raise EvaluationReportError("Stored year MAE disagrees with predictions")
                years.append({
                    "species": fish, "holdout_year": int(year),
                    "test_days": len(test), "model": model_name,
                    "feature_set": feature_set,
                    "seasonal_climatology_mae": seasonal_error,
                    "model_mae": model_mae,
                    "model_skill_vs_seasonal_pct": (
                        100 * (1 - model_mae / seasonal_error)
                        if seasonal_error > 0 else np.nan
                    ),
                    "research_only": True,
                })
    day_baseline = pd.DataFrame(all_baseline_dates)
    comparisons = pd.DataFrame(years)
    summary = []
    for (fish, feature_set, model_name), group in predictions.groupby(
        ["species", "feature_set", "model"], sort=True
    ):
        joined = group.merge(
            day_baseline,
            on=["species", "holdout_year", "date", "approval_status"],
            how="left", validate="many_to_one",
            suffixes=("_archived", "_seasonal")
        )
        if (len(joined) != len(group)
                or joined.seasonal_climatology_predicted_cpue.isna().any()
                or not np.allclose(
                    joined.actual_cpue_archived,
                    joined.actual_cpue_seasonal,
                    rtol=0, atol=1e-9
                )):
            raise EvaluationReportError("Baseline daily dates/labels missing or mismatched")
        climatology_mae = float(mean_absolute_error(
            joined.actual_cpue_archived, joined.seasonal_climatology_predicted_cpue
        ))
        model_mae = float(mean_absolute_error(
            joined.actual_cpue_archived, joined.predicted_cpue
        ))
        yearly = comparisons.loc[
            comparisons.species.eq(fish) &
            comparisons.feature_set.eq(feature_set) &
            comparisons.model.eq(model_name)
        ]
        summary.append({
            "species": fish, "feature_set": feature_set,
            "model": model_name, "holdout_years": yearly.holdout_year.nunique(),
            "test_days": len(joined),
            "seasonal_climatology_pooled_mae": climatology_mae,
            "model_pooled_mae": model_mae,
            "model_skill_vs_seasonal_pct": (
                100 * (1 - model_mae / climatology_mae)
                if climatology_mae > 0 else np.nan
            ),
            "years_beating_seasonal": int(
                (yearly.model_mae < yearly.seasonal_climatology_mae).sum()
            ),
            "posthoc_selected_model": (
                (model_name, feature_set) == HISTORICAL_CANDIDATES[fish]
            ),
            "approved_for_modeling": False,
        })
    return (
        comparisons.sort_values(["species", "holdout_year", "feature_set", "model"]),
        day_baseline.sort_values(["species", "date"]),
        pd.DataFrame(summary).sort_values(
            ["species", "model_skill_vs_seasonal_pct"], ascending=[True, False]
        ).reset_index(drop=True)
    )


def run_local(
    model_views_dir: Path, quality_dir: Path, historical_dir: Path,
    previous_results_dir: Path, output_dir: Path,
) -> dict:
    view, qa, hashes = load_audited_views(
        model_views_dir, quality_dir, historical_dir
    )
    metrics, predictions, old_manifest = load_verified_metrics(previous_results_dir)
    old_hashes = old_manifest.get("inputs_sha256", {})
    for field in (
        "view_sha256", "qa_dates_sha256", "historical_sha256",
        "historical_audit_sha256",
    ):
        if old_hashes.get(field) != hashes.get(field):
            raise EvaluationReportError(
                f"Previous model comparison used a different {field}; "
                "rerun the provisional evaluation before comparing baselines"
            )
    yearly, daily, summary = score_against_seasonal_baseline(
        view, qa, metrics, predictions
    )
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "yearly": out / "yearly_seasonal_comparison.csv",
        "daily": out / "seasonal_baseline_daily_predictions.csv",
        "summary": out / "seasonal_comparison_summary.csv",
    }
    yearly.to_csv(files["yearly"], index=False)
    daily.to_csv(files["daily"], index=False)
    summary.to_csv(files["summary"], index=False)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_unapproved",
        "prior_research_manifest_sha256": _digest(
            Path(previous_results_dir) / "research_manifest.json"
        ),
        "seasonal_baseline": {
            "window_days": WINDOW_DAYS,
            "min_prior_local_samples": MIN_LOCAL_SAMPLES,
            "fallback": "prior_year_training_mean",
            "training_uses_only_preceding_calendar_years": True,
        },
        "inputs_sha256": hashes,
        "output_sha256": {k: _digest(v) for k, v in files.items()},
        "approved_for_modeling": False,
        "trained_model_artifacts_saved": False,
        "production_predictions_published": False,
        "2027_data_used": False,
        "warning": (
            "A calendar-seasonal historical baseline is stronger than a "
            "constant training mean, but the same previous research years "
            "have been inspected repeatedly; comparisons are exploratory "
            "and not a valid prospective claim of forecast skill."
        ),
    }
    (out / "seasonal_comparison_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    return {"summary": summary, "yearly": yearly, "manifest": manifest}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-views-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--previous-results-dir", type=Path,
                   default=Path("outputs/first_historical_comparison"))
    p.add_argument("--output-dir", type=Path,
                   default=Path("outputs/seasonal_baseline_comparison"))
    args = p.parse_args(argv)
    result = run_local(
        args.model_views_dir, args.quality_dir,
        args.historical_dir, args.previous_results_dir, args.output_dir
    )
    print("CHROME AI — STRONGER SEASONAL BASELINE, REAL HISTORICAL DATA")
    print("Retrospective research, not a new model fit or deployment.")
    for fish in SPECIES:
        table = result["summary"].loc[
            result["summary"].species.eq(fish) &
            result["summary"].posthoc_selected_model
        ]
        if len(table) != 1:
            raise EvaluationReportError("Historical candidate not found in saved predictions")
        row = table.iloc[0]
        print(f"\n{fish.upper()} — historical candidate {row.model}/{row.feature_set}")
        print(f"Seasonal baseline pooled MAE: {row.seasonal_climatology_pooled_mae:.4f}")
        print(f"Candidate pooled MAE:        {row.model_pooled_mae:.4f}")
        print(f"Skill vs seasonal:           {row.model_skill_vs_seasonal_pct:.2f}%")
        print(f"Better in held-out years:    "
              f"{row.years_beating_seasonal}/{row.holdout_years}")
        print("Top alternatives versus seasonal baseline:")
        other = result["summary"].loc[
            result["summary"].species.eq(fish) &
            result["summary"].model.ne("training_mean")
        ].head(4)
        print(other[[
            "feature_set", "model", "model_pooled_mae",
            "model_skill_vs_seasonal_pct", "years_beating_seasonal"
        ]].to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\nOutputs:", args.output_dir)
    print("No model saved; no approved source changed; 2027 untouched.")


if __name__ == "__main__":
    main()
