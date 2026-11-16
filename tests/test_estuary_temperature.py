"""Synthetic fixtures for Astoria estuary water temperature.

These tests do not download, do not read the frozen model, and do not fit anything.
The captured-file audit is a separate command and a separate lock test.
"""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from chrome_ai.environment_feature_table import issue_cutoff, observation_window
from chrome_ai.estuary_temperature import (
    CAPTURE_THROUGH,
    DAILY_COLUMNS,
    FEATURE_ID,
    REPLACEMENT_GENERATION,
    USGS_RIVER_TEMPERATURE_FEATURE,
    EstuaryTemperatureError,
    api_no_data_message,
    celsius_from_source,
    complete_daily_calendar,
    daily_from_samples,
    data_url,
    features_from_daily,
    pacific_calendar_date,
    parse_qc_flags,
    request_spans,
    samples_from_payload,
    select_lower_columbia_station,
    sensor_generation,
)

PACIFIC = ZoneInfo("America/Los_Angeles")
PROVENANCE = {
    "source_sha256": "a" * 64,
    "source_url": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
    "retrieved_utc": "2026-11-15T19:00:00+00:00",
}


def _local_hour(day: date, hour: int, value="10.0", flag="0,0,0"):
    local = datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC)
    utc = local.astimezone(timezone.utc)
    return {"t": utc.strftime("%Y-%m-%d %H:%M"), "v": value, "f": flag}


def _complete_day(day: date, value="10.0", hours=range(18)):
    return [_local_hour(day, hour, value) for hour in hours]


def _payload(rows, station="9439040", name="Astoria"):
    return {"metadata": {"id": station, "name": name, "lat": "46.2073", "lon": "-123.7683"}, "data": rows}


def _labels(day: date, cpue=1.5):
    return pd.DataFrame([{
        "target_date": day.isoformat(),
        "wdfw_chinook_retained_cpue": cpue,
        "wdfw_august_reason": "observed_retained_cpue",
        "wdfw_label_in_research_rows": cpue is not None,
    }])


def test_window_matches_the_seven_day_contract_and_stops_at_the_capture_clock():
    assert observation_window(date(2024, 8, 1)) == (date(2024, 7, 18), date(2024, 7, 24))
    assert issue_cutoff(date(2024, 3, 7)) == date(2024, 2, 29)
    spans = request_spans()
    assert spans[0] == (date(2014, 1, 1), date(2014, 6, 30))
    assert spans[-1] == (date(2026, 7, 1), CAPTURE_THROUGH)
    assert all(later[0] == earlier[1] + timedelta(days=1) for earlier, later in zip(spans, spans[1:]))
    assert all(end.year < 2027 for _start, end in spans)
    with pytest.raises(EstuaryTemperatureError):
        request_spans(date(2026, 11, 16))


def test_pacific_boundaries_and_dst_keep_the_local_date():
    assert pacific_calendar_date("2015-08-01T06:59:00Z") == date(2015, 7, 31)
    assert pacific_calendar_date("2015-08-01T07:00:00Z") == date(2015, 8, 1)
    assert pacific_calendar_date("2026-03-08T07:30:00Z") == date(2026, 3, 7)
    assert pacific_calendar_date("2026-03-08T10:30:00Z") == date(2026, 3, 8)
    samples = samples_from_payload(
        _payload([{"t": "2015-08-01 06:00", "v": "12.0", "f": "0,0,0"}]),
        requested_units="metric",
        provenance=PROVENANCE,
    )
    assert samples[0]["pacific_date"] == date(2015, 7, 31)


