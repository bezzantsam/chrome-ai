import pandas as pd
import pytest

from chrome_ai.targets import standardize_observations


def test_odfw_encounters_include_releases():
    data = pd.DataFrame({"date": ["2025-08-01", "2025-08-02"],
                         "angler_trips": [10, 20], "chinook_kept": [2, 1],
                         "chinook_released": [3, 1]})
    result = standardize_observations(data, "odfw", "chinook")
    assert result["chinook_encounter_cpue"].tolist() == [0.5, 0.1]
    assert set(result["cpue_definition"]) == {"kept_plus_released_per_angler_trip"}


def test_wdfw_does_not_assume_releases():
    data = pd.DataFrame({"date": ["2018-08-01"], "chinook_anglers": [10],
                         "chinook_kept": [2], "chinook_cpue": [0.2]})
    result = standardize_observations(data, "wdfw", "chinook")
    assert result.loc[0, "chinook_cpue"] == pytest.approx(0.2)
    assert result.loc[0, "cpue_definition"] == "retained_catch_per_sampled_angler"
    assert "chinook_encounter_cpue" not in result


def test_source_data_requires_no_duplicate_days_and_consistent_cpue():
    data = pd.DataFrame({"date": ["2023-08-01", "2023-08-01"],
                         "chinook_anglers": [8, 10], "chinook_kept": [3, 2]})
    with pytest.raises(ValueError, match="Duplicate fishing dates"):
        standardize_observations(data, "wdfw", "chinook")
    data = data.iloc[:1].copy()
    data["chinook_cpue"] = [0.25]
    with pytest.raises(ValueError, match="disagrees"):
        standardize_observations(data, "wdfw", "chinook")


def test_odfw_missing_releases_rejected():
    data = pd.DataFrame({"date": ["2024-08-01"], "angler_trips": [10], "coho_kept": [4]})
    with pytest.raises(ValueError, match="coho_released"):
        standardize_observations(data, "odfw", "coho")


def test_invalid_effort_produces_missing_target_not_fake_zero():
    data = pd.DataFrame({"date": ["2018-08-01"],
                         "coho_anglers": [0], "coho_kept": [5]})
    result = standardize_observations(data, "wdfw", "coho")
    assert pd.isna(result.loc[0, "coho_cpue"])
