"""Acceptance checks for the estuary quality repair at a pinned commit.

Expected day classifications come from ``oracle.py``. That module does not
import the production classifier. Production output is the observed result.

Committed-artifact checks run on a clean checkout. The capture rebuild skips
when the gitignored inputs are absent, and that skip is a dependency
limitation.
"""
from __future__ import annotations

import csv
import hashlib
import json
import socket
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from chrome_ai.estuary_temperature import (
    absent_day_reason,
    build_estuary_quality_revision,
    complete_daily_calendar,
    daily_from_samples,
    feature_schema,
    notice_timezone_policy,
    samples_from_payload,
)
from tests.independent_estuary_repair_acceptance.oracle import (
    CAPTURE_START,
    CAPTURE_THROUGH,
    ENVIRONMENT_TABLE_VERSION,
    PACIFIC,
    TABLE_VERSION,
    classify_empty_day,
    classify_present_day,
    classify_sample,
    gmt_dates_touched_by_pacific_day,
    notice_expectation,
    pacific_day_fully_inside_no_data,
    partial_no_data_gmt_date,
)

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "research_results"
REVISION = RESULTS / "estuary_temperature_quality_revision" / "2"
PREDECESSOR_DAILY = RESULTS / "estuary_temperature_daily.csv"
PREDECESSOR_FEATURES = RESULTS / "estuary_temperature_feature_table.csv"
PREDECESSOR_SCHEMA = RESULTS / "estuary_temperature_schema.json"
PREDECESSOR_SELECTION = RESULTS / "estuary_temperature_source_selection.json"
PREDECESSOR_ELIGIBILITY = RESULTS / "estuary_temperature_eligibility.json"
ENVIRONMENT_TABLE = RESULTS / "environment_feature_table.csv"
CAPTURE = Path(
    "/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature"
)
MODEL_DIR = Path("/Users/sambezzant/chrome-ai/artifacts/model_views")
QUALITY_DIR = Path("/Users/sambezzant/chrome-ai/artifacts/quality_audit")
HISTORICAL_DIR = Path("/Users/sambezzant/chrome-ai/artifacts/historical")
RIDGE = Path("/Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json")
ARCHIVE = Path("/Users/sambezzant/chrome-ai/artifacts/environment")
RECOVERY = Path(
    "/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery"
)
ISSUANCE = Path(
    "/Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/"
    "20261111T083414941082Z-7450d011-fecdac1d"
)
PROTECTED = (
    ISSUANCE / "issuance_manifest.json",
    ISSUANCE / "issued_shadow_predictions.jsonl",
    ISSUANCE / "noaa_issued_predicted_tides.csv",
)
PROVENANCE = {
    "source_sha256": "a" * 64,
    "source_url": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
    "retrieved_utc": "2026-11-15T19:00:00+00:00",
}
NUMERIC_TOLERANCE = 1e-9


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _directory_hashes(directory: Path) -> dict[str, str]:
    return {
        str(path.relative_to(directory)): _sha256(path)
        for path in sorted(item for item in directory.rglob("*") if item.is_file())
    }


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def _blank(value: str | None) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none"}:
        return ""
    return text


def _numeric_equal(before: str, after: str) -> bool:
    left = _blank(before)
    right = _blank(after)
    if left == right:
        return True
    if not left or not right:
        return False
    return abs(float(left) - float(right)) <= NUMERIC_TOLERANCE


def _payload(rows: list[dict]) -> dict:
    return {
        "metadata": {"id": "9439040", "name": "Astoria", "lat": "46.2073", "lon": "-123.7683"},
        "data": rows,
    }


def _api_row(stamp: datetime, value: str, flag: str = "0,0,0") -> dict:
    if stamp.tzinfo is None:
        raise AssertionError("fixture timestamp needs a timezone")
    return {"t": stamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"), "v": value, "f": flag}


def _hours(day: date, hours: range, value: str = "17.0", flag: str = "0,0,0") -> list[dict]:
    rows = []
    for hour in hours:
        stamp = datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC)
        rows.append(_api_row(stamp, value, flag))
    return rows


