import numpy as np
import pandas as pd
import pytest

from chrome_ai.wave_height_lag_ablation import (
    FEATURE, LAG_DAYS, attach_wave_lag, score_matched_ridge,
)


def test_wave_lag_uses_only_three_day_prior_utc_observation():
    fish = pd.DataFrame({
        "date": ["2025-08-01", "2025-08-03"],
        "year": [2025, 2025],
    })
    wave = pd.DataFrame({
        "date": ["2025-07-29", "2025-07-31", "2025-08-01"],
        FEATURE: [1.1, 2.4, 99.0],
    })
    joined = attach_wave_lag(fish, wave)
    assert LAG_DAYS == 3
    assert joined[FEATURE].tolist() == [1.1, 2.4]
    assert joined.wave_observation_utc_date.dt.strftime("%Y-%m-%d").tolist() == [
        "2025-07-29", "2025-07-31"]


def test_duplicate_wave_dates_fail_closed():
    fishing = pd.DataFrame({"date": ["2025-08-04"], "year": [2025]})
    waves = pd.DataFrame({
        "date": ["2025-08-01", "2025-08-01"], FEATURE: [1.0, 2.0]})
    with pytest.raises(ValueError, match="Duplicate"):
        attach_wave_lag(fishing, waves)


def test_fixed_ridge_comparison_matches_train_and_test_dates():
    fish, wave = [], []
    for year in range(2014, 2026):
        for day in range(1, 32):
            date = f"{year}-08-{day:02d}"
            fish.append({
                "date": date, "year": year,
                "chinook_cpue": 0.06 + 0.003 * day + 0.001 * (year-2014),
                "august_day": day,
                "tide_high_ft": 7.0 + (day % 3) * 0.3,
                "tide_low_ft": -0.5 + (day % 4) * 0.1,
                "tide_range_ft": 7.5 + (day % 3) * 0.3-(day % 4)*0.1,
            })
            wave.append({
                "date": pd.Timestamp(date) - pd.Timedelta(days=3),
                FEATURE: 0.3 + day * 0.02 + (year-2014) * 0.01,
            })
    wave_frame = pd.DataFrame(wave)
    wave_frame.loc[
        wave_frame.date.eq(pd.Timestamp("2025-08-12")), FEATURE] = np.nan
    joined = attach_wave_lag(pd.DataFrame(fish), wave_frame)
    yearly, daily = score_matched_ridge(joined)
    assert list(yearly.holdout_year) == list(range(2016, 2026))
    assert len(daily) == yearly.test_days.sum()
    assert daily.date.is_unique
    assert not daily.date.eq("2025-08-15").any()
    assert daily.ridge_original_pred.ge(0).all()
    assert daily.ridge_plus_wave_lag3d_pred.ge(0).all()
    assert pd.to_datetime(daily.date).sub(pd.to_datetime(
        daily.wave_observation_utc_date)).dt.days.eq(3).all()


def test_rejects_unarchived_2026_holdout():
    fish = pd.DataFrame({
        "date": ["2026-08-04"], "year": [2026],
        "chinook_cpue": [0.1], "august_day": [4],
        "tide_high_ft": [7.4], "tide_low_ft": [-0.4],
        "tide_range_ft": [7.8], FEATURE: [1.1],
    })
    with pytest.raises(ValueError, match="outside 2014"):
        score_matched_ridge(fish)
