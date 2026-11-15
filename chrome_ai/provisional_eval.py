"""FIRST REAL historical Chrome AI WDFW benchmark; isolated research sandbox.

This script trains temporary in-memory estimators ONLY to compare historical
held-out years. It accepts explicitly UNAPPROVED WDFW model views, but only
after SHA-256 checks and strict independent August source-quality audit joins.
It never mutates approved_for_modeling, saves a model, changes the official
benchmark gate, uses candidate ENSO variables, or publishes forecasts.

The frozen 2027 prospective sunrise-tide hypothesis is not part of this run.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models

SPECIES = ("chinook", "coho")
FEATURE_CHOICES = ("season", "season_tides")
MIN_TRAIN_YEARS = 2
MAX_VALID_CPUE = {"chinook": 2.0, "coho": 3.0}
# Preserve original source records, but exclude these independently reviewed
# inconsistent sample-effort dates from BOTH species during research fitting.
# WDFW 2025-08-27 reports 124 boats, 5 anglers, and 141 kept Coho.
QUARANTINED_SOURCE_DATES = {"2025-08-27": "inconsistent_cross_species_sample_effort"}
REQUIRED_TIDE = ("tide_high_ft", "tide_low_ft", "tide_range_ft")


class ResearchEvaluationError(ValueError):
    """An unreviewed or provenance-mismatched fishery view cannot be evaluated."""


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _expect_digest(path: Path, claimed: str, name: str) -> None:
    if not path.is_file() or not claimed or _hash(path) != claimed:
        raise ResearchEvaluationError(f"{name}: missing file or SHA-256 mismatch")


def load_audited_views(
    model_views_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Require current, matching WDFW history, model-view, and quality manifests."""
    mv_dir, qa_dir, history_dir = map(
        Path, (model_views_dir, quality_dir, historical_dir)
    )
    mv_manifest_path = mv_dir / "source_model_views_manifest.json"
    qa_manifest_path = qa_dir / "wdfw_august_quality_manifest.json"
    mv_info = json.loads(mv_manifest_path.read_text())
    qa_info = json.loads(qa_manifest_path.read_text())
    if (mv_info.get("approved_for_training") is not False
            or mv_info.get("review_required") is not True
            or qa_info.get("status") != "review_required"
            or qa_info.get("approved_for_modeling") is not False
            or qa_info.get("automated_training") is not False):
        raise ResearchEvaluationError("Unexpected staged research approval/QA state")

    source_view = mv_dir / "model_view_wdfw.csv"
    qa_dates = qa_dir / "wdfw_august_date_reasons.csv"
    qa_summary = qa_dir / "wdfw_august_year_summary.csv"
    history_csv = history_dir / "wdfw_daily_retained_cpue_2014_2026.csv"
    history_audit = history_dir / "historical_audit.json"
    _expect_digest(
        source_view,
        mv_info.get("views", {}).get("wdfw", {}).get("staged_sha256"),
        "WDFW model view",
    )
    _expect_digest(
        history_csv, mv_info.get("wdfw_staged_daily_sha256"),
        "WDFW historical snapshot linked to model view",
    )
    _expect_digest(
        history_audit, mv_info.get("wdfw_historical_audit_sha256"),
        "WDFW historical audit linked to model view",
    )
    _expect_digest(
        history_csv, qa_info.get("daily_staged_sha256"),
        "WDFW history linked to August quality audit",
    )
    _expect_digest(
        history_audit, qa_info.get("historical_audit_sha256"),
        "WDFW historical warnings linked to August quality audit",
    )
    _expect_digest(
        qa_dates, qa_info.get("date_reasons_sha256"),
        "WDFW August date-by-date quality audit",
    )
    _expect_digest(
        qa_summary, qa_info.get("year_summary_sha256"),
        "WDFW August year QA report",
    )

    original = json.loads(history_audit.read_text())
    if original.get("ready_for_modeling") is not False:
        raise ResearchEvaluationError("Original WDFW status has changed")
    if mv_info.get("wdfw_source_audit_errors") != original.get("errors", []):
        raise ResearchEvaluationError("Model-view audit warnings no longer match history")
    view = pd.read_csv(source_view)
    qa = pd.read_csv(qa_dates)
    if ("source_dataset" not in view or set(view.source_dataset) != {"wdfw"}
            or "approved_for_modeling" not in view
            or not view.approved_for_modeling.eq(False).all()
            or "paired_same_day_catches_are_features" not in view
            or not view.paired_same_day_catches_are_features.eq(False).all()):
        raise ResearchEvaluationError("Expected WDFW-only unapproved, leak-free research view")
    if (qa["date"].duplicated().any() or len(qa) != 13 * 31
            or set(qa["year"]) != set(range(2014, 2027))
            or not qa.approved_for_modeling.eq(False).all()):
        raise ResearchEvaluationError("WDFW August audit does not cover 2014–2026 exactly")
    if not set(REQUIRED_TIDE).issubset(view):
        raise ResearchEvaluationError("NOAA predicted tide features missing")
    dt = pd.to_datetime(view["date"], errors="coerce")
    if (dt.isna().any() or dt.duplicated().any()
            or (dt.dt.year > 2026).any()
            or (dt.dt.year < 2014).any()
            or not dt.dt.year.eq(view["year"]).all()):
        raise ResearchEvaluationError("Invalid, duplicate, or prospective WDFW fishing dates")
    return view, qa, {
        "view_sha256": _hash(source_view),
        "view_manifest_sha256": _hash(mv_manifest_path),
        "qa_dates_sha256": _hash(qa_dates),
        "qa_manifest_sha256": _hash(qa_manifest_path),
        "historical_sha256": _hash(history_csv),
        "historical_audit_sha256": _hash(history_audit),
        "source_warnings": original.get("errors", []),
    }