def _samples(rows: list[dict]) -> list[dict]:
    samples = []
    for row in rows:
        stamp = datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        samples.append({"stamp": stamp, "value": row["v"], "flag": row["f"]})
    return samples


def _observed_day(
    rows: list[dict],
    spans: list[dict],
    day: date,
    *,
    capture_start: date | None = None,
    captured_through: date | None = None,
) -> pd.Series:
    samples = samples_from_payload(_payload(rows), requested_units="metric", provenance=PROVENANCE)
    spanned = complete_daily_calendar(
        daily_from_samples(samples),
        spans,
        capture_start=day - timedelta(days=1) if capture_start is None else capture_start,
        captured_through=day + timedelta(days=1) if captured_through is None else captured_through,
    )
    matched = spanned.loc[spanned["observation_date"].eq(day.isoformat())]
    assert len(matched) == 1
    return matched.iloc[0]


def _assert_day(actual: pd.Series, expected: dict) -> None:
    assert actual["reason_code"] == expected["reason"]
    assert actual["reason_detail"] == expected["detail"]
    if expected["value"] is None:
        assert pd.isna(actual["value"])
    else:
        assert float(actual["value"]) == pytest.approx(expected["value"])
    assert int(actual["sample_count"]) == expected["sample_count"]


def _span(start: str, end: str) -> dict:
    return {"start": date.fromisoformat(start), "end": date.fromisoformat(end), "sha256": "b" * 64}


def test_unzoned_notice_stays_unproven_and_candidates_are_assumptions():
    expected = notice_expectation()
    assert expected["timestamp_has_explicit_offset"] is False
    assert expected["status"] == "unproven"
    assert expected["candidates_are_source_facts"] is False
    assert expected["earlier"] == datetime(2026, 10, 8, 23, 0, tzinfo=timezone.utc)
    assert expected["later"].astimezone(timezone.utc) == datetime(2026, 10, 9, 6, 0, tzinfo=timezone.utc)
    assert expected["earlier"] < expected["later"]
    observed = notice_timezone_policy()
    assert observed["literal_timestamp"] == expected["literal"]
    assert observed["timestamp_has_explicit_offset"] is False
    assert observed["status"] == "unproven"
    assert observed["candidate_if_wall_time_is_utc"] == expected["utc_reading"].isoformat()
    assert observed["candidate_if_wall_time_is_america_los_angeles"] == expected["pacific_reading"].isoformat()
    assert observed["processing_policy"]["role"] == "conservative_assumption_not_a_source_fact"
    schema = feature_schema()
    assert "dissemination_disabled_at_utc" not in schema
    assert schema["notice_timezone_policy"]["status"] == "unproven"
    assert schema["notice_timezone_policy"]["timestamp_has_explicit_offset"] is False
    assert schema["table_version"] == TABLE_VERSION


def test_october_8_accepted_hours_stay_incomplete_and_null():
    day = date(2026, 10, 8)
    rows = _hours(day, range(16), value="17.4")
    samples = _samples(rows)
    expected = classify_present_day(day, samples, [])
    assert expected == {
        "reason": "incomplete_day",
        "detail": "fewer_than_18_local_hours_or_shorter_than_17_hours",
        "value": None,
        "sample_count": 16,
    }
    rejected_mean = sum(float(row["v"]) for row in rows) / len(rows)
    assert rejected_mean == pytest.approx(17.4)
    actual = _observed_day(rows, [], day)
    _assert_day(actual, expected)
    assert actual["reason_code"] != "dissemination_disabled"
    assert actual["reason_code"] != "observed"


