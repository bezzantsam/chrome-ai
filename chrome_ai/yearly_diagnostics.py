"""Read-only year-by-year diagnostics for Chrome AI provisional August model runs.

These diagnostics are descriptive, post-selection and NOT prospective model
validation. No fitting, training, approval, model binary, or deployment occurs.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import hashlib
import json

import pandas as pd


# Selected from observed historical results, NOT preregistered prospective winners.
HISTORICAL_CANDIDATES = {
    "chinook": ("ridge", "season_tides"),
    "coho": ("tree_depth_2", "season"),
}


class EvaluationReportError(ValueError):
    """Missing or unverifiable research metrics cannot be summarized."""


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_verified_metrics(folder: Path):
    folder = Path(folder)
    manifest = json.loads((folder / "research_manifest.json").read_text())
    if (manifest.get("status") != "exploratory_historical_only"
            or manifest.get("data_approved_for_modeling") is not False
            or manifest.get("trained_model_artifacts_saved") is not False
            or manifest.get("production_predictions_published") is not False
            or manifest.get("2027_prospective_data_used") is not False):
        raise EvaluationReportError("Unexpected research/approval state")
    filenames = {
        "metrics": "year_holdout_metrics.csv",
        "predictions": "year_holdout_predictions.csv",
        "summary": "overall_model_comparison.csv",
    }
    parsed = {}
    for key, filename in filenames.items():
        file = folder / filename
        expected = manifest.get("output_sha256", {}).get(key)
        if not file.is_file() or not expected or _sha(file) != expected:
            raise EvaluationReportError(f"{filename}: SHA mismatch or absent")
        parsed[key] = pd.read_csv(file)
    metrics, preds = parsed["metrics"], parsed["predictions"]
    key = ["species", "feature_set", "model", "holdout_year"]
    needed = set(key + ["mae", "test_rows", "train_rows", "approval_status"])
    if not needed.issubset(metrics.columns) or metrics.duplicated(key).any():
        raise EvaluationReportError("Duplicate/incomplete year-model metrics")
    if (not metrics["approval_status"].eq("exploratory_unapproved").all()
            or not preds["approval_status"].eq("exploratory_unapproved").all()
            or not metrics["holdout_year"].between(2014, 2026).all()
            or not preds["holdout_year"].between(2014, 2026).all()
            or not metrics["mae"].ge(0).all()
            or not metrics["test_rows"].ge(3).all()
            or not metrics["train_rows"].ge(15).all()
            or not set(metrics["species"]) == {"chinook", "coho"}):
        raise EvaluationReportError("Invalid year, metric or approval metadata")
    if preds.duplicated(key + ["date"]).any():
        raise EvaluationReportError("Duplicated forecast date within held-out model")
    return metrics, preds, manifest


def compare_by_year(metrics: pd.DataFrame, preds: pd.DataFrame):
    """Compare same exact year/species/date observations across feature sets."""
    records = []
    for fish, (name, preferred) in HISTORICAL_CANDIDATES.items():
        species = metrics.loc[metrics.species.eq(fish)]
        for year in sorted(species.holdout_year.unique()):
            selected = species.loc[species.holdout_year.eq(year)]
            required = [
                ("season", "training_mean"),
                ("season_tides", "training_mean"),
                ("season", name),
                ("season_tides", name),
            ]
            samples = {}
            for feature, model in required:
                cell = selected[
                    selected.feature_set.eq(feature) & selected.model.eq(model)
                ]
                if len(cell) != 1:
                    raise EvaluationReportError(
                        f"Missing/duplicated {fish}/{year}/{feature}/{model}"
                    )
                row = cell.iloc[0]
                samples[(feature, model)] = row
            reference = samples[("season", "training_mean")]
            start = preds[
                preds.species.eq(fish) &
                preds.holdout_year.eq(year) &
                preds.feature_set.eq("season") &
                preds.model.eq("training_mean")
            ].sort_values("date")
            if start.empty or len(start) != int(reference.test_rows):
                raise EvaluationReportError(f"{fish}/{year}: missing date-level baseline")
            for feature, model in set(required):
                cell = preds[
                    preds.species.eq(fish) &
                    preds.holdout_year.eq(year) &
                    preds.feature_set.eq(feature) &
                    preds.model.eq(model)
                ].sort_values("date")
                if (list(cell.date) != list(start.date)
                        or int(samples[(feature, model)].test_rows) != len(cell)
                        or not (cell.actual_cpue.to_numpy()
                                == start.actual_cpue.to_numpy()).all()):
                    raise EvaluationReportError(
                        f"{fish}/{year}: comparison has mismatched fishing dates/labels"
                    )
            # Identical training-year splits make the mean baselines
            # identical regardless of feature columns; verify this.
            tides_base = samples[("season_tides", "training_mean")]
            if abs(float(tides_base.mae) - float(reference.mae)) > 1e-10:
                raise EvaluationReportError("Mean baseline changed across feature sets")
            season = float(samples[("season", name)].mae)
            tides = float(samples[("season_tides", name)].mae)
            base = float(reference.mae)
            chosen = season if preferred == "season" else tides
            records.append({
                "species": fish, "holdout_year": int(year),
                "test_days": int(reference.test_rows),
                "model": name,
                "historically_selected_feature_set": preferred,
                "mean_baseline_mae": base,
                "calendar_mae": season,
                "calendar_tides_mae": tides,
                "selected_mae": chosen,
                "selected_improvement_pct": (
                    100 * (base - chosen) / base if base else None
                ),
                "tide_gain_same_model_pct": (
                    100 * (season - tides) / season if season else None
                ),
                "selection_is_posthoc_not_prospective": True,
            })
    result = pd.DataFrame(records)
    if (not result.species.eq("chinook").sum()
            or not result.species.eq("coho").sum()):
        raise EvaluationReportError("No species yearly comparisons")
    return result.sort_values(["species", "holdout_year"]).reset_index(drop=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path,
                        default=Path("outputs/first_historical_comparison"))
    args = parser.parse_args(argv)
    metrics, preds, manifest = load_verified_metrics(args.input_dir)
    report = compare_by_year(metrics, preds)
    path = args.input_dir / "year_by_year_diagnostics.csv"
    report.to_csv(path, index=False)
    print("CHROME AI — HISTORICAL YEAR-BY-YEAR MODEL DIAGNOSTICS")
    print("Retrospective post-selection only; no new fits or approval.")
    for fish in HISTORICAL_CANDIDATES:
        block = report.loc[report.species.eq(fish)]
        model, feat = HISTORICAL_CANDIDATES[fish]
        print(f"\n{fish.upper()} — {model}, historical feature choice={feat}")
        print(block[[
            "holdout_year", "test_days", "mean_baseline_mae",
            "calendar_mae", "calendar_tides_mae",
            "selected_improvement_pct", "tide_gain_same_model_pct",
        ]].to_string(index=False, float_format=lambda n: f"{n:.3f}"))
        better_tide = int((block.calendar_tides_mae < block.calendar_mae).sum())
        better_mean = int((block.selected_mae < block.mean_baseline_mae).sum())
        print(f"Tides helped SAME model in {better_tide}/{len(block)} years. "
              f"Selected model beat mean in {better_mean}/{len(block)} years.")
        print(f"Worst selected-model year versus mean: "
              f"{block.loc[block.selected_improvement_pct.idxmin(), 'holdout_year']}")
    print(f"\nSaved {path}. Provisional results are not a production skill claim.")


if __name__ == "__main__":
    main()
