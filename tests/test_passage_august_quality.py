import pandas as pd
import pytest

from chrome_ai.passage_august_quality import summarize_august


def _frame():
    return pd.DataFrame({
        "date": ["2025-07-31", "2025-08-01", "2025-08-02",
                 "2025-08-03", "2025-08-04"],
        "site": ["bonneville"] * 5,
        "species": ["chinook"] * 5,
        "adult_count": [7, 0, 15, None, None],
        "adult_count_source_value": [7, 0, 15, -2, None],
        "observation_status": [
            "reported", "reported", "reported",
            "negative_source_value_requires_review", "not_reported",
        ],
    })


def test_counts_negative_zero_and_missing_separately():
    audit, flags = summarize_august(
        _frame(), year=2025, site="bonneville", species="chinook"
    )
    assert audit["august_listed_days"] == 4
    assert audit["august_unlisted_days"] == 27
    assert "2025-08-05" in audit["august_unlisted_dates"]
    assert audit["august_explicit_zero_days"] == 1
    assert audit["august_positive_days"] == 1
    assert audit["august_negative_source_days"] == 1
    assert audit["august_not_reported_days"] == 1
    assert flags.date.tolist() == ["2025-08-03"]
    assert flags.adult_count_source_value.tolist() == [-2]
    assert audit["approved_for_modeling"] is False


def test_fails_if_negative_source_value_was_zero_filled():
    f = _frame()
    f.loc[f.date.eq("2025-08-03"), "adult_count"] = 0
    with pytest.raises(ValueError, match="Negative source"):
        summarize_august(f, year=2025, site="bonneville", species="chinook")


def test_fails_if_unreported_source_value_was_zero_filled():
    f = _frame()
    f.loc[f.date.eq("2025-08-04"), "adult_count"] = 0
    with pytest.raises(ValueError, match="Unreported passage"):
        summarize_august(f, year=2025, site="bonneville", species="chinook")


def test_fails_if_duplicate_calendar_date_or_station_mismatch():
    f = _frame()
    f.loc[f.date.eq("2025-08-04"), "date"] = "2025-08-03"
    with pytest.raises(ValueError, match="duplicated"):
        summarize_august(f, year=2025, site="bonneville", species="chinook")
    f = _frame()
    f.loc[f.date.eq("2025-08-04"), "site"] = "willamette_falls"
    with pytest.raises(ValueError, match="station/species"):
        summarize_august(f, year=2025, site="bonneville", species="chinook")
