"""Synthetic fixtures for the retrospective environmental feature table.

These tests do not read captured archives, do not download, and do not fit a model.
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from chrome_ai.environment_feature_table import (
    HORIZON_DAYS,
    TABLE_VERSION,
    WINDOW_DAYS,
    EnvironmentFeatureError,
    build_feature_table,
    issue_cutoff,
    ndbc_daily_from_tidy,
    observation_window,
    pacific_calendar_date,
    summarize_eligibility,
    usgs_daily_from_rows,
    usgs_spec,
)
from chrome_ai.shadow_forecast import LOCAL_TZ

PACIFIC = ZoneInfo("America/Los_Angeles")
TARGET = date(2026, 8, 8)
SHA = "a" * 64


def _days(start: date, count: int) -> list[date]:
    return [start + timedelta(days=offset) for offset in range(count)]


def _usgs(day: date, value, *, code="00060", statistic="00003", status="valid",
          approval="Approved", time_raw=None, time_basis="usgs_daily_calendar_date",
          timezone_name="none_daily_calendar_date", series="ts-flow", unit_raw=None,
          unit_name=None, exclusion="") -> dict:
    units = {
        "00060": ("ft^3/s", "cubic_feet_per_second"),
        "00010": ("deg C", "degrees_celsius"),
        "63680": ("_FNU", "FNU"),
    }
    raw, name = units[code]
    return {
        "date": day.isoformat(),
        "station": "USGS-14246900",
        "parameter_code": code,
        "statistic_id": statistic,
        "value": value,
        "value_raw": value,
        "unit_of_measure": unit_raw or raw,
        "unit_name": unit_name or name,
        "approval_status": approval,
        "record_status": status,
        "time_basis": time_basis,
        "timezone": timezone_name,
        "time_raw": day.isoformat() if time_raw is None else time_raw,
        "time_series_id": series,
        "exclusion_reason": exclusion,
        "source_sha256": SHA,
        "source_url": "https://example.test/usgs",
        "retrieved_utc": "2026-11-15T17:46:29+00:00",
        "last_modified": "2020-01-02T00:00:00+00:00",
    }


def _series_from_usgs(rows, spec, *, captured_through, presence=None, detail="", unavailable=()):
    from chrome_ai.environment_feature_table import meta_from_daily

    daily = usgs_daily_from_rows(pd.DataFrame(rows)) if rows else pd.DataFrame()
    return meta_from_daily(
        daily,
        spec,
        captured_through=captured_through,
        presence=presence,
        reason_detail=detail,
        unavailable_dates=set(unavailable),
        evidence=[{
            "start": date(2014, 1, 1),
            "end": date(2026, 12, 31),
            "source_sha256": SHA,
            "source_url": "https://example.test/usgs",
            "retrieved_utc": "2026-11-15T17:46:29+00:00",
            "source_class": "usgs_daily",
            "file_status": "captured",
        }],
    )


def _one(rows, spec, target=TARGET, **kwargs):
    series = _series_from_usgs(rows, spec, **kwargs)
    table = build_feature_table([series], [target])
    assert len(table) == 1
    return table.iloc[0]


def _hours(day: date, hours, value, *, station="46029", sensor="WSPD", minute=10):
    rows = []
    for hour in hours:
        local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=PACIFIC)
        rows.append({
            "timestamp_utc": local.astimezone(timezone.utc),
            "station": station,
            "sensor": sensor,
            "value": value,
            "source_sha256": SHA,
            "source_url": "https://example.test/ndbc",
            "retrieved_utc": "2026-11-15T17:46:48+00:00",
            "source_class": "qc_monthly",
            "last_modified": "",
        })
    return rows


def test_horizon_matches_the_seven_day_pacific_contract():
    assert HORIZON_DAYS == 7
    assert WINDOW_DAYS == 7
    assert LOCAL_TZ.key == "America/Los_Angeles"
    target = date(2024, 8, 1)
    assert issue_cutoff(target) == date(2024, 7, 25)
    assert observation_window(target) == (date(2024, 7, 18), date(2024, 7, 24))
    leap = date(2024, 3, 7)
    assert issue_cutoff(leap) == date(2024, 2, 29)
    assert observation_window(leap) == (date(2024, 2, 22), date(2024, 2, 28))


def test_cutoff_excludes_target_day_and_issue_day():
    start, end = observation_window(TARGET)
    assert end < issue_cutoff(TARGET) < TARGET
    rows = [_usgs(day, 10) for day in _days(start, 7)]
    rows.append(_usgs(issue_cutoff(TARGET), 9999))
    rows.append(_usgs(TARGET, -9999))
    feature = _one(rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert feature.value == pytest.approx(10)
    assert feature.reason_code == "observed"
    assert feature.eligible_for_retrospective_research
    assert TARGET.isoformat() not in feature.observation_dates
    assert issue_cutoff(TARGET).isoformat() not in feature.observation_dates
    assert feature.observation_dates.split(",")[-1] == end.isoformat()
    assert feature.forecast_time_availability_verified == False
    assert feature.operational_asof_backtest == False
    assert feature.approved_for_training == False
    assert feature.publication_vintage == "unproven_historical_vintage"
    assert feature.table_version == TABLE_VERSION


def test_pacific_boundary_keeps_early_utc_on_the_previous_local_date():
    # 2027-07-26 01:00 UTC is 2027-07-25 18:00 PDT, the issue cutoff for August 1.
    stamp = datetime(2027, 7, 26, 1, 0, tzinfo=timezone.utc)
    assert pacific_calendar_date(stamp) == date(2027, 7, 25)
    target = date(2027, 8, 1)
    start, end = observation_window(target)
    assert issue_cutoff(target) == date(2027, 7, 25)
    assert end == date(2027, 7, 24)
    rows = []
    for day in _days(start, 7):
        rows.extend(_hours(day, range(24), 2))
    # Included: 06:30 UTC on July 25 is still July 24 Pacific.
    rows.append({
        "timestamp_utc": datetime(2027, 7, 25, 6, 30, tzinfo=timezone.utc),
        "station": "46029", "sensor": "WSPD", "value": 2,
        "source_sha256": SHA, "source_url": "https://example.test/ndbc",
        "retrieved_utc": "2026-11-15T00:00:00+00:00", "source_class": "qc_yearly",
        "last_modified": "",
    })
    # Excluded: 07:30 UTC is July 25 Pacific, the cutoff day, even with a huge value.
    rows.append({
        "timestamp_utc": datetime(2027, 7, 25, 7, 30, tzinfo=timezone.utc),
        "station": "46029", "sensor": "WVHT", "value": 50,
        "source_sha256": SHA, "source_url": "https://example.test/ndbc",
        "retrieved_utc": "2026-11-15T00:00:00+00:00", "source_class": "qc_yearly",
        "last_modified": "",
    })
    rows.append({
        "timestamp_utc": stamp,
        "station": "46029", "sensor": "WSPD", "value": 80,
        "source_sha256": SHA, "source_url": "https://example.test/ndbc",
        "retrieved_utc": "2026-11-15T00:00:00+00:00", "source_class": "qc_yearly",
        "last_modified": "",
    })
    from chrome_ai.environment_feature_table import meta_from_daily, ndbc_spec

    daily = ndbc_daily_from_tidy(pd.DataFrame(rows))
    wind = meta_from_daily(
        daily, ndbc_spec("46029", "WSPD"), captured_through=date(2027, 7, 25),
    )
    table = build_feature_table([wind], [target])
    feature = table.iloc[0]
    assert feature.value == pytest.approx(2)
    assert date(2027, 7, 25).isoformat() not in feature.observation_dates
    assert target.isoformat() not in feature.observation_dates
    assert feature.observation_dates.endswith("2027-07-24")


def test_dst_cutoff_uses_pacific_calendar_days():
    target = date(2026, 3, 15)
    assert issue_cutoff(target) == date(2026, 3, 8)
    start, end = observation_window(target)
    assert end == date(2026, 3, 7)
    rows = []
    for day in _days(start, 7):
        rows.extend(_hours(day, range(24), 4, minute=30))
    # The 23:30 PST sample on March 7 is 07:30 UTC on March 8, and it stays in the window.
    assert pacific_calendar_date(datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc)) == date(2026, 3, 7)
    # 10:30 UTC is March 8, 03:30 PDT, the cutoff day.
    rows.append({
        "timestamp_utc": datetime(2026, 3, 8, 10, 30, tzinfo=timezone.utc),
        "station": "46029", "sensor": "WSPD", "value": 400,
        "source_sha256": SHA, "source_url": "https://example.test/ndbc",
        "retrieved_utc": "2026-11-15T00:00:00+00:00", "source_class": "qc_yearly",
        "last_modified": "",
    })
    from chrome_ai.environment_feature_table import meta_from_daily, ndbc_spec

    daily = ndbc_daily_from_tidy(pd.DataFrame(rows))
    series = meta_from_daily(daily, ndbc_spec("46029", "WSPD"), captured_through=date(2026, 3, 8))
    feature = build_feature_table([series], [target]).iloc[0]
    assert feature.value == pytest.approx(4)
    assert "2026-03-08" not in feature.observation_dates


def test_incomplete_window_stays_null_instead_of_a_partial_mean():
    start, _end = observation_window(TARGET)
    days = _days(start, 7)
    rows = [_usgs(day, 10) for day in days if day != days[3]]
    feature = _one(rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert pd.isna(feature.value)
    assert feature.reason_code == "internal_gap"
    assert feature.complete_day_count == 6
    assert feature.eligible_for_retrospective_research == False
    assert feature.absence_interpretation == "missing_is_not_zero"
    assert feature.value != 0


def test_incomplete_pacific_day_is_excluded_from_the_window_mean():
    start, _end = observation_window(TARGET)
    days = _days(start, 7)
    rows = []
    for day in days[:-1]:
        rows.extend(_hours(day, range(24), 3))
    rows.extend(_hours(days[-1], range(5), 90))
    from chrome_ai.environment_feature_table import meta_from_daily, ndbc_spec

    daily = ndbc_daily_from_tidy(pd.DataFrame(rows))
    partial = daily.loc[daily["observation_date"].map(lambda item: item == days[-1] or str(item).startswith(days[-1].isoformat()))]
    assert set(partial.reason_code) == {"incomplete_day"}
    assert partial.value.isna().all()
    series = meta_from_daily(daily, ndbc_spec("46029", "WSPD"), captured_through=days[-1])
    feature = build_feature_table([series], [TARGET]).iloc[0]
    assert pd.isna(feature.value)
    assert feature.reason_code == "incomplete_day"
    assert feature.absence_interpretation == "missing_is_not_zero"


def test_duplicate_usgs_daily_key_raises():
    day = date(2026, 7, 20)
    rows = [_usgs(day, 1), _usgs(day, 2)]
    with pytest.raises(EnvironmentFeatureError, match="duplicate_daily_key"):
        usgs_daily_from_rows(pd.DataFrame(rows))


def test_duplicate_ndbc_timestamp_raises():
    stamp = datetime(2026, 7, 20, 18, tzinfo=timezone.utc)
    frame = pd.DataFrame([
        {"timestamp_utc": stamp, "station": "46029", "sensor": "WSPD", "value": 1,
         "source_sha256": SHA, "source_url": "", "retrieved_utc": "", "source_class": "qc_monthly", "last_modified": ""},
        {"timestamp_utc": stamp, "station": "46029", "sensor": "WSPD", "value": 2,
         "source_sha256": SHA, "source_url": "", "retrieved_utc": "", "source_class": "realtime2", "last_modified": ""},
    ])
    with pytest.raises(EnvironmentFeatureError, match="duplicate_observation_timestamp"):
        ndbc_daily_from_tidy(frame)


def test_sentinel_values_stay_null_and_a_measured_zero_stays_zero():
    start, _end = observation_window(TARGET)
    days = _days(start, 7)
    sentinel_rows = [_usgs(day, 5) for day in days]
    sentinel_rows[0] = _usgs(days[0], "-999999", status="valid")
    sentinel_rows[1] = _usgs(days[1], "Eqp", status="rejected", exclusion="sentinel_or_remark_not_a_measurement")
    feature = _one(sentinel_rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert pd.isna(feature.value)
    assert feature.reason_code == "sentinel_not_a_measurement"
    assert feature.absence_interpretation == "missing_is_not_zero"
    zero_rows = [_usgs(day, 0) for day in days]
    zero = _one(zero_rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert zero.value == pytest.approx(0)
    assert zero.reason_code == "observed"
    ndbc_rows = _hours(days[0], range(24), 99.0)
    daily = ndbc_daily_from_tidy(pd.DataFrame(ndbc_rows))
    assert daily.iloc[0].reason_code == "sentinel_not_a_measurement"
    assert pd.isna(daily.iloc[0].value)


def test_turbidity_statistics_and_stations_stay_separate():
    start, _end = observation_window(TARGET)
    days = _days(start, 7)
    rows = []
    for index, day in enumerate(days):
        rows.append(_usgs(day, 10 + index, code="63680", statistic="00001", series="turb-max"))
        rows.append(_usgs(day, 1, code="63680", statistic="00002", series="turb-min"))
        rows.append(_usgs(day, 4, code="63680", statistic="00008", series="turb-med"))
    specs = [
        _series_from_usgs(rows, usgs_spec("63680", "00001"), captured_through=date(2026, 11, 14)),
        _series_from_usgs(rows, usgs_spec("63680", "00002"), captured_through=date(2026, 11, 14)),
        _series_from_usgs(rows, usgs_spec("63680", "00008"), captured_through=date(2026, 11, 14)),
        _series_from_usgs(
            [], usgs_spec("63680", "00003"), captured_through=date(2026, 11, 14),
            presence="absent_series", detail="series_not_published",
        ),
    ]
    table = build_feature_table(specs, [TARGET])
    by_statistic = {row.statistic_id: row for row in table.itertuples()}
    assert by_statistic["00001"].value == pytest.approx(sum(range(10, 17)) / 7)
    assert by_statistic["00001"].statistic_name == "daily_maximum"
    assert by_statistic["00001"].sensor_generation == "turb-max"
    assert by_statistic["00002"].value == pytest.approx(1)
    assert by_statistic["00002"].statistic_name == "daily_minimum"
    assert by_statistic["00008"].value == pytest.approx(4)
    assert by_statistic["00008"].statistic_name == "daily_median"
    assert pd.isna(by_statistic["00003"].value)
    assert by_statistic["00003"].reason_code == "absent_series"
    assert by_statistic["00003"].reason_detail == "series_not_published"
    assert by_statistic["00001"].units == "FNU"
    wind_rows = []
    for day in days:
        wind_rows.extend(_hours(day, range(24), 6, station="46029"))
        wind_rows.extend(_hours(day, range(24), None, station="46243"))
    from chrome_ai.environment_feature_table import meta_from_daily, ndbc_spec

    daily = ndbc_daily_from_tidy(pd.DataFrame(wind_rows))
    marine = [
        meta_from_daily(daily, ndbc_spec("46029", "WSPD"), captured_through=days[-1]),
        meta_from_daily(
            daily, ndbc_spec("46243", "WSPD"), captured_through=days[-1],
            presence="absent_series", reason_detail="source_does_not_observe",
        ),
    ]
    marine_table = build_feature_table(marine, [TARGET])
    bar = marine_table.loc[marine_table.station.eq("46029")].iloc[0]
    spit = marine_table.loc[marine_table.station.eq("46243")].iloc[0]
    assert bar.value == pytest.approx(6)
    assert pd.isna(spit.value)
    assert spit.reason_code == "absent_series"
    assert spit.reason_detail == "source_does_not_observe"


def test_instantaneous_usgs_timestamp_is_not_merged():
    row = _usgs(date(2026, 7, 20), 12, time_raw="2026-07-20T18:00:00Z", time_basis="instantaneous", timezone_name="UTC")
    with pytest.raises(EnvironmentFeatureError, match="instantaneous_not_merged"):
        usgs_daily_from_rows(pd.DataFrame([row]))


def test_provisional_values_remain_distinct_from_approved_observations():
    start, _end = observation_window(TARGET)
    rows = [
        _usgs(day, 8, status="provisional", approval="Provisional")
        for day in _days(start, 7)
    ]
    feature = _one(rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert feature.value == pytest.approx(8)
    assert feature.reason_code == "provisional_value"
    assert feature.quality_flag == "provisional"
    assert feature.eligible_for_retrospective_research == True
    assert feature.eligible_as_approved_observations == False
    assert feature.absence_interpretation == "provisional_value_kept"
    assert feature.approved_for_modeling == False


def test_unavailable_file_internal_gap_and_beyond_capture_are_distinct():
    start, end = observation_window(TARGET)
    days = _days(start, 7)
    rows = [_usgs(day, 3) for day in days if day != days[2]]
    unavailable = _one(
        rows, usgs_spec("00060", "00003"), captured_through=end, unavailable={days[2]},
    )
    # The missing day has no row, so the series metadata marks it unavailable.
    gap_rows = [_usgs(day, 3) for day in days if day != days[2]]
    gap = _one(gap_rows, usgs_spec("00060", "00003"), captured_through=end)
    later = _one(
        [_usgs(day, 3) for day in days],
        usgs_spec("00060", "00003"),
        target=date(2026, 11, 30),
        captured_through=date(2026, 11, 14),
    )
    assert unavailable.reason_code == "unavailable_file"
    assert unavailable.absence_interpretation == "http_404_is_not_proof_observations_never_existed"
    assert pd.isna(unavailable.value)
    assert gap.reason_code == "internal_gap"
    assert later.reason_code == "beyond_capture"
    assert {unavailable.reason_code, gap.reason_code, later.reason_code} == {
        "unavailable_file", "internal_gap", "beyond_capture",
    }


def test_retrieval_time_does_not_verify_historical_publication():
    start, _end = observation_window(TARGET)
    rows = [_usgs(day, 11) for day in _days(start, 7)]
    feature = _one(rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    assert feature.retrieved_utc_max == "2026-11-15T17:46:29+00:00"
    assert feature.last_modified_max.startswith("2020-01-02")
    assert feature.forecast_time_availability_verified == False
    assert feature.publication_vintage == "unproven_historical_vintage"
    assert feature.operational_asof_backtest == False
    assert feature.source_sha256 == SHA


def test_odfw_encounter_columns_are_refused_and_wdfw_labels_do_not_change_the_value():
    start, _end = observation_window(TARGET)
    rows = [_usgs(day, 12) for day in _days(start, 7)]
    series = _series_from_usgs(rows, usgs_spec("00060", "00003"), captured_through=date(2026, 11, 14))
    leaked = pd.DataFrame([{
        "target_date": TARGET.isoformat(),
        "wdfw_chinook_retained_cpue": 0.2,
        "chinook_encounter_cpue": 0.9,
        "wdfw_august_reason": "observed_retained_cpue",
        "wdfw_label_in_research_rows": True,
    }])
    with pytest.raises(EnvironmentFeatureError, match="odfw_encounter_cpue_must_stay_separate"):
        build_feature_table([series], [TARGET], leaked)
    labels = pd.DataFrame([{
        "target_date": TARGET.isoformat(),
        "wdfw_chinook_retained_cpue": 0.0,
        "wdfw_august_reason": "observed_retained_cpue",
        "wdfw_label_in_research_rows": True,
    }])
    feature = build_feature_table([series], [TARGET], labels).iloc[0]
    assert feature.value == pytest.approx(12)
    assert feature.wdfw_chinook_retained_cpue == pytest.approx(0)
    assert feature.wdfw_label_in_research_rows == True
    summary = summarize_eligibility(build_feature_table([series], [TARGET], labels))
    assert summary["odfw_encounter_cpue_excluded"] is True
    assert summary["wdfw_retained_cpue_column"] == "wdfw_chinook_retained_cpue"
    assert summary["approved_for_training"] is False
    audited = summary["by_feature"][0]["audited_wdfw_chinook_research_dates"]
    assert audited["dates"] == 1
    assert audited["eligible_for_retrospective_research"] == 1


def test_mixed_sensor_generation_does_not_average():
    start, _end = observation_window(TARGET)
    days = _days(start, 7)
    rows = [
        _usgs(day, 5, code="63680", statistic="00001", series="gen-a" if day < days[3] else "gen-b")
        for day in days
    ]
    feature = _one(rows, usgs_spec("63680", "00001"), captured_through=date(2026, 11, 14))
    assert pd.isna(feature.value)
    assert feature.reason_code == "mixed_sensor_generation"
    assert feature.eligible_for_retrospective_research == False


def test_committed_feature_audit_is_retrospective_and_has_no_cutoff_leakage():
    """Lock the captured-file audit. This does not rebuild it."""
    root = Path(__file__).resolve().parents[1] / "research_results"
    report = json.loads((root / "environment_feature_eligibility.json").read_text())
    table_path = root / "environment_feature_table.csv"
    assert hashlib.sha256(table_path.read_bytes()).hexdigest() == report["table_sha256"]
    assert report["table_sha256"] == "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
    assert report["operational_asof_backtest"] is False
    assert report["forecast_time_availability_verified"] is False
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert report["publication_vintage"] == "unproven_historical_vintage"
    assert report["http_404_is_not_proof_observations_never_existed"] is True
    assert report["odfw_encounter_cpue_excluded"] is True
    assert report["wdfw_retained_cpue_column"] == "wdfw_chinook_retained_cpue"
    assert report["target_rows"] == 13 * 31
    assert report["feature_rows"] == 13 * 31 * 12
    assert report["wdfw_research_label_rows"] == 328
    assert report["frozen"]["frozen_ridge_unchanged"] is True
    assert report["frozen"]["frozen_ridge_sha256"] == (
        "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
    )
    assert report["frozen"]["protected_files_unchanged"] is True
    assert report["downloads"] == "none"
    frame = pd.read_csv(table_path)
    assert "chinook_encounter_cpue" not in frame.columns
    assert "odfw" not in ",".join(frame.columns)
    assert len(frame) == 4836
    leakage = 0
    for row in frame.itertuples(index=False):
        cutoff = date.fromisoformat(row.issue_cutoff_date)
        target = date.fromisoformat(row.target_date)
        if date.fromisoformat(row.window_end) >= cutoff or cutoff != target - timedelta(days=7):
            leakage += 1
        if isinstance(row.observation_dates, str) and row.observation_dates:
            used = [date.fromisoformat(item) for item in row.observation_dates.split(",")]
            if len(used) != 7 or any(day >= cutoff or day == target for day in used):
                leakage += 1
    assert leakage == 0
    by_id = {item["feature_id"]: item for item in report["by_feature"]}
    assert by_id["usgs:USGS-14246900:00010:00003:complete_7d_mean"]["reason_counts"] == {"absent_series": 403}
    assert by_id["usgs:USGS-14246900:63680:00003:complete_7d_mean"]["reason_counts"] == {"absent_series": 403}
    assert by_id["ndbc:46243:WSPD:pacific_day_mean:complete_7d_mean"]["reason_counts"] == {"absent_series": 403}
    flow = by_id["usgs:USGS-14246900:00060:00003:complete_7d_mean"]
    assert flow["eligible_for_retrospective_research"] == 396
    assert flow["eligible_as_approved_observations"] == 372
    assert flow["reason_counts"]["provisional_value"] == 24
    assert flow["reason_counts"]["internal_gap"] == 7
    maximum = by_id["usgs:USGS-14246900:63680:00001:complete_7d_mean"]
    median = by_id["usgs:USGS-14246900:63680:00008:complete_7d_mean"]
    assert maximum["eligible_for_retrospective_research"] == 306
    assert median["eligible_for_retrospective_research"] == 299
    assert maximum["eligible_as_approved_observations"] == 213
    assert median["eligible_as_approved_observations"] == 206
    day = frame.loc[frame["target_date"].eq("2019-08-15")]
    values = {
        row.feature_id: row.value
        for row in day.itertuples(index=False)
        if row.parameter_code == "63680"
    }
    assert values["usgs:USGS-14246900:63680:00001:complete_7d_mean"] == pytest.approx(3.814285714285714)
    assert values["usgs:USGS-14246900:63680:00002:complete_7d_mean"] == pytest.approx(1.8571428571428572)
    assert values["usgs:USGS-14246900:63680:00008:complete_7d_mean"] == pytest.approx(2.8857142857142857)
    assert pd.isna(values["usgs:USGS-14246900:63680:00003:complete_7d_mean"])
    gaps = frame.loc[
        frame["feature_id"].eq("usgs:USGS-14246900:00060:00003:complete_7d_mean")
        & frame["reason_code"].eq("internal_gap"),
        "target_date",
    ].tolist()
    assert gaps == [f"2026-08-{day:02d}" for day in range(8, 15)]
    quarantined = frame.loc[frame["target_date"].eq("2025-08-27"), "wdfw_chinook_retained_cpue"]
    assert quarantined.isna().all()
    assert frame.loc[frame["target_date"].eq("2025-08-27"), "wdfw_label_in_research_rows"].eq(False).all()
