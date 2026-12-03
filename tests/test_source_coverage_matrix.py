"""Synthetic coverage-auditor tests. No parent archives and no network."""
import hashlib

import pandas as pd
import pytest

from chrome_ai.source_coverage_matrix import (
    audit_agency_targets,
    audit_calendar_presence,
    audit_checksum,
    audit_duplicate_natural_keys,
    audit_effort_and_catch,
    audit_passage_counts,
    audit_sentinel_as_zero,
    classify_retention_day,
    exit_code_for,
    ndbc_variable_finding,
    summarize_ndbc_variable,
)


def test_missing_day_stays_missing_and_is_not_cpue_zero():
    findings = audit_calendar_presence(
        observed_dates=["2024-08-25"],
        expected_dates=["2024-08-25", "2024-08-26"],
        source_family="wdfw_retained",
        series_id="wdfw_retained_chinook",
        year=2024,
    )
    assert len(findings) == 1
    missing = findings[0]
    assert missing["date_or_blank"] == "2024-08-26"
    assert missing["status"] == "missing"
    assert missing["n_rows"] == 0
    assert missing["n_missing"] == 1
    assert "cpue" not in missing
    assert "missing_not_zero_catch" in missing["warning"]
    assert "cpue=0" not in missing["warning"]
    assert exit_code_for(findings) == 0


def test_closed_retention_day_is_not_a_zero_catch_label():
    closed = classify_retention_day(
        source_family="wdfw_retained",
        series_id="wdfw_retained_chinook",
        year=2015,
        day="2015-08-29",
        closed=True,
        cpue=float("nan"),
    )
    assert closed["status"] == "closed"
    assert "closed_retention_not_zero_catch" in closed["warning"]
    assert "cpue" not in closed
    assert closed["n_sentinel_as_zero"] == 0
    stored_zero = classify_retention_day(
        source_family="wdfw_retained",
        series_id="wdfw_retained_chinook",
        year=2015,
        day="2015-08-30",
        closed=True,
        cpue=0.0,
    )
    assert stored_zero["status"] != "present"
    assert "closed_retention_not_zero_catch" in stored_zero["warning"]
    assert stored_zero["n_sentinel_as_zero"] == 1
    assert exit_code_for([stored_zero]) == 2
    assert exit_code_for([closed]) == 0


def test_duplicate_dates_fail_the_integrity_gate():
    frame = pd.DataFrame({
        "source": ["wdfw", "wdfw"],
        "station": ["buoy10", "buoy10"],
        "species": ["chinook", "chinook"],
        "date": ["2024-08-01", "2024-08-01"],
    })
    finding = audit_duplicate_natural_keys(
        frame,
        ["source", "station", "species", "date"],
        source_family="wdfw_retained",
        series_id="wdfw_retained_chinook",
        year=2024,
    )
    assert finding["status"] == "duplicate"
    assert finding["n_duplicate_keys"] == 1
    assert exit_code_for([finding]) == 2
    unique = frame.iloc[:1]
    clean = audit_duplicate_natural_keys(
        unique,
        ["source", "station", "species", "date"],
        source_family="wdfw_retained",
        series_id="wdfw_retained_chinook",
        year=2024,
    )
    assert clean["status"] == "present"
    assert clean["n_duplicate_keys"] == 0
    assert exit_code_for([clean]) == 0


def test_negative_passage_count_stays_negative():
    preserved = audit_passage_counts(
        pd.DataFrame({
            "date": ["2014-12-18"],
            "adult_count": [pd.NA],
            "adult_count_source_value": [-1],
        }),
        source_family="passage",
        series_id="fpc_bon_chinook",
        year=2014,
    )
    assert preserved[0]["status"] == "negative_source_value"
    assert preserved[0]["n_negative"] == 1
    assert "negative_source_value_preserved=-1" in preserved[0]["warning"]
    assert "not_coerced_to_zero" in preserved[0]["warning"]
    assert preserved[0]["n_sentinel_as_zero"] == 0
    assert exit_code_for(preserved) == 0
    coerced = audit_passage_counts(
        pd.DataFrame({
            "date": ["2014-12-18"],
            "adult_count": [0],
            "adult_count_source_value": [-1],
        }),
        source_family="passage",
        series_id="fpc_bon_chinook",
        year=2014,
    )
    assert "=-1" in coerced[0]["warning"]
    assert coerced[0]["n_sentinel_as_zero"] == 1
    assert coerced[0]["status"] == "negative_source_value"
    assert exit_code_for(coerced) == 2


