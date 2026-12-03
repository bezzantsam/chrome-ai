import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.provisional_eval import (
    ResearchEvaluationError,
    historical_comparison,
    load_audited_views,
    run_local,
    select_audited_august,
)


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path):
    model = tmp_path / "model_views"
    quality = tmp_path / "quality_audit"
    historical = tmp_path / "historical"
    for folder in (model, quality, historical):
        folder.mkdir()
    data = []
    for year in range(2014, 2019):
        for day in range(1, 32):
            ch, co, anglers = 1 + day % 5, 2 + day % 7, 20
            data.append({
                "date": f"{year}-08-{day:02d}", "year": year,
                "source_dataset": "wdfw",
                "approved_for_modeling": False,
                "paired_same_day_catches_are_features": False,
                "chinook_complete": True, "coho_complete": True,
                "chinook_anglers": anglers, "coho_anglers": anglers,
                "chinook_kept": ch, "coho_kept": co,
                "chinook_cpue": ch / anglers, "coho_cpue": co / anglers,
                "tide_high_ft": 8.0 + day % 4 * 0.2,
                "tide_low_ft": -1.0 + day % 5 * 0.1,
                "tide_range_ft": 9.0 + day % 4 * 0.2 - day % 5 * 0.1,
                # Forbidden future/retrospective features must be ignored:
                "future_bonneville_fish_count": 10000 + ch * 100,
                "roni_peak_warm_lag2y": 1.9,
            })
    staged = pd.DataFrame(data)
    qa = pd.DataFrame([
        {
            "date": f"{year}-08-{day:02d}", "year": year,
            "approved_for_modeling": False,
            "chinook_reason": "observed_retained_cpue"
            if year <= 2018 else "not_listed_in_agency_report",
            "coho_reason": "observed_retained_cpue"
            if year <= 2018 else "not_listed_in_agency_report",
        }
        for year in range(2014, 2027) for day in range(1, 32)
    ])
    view_file = model / "model_view_wdfw.csv"
    staged.to_csv(view_file, index=False)
    qa_dates = quality / "wdfw_august_date_reasons.csv"
    qa.to_csv(qa_dates, index=False)
    summary_file = quality / "wdfw_august_year_summary.csv"
    summary_file.write_text("year,review_required\n2014,True\n")
    history_csv = historical / "wdfw_daily_retained_cpue_2014_2026.csv"
    history_csv.write_text("Original staged historical fixture for SHA\n")
    history_audit = historical / "historical_audit.json"
    historical_warnings = ["2025: 1 suspect fish-per-angler observations"]
    history_audit.write_text(json.dumps({
        "ready_for_modeling": False, "errors": historical_warnings,
    }))
    (model / "source_model_views_manifest.json").write_text(json.dumps({
        "approved_for_training": False, "review_required": True,
        "wdfw_staged_daily_sha256": _hash(history_csv),
        "wdfw_historical_audit_sha256": _hash(history_audit),
        "wdfw_source_audit_errors": historical_warnings,
        "views": {"wdfw": {"staged_sha256": _hash(view_file)}},
    }))
    (quality / "wdfw_august_quality_manifest.json").write_text(json.dumps({
        "status": "review_required",
        "approved_for_modeling": False, "automated_training": False,
        "daily_staged_sha256": _hash(history_csv),
        "historical_audit_sha256": _hash(history_audit),
        "date_reasons_sha256": _hash(qa_dates),
        "year_summary_sha256": _hash(summary_file),
    }))
    return model, quality, historical, staged, qa


def test_real_year_holdout_research_mode_is_leak_safe_and_never_approved(tmp_path):
    model, quality, historical, data, qa = _fixture(tmp_path)
    frame, audit, hashes = load_audited_views(model, quality, historical)
    assert len(frame) == len(data)
    assert hashes["source_warnings"]
    metrics, predictions, summary, report = historical_comparison(frame, audit)
    assert set(metrics.species) == {"chinook", "coho"}
    assert set(metrics.feature_set) == {"season", "season_tides"}
    assert set(metrics.model) == {
        "training_mean", "ridge", "tree_depth_2", "tree_depth_3",
        "random_forest", "gradient_boosting",
    }
    assert set(metrics.holdout_year) == {2016, 2017, 2018}
    assert metrics.approval_status.eq("exploratory_unapproved").all()
    assert predictions.approval_status.eq("exploratory_unapproved").all()
    assert (predictions.predicted_cpue >= 0).all()
    assert (metrics.train_rows >= 62).all()
    assert (metrics.test_rows == 31).all()
    assert summary.holdout_years.eq(3).all()
    assert summary.test_days.eq(93).all()
    assert not report["data_approved_for_modeling"]
    assert not report["trained_model_artifacts_saved"]
    assert not report["2027_prospective_data_used"]
    # Year-ahead data only, not later-year/feature leakage:
    assert "future_bonneville_fish_count" not in report["only_forecast_known_features"]
    assert "roni_peak_warm_lag2y" not in report["only_forecast_known_features"]
    result = run_local(model, quality, historical, tmp_path / "research_results")
    assert result["manifest"]["status"] == "exploratory_historical_only"
    assert result["manifest"]["metrics_rows"] == len(metrics)
    assert not result["manifest"]["production_predictions_published"]
    assert not (tmp_path / "research_results" / "model.pkl").exists()
    assert (tmp_path / "research_results" / "year_holdout_metrics.csv").exists()


