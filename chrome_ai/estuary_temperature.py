"""Retrospective Astoria estuary water temperature for 2014–2026.

Station 9439040 is the NOAA CO-OPS tide gauge at Astoria, on the lower
Columbia estuary. Its water-temperature sensor is a different measurement
from offshore NDBC sea temperature and from the absent USGS daily-mean river
temperature at USGS-14246900. Longview 9440422 is the other official CO-OPS
water-temperature station in the lower Columbia, and it stays a separate
upstream series.

The observation window for target date T is the same seven Pacific calendar
days used by the environmental feature table: T−14 through T−8. Retrieval
time does not prove that a value was published at a past issuance.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import zipfile

import pandas as pd

from .environment_feature_table import (
    HORIZON_DAYS,
    MIN_COMPLETE_PACIFIC_HOURS,
    MIN_COMPLETE_SPAN,
    PUBLICATION_VINTAGE,
    TABLE_COLUMNS,
    WINDOW_DAYS,
    _assert_no_cutoff_leakage,
    issue_cutoff,
    load_wdfw_august_labels,
    observation_window,
    pacific_calendar_date,
    summarize_eligibility,
)
from .environment_recovery import (
    FROZEN_RIDGE_SHA256,
    USER_AGENT,
    assert_safe_output,
    hash_directory_files,
    sha256_bytes,
    sha256_file,
    verify_frozen_hashes,
    write_versioned,
)
from .shadow_forecast import LOCAL_TZ

TABLE_VERSION = "estuary-temperature-feature-table/1"
STATION_ID = "9439040"
STATION_NAME = "Astoria"
COMPARISON_STATION_ID = "9440422"
COMPARISON_STATION_NAME = "Longview"
SENSOR_ID = "E1"
SENSOR_DCP = 1
PRODUCT = "water_temperature"
PARAMETER_NAME = "estuary_water_temperature"
STATISTIC_ID = "pacific_complete_hourly_mean"
STATISTIC_NAME = "mean_of_qc_accepted_hourly_samples_on_a_complete_pacific_day"
FEATURE_ID = (
    f"coops:{STATION_ID}:{SENSOR_ID}:{PRODUCT}:{STATISTIC_ID}:complete_7d_mean"
)
USGS_RIVER_TEMPERATURE_FEATURE = "usgs:USGS-14246900:00010:00003:complete_7d_mean"
PRESERVED_FEATURE_TABLE_SHA256 = (
    "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
)
CAPTURE_START = date(2014, 1, 1)
CAPTURE_THROUGH = date(2026, 11, 15)
REPLACEMENT_START = date(2014, 5, 15)
PRIOR_GENERATION = "E1-DCP1-1993-deployment"
REPLACEMENT_GENERATION = "E1-DCP1-replacement-2014-05-15"
# The E1 metadata message is a wall time with no offset. UTC and Pacific are
# candidates, not source facts. October 2026 is PDT, so 23:00 UTC is 16:00 PDT
# and 23:00 Pacific is 06:00 UTC the next day.
NOTICE_LITERAL_TIMESTAMP = "2026-10-08 23:00:00"
NOTICE_LITERAL_MESSAGE = (
    "2026-10-08 23:00:00&Suspect Data - Data failed to meet QC standards - under review."
)
NOTICE_CANDIDATE_UTC = datetime(2026, 10, 8, 23, 0, tzinfo=timezone.utc)
NOTICE_CANDIDATE_PACIFIC = datetime(2026, 10, 8, 23, 0, tzinfo=LOCAL_TZ)
NOTICE_EARLIER_CANDIDATE = min(NOTICE_CANDIDATE_UTC, NOTICE_CANDIDATE_PACIFIC)
NOTICE_LATER_CANDIDATE = max(NOTICE_CANDIDATE_UTC, NOTICE_CANDIDATE_PACIFIC)
MANUAL_REVIEW_LAST_DATE = date(2023, 10, 10)
# Calendar runs of manual_flag=1 that fall inside the requested years.
# The report text says November 2007 to May 2014. The flagged file keeps that
# run continuous through 2014-05-14. Earlier 1995–1998 flags are outside this
# capture and are not one continuous calendar run, so they are not filled in.
EXPECTED_MANUAL_RUNS = (
    (date(2007, 11, 1), date(2014, 5, 14), "documented_sensor_drift"),
    (date(2017, 1, 10), date(2017, 2, 8), "documented_manual_qc_rejection"),
    (date(2017, 12, 1), date(2017, 12, 2), "documented_manual_qc_rejection"),
)
DRIFT_RUN = EXPECTED_MANUAL_RUNS[0]
LOWER_COLUMBIA_BOX = {
    "lat_min": 45.6,
    "lat_max": 46.5,
    "lon_min": -124.2,
    "lon_max": -122.4,
    "purpose": "Columbia mouth through Longview",
}
DATA_API = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
MDAPI = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi"
QC_ZIP_URL = (
    "https://raw.githubusercontent.com/NOAA-CO-OPS/coastal-water-temperature/main/"
    "NOAA%20Technical%20Report%20NOS%20CO-OPS%20114%202025/"
    "daily_flagged_water_temperature_data.zip"
)
QC_MEMBER_SUFFIX = "9439040_final_daily_flagged.csv"
REPORT_PDF_URL = "https://repository.library.noaa.gov/view/noaa/70917/noaa_70917_DS1.pdf"
ALLOWED_HOSTS = {
    "api.tidesandcurrents.noaa.gov",
    "raw.githubusercontent.com",
    "repository.library.noaa.gov",
}
SENTINELS = {"", "-9999", "-999", "9999", "999", "mm", "nan", "none", "null"}
CELSIUS_UNITS = {"metric", "celsius", "deg_c", "degc", "degrees_celsius", "degree_celsius"}
FAHRENHEIT_UNITS = {"english", "fahrenheit", "deg_f", "degf", "degrees_fahrenheit"}
USABLE_REASONS = frozenset({"observed"})
WINDOW_REASON_PRIORITY = (
    "documented_sensor_drift",
    "documented_manual_qc_rejection",
    "dissemination_disabled",
    "mixed_sensor_generation",
    "qc_excluded_partial_day_inside_api_no_data_response",
    "qc_excluded",
    "qc_flag_missing",
    "qc_flag_unrecognized",
    "sentinel_not_a_measurement",
    "incomplete_day",
    "unavailable_file",
    "api_reported_no_data",
    "internal_gap",
    "beyond_capture",
    "absent_series",
)
# Confirmatory requests. They are not feature values. A no-data message is not
# proof that the sensor never observed, and it does not delete rows already
# stored from a wider request.
GAP_PROBES = (
    ("h", date(2023, 10, 11), date(2023, 10, 20), "days_after_the_last_2023_hourly_sample"),
    ("h", date(2024, 8, 1), date(2024, 8, 31), "august_2024_feature_month"),
    ("h", date(2025, 8, 1), date(2025, 8, 7), "august_2025_feature_week"),
    ("h", date(2026, 6, 1), date(2026, 6, 30), "month_before_2026_rows_resume"),
    ("h", date(2026, 6, 30), date(2026, 7, 2), "short_request_overlapping_the_2026_resume"),
    ("h", date(2026, 7, 1), date(2026, 7, 3), "short_request_inside_the_stored_half_year"),
    ("6", date(2024, 8, 1), date(2024, 8, 7), "six_minute_august_2024_week_not_a_feature"),
)
DAILY_COLUMNS = (
    "observation_date",
    "station",
    "sensor_generation",
    "value",
    "units",
    "reason_code",
    "reason_detail",
    "quality_flag",
    "sample_count",
    "usable_sample_count",
    "distinct_local_hours",
    "source_sha256",
    "source_url",
    "retrieved_utc",
    "last_modified",
    "source_class",
    "manual_qc_file_covers_date",
)


class EstuaryTemperatureError(ValueError):
    """A temperature row would hide a rejection, mix stations, or cross the cutoff."""


def notice_timezone_policy() -> dict:
    """What the sensor message establishes, kept apart from the processing rule."""
    return {
        "literal_timestamp": NOTICE_LITERAL_TIMESTAMP,
        "literal_message": NOTICE_LITERAL_MESSAGE,
        "timestamp_has_explicit_offset": False,
        "status": "unproven",
        "source": (
            "CO-OPS station sensor metadata for Astoria E1. "
            "notices_9439040.json does not contain this timestamp."
        ),
        "candidate_if_wall_time_is_utc": NOTICE_CANDIDATE_UTC.isoformat(),
        "candidate_if_wall_time_is_america_los_angeles": NOTICE_CANDIDATE_PACIFIC.isoformat(),
        "processing_policy": {
            "role": "conservative_assumption_not_a_source_fact",
            "sample_rule": (
                "A stored sample is dissemination_disabled only when its instant "
                "is at or after the earlier candidate, the wall time read as UTC. "
                "That threshold is an assumption. It is not an established source fact."
            ),
            "incomplete_day_rule": (
                "Accepted samples that end before both candidates stay on the "
                "coverage rule. A short day is incomplete_day, not dissemination_disabled."
            ),
            "empty_day_rule": (
                "A Pacific day with no stored sample keeps the retrieval reason. "
                "The unzoned notice does not establish that those hours were disabled."
            ),
        },
    }


def _after_earlier_notice_candidate(stamp) -> bool:
    instant = pd.Timestamp(stamp)
    if instant.tzinfo is None:
        raise EstuaryTemperatureError("timestamp_must_be_timezone_aware")
    return instant.to_pydatetime() >= NOTICE_EARLIER_CANDIDATE


def _day_starts_after_both_notice_candidates(day: date) -> bool:
    start = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ)
    return start >= NOTICE_LATER_CANDIDATE


def sensor_generation(day: date) -> str:
    """The 1993 deployment and the sensor that replaced it after 2014-05-14."""
    if day < REPLACEMENT_START:
        return PRIOR_GENERATION
    return REPLACEMENT_GENERATION


def rejection_reason(day: date, runs=EXPECTED_MANUAL_RUNS) -> str:
    matches = [reason for start, end, reason in runs if start <= day <= end]
    if len(matches) > 1:
        raise EstuaryTemperatureError("overlapping_manual_rejection_runs")
    return matches[0] if matches else ""


def celsius_from_source(value: str, requested_units: str) -> tuple[float | None, str]:
    """Return Celsius and the canonical unit name. Fahrenheit is converted explicitly."""
    units = requested_units.strip().lower()
    text = "" if value is None else str(value).strip()
    if text.lower() in SENTINELS:
        return None, _canonical_units(units)
    try:
        number = float(text)
    except ValueError:
        return None, _canonical_units(units)
    if units in CELSIUS_UNITS:
        return number, "degrees_celsius"
    if units in FAHRENHEIT_UNITS:
        return (number - 32.0) * 5.0 / 9.0, "degrees_celsius"
    raise EstuaryTemperatureError("unit_not_interchangeable")


def _canonical_units(units: str) -> str:
    if units in CELSIUS_UNITS:
        return "degrees_celsius"
    if units in FAHRENHEIT_UNITS:
        return "degrees_celsius"
    raise EstuaryTemperatureError("unit_not_interchangeable")


def parse_qc_flags(text) -> str:
    """Water-temperature flags are X, N, R. A 1 excludes the sample."""
    raw = "" if text is None else str(text).strip()
    if raw == "":
        return "qc_flag_missing"
    parts = raw.split(",")
    if len(parts) != 3:
        return "qc_flag_unrecognized"
    try:
        flags = tuple(int(part) for part in parts)
    except ValueError:
        return "qc_flag_unrecognized"
    if any(flag not in (0, 1) for flag in flags):
        return "qc_flag_unrecognized"
    if any(flag == 1 for flag in flags):
        return "qc_excluded"
    return ""


def request_spans(through: date = CAPTURE_THROUGH) -> list[tuple[date, date]]:
    """Half-year GMT requests. The last hour requested is the capture clock."""
    if through > CAPTURE_THROUGH:
        raise EstuaryTemperatureError("refusing_future_temperature_request")
    if through < CAPTURE_START:
        raise EstuaryTemperatureError("capture_through_before_start")
    spans = []
    for year in range(CAPTURE_START.year, through.year + 1):
        for start_month, end_month, end_day in ((1, 6, 30), (7, 12, 31)):
            start = date(year, start_month, 1)
            end = date(year, end_month, end_day)
            if end < CAPTURE_START or start > through:
                continue
            start = max(start, CAPTURE_START)
            end = min(end, through)
            spans.append((start, end))
    for earlier, later in zip(spans, spans[1:]):
        if later[0] <= earlier[1]:
            raise EstuaryTemperatureError("temperature_requests_overlap")
    if spans[-1][1] != through:
        raise EstuaryTemperatureError("temperature_requests_do_not_reach_capture_clock")
    return spans


def select_lower_columbia_station(stations: list[dict]) -> dict:
    """Choose by geography and measurement identity. Catch outcomes are not an input."""
    inside = []
    for station in stations:
        if _in_lower_columbia(station.get("lat"), station.get("lng")):
            inside.append({
                "station": str(station.get("id", "")),
                "name": station.get("name", ""),
                "lat": station.get("lat"),
                "lng": station.get("lng"),
                "state": station.get("state", ""),
                "affiliations": station.get("affiliations", ""),
                "portscode": station.get("portscode", ""),
            })
    astoria = [item for item in inside if item["station"] == STATION_ID]
    longview = [item for item in inside if item["station"] == COMPARISON_STATION_ID]
    others = [item for item in inside if item["station"] not in {STATION_ID, COMPARISON_STATION_ID}]
    selected = astoria[0] if astoria else None
    return {
        "selection_rule": (
            "Official CO-OPS water-temperature stations inside the lower Columbia "
            "box. Astoria is the estuary tide station at the river mouth. Longview "
            "is upstream and is not spliced into the Astoria series. Catch is not used."
        ),
        "box": LOWER_COLUMBIA_BOX,
        "stations_inside_box": inside,
        "selected_station": selected,
        "compared_not_selected": longview,
        "other_stations_inside_box": others,
        "observations_downloaded_for": [STATION_ID] if selected else [],
        "longview_observations_downloaded": False,
        "stations_spliced": False,
    }


def _in_lower_columbia(lat, lng) -> bool:
    try:
        latitude = float(lat)
        longitude = float(lng)
    except (TypeError, ValueError):
        return False
    box = LOWER_COLUMBIA_BOX
    return box["lat_min"] <= latitude <= box["lat_max"] and box["lon_min"] <= longitude <= box["lon_max"]


def samples_from_payload(payload: dict, *, requested_units: str, provenance: dict) -> list[dict]:
    """Parse one CO-OPS response. A foreign station id is refused."""
    if not isinstance(payload, dict):
        raise EstuaryTemperatureError("temperature_payload_must_be_an_object")
    if "error" in payload:
        return []
    metadata = payload.get("metadata") or {}
    station = str(metadata.get("id", ""))
    if station != STATION_ID:
        raise EstuaryTemperatureError("refusing_to_splice_another_station")
    if metadata.get("name") and str(metadata.get("name")).lower() != STATION_NAME.lower():
        raise EstuaryTemperatureError("station_name_does_not_match_9439040")
    rows = []
    for item in payload.get("data") or []:
        rows.append(_classify_api_row(item, requested_units=requested_units, provenance=provenance))
    return rows


def _classify_api_row(item: dict, *, requested_units: str, provenance: dict) -> dict:
    stamp = pd.to_datetime(item.get("t"), utc=True, format="%Y-%m-%d %H:%M")
    if stamp.tzinfo is None:
        raise EstuaryTemperatureError("timestamp_must_be_timezone_aware")
    pacific_day = pacific_calendar_date(stamp)
    celsius, units = celsius_from_source(item.get("v"), requested_units)
    flag_reason = parse_qc_flags(item.get("f"))
    manual = rejection_reason(pacific_day)
    if _after_earlier_notice_candidate(stamp):
        reason = "dissemination_disabled"
        detail = "conservative_policy_sample_is_at_or_after_the_earlier_unzoned_candidate"
    elif manual:
        reason = manual
        detail = "noaa_coops_114_manual_flag"
    elif flag_reason:
        reason = flag_reason
        detail = "coops_water_temperature_flags_XNR"
    elif celsius is None:
        reason = "sentinel_not_a_measurement"
        detail = "non_numeric_or_sentinel"
    else:
        reason = "observed"
        detail = "qc_flags_clear"
    return {
        "station": STATION_ID,
        "sensor_id": SENSOR_ID,
        "sensor_generation": sensor_generation(pacific_day),
        "timestamp_utc": stamp.isoformat(),
        "pacific_date": pacific_day,
        "source_value": "" if item.get("v") is None else str(item.get("v")),
        "requested_units": requested_units,
        "value_celsius": celsius if reason == "observed" else None,
        "units": units,
        "qc_flags": "" if item.get("f") is None else str(item.get("f")),
        "reason_code": reason,
        "reason_detail": detail,
        "source_sha256": provenance.get("source_sha256", ""),
        "source_url": provenance.get("source_url", ""),
        "retrieved_utc": provenance.get("retrieved_utc", ""),
        "source_class": "coops_hourly_water_temperature",
    }


def daily_from_samples(samples: list[dict]) -> pd.DataFrame:
    """Derived daily mean. Partial days and rejected periods stay null."""
    if not samples:
        return pd.DataFrame(columns=DAILY_COLUMNS)
    frame = pd.DataFrame(samples)
    if frame["timestamp_utc"].duplicated().any():
        raise EstuaryTemperatureError("duplicate_observation_timestamp")
    if not frame["station"].eq(STATION_ID).all():
        raise EstuaryTemperatureError("refusing_to_splice_another_station")
    frame["pacific_date"] = frame["pacific_date"].map(_as_date)
    rows = []
    for day, block in frame.groupby("pacific_date", sort=True):
        rows.append(_daily_row(day, block))
    return pd.DataFrame(rows, columns=DAILY_COLUMNS)


def _daily_row(day: date, block: pd.DataFrame) -> dict:
    manual = rejection_reason(day)
    observed = block.loc[block["reason_code"].eq("observed")].copy()
    generations = sorted({item for item in block["sensor_generation"] if item})
    if len(generations) > 1:
        reason, detail, value = "mixed_sensor_generation", "mixed_sensor_generation", None
        hours, usable = 0, 0
    elif manual:
        reason, detail, value = manual, "noaa_coops_114_manual_flag", None
        hours, usable = 0, 0
    else:
        reason, detail, value, hours, usable = _complete_day(observed, block)
    if value is not None and reason != "observed":
        raise EstuaryTemperatureError("rejected_day_kept_a_value")
    return {
        "observation_date": day.isoformat(),
        "station": STATION_ID,
        "sensor_generation": generations[0] if len(generations) == 1 else "",
        "value": value,
        "units": "degrees_celsius",
        "reason_code": reason,
        "reason_detail": detail,
        "quality_flag": "publication_unproven" if reason == "observed" else "not_applicable",
        "sample_count": int(len(block)),
        "usable_sample_count": usable,
        "distinct_local_hours": hours,
        "source_sha256": _join(block["source_sha256"]),
        "source_url": _join(block["source_url"]),
        "retrieved_utc": _join(block["retrieved_utc"]),
        "last_modified": "",
        "source_class": "coops_hourly_water_temperature",
        "manual_qc_file_covers_date": day <= MANUAL_REVIEW_LAST_DATE,
    }


def _complete_day(observed: pd.DataFrame, block: pd.DataFrame) -> tuple[str, str, float | None, int, int]:
    if observed.empty:
        reason = _empty_observed_reason(block)
        return reason, reason, None, 0, 0
    stamps = pd.to_datetime(observed["timestamp_utc"], utc=True)
    local = stamps.dt.tz_convert(LOCAL_TZ)
    hours = int(local.dt.hour.nunique())
    span = (local.max() - local.min()).to_pytimedelta()
    usable = int(len(observed))
    if hours < MIN_COMPLETE_PACIFIC_HOURS or span < MIN_COMPLETE_SPAN:
        if block["reason_code"].eq("dissemination_disabled").any():
            return "dissemination_disabled", "disabled_hours_left_the_pacific_day_incomplete", None, hours, usable
        return "incomplete_day", "fewer_than_18_local_hours_or_shorter_than_17_hours", None, hours, usable
    units = set(observed["units"])
    if units != {"degrees_celsius"}:
        raise EstuaryTemperatureError("unit_not_interchangeable")
    value = float(sum(float(item) for item in observed["value_celsius"]) / usable)
    return "observed", "qc_accepted_hourly_mean", value, hours, usable


def _empty_observed_reason(block: pd.DataFrame) -> str:
    for reason in (
        "dissemination_disabled",
        "qc_excluded",
        "qc_flag_missing",
        "qc_flag_unrecognized",
        "sentinel_not_a_measurement",
    ):
        if block["reason_code"].eq(reason).any():
            return reason
    return "sentinel_not_a_measurement"


def features_from_daily(
    daily: pd.DataFrame,
    targets: list[date],
    labels: pd.DataFrame | None = None,
    *,
    capture_start: date = CAPTURE_START,
    captured_through: date = CAPTURE_THROUGH,
) -> pd.DataFrame:
    """One feature row per August target. The daily mean is not a USGS statistic."""
    indexed = _index_daily(daily)
    label_map = _label_map(labels)
    built = []
    for target in targets:
        if not isinstance(target, date) or isinstance(target, datetime):
            raise EstuaryTemperatureError("target_must_be_a_calendar_date")
        cutoff = issue_cutoff(target)
        start, end = observation_window(target)
        days = [start + timedelta(days=offset) for offset in range(WINDOW_DAYS)]
        if days[-1] != end or target in days or cutoff in days or any(day >= cutoff for day in days):
            raise EstuaryTemperatureError("cutoff_leakage")
        day_rows = [_day_or_gap(indexed.get(day), day, capture_start, captured_through) for day in days]
        built.append(_feature_row(target, cutoff, start, end, days, day_rows, label_map.get(target.isoformat(), {})))
    frame = pd.DataFrame(built, columns=list(TABLE_COLUMNS))
    _assert_no_cutoff_leakage(frame)
    if frame["feature_id"].eq(USGS_RIVER_TEMPERATURE_FEATURE).any():
        raise EstuaryTemperatureError("usgs_daily_mean_must_stay_absent")
    if frame["eligible_as_approved_observations"].any():
        raise EstuaryTemperatureError("estuary_temperature_cannot_be_an_approved_observation")
    return frame


def _day_or_gap(row: dict | None, day: date, capture_start: date, captured_through: date) -> dict:
    if row is not None:
        return row
    reason, detail, _covering = absent_day_reason(day, [], capture_start, captured_through)
    return {
        "reason_code": reason,
        "reason_detail": detail,
        "value": None,
        "sensor_generation": sensor_generation(day) if reason not in {"beyond_capture", "absent_series"} else "",
        "units": "degrees_celsius",
        "source_sha256": "",
        "source_url": "",
        "retrieved_utc": "",
        "last_modified": "",
        "source_class": "",
    }


def absent_day_reason(
    day: date,
    spans: list[dict],
    capture_start: date,
    captured_through: date,
) -> tuple[str, str, list[dict]]:
    """Reason for a Pacific day that has no stored hourly sample."""
    manual = rejection_reason(day)
    if manual:
        return manual, "noaa_coops_114_manual_flag", []
    if spans and _pacific_day_in_no_data(day, spans):
        covering = _covering_spans(day, spans) + _covering_spans(day + timedelta(days=1), spans)
        return (
            "api_reported_no_data",
            "coops_datagetter_no_data_message_is_not_proof_observations_never_existed",
            _unique_spans(covering),
        )
    if capture_start <= day <= captured_through:
        detail = "no_hourly_sample_inside_requested_span"
        if _day_starts_after_both_notice_candidates(day):
            detail += ";unzoned_sensor_notice_does_not_establish_this_absence"
        return "internal_gap", detail, []
    if day < capture_start:
        return "absent_series", "before_capture_start", []
    return "beyond_capture", "after_last_captured_observation", []


def _pacific_day_in_no_data(day: date, spans: list[dict]) -> bool:
    """A Pacific day overlaps two GMT dates. Both must be inside a no-data response."""
    return bool(_covering_spans(day, spans)) and bool(_covering_spans(day + timedelta(days=1), spans))


def _covering_spans(day: date, spans: list[dict]) -> list[dict]:
    return [span for span in spans if _span_start(span) <= day <= _span_end(span)]


def _span_start(span: dict) -> date:
    return _as_date(span["start"])


def _span_end(span: dict) -> date:
    return _as_date(span["end"])


def _unique_spans(spans: list[dict]) -> list[dict]:
    found = []
    seen = set()
    for span in spans:
        key = (_span_start(span), _span_end(span), span.get("sha256", ""))
        if key in seen:
            continue
        seen.add(key)
        found.append(span)
    return found


def complete_daily_calendar(
    daily: pd.DataFrame,
    no_data_spans: list[dict],
    *,
    capture_start: date = CAPTURE_START,
    captured_through: date = CAPTURE_THROUGH,
) -> pd.DataFrame:
    """One row per Pacific day in the capture. Missing days stay null."""
    indexed = {}
    if daily is not None and not daily.empty:
        for record in daily.to_dict(orient="records"):
            day = _as_date(record["observation_date"])
            if day in indexed:
                raise EstuaryTemperatureError("duplicate_daily_key")
            record["observation_date"] = day.isoformat()
            indexed[day] = record
    rows = []
    day = capture_start
    while day <= captured_through:
        if day in indexed:
            rows.append(_annotate_partial_no_data(indexed[day], no_data_spans))
        else:
            rows.append(_absent_daily_row(day, no_data_spans, capture_start, captured_through))
        day += timedelta(days=1)
    return pd.DataFrame(rows, columns=DAILY_COLUMNS)


def _annotate_partial_no_data(record: dict, spans: list[dict]) -> dict:
    """Keep QC exclusion and an overlapping no-data response as separate facts."""
    if record.get("reason_code") != "qc_excluded" or not spans:
        return record
    day = _as_date(record["observation_date"])
    morning = _covering_spans(day, spans)
    evening = _covering_spans(day + timedelta(days=1), spans)
    if bool(morning) == bool(evening):
        return record
    covered = day if morning else day + timedelta(days=1)
    annotated = dict(record)
    annotated["reason_code"] = "qc_excluded_partial_day_inside_api_no_data_response"
    annotated["reason_detail"] = (
        "qc_excluded stored hours; "
        f"api_reported_no_data covers GMT {covered.isoformat()}"
    )
    annotated["value"] = None
    return annotated


def _absent_daily_row(day: date, spans: list[dict], capture_start: date, captured_through: date) -> dict:
    reason, detail, covering = absent_day_reason(day, spans, capture_start, captured_through)
    return {
        "observation_date": day.isoformat(),
        "station": STATION_ID,
        "sensor_generation": sensor_generation(day) if reason not in {"beyond_capture", "absent_series"} else "",
        "value": None,
        "units": "degrees_celsius",
        "reason_code": reason,
        "reason_detail": detail,
        "quality_flag": "not_applicable",
        "sample_count": 0,
        "usable_sample_count": 0,
        "distinct_local_hours": 0,
        "source_sha256": _join(span.get("sha256", "") for span in covering),
        "source_url": _join(span.get("url", "") for span in covering),
        "retrieved_utc": _join(span.get("retrieved_utc", "") for span in covering),
        "last_modified": "",
        "source_class": "coops_datagetter_no_data_message" if reason == "api_reported_no_data" else "",
        "manual_qc_file_covers_date": day <= MANUAL_REVIEW_LAST_DATE,
    }


def _feature_row(target, cutoff, start, end, days, day_rows, label) -> dict:
    reasons = [row["reason_code"] for row in day_rows]
    usable = [row for row in day_rows if row["reason_code"] in USABLE_REASONS and row["value"] is not None]
    generations = {_text(row.get("sensor_generation")) for row in usable if _text(row.get("sensor_generation"))}
    units = {_text(row.get("units")) for row in usable if _text(row.get("units"))}
    if len(units) > 1:
        raise EstuaryTemperatureError("unit_not_interchangeable")
    reason = _window_reason(reasons, generations)
    value = None
    detail = _join(row.get("reason_detail", "") for row in day_rows if row["reason_code"] == reason)
    if len(usable) == WINDOW_DAYS and reason == "observed":
        value = float(sum(float(row["value"]) for row in usable) / WINDOW_DAYS)
        detail = detail or "qc_accepted_complete_days"
    if any(day > MANUAL_REVIEW_LAST_DATE for day in days) and value is not None:
        detail = _join([detail, "manual_drift_review_ends_2023-10-10"])
    observation_dates = [day.isoformat() for day, row in zip(days, day_rows) if row["reason_code"] in USABLE_REASONS and value is not None]
    if value is not None and observation_dates != [day.isoformat() for day in days]:
        raise EstuaryTemperatureError("cutoff_leakage")
    if any(date.fromisoformat(item) >= cutoff for item in observation_dates):
        raise EstuaryTemperatureError("cutoff_leakage")
    return {
        "target_date": target.isoformat(),
        "target_year": target.year,
        "issue_cutoff_date": cutoff.isoformat(),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "window_day_count": WINDOW_DAYS,
        "complete_day_count": len(usable) if reason != "mixed_sensor_generation" else 0,
        "feature_id": FEATURE_ID,
        "station": STATION_ID,
        "sensor_generation": ",".join(sorted(generations)),
        "parameter_code": PRODUCT,
        "parameter_name": PARAMETER_NAME,
        "statistic_id": STATISTIC_ID,
        "statistic_name": STATISTIC_NAME,
        "units": "degrees_celsius",
        "timezone": "America/Los_Angeles",
        "time_basis": "coops_hourly_timestamp_gmt",
        "measurement_method": "coops_hourly_mean_of_qc_accepted_samples_on_a_complete_pacific_day",
        "window_aggregation": "unweighted_mean_of_complete_pacific_days",
        "value": value,
        "reason_code": reason,
        "reason_detail": detail,
        "quality_flag": "publication_unproven" if value is not None else "not_applicable",
        "day_reason_counts": _reason_counts(reasons),
        "absence_interpretation": "observed_value" if reason == "observed" else "missing_is_not_zero",
        "eligible_for_retrospective_research": value is not None and reason == "observed",
        "eligible_as_approved_observations": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "forecast_time_availability_verified": False,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "operational_asof_backtest": False,
        "observation_dates": ",".join(observation_dates),
        "source_sha256": _join(row.get("source_sha256", "") for row in day_rows),
        "source_url": _join(row.get("source_url", "") for row in day_rows),
        "retrieved_utc_min": _minmax(row.get("retrieved_utc", "") for row in day_rows)[0],
        "retrieved_utc_max": _minmax(row.get("retrieved_utc", "") for row in day_rows)[1],
        "last_modified_min": "",
        "last_modified_max": "",
        "source_class": "coops_hourly_water_temperature",
        "wdfw_chinook_retained_cpue": label.get("wdfw_chinook_retained_cpue"),
        "wdfw_august_reason": label.get("wdfw_august_reason", ""),
        "wdfw_label_in_research_rows": bool(label.get("wdfw_label_in_research_rows", False)),
        "table_version": TABLE_VERSION,
    }


def _window_reason(reasons: list[str], generations: set[str]) -> str:
    if len(generations) > 1:
        return "mixed_sensor_generation"
    if all(reason == "observed" for reason in reasons) and len(reasons) == WINDOW_DAYS:
        return "observed"
    for reason in WINDOW_REASON_PRIORITY:
        if reason in reasons:
            return reason
    raise EstuaryTemperatureError("window_reason_unrecognized")


def feature_schema() -> dict:
    return {
        "table_version": TABLE_VERSION,
        "role": "retrospective_research_estuary_temperature",
        "operational_asof_backtest": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "forecast_time_availability_verified": False,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "horizon_pacific_calendar_days": HORIZON_DAYS,
        "window_days": WINDOW_DAYS,
        "window_rule": (
            "For target date T the issue cutoff C is T minus 7 America/Los_Angeles "
            "calendar days. The window is T-14 through T-8. Estuary observations on "
            "C or T stay outside the feature."
        ),
        "station": STATION_ID,
        "sensor_id": SENSOR_ID,
        "sensor_depth": "13.712947 ft below MLLW on the current E1 sensor metadata",
        "measurement": "estuary_water_temperature",
        "distinct_from": [
            USGS_RIVER_TEMPERATURE_FEATURE,
            "ndbc:46029:WTMP:pacific_day_mean:complete_7d_mean",
            "ndbc:46243:WTMP:pacific_day_mean:complete_7d_mean",
            f"coops:{COMPARISON_STATION_ID}:E1:water_temperature",
        ],
        "statistic_id": STATISTIC_ID,
        "statistic_name": STATISTIC_NAME,
        "completeness_rule": (
            f"A Pacific-local day is complete when QC-accepted hourly samples cover "
            f"at least {MIN_COMPLETE_PACIFIC_HOURS} distinct America/Los_Angeles clock "
            f"hours and at least {int(MIN_COMPLETE_SPAN.total_seconds() // 3600)} hours "
            "from the first accepted sample to the last. The daily value is the "
            "unweighted mean of those accepted samples. It is not a USGS daily mean "
            "and it is not a published CO-OPS daily product."
        ),
        "documented_sensor_drift": {
            "start": DRIFT_RUN[0].isoformat(),
            "end": DRIFT_RUN[1].isoformat(),
            "source": "NOAA technical report NOS CO-OPS 114 manual_flag in 9439040_final_daily_flagged.csv",
            "narrative": "Report text says November 2007 to May 2014. The flag run ends 2014-05-14.",
        },
        "replacement_sensor_starts": REPLACEMENT_START.isoformat(),
        "dissemination_notice": NOTICE_LITERAL_MESSAGE,
        "notice_timezone_policy": notice_timezone_policy(),
        "manual_review_last_date": MANUAL_REVIEW_LAST_DATE.isoformat(),
        "missing_values": "null",
        "imputation": "none",
        "zero_fill": "none",
        "stations_spliced": False,
        "feature_id": FEATURE_ID,
        "preserved_environment_feature_table_sha256": PRESERVED_FEATURE_TABLE_SHA256,
        "api_no_data_message_is_not_proof_observations_never_existed": True,
        "qc_daily_product_role": "rejection_calendar_only",
        "six_minute_product_used_as_feature_values": False,
        "columns": list(TABLE_COLUMNS),
    }


def source_selection_document(selection: dict, sensors: dict) -> dict:
    return {
        "table_version": TABLE_VERSION,
        "selected_station": STATION_ID,
        "selected_name": STATION_NAME,
        "measurement": PARAMETER_NAME,
        "selection": selection,
        "astoria_sensor": _sensor_record(sensors.get("astoria"), STATION_ID),
        "longview_sensor": _sensor_record(sensors.get("longview"), COMPARISON_STATION_ID),
        "why_astoria": (
            "9439040 is the CO-OPS NWLON and Lower Columbia River PORTS tide station "
            "at 46.207306 N, 123.7683 W. Current metadata places water-temperature "
            "sensor E1 13.712947 ft below MLLW. That is estuary water at the river mouth."
        ),
        "why_not_longview": (
            "9440422 is an official CO-OPS water-temperature station at 46.1061 N, "
            "122.9542 W. Its E1 sensor is 7.844488 ft below MLLW and its status was "
            "enabled at retrieval. It is upstream of Astoria. Its water is not the "
            "Astoria estuary series, so none of its observations were downloaded or spliced."
        ),
        "why_not_a_third_station": (
            "The CO-OPS water-temperature station list has two stations inside the "
            "lower Columbia box used here: Astoria and Longview. Offshore buoys and "
            "the USGS river gauge are different measurements and stay in their own series."
        ),
        "rejected_periods": [
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "reason_code": reason,
            }
            for start, end, reason in EXPECTED_MANUAL_RUNS
        ],
        "current_disablement_does_not_reject_2014_through_august_2026": True,
        "gap_does_not_authorize_another_station": (
            "A CO-OPS response that contains no Astoria rows, and an Astoria hour "
            "rejected by the X,N,R flags, both stay null. Longview is upstream and "
            "its sensor depth is different. Those missing days are not filled from "
            "Longview, from the USGS river gauge, or from an offshore buoy."
        ),
        "historical_publication_availability": PUBLICATION_VINTAGE,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "catch_correlation_used": False,
    }


def _sensor_record(payload: dict | None, station: str) -> dict:
    if not payload:
        return {"station": station, "retrieved": False}
    matches = [
        item for item in payload.get("sensors", [])
        if item.get("name") == "Water Temperature" or item.get("sensorID") == SENSOR_ID
    ]
    sensor = matches[0] if matches else {}
    return {
        "station": station,
        "sensor_id": sensor.get("sensorID", ""),
        "dcp": sensor.get("dcp"),
        "status": sensor.get("status"),
        "elevation_ft_relative_to_datum": sensor.get("elevation"),
        "refdatum": sensor.get("refdatum", ""),
        "message": sensor.get("message", ""),
    }


def manual_runs_from_qc_frame(frame: pd.DataFrame) -> list[tuple[date, date, str]]:
    """Read manual_flag runs and fail closed if they are not the documented runs."""
    if list(frame.columns)[:5] != ["Date", "DAILY_WATER_TEMP", "residual", "manual_flag", "automated_flag"]:
        raise EstuaryTemperatureError("qc_file_columns_changed")
    if frame["automated_flag"].notna().any():
        raise EstuaryTemperatureError("unexpected_automated_flag")
    flags = set(frame["manual_flag"].dropna().unique())
    if flags - {1, 1.0}:
        raise EstuaryTemperatureError("unexpected_manual_flag_value")
    dates = pd.to_datetime(frame["Date"]).dt.date
    if dates.max() != MANUAL_REVIEW_LAST_DATE:
        raise EstuaryTemperatureError("manual_review_end_date_changed")
    flagged = [day for day, flag in zip(dates, frame["manual_flag"]) if pd.notna(flag) and float(flag) == 1.0]
    found = _consecutive_runs(flagged)
    expected = [(start, end) for start, end, _reason in EXPECTED_MANUAL_RUNS]
    if any(pair not in found for pair in expected):
        raise EstuaryTemperatureError("manual_flag_runs_do_not_match_the_documented_periods")
    required = set()
    for start, end, _reason in EXPECTED_MANUAL_RUNS:
        day = start
        while day <= end:
            if day >= CAPTURE_START:
                required.add(day)
            day += timedelta(days=1)
    flagged_in_capture = {day for day in flagged if day >= CAPTURE_START}
    if flagged_in_capture != required:
        raise EstuaryTemperatureError("manual_flags_inside_2014_2026_do_not_match_the_documented_periods")
    return list(EXPECTED_MANUAL_RUNS)


def _consecutive_runs(days: list[date]) -> list[tuple[date, date]]:
    if not days:
        return []
    ordered = sorted(days)
    runs = []
    start = previous = ordered[0]
    for day in ordered[1:]:
        if day == previous + timedelta(days=1):
            previous = day
            continue
        runs.append((start, previous))
        start = previous = day
    runs.append((start, previous))
    return runs


def _index_daily(daily: pd.DataFrame) -> dict[date, dict]:
    indexed = {}
    if daily is None or daily.empty:
        return indexed
    for record in daily.to_dict(orient="records"):
        day = _as_date(record["observation_date"])
        if day in indexed:
            raise EstuaryTemperatureError("duplicate_daily_key")
        record["observation_date"] = day
        indexed[day] = record
    return indexed


def _label_map(labels: pd.DataFrame | None) -> dict[str, dict]:
    if labels is None or labels.empty:
        return {}
    forbidden = [column for column in labels.columns if "encounter_cpue" in column or "odfw_" in column]
    if forbidden:
        raise EstuaryTemperatureError("odfw_encounter_cpue_must_stay_separate")
    mapped = {}
    for record in labels.to_dict(orient="records"):
        cpue = record.get("wdfw_chinook_retained_cpue")
        number = None if cpue is None or (isinstance(cpue, float) and math.isnan(cpue)) or _text(cpue) == "" else float(cpue)
        mapped[str(record["target_date"])] = {
            "wdfw_chinook_retained_cpue": number,
            "wdfw_august_reason": _text(record.get("wdfw_august_reason")),
            "wdfw_label_in_research_rows": bool(record.get("wdfw_label_in_research_rows", False)) and number is not None,
        }
    return mapped


def _as_date(value) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is not None or value.time() != datetime.min.time():
            raise EstuaryTemperatureError("expected_a_calendar_date")
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)[:10]
    return date.fromisoformat(text)


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _join(values) -> str:
    found = []
    for value in values:
        text = _text(value)
        if text and text not in found:
            found.append(text)
    return ",".join(found)


def _minmax(values) -> tuple[str, str]:
    found = sorted({_text(value) for value in values if _text(value)})
    if not found:
        return "", ""
    return found[0], found[-1]


def _reason_counts(reasons: list[str]) -> str:
    counts = {}
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
    return ";".join(f"{key}={counts[key]}" for key in sorted(counts))


def _require_host(url: str) -> None:
    from urllib.parse import urlparse
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise EstuaryTemperatureError(f"refusing_unapproved_host: {parsed.hostname}")


def fetch_bytes(url: str, *, timeout: float = 90, max_bytes: int = 40_000_000) -> tuple[int, dict, bytes]:
    _require_host(url)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,application/zip,application/pdf,*/*;q=0.1"})
    import truststore
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        with urlopen(request, timeout=timeout, context=context) as response:
            body = response.read(max_bytes + 1)
            status = int(getattr(response, "status", 200))
            headers = dict(response.headers.items())
    except HTTPError as exc:
        body = exc.read(max_bytes + 1)
        status = int(exc.code)
        headers = dict(exc.headers.items()) if exc.headers else {}
    if len(body) > max_bytes:
        raise EstuaryTemperatureError("response_exceeded_max_bytes")
    return status, headers, body


def _data_request_url(begin: str, end: str, interval: str) -> str:
    if interval not in {"h", "6"}:
        raise EstuaryTemperatureError("unsupported_interval")
    query = urlencode({
        "begin_date": begin,
        "end_date": end,
        "station": STATION_ID,
        "product": PRODUCT,
        "time_zone": "gmt",
        "units": "metric",
        "interval": interval,
        "format": "json",
        "application": "chrome-ai-estuary-temperature",
    })
    return f"{DATA_API}?{query}"


def data_url(start: date, end: date, interval: str = "h") -> str:
    """Historical archive request; retain the original fixed snapshot bound."""
    if end > CAPTURE_THROUGH or start < CAPTURE_START or start > end:
        raise EstuaryTemperatureError("refusing_future_temperature_request")
    return _data_request_url(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), interval)


def pacific_window_data_url(start: date, end: date, *, now_utc: datetime) -> str:
    """Cover complete Pacific dates in GMT without requesting future hours."""
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise EstuaryTemperatureError("clock_must_be_timezone_aware")
    if start < CAPTURE_START or start > end:
        raise EstuaryTemperatureError("refusing_future_temperature_request")
    begin = datetime(start.year, start.month, start.day, tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    following = end + timedelta(days=1)
    end_exclusive = datetime(following.year, following.month, following.day, tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    if end_exclusive > now_utc.astimezone(timezone.utc):
        raise EstuaryTemperatureError("refusing_future_temperature_request")
    end_inclusive = end_exclusive - timedelta(minutes=1)
    return _data_request_url(begin.strftime("%Y%m%d %H:%M"), end_inclusive.strftime("%Y%m%d %H:%M"), "h")


def api_no_data_message(payload: dict) -> str | None:
    """Return the CO-OPS no-data message. Any other error shape fails closed."""
    if not isinstance(payload, dict) or "error" not in payload:
        return None
    error = payload["error"]
    if not isinstance(error, dict):
        raise EstuaryTemperatureError("unrecognized_api_error")
    message = str(error.get("message", ""))
    if "No data was found" not in message:
        raise EstuaryTemperatureError("unrecognized_api_error")
    return message


def span_from_hourly_name(name: str) -> tuple[date, date]:
    parts = name.split("_")
    if len(parts) != 4 or parts[0] != STATION_ID or parts[3] != "hourly.json":
        raise EstuaryTemperatureError(f"hourly_filename_unrecognized: {name}")
    return date.fromisoformat(parts[1]), date.fromisoformat(parts[2])


def span_from_probe_name(name: str) -> tuple[date, date, str]:
    parts = name.split("_")
    if len(parts) != 4 or parts[0] != STATION_ID or not parts[3].endswith(".json"):
        raise EstuaryTemperatureError(f"probe_filename_unrecognized: {name}")
    interval = parts[3].replace(".json", "")
    if interval not in {"h", "6"}:
        raise EstuaryTemperatureError(f"probe_filename_unrecognized: {name}")
    return date.fromisoformat(parts[1]), date.fromisoformat(parts[2]), interval


def _dumps(payload) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True, default=_json_default) + "\n").encode("utf-8")


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def _write_retrieved(
    path: Path,
    body: bytes,
    *,
    url: str,
    retrieved_utc: str,
    status: int,
    headers: dict,
    interval: str = "h",
    timestamp_kind: str | None = None,
) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() != body:
        raise EstuaryTemperatureError(f"refusing_to_replace_captured_bytes: {path}")
    if not path.exists():
        path.write_bytes(body)
    sidecar = {
        "url": url,
        "retrieved_utc": retrieved_utc,
        "http_status": status,
        "date_header": headers.get("Date", headers.get("date", "")),
        "sha256": sha256_bytes(body),
        "bytes": len(body),
        "station": STATION_ID,
        "product": PRODUCT,
        "requested_units": "metric",
        "time_zone": "gmt",
        "interval": interval,
    }
    if timestamp_kind is not None:
        sidecar["retrieval_timestamp_kind"] = timestamp_kind
    side_path = path.with_suffix(path.suffix + ".meta.json")
    side_bytes = _dumps(sidecar)
    if side_path.exists() and side_path.read_bytes() != side_bytes:
        existing = json.loads(side_path.read_text())
        if existing.get("sha256") != sidecar["sha256"]:
            raise EstuaryTemperatureError(f"captured_sidecar_disagrees: {side_path}")
        sidecar = existing
    elif not side_path.exists():
        side_path.write_bytes(side_bytes)
    return sidecar


def capture_temperature(
    output_dir: Path,
    *,
    fetch=fetch_bytes,
    pause=time.sleep,
    min_interval: float = 1.0,
    clock=None,
) -> dict:
    """Download metadata and hourly Astoria observations. Reuse files already stored."""
    output_dir = Path(output_dir)
    metadata = output_dir / "metadata"
    hourly = output_dir / "hourly"
    def capture_time() -> str:
        now = clock() if clock else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.isoformat()

    # Preserve this return field's historical meaning as the batch start.
    retrieved = capture_time()
    stored = []
    metadata_urls = {
        "station_9439040.json": f"{MDAPI}/stations/9439040.json",
        "sensors_9439040.json": f"{MDAPI}/stations/9439040/sensors.json",
        "notices_9439040.json": f"{MDAPI}/stations/9439040/notices.json",
        "disclaimers_9439040.json": f"{MDAPI}/stations/9439040/disclaimers.json",
        "station_9440422.json": f"{MDAPI}/stations/9440422.json",
        "sensors_9440422.json": f"{MDAPI}/stations/9440422/sensors.json",
        "watertemp_stations.json": f"{MDAPI}/stations.json?type=watertemp",
        "noaa_70917_DS1.pdf": REPORT_PDF_URL,
        "daily_flagged_water_temperature_data.zip": QC_ZIP_URL,
    }
    for name, url in metadata_urls.items():
        path = metadata / name
        if path.exists():
            stored.append({"path": str(path), "sha256": sha256_file(path), "reused": True, "url": url})
            continue
        status, headers, body = fetch(url)
        if status != 200:
            raise EstuaryTemperatureError(f"metadata_request_failed: {name} {status}")
        sidecar = _write_retrieved(path, body, url=url, retrieved_utc=capture_time(), status=status, headers=headers, timestamp_kind="response_completed_utc")
        stored.append({**sidecar, "path": str(path), "reused": False})
        pause(min_interval)
    qc_csv = metadata / QC_MEMBER_SUFFIX
    if not qc_csv.exists():
        _extract_qc_csv(metadata / "daily_flagged_water_temperature_data.zip", qc_csv)
    for start, end in request_spans():
        name = f"9439040_{start.isoformat()}_{end.isoformat()}_hourly.json"
        path = hourly / name
        url = data_url(start, end)
        if path.exists():
            stored.append({"path": str(path), "sha256": sha256_file(path), "reused": True, "url": url})
            continue
        status, headers, body = fetch(url)
        if status != 200:
            raise EstuaryTemperatureError(f"hourly_request_failed: {name} {status}")
        sidecar = _write_retrieved(path, body, url=url, retrieved_utc=capture_time(), status=status, headers=headers, timestamp_kind="response_completed_utc")
        stored.append({**sidecar, "path": str(path), "reused": False})
        pause(min_interval)
    probes = _capture_gap_probes(output_dir, fetch=fetch, pause=pause, capture_time=capture_time)
    return {"files": stored, "probes": probes, "retrieved_utc": retrieved}


def _capture_gap_probes(output_dir: Path, *, fetch, pause, capture_time) -> list[dict]:
    """Store short confirmatory responses beside the half-year feature capture."""
    probe_dir = output_dir / "probes"
    stored = []
    for interval, start, end, purpose in GAP_PROBES:
        name = f"9439040_{start.isoformat()}_{end.isoformat()}_{interval}.json"
        path = probe_dir / name
        url = data_url(start, end, interval=interval)
        if path.exists():
            stored.append({
                "path": str(path),
                "sha256": sha256_file(path),
                "reused": True,
                "url": url,
                "purpose": purpose,
                "interval": interval,
            })
            continue
        status, headers, body = fetch(url)
        if status != 200:
            raise EstuaryTemperatureError(f"probe_request_failed: {name} {status}")
        sidecar = _write_retrieved(
            path, body, url=url, retrieved_utc=capture_time(), status=status, headers=headers, interval=interval,
            timestamp_kind="response_completed_utc",
        )
        stored.append({**sidecar, "path": str(path), "reused": False, "purpose": purpose})
        pause(1.0)
    return stored


def _extract_qc_csv(zip_path: Path, csv_path: Path) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        matches = [name for name in archive.namelist() if name.endswith(QC_MEMBER_SUFFIX)]
        if len(matches) != 1:
            raise EstuaryTemperatureError("qc_zip_does_not_contain_exactly_one_astoria_file")
        payload = archive.read(matches[0])
    csv_path.write_bytes(payload)


def load_captured_samples(output_dir: Path) -> tuple[list[dict], dict]:
    output_dir = Path(output_dir)
    qc_path = output_dir / "metadata" / QC_MEMBER_SUFFIX
    qc = pd.read_csv(qc_path)
    runs = manual_runs_from_qc_frame(qc)
    samples = []
    files = []
    no_data_spans = []
    for path in sorted((output_dir / "hourly").glob("9439040_*_hourly.json")):
        sidecar_path = path.with_suffix(path.suffix + ".meta.json")
        sidecar = json.loads(sidecar_path.read_text()) if sidecar_path.exists() else {}
        payload = json.loads(path.read_text())
        provenance = {
            "source_sha256": sidecar.get("sha256") or sha256_file(path),
            "source_url": sidecar.get("url", ""),
            "retrieved_utc": sidecar.get("retrieved_utc", ""),
        }
        message = api_no_data_message(payload)
        if message is not None:
            start, end = span_from_hourly_name(path.name)
            no_data_spans.append({
                "start": start,
                "end": end,
                "message": message,
                "sha256": provenance["source_sha256"],
                "url": provenance["source_url"],
                "retrieved_utc": provenance["retrieved_utc"],
                "filename": path.name,
            })
            files.append({**provenance, "samples": 0, "http_status": sidecar.get("http_status"), "api_message": message})
            continue
        parsed = samples_from_payload(payload, requested_units="metric", provenance=provenance)
        samples.extend(parsed)
        files.append({**provenance, "samples": len(parsed), "http_status": sidecar.get("http_status")})
    if len({item["timestamp_utc"] for item in samples}) != len(samples):
        raise EstuaryTemperatureError("duplicate_observation_timestamp")
    return samples, {
        "manual_runs": [(a.isoformat(), b.isoformat(), c) for a, b, c in runs],
        "files": files,
        "qc_sha256": sha256_file(qc_path),
        "no_data_spans": no_data_spans,
        "qc_daily_means_used_as_feature_values": False,
        "api_no_data_is_not_proof_observations_never_existed": True,
    }


def load_probe_notes(output_dir: Path, samples: list[dict]) -> list[dict]:
    """Read confirmatory responses. Their rows are not feature values."""
    notes = []
    stamps = [pd.Timestamp(item["timestamp_utc"]) for item in samples]
    purposes = {
        f"9439040_{start.isoformat()}_{end.isoformat()}_{interval}.json": purpose
        for interval, start, end, purpose in GAP_PROBES
    }
    for path in sorted((Path(output_dir) / "probes").glob("9439040_*.json")):
        if path.name.endswith(".meta.json"):
            continue
        sidecar_path = path.with_suffix(path.suffix + ".meta.json")
        sidecar = json.loads(sidecar_path.read_text()) if sidecar_path.exists() else {}
        payload = json.loads(path.read_text())
        start, end, interval = span_from_probe_name(path.name)
        message = api_no_data_message(payload)
        if message is None and payload.get("data"):
            station = str((payload.get("metadata") or {}).get("id", ""))
            if station != STATION_ID:
                raise EstuaryTemperatureError("probe_returned_another_station")
        notes.append({
            "filename": path.name,
            "purpose": purposes.get(path.name, ""),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "interval": interval,
            "sha256": sidecar.get("sha256") or sha256_file(path),
            "url": sidecar.get("url", ""),
            "retrieved_utc": sidecar.get("retrieved_utc", ""),
            "http_status": sidecar.get("http_status"),
            "api_message": message or "",
            "row_count": 0 if message else len(payload.get("data") or []),
            "overlaps_stored_hourly_samples": _span_overlaps_timestamps(start, end, stamps),
            "used_as_feature_values": False,
            "no_data_message_does_not_delete_stored_samples": True,
        })
    return notes


def _span_overlaps_timestamps(start: date, end: date, stamps: list[pd.Timestamp]) -> bool:
    if not stamps:
        return False
    begin = pd.Timestamp(datetime(start.year, start.month, start.day, tzinfo=timezone.utc))
    finish = pd.Timestamp(datetime(end.year, end.month, end.day, 23, 0, tzinfo=timezone.utc))
    return any(begin <= stamp <= finish for stamp in stamps)


def coverage_by_year(features: pd.DataFrame) -> list[dict]:
    """Usable August windows for every target date and for the research labels."""
    research = features.loc[features["wdfw_label_in_research_rows"].astype(bool)]
    rows = []
    for year, block in features.groupby("target_year", sort=True):
        research_block = research.loc[research["target_year"].eq(year)] if not research.empty else block.iloc[0:0]
        rows.append({
            "year": int(year),
            "august_dates": int(len(block)),
            "eligible_august_dates": int(block["eligible_for_retrospective_research"].sum()),
            "research_labels": int(len(research_block)),
            "eligible_research_labels": int(research_block["eligible_for_retrospective_research"].sum()) if len(research_block) else 0,
            "approved_observations": int(block["eligible_as_approved_observations"].sum()),
            "august_reason_counts": _count_reasons(block["reason_code"]),
            "research_reason_counts": _count_reasons(research_block["reason_code"]) if len(research_block) else {},
        })
    return rows


def _count_reasons(reasons) -> dict[str, int]:
    counts = {}
    for reason in reasons:
        text = _text(reason)
        counts[text] = counts.get(text, 0) + 1
    return {key: counts[key] for key in sorted(counts)}


def _assert_estuary_invariants(daily: pd.DataFrame, features: pd.DataFrame, eligibility: dict, river: dict) -> None:
    """Fail closed on splice, approval, denominator, and documented-rejection mistakes."""
    if eligibility["target_rows"] != 403 or eligibility["wdfw_research_label_rows"] != 328:
        raise EstuaryTemperatureError("august_denominator_changed")
    if int(river["eligible_for_retrospective_research"]) != 0:
        raise EstuaryTemperatureError("usgs_river_temperature_eligibility_changed")
    if features["station"].ne(STATION_ID).any() or features["feature_id"].ne(FEATURE_ID).any():
        raise EstuaryTemperatureError("feature_identity_changed")
    if features["eligible_as_approved_observations"].any():
        raise EstuaryTemperatureError("estuary_temperature_cannot_be_an_approved_observation")
    if COMPARISON_STATION_ID in set(features["station"]) or features["feature_id"].astype(str).str.contains(COMPARISON_STATION_ID).any():
        raise EstuaryTemperatureError("longview_was_spliced_into_the_feature")
    eligible = features.loc[features["eligible_for_retrospective_research"].astype(bool)]
    if not eligible.empty:
        if not eligible["sensor_generation"].eq(REPLACEMENT_GENERATION).all():
            raise EstuaryTemperatureError("eligible_window_uses_the_pre_replacement_sensor")
        if not eligible["quality_flag"].eq("publication_unproven").all():
            raise EstuaryTemperatureError("eligible_window_has_a_proven_publication_vintage")
    for day, reason in (
        ("2014-05-14", "documented_sensor_drift"),
        ("2017-01-10", "documented_manual_qc_rejection"),
        ("2017-12-01", "documented_manual_qc_rejection"),
    ):
        row = daily.loc[daily["observation_date"].eq(day)]
        if row.empty or row.iloc[0]["reason_code"] != reason or pd.notna(row.iloc[0]["value"]):
            raise EstuaryTemperatureError(f"documented_rejection_missing: {day}")
    replacement = daily.loc[daily["observation_date"].eq("2014-05-15")]
    if replacement.empty or replacement.iloc[0]["reason_code"] == "documented_sensor_drift":
        raise EstuaryTemperatureError("replacement_day_still_carries_the_drift_rejection")
    if replacement.iloc[0]["sensor_generation"] != REPLACEMENT_GENERATION:
        raise EstuaryTemperatureError("replacement_day_has_the_old_sensor_generation")


def run_estuary_audit(
    *,
    output_dir: Path,
    model_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
    ridge_path: Path,
    protected: list[Path],
    preserved_table: Path,
    preserved_report: Path,
    archive_dir: Path,
    recovery_dir: Path,
    daily_path: Path,
    table_path: Path,
    schema_path: Path,
    report_path: Path,
    selection_path: Path,
    reproduction_command: str,
    fetch=fetch_bytes,
    pause=time.sleep,
) -> dict:
    """Capture Astoria hourly temperature and build the research feature without refitting."""
    output_dir = Path(output_dir)
    protected = [Path(item) for item in protected]
    preserved_table = Path(preserved_table)
    preserved_report = Path(preserved_report)
    for folder in (output_dir, Path(daily_path).parent, Path(table_path).parent):
        assert_safe_output(folder, [archive_dir, recovery_dir, ridge_path, *protected])
    if sha256_file(ridge_path) != FROZEN_RIDGE_SHA256:
        raise EstuaryTemperatureError("frozen_ridge_sha256_mismatch_before")
    if sha256_file(preserved_table) != PRESERVED_FEATURE_TABLE_SHA256:
        raise EstuaryTemperatureError("preserved_feature_table_changed_before")
    archive_before = hash_directory_files(Path(archive_dir))
    recovery_before = hash_directory_files(Path(recovery_dir))
    protected_before = {str(path): sha256_file(path) for path in protected}
    preserved_report_before = sha256_file(preserved_report)
    capture = capture_temperature(output_dir, fetch=fetch, pause=pause)
    samples, capture_notes = load_captured_samples(output_dir)
    capture_notes["probes"] = load_probe_notes(output_dir, samples)
    if len(capture_notes["probes"]) != len(GAP_PROBES):
        raise EstuaryTemperatureError("confirmatory_probes_missing")
    capture_notes["six_minute_observations_used_as_feature_values"] = False
    daily = complete_daily_calendar(daily_from_samples(samples), capture_notes["no_data_spans"])
    labels, selection, lineage = load_wdfw_august_labels(model_dir, quality_dir, historical_dir)
    targets = [date.fromisoformat(item) for item in labels["target_date"]]
    features = features_from_daily(daily, targets, labels)
    eligibility = summarize_eligibility(features)
    stations = json.loads((output_dir / "metadata" / "watertemp_stations.json").read_text())
    chosen = select_lower_columbia_station(stations.get("stations", []))
    if not chosen["selected_station"] or chosen["selected_station"]["station"] != STATION_ID:
        raise EstuaryTemperatureError("astoria_missing_from_official_water_temperature_list")
    if chosen["longview_observations_downloaded"] or chosen["stations_spliced"]:
        raise EstuaryTemperatureError("stations_were_spliced")
    sensors = {
        "astoria": json.loads((output_dir / "metadata" / "sensors_9439040.json").read_text()),
        "longview": json.loads((output_dir / "metadata" / "sensors_9440422.json").read_text()),
    }
    rationale = source_selection_document(chosen, sensors)
    preserved = json.loads(preserved_report.read_text())
    river = next(item for item in preserved["by_feature"] if item["feature_id"] == USGS_RIVER_TEMPERATURE_FEATURE)
    _assert_estuary_invariants(daily, features, eligibility, river)
    archive_after = hash_directory_files(Path(archive_dir))
    recovery_after = hash_directory_files(Path(recovery_dir))
    frozen = verify_frozen_hashes(archive_before, archive_after, ridge_sha=sha256_file(ridge_path))
    frozen["recovery_capture_unchanged"] = recovery_before == recovery_after
    frozen["protected_files_unchanged"] = protected_before == {str(path): sha256_file(path) for path in protected}
    frozen["preserved_feature_table_unchanged"] = sha256_file(preserved_table) == PRESERVED_FEATURE_TABLE_SHA256
    frozen["preserved_eligibility_report_unchanged"] = sha256_file(preserved_report) == preserved_report_before
    if not all(frozen[key] for key in (
        "frozen_ridge_unchanged",
        "pinned_archive_unchanged",
        "recovery_capture_unchanged",
        "protected_files_unchanged",
        "preserved_feature_table_unchanged",
        "preserved_eligibility_report_unchanged",
    )):
        raise EstuaryTemperatureError("frozen_or_preserved_bytes_changed")
    report = {
        **eligibility,
        "table_version": TABLE_VERSION,
        "role": "retrospective_estuary_temperature_eligibility",
        "measurement": PARAMETER_NAME,
        "station": STATION_ID,
        "downloads": "coops_hourly_water_temperature_and_metadata",
        "future_requests": "none",
        "model_fit": "none",
        "catch_correlation_used": False,
        "stations_spliced": False,
        "usgs_daily_mean_river_temperature_feature": USGS_RIVER_TEMPERATURE_FEATURE,
        "usgs_daily_mean_river_temperature_eligible": river["eligible_for_retrospective_research"],
        "usgs_series_overwritten": False,
        "coverage_by_year": coverage_by_year(features),
        "coverage_improvement": {
            "new_measurement": PARAMETER_NAME,
            "feature_id": FEATURE_ID,
            "does_not_fill_feature": USGS_RIVER_TEMPERATURE_FEATURE,
            "usgs_daily_mean_river_temperature_eligible": river["eligible_for_retrospective_research"],
            "estuary_eligible_august_dates": eligibility["by_feature"][0]["eligible_for_retrospective_research"],
            "estuary_august_dates": eligibility["target_rows"],
            "estuary_eligible_research_labels": eligibility["by_feature"][0]["audited_wdfw_chinook_research_dates"]["eligible_for_retrospective_research"],
            "estuary_research_labels": eligibility["wdfw_research_label_rows"],
            "eligible_as_approved_observations": eligibility["by_feature"][0]["eligible_as_approved_observations"],
            "longview_observations_downloaded": False,
            "stations_spliced": False,
        },
        "wdfw_selection": selection,
        "wdfw_lineage_sha256": lineage,
        "capture_notes": capture_notes,
        "capture_files": capture["files"],
        "source_selection": rationale,
        "frozen": frozen,
        "schema": feature_schema(),
        "reproduction_command": reproduction_command,
        "preserved_environment_feature_table_sha256": PRESERVED_FEATURE_TABLE_SHA256,
        "daily_rows": int(len(daily)),
        "daily_reason_counts": _reason_counts(daily["reason_code"].tolist()) if not daily.empty else "",
    }
    daily_bytes = daily.to_csv(index=False, na_rep="").encode("utf-8")
    table_bytes = features.to_csv(index=False, na_rep="").encode("utf-8")
    report["daily_sha256"] = sha256_bytes(daily_bytes)
    report["table_sha256"] = sha256_bytes(table_bytes)
    outputs = {
        "daily": write_versioned(daily_path, daily_bytes),
        "table": write_versioned(table_path, table_bytes),
        "schema": write_versioned(schema_path, _dumps(feature_schema())),
        "selection": write_versioned(selection_path, _dumps(rationale)),
    }
    report["outputs"] = outputs
    outputs["report"] = write_versioned(report_path, _dumps(report))
    if sha256_file(ridge_path) != FROZEN_RIDGE_SHA256 or sha256_file(preserved_table) != PRESERVED_FEATURE_TABLE_SHA256:
        raise EstuaryTemperatureError("frozen_or_preserved_bytes_changed_after_write")
    return report


def _blank_text(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none"}:
        return ""
    return text


def _same_measurement(before: str, after: str) -> bool:
    left = _blank_text(before)
    right = _blank_text(after)
    if left == right:
        return True
    if not left or not right:
        return False
    return abs(float(left) - float(right)) <= 1e-9


def build_estuary_quality_revision(
    *,
    capture_dir: Path,
    model_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
    ridge_path: Path,
    protected: list[Path],
    predecessor_table: Path,
    predecessor_report: Path,
    predecessor_daily: Path,
    predecessor_schema: Path,
    predecessor_selection: Path,
    predecessor_eligibility: Path,
    archive_dir: Path,
    recovery_dir: Path,
    revision_dir: Path,
) -> dict:
    """Rebuild derived estuary products into a new revision. Captures stay read-only."""
    revision_dir = Path(revision_dir)
    revision_dir.mkdir(parents=True, exist_ok=True)
    capture_before = hash_directory_files(Path(capture_dir))
    archive_before = hash_directory_files(Path(archive_dir))
    recovery_before = hash_directory_files(Path(recovery_dir))
    protected_before = {str(path): sha256_file(path) for path in protected}
    ridge_before = sha256_file(ridge_path)

    def refuse_fetch(url: str):
        raise EstuaryTemperatureError(f"refusing_live_fetch: {url}")

    report = run_estuary_audit(
        output_dir=capture_dir,
        model_dir=model_dir,
        quality_dir=quality_dir,
        historical_dir=historical_dir,
        ridge_path=ridge_path,
        protected=protected,
        preserved_table=predecessor_table,
        preserved_report=predecessor_report,
        archive_dir=archive_dir,
        recovery_dir=recovery_dir,
        daily_path=revision_dir / "estuary_temperature_daily.csv",
        table_path=revision_dir / "estuary_temperature_feature_table.csv",
        schema_path=revision_dir / "estuary_temperature_schema.json",
        report_path=revision_dir / "estuary_temperature_eligibility.json",
        selection_path=revision_dir / "estuary_temperature_source_selection.json",
        reproduction_command="chrome_ai.estuary_temperature.build_estuary_quality_revision",
        fetch=refuse_fetch,
        pause=lambda _seconds: None,
    )
    capture_after = hash_directory_files(Path(capture_dir))
    archive_after = hash_directory_files(Path(archive_dir))
    recovery_after = hash_directory_files(Path(recovery_dir))
    protected_after = {str(path): sha256_file(path) for path in protected}
    if capture_before != capture_after or archive_before != archive_after or recovery_before != recovery_after:
        raise EstuaryTemperatureError("read_only_capture_changed_during_revision")
    if protected_before != protected_after or sha256_file(ridge_path) != ridge_before:
        raise EstuaryTemperatureError("frozen_or_protected_bytes_changed_during_revision")
    if sha256_file(predecessor_daily) != "010e2b88791c10cc1e754fa48087ebd5f954f20d381c10385d5cb5b810d5058e":
        raise EstuaryTemperatureError("predecessor_daily_bytes_changed")
    if sha256_file(predecessor_table) != PRESERVED_FEATURE_TABLE_SHA256:
        raise EstuaryTemperatureError("predecessor_environment_table_changed")
    before_daily = pd.read_csv(predecessor_daily)
    after_daily = pd.read_csv(revision_dir / "estuary_temperature_daily.csv")
    predecessor_feature = Path(predecessor_eligibility).parent / "estuary_temperature_feature_table.csv"
    before_features = pd.read_csv(predecessor_feature)
    after_features = pd.read_csv(revision_dir / "estuary_temperature_feature_table.csv")
    daily_changes = []
    daily_value_changes = []
    for before_row, after_row in zip(before_daily.to_dict("records"), after_daily.to_dict("records"), strict=True):
        if before_row["observation_date"] != after_row["observation_date"]:
            raise EstuaryTemperatureError("revision_daily_dates_diverged")
        if not _same_measurement(before_row["value"], after_row["value"]):
            daily_value_changes.append(before_row["observation_date"])
        if before_row["reason_code"] != after_row["reason_code"] or _blank_text(before_row["reason_detail"]) != _blank_text(after_row["reason_detail"]):
            daily_changes.append({
                "observation_date": before_row["observation_date"],
                "before_reason": before_row["reason_code"],
                "after_reason": after_row["reason_code"],
                "before_detail": _blank_text(before_row["reason_detail"]),
                "after_detail": _blank_text(after_row["reason_detail"]),
                "before_value": _blank_text(before_row["value"]),
                "after_value": _blank_text(after_row["value"]),
            })
    feature_value_changes = []
    feature_reason_changes = []
    feature_eligibility_changes = []
    for before_row, after_row in zip(before_features.to_dict("records"), after_features.to_dict("records"), strict=True):
        if before_row["target_date"] != after_row["target_date"]:
            raise EstuaryTemperatureError("revision_feature_dates_diverged")
        if not _same_measurement(before_row["value"], after_row["value"]):
            feature_value_changes.append(before_row["target_date"])
        if before_row["reason_code"] != after_row["reason_code"]:
            feature_reason_changes.append({
                "target_date": before_row["target_date"],
                "before": before_row["reason_code"],
                "after": after_row["reason_code"],
            })
        before_eligible = str(before_row["eligible_for_retrospective_research"]).strip().lower() == "true"
        after_eligible = str(after_row["eligible_for_retrospective_research"]).strip().lower() == "true"
        if before_eligible != after_eligible:
            feature_eligibility_changes.append(before_row["target_date"])
    manifest = {
        "revision": "estuary-temperature-quality-revision/2",
        "table_version": TABLE_VERSION,
        "reviewed_application": "036c7b43e1facbc719c7b9ffb75a7c4923621979",
        "independent_review": "e3482ff73da9a09f51ab93b503d07beec0b00243",
        "predecessor": {
            "daily_sha256": sha256_file(predecessor_daily),
            "feature_table_sha256": sha256_file(predecessor_feature),
            "schema_sha256": sha256_file(predecessor_schema),
            "source_selection_sha256": sha256_file(predecessor_selection),
            "eligibility_sha256": sha256_file(predecessor_eligibility),
            "environment_feature_table_sha256": sha256_file(predecessor_table),
        },
        "inputs_unchanged": True,
        "capture_file_count": len(capture_before),
        "capture_fingerprint_sha256": sha256_bytes(json.dumps(capture_before, sort_keys=True).encode("utf-8")),
        "archive_fingerprint_sha256": sha256_bytes(json.dumps(archive_before, sort_keys=True).encode("utf-8")),
        "recovery_fingerprint_sha256": sha256_bytes(json.dumps(recovery_before, sort_keys=True).encode("utf-8")),
        "frozen_ridge_sha256": ridge_before,
        "corrected_outputs": report["outputs"],
        "corrected_table_version": report["table_version"],
        "daily_value_changes": daily_value_changes,
        "daily_classification_changes": daily_changes,
        "august_feature_value_changes": feature_value_changes,
        "august_feature_reason_changes": feature_reason_changes,
        "august_feature_eligibility_changes": feature_eligibility_changes,
        "august_feature_values_unchanged": feature_value_changes == [],
        "august_feature_eligibility_unchanged": feature_eligibility_changes == [],
        "august_feature_reasons_unchanged": feature_reason_changes == [],
        "eligible_august_dates_before": int(before_features["eligible_for_retrospective_research"].map(
            lambda value: str(value).strip().lower() == "true"
        ).sum()),
        "eligible_august_dates_after": int(after_features["eligible_for_retrospective_research"].map(
            lambda value: str(value).strip().lower() == "true"
        ).sum()),
    }
    written = write_versioned(revision_dir / "before_after.json", _dumps(manifest))
    manifest["before_after_output"] = written
    return manifest


def main(argv: list[str] | None = None) -> int:
    import sys
    parser = argparse.ArgumentParser(description="Capture Astoria estuary water temperature and build the research feature.")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model-views-dir", type=Path, required=True)
    parser.add_argument("--quality-dir", type=Path, required=True)
    parser.add_argument("--historical-dir", type=Path, required=True)
    parser.add_argument("--ridge", type=Path, required=True)
    parser.add_argument("--protect", type=Path, action="append", required=True)
    parser.add_argument("--preserved-table", type=Path, required=True)
    parser.add_argument("--preserved-report", type=Path, required=True)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--recovery-dir", type=Path, required=True)
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--table", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--min-interval", type=float, default=1.0)
    args = parser.parse_args(argv)
    command = " ".join([
        sys.executable,
        "-m chrome_ai.estuary_temperature",
        f"--output-dir {args.output_dir.resolve()}",
        f"--model-views-dir {args.model_views_dir.resolve()}",
        f"--quality-dir {args.quality_dir.resolve()}",
        f"--historical-dir {args.historical_dir.resolve()}",
        f"--ridge {args.ridge.resolve()}",
        *[f"--protect {path.resolve()}" for path in args.protect],
        f"--preserved-table {args.preserved_table.resolve()}",
        f"--preserved-report {args.preserved_report.resolve()}",
        f"--archive-dir {args.archive_dir.resolve()}",
        f"--recovery-dir {args.recovery_dir.resolve()}",
        f"--daily {args.daily.resolve()}",
        f"--table {args.table.resolve()}",
        f"--schema {args.schema.resolve()}",
        f"--report {args.report.resolve()}",
        f"--selection {args.selection.resolve()}",
        f"--min-interval {args.min_interval}",
    ])
    report = run_estuary_audit(
        output_dir=args.output_dir,
        model_dir=args.model_views_dir,
        quality_dir=args.quality_dir,
        historical_dir=args.historical_dir,
        ridge_path=args.ridge,
        protected=args.protect,
        preserved_table=args.preserved_table,
        preserved_report=args.preserved_report,
        archive_dir=args.archive_dir,
        recovery_dir=args.recovery_dir,
        daily_path=args.daily,
        table_path=args.table,
        schema_path=args.schema,
        report_path=args.report,
        selection_path=args.selection,
        reproduction_command=command,
        pause=lambda seconds: time.sleep(args.min_interval if seconds else 0),
    )
    feature = report["by_feature"][0]
    print(
        f"table={TABLE_VERSION} rows={report['feature_rows']} "
        f"eligible={feature['eligible_for_retrospective_research']} "
        f"research_eligible={feature['audited_wdfw_chinook_research_dates']['eligible_for_retrospective_research']} "
        f"ridge_unchanged={report['frozen']['frozen_ridge_unchanged']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
