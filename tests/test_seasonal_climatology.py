import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import mean_absolute_error

from chrome_ai.benchmark import expanding_year_folds
from chrome_ai.provisional_eval import select_audited_august
from chrome_ai.seasonal_climatology import (
    EvaluationReportError,
    previous_year_seasonal_mean,
    score_against_seasonal_baseline,
)


def _study():
    rows, qa = [], []
    for year in range(2014, 2019):
        for day in range(1, 32):
            date = f"{year}-08-{day:02d}"
            chinook = 1 + day % 7 + year % 3
            coho = 2 + day % 9 + year % 2
            rows.append({
                "date": date, "year": year, "source_dataset": "wdfw",
                "approved_for_modeling": False,
                "chinook_complete": True, "coho_complete": True,
                "chinook_kept": chinook, "coho_kept": coho,
                "chinook_anglers": 25, "coho_anglers": 25,
                "chinook_cpue": chinook / 25, "coho_cpue": coho / 25,
                "tide_high_ft": 8.1, "tide_low_ft": -0.5,
                "tide_range_ft": 8.6,
            })
            qa.append({
                "date": date, "year": year,
                "chinook_reason": "observed_retained_cpue",
                "coho_reason": "observed_retained_cpue",
            })
    view, audit = pd.DataFrame(rows), pd.DataFrame(qa)
    metrics, preds = [], []
    for fish in ("chinook", "coho"):
        selected, _ = select_audited_august(view, audit, fish)
        target = f"{fish}_cpue"
        for holdout, train_idx, test_idx in expanding_year_folds(
            selected.year, min_train_years=2
        ):
            actual = selected.iloc[test_idx][target].to_numpy()
            for features in ("season", "season_tides"):
                for model in ("training_mean", "ridge", "tree_depth_2"):
                    prediction = (
                        np.repeat(float(selected.iloc[train_idx][target].mean()), len(actual))
                        if model == "training_mean" else
                        np.maximum(0.0, actual - .03)
                    )
                    mae = float(mean_absolute_error(actual, prediction))
                    metrics.append({
                        "species": fish, "holdout_year": holdout,
                        "feature_set": features, "model": model,
                        "mae": mae, "test_rows": len(actual),
                        "train_rows": len(train_idx),
                    })
                    for day, observed, guess in zip(
                        selected.iloc[test_idx].date, actual, prediction
                    ):
                        preds.append({
                            "species": fish, "holdout_year": holdout,
                            "feature_set": features, "model": model,
                            "date": day, "actual_cpue": float(observed),
                            "predicted_cpue": float(guess),
                            "approval_status": "exploratory_unapproved",
                        })
    return view, audit, pd.DataFrame(metrics), pd.DataFrame(preds)


def test_fixed_five_day_window_uses_only_prior_years_and_local_days():
    train = pd.DataFrame({
        "date": [f"2014-08-{d:02d}" for d in range(1, 21)],
        "year": [2014] * 20,
        "chinook_cpue": list(range(1, 21)),
    })
    test = pd.DataFrame({
        "date": ["2015-08-10", "2015-08-01"],
        "year": [2015, 2015],
        "chinook_cpue": [999., 999.],
    })
    predicted = previous_year_seasonal_mean(train, test, target="chinook_cpue")
    assert predicted.tolist() == pytest.approx([10.0, 3.5])
    # Test outcome is deliberately 999 and NEVER used for predictions.
    test["chinook_cpue"] = [-100, -100]
    assert previous_year_seasonal_mean(
        train, test, target="chinook_cpue"
    ).tolist() == pytest.approx([10.0, 3.5])


def test_fallback_uses_prior_training_mean_not_zero_or_future():
    train = pd.DataFrame({
        "date": ["2014-08-01", "2015-08-31"],
        "year": [2014, 2015],
        "coho_cpue": [0.1, 0.9],
    })
    test = pd.DataFrame({
        "date": ["2016-08-16"], "year": [2016], "coho_cpue": [100]
    })
    assert previous_year_seasonal_mean(
        train, test, target="coho_cpue"
    ).tolist() == pytest.approx([0.5])
    with pytest.raises(EvaluationReportError, match="earlier years"):
        previous_year_seasonal_mean(
            test, train, target="coho_cpue"
        )
    future = test.assign(date="2027-08-16", year=2027)
    with pytest.raises(EvaluationReportError, match="earlier years"):
        previous_year_seasonal_mean(train, future, target="coho_cpue")


def test_score_all_models_on_exact_same_dates_with_no_future_years():
    view, qa, metrics, preds = _study()
    by_year, daily, summary = score_against_seasonal_baseline(
        view, qa, metrics, preds
    )
    assert set(summary.species) == {"chinook", "coho"}
    assert set(summary.feature_set) == {"season", "season_tides"}
    assert set(summary.model) == {
        "training_mean", "ridge", "tree_depth_2"
    }
    assert summary.holdout_years.eq(3).all()
    assert summary.test_days.eq(93).all()
    assert summary.approved_for_modeling.eq(False).all()
    assert set(by_year.holdout_year) == {2016, 2017, 2018}
    assert len(daily) == 2 * 3 * 31
    assert daily.approval_status.eq("exploratory_unapproved").all()
    assert summary.posthoc_selected_model.sum() == 2
    assert np.isfinite(summary.model_skill_vs_seasonal_pct).all()


def test_model_score_cannot_be_claimed_for_different_fishing_dates_or_labels():
    view, qa, metrics, preds = _study()
    wrong = preds.copy()
    wrong.loc[0, "actual_cpue"] = 100.0
    with pytest.raises(EvaluationReportError, match="dates or labels"):
        score_against_seasonal_baseline(view, qa, metrics, wrong)
    wrong = preds.copy()
    wrong.loc[0, "date"] = "2016-08-30"
    with pytest.raises(EvaluationReportError, match="dates or labels"):
        score_against_seasonal_baseline(view, qa, metrics, wrong)


def test_wrong_stored_model_mae_rejected():
    view, qa, metrics, preds = _study()
    wrong = metrics.copy()
    wrong.loc[0, "mae"] = 123.0
    with pytest.raises(EvaluationReportError, match="MAE disagrees"):
        score_against_seasonal_baseline(view, qa, wrong, preds)