@pytest.mark.parametrize("tamper", [
    "view", "quality", "historical", "historical_audit", "year_summary",
])
def test_research_refuses_tampered_local_sources(tmp_path, tamper):
    model, quality, historical, *_ = _fixture(tmp_path)
    paths = {
        "view": model / "model_view_wdfw.csv",
        "quality": quality / "wdfw_august_date_reasons.csv",
        "historical": historical / "wdfw_daily_retained_cpue_2014_2026.csv",
        "historical_audit": historical / "historical_audit.json",
        "year_summary": quality / "wdfw_august_year_summary.csv",
    }
    paths[tamper].write_bytes(paths[tamper].read_bytes() + b"\n")
    with pytest.raises(ResearchEvaluationError, match="SHA-256 mismatch"):
        load_audited_views(model, quality, historical)


def test_preserves_unapproved_training_gate_in_primary_benchmark(tmp_path):
    from chrome_ai.benchmark import run_benchmark
    model, quality, historical, *_ = _fixture(tmp_path)
    data, _, _ = load_audited_views(model, quality, historical)
    with pytest.raises(ValueError, match="Unapproved source"):
        run_benchmark(data, source="wdfw", species="chinook")


def test_never_trains_label_on_closed_day_or_wrong_effort(tmp_path):
    _, _, _, data, qa = _fixture(tmp_path)
    bad = data.copy()
    bad.loc[bad.date.eq("2015-08-10"), "chinook_cpue"] = 0.1
    qa.loc[qa.date.eq("2015-08-10"), "chinook_reason"] = "retention_closed_or_release_only"
    with pytest.raises(ResearchEvaluationError, match="not cleared"):
        select_audited_august(bad, qa, "chinook")
    bad = data.copy()
    bad.loc[bad.date.eq("2015-08-10"), "chinook_cpue"] = 1.0
    with pytest.raises(ResearchEvaluationError, match="disagrees"):
        select_audited_august(bad, qa.assign(
            chinook_reason="observed_retained_cpue"
        ), "chinook")


def test_implausible_source_day_removed_with_date_logged(tmp_path):
    _, _, _, data, qa = _fixture(tmp_path)
    source = data.copy()
    date = "2017-08-12"
    source.loc[source.date.eq(date), "coho_kept"] = 80
    source.loc[source.date.eq(date), "coho_cpue"] = 4.0
    selected, audit = select_audited_august(source, qa, "coho")
    assert date not in set(selected.date)
    assert audit["excluded_implausible_dates"] == [date]
    assert audit["excluded_implausible"] == 1
    assert len(selected) == len(data) - 1


def test_2025_cross_species_effort_anomaly_excluded_for_both_fish(tmp_path):
    _, _, _, data, qa = _fixture(tmp_path)
    # Add the real suspect date to this synthetic fixture, with both species
    # marked observed so the source-wide quarantine—not a CPUE threshold—
    # must remove it from both model fitting selections.
    row = data.iloc[[0]].copy()
    row["date"] = "2025-08-27"
    row["year"] = 2025
    row["chinook_anglers"] = 5
    row["coho_anglers"] = 5
    row["chinook_kept"] = 3
    row["coho_kept"] = 141
    row["chinook_cpue"] = 0.6
    row["coho_cpue"] = 28.2
    data = pd.concat([data, row], ignore_index=True)
    qa = qa.copy()
    qa.loc[qa.date.eq("2025-08-27"), [
        "chinook_reason", "coho_reason"
    ]] = "observed_retained_cpue"
    for fish in ("chinook", "coho"):
        selected, audit = select_audited_august(data, qa, fish)
        assert "2025-08-27" not in set(selected.date)
        assert audit["excluded_source_anomaly_dates"] == ["2025-08-27"]
        assert audit["excluded_source_anomaly"] == 1
        assert audit["legacy_observed_label_on_quarantine_dates"] == ["2025-08-27"]
        assert audit["research_rows"] == len(data) - 1


def test_explicit_effort_anomaly_label_is_excluded_without_raising(tmp_path):
    _, _, _, data, qa = _fixture(tmp_path)
    row = data.iloc[[0]].copy()
    row["date"] = "2025-08-27"
    row["year"] = 2025
    row["chinook_anglers"] = 5
    row["coho_anglers"] = 5
    row["chinook_kept"] = 3
    row["coho_kept"] = 141
    row["chinook_cpue"] = 0.6
    row["coho_cpue"] = 28.2
    data = pd.concat([data, row], ignore_index=True)
    qa = qa.copy()
    qa.loc[qa.date.eq("2025-08-27"), [
        "chinook_reason", "coho_reason"
    ]] = "inconsistent_cross_species_sample_effort"
    for fish in ("chinook", "coho"):
        selected, audit = select_audited_august(data, qa, fish)
        assert "2025-08-27" not in set(selected.date)
        assert audit["excluded_source_anomaly_dates"] == ["2025-08-27"]
        assert audit["legacy_observed_label_on_quarantine_dates"] == []
        assert audit["research_rows"] == len(data) - 1


def test_anomaly_reason_on_an_unreviewed_date_is_rejected(tmp_path):
    _, _, _, data, qa = _fixture(tmp_path)
    qa = qa.copy()
    qa.loc[qa.date.eq("2016-08-04"), "chinook_reason"] = (
        "inconsistent_cross_species_sample_effort"
    )
    with pytest.raises(ResearchEvaluationError, match="not cleared"):
        select_audited_august(data, qa, "chinook")


def test_2027_outcome_not_permitted_in_research(tmp_path):
    model, quality, historical, data, _ = _fixture(tmp_path)
    future = data.iloc[[0]].copy()
    future["date"] = "2027-08-01"
    future["year"] = 2027
    new = pd.concat([data, future], ignore_index=True)
    path = model / "model_view_wdfw.csv"
    new.to_csv(path, index=False)
    manifest_path = model / "source_model_views_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["views"]["wdfw"]["staged_sha256"] = _hash(path)
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ResearchEvaluationError, match="prospective"):
        load_audited_views(model, quality, historical)