def test_unit_conversion_qc_flags_sentinel_and_measured_zero():
    converted, units = celsius_from_source("59.9", "english")
    assert units == "degrees_celsius"
    assert converted == pytest.approx(15.5)
    kept, _units = celsius_from_source("15.5", "metric")
    assert kept == pytest.approx(15.5)
    zero, _units = celsius_from_source("0", "metric")
    assert zero == 0
    assert celsius_from_source("-9999", "metric")[0] is None
    assert parse_qc_flags("0,0,0") == ""
    assert parse_qc_flags("1,0,0") == "qc_excluded"
    assert parse_qc_flags("0,1,0") == "qc_excluded"
    assert parse_qc_flags("0,0,1") == "qc_excluded"
    assert parse_qc_flags("") == "qc_flag_missing"
    assert parse_qc_flags("0,0,0,0") == "qc_flag_unrecognized"
    day = date(2016, 8, 1)
    rows = _complete_day(day, "0", hours=range(19))
    rows[0] = _local_hour(day, 0, "-9999")
    daily = daily_from_samples(samples_from_payload(_payload(rows), requested_units="metric", provenance=PROVENANCE))
    assert daily.iloc[0]["reason_code"] == "observed"
    assert daily.iloc[0]["value"] == pytest.approx(0)
    assert daily.iloc[0]["quality_flag"] == "publication_unproven"
    excluded = daily_from_samples(samples_from_payload(
        _payload([_local_hour(day, hour, "11", "1,0,0") for hour in range(18)]),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert excluded.iloc[0]["reason_code"] == "qc_excluded"
    assert excluded.iloc[0]["quality_flag"] == "not_applicable"
    assert pd.isna(excluded.iloc[0]["value"])


def test_incomplete_day_duplicate_timestamp_and_foreign_station_are_refused():
    day = date(2016, 8, 2)
    short = daily_from_samples(samples_from_payload(
        _payload(_complete_day(day, hours=range(5))),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert short.iloc[0]["reason_code"] == "incomplete_day"
    assert pd.isna(short.iloc[0]["value"])
    duplicated = _complete_day(day) + [_local_hour(day, 0, "10.0")]
    with pytest.raises(EstuaryTemperatureError, match="duplicate_observation_timestamp"):
        daily_from_samples(samples_from_payload(_payload(duplicated), requested_units="metric", provenance=PROVENANCE))
    with pytest.raises(EstuaryTemperatureError, match="refusing_to_splice_another_station"):
        samples_from_payload(_payload(_complete_day(day), station="9440422", name="Longview"), requested_units="metric", provenance=PROVENANCE)


def test_documented_drift_and_2017_manual_flags_stay_null():
    drift = daily_from_samples(samples_from_payload(
        _payload(_complete_day(date(2014, 5, 14), "99")),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert drift.iloc[0]["reason_code"] == "documented_sensor_drift"
    assert pd.isna(drift.iloc[0]["value"])
    assert drift.iloc[0]["sensor_generation"] != REPLACEMENT_GENERATION
    replacement = daily_from_samples(samples_from_payload(
        _payload(_complete_day(date(2014, 5, 15), "14.8")),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert replacement.iloc[0]["reason_code"] == "observed"
    assert replacement.iloc[0]["value"] == pytest.approx(14.8)
    assert replacement.iloc[0]["sensor_generation"] == REPLACEMENT_GENERATION
    later = daily_from_samples(samples_from_payload(
        _payload(_complete_day(date(2017, 1, 10), "8")),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert later.iloc[0]["reason_code"] == "documented_manual_qc_rejection"
    assert pd.isna(later.iloc[0]["value"])


def test_cutoff_leakage_incomplete_window_and_sensor_change():
    target = date(2026, 8, 8)
    start, end = observation_window(target)
    rows = []
    for offset in range((end - start).days + 1):
        rows.extend(_complete_day(start + timedelta(days=offset), "10"))
    rows.extend(_complete_day(issue_cutoff(target), "9999"))
    rows.extend(_complete_day(target, "-9999"))
    daily = daily_from_samples(samples_from_payload(_payload(rows), requested_units="metric", provenance=PROVENANCE))
    feature = features_from_daily(daily, [target], _labels(target, 0)).iloc[0]
    assert feature["value"] == pytest.approx(10)
    assert feature["window_end"] < feature["issue_cutoff_date"]
    assert str(target) not in feature["observation_dates"]
    assert str(issue_cutoff(target)) not in feature["observation_dates"]
    assert feature["wdfw_chinook_retained_cpue"] == 0
    assert feature["eligible_as_approved_observations"] == False
    assert feature["approved_for_training"] == False
    assert feature["forecast_time_availability_verified"] == False
    assert feature["feature_id"] == FEATURE_ID
    assert feature["feature_id"] != USGS_RIVER_TEMPERATURE_FEATURE
    missing = daily.loc[daily["observation_date"] != (start + timedelta(days=3)).isoformat()]
    gap = features_from_daily(missing, [target]).iloc[0]
    assert gap["reason_code"] == "internal_gap"
    assert pd.isna(gap["value"])
    changed = daily.copy()
    changed.loc[changed["observation_date"] == start.isoformat(), "sensor_generation"] = "E1-other"
    mixed = features_from_daily(changed, [target]).iloc[0]
    assert mixed["reason_code"] == "mixed_sensor_generation"
    assert pd.isna(mixed["value"])


def test_dissemination_disablement_does_not_fill_october_2026():
    day = date(2026, 10, 9)
    daily = daily_from_samples(samples_from_payload(
        _payload(_complete_day(day, "18")),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    # Stored hours on 2026-10-09 are after both readings of the unzoned wall
    # time, so the conservative policy nulls them. An empty calendar is different:
    # no sample was rejected, and the unzoned notice does not prove the cause.
    assert daily.iloc[0]["reason_code"] == "dissemination_disabled"
    assert pd.isna(daily.iloc[0]["value"])
    target = date(2026, 10, 17)
    feature = features_from_daily(pd.DataFrame(columns=daily.columns), [target]).iloc[0]
    assert feature["reason_code"] == "internal_gap"
    assert pd.isna(feature["value"])


def test_station_selection_uses_geography_and_does_not_splice_longview():
    stations = [
        {"id": "9439040", "name": "Astoria", "lat": 46.207306, "lng": -123.7683, "state": "OR", "affiliations": "NWLON", "portscode": "cr"},
        {"id": "9440422", "name": "Longview", "lat": 46.1061, "lng": -122.9542, "state": "WA", "affiliations": "PORTS", "portscode": "cr"},
        {"id": "46029", "name": "Columbia River Bar", "lat": 46.14, "lng": -124.51, "state": "OR"},
        {"id": "9447130", "name": "Seattle", "lat": 47.6, "lng": -122.3, "state": "WA"},
    ]
    chosen = select_lower_columbia_station(stations)
    assert chosen["selected_station"]["station"] == "9439040"
    assert chosen["compared_not_selected"][0]["station"] == "9440422"
    assert chosen["observations_downloaded_for"] == ["9439040"]
    assert chosen["longview_observations_downloaded"] is False
    assert chosen["stations_spliced"] is False
    assert chosen["other_stations_inside_box"] == []
    without = select_lower_columbia_station(stations[1:])
    assert without["selected_station"] is None
    assert without["observations_downloaded_for"] == []
    with pytest.raises(EstuaryTemperatureError, match="odfw_encounter_cpue_must_stay_separate"):
        features_from_daily(
            daily_from_samples(samples_from_payload(_payload(_complete_day(date(2016, 7, 18))), requested_units="metric", provenance=PROVENANCE)),
            [date(2016, 8, 1)],
            pd.DataFrame([{"target_date": "2016-08-01", "chinook_encounter_cpue": 1, "wdfw_chinook_retained_cpue": 1}]),
        )


def test_sensor_generation_changes_on_the_documented_replacement_date():
    assert sensor_generation(date(2014, 5, 14)) != sensor_generation(date(2014, 5, 15))
    assert sensor_generation(date(2014, 5, 15)) == REPLACEMENT_GENERATION


def test_api_no_data_message_stays_null_and_does_not_erase_stored_samples():
    assert api_no_data_message({"metadata": {}, "data": []}) is None
    message = api_no_data_message({
        "error": {"message": "No data was found. This product may not be offered at this station at the requested time."},
    })
    assert "No data was found" in message
    with pytest.raises(EstuaryTemperatureError, match="unrecognized_api_error"):
        api_no_data_message({"error": {"message": "Date range exceeds maximum"}})
    spans = [
        _span(date(2024, 1, 1), date(2024, 6, 30)),
        _span(date(2024, 7, 1), date(2024, 12, 31)),
    ]
    daily = complete_daily_calendar(pd.DataFrame(columns=list(DAILY_COLUMNS)), spans)
    gap = daily.loc[daily["observation_date"].eq("2024-08-01")].iloc[0]
    assert gap["reason_code"] == "api_reported_no_data"
    assert pd.isna(gap["value"])
    assert gap["value"] != 0
    boundary = daily.loc[daily["observation_date"].eq("2023-12-31")].iloc[0]
    assert boundary["reason_code"] == "internal_gap"
    feature = features_from_daily(daily, [date(2024, 8, 15)]).iloc[0]
    assert feature["reason_code"] == "api_reported_no_data"
    assert pd.isna(feature["value"])
    assert feature["eligible_for_retrospective_research"] == False
    assert feature["eligible_as_approved_observations"] == False
    stored = daily_from_samples(samples_from_payload(
        _payload(_complete_day(date(2024, 8, 2), "12.5")),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    kept = complete_daily_calendar(stored, spans)
    kept_row = kept.loc[kept["observation_date"].eq("2024-08-02")].iloc[0]
    assert kept_row["reason_code"] == "observed"
    assert kept_row["value"] == pytest.approx(12.5)
    assert "interval=6" in data_url(date(2024, 8, 1), date(2024, 8, 7), interval="6")
    with pytest.raises(EstuaryTemperatureError, match="unsupported_interval"):
        data_url(date(2024, 8, 1), date(2024, 8, 7), interval="6m")


def test_disable_day_with_short_accepted_hours_stays_null():
    # The previous assertion expected dissemination_disabled. Those 16 hours
    # end at 15:00 PDT, before both readings of the unzoned 23:00 message, so
    # the null comes from the coverage rule.
    day = date(2026, 10, 8)
    daily = daily_from_samples(samples_from_payload(
        _payload(_complete_day(day, "17.0", hours=range(16))),
        requested_units="metric",
        provenance=PROVENANCE,
    ))
    assert daily.iloc[0]["reason_code"] == "incomplete_day"
    assert pd.isna(daily.iloc[0]["value"])
    assert int(daily.iloc[0]["distinct_local_hours"]) == 16


def test_committed_estuary_audit_is_retrospective_and_has_no_cutoff_leakage():
    """Lock the captured Astoria audit. This does not rebuild it or download."""
    root = Path(__file__).resolve().parents[1] / "research_results"
    report = json.loads((root / "estuary_temperature_eligibility.json").read_text())
    table_path = root / "estuary_temperature_feature_table.csv"
    daily_path = root / "estuary_temperature_daily.csv"
    preserved_path = root / "environment_feature_table.csv"
    assert hashlib.sha256(table_path.read_bytes()).hexdigest() == report["table_sha256"]
    assert report["table_sha256"] == "2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285"
    assert hashlib.sha256(daily_path.read_bytes()).hexdigest() == report["daily_sha256"]
    assert report["daily_sha256"] == "010e2b88791c10cc1e754fa48087ebd5f954f20d381c10385d5cb5b810d5058e"
    assert hashlib.sha256((root / "estuary_temperature_schema.json").read_bytes()).hexdigest() == (
        "bf6169914fb253e294637479e4403d5d61f9830b2e2cdf85cd1ba8ed632adf8f"
    )
    assert hashlib.sha256((root / "estuary_temperature_source_selection.json").read_bytes()).hexdigest() == (
        "79c5bc3c7652fe8763c695285935ffd41f1f9c0acaf5dcec890a8efde2a8816e"
    )
    assert hashlib.sha256((root / "estuary_temperature_eligibility.json").read_bytes()).hexdigest() == (
        "42528ef003b8052c50d822eeafcbcb069b8e046ba253d29c03645d682e7cbb51"
    )
    assert hashlib.sha256(preserved_path.read_bytes()).hexdigest() == (
        "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
    )
    assert report["preserved_environment_feature_table_sha256"] == (
        "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
    )
    assert report["operational_asof_backtest"] is False
    assert report["forecast_time_availability_verified"] is False
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert report["publication_vintage"] == "unproven_historical_vintage"
    assert report["catch_correlation_used"] is False
    assert report["stations_spliced"] is False
    assert report["usgs_series_overwritten"] is False
    assert report["usgs_daily_mean_river_temperature_eligible"] == 0
    assert report["target_rows"] == 403
    assert report["feature_rows"] == 403
    assert report["wdfw_research_label_rows"] == 328
    assert report["frozen"]["frozen_ridge_unchanged"] is True
    assert report["frozen"]["frozen_ridge_sha256"] == (
        "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
    )
    assert report["coverage_improvement"]["estuary_eligible_august_dates"] == 310
    assert report["coverage_improvement"]["estuary_eligible_research_labels"] == 245
    assert report["coverage_improvement"]["eligible_as_approved_observations"] == 0
    assert report["coverage_improvement"]["longview_observations_downloaded"] is False
    assert "-m chrome_ai.estuary_temperature" in report["reproduction_command"]
    years = {row["year"]: row for row in report["coverage_by_year"]}
    assert list(years) == list(range(2014, 2027))
    for year in range(2014, 2024):
        assert years[year]["eligible_august_dates"] == 31
        assert years[year]["eligible_research_labels"] == years[year]["research_labels"]
        assert years[year]["august_reason_counts"] == {"observed": 31}
    assert years[2024]["eligible_august_dates"] == 0
    assert years[2024]["research_labels"] == 24
    assert years[2024]["august_reason_counts"] == {"api_reported_no_data": 31}
    assert years[2025]["eligible_august_dates"] == 0
    assert years[2025]["research_labels"] == 28
    assert years[2025]["august_reason_counts"] == {"api_reported_no_data": 31}
    assert years[2026]["eligible_august_dates"] == 0
    assert years[2026]["research_labels"] == 31
    assert years[2026]["august_reason_counts"] == {"qc_excluded": 31}
    assert [(item["start"], item["end"]) for item in report["capture_notes"]["no_data_spans"]] == [
        ("2024-01-01", "2024-06-30"),
        ("2024-07-01", "2024-12-31"),
        ("2025-01-01", "2025-06-30"),
        ("2025-07-01", "2025-12-31"),
        ("2026-01-01", "2026-06-30"),
    ]
    probes = {item["purpose"]: item for item in report["capture_notes"]["probes"]}
    short = probes["short_request_inside_the_stored_half_year"]
    assert short["overlaps_stored_hourly_samples"] is True
    assert short["used_as_feature_values"] is False
    assert short["row_count"] == 0
    assert "No data was found" in short["api_message"]
    six_minute = probes["six_minute_august_2024_week_not_a_feature"]
    assert six_minute["interval"] == "6"
    assert six_minute["row_count"] == 0
    assert six_minute["used_as_feature_values"] is False
    assert report["capture_notes"]["qc_daily_means_used_as_feature_values"] is False
    assert report["capture_notes"]["six_minute_observations_used_as_feature_values"] is False
    frame = pd.read_csv(table_path)
    assert len(frame) == 403
    assert set(frame["station"].astype(str)) == {"9439040"}
    assert set(frame["feature_id"]) == {FEATURE_ID}
    assert "9440422" not in frame.to_csv()
    assert USGS_RIVER_TEMPERATURE_FEATURE not in set(frame["feature_id"])
    assert "chinook_encounter_cpue" not in frame.columns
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
            if "2014-05-14" in row.observation_dates or "2026-09-04" in row.observation_dates:
                leakage += 1
    assert leakage == 0
    eligible = frame.loc[frame["eligible_for_retrospective_research"].astype(bool)]
    assert len(eligible) == 310
    assert eligible["eligible_as_approved_observations"].eq(False).all()
    assert eligible["quality_flag"].eq("publication_unproven").all()
    assert eligible["sensor_generation"].eq(REPLACEMENT_GENERATION).all()
    assert eligible["value"].min() == pytest.approx(19.84404761904762)
    assert eligible["value"].max() == pytest.approx(22.89404761904762)
    assert frame.loc[frame["target_date"].eq("2014-08-01"), "value"].iloc[0] == pytest.approx(20.624404761904763)
    assert frame.loc[frame["target_date"].eq("2019-08-15"), "value"].iloc[0] == pytest.approx(21.628778467908905)
    assert frame.loc[frame["target_date"].eq("2024-08-01"), "reason_code"].iloc[0] == "api_reported_no_data"
    assert frame.loc[frame["target_date"].eq("2026-08-01"), "reason_code"].iloc[0] == "qc_excluded"
    daily = pd.read_csv(daily_path)
    drift = daily.loc[daily["observation_date"].eq("2014-05-14")].iloc[0]
    assert drift["reason_code"] == "documented_sensor_drift"
    assert drift["quality_flag"] == "not_applicable"
    assert pd.isna(drift["value"])
    replacement = daily.loc[daily["observation_date"].eq("2014-05-15")].iloc[0]
    assert replacement["reason_code"] == "observed"
    assert replacement["sensor_generation"] == REPLACEMENT_GENERATION
    assert replacement["quality_flag"] == "publication_unproven"
    assert replacement["value"] == pytest.approx(14.775)
    september = daily.loc[daily["observation_date"].eq("2026-09-04")].iloc[0]
    assert september["reason_code"] == "observed"
    assert september["quality_flag"] == "publication_unproven"
    # Predecessor 2026-10-08 is still labeled dissemination_disabled in the
    # hash-locked baseline. That label is the defect. The repaired row is
    # incomplete, and the value in both files stays null.
    predecessor_october = daily.loc[daily["observation_date"].eq("2026-10-08")].iloc[0]
    assert pd.isna(predecessor_october["value"])
    revised = pd.read_csv(root / "estuary_temperature_quality_revision" / "2" / "estuary_temperature_daily.csv")
    repaired = revised.loc[revised["observation_date"].eq("2026-10-08")].iloc[0]
    assert repaired["reason_code"] == "incomplete_day"
    assert pd.isna(repaired["value"])
    assert int(repaired["distinct_local_hours"]) == 16


def test_quality_revision_repairs_reasons_without_changing_august_features():
    """The predecessor tables stay byte-for-byte. August equality is recomputed."""
    root = Path(__file__).resolve().parents[1] / "research_results"
    revision = root / "estuary_temperature_quality_revision" / "2"
    manifest = json.loads((revision / "before_after.json").read_text())
    assert manifest["august_feature_values_unchanged"] is True
    assert manifest["august_feature_eligibility_unchanged"] is True
    assert manifest["august_feature_reasons_unchanged"] is True
    assert manifest["corrected_table_version"] == "estuary-temperature-feature-table/1"
    before = pd.read_csv(root / "estuary_temperature_feature_table.csv")
    after = pd.read_csv(revision / "estuary_temperature_feature_table.csv")
    assert list(before["target_date"]) == list(after["target_date"])
    value_changes = []
    reason_changes = []
    eligibility_changes = []
    for old, new in zip(before.itertuples(index=False), after.itertuples(index=False)):
        old_text = "" if pd.isna(old.value) else str(old.value)
        new_text = "" if pd.isna(new.value) else str(new.value)
        if old_text != new_text and not (
            old_text and new_text and abs(float(old_text) - float(new_text)) <= 1e-9
        ):
            value_changes.append(old.target_date)
        if old.reason_code != new.reason_code:
            reason_changes.append(old.target_date)
        old_eligible = str(old.eligible_for_retrospective_research).strip().lower() == "true"
        new_eligible = str(new.eligible_for_retrospective_research).strip().lower() == "true"
        if old_eligible != new_eligible:
            eligibility_changes.append(old.target_date)
    assert value_changes == []
    assert reason_changes == []
    assert eligibility_changes == []
    def _eligible_count(frame: pd.DataFrame) -> int:
        return int(frame["eligible_for_retrospective_research"].map(
            lambda value: str(value).strip().lower() == "true"
        ).sum())
    assert _eligible_count(before) == 310
    assert _eligible_count(after) == 310
    revised_daily = pd.read_csv(revision / "estuary_temperature_daily.csv")
    june = revised_daily.loc[revised_daily["observation_date"].eq("2026-06-30")].iloc[0]
    assert june["reason_code"] == "qc_excluded_partial_day_inside_api_no_data_response"
    assert "api_reported_no_data" in june["reason_detail"]
    assert "qc_excluded" in june["reason_detail"]
    assert pd.isna(june["value"])
    october = revised_daily.loc[revised_daily["observation_date"].eq("2026-10-08")].iloc[0]
    assert october["reason_code"] == "incomplete_day"
    assert pd.isna(october["value"])
    later = revised_daily.loc[revised_daily["observation_date"].eq("2026-10-09")].iloc[0]
    assert later["reason_code"] == "internal_gap"
    assert "unzoned_sensor_notice_does_not_establish_this_absence" in later["reason_detail"]
    assert pd.isna(later["value"])
    report = json.loads((revision / "estuary_temperature_eligibility.json").read_text())
    assert report["table_version"] == "estuary-temperature-feature-table/1"
    assert "dissemination_disabled_at_utc" not in report["schema"]
    assert report["schema"]["notice_timezone_policy"]["status"] == "unproven"
    assert report["schema"]["notice_timezone_policy"]["timestamp_has_explicit_offset"] is False


def _span(start: date, end: date) -> dict:
    return {
        "start": start,
        "end": end,
        "message": "No data was found. This product may not be offered at this station at the requested time.",
        "sha256": "b" * 64,
        "url": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
        "retrieved_utc": "2026-11-15T19:11:24+00:00",
    }
