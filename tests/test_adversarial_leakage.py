"""Adversarial cases the official scorer must ignore and the guard must reject."""
import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import Ridge

from chrome_ai.benchmark import FEATURE_SETS, expanding_year_folds, make_models, run_benchmark
from chrome_ai.scientific_invariants import (
    InvariantViolation,
    assert_expanding_year_split,
    closed_or_zero_effort_not_a_label,
    missing_not_zero,
    official_score_allowed,
    reject_pooled_target_frame,
    reject_random_split_claim,
)
from chrome_ai.targets import standardize_observations


def _clean_claim(**overrides):
    claim = {
        "split_kind": "expanding_calendar_year",
        "feature_names": ["august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft"],
        "years": [2016, 2017, 2018],
        "sources": ["wdfw"],
    }
    claim.update(overrides)
    return claim


def test_same_day_and_future_year_features_improve_naive_mae_and_are_rejected():
    rng = np.random.default_rng(1)
    y = rng.normal(0.4, 0.08, size=30)
    day = np.arange(30, dtype=float).reshape(-1, 1)
    same_day = y.reshape(-1, 1)
    future = (y + rng.normal(0.0, 0.001, size=30)).reshape(-1, 1)

    honest = Ridge(alpha=1.0).fit(day[:20], y[:20])
    leaked = Ridge(alpha=1.0).fit(same_day[:20], y[:20])
    future_model = Ridge(alpha=1.0).fit(future[:20], y[:20])
    honest_mae = float(np.mean(np.abs(y[20:] - honest.predict(day[20:]))))
    leaked_mae = float(np.mean(np.abs(y[20:] - leaked.predict(same_day[20:]))))
    future_mae = float(np.mean(np.abs(y[20:] - future_model.predict(future[20:]))))
    assert leaked_mae < honest_mae
    assert future_mae < honest_mae
    assert leaked.predict(same_day[20:]).shape == (10,)

    assert official_score_allowed(**_clean_claim(
        feature_names=["same_day_catch"],
    )) is False
    assert official_score_allowed(**_clean_claim(
        feature_names=["future_year_cpue"],
        feature_available_year=2027,
        label_year=2016,
    )) is False
    assert official_score_allowed(**_clean_claim(
        feature_names=["tide_high_ft"],
        feature_available_year=2027,
        label_year=2016,
    )) is False
    assert official_score_allowed(**_clean_claim()) is True


def test_run_benchmark_does_not_score_an_extra_same_day_catch_column():
    rows = []
    for year in (2022, 2023, 2024, 2025, 2026):
        for day in range(1, 9):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "angler_trips": 20,
                "chinook_kept": 1 + day % 3,
                "chinook_released": 1,
                "tide_high_ft": 7.0 + day * 0.1,
                "tide_low_ft": -1.0,
                "tide_range_ft": 8.0 + day * 0.1,
            })
    frame = pd.DataFrame(rows)
    leaked = frame.copy()
    leaked["same_day_catch"] = leaked["chinook_kept"] + leaked["chinook_released"]
    _, plain = run_benchmark(frame, source="odfw", species="chinook", feature_set="season_tides")
    _, contaminated = run_benchmark(
        leaked, source="odfw", species="chinook", feature_set="season_tides",
    )
    order = ["model", "date", "holdout_year"]
    assert np.allclose(
        plain.sort_values(order).predicted_cpue.to_numpy(),
        contaminated.sort_values(order).predicted_cpue.to_numpy(),
    )
    assert all("same_day_catch" not in columns for columns in FEATURE_SETS.values())
    assert official_score_allowed(**_clean_claim(feature_names=["same_day_catch"])) is False


def test_zero_filling_missing_cpue_changes_mae_and_is_rejected():
    observed = np.array([0.4, np.nan, 0.6, np.nan])
    predicted = np.array([0.5, 0.5, 0.5, 0.5])
    mask = np.isnan(observed)
    honest = float(np.nanmean(np.abs(observed - predicted)))
    coerced = observed.copy()
    coerced[mask] = 0.0
    filled = float(np.mean(np.abs(coerced - predicted)))
    assert filled != pytest.approx(honest)
    assert filled > honest
    missing_not_zero(observed, mask)
    with pytest.raises(InvariantViolation, match="zero-filled"):
        missing_not_zero(coerced, mask)
    # A real zero catch on an observed day is not the same failure.
    missing_not_zero(pd.Series([0.0, 0.4]), [False, False])


