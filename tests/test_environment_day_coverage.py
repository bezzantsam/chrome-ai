import pandas as pd
import pytest

from chrome_ai.environment_day_coverage import (
    summarize_ndbc_august, summarize_usgs_august,
)


def test_ndbc_counts_days_not_raw_samples():
    rows = pd.DataFrame({
        "date_utc": ["2020-07-31", "2020-08-01", "2020-08-02", "2020-08-03"],
        "wspd_valid_samples": [5, 12, 0, 1],
        "wvht_valid_samples": [8, 3, 1, 0],
        "wtmp_valid_samples": [5, 8, 0, 1],
    })
    result = summarize_ndbc_august(rows, 2020)
    assert result["august_reported_days"] == 3
    assert result["wind_days"] == 2
    assert result["wave_days"] == 2
    assert result["water_temp_days"] == 2
    assert result["wind_wave_temp_same_day"] == 1


def test_ndbc_rejects_duplicates_and_bad_counts():
    rows = pd.DataFrame({
        "date_utc": ["2020-08-01", "2020-08-01"],
        "wspd_valid_samples": [1, 1],
        "wvht_valid_samples": [1, 1],
        "wtmp_valid_samples": [1, 1],
    })
    with pytest.raises(ValueError, match="Duplicate"):
        summarize_ndbc_august(rows, 2020)
    rows.loc[1, "date_utc"] = "2020-08-02"
    rows.loc[1, "wvht_valid_samples"] = -1
    with pytest.raises(ValueError, match="Invalid daily sample counts"):
        summarize_ndbc_august(rows, 2020)


def test_usgs_coverage_preserves_missing_parameters():
    data = pd.DataFrame({
        "date": ["2024-07-31", "2024-08-01", "2024-08-02",
                 "2024-08-02", "2024-08-03"],
        "parameter_code": ["00060", "00060", "00060", "00010", "00060"],
        "value": [12000, 13000, None, 12.3, 14000],
    })
    result = summarize_usgs_august(data, 2024)
    assert result["august_reported_days"] == 3
    assert result["river_flow_days"] == 2
    assert result["river_temp_days"] == 1
    assert result["river_turbidity_days"] == 0


def test_usgs_rejects_duplicate_parameter_days():
    data = pd.DataFrame({
        "date": ["2024-08-01", "2024-08-01"],
        "parameter_code": ["00060", "00060"],
        "value": [100, 110],
    })
    with pytest.raises(ValueError, match="Duplicate"):
        summarize_usgs_august(data, 2024)
