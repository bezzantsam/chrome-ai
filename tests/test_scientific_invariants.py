"""Official-score guards and the published Chinook control recompute."""
import importlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from chrome_ai.benchmark import expanding_year_folds, run_benchmark
from chrome_ai.scientific_invariants import (
    InvariantViolation,
    SEASONAL_BASELINE_NAME,
    assert_expanding_year_split,
    assert_no_prospective_year,
    assert_targets_not_pooled,
    closed_or_zero_effort_not_a_label,
    decision_supported,
    missing_not_zero,
    official_score_allowed,
    prospective_skill_claim_allowed,
    reject_pooled_target_frame,
    reject_random_split_claim,
    reproduce_control_record,
    score_skill,
)

PARENT_OUTPUTS = Path("/Users/sambezzant/chrome-ai/outputs")
PARENT_SUMMARY = PARENT_OUTPUTS / "seasonal_baseline_comparison" / "seasonal_comparison_summary.csv"
PARENT_DAILY = PARENT_OUTPUTS / "seasonal_baseline_comparison" / "seasonal_baseline_daily_predictions.csv"
PARENT_YEARLY = PARENT_OUTPUTS / "seasonal_baseline_comparison" / "yearly_seasonal_comparison.csv"
PARENT_MANIFEST = PARENT_OUTPUTS / "seasonal_baseline_comparison" / "seasonal_comparison_manifest.json"
PARENT_PREDICTIONS = PARENT_OUTPUTS / "first_historical_comparison" / "year_holdout_predictions.csv"
PARENT_METRICS = PARENT_OUTPUTS / "first_historical_comparison" / "year_holdout_metrics.csv"
COMMITTED_RECORD = Path("research_results/control_reproduction_check.json")


def _august_frame(years, *, days=8, catch=2):
    rows = []
    for year in years:
        for day in range(1, days + 1):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "angler_trips": 20,
                "chinook_kept": catch,
                "chinook_released": 1,
                "tide_high_ft": 7.0,
                "tide_low_ft": -1.0,
                "tide_range_ft": 8.0,
            })
    return pd.DataFrame(rows)


def test_expanding_folds_keep_duplicate_years_and_unsorted_rows_in_the_past():
    years = pd.Series(
        [2025, 2022, 2024, 2022, 2023, 2025, 2023, 2024],
        index=[10, 3, 8, 1, 4, 9, 5, 7],
    )
    folds = list(expanding_year_folds(years, min_train_years=2))
    assert [year for year, _, _ in folds] == [2024, 2025]
    for year, train, test in folds:
        assert (years.to_numpy()[train] < year).all()
        assert set(years.to_numpy()[test]) == {year}
        assert set(train).isdisjoint(test)
        assert_expanding_year_split(years.to_numpy()[train], years.to_numpy()[test])


def test_expanding_split_rejects_empty_overlap_and_future_training():
    with pytest.raises(InvariantViolation, match="nonempty"):
        assert_expanding_year_split([], [2020])
    with pytest.raises(InvariantViolation, match="nonempty"):
        assert_expanding_year_split([2018], [])
    with pytest.raises(InvariantViolation, match="overlap"):
        assert_expanding_year_split([2018, 2019], [2019, 2020])
    with pytest.raises(InvariantViolation, match="strictly earlier"):
        assert_expanding_year_split([2018, 2021], [2020, 2022])
    assert_expanding_year_split([2014, 2015, 2015], [2016, 2018])


def test_run_benchmark_on_unsorted_duplicate_years_uses_expanding_folds(monkeypatch):
    import chrome_ai.benchmark as benchmark

    frame = _august_frame([2022, 2023, 2024, 2025, 2026]).sample(frac=1, random_state=0)
    seen = []
    real = benchmark.expanding_year_folds

    def _wrapped(years, min_train_years=2):
        for year, train, test in real(years, min_train_years):
            assert (years.to_numpy()[train] < year).all()
            assert set(years.to_numpy()[test]) == {year}
            seen.append(year)
            yield year, train, test

    monkeypatch.setattr(benchmark, "expanding_year_folds", _wrapped)
    metrics, predictions = benchmark.run_benchmark(
        frame, source="odfw", species="chinook", feature_set="season",
    )
    assert seen
    assert set(metrics["holdout_year"]) <= set(seen)
    dates = pd.to_datetime(predictions["date"])
    assert dates.dt.year.eq(predictions["holdout_year"]).all()
    assert not (dates.dt.year >= 2027).any()