def test_pooling_and_random_permutation_cannot_be_official_scores():
    with pytest.raises(InvariantViolation, match="mixes CPUE"):
        reject_pooled_target_frame(pd.DataFrame({
            "target": ["chinook_cpue", "chinook_encounter_cpue"],
        }))
    with pytest.raises(InvariantViolation, match="expanding_calendar_year"):
        reject_random_split_claim("kfold_shuffle")
    assert official_score_allowed(**_clean_claim(
        split_kind="random_permutation",
    )) is False
    assert official_score_allowed(**_clean_claim(
        sources=["wdfw", "odfw"],
    )) is False
    years = np.array([2016] * 5 + [2017] * 5 + [2018] * 5)
    permutation = np.array([0, 5, 10, 1, 6, 11, 2, 7, 12, 3, 8, 13, 4, 9, 14])
    train_years = years[permutation[:8]]
    test_years = years[permutation[8:]]
    assert set(train_years) & set(test_years)
    with pytest.raises(InvariantViolation):
        assert_expanding_year_split(train_years, test_years)


def test_closed_days_cannot_be_labeled_even_with_positive_effort():
    with pytest.raises(InvariantViolation, match="closed or zero-effort"):
        closed_or_zero_effort_not_a_label(pd.DataFrame({
            "closed": [True],
            "effort": [15],
            "in_supervised_target": [True],
        }))
    closed_or_zero_effort_not_a_label(pd.DataFrame({
        "closed": [True, False],
        "effort": [15, 15],
        "in_supervised_target": [False, True],
    }))


def test_median_imputer_and_scaler_fit_on_the_train_fold_only():
    rows = []
    for year, tide in ((2014, 1.0), (2015, 5.0)):
        for day in range(1, 11):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "angler_trips": 10,
                "chinook_kept": day,
                "chinook_released": 0,
                "tide_high_ft": tide,
                "tide_low_ft": 0.0,
                "tide_range_ft": 2.0,
            })
    for day in range(1, 7):
        rows.append({
            "date": f"2016-08-{day:02d}",
            "angler_trips": 10,
            "chinook_kept": day,
            "chinook_released": 0,
            "tide_high_ft": 100.0 if day <= 3 else np.nan,
            "tide_low_ft": 0.0,
            "tide_range_ft": 2.0,
        })
    frame = pd.DataFrame(rows)
    _, predictions = run_benchmark(
        frame, source="odfw", species="chinook", feature_set="season_tides",
    )
    data = standardize_observations(frame, "odfw", "chinook")
    data = data.loc[(data["date"].dt.month == 8) & (data["year"] <= 2026)].copy()
    data["august_day"] = data["date"].dt.day
    for column in FEATURE_SETS["season_tides"]:
        data[column] = pd.to_numeric(data[column], errors="coerce")
    target = "chinook_encounter_cpue"
    data = data.dropna(subset=[target]).sort_values("date").reset_index(drop=True)
    folds = [
        fold for fold in expanding_year_folds(data["year"], min_train_years=2)
        if len(fold[1]) >= 15 and len(fold[2]) >= 3
    ]
    assert [fold[0] for fold in folds] == [2016]
    _, train_idx, test_idx = folds[0]
    columns = FEATURE_SETS["season_tides"]
    features = data[columns]
    y = data[target]
    honest = make_models()["ridge"]
    honest.fit(features.iloc[train_idx], y.iloc[train_idx])
    leaked = make_models()["ridge"]
    leaked.fit(features, y)
    ridge = predictions.loc[predictions["model"].eq("ridge")]
    assert np.allclose(ridge["predicted_cpue"].to_numpy(), honest.predict(features.iloc[test_idx]))
    assert not np.allclose(
        ridge["predicted_cpue"].to_numpy(),
        leaked.predict(features.iloc[test_idx]),
        atol=1e-6,
    )
    train_tide = features.iloc[train_idx]["tide_high_ft"].to_numpy(dtype=float)
    all_tide = features["tide_high_ft"].to_numpy(dtype=float)
    train_median = float(np.nanmedian(train_tide))
    all_median = float(np.nanmedian(all_tide))
    assert train_median != pytest.approx(all_median)
    # season_tides order is august_day, tide_high_ft, tide_low_ft, tide_range_ft.
    assert honest.named_steps["impute"].statistics_[1] == pytest.approx(train_median)
    assert honest.named_steps["impute"].statistics_[1] != pytest.approx(all_median)
    train_mean = float(np.nanmean(train_tide))
    assert honest.named_steps["scale"].mean_[1] == pytest.approx(train_mean)
    assert honest.named_steps["scale"].mean_[1] != pytest.approx(leaked.named_steps["scale"].mean_[1])
    assert_expanding_year_split(data["year"].iloc[train_idx], data["year"].iloc[test_idx])
