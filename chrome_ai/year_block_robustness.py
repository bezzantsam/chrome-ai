"""Retrospective year-block uncertainty for Chrome AI's historical model comparison.

Measures whether POST-HOC selected research models improve over the previously
fixed ±5-day seasonal baseline. Bootstrap resamples entire holdout YEARS, never
individual days. Descriptive resampling sensitivity is NOT a prospective
confidence statement. This tool never trains, approves, or deploys a model.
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

from .yearly_diagnostics import (
    EvaluationReportError,
    HISTORICAL_CANDIDATES,
    load_verified_metrics,
)

BOOTSTRAP_SEED = 20261110
BOOTSTRAP_REPLICATES = 10000
MIN_INDEPENDENT_YEARS = 5


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_seasonal_evaluation(
    first_run_dir: Path, seasonal_dir: Path
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict, pd.DataFrame]:
    """Verify source lineage, both manifests and every archived score file."""
    first_run_dir, seasonal_dir = Path(first_run_dir), Path(seasonal_dir)
    metrics, preds, research = load_verified_metrics(first_run_dir)
    manifest_file = seasonal_dir / "seasonal_comparison_manifest.json"
    seasonal = json.loads(manifest_file.read_text())
    if (seasonal.get("status") != "retrospective_unapproved"
            or seasonal.get("approved_for_modeling") is not False
            or seasonal.get("trained_model_artifacts_saved") is not False
            or seasonal.get("production_predictions_published") is not False
            or seasonal.get("2027_data_used") is not False
            or seasonal.get("prior_research_manifest_sha256") != digest(
                first_run_dir / "research_manifest.json"
            )
            or seasonal.get("inputs_sha256") != research.get("inputs_sha256")
            or seasonal.get("seasonal_baseline", {}).get("window_days") != 5
            or seasonal.get("seasonal_baseline", {}).get(
                "training_uses_only_preceding_calendar_years"
            ) is not True):
        raise EvaluationReportError(
            "Seasonal comparison not linked to the original audited research"
        )
    files = {
        "yearly": "yearly_seasonal_comparison.csv",
        "daily": "seasonal_baseline_daily_predictions.csv",
        "summary": "seasonal_comparison_summary.csv",
    }
    outputs = {}
    for key, name in files.items():
        file = seasonal_dir / name
        if (not file.is_file()
                or not seasonal.get("output_sha256", {}).get(key)
                or digest(file) != seasonal["output_sha256"][key]):
            raise EvaluationReportError(
                f"{name}: missing or SHA-256 mismatch"
            )
        outputs[key] = pd.read_csv(file)
    yearly, daily, summary = (
        outputs["yearly"], outputs["daily"], outputs["summary"]
    )
    if (yearly.empty or daily.empty or summary.empty
            or not yearly["research_only"].eq(True).all()
            or not summary["approved_for_modeling"].eq(False).all()
            or not daily["approval_status"].eq(
                "exploratory_unapproved"
            ).all()):
        raise EvaluationReportError("Research outputs changed approval state")
    for table in (yearly, daily):
        if (not table["holdout_year"].between(2014, 2026).all()):
            raise EvaluationReportError("Prospective-year outcomes are prohibited")
    return metrics, preds, yearly, seasonal, daily


def selected_year_errors(
    metrics: pd.DataFrame, preds: pd.DataFrame,
    yearly: pd.DataFrame, daily: pd.DataFrame,
) -> pd.DataFrame:
    """Recompute both errors using exactly identical fish/date target values."""
    results = []
    baseline_key = ["species", "holdout_year", "date"]
    if daily.duplicated(baseline_key).any():
        raise EvaluationReportError("Duplicate seasonal baseline fishing dates")
    for fish, (model, feature) in HISTORICAL_CANDIDATES.items():
        model_years = yearly.loc[
            yearly.species.eq(fish) &
            yearly.model.eq(model) &
            yearly.feature_set.eq(feature)
        ].copy()
        pred = preds.loc[
            preds.species.eq(fish) &
            preds.model.eq(model) &
            preds.feature_set.eq(feature)
        ].copy()
        source_daily = daily.loc[daily.species.eq(fish)].copy()
        if (model_years.empty or pred.empty or source_daily.empty
                or model_years.holdout_year.duplicated().any()):
            raise EvaluationReportError(
                f"{fish}: missing or duplicate historically selected scores"
            )
        pred_key = baseline_key
        if pred.duplicated(pred_key).any():
            raise EvaluationReportError(f"{fish}: duplicate model predictions")
        joined = pred.merge(
            source_daily, on=baseline_key,
            how="outer", validate="one_to_one",
            suffixes=("_model", "_seasonal"), indicator=True,
        )
        if (not joined["_merge"].eq("both").all()
                or joined.actual_cpue_model.isna().any()
                or joined.actual_cpue_seasonal.isna().any()
                or joined.predicted_cpue.isna().any()
                or joined.seasonal_climatology_predicted_cpue.isna().any()
                or not np.allclose(
                    joined.actual_cpue_model,
                    joined.actual_cpue_seasonal, rtol=0, atol=1e-9,
                )):
            raise EvaluationReportError(
                f"{fish}: seasonal and model forecasts have mismatched dates or targets"
            )
        years = sorted(joined.holdout_year.unique())
        if (len(years) < MIN_INDEPENDENT_YEARS
                or len(years) != len(model_years)
                or sorted(model_years.holdout_year.unique()) != years):
            raise EvaluationReportError(
                f"{fish}: missing independent held-out fishing seasons"
            )
        for year, frame in joined.groupby("holdout_year", sort=True):
            row = model_years.loc[model_years.holdout_year.eq(year)]
            metric = metrics.loc[
                metrics.species.eq(fish) &
                metrics.model.eq(model) &
                metrics.feature_set.eq(feature) &
                metrics.holdout_year.eq(year)
            ]
            if len(row) != 1 or len(metric) != 1:
                raise EvaluationReportError("Missing unique source-year model metrics")
            model_mae = float(mean_absolute_error(
                frame.actual_cpue_model, frame.predicted_cpue
            ))
            seasonal_mae = float(mean_absolute_error(
                frame.actual_cpue_seasonal,
                frame.seasonal_climatology_predicted_cpue,
            ))
            if (len(frame) != int(row.iloc[0].test_days)
                    or len(frame) != int(metric.iloc[0].test_rows)
                    or abs(model_mae - float(row.iloc[0].model_mae)) > 1e-8
                    or abs(model_mae - float(metric.iloc[0].mae)) > 1e-8
                    or abs(seasonal_mae - float(
                        row.iloc[0].seasonal_climatology_mae
                    )) > 1e-8):
                raise EvaluationReportError(
                    f"{fish}/{year}: published metrics disagree with original forecasts"
                )
            results.append({
                "species": fish,
                "historical_model": model,
                "historical_feature_set": feature,
                "holdout_year": int(year),
                "test_days": len(frame),
                "seasonal_mae": seasonal_mae,
                "model_mae": model_mae,
                "model_better": bool(model_mae < seasonal_mae),
                "absolute_mae_gain": seasonal_mae - model_mae,
                "skill_vs_seasonal_pct": (
                    100 * (1 - model_mae / seasonal_mae)
                    if seasonal_mae > 0 else np.nan
                ),
                "research_only_posthoc": True,
            })
    return pd.DataFrame(results).sort_values(
        ["species", "holdout_year"]
    ).reset_index(drop=True)


def year_block_sensitivity(
    year_scores: pd.DataFrame, *,
    replicates: int = BOOTSTRAP_REPLICATES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Cluster bootstrap on year, plus exact leave-one-year-out historical scores."""
    if replicates < 1000 or not isinstance(seed, int):
        raise EvaluationReportError("Use a reproducible seed and >=1000 year resamples")
    summaries, omitted, draws = [], [], []
    for fish, block in year_scores.groupby("species", sort=True):
        group = block.sort_values("holdout_year").reset_index(drop=True)
        n = len(group)
        if (n < MIN_INDEPENDENT_YEARS
                or group.holdout_year.duplicated().any()
                or not group.test_days.ge(3).all()
                or not group[["seasonal_mae", "model_mae"]].ge(0).all().all()
                or group[["seasonal_mae", "model_mae"]].isna().any().any()):
            raise EvaluationReportError("Insufficient/invalid year-cluster scores")
        days = group.test_days.to_numpy(dtype=float)
        season_errors = group.seasonal_mae.to_numpy(dtype=float) * days
        model_errors = group.model_mae.to_numpy(dtype=float) * days
        pooled_base = float(season_errors.sum() / days.sum())
        pooled_model = float(model_errors.sum() / days.sum())
        if pooled_base <= 0:
            raise EvaluationReportError("Cannot compute skill with zero seasonal error")
        skill = 100 * (1 - pooled_model / pooled_base)
        for index, row in group.iterrows():
            remaining_days = days.sum() - days[index]
            ref = (season_errors.sum() - season_errors[index]) / remaining_days
            current = (model_errors.sum() - model_errors[index]) / remaining_days
            omitted.append({
                "species": fish,
                "excluded_year": int(row.holdout_year),
                "remaining_heldout_years": n - 1,
                "remaining_test_days": int(remaining_days),
                "model_skill_without_year_pct": (
                    100 * (1 - current / ref) if ref > 0 else np.nan
                ),
                "original_full_year_skill_pct": skill,
                "research_only_posthoc": True,
            })
        random = np.random.default_rng(seed + (0 if fish == "chinook" else 1))
        indices = random.integers(0, n, size=(replicates, n))
        baseline_per_draw = season_errors[indices].sum(axis=1)
        model_per_draw = model_errors[indices].sum(axis=1)
        if (baseline_per_draw <= 0).any():
            raise EvaluationReportError("Zero seasonal error within a year resample")
        skills = 100 * (1 - model_per_draw / baseline_per_draw)
        omit_values = [
            item["model_skill_without_year_pct"] for item in omitted
            if item["species"] == fish
        ]
        low, middle, high = np.percentile(skills, [2.5, 50, 97.5])
        summaries.append({
            "species": fish,
            "model": str(group.historical_model.iloc[0]),
            "feature_set": str(group.historical_feature_set.iloc[0]),
            "holdout_years": n,
            "test_days": int(days.sum()),
            "seasonal_pooled_mae": pooled_base,
            "model_pooled_mae": pooled_model,
            "pooled_skill_pct": skill,
            "years_model_beats_seasonal": int(group.model_better.sum()),
            "years_model_loses_or_ties": int((~group.model_better).sum()),
            "worst_absolute_gain_year": int(
                group.loc[group.absolute_mae_gain.idxmin(), "holdout_year"]
            ),
            "leave_one_year_out_min_skill_pct": float(np.min(omit_values)),
            "leave_one_year_out_max_skill_pct": float(np.max(omit_values)),
            "year_resampling_2_5_pct": float(low),
            "year_resampling_median_pct": float(middle),
            "year_resampling_97_5_pct": float(high),
            "year_resampling_spans_zero": bool(low <= 0 <= high),
            "resampling_unit": "entire_heldout_fishing_year",
            "selection_after_observing_historical_scores": True,
            "not_prospective_confidence_interval": True,
        })
        draws.extend({
            "species": fish,
            "draw": k + 1,
            "skill_vs_seasonal_pct": float(value),
        } for k, value in enumerate(skills))
    return (
        pd.DataFrame(summaries).sort_values("species").reset_index(drop=True),
        pd.DataFrame(omitted).sort_values(
            ["species", "excluded_year"]
        ).reset_index(drop=True),
        pd.DataFrame(draws),
    )