def test_notice_boundary_and_adjacent_days_keep_nulls_on_rejected_hours():
    notice = notice_expectation()
    before = notice["earlier"] - timedelta(minutes=1)
    at_boundary = notice["earlier"]
    after = notice["earlier"] + timedelta(minutes=1)
    assert classify_sample(before, "16.2", "0,0,0") == "observed"
    assert classify_sample(at_boundary, "16.2", "0,0,0") == "dissemination_disabled"
    assert classify_sample(after, "16.2", "0,0,0") == "dissemination_disabled"
    assert notice_timezone_policy()["status"] == "unproven"

    october_7 = date(2026, 10, 7)
    complete = _hours(october_7, range(24), value="15.5")
    expected_complete = classify_present_day(october_7, _samples(complete), [])
    assert expected_complete["reason"] == "observed"
    assert expected_complete["value"] == pytest.approx(15.5)
    _assert_day(_observed_day(complete, [], october_7), expected_complete)

    october_8 = date(2026, 10, 8)
    crossing = _hours(october_8, range(17), value="18.0")
    expected_crossing = classify_present_day(october_8, _samples(crossing), [])
    assert expected_crossing["reason"] == "dissemination_disabled"
    assert expected_crossing["value"] is None
    actual_crossing = _observed_day(crossing, [], october_8)
    _assert_day(actual_crossing, expected_crossing)
    assert pd.isna(actual_crossing["value"])

    for day in (date(2026, 10, 8), date(2026, 10, 9), date(2026, 11, 15)):
        expected_empty = classify_empty_day(day, [])
        assert expected_empty["value"] is None
        assert expected_empty["reason"] == "internal_gap"
        assert expected_empty["reason"] != "dissemination_disabled"
        actual_empty = _observed_day([], [], day)
        _assert_day(actual_empty, expected_empty)
    october_9 = classify_empty_day(date(2026, 10, 9), [])
    assert "unzoned_sensor_notice_does_not_establish_this_absence" in october_9["detail"]
    october_8_empty = classify_empty_day(date(2026, 10, 8), [])
    assert "unzoned_sensor_notice_does_not_establish_this_absence" not in october_8_empty["detail"]
    beyond = classify_empty_day(date(2026, 11, 16), [])
    assert beyond["reason"] == "beyond_capture"
    assert beyond["value"] is None
    observed_reason, observed_detail, _covering = absent_day_reason(
        date(2026, 11, 16), [], CAPTURE_START, CAPTURE_THROUGH,
    )
    assert observed_reason == beyond["reason"] == "beyond_capture"
    assert observed_detail == beyond["detail"]

    drift = date(2014, 5, 14)
    drift_rows = _hours(drift, range(24), value="12.0")
    expected_drift = classify_present_day(drift, _samples(drift_rows), [])
    assert expected_drift["reason"] == "documented_sensor_drift"
    assert expected_drift["value"] is None
    _assert_day(_observed_day(drift_rows, [], drift), expected_drift)
    replacement = date(2014, 5, 15)
    replacement_rows = _hours(replacement, range(24), value="14.0")
    expected_replacement = classify_present_day(replacement, _samples(replacement_rows), [])
    assert expected_replacement["reason"] == "observed"
    assert expected_replacement["value"] == pytest.approx(14.0)
    _assert_day(_observed_day(replacement_rows, [], replacement), expected_replacement)


def test_one_gmt_date_does_not_cover_a_pacific_day():
    june_30 = date(2026, 6, 30)
    january_15 = date(2026, 1, 15)
    assert gmt_dates_touched_by_pacific_day(june_30) == (date(2026, 6, 30), date(2026, 7, 1))
    assert gmt_dates_touched_by_pacific_day(january_15) == (date(2026, 1, 15), date(2026, 1, 16))
    only_first = [_span("2026-01-01", "2026-06-30")]
    only_second = [_span("2026-07-01", "2026-07-01")]
    both = [_span("2026-06-30", "2026-07-01")]
    assert pacific_day_fully_inside_no_data(june_30, only_first) is False
    assert pacific_day_fully_inside_no_data(june_30, only_second) is False
    assert pacific_day_fully_inside_no_data(june_30, both) is True
    assert partial_no_data_gmt_date(june_30, only_first) == date(2026, 6, 30)
    assert partial_no_data_gmt_date(june_30, only_second) == date(2026, 7, 1)
    assert partial_no_data_gmt_date(june_30, both) is None
    winter_only = [_span("2026-01-15", "2026-01-15")]
    winter_both = [_span("2026-01-15", "2026-01-16")]
    assert pacific_day_fully_inside_no_data(january_15, winter_only) is False
    assert pacific_day_fully_inside_no_data(january_15, winter_both) is True

    expected_partial_empty = classify_empty_day(june_30, only_first)
    assert expected_partial_empty["reason"] == "internal_gap"
    assert expected_partial_empty["reason"] != "api_reported_no_data"
    _assert_day(_observed_day([], only_first, june_30), expected_partial_empty)
    expected_full_empty = classify_empty_day(june_30, both)
    assert expected_full_empty["reason"] == "api_reported_no_data"
    assert expected_full_empty["value"] is None
    _assert_day(_observed_day([], both, june_30), expected_full_empty)
    expected_winter = classify_empty_day(january_15, winter_only)
    assert expected_winter["reason"] == "internal_gap"
    _assert_day(_observed_day([], winter_only, january_15), expected_winter)