def test_run_benchmark_drops_2027_and_refuses_to_score_it():
    frame = _august_frame([2022, 2023, 2024, 2025, 2026, 2027])
    assert int(pd.to_datetime(frame["date"]).dt.year.eq(2027).sum()) == 8
    metrics, predictions = run_benchmark(
        frame, source="odfw", species="chinook", feature_set="season",
    )
    assert 2027 not in set(metrics["holdout_year"])
    assert not pd.to_datetime(predictions["date"]).dt.year.eq(2027).any()
    assert set(metrics["holdout_year"]) == {2024, 2025, 2026}
    with pytest.raises(ValueError, match="2027"):
        run_benchmark(frame, source="odfw", species="chinook", through_year=2027)


def test_zero_effort_days_are_not_supervised_labels():
    frame = _august_frame([2022, 2023, 2024, 2025, 2026])
    frame = pd.concat([frame, pd.DataFrame([{
        "date": "2026-08-21",
        "angler_trips": 0,
        "chinook_kept": 0,
        "chinook_released": 0,
        "tide_high_ft": 7.0,
        "tide_low_ft": -1.0,
        "tide_range_ft": 8.0,
    }])], ignore_index=True)
    _, predictions = run_benchmark(
        frame, source="odfw", species="chinook", feature_set="season",
    )
    assert "2026-08-21" not in set(predictions["date"])
    closed_or_zero_effort_not_a_label(pd.DataFrame({
        "closed": [False],
        "effort": [0],
        "in_supervised_target": [False],
    }))
    with pytest.raises(InvariantViolation, match="zero-effort"):
        closed_or_zero_effort_not_a_label(pd.DataFrame({
            "closed": [True, False],
            "effort": [12, 0],
            "in_supervised_target": [True, True],
        }))


def test_random_split_and_pooled_targets_are_rejected():
    with pytest.raises(InvariantViolation, match="expanding_calendar_year"):
        reject_random_split_claim("random_permutation")
    reject_random_split_claim("expanding_calendar_year")
    assert official_score_allowed(
        split_kind="random_permutation",
        feature_names=["august_day", "tide_high_ft"],
        years=[2016, 2017, 2018],
        sources=["wdfw"],
    ) is False
    with pytest.raises(InvariantViolation, match="overlap"):
        assert_expanding_year_split([2016, 2017, 2018], [2018])
    with pytest.raises(InvariantViolation, match="distinct CPUE"):
        assert_targets_not_pooled("wdfw", "odfw")
    with pytest.raises(InvariantViolation, match="distinct CPUE"):
        assert_targets_not_pooled("odfw_estimated", "odfw_sampled")
    assert_targets_not_pooled("wdfw", "retained_catch_per_sampled_angler")
    mixed = pd.DataFrame({
        "date": ["2016-08-01", "2024-08-01"],
        "target": [0.2, 0.4],
        "cpue_definition": [
            "retained_catch_per_sampled_angler",
            "kept_plus_released_per_angler_trip",
        ],
    })
    with pytest.raises(InvariantViolation, match="mixes CPUE"):
        reject_pooled_target_frame(mixed)
    reject_pooled_target_frame(pd.DataFrame({
        "source": ["wdfw", "wdfw"],
        "target": ["chinook_cpue", "coho_cpue"],
    }))


def test_missing_values_must_stay_missing():
    observed = pd.Series([0.4, np.nan, 0.0])
    mask = observed.isna()
    missing_not_zero(observed, mask)
    coerced = observed.fillna(0)
    with pytest.raises(InvariantViolation, match="zero-filled"):
        missing_not_zero(coerced, mask)


