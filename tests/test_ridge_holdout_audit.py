"""Synthetic checks for the Chinook holdout audit. No local archives required."""
import numpy as np
import pandas as pd
import pytest

from chrome_ai.ridge_holdout_audit import (
    HoldoutAuditError,
    assert_expanding_counts,
    audit_joined_frames,
    compare_frozen_spec,
    skill_pct,
)


def _frames():
    rows = []
    daily = []
    metrics = []
    train = 40
    for year, n, model_error, seasonal_error in (
        (2016, 10, 0.10, 0.12),
        (2017, 8, 0.11, 0.10),
        (2018, 9, 0.09, 0.13),
    ):
        metrics.append({
            "species": "chinook", "model": "ridge", "feature_set": "season_tides",
            "holdout_year": year, "train_rows": train, "test_rows": n,
            "mae": model_error,
        })
        for day in range(1, n + 1):
            actual = 0.2
            rows.append({
                "date": f"{year}-08-{day:02d}", "source": "wdfw", "species": "chinook",
                "model": "ridge", "feature_set": "season_tides", "holdout_year": year,
                "actual_cpue": actual, "predicted_cpue": actual + model_error,
            })
            daily.append({
                "date": f"{year}-08-{day:02d}", "species": "chinook", "holdout_year": year,
                "actual_cpue": actual,
                "seasonal_climatology_predicted_cpue": actual + seasonal_error,
            })
        train += n
    return pd.DataFrame(rows), pd.DataFrame(daily), pd.DataFrame(metrics)


def test_skill_and_expanding_counts_match_the_constructed_holdout():
    predictions, daily, metrics = _frames()
    report = audit_joined_frames(predictions, daily, metrics, replicates=1000, seed=7)
    assert report["test_days"] == 27
    assert report["holdout_years"] == [2016, 2017, 2018]
    # Absolute errors: 10*0.10 + 8*0.11 + 9*0.09 over 27 days, versus 10*0.12 + 8*0.10 + 9*0.13.
    assert report["model_mae"] == pytest.approx(2.69 / 27)
    assert report["seasonal_mae"] == pytest.approx(3.17 / 27)
    assert report["skill_vs_seasonal_pct"] == pytest.approx(100 * (1 - 2.69 / 3.17))
    assert report["prospective_skill"] is False
    assert report["year_bootstrap"]["not_a_prospective_confidence_interval"] is True
    assert report["train_year_names_present"] is False
    broken = metrics.copy()
    broken.loc[broken.holdout_year.eq(2017), "train_rows"] = 1
    with pytest.raises(HoldoutAuditError, match="expand"):
        assert_expanding_counts(broken)


def test_future_year_and_mismatched_targets_are_rejected():
    predictions, daily, metrics = _frames()
    future = predictions.copy()
    future.loc[0, "holdout_year"] = 2027
    with pytest.raises(HoldoutAuditError):
        audit_joined_frames(future, daily, metrics, replicates=1000, seed=1)
    shifted = predictions.copy()
    shifted["actual_cpue"] = shifted["actual_cpue"] + 1
    with pytest.raises(HoldoutAuditError, match="disagree"):
        audit_joined_frames(shifted, daily, metrics, replicates=1000, seed=1)


def test_frozen_spec_comparison_requires_exact_parameters():
    frozen = {
        "intercept": 0.2, "training_rows": 4, "max_training_year": 2026,
        "prospective_2027_outcomes_used": False, "approved_for_paid_forecasts": False,
        "coefficients_standardized": [0.1, 0.2],
        "scaler_means": [1.0, 2.0],
        "scaler_scales": [1.0, 1.0],
        "imputer_medians": [1.0, 2.0],
        "seasonal_reference_by_august_day": [0.2] * 31,
    }
    same = compare_frozen_spec(frozen, dict(frozen))
    assert same["matches_in_memory_refit"] is True
    changed = dict(frozen)
    changed["coefficients_standardized"] = [0.1, 0.3]
    assert compare_frozen_spec(frozen, changed)["matches_in_memory_refit"] is False
    assert same["full_sample_fit_is_not_the_expanding_window_skill"] is True


def test_zero_seasonal_error_cannot_produce_a_skill():
    with pytest.raises(HoldoutAuditError):
        skill_pct(0.1, 0.0)
    with pytest.raises(HoldoutAuditError):
        skill_pct(np.nan, 0.2)