def test_june_30_keeps_qc_hours_and_the_partial_no_data_date():
    day = date(2026, 6, 30)
    rows = _hours(day, range(18, 24), value="", flag="1,1,1")
    only_gmt_june_30 = [_span("2026-01-01", "2026-06-30")]
    expected = classify_present_day(day, _samples(rows), only_gmt_june_30)
    assert expected["reason"] == "qc_excluded_partial_day_inside_api_no_data_response"
    assert "qc_excluded" in expected["detail"]
    assert "api_reported_no_data covers GMT 2026-06-30" in expected["detail"]
    assert expected["value"] is None
    assert expected["sample_count"] == 6
    _assert_day(_observed_day(rows, only_gmt_june_30, day), expected)

    only_gmt_july_1 = [_span("2026-07-01", "2026-07-01")]
    morning = _hours(day, range(6), value="", flag="1,1,1")
    expected_morning = classify_present_day(day, _samples(morning), only_gmt_july_1)
    assert expected_morning["reason"] == "qc_excluded_partial_day_inside_api_no_data_response"
    assert "api_reported_no_data covers GMT 2026-07-01" in expected_morning["detail"]
    assert expected_morning["value"] is None
    _assert_day(_observed_day(morning, only_gmt_july_1, day), expected_morning)

    both = [_span("2026-06-30", "2026-07-01")]
    expected_both = classify_present_day(day, _samples(rows), both)
    assert expected_both["reason"] == "qc_excluded"
    assert expected_both["value"] is None
    assert expected_both["sample_count"] == 6
    actual_both = _observed_day(rows, both, day)
    _assert_day(actual_both, expected_both)
    assert actual_both["reason_code"] != "api_reported_no_data"


def test_corrected_identifiers_name_the_estuary_contract_and_leave_the_baseline():
    corrected = json.loads((REVISION / "estuary_temperature_eligibility.json").read_text())
    schema = json.loads((REVISION / "estuary_temperature_schema.json").read_text())
    predecessor = json.loads(PREDECESSOR_ELIGIBILITY.read_text())
    predecessor_schema = json.loads(PREDECESSOR_SCHEMA.read_text())
    assert corrected["table_version"] == TABLE_VERSION
    assert corrected["schema"]["table_version"] == TABLE_VERSION
    assert schema["table_version"] == TABLE_VERSION
    assert schema["notice_timezone_policy"]["status"] == "unproven"
    assert schema["notice_timezone_policy"]["timestamp_has_explicit_offset"] is False
    feature_versions = {row["table_version"] for row in _rows(REVISION / "estuary_temperature_feature_table.csv")}
    assert feature_versions == {TABLE_VERSION}
    assert predecessor["table_version"] == ENVIRONMENT_TABLE_VERSION
    assert predecessor["schema"]["table_version"] == TABLE_VERSION
    assert "notice_timezone_policy" not in predecessor_schema
    assert _sha256(ENVIRONMENT_TABLE) == "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
    assert _sha256(PREDECESSOR_DAILY) == "010e2b88791c10cc1e754fa48087ebd5f954f20d381c10385d5cb5b810d5058e"
    assert _sha256(PREDECESSOR_FEATURES) == "2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285"