def test_skill_names_its_baseline_and_zero_interval_is_not_support():
    assert score_skill(0.10, 0.20, baseline_name=SEASONAL_BASELINE_NAME) == pytest.approx(50.0)
    with pytest.raises(TypeError):
        score_skill(0.10, 0.20)
    with pytest.raises(InvariantViolation, match="baseline name"):
        score_skill(0.10, 0.20, baseline_name=" ")
    model = [0.10] * 11
    baseline = [0.11] * 11
    assert decision_supported(model, baseline, min_years_better=9, ci_low=0.0) is False
    assert decision_supported(model, baseline, min_years_better=9, ci_low=-3.3) is False
    assert decision_supported(model, baseline, min_years_better=9, ci_low=3.83) is True
    assert decision_supported(model, baseline, min_years_better=12, ci_low=3.83) is False
    assert prospective_skill_claim_allowed() is False
    with pytest.raises(InvariantViolation, match="2027"):
        assert_no_prospective_year([2016, 2026, 2027])


def test_numeric_screen_does_not_authorize_prospective_skill():
    supported = decision_supported(
        [0.101] * 9 + [0.12, 0.12],
        [0.112] * 11,
        min_years_better=9,
        ci_low=3.826808,
    )
    assert supported is True
    assert prospective_skill_claim_allowed() is False
    assert official_score_allowed(
        split_kind="expanding_calendar_year",
        feature_names=["august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft"],
        years=list(range(2016, 2027)),
        sources=["wdfw"],
    ) is True


def test_reproduction_record_arithmetic_and_fail_closed_gaps():
    summary = pd.DataFrame([{
        "species": "chinook",
        "feature_set": "season_tides",
        "model": "ridge",
        "holdout_years": 1,
        "test_days": 2,
        "seasonal_climatology_pooled_mae": 0.2,
        "model_pooled_mae": 0.1,
        "model_skill_vs_seasonal_pct": 50.0,
        "years_beating_seasonal": 1,
        "posthoc_selected_model": True,
        "approved_for_modeling": False,
    }])
    daily = pd.DataFrame({
        "date": ["2016-08-01", "2016-08-02"],
        "species": ["chinook", "chinook"],
        "holdout_year": [2016, 2016],
        "actual_cpue": [0.0, 0.4],
        "seasonal_climatology_predicted_cpue": [0.2, 0.2],
    })
    predictions = pd.DataFrame({
        "date": ["2016-08-01", "2016-08-02"],
        "source": ["wdfw", "wdfw"],
        "species": ["chinook", "chinook"],
        "target": ["chinook_cpue", "chinook_cpue"],
        "feature_set": ["season_tides", "season_tides"],
        "model": ["ridge", "ridge"],
        "holdout_year": [2016, 2016],
        "actual_cpue": [0.0, 0.4],
        "predicted_cpue": [0.0, 0.2],
    })
    record = reproduce_control_record(
        summary, predictions=predictions, seasonal_daily=daily,
    )
    assert record["recomputed_skill_pct"] == pytest.approx(50.0)
    assert record["skill_matches_published"] is True
    assert record["recomputed_model_mae"] == pytest.approx(0.1)
    assert record["recomputed_seasonal_mae"] == pytest.approx(0.2)
    assert record["years_beating_seasonal_recomputed"] == 1
    assert record["prospective_skill"] is False
    assert record["approved_for_modeling"] is False
    assert record["train_year_column_present"] is False
    assert record["train_years_strictly_before_test_verified"] is False
    assert record["no_2027_in_predictions_verified"] is True
    assert record["species_pooled_in_one_target"] is False
    assert record["odfw_rows_present"] is False
    wrong = summary.copy()
    wrong["model_skill_vs_seasonal_pct"] = 99.0
    assert reproduce_control_record(wrong)["skill_matches_published"] is False


def test_committed_control_record_is_internally_consistent_and_not_prospective():
    record = json.loads(COMMITTED_RECORD.read_text())
    assert record["prospective_skill"] is False
    assert record["approved_for_modeling"] is False
    assert record["posthoc_selected_model"] is True
    assert record["skill_matches_published"] is True
    assert record["train_years_strictly_before_test_verified"] is False
    assert record["train_year_column_present"] is False
    expected = score_skill(
        record["published_model_mae"],
        record["published_seasonal_mae"],
        baseline_name=SEASONAL_BASELINE_NAME,
    )
    assert record["recomputed_skill_pct"] == pytest.approx(expected)
    assert record["recomputed_skill_pct"] == pytest.approx(record["published_skill_pct"])


