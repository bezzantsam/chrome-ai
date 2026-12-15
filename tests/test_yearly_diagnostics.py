import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.yearly_diagnostics import (
    EvaluationReportError, compare_by_year, load_verified_metrics,
)


def _scores():
    rows, predictions = [], []
    for fish in ("chinook", "coho"):
        for year in (2016, 2017, 2018):
            for feature in ("season", "season_tides"):
                for model in ("training_mean", "ridge", "tree_depth_2"):
                    mae = (
                        0.2 if model == "training_mean" else
                        (0.10 if feature == "season_tides" and model == "ridge" else
                         0.15 if model == "tree_depth_2" else 0.18)
                    )
                    rows.append({
                        "species": fish, "feature_set": feature,
                        "model": model, "holdout_year": year,
                        "train_rows": 50, "test_rows": 3,
                        "mae": mae, "approval_status": "exploratory_unapproved",
                    })
                    for day in (1, 2, 3):
                        predictions.append({
                            "species": fish, "feature_set": feature,
                            "model": model, "holdout_year": year,
                            "date": f"{year}-08-{day:02d}",
                            "actual_cpue": 0.2,
                            "predicted_cpue": 0.2 if model == "training_mean" else 0.1,
                            "approval_status": "exploratory_unapproved",
                        })
    return pd.DataFrame(rows), pd.DataFrame(predictions)


def _save_fixture(tmp_path):
    metrics, predictions = _scores()
    files = {
        "metrics": ("year_holdout_metrics.csv", metrics),
        "predictions": ("year_holdout_predictions.csv", predictions),
        "summary": ("overall_model_comparison.csv", pd.DataFrame({
            "species": ["chinook", "coho"], "pooled_mae": [0.1, 0.15]
        })),
    }
    hashes = {}
    for name, (filename, df) in files.items():
        path = tmp_path / filename
        df.to_csv(path, index=False)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {
        "status": "exploratory_historical_only",
        "data_approved_for_modeling": False,
        "trained_model_artifacts_saved": False,
        "production_predictions_published": False,
        "2027_prospective_data_used": False,
        "output_sha256": hashes,
    }
    (tmp_path / "research_manifest.json").write_text(json.dumps(manifest))
    return metrics, predictions


def test_compares_same_fishing_dates_and_labels(tmp_path):
    _save_fixture(tmp_path)
    metrics, preds, _ = load_verified_metrics(tmp_path)
    report = compare_by_year(metrics, preds)
    assert len(report) == 6
    assert report.holdout_year.between(2016, 2018).all()
    assert report.selection_is_posthoc_not_prospective.all()
    chinook = report[report.species.eq("chinook")]
    assert chinook.historically_selected_feature_set.eq("season_tides").all()
    assert chinook.calendar_tides_mae.eq(0.10).all()
    assert chinook.tide_gain_same_model_pct.gt(0).all()
    coho = report[report.species.eq("coho")]
    assert coho.historically_selected_feature_set.eq("season").all()
    assert coho.selected_mae.eq(0.15).all()
    assert coho.selected_improvement_pct.tolist() == pytest.approx([25.0] * 3)


def test_original_research_outputs_must_match_hashes(tmp_path):
    _save_fixture(tmp_path)
    file = tmp_path / "year_holdout_metrics.csv"
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(EvaluationReportError, match="SHA mismatch"):
        load_verified_metrics(tmp_path)


def test_unapproved_state_and_2027_outcomes_hard_fail(tmp_path):
    _save_fixture(tmp_path)
    manifest_path = tmp_path / "research_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["data_approved_for_modeling"] = True
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(EvaluationReportError, match="approval state"):
        load_verified_metrics(tmp_path)
    manifest["data_approved_for_modeling"] = False
    manifest_path.write_text(json.dumps(manifest))
    m = pd.read_csv(tmp_path / "year_holdout_metrics.csv")
    m.loc[0, "holdout_year"] = 2027
    m.to_csv(tmp_path / "year_holdout_metrics.csv", index=False)
    manifest["output_sha256"]["metrics"] = hashlib.sha256(
        (tmp_path / "year_holdout_metrics.csv").read_bytes()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(EvaluationReportError, match="year"):
        load_verified_metrics(tmp_path)


def test_mismatched_day_or_label_rejected():
    metrics, pred = _scores()
    wrong = pred.copy()
    wrong.loc[0, "date"] = "2016-08-15"
    with pytest.raises(EvaluationReportError, match="mismatched"):
        compare_by_year(metrics, wrong)
    wrong = pred.copy()
    wrong.loc[0, "actual_cpue"] = 999.0
    with pytest.raises(EvaluationReportError, match="mismatched"):
        compare_by_year(metrics, wrong)