def test_independent_recount_matches_the_claimed_revision_totals():
    before_daily = _rows(PREDECESSOR_DAILY)
    after_daily = _rows(REVISION / "estuary_temperature_daily.csv")
    before_features = _rows(PREDECESSOR_FEATURES)
    after_features = _rows(REVISION / "estuary_temperature_feature_table.csv")
    report = json.loads((REVISION / "before_after.json").read_text())
    expected_days = (CAPTURE_THROUGH - CAPTURE_START).days + 1
    assert len(before_daily) == len(after_daily) == expected_days
    assert [row["observation_date"] for row in before_daily] == [row["observation_date"] for row in after_daily]
    assert len({row["observation_date"] for row in after_daily}) == expected_days
    assert len(before_features) == len(after_features) == 403
    assert {(row["target_date"], row["feature_id"]) for row in before_features} == {
        (row["target_date"], row["feature_id"]) for row in after_features
    }
    assert all(row["target_date"][5:7] == "08" for row in after_features)

    classification_changes = []
    byte_value_changes = []
    numeric_value_changes = []
    for before, after in zip(before_daily, after_daily):
        if _blank(before["value"]) != _blank(after["value"]):
            byte_value_changes.append(before["observation_date"])
        if not _numeric_equal(before["value"], after["value"]):
            numeric_value_changes.append(before["observation_date"])
        if before["reason_code"] != after["reason_code"] or _blank(before["reason_detail"]) != _blank(after["reason_detail"]):
            classification_changes.append({
                "observation_date": before["observation_date"],
                "before_reason": before["reason_code"],
                "after_reason": after["reason_code"],
                "before_detail": _blank(before["reason_detail"]),
                "after_detail": _blank(after["reason_detail"]),
                "before_value": _blank(before["value"]),
                "after_value": _blank(after["value"]),
            })
    assert len(classification_changes) == 40
    assert byte_value_changes == []
    assert numeric_value_changes == []
    assert classification_changes == report["daily_classification_changes"]
    assert report["daily_value_changes"] == []
    june_30 = next(row for row in after_daily if row["observation_date"] == "2026-06-30")
    october_8 = next(row for row in after_daily if row["observation_date"] == "2026-10-08")
    october_9 = next(row for row in after_daily if row["observation_date"] == "2026-10-09")
    november_15 = next(row for row in after_daily if row["observation_date"] == "2026-11-15")
    assert june_30["reason_code"] == "qc_excluded_partial_day_inside_api_no_data_response"
    assert "qc_excluded" in june_30["reason_detail"]
    assert "api_reported_no_data covers GMT 2026-06-30" in june_30["reason_detail"]
    assert _blank(june_30["value"]) == ""
    assert june_30["sample_count"] == "6"
    assert october_8["reason_code"] == "incomplete_day"
    assert _blank(october_8["value"]) == ""
    assert october_8["distinct_local_hours"] == "16"
    assert october_9["reason_code"] == "internal_gap"
    assert "unzoned_sensor_notice_does_not_establish_this_absence" in october_9["reason_detail"]
    assert _blank(october_9["value"]) == ""
    assert november_15["reason_code"] == "internal_gap"
    assert _blank(november_15["value"]) == ""
    later = [row for row in after_daily if "2026-10-09" <= row["observation_date"] <= "2026-11-15"]
    assert len(later) == 38
    assert {row["reason_code"] for row in later} == {"internal_gap"}
    assert all(_blank(row["value"]) == "" for row in later)

    feature_byte_changes = []
    feature_numeric_changes = []
    reason_changes = []
    eligibility_changes = []
    for before, after in zip(before_features, after_features):
        if _blank(before["value"]) != _blank(after["value"]):
            feature_byte_changes.append(before["target_date"])
        if not _numeric_equal(before["value"], after["value"]):
            feature_numeric_changes.append(before["target_date"])
        if before["reason_code"] != after["reason_code"]:
            reason_changes.append(before["target_date"])
        if before["eligible_for_retrospective_research"].strip().lower() != after["eligible_for_retrospective_research"].strip().lower():
            eligibility_changes.append(before["target_date"])
    assert feature_byte_changes == []
    assert feature_numeric_changes == []
    assert reason_changes == []
    assert eligibility_changes == []
    assert _sha256(PREDECESSOR_FEATURES) == _sha256(REVISION / "estuary_temperature_feature_table.csv")
    assert _sha256(PREDECESSOR_SELECTION) == _sha256(REVISION / "estuary_temperature_source_selection.json")
    before_eligible = sum(row["eligible_for_retrospective_research"].strip().lower() == "true" for row in before_features)
    after_eligible = sum(row["eligible_for_retrospective_research"].strip().lower() == "true" for row in after_features)
    assert before_eligible == after_eligible == 310
    assert report["eligible_august_dates_before"] == 310
    assert report["eligible_august_dates_after"] == 310
    assert report["august_feature_values_unchanged"] is True
    assert report["august_feature_reasons_unchanged"] is True
    assert report["august_feature_eligibility_unchanged"] is True
    assert report["predecessor"]["daily_sha256"] == _sha256(PREDECESSOR_DAILY)
    assert report["predecessor"]["feature_table_sha256"] == _sha256(PREDECESSOR_FEATURES)
    assert report["predecessor"]["schema_sha256"] == _sha256(PREDECESSOR_SCHEMA)
    assert report["predecessor"]["source_selection_sha256"] == _sha256(PREDECESSOR_SELECTION)
    assert report["predecessor"]["eligibility_sha256"] == _sha256(PREDECESSOR_ELIGIBILITY)
    assert report["predecessor"]["environment_feature_table_sha256"] == _sha256(ENVIRONMENT_TABLE)
    assert report["corrected_table_version"] == TABLE_VERSION
    assert _sha256(REVISION / "estuary_temperature_daily.csv") == "ab6a96a50308108aeaef3ae20078d19f39e619ca9651783a197c6cc50240810d"
    assert _sha256(REVISION / "before_after.json") == "e8d64069f93dbbd047583c8fdbdf18aa3a573c9374bfb6f3b28a85e6f8e31335"