@pytest.mark.skipif(not PARENT_SUMMARY.is_file(), reason="local seasonal summary artifact is absent")
def test_recompute_published_chinook_skill_from_parent_csv():
    summary = pd.read_csv(PARENT_SUMMARY)
    predictions = pd.read_csv(PARENT_PREDICTIONS) if PARENT_PREDICTIONS.is_file() else None
    daily = pd.read_csv(PARENT_DAILY) if PARENT_DAILY.is_file() else None
    metrics = pd.read_csv(PARENT_METRICS) if PARENT_METRICS.is_file() else None
    record = reproduce_control_record(
        summary, predictions=predictions, seasonal_daily=daily, metrics=metrics,
    )
    assert record["published_seasonal_mae"] == pytest.approx(0.11163023523215948)
    assert record["published_model_mae"] == pytest.approx(0.10138168633020607)
    assert record["published_skill_pct"] == pytest.approx(9.180800238071086)
    assert record["skill_matches_published"] is True
    assert record["holdout_years"] == 11
    assert record["test_days"] == 275
    assert record["years_beating_seasonal_published"] == 9
    assert record["prospective_skill"] is False
    assert record["approved_for_modeling"] is False
    if predictions is not None and daily is not None:
        assert record["matched_daily_rows"] == 275
        assert record["daily_model_mae_matches_published"] is True
        assert record["daily_seasonal_mae_matches_published"] is True
        assert record["years_beating_matches_published"] is True
        assert record["no_2027_in_predictions_verified"] is True
        assert record["prediction_source_wdfw_only"] is True
        assert record["species_pooled_in_one_target"] is False
        assert record["holdout_year_equals_calendar_year"] is True
        assert record["train_years_strictly_before_test_verified"] is False
    if metrics is not None:
        assert record["expanding_train_row_arithmetic_consistent"] is True
    if COMMITTED_RECORD.is_file():
        committed = json.loads(COMMITTED_RECORD.read_text())
        assert committed["recomputed_skill_pct"] == pytest.approx(record["recomputed_skill_pct"])
        assert committed["recomputed_model_mae"] == pytest.approx(record["recomputed_model_mae"])
        assert committed["prospective_skill"] is False
    if PARENT_MANIFEST.is_file() and PARENT_YEARLY.is_file() and PARENT_DAILY.is_file():
        manifest = json.loads(PARENT_MANIFEST.read_text())
        hashes = manifest["output_sha256"]
        import hashlib
        assert hashlib.sha256(PARENT_SUMMARY.read_bytes()).hexdigest() == hashes["summary"]
        assert hashlib.sha256(PARENT_DAILY.read_bytes()).hexdigest() == hashes["daily"]
        assert hashlib.sha256(PARENT_YEARLY.read_bytes()).hexdigest() == hashes["yearly"]


def test_importing_shadow_modules_does_not_refit_or_issue(monkeypatch):
    import sys

    import sklearn.pipeline as pipeline

    def _refuse_fit(*_args, **_kwargs):
        raise AssertionError("shadow import refit a pipeline")

    monkeypatch.setattr(pipeline.Pipeline, "fit", _refuse_fit)
    before = set(sys.modules)
    shadow_model = importlib.reload(importlib.import_module("chrome_ai.shadow_model"))
    shadow_forecast = importlib.reload(importlib.import_module("chrome_ai.shadow_forecast"))
    added = set(sys.modules) - before
    assert not any(name == "chrome_ai.cloud_automation" or name.startswith("chrome_ai.cloud_")
                   for name in added)
    model_source = Path(shadow_model.__file__).read_text()
    forecast_source = Path(shadow_forecast.__file__).read_text()
    assert "cloud_automation" not in model_source
    assert "cloud_automation" not in forecast_source
    assert callable(shadow_model.load_spec)
    assert callable(shadow_model.register_model)
    assert callable(shadow_forecast.issue)
