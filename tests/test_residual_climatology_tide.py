import numpy as np
import pandas as pd
import pytest

from chrome_ai.residual_climatology_tide import (
    ARCHIVED_RIDGE_MAE,
    ResidualExperimentError,
    assert_worktree_output,
    evaluate,
)


def _rows(years, days, cpue_for, tide_for, source="wdfw"):
    rows = []
    for year in years:
        for day in days:
            high, low, span = tide_for(year, day)
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "year": year,
                "source_dataset": source,
                "chinook_cpue": float(cpue_for(year, day, span)),
                "tide_high_ft": high,
                "tide_low_ft": low,
                "tide_range_ft": span,
            })
    return pd.DataFrame(rows)


def _quiet_tide(year, day):
    return 7.0 + (day % 3) * 0.1, -0.4, 7.4 + (day % 3) * 0.1


def _panel(years=range(2014, 2019), days=range(1, 17)):
    return _rows(
        years,
        days,
        lambda year, day, span: 0.12 + 0.004 * day + 0.01 * (year % 3),
        _quiet_tide,
    )


def test_future_year_never_enters_training():
    result = evaluate(_panel())
    seen = {fold["holdout_year"]: fold for fold in result["folds"]}
    assert set(seen) == {2016, 2017, 2018}
    assert seen[2016]["train_years"] == [2014, 2015]
    assert seen[2016]["residual_train_years"] == [2015]
    assert 2017 not in seen[2016]["train_years"]
    assert 2018 not in seen[2016]["train_years"]
    for fold in result["folds"]:
        assert fold["train_year_max"] < fold["holdout_year"]
        assert fold["residual_train_year_max"] < fold["holdout_year"]
        assert fold["holdout_year"] not in fold["train_years"]
        assert fold["holdout_year"] not in fold["residual_train_years"]
    mismatched = _panel()
    mismatched.loc[0, "year"] = 2014
    mismatched.loc[0, "date"] = "2016-08-01"
    with pytest.raises(ResidualExperimentError, match="does not match"):
        evaluate(mismatched)


def test_2027_rows_are_rejected():
    future = _panel(years=range(2014, 2018))
    extra = future.iloc[[0]].copy()
    extra["date"] = "2027-08-04"
    extra["year"] = 2027
    with pytest.raises(ResidualExperimentError, match="2027"):
        evaluate(pd.concat([future, extra], ignore_index=True))
    labeled = future.iloc[[0]].copy()
    labeled["date"] = "2027-08-04"
    labeled["year"] = 2016
    with pytest.raises(ResidualExperimentError, match="2027"):
        evaluate(pd.concat([future, labeled], ignore_index=True))


def test_missing_tide_and_cpue_stay_missing():
    frame = _panel()
    frame.loc[frame.date.eq("2018-08-05"), "tide_low_ft"] = np.nan
    frame.loc[frame.date.eq("2018-08-06"), "chinook_cpue"] = np.nan
    result = evaluate(frame)
    exclusions = result["exclusions"].set_index("date")
    tide_row = exclusions.loc["2018-08-05"]
    cpue_row = exclusions.loc["2018-08-06"]
    assert tide_row.exclusion_reason == "missing_tide"
    assert pd.isna(tide_row.tide_low_ft)
    assert tide_row.tide_low_ft != 0
    assert pd.isna(tide_row.residual_ridge_pred)
    assert cpue_row.exclusion_reason == "missing_cpue"
    assert pd.isna(cpue_row.chinook_cpue)
    assert pd.isna(cpue_row.residual_ridge_pred)
    assert not result["daily"].date.isin(["2018-08-05", "2018-08-06"]).any()
    assert result["daily"].residual_ridge_pred.notna().all()
    assert not (result["exclusions"][list(result["spec"]["residual_features"])] == 0).all().all()