def test_rebuild_from_read_only_captures_matches_corrected_products(tmp_path, monkeypatch):
    required = [CAPTURE, MODEL_DIR, QUALITY_DIR, HISTORICAL_DIR, RIDGE, ARCHIVE, RECOVERY, *PROTECTED]
    missing = [path for path in required if not path.exists()]
    if missing:
        names = ", ".join(path.name for path in missing)
        pytest.skip(f"dependency limitation: raw capture inputs are not in this checkout: {names}")

    def _refuse_connect(self, *args, **kwargs):
        raise OSError("network_refused_for_estuary_acceptance")

    monkeypatch.setattr(socket.socket, "connect", _refuse_connect)
    before = {
        "capture": _directory_hashes(CAPTURE),
        "archive": _directory_hashes(ARCHIVE),
        "recovery": _directory_hashes(RECOVERY),
        "ridge": _sha256(RIDGE),
        "protected": {path.name: _sha256(path) for path in PROTECTED},
        "daily": _sha256(PREDECESSOR_DAILY),
        "environment": _sha256(ENVIRONMENT_TABLE),
    }

    def refuse_fetch(url: str):
        raise AssertionError(f"live fetch was attempted: {url}")

    build_estuary_quality_revision(
        capture_dir=CAPTURE,
        model_dir=MODEL_DIR,
        quality_dir=QUALITY_DIR,
        historical_dir=HISTORICAL_DIR,
        ridge_path=RIDGE,
        protected=list(PROTECTED),
        predecessor_table=ENVIRONMENT_TABLE,
        predecessor_report=RESULTS / "environment_feature_eligibility.json",
        predecessor_daily=PREDECESSOR_DAILY,
        predecessor_schema=PREDECESSOR_SCHEMA,
        predecessor_selection=PREDECESSOR_SELECTION,
        predecessor_eligibility=PREDECESSOR_ELIGIBILITY,
        archive_dir=ARCHIVE,
        recovery_dir=RECOVERY,
        revision_dir=tmp_path / "revision",
    )
    after = {
        "capture": _directory_hashes(CAPTURE),
        "archive": _directory_hashes(ARCHIVE),
        "recovery": _directory_hashes(RECOVERY),
        "ridge": _sha256(RIDGE),
        "protected": {path.name: _sha256(path) for path in PROTECTED},
        "daily": _sha256(PREDECESSOR_DAILY),
        "environment": _sha256(ENVIRONMENT_TABLE),
    }
    assert after == before
    rebuilt = tmp_path / "revision"
    for name in (
        "estuary_temperature_daily.csv",
        "estuary_temperature_feature_table.csv",
        "estuary_temperature_schema.json",
        "estuary_temperature_source_selection.json",
    ):
        assert _sha256(rebuilt / name) == _sha256(REVISION / name)
    rebuilt_report = json.loads((rebuilt / "estuary_temperature_eligibility.json").read_text())
    committed_report = json.loads((REVISION / "estuary_temperature_eligibility.json").read_text())
    assert rebuilt_report["table_version"] == committed_report["table_version"] == TABLE_VERSION
    assert rebuilt_report["schema"]["table_version"] == TABLE_VERSION
    assert rebuilt_report["daily_sha256"] == committed_report["daily_sha256"]
    assert rebuilt_report["table_sha256"] == committed_report["table_sha256"]
    assert rebuilt_report["daily_reason_counts"] == committed_report["daily_reason_counts"]
    rebuilt_manifest = json.loads((rebuilt / "before_after.json").read_text())
    committed_manifest = json.loads((REVISION / "before_after.json").read_text())
    assert rebuilt_manifest["daily_classification_changes"] == committed_manifest["daily_classification_changes"]
    assert rebuilt_manifest["daily_value_changes"] == []
    assert rebuilt_manifest["eligible_august_dates_after"] == 310
    raw = _independent_capture_days()
    corrected = {row["observation_date"]: row for row in _rows(rebuilt / "estuary_temperature_daily.csv")}
    assert corrected["2026-10-08"]["reason_code"] == raw["2026-10-08"]["reason"]
    assert _blank(corrected["2026-10-08"]["value"]) == ""
    assert corrected["2026-06-30"]["reason_code"] == raw["2026-06-30"]["reason"]
    assert "api_reported_no_data covers GMT 2026-06-30" in corrected["2026-06-30"]["reason_detail"]
    assert corrected["2026-06-30"]["sample_count"] == "6"