def run_local(
    first_run_dir: Path, seasonal_dir: Path, output_dir: Path
) -> dict:
    metrics, predictions, yearly, source_manifest, daily = load_seasonal_evaluation(
        first_run_dir, seasonal_dir
    )
    years = selected_year_errors(metrics, predictions, yearly, daily)
    summary, omitted, draws = year_block_sensitivity(years)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "year_errors": out / "selected_year_errors.csv",
        "summary": out / "year_block_robustness_summary.csv",
        "leave_one_year_out": out / "leave_one_year_out.csv",
        "year_resampling": out / "year_resampling_10000.csv",
    }
    for name, df in (
        ("year_errors", years),
        ("summary", summary),
        ("leave_one_year_out", omitted),
        ("year_resampling", draws),
    ):
        df.to_csv(files[name], index=False)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "historical_post_selection_sensitivity_only",
        "original_research_manifest_sha256": digest(
            Path(first_run_dir) / "research_manifest.json"
        ),
        "seasonal_comparison_manifest_sha256": digest(
            Path(seasonal_dir) / "seasonal_comparison_manifest.json"
        ),
        "original_source_sha256": source_manifest.get("inputs_sha256"),
        "output_sha256": {name: digest(p) for name, p in files.items()},
        "bootstrap_seed": BOOTSTRAP_SEED,
        "bootstrap_replicates": BOOTSTRAP_REPLICATES,
        "resampling_cluster": "whole_heldout_fishing_year",
        "approved_for_modeling": False,
        "models_trained_or_saved": False,
        "predictions_published": False,
        "2027_data_used": False,
        "warning": (
            "The historical candidate models and features were selected after "
            "reviewing these same 2014–2026 seasons. The year-block percentiles "
            "measure sensitivity to which past years are included, not a valid "
            "prospective 95% confidence interval or probability of future skill. "
            "Adjacent years may share stocks/cohorts and be correlated."
        ),
    }
    (out / "robustness_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    return {"summary": summary, "years": years, "manifest": manifest}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--first-run-dir", type=Path,
                   default=Path("outputs/first_historical_comparison"))
    p.add_argument("--seasonal-dir", type=Path,
                   default=Path("outputs/seasonal_baseline_comparison"))
    p.add_argument("--output-dir", type=Path,
                   default=Path("outputs/year_block_robustness"))
    a = p.parse_args(argv)
    results = run_local(a.first_run_dir, a.seasonal_dir, a.output_dir)
    print("CHROME AI — YEAR-LEVEL ROBUSTNESS OF HISTORICAL MODEL RESULTS")
    print("Sensitivity analysis only: no retraining, approval or deployment.")
    for _, row in results["summary"].iterrows():
        print(f"\n{row.species.upper()} — {row.model}/{row.feature_set}")
        print(f"Original pooled skill vs seasonal: {row.pooled_skill_pct:+.2f}%")
        print(f"Years improved: {row.years_model_beats_seasonal}/"
              f"{row.holdout_years}")
        print(f"Worst year on absolute MAE gain: {row.worst_absolute_gain_year}")
        print(f"Leave-one-year-out pooled skill range: "
              f"{row.leave_one_year_out_min_skill_pct:+.2f}% "
              f"to {row.leave_one_year_out_max_skill_pct:+.2f}%")
        print(f"Year-resampling 2.5–97.5% sensitivity range: "
              f"{row.year_resampling_2_5_pct:+.2f}% "
              f"to {row.year_resampling_97_5_pct:+.2f}%")
        print("These resampling bounds are NOT prospective confidence limits.")
    print(f"\nSaved research output to {a.output_dir}. "
          "The frozen 2027 experiment remains untouched.")


if __name__ == "__main__":
    main()