def select_audited_august(
    view: pd.DataFrame, qa: pd.DataFrame, fish: str
) -> tuple[pd.DataFrame, dict]:
    """Select only legitimate sampled retained-CPUE labels; record exclusions."""
    if fish not in SPECIES:
        raise ResearchEvaluationError(f"Unknown species {fish!r}")
    target = f"{fish}_cpue"
    needed = {
        "date", "year", target, f"{fish}_kept", f"{fish}_anglers",
        f"{fish}_complete", *REQUIRED_TIDE,
    }
    if not needed.issubset(view):
        raise ResearchEvaluationError(f"Missing WDFW data fields: {sorted(needed-set(view))}")
    reason_key = f"{fish}_reason"
    if reason_key not in qa:
        raise ResearchEvaluationError(f"Missing source-QA field: {reason_key}")
    frame = view.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.loc[frame["date"].dt.month.eq(8)].copy()
    frame["date"] = frame["date"].dt.strftime("%Y-%m-%d")
    if frame.empty:
        raise ResearchEvaluationError("No WDFW August rows found")
    details = qa[["date", reason_key]].copy()
    frame = frame.merge(details, on="date", how="left", validate="one_to_one")
    if frame[reason_key].isna().any():
        raise ResearchEvaluationError("An August WDFW source date lacks an independent QA decision")
    recorded = pd.to_numeric(frame[target], errors="coerce")
    effort = pd.to_numeric(frame[f"{fish}_anglers"], errors="coerce")
    kept = pd.to_numeric(frame[f"{fish}_kept"], errors="coerce")
    complete = frame[f"{fish}_complete"]
    if not complete.isin([True, False]).all():
        raise ResearchEvaluationError("WDFW completeness field must be boolean")
    # A quarantined effort anomaly may still carry the staged CPUE. That
    # number is evidence, not a cleared label. Any other reason with a CPUE
    # remains an audit failure.
    labeled_anomaly = frame[reason_key].eq(
        frame["date"].map(QUARANTINED_SOURCE_DATES)
    ).fillna(False)
    cleared = frame[reason_key].eq("observed_retained_cpue")
    if (recorded.notna() & ~cleared & ~labeled_anomaly).any():
        raise ResearchEvaluationError("Model CPUE appears on a day not cleared by the source QA")
    if (cleared & recorded.isna()).any():
        raise ResearchEvaluationError("Source QA reports an observation but CPUE is missing")
    expected = kept / effort.where(effort > 0)
    observed = cleared
    if (observed & (~complete | expected.isna())).any():
        raise ResearchEvaluationError("Incomplete/zero-effort WDFW observation")
    if (recorded[observed] - expected[observed]).abs().gt(1e-6).any():
        raise ResearchEvaluationError("CPUE disagrees with caught fish and sampled effort")
    if (expected[observed] < 0).any():
        raise ResearchEvaluationError("Negative source catch rates")
    # A single suspect angler denominator affects BOTH species, even when the
    # Chinook CPUE itself falls below its species-specific plausibility limit.
    # This selector does not rewrite the source or the QA file. The legacy
    # observed label and the explicit anomaly label are both excluded.
    excluded_source = (
        (observed & frame["date"].isin(QUARANTINED_SOURCE_DATES))
        | labeled_anomaly
    )
    excluded_implausible = (
        observed & recorded.gt(MAX_VALID_CPUE[fish]) & ~excluded_source
    )
    retained = observed & ~excluded_source & ~excluded_implausible
    selected = frame.loc[retained].copy()
    selected["august_day"] = pd.to_datetime(selected["date"]).dt.day
    for col in FEATURE_SETS["season_tides"]:
        selected[col] = pd.to_numeric(selected[col], errors="coerce")
        if selected[col].isna().any() or not np.isfinite(selected[col]).all():
            raise ResearchEvaluationError(f"Nonfinite forecast-known feature: {col}")
    if selected["year"].nunique() < MIN_TRAIN_YEARS + 1:
        raise ResearchEvaluationError("Too few independent WDFW years for forward-year evaluation")
    selected = selected.sort_values("date").reset_index(drop=True)
    return selected, {
        "species": fish,
        "raw_august_source_rows": len(frame),
        "eligible_august_labels": int(observed.sum()),
        "excluded_missing_or_closed": int((~observed & ~labeled_anomaly).sum()),
        "excluded_implausible": int(excluded_implausible.sum()),
        "excluded_implausible_dates": frame.loc[excluded_implausible, "date"].tolist(),
        "excluded_source_anomaly": int(excluded_source.sum()),
        "excluded_source_anomaly_dates": frame.loc[excluded_source, "date"].tolist(),
        "legacy_observed_label_on_quarantine_dates": frame.loc[
            observed & frame["date"].isin(QUARANTINED_SOURCE_DATES), "date"
        ].tolist(),
        "source_anomaly_reasons": {
            day: QUARANTINED_SOURCE_DATES[day]
            for day in frame.loc[excluded_source, "date"]
        },
        "research_rows": len(selected),
        "years": sorted(map(int, selected.year.unique())),
        "legal_retained_cpue_only": True,
        "illegal_kept_signal_excluded_from_legal_target": True,
    }