def test_ndbc_sentinels_are_not_observed_waves_or_temperatures():
    sentinels = {99.0, 999.0}
    summary = summarize_ndbc_variable([99.0, 999.0, 1.8, None], sentinels=sentinels)
    assert summary["n_observed"] == 1
    assert summary["observed_values"] == [1.8]
    assert summary["n_sentinel"] == 2
    finding = ndbc_variable_finding(
        [99.0, 999.0, 1.8, None],
        sentinels=sentinels,
        field="WVHT",
        source_family="environment_ndbc",
        series_id="ndbc_46029_wvht",
        year=2014,
    )
    assert finding["n_rows"] == 1
    assert finding["n_sentinel_as_zero"] == 0
    assert "not_counted_as_wave_or_temperature" in finding["warning"]
    substituted = audit_sentinel_as_zero(
        raw_values=["99.0", "1.2"],
        stored_values=[0.0, 1.2],
        sentinels=sentinels,
        field="WTMP",
        source_family="environment_ndbc",
        series_id="ndbc_46029_wtmp",
        year=2014,
    )
    assert substituted["n_rows"] == 1
    assert substituted["n_sentinel_as_zero"] == 1
    assert substituted["status"] != "present"
    assert exit_code_for([substituted]) == 2


def test_checksum_mismatch_fails_closed(tmp_path):
    path = tmp_path / "staged.csv"
    path.write_bytes(b"date,catch\n2024-08-01,1\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    matched = audit_checksum(
        path, digest,
        source_family="wdfw_retained",
        series_id="wdfw_daily",
        year=2024,
    )
    assert matched["checksum_ok"] is True
    assert matched["status"] == "present"
    assert exit_code_for([matched]) == 0
    mismatched = audit_checksum(
        path, "0" * 64,
        source_family="wdfw_retained",
        series_id="wdfw_daily",
        year=2024,
    )
    assert mismatched["status"] == "checksum_mismatch"
    assert mismatched["checksum_ok"] is False
    assert exit_code_for([mismatched]) == 2


def test_odfw_and_wdfw_rows_are_never_one_target_series():
    frame = pd.DataFrame({
        "agency": ["wdfw", "odfw"],
        "species": ["chinook", "chinook"],
        "target": ["retained_cpue", "encounter_cpue"],
        "date": ["2024-08-01", "2024-08-01"],
        "cpue": [0.2, 0.5],
    })
    findings = audit_agency_targets(frame)
    series = {row["series_id"] for row in findings}
    assert series == {"wdfw_retained_chinook", "odfw_encounter_chinook"}
    assert sum(row["n_rows"] for row in findings) == 2
    assert not any("wdfw" in row["series_id"] and "odfw" in row["series_id"] for row in findings)
    with pytest.raises(ValueError, match="pool"):
        audit_agency_targets(frame.drop(columns=["agency"]))
    mixed = frame.copy()
    mixed.loc[0, "target"] = "encounter_cpue"
    with pytest.raises(ValueError, match="pool"):
        audit_agency_targets(mixed)


def test_zero_effort_positive_catch_is_flagged_not_converted_to_a_rate():
    withheld = audit_effort_and_catch(
        pd.DataFrame({"date": ["2024-08-02"], "catch": [4], "effort": [0]}),
        catch_col="catch",
        effort_col="effort",
        source_family="wdfw_retained",
        series_id="wdfw_retained_coho",
        year=2024,
    )
    assert withheld[0]["status"] == "unverified"
    assert "zero_effort_positive_catch_rate_withheld_not_a_rate" in withheld[0]["warning"]
    assert "cpue" not in withheld[0]
    assert withheld[0]["n_sentinel_as_zero"] == 0
    assert exit_code_for(withheld) == 0
    stored = audit_effort_and_catch(
        pd.DataFrame({"date": ["2024-08-02"], "catch": [4], "effort": [0], "cpue": [0.0]}),
        catch_col="catch",
        effort_col="effort",
        rate_col="cpue",
        source_family="wdfw_retained",
        series_id="wdfw_retained_coho",
        year=2024,
    )
    assert stored[0]["status"] != "present"
    assert "rate_emitted_not_a_rate" in stored[0]["warning"]
    assert stored[0]["n_sentinel_as_zero"] == 1
    assert "cpue" not in stored[0]
    assert exit_code_for(stored) == 2
    missing_effort = audit_effort_and_catch(
        pd.DataFrame({"date": ["2024-08-03"], "catch": [2], "effort": [pd.NA]}),
        catch_col="catch",
        effort_col="effort",
        source_family="odfw_encounter",
        series_id="odfw_estimated_chinook",
        year=2024,
    )
    assert missing_effort[0]["status"] == "unverified"
    assert missing_effort[0]["n_sentinel_as_zero"] == 0
    assert exit_code_for(missing_effort) == 0