def _independent_capture_days() -> dict[str, dict]:
    """Read the stored bodies directly. Production classification is not used."""
    hourly = CAPTURE / "hourly"
    nodata = json.loads((hourly / "9439040_2026-01-01_2026-06-30_hourly.json").read_text())
    message = str((nodata.get("error") or {}).get("message", ""))
    assert "No data was found" in message
    body = json.loads((hourly / "9439040_2026-07-01_2026-11-15_hourly.json").read_text())
    assert str((body.get("metadata") or {}).get("id")) == "9439040"
    probe = json.loads((CAPTURE / "probes" / "9439040_2026-06-30_2026-07-02_h.json").read_text())
    assert "No data was found" in str((probe.get("error") or {}).get("message", ""))
    spans = [{"start": date(2026, 1, 1), "end": date(2026, 6, 30)}]
    grouped: dict[str, list[dict]] = {"2026-10-08": [], "2026-06-30": []}
    for item in body.get("data") or []:
        stamp = datetime.strptime(item["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        local_day = stamp.astimezone(PACIFIC).date().isoformat()
        if local_day not in grouped:
            continue
        grouped[local_day].append({"stamp": stamp, "value": item.get("v"), "flag": item.get("f")})
    return {
        day: classify_present_day(date.fromisoformat(day), samples, spans)
        for day, samples in grouped.items()
    }