def historical_comparison(
    view: pd.DataFrame, qa: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Year-ahead historical splits for both species, same dates for both feature sets."""
    rows, forecasts, coverages = [], [], []
    for fish in SPECIES:
        selected, coverage = select_audited_august(view, qa, fish)
        coverages.append(coverage)
        y = selected[f"{fish}_cpue"].astype(float)
        for holdout_year, train_idx, test_idx in expanding_year_folds(
            selected.year, min_train_years=MIN_TRAIN_YEARS
        ):
            if len(train_idx) < 15 or len(test_idx) < 3:
                continue
            if not (selected.year.iloc[train_idx] < holdout_year).all():
                raise ResearchEvaluationError("Future-year label leakage in research split")
            train_y, test_y = y.iloc[train_idx], y.iloc[test_idx]
            for feature_set in FEATURE_CHOICES:
                cols = FEATURE_SETS[feature_set]
                x_train = selected.iloc[train_idx][cols]
                x_test = selected.iloc[test_idx][cols]
                for name, model in make_models().items():
                    # Estimators live only for this loop; no model serialization.
                    model.fit(x_train, train_y)
                    predictions = np.maximum(0.0, model.predict(x_test))
                    mae = mean_absolute_error(test_y, predictions)
                    rmse = np.sqrt(mean_squared_error(test_y, predictions))
                    rows.append({
                        "source": "wdfw", "species": fish,
                        "target": f"{fish}_cpue",
                        "feature_set": feature_set,
                        "model": name, "holdout_year": int(holdout_year),
                        "train_rows": len(train_idx), "test_rows": len(test_idx),
                        "mae": float(mae), "rmse": float(rmse),
                        "approval_status": "exploratory_unapproved",
                    })
                    for date, actual, guess in zip(
                        selected.date.iloc[test_idx], test_y, predictions
                    ):
                        forecasts.append({
                            "date": str(date), "source": "wdfw",
                            "species": fish, "target": f"{fish}_cpue",
                            "feature_set": feature_set, "model": name,
                            "holdout_year": int(holdout_year),
                            "actual_cpue": float(actual),
                            "predicted_cpue": float(guess),
                            "approval_status": "exploratory_unapproved",
                        })
    metrics, predictions = pd.DataFrame(rows), pd.DataFrame(forecasts)
    if metrics.empty:
        raise ResearchEvaluationError("No year-ahead splits eligible for historical research")
    summary = []
    for (fish, feature_set, name), block in predictions.groupby(
        ["species", "feature_set", "model"], sort=True
    ):
        baseline = predictions[
            (predictions.species == fish) &
            (predictions.feature_set == feature_set) &
            (predictions.model == "training_mean")
        ]
        # Every model is scored on the same dates and targets as its baseline.
        assert set(block.date) == set(baseline.date)
        mae = float(mean_absolute_error(block.actual_cpue, block.predicted_cpue))
        base_mae = float(mean_absolute_error(baseline.actual_cpue, baseline.predicted_cpue))
        b = metrics[
            metrics.species.eq(fish) &
            metrics.feature_set.eq(feature_set) &
            metrics.model.eq(name)
        ]
        reference = metrics[
            metrics.species.eq(fish) &
            metrics.feature_set.eq(feature_set) &
            metrics.model.eq("training_mean")
        ]
        merged = b.merge(
            reference[["holdout_year", "mae"]].rename(
                columns={"mae": "mean_baseline_mae"}
            ),
            on="holdout_year", validate="one_to_one",
        )
        summary.append({
            "species": fish, "source": "wdfw",
            "feature_set": feature_set, "model": name,
            "holdout_years": int(b.holdout_year.nunique()),
            "test_days": len(block),
            "pooled_mae": mae,
            "pooled_rmse": float(np.sqrt(mean_squared_error(
                block.actual_cpue, block.predicted_cpue
            ))),
            "baseline_pooled_mae": base_mae,
            "skill_vs_mean_pct": (
                100 * (1 - mae / base_mae) if base_mae > 0 else np.nan
            ),
            "years_lower_mae_than_mean": int(
                (merged.mae < merged.mean_baseline_mae).sum()
            ),
            "approval_status": "exploratory_unapproved",
        })
    return metrics, predictions, pd.DataFrame(summary), {
        "species_coverage": coverages,
        "trained_model_artifacts_saved": False,
        "production_predictions_published": False,
        "data_approved_for_modeling": False,
        "2027_prospective_data_used": False,
        "only_forecast_known_features": list(FEATURE_CHOICES),
        "nonnegative_prediction_clipping": True,
        "warning": (
            "Exploratory retrospective fits use provisional WDFW retained-CPUE "
            "labels; no regulatory/historical source promotion. 2014–2026 "
            "have been repeatedly analyzed. This is NOT prospective evidence "
            "of real-world prediction quality. NOAA ENSO and contemporaneous "
            "river/marine/passage measurements are excluded from predictors."
        ),
    }


def run_local(
    model_views_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
    output_dir: Path,
) -> dict:
    """Fail without model output if any input has been tampered with or is stale."""
    view, qa, hashes = load_audited_views(
        model_views_dir, quality_dir, historical_dir
    )
    metrics, preds, summary, report = historical_comparison(view, qa)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    output_files = {
        "metrics": out / "year_holdout_metrics.csv",
        "predictions": out / "year_holdout_predictions.csv",
        "summary": out / "overall_model_comparison.csv",
    }
    metrics.to_csv(output_files["metrics"], index=False)
    preds.to_csv(output_files["predictions"], index=False)
    summary.to_csv(output_files["summary"], index=False)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "exploratory_historical_only",
        "project": "Chrome AI Buoy 10",
        "model_type": "in_memory_year_ahead_research_comparison",
        "inputs_sha256": hashes,
        "output_sha256": {
            k: _hash(path) for k, path in output_files.items()
        },
        "metrics_rows": len(metrics), "prediction_rows": len(preds),
        "holdout_years": sorted(map(int, metrics.holdout_year.unique())),
        "evaluated_models": list(make_models().keys()),
        "feature_sets": list(FEATURE_CHOICES),
        **report,
    }
    (out / "research_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    return {"metrics": metrics, "summary": summary, "manifest": manifest}


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-views-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--output-dir", type=Path, default=Path("outputs/first_historical_comparison"))
    args = p.parse_args(argv)
    result = run_local(
        args.model_views_dir, args.quality_dir,
        args.historical_dir, args.output_dir
    )
    print("CHROME AI FIRST REAL DATA YEAR-AHEAD RESEARCH COMPARISON")
    print("Temporary fits only; sources still unapproved, no model saved or deployed.")
    for fish in SPECIES:
        display = result["summary"].loc[
            result["summary"].species.eq(fish)
            & result["summary"].model.ne("training_mean")
        ].sort_values("pooled_mae")
        baseline = result["summary"].loc[
            result["summary"].species.eq(fish)
            & result["summary"].feature_set.eq("season_tides")
            & result["summary"].model.eq("training_mean")
        ].iloc[0]
        print(
            f"\n{fish.upper()}: {int(baseline['holdout_years'])} "
            f"held-out years, {int(baseline['test_days'])} fishing days; "
            f"training-mean pooled MAE={baseline['pooled_mae']:.4f}"
        )
        print(display[[
            "feature_set", "model", "pooled_mae", "skill_vs_mean_pct",
            "years_lower_mae_than_mean", "holdout_years"
        ]].to_string(index=False, float_format=lambda n: f"{n:.4f}"))
    print("\nUnapproved historical comparison saved under:",
          args.output_dir)
    print("Send the CHINOOK and COHO score tables here to interpret. "
          "2027 hypothesis untouched.")


if __name__ == "__main__":
    main()
