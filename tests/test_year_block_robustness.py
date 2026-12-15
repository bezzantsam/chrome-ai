import numpy as np
import pandas as pd
import pytest

from chrome_ai.year_block_robustness import (
    EvaluationReportError,
    selected_year_errors,
    year_block_sensitivity,
)


def _score_fixture():
    metrics, predictions, yearly, seasonal_daily = [], [], [], []
    for fish, model, features in (
        ("chinook", "ridge", "season_tides"),
        ("coho", "tree_depth_2", "season"),
    ):
        for year in range(2016, 2022):
            actual = 0.2 + (year - 2016) / 100
            baseline_guess = actual + 0.04
            model_guess = actual + (0.06 if year == 2021 else 0.03)
            error = abs(model_guess - actual)
            seasonal_error = abs(baseline_guess - actual)
            metrics.append({
                "species": fish, "model": model,
                "feature_set": features, "holdout_year": year,
                "test_rows": 3, "mae": error,
            })
            yearly.append({
                "species": fish, "model": model,
                "feature_set": features, "holdout_year": year,
                "test_days": 3, "model_mae": error,
                "seasonal_climatology_mae": seasonal_error,
                "research_only": True,
            })
            for day in (1, 2, 3):
                common = {
                    "date": f"{year}-08-{day:02d}", "species": fish,
                    "holdout_year": year,
                    "actual_cpue": actual,
                    "approval_status": "exploratory_unapproved",
                }
                predictions.append({
                    **common, "model": model, "feature_set": features,
                    "predicted_cpue": model_guess,
                })
                seasonal_daily.append({
                    **common,
                    "seasonal_climatology_predicted_cpue": baseline_guess,
                })
    return (
        pd.DataFrame(metrics), pd.DataFrame(predictions),
        pd.DataFrame(yearly), pd.DataFrame(seasonal_daily),
    )


def test_selected_year_scores_recomputed_against_exact_same_catches():
    metrics, predictions, yearly, daily = _score_fixture()
    result = selected_year_errors(metrics, predictions, yearly, daily)
    assert len(result) == 12
    assert set(result.species) == {"chinook", "coho"}
    assert result.research_only_posthoc.all()
    assert result.holdout_year.between(2016, 2021).all()
    assert result.loc[result.holdout_year.eq(2021), "model_better"].eq(False).all()
    assert result.loc[result.holdout_year.lt(2021), "model_better"].eq(True).all()


def test_year_bootstrap_reproducible_and_leave_one_season_out():
    metrics, predictions, yearly, daily = _score_fixture()
    scores = selected_year_errors(metrics, predictions, yearly, daily)
    summary, loo, draws = year_block_sensitivity(
        scores, replicates=1200, seed=42
    )
    summary2, loo2, draws2 = year_block_sensitivity(
        scores, replicates=1200, seed=42
    )
    pd.testing.assert_frame_equal(summary, summary2)
    pd.testing.assert_frame_equal(loo, loo2)
    pd.testing.assert_frame_equal(draws, draws2)
    assert len(summary) == 2
    assert len(loo) == 12
    assert len(draws) == 2400
    assert summary.holdout_years.eq(6).all()
    assert summary.test_days.eq(18).all()
    assert summary.years_model_beats_seasonal.eq(5).all()
    assert summary.years_model_loses_or_ties.eq(1).all()
    assert summary.worst_absolute_gain_year.eq(2021).all()
    assert summary.not_prospective_confidence_interval.all()
    assert np.isfinite(summary.year_resampling_2_5_pct).all()
    assert np.isfinite(summary.year_resampling_97_5_pct).all()
    # The single bad year should be visible in whole-year sensitivity.
    for fish in ("chinook", "coho"):
        sub = loo.loc[loo.species.eq(fish)]
        without_bad = float(sub.loc[
            sub.excluded_year.eq(2021), "model_skill_without_year_pct"
        ].iloc[0])
        assert without_bad > float(
            summary.loc[summary.species.eq(fish), "pooled_skill_pct"].iloc[0]
        )


def test_rejects_mismatched_models_dates_and_target_values():
    metrics, predictions, yearly, daily = _score_fixture()
    altered = daily.copy()
    altered.loc[0, "actual_cpue"] = 999.0
    with pytest.raises(EvaluationReportError, match="mismatched dates or targets"):
        selected_year_errors(metrics, predictions, yearly, altered)
    altered = predictions.copy()
    altered.loc[0, "date"] = "2016-08-22"
    with pytest.raises(EvaluationReportError, match="mismatched dates or targets"):
        selected_year_errors(metrics, altered, yearly, daily)
    altered = metrics.copy()
    altered.loc[0, "mae"] = 0.5
    with pytest.raises(EvaluationReportError, match="published metrics disagree"):
        selected_year_errors(altered, predictions, yearly, daily)


def test_rejects_future_or_missing_year_block_coverage():
    m, p, yearly, daily = _score_fixture()
    m = m.loc[~m.holdout_year.eq(2021)]
    p = p.loc[~p.holdout_year.eq(2021)]
    yearly = yearly.loc[~yearly.holdout_year.eq(2021)]
    daily = daily.loc[~daily.holdout_year.eq(2021)]
    summary = selected_year_errors(m, p, yearly, daily)
    assert summary.holdout_years if "holdout_years" in summary else len(summary) == 10
    with pytest.raises(EvaluationReportError, match="Insufficient/invalid"):
        year_block_sensitivity(
            summary.loc[summary.holdout_year.ne(2020)],
            replicates=1000
        )
