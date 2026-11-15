"""Independent review of the committed environment and Astoria estuary tables.

The expected values in this file are computed here. They do not call the
production window aggregator and then treat that result as the oracle.

Three tests are marked xfail(strict=True). They state the repaired behavior
and fail on this checkpoint. They are expected failures, not passing tests.
"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from chrome_ai.environment_feature_table import (
    ndbc_daily_from_tidy,
    observation_window,
    pacific_calendar_date,
)
from chrome_ai.estuary_temperature import (
    FEATURE_ID,
    complete_daily_calendar,
    daily_from_samples,
    feature_schema,
    samples_from_payload,
)

PACIFIC = ZoneInfo("America/Los_Angeles")
ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "research_results"
PROVENANCE = {
    "source_sha256": "a" * 64,
    "source_url": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
    "retrieved_utc": "2026-11-15T19:00:00+00:00",
}
USGS_TEMP = "usgs:USGS-14246900:00010:00003:complete_7d_mean"
USGS_FLOW = "usgs:USGS-14246900:00060:00003:complete_7d_mean"
TURBIDITY = {
    "00001": "usgs:USGS-14246900:63680:00001:complete_7d_mean",
    "00002": "usgs:USGS-14246900:63680:00002:complete_7d_mean",
    "00008": "usgs:USGS-14246900:63680:00008:complete_7d_mean",
    "00003": "usgs:USGS-14246900:63680:00003:complete_7d_mean",
}
NDBC_46029 = {
    "WSPD": "ndbc:46029:WSPD:pacific_day_mean:complete_7d_mean",
    "WVHT": "ndbc:46029:WVHT:pacific_day_mean:complete_7d_mean",
    "WTMP": "ndbc:46029:WTMP:pacific_day_mean:complete_7d_mean",
}
NDBC_46243 = {
    "WSPD": "ndbc:46243:WSPD:pacific_day_mean:complete_7d_mean",
    "WVHT": "ndbc:46243:WVHT:pacific_day_mean:complete_7d_mean",
    "WTMP": "ndbc:46243:WTMP:pacific_day_mean:complete_7d_mean",
}
# Daily means read from the pinned USGS file and the 46029 observation file,
# then averaged here. The feature table is only the comparison target.
FLOW_2019_08_01_TO_07 = (160000, 164000, 147000, 143000, 140000, 140000, 146000)
TURBIDITY_MAX_2019_08_01_TO_07 = (4.2, 4.0, 3.8, 3.9, 3.7, 3.6, 3.5)
# Staged USGS 63680/00008 daily medians for 2019-08-01 through 2019-08-07.
TURBIDITY_MEDIAN_2019_08_01_TO_07 = (3.0, 2.9, 2.9, 3.0, 2.9, 2.7, 2.8)
WTMP_46029_2019_08_01_TO_07 = (
    17.808333333333334,
    17.566666666666666,
    16.808333333333334,
    16.273913043478263,
    17.027272727272727,
    16.2,
    16.579166666666666,
)


def _rows(path: Path) -> list[dict]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def _window(target: date) -> tuple[date, date, date]:
    cutoff = target - timedelta(days=7)
    end = cutoff - timedelta(days=1)
    start = end - timedelta(days=6)
    return cutoff, start, end


def _truthy(value: str) -> bool:
    return value.strip().lower() == "true"


def _payload(rows: list[dict]) -> dict:
    return {
        "metadata": {"id": "9439040", "name": "Astoria", "lat": "46.2073", "lon": "-123.7683"},
        "data": rows,
    }


def _gmt_row(stamp: datetime, value: str, flag: str = "0,0,0") -> dict:
    if stamp.tzinfo is None:
        raise AssertionError("fixture timestamp needs a timezone")
    return {"t": stamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"), "v": value, "f": flag}


def _hourly_rows_on_pacific_day(day: date, value_at) -> list[dict]:
    """One GMT row for every UTC hour whose America/Los_Angeles date is `day`."""
    stamp = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(days=1)
    stop = stamp + timedelta(days=3)
    rows = []
    while stamp < stop:
        local = stamp.astimezone(PACIFIC)
        if local.date() == day and stamp.minute == 0:
            rows.append(_gmt_row(stamp, value_at(local)))
        stamp += timedelta(hours=1)
    return rows


def _independent_sample_mean(rows: list[dict]) -> tuple[str, float | None, int, int]:
    accepted = []
    for row in rows:
        if row["f"] != "0,0,0":
            continue
        stamp = datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        text = row["v"].strip()
        if text == "":
            continue
        accepted.append((stamp, float(text)))
    if not accepted:
        return "no_accepted_samples", None, 0, 0
    hours = {stamp.astimezone(PACIFIC).hour for stamp, _value in accepted}
    span = max(stamp for stamp, _value in accepted) - min(stamp for stamp, _value in accepted)
    if len(hours) < 18 or span < timedelta(hours=17):
        return "incomplete_day", None, len(hours), len(accepted)
    return "observed", sum(value for _stamp, value in accepted) / len(accepted), len(hours), len(accepted)


def _daily_from_rows(rows: list[dict]) -> pd.Series:
    samples = samples_from_payload(_payload(rows), requested_units="metric", provenance=PROVENANCE)
    return daily_from_samples(samples).iloc[0]


@pytest.fixture(scope="module")
def environment_rows() -> list[dict]:
    return _rows(RESULTS / "environment_feature_table.csv")


@pytest.fixture(scope="module")
def estuary_rows() -> list[dict]:
    return _rows(RESULTS / "estuary_temperature_feature_table.csv")


@pytest.fixture(scope="module")
def estuary_daily() -> dict[str, dict]:
    return {row["observation_date"]: row for row in _rows(RESULTS / "estuary_temperature_daily.csv")}


def test_committed_tables_have_one_row_per_declared_key(environment_rows, estuary_rows, estuary_daily):
    assert len(environment_rows) == 12 * 403 == 4836
    assert len({(row["target_date"], row["feature_id"]) for row in environment_rows}) == 4836
    assert len(estuary_rows) == 403
    assert len({row["target_date"] for row in estuary_rows}) == 403
    assert set(estuary_rows[0]) == set(environment_rows[0])
    assert len(estuary_daily) == (date(2026, 11, 15) - date(2014, 1, 1)).days + 1 == 4702
    assert "chinook_encounter_cpue" not in environment_rows[0]
    assert "coho_encounter_cpue" not in estuary_rows[0]


def test_every_window_is_t_minus_14_through_t_minus_8(environment_rows, estuary_rows):
    for row in environment_rows + estuary_rows:
        target = date.fromisoformat(row["target_date"])
        cutoff, start, end = _window(target)
        assert target.month == 8
        assert row["issue_cutoff_date"] == cutoff.isoformat()
        assert row["window_start"] == start.isoformat()
        assert row["window_end"] == end.isoformat()
        assert observation_window(target) == (start, end)
        assert row["window_day_count"] == "7"
        if row["observation_dates"].strip():
            used = [date.fromisoformat(item) for item in row["observation_dates"].split(",")]
            assert used == [start + timedelta(days=offset) for offset in range(7)]
            assert cutoff not in used and target not in used


def test_null_labels_stay_null_and_wdfw_is_not_repeated_by_a_join(environment_rows, estuary_rows):
    by_date = {}
    for row in environment_rows:
        key = (
            row["wdfw_chinook_retained_cpue"],
            row["wdfw_label_in_research_rows"],
            row["wdfw_august_reason"],
        )
        by_date.setdefault(row["target_date"], set()).add(key)
        if not _truthy(row["wdfw_label_in_research_rows"]):
            assert row["wdfw_chinook_retained_cpue"].strip() == ""
    assert all(len(values) == 1 for values in by_date.values())
    assert sum(not _truthy(next(iter(values))[1]) for values in by_date.values()) == 75
    quarantined = next(iter(by_date["2025-08-27"]))
    assert quarantined[0] == ""
    assert quarantined[1] == "False"
    research_dates = {
        row["target_date"] for row in estuary_rows if _truthy(row["wdfw_label_in_research_rows"])
    }
    assert len(research_dates) == 328
    assert "2025-08-27" not in research_dates


def test_joint_coverage_is_smaller_than_the_separate_series(environment_rows, estuary_rows):
    def eligible(feature: str) -> set[str]:
        return {
            row["target_date"]
            for row in environment_rows
            if row["feature_id"] == feature and _truthy(row["eligible_for_retrospective_research"])
        }

    wind_wave_temp = set.intersection(*(eligible(feature) for feature in NDBC_46029.values()))
    assert [len(eligible(feature)) for feature in NDBC_46029.values()] == [365, 363, 378]
    assert len(wind_wave_temp) == 346
    assert len(set.intersection(*(eligible(feature) for feature in (NDBC_46243["WVHT"], NDBC_46243["WTMP"])))) == 393
    assert eligible(NDBC_46243["WSPD"]) == set()
    assert eligible(USGS_TEMP) == set()
    turbidity_intersection = set.intersection(*(eligible(feature) for feature in (
        TURBIDITY["00001"], TURBIDITY["00002"], TURBIDITY["00008"]
    )))
    assert [len(eligible(TURBIDITY[code])) for code in ("00001", "00002", "00008")] == [306, 306, 299]
    assert len(turbidity_intersection) == 299
    assert eligible(TURBIDITY["00003"]) == set()
    assert len(eligible(USGS_FLOW) & eligible(TURBIDITY["00008"])) == 292
    estuary_eligible = {
        row["target_date"]
        for row in estuary_rows
        if _truthy(row["eligible_for_retrospective_research"])
    }
    assert len(estuary_eligible) == 310
    assert len(estuary_eligible & eligible(NDBC_46029["WTMP"])) == 285
    assert len(estuary_eligible & eligible(NDBC_46243["WTMP"])) == 300
    assert estuary_eligible & eligible(USGS_TEMP) == set()


def test_same_day_statistics_remain_distinct_and_match_captured_daily_values(environment_rows):
    on_day = {
        (row["parameter_code"], row["statistic_id"]): row
        for row in environment_rows
        if row["target_date"] == "2019-08-15" and row["station"] == "USGS-14246900"
    }
    assert float(on_day[("00060", "00003")]["value"]) == pytest.approx(sum(FLOW_2019_08_01_TO_07) / 7)
    assert on_day[("00060", "00003")]["units"] == "cubic_feet_per_second"
    assert float(on_day[("63680", "00001")]["value"]) == pytest.approx(sum(TURBIDITY_MAX_2019_08_01_TO_07) / 7)
    assert float(on_day[("63680", "00008")]["value"]) == pytest.approx(sum(TURBIDITY_MEDIAN_2019_08_01_TO_07) / 7)
    assert on_day[("63680", "00002")]["value"] not in {
        on_day[("63680", "00001")]["value"],
        on_day[("63680", "00008")]["value"],
    }
    assert on_day[("63680", "00003")]["reason_code"] == "absent_series"
    assert on_day[("00010", "00003")]["reason_code"] == "absent_series"
    assert on_day[("63680", "00001")]["units"] == "FNU"
    discharge_2026 = {
        row["target_date"]: row["reason_code"]
        for row in environment_rows
        if row["feature_id"] == USGS_FLOW and row["target_date"].startswith("2026-08")
    }
    assert discharge_2026["2026-08-07"] == "provisional_value"
    assert discharge_2026["2026-08-08"] == "internal_gap"
    assert discharge_2026["2026-08-14"] == "internal_gap"
    assert discharge_2026["2026-08-15"] == "provisional_value"


def test_ndbc_seven_day_mean_matches_the_pacific_daily_means(environment_rows):
    row = next(
        item for item in environment_rows
        if item["target_date"] == "2019-08-15" and item["feature_id"] == NDBC_46029["WTMP"]
    )
    assert row["window_start"] == "2019-08-01"
    assert row["window_end"] == "2019-08-07"
    assert row["reason_code"] == "observed"
    assert float(row["value"]) == pytest.approx(sum(WTMP_46029_2019_08_01_TO_07) / 7)
    assert row["units"] == "degrees_C"
    assert row["station"] == "46029"


def test_estuary_windows_are_the_unweighted_mean_of_the_daily_table(estuary_rows, estuary_daily):
    eligible = [row for row in estuary_rows if _truthy(row["eligible_for_retrospective_research"])]
    assert len(eligible) == 310
    values = []
    for row in eligible:
        start = date.fromisoformat(row["window_start"])
        parts = []
        for offset in range(7):
            daily = estuary_daily[(start + timedelta(days=offset)).isoformat()]
            assert daily["reason_code"] == "observed"
            assert daily["station"] == "9439040"
            assert daily["units"] == "degrees_celsius"
            parts.append(float(daily["value"]))
        assert float(row["value"]) == pytest.approx(sum(parts) / 7)
        assert row["feature_id"] == FEATURE_ID
        assert row["sensor_generation"] == "E1-DCP1-replacement-2014-05-15"
        assert row["eligible_as_approved_observations"] == "False"
        assert row["quality_flag"] == "publication_unproven"
        values.append(float(row["value"]))
    assert min(values) == pytest.approx(19.84404761904762)
    assert max(values) == pytest.approx(22.89404761904762)
    assert estuary_rows[0]["table_version"] == "estuary-temperature-feature-table/1"


def test_estuary_daily_reasons_and_replacement_day_are_not_the_qc_product(estuary_daily):
    reasons = {}
    for row in estuary_daily.values():
        reasons[row["reason_code"]] = reasons.get(row["reason_code"], 0) + 1
        if row["reason_code"] != "observed":
            assert row["value"].strip() == ""
        else:
            assert row["value"].strip() != ""
    assert reasons == {
        "documented_sensor_drift": 134,
        "observed": 3377,
        "incomplete_day": 15,
        "qc_excluded": 86,
        "documented_manual_qc_rejection": 32,
        "internal_gap": 108,
        "api_reported_no_data": 911,
        "dissemination_disabled": 39,
    }
    drift = estuary_daily["2014-05-14"]
    replacement = estuary_daily["2014-05-15"]
    assert drift["reason_code"] == "documented_sensor_drift"
    assert drift["value"].strip() == ""
    assert replacement["reason_code"] == "observed"
    assert float(replacement["value"]) == pytest.approx(14.775)
    # The flagged-file daily product for this date is 14.791666666666666.
    assert float(replacement["value"]) != pytest.approx(14.791666666666666)
    assert estuary_daily["2024-08-01"]["reason_code"] == "api_reported_no_data"
    assert estuary_daily["2023-10-11"]["reason_code"] == "internal_gap"
    assert estuary_daily["2026-06-29"]["reason_code"] == "api_reported_no_data"
    assert estuary_daily["2026-07-01"]["reason_code"] == "qc_excluded"
    assert estuary_daily["2026-08-01"]["reason_code"] == "qc_excluded"


def test_dst_days_follow_the_sample_mean_and_clock_hour_rule():
    spring = date(2026, 3, 8)
    spring_rows = _hourly_rows_on_pacific_day(spring, lambda local: f"{local.hour}.0")
    spring_reason, spring_value, spring_hours, spring_count = _independent_sample_mean(spring_rows)
    produced = _daily_from_rows(spring_rows)
    assert spring_reason == "observed"
    assert spring_hours == 23
    assert spring_count == 23
    local_hours = {
        datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).astimezone(PACIFIC).hour
        for row in spring_rows
    }
    assert local_hours == set(range(24)) - {2}
    assert produced["reason_code"] == spring_reason
    assert produced["distinct_local_hours"] == spring_hours
    assert float(produced["value"]) == pytest.approx(spring_value)
    assert pacific_calendar_date(datetime(2026, 3, 8, 7, tzinfo=timezone.utc)) == date(2026, 3, 7)
    assert pacific_calendar_date(datetime(2026, 3, 8, 8, tzinfo=timezone.utc)) == date(2026, 3, 8)

    # 2025-11-02 is the Pacific fall-back Sunday. 2026-11-01 is after the
    # assumed sensor notice, so it is not a clean clock-hour fixture.
    fallback = date(2025, 11, 2)
    fallback_rows = _hourly_rows_on_pacific_day(
        fallback,
        lambda local: "1.5" if local.fold == 1 and local.hour == 1 else f"{local.hour}.0",
    )
    repeated = [
        datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).astimezone(PACIFIC)
        for row in fallback_rows
        if datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).astimezone(PACIFIC).hour == 1
    ]
    assert len(repeated) == 2
    assert {item.utcoffset() for item in repeated} == {timedelta(hours=-7), timedelta(hours=-8)}
    reason, value, hours, count = _independent_sample_mean(fallback_rows)
    produced = _daily_from_rows(fallback_rows)
    assert reason == "observed"
    assert hours == 24
    assert count == 25
    assert produced["reason_code"] == reason
    assert produced["distinct_local_hours"] == 24
    assert int(produced["usable_sample_count"]) == 25
    assert float(produced["value"]) == pytest.approx(value)

    partial = [
        _gmt_row(datetime(2019, 7, 18, hour, tzinfo=PACIFIC), "10.0")
        for hour in range(18)
    ]
    partial_reason, partial_value, partial_hours, _partial_count = _independent_sample_mean(partial)
    produced = _daily_from_rows(partial)
    assert (partial_reason, partial_hours, partial_value) == ("observed", 18, 10.0)
    assert produced["reason_code"] == "observed"
    assert float(produced["value"]) == pytest.approx(10.0)
    short = partial[:-1]
    assert _independent_sample_mean(short)[0] == "incomplete_day"
    assert _daily_from_rows(short)["reason_code"] == "incomplete_day"


def test_ndbc_dst_mean_uses_elapsed_time_and_weights_both_repeated_hours():
    day = date(2026, 11, 1)
    records = []
    stamp = datetime(2026, 10, 31, tzinfo=timezone.utc)
    while stamp < datetime(2026, 11, 3, tzinfo=timezone.utc):
        local = stamp.astimezone(PACIFIC)
        if local.date() == day:
            value = 1.5 if local.fold == 1 and local.hour == 1 else float(local.hour)
            records.append({"timestamp_utc": stamp.isoformat(), "station": "46029", "sensor": "WTMP", "value": value})
        stamp += timedelta(hours=1)
    frame = ndbc_daily_from_tidy(pd.DataFrame(records))
    assert len(frame) == 1
    stamps = [datetime.fromisoformat(item["timestamp_utc"]) for item in records]
    expected = sum(float(item["value"]) for item in records) / len(records)
    assert len(records) == 25
    assert (max(stamps) - min(stamps)) >= timedelta(hours=17)
    assert frame.iloc[0]["reason_code"] == "observed"
    assert int(frame.iloc[0]["distinct_pacific_hours"]) == 24
    assert float(frame.iloc[0]["value"]) == pytest.approx(expected)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CONFIRMED DEFECT: the E1 sensor message is '2026-10-08 23:00:00' with no "
        "timezone. feature_schema() publishes that wall time as "
        "dissemination_disabled_at_utc, and a 16-hour Pacific day whose last "
        "accepted sample is 15:00 PDT is relabeled dissemination_disabled. Both "
        "the UTC and America/Los_Angeles readings of 23:00 are after every "
        "stored sample, so the coverage rule already makes the day incomplete."
    ),
)
def test_unzoned_sensor_message_stays_unresolved_when_samples_precede_both_candidates():
    day = date(2026, 10, 8)
    rows = [
        _gmt_row(datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC), "17.0")
        for hour in range(16)
    ]
    reason, value, hours, count = _independent_sample_mean(rows)
    assert (reason, value, hours, count) == ("incomplete_day", None, 16, 16)
    produced = _daily_from_rows(rows)
    assert produced["reason_code"] == "incomplete_day"
    assert pd.isna(produced["value"])
    assert int(produced["distinct_local_hours"]) == 16
    schema = feature_schema()
    assert "dissemination_disabled_at_utc" not in schema
    policy = schema.get("notice_timezone_policy")
    assert isinstance(policy, dict)
    assert policy.get("timestamp_has_explicit_offset") is False
    assert policy.get("status") == "unproven"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CONFIRMED DEFECT: research_results/estuary_temperature_eligibility.json "
        "top-level table_version is environment-feature-table/1. The estuary "
        "rows and nested schema use estuary-temperature-feature-table/1. "
        "summarize_eligibility() writes the environment constant, and "
        "run_estuary_audit() copies it without replacement."
    ),
)
def test_estuary_eligibility_report_names_the_estuary_table_version():
    report = json.loads((RESULTS / "estuary_temperature_eligibility.json").read_text())
    assert report["schema"]["table_version"] == "estuary-temperature-feature-table/1"
    assert report["table_version"] == "estuary-temperature-feature-table/1"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CONFIRMED DEFECT: Pacific 2026-06-30 contains six QC-flagged empty "
        "hours from the July response and no rows for the earlier hours that "
        "fall inside the January-June no-data response. The daily reason is "
        "only qc_excluded, so the API no-data evidence is dropped."
    ),
)
def test_boundary_day_keeps_api_no_data_distinct_from_qc_exclusion():
    day = date(2026, 6, 30)
    rows = [
        _gmt_row(datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC), "", "1,1,1")
        for hour in range(18, 24)
    ]
    samples = samples_from_payload(_payload(rows), requested_units="metric", provenance=PROVENANCE)
    daily = daily_from_samples(samples)
    spanned = complete_daily_calendar(
        daily,
        [{
            "start": "2026-01-01",
            "end": "2026-06-30",
            "message": "No data was found. This product may not be offered at this station at the requested time.",
            "sha256": "b" * 64,
            "url": PROVENANCE["source_url"],
            "retrieved_utc": PROVENANCE["retrieved_utc"],
        }],
        capture_start=date(2026, 6, 29),
        captured_through=date(2026, 7, 1),
    )
    row = spanned.loc[spanned["observation_date"].eq("2026-06-30")].iloc[0]
    assert row["reason_code"] == "qc_excluded_partial_day_inside_api_no_data_response"
    assert "api_reported_no_data" in row["reason_detail"]
    assert pd.isna(row["value"])