def test_odfw_and_wdfw_targets_are_not_concatenated():
    wdfw = _panel()
    odfw = wdfw.iloc[:4].copy()
    odfw["date"] = [f"2019-08-{day:02d}" for day in range(1, 5)]
    odfw["year"] = 2019
    odfw["source_dataset"] = "odfw"
    odfw["chinook_encounter_cpue"] = odfw["chinook_cpue"] + 0.5
    with pytest.raises(ResidualExperimentError, match="WDFW"):
        evaluate(pd.concat([wdfw, odfw], ignore_index=True))
    only_odfw = wdfw.copy()
    only_odfw["source_dataset"] = "odfw_estimated"
    only_odfw["chinook_encounter_cpue"] = only_odfw["chinook_cpue"]
    with pytest.raises(ResidualExperimentError, match="WDFW|ODFW"):
        evaluate(only_odfw)
    hidden = wdfw.copy()
    hidden["chinook_encounter_cpue"] = hidden["chinook_cpue"] * 2
    with pytest.raises(ResidualExperimentError, match="encounter"):
        evaluate(hidden)


def test_negative_control_matches_climatology():
    result = evaluate(_panel())
    daily = result["daily"]
    assert np.allclose(
        daily.seasonal_climatology_pred,
        daily.residual_intercept_only_pred,
        rtol=0,
        atol=1e-12,
    )
    assert result["arms"]["residual_intercept_only"]["mae"] == pytest.approx(
        result["arms"]["seasonal_climatology"]["mae"], rel=0, abs=1e-12
    )
    assert result["spec"]["residual_features"] == [
        "tide_high_ft", "tide_low_ft", "tide_range_ft"
    ]
    assert result["spec"]["august_day_in_residual_model"] is False
    assert result["decision"]["approved_for_modeling"] is False
    assert result["decision"]["production_model_saved"] is False


def _noise_frame():
    rng = np.random.default_rng(12345)
    rows = []
    for year in range(2014, 2027):
        for day in range(1, 25):
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "year": year,
                "source_dataset": "wdfw",
                "chinook_cpue": float(0.48 + rng.normal(0.0, 0.04)),
                "tide_high_ft": float(rng.normal(8.0, 0.5)),
                "tide_low_ft": float(rng.normal(-0.5, 0.3)),
                "tide_range_ft": float(rng.normal(7.5, 0.6)),
            })
    return pd.DataFrame(rows)


def _strong_frame():
    rows = []
    for year in range(2014, 2027):
        for day in range(1, 29):
            span = ((year * 17 + day * 11) % 97) / 96.0
            rows.append({
                "date": f"{year}-08-{day:02d}",
                "year": year,
                "source_dataset": "wdfw",
                "chinook_cpue": float(0.05 + 0.55 * span),
                "tide_high_ft": float(8.2 + 0.15 * span),
                "tide_low_ft": float(1.0 - span),
                "tide_range_ft": float(span),
            })
    return pd.DataFrame(rows)


def test_pure_noise_tide_is_not_supported():
    result = evaluate(_noise_frame())
    decision = result["decision"]
    assert decision["supported"] is False
    assert decision["keep_existing_ridge"] is True
    assert not all(decision["checks"].values())
    assert result["arms"]["residual_ridge"]["n_years"] == 11
    assert np.allclose(
        result["daily"].seasonal_climatology_pred,
        result["daily"].residual_intercept_only_pred,
        rtol=0,
        atol=1e-12,
    )


def test_strong_tide_residual_is_supported():
    result = evaluate(_strong_frame())
    decision = result["decision"]
    ridge = result["arms"]["residual_ridge"]
    assert ridge["n_years"] == 11
    assert ridge["years_better_than_seasonal"] >= 8
    assert ridge["mae"] < ARCHIVED_RIDGE_MAE
    assert decision["bootstrap"]["skill_pct_ci95_low"] > 0
    assert decision["checks"]["bootstrap_ci_excludes_zero_on_skill_positive_side"]
    assert decision["checks"]["at_least_8_of_11_years_better_than_seasonal"]
    assert decision["checks"]["pooled_mae_strictly_better_than_original_ridge"]
    assert decision["supported"] is True
    assert decision["approved_for_modeling"] is False


def test_refuses_parent_checkout_writes():
    with pytest.raises(ResidualExperimentError, match="parent checkout"):
        assert_worktree_output(
            "/Users/sambezzant/chrome-ai/outputs/residual_climatology_tide"
        )
