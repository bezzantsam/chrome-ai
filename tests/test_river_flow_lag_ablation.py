import numpy as np
import pandas as pd
import pytest

from chrome_ai.river_flow_lag_ablation import (
    FLOW_LAG_DAYS, RESEARCH_FEATURE,
    attach_lagged_flow, compare_matched_years,
)


def test_flow_feature_uses_only_day_three_days_before_fishing():
    fishing = pd.DataFrame({
        "date": ["2025-08-01", "2025-08-02", "2025-08-04"],
        "year": [2025, 2025, 2025],
    })
    history = pd.DataFrame({
        "date": ["2025-07-29", "2025-07-30",
                 "2025-08-01", "2025-08-04"],
        RESEARCH_FEATURE: [100.0, 101.0, 102.0, 9999.0],
    })
    joined = attach_lagged_flow(fishing, history)
    assert FLOW_LAG_DAYS == 3
    assert joined[RESEARCH_FEATURE].tolist() == [100.0, 101.0, 102.0]
    assert joined["flow_observation_date"].dt.strftime(
        "%Y-%m-%d"
    ).tolist() == ["2025-07-29", "2025-07-30", "2025-08-01"]


def test_duplicate_flow_day_rejected():
    fishing = pd.DataFrame({"date": ["2025-08-04"], "year": [2025]})
    history = pd.DataFrame({
        "date": ["2025-08-01", "2025-08-01"],
        RESEARCH_FEATURE: [1.0, 2.0],
    })
    with pytest.raises(ValueError, match="Duplicate source"):
        attach_lagged_flow(fishing, history)


def test_forward_year_matched_models_use_same_dates_and_ignore_missing_flow():
    fishing, flow = [], []
    for year in range(2014, 2026):
        for day in range(1, 32):
            date = f"{year}-08-{day:02d}"
            fishing.append({
                "date": date, "year": year,
                "chinook_cpue": 0.08 + 0.008 * day + 0.001 * (year - 2014),
                "august_day": day,
                "tide_high_ft": 8.0 + (day % 3) / 4,
                "tide_low_ft": -1.0 + (day % 4) / 5,
                "tide_range_ft": 9.0 + (day % 3) / 4 - (day % 4) / 5,
            })
            flow.append({
                "date": pd.Timestamp(date) - pd.Timedelta(days=3),
                RESEARCH_FEATURE: float(20000 + day * 50 + (year - 2014) * 30),
            })
    source = pd.DataFrame(flow)
    # Deliberately missing an August target day's source flow.
    source.loc[source.date.eq(pd.Timestamp("2025-08-09")), RESEARCH_FEATURE] = np.nan
    joined = attach_lagged_flow(pd.DataFrame(fishing), source)
    yearly, preds = compare_matched_years(joined)
    assert len(yearly) == 10  # 2016–2025, two earlier complete training years
    assert set(yearly.holdout_year) == set(range(2016, 2026))
    assert not preds.date.eq("2025-08-12").any()  # its D-3 value is missing
    assert preds.date.is_unique
    assert len(preds) == yearly.test_days.sum()
    assert preds.ridge_original_pred.ge(0).all()
    assert preds.ridge_plus_flow_lag3d_pred.ge(0).all()
    assert pd.to_datetime(preds.date).sub(pd.to_datetime(
        preds.flow_observation_date
    )).dt.days.eq(3).all()


def test_comparison_rejects_2026_without_environment():
    fishing = pd.DataFrame({
        "date": ["2026-08-01"], "year": [2026], "chinook_cpue": [0.1],
        "august_day": [1], "tide_high_ft": [8.0],
        "tide_low_ft": [-1.0], "tide_range_ft": [9.0],
        RESEARCH_FEATURE: [100.0],
    })
    with pytest.raises(ValueError, match="Outside historical"):
        compare_matched_years(fishing)
