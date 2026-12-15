import numpy as np
import pandas as pd
import pytest

from chrome_ai.bonneville_passage_ablation import (
    FEATURE, LAST_OBSERVATION_LAG, WINDOW_DAYS,
    attach_prior_passage, compare_matched_ridge,
)


def test_exact_seven_days_end_three_days_before_fishery():
    fish = pd.DataFrame({"date": ["2025-08-10"], "year": [2025]})
    counts = pd.DataFrame({
        "date": pd.date_range("2025-08-01", "2025-08-10"),
        "passage_count": [1, 2, 3, 4, 5, 6, 7, 10000, 10000, 10000],
    })
    joined = attach_prior_passage(fish, counts)
    assert WINDOW_DAYS == 7 and LAST_OBSERVATION_LAG == 3
    assert joined[FEATURE].iloc[0] == pytest.approx(np.log1p(28))
    assert str(joined.latest_count_date.iloc[0].date()) == "2025-08-07"
    assert str(joined.earliest_count_date.iloc[0].date()) == "2025-08-01"


def test_missing_or_negative_source_window_never_zero_filled():
    fish = pd.DataFrame({"date": ["2025-08-10"], "year": [2025]})
    counts = pd.DataFrame({
        "date": pd.date_range("2025-08-01", "2025-08-07"),
        "passage_count": [1, 2, None, 4, 5, 6, 7],
    })
    assert np.isnan(attach_prior_passage(fish, counts)[FEATURE].iloc[0])
    counts = counts.loc[counts.date.ne(pd.Timestamp("2025-08-03"))]
    assert np.isnan(attach_prior_passage(fish, counts)[FEATURE].iloc[0])
    counts = pd.DataFrame({
        "date": pd.date_range("2025-08-01", "2025-08-07"),
        "passage_count": [1, 2, -1, 4, 5, 6, 7],
    })
    with pytest.raises(ValueError, match="Invalid FPC"):
        attach_prior_passage(fish, counts)


def test_fpc_duplicate_days_rejected():
    fish = pd.DataFrame({"date": ["2025-08-10"], "year": [2025]})
    counts = pd.DataFrame({
        "date": ["2025-08-07", "2025-08-07"],
        "passage_count": [1, 2],
    })
    with pytest.raises(ValueError, match="duplicate"):
        attach_prior_passage(fish, counts)


def test_identical_expanding_year_ridge_evaluation():
    rows, passage = [], []
    for year in range(2014, 2027):
        for day in pd.date_range(f"{year}-07-20", f"{year}-08-31"):
            passage.append({
                "date": day,
                "passage_count": float(500 + day.day * 3 + year - 2014),
            })
        for day in range(1, 32):
            date = f"{year}-08-{day:02d}"
            rows.append({
                "date": date, "year": year,
                "chinook_cpue": 0.05 + 0.003 * day + .001 * (year-2014),
                "august_day": day,
                "tide_high_ft": 7.0 + (day % 3)*0.2,
                "tide_low_ft": -0.7 + (day % 5)*0.1,
                "tide_range_ft": 7.7 + (day % 3)*0.2-(day % 5)*0.1,
            })
    passage = pd.DataFrame(passage)
    # Deliberately invalidate one count used by an August fishing-day window.
    passage.loc[
        passage.date.eq(pd.Timestamp("2025-07-29")), "passage_count"
    ] = np.nan
    joined = attach_prior_passage(pd.DataFrame(rows), passage)
    yearly, daily = compare_matched_ridge(joined)
    assert yearly.holdout_year.tolist() == list(range(2016, 2027))
    assert daily.date.is_unique
    assert len(daily) == yearly.test_days.sum()
    assert not daily.date.eq("2025-08-01").any()
    assert daily.ridge_original_pred.ge(0).all()
    assert daily.ridge_plus_prior_bonneville_pred.ge(0).all()
    assert pd.to_datetime(daily.date).sub(
        pd.to_datetime(daily.last_observed_passage_date)
    ).dt.days.eq(3).all()


def test_rejects_outside_2026_dataset():
    sample = pd.DataFrame({
        "date": ["2027-08-01"], "year": [2027],
        "chinook_cpue": [0.1], "august_day": [1],
        "tide_high_ft": [7.0], "tide_low_ft": [-1.0],
        "tide_range_ft": [8.0], FEATURE: [2.4],
    })
    with pytest.raises(ValueError, match="Outside approved"):
        compare_matched_ridge(sample)
