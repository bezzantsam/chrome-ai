"""Retrospective daily features from captured environmental observations.

For a target date T the issue cutoff is seven America/Los_Angeles calendar
days earlier. The feature window is the seven calendar days that end the day
before that cutoff. Incomplete days stay out of the mean. A value observed on
the cutoff day or the target day cannot enter the feature.

Retrieval time and USGS ``last_modified`` are archive metadata. They do not
show that a value was published at a past issuance. Every row is retrospective
research. Nothing here is an operational as-of backtest, a model fit, or an
approved forecast feature.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import json
import math
import re
import sys
from pathlib import Path

import pandas as pd

from .environment_archive import NDBC_STATIONS, USGS_SITE
from .environment_recovery import (
    FROZEN_RIDGE_SHA256,
    PARAMETER_SPECS,
    STATISTIC_NAMES,
    assert_safe_output,
    hash_directory_files,
    sha256_file,
    verify_frozen_hashes,
    write_versioned,
)
from .ndbc_history import SENSOR_UNITS, SENTINELS
from .shadow_forecast import LOCAL_TZ

TABLE_VERSION = "environment-feature-table/1"
HORIZON_DAYS = 7
WINDOW_DAYS = 7
MIN_COMPLETE_PACIFIC_HOURS = 18
MIN_COMPLETE_SPAN = timedelta(hours=17)
PUBLICATION_VINTAGE = "unproven_historical_vintage"
USABLE_REASONS = frozenset({"observed", "provisional_value"})
REASON_PRIORITY = (
    "unavailable_file",
    "beyond_capture",
    "sentinel_not_a_measurement",
    "incomplete_day",
    "internal_gap",
    "mixed_sensor_generation",
    "absent_series",
)
USGS_FEATURE_PAIRS = (
    ("00060", "00003"),
    ("00010", "00003"),
    ("63680", "00001"),
    ("63680", "00002"),
    ("63680", "00008"),
    ("63680", "00003"),
)
NDBC_SENSORS = ("WSPD", "WVHT", "WTMP")
NDBC_PARAMETER_NAMES = {
    "WSPD": "wind_speed",
    "WVHT": "significant_wave_height",
    "WTMP": "sea_surface_temperature",
}
ODFW_LABEL_MARKERS = ("encounter_cpue", "odfw_")
TABLE_COLUMNS = (
    "target_date",
    "target_year",
    "issue_cutoff_date",
    "window_start",
    "window_end",
    "window_day_count",
    "complete_day_count",
    "feature_id",
    "station",
    "sensor_generation",
    "parameter_code",
    "parameter_name",
    "statistic_id",
    "statistic_name",
    "units",
    "timezone",
    "time_basis",
    "measurement_method",
    "window_aggregation",
    "value",
    "reason_code",
    "reason_detail",
    "quality_flag",
    "day_reason_counts",
    "absence_interpretation",
    "eligible_for_retrospective_research",
    "eligible_as_approved_observations",
    "publication_vintage",
    "forecast_time_availability_verified",
    "approved_for_training",
    "approved_for_modeling",
    "operational_asof_backtest",
    "observation_dates",
    "source_sha256",
    "source_url",
    "retrieved_utc_min",
    "retrieved_utc_max",
    "last_modified_min",
    "last_modified_max",
    "source_class",
    "wdfw_chinook_retained_cpue",
    "wdfw_august_reason",
    "wdfw_label_in_research_rows",
    "table_version",
)
DATETIME_SPAN = re.compile(
    r"datetime=(\d{4}-\d{2}-\d{2})(?:%2F|/)(\d{4}-\d{2}-\d{2})"
)


class EnvironmentFeatureError(ValueError):
    """A feature row would hide a gap, mix sensors, or cross the cutoff."""


def issue_cutoff(target: date) -> date:
    """Pacific calendar date of the seven-day issuance, exactly T minus 7 days."""
    if not isinstance(target, date) or isinstance(target, datetime):
        raise EnvironmentFeatureError("target_must_be_a_calendar_date")
    return target - timedelta(days=HORIZON_DAYS)


def observation_window(target: date) -> tuple[date, date]:
    """Inclusive dates of the complete window. Both ends are before the cutoff."""
    cutoff = issue_cutoff(target)
    end = cutoff - timedelta(days=1)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    if not start <= end < cutoff < target:
        raise EnvironmentFeatureError("window_crosses_cutoff")
    if (end - start).days + 1 != WINDOW_DAYS:
        raise EnvironmentFeatureError("window_length")
    if end != target - timedelta(days=HORIZON_DAYS + 1):
        raise EnvironmentFeatureError("window_end_is_not_the_day_before_cutoff")
    return start, end


def pacific_calendar_date(timestamp) -> date:
    """Assign a timezone-aware instant to its America/Los_Angeles calendar date."""
    stamp = pd.Timestamp(timestamp)
    if stamp.tzinfo is None or stamp.tz is None:
        raise EnvironmentFeatureError("timestamp_must_be_timezone_aware")
    return stamp.tz_convert(LOCAL_TZ).date()


def feature_id(origin: str, station: str, parameter: str, statistic: str) -> str:
    return f"{origin}:{station}:{parameter}:{statistic}:complete_7d_mean"


def usgs_spec(parameter: str, statistic: str) -> dict:
    if parameter not in PARAMETER_SPECS or statistic not in STATISTIC_NAMES:
        raise EnvironmentFeatureError("unknown_usgs_series")
    spec = PARAMETER_SPECS[parameter]
    return {
        "feature_id": feature_id("usgs", USGS_SITE, parameter, statistic),
        "origin": "usgs",
        "station": USGS_SITE,
        "parameter_code": parameter,
        "parameter_name": spec["name"],
        "statistic_id": statistic,
        "statistic_name": STATISTIC_NAMES[statistic],
        "units": next(iter(spec["units"].values())),
        "timezone": "none_daily_calendar_date",
        "time_basis": "usgs_daily_calendar_date",
        "measurement_method": spec["method"],
        "window_aggregation": "unweighted_mean_of_daily_statistic",
        "sensor_field": "time_series_id",
    }


def ndbc_spec(station: str, sensor: str) -> dict:
    if station not in NDBC_STATIONS or sensor not in NDBC_SENSORS:
        raise EnvironmentFeatureError("unknown_ndbc_series")
    return {
        "feature_id": feature_id("ndbc", station, sensor, "pacific_day_mean"),
        "origin": "ndbc",
        "station": station,
        "parameter_code": sensor,
        "parameter_name": NDBC_PARAMETER_NAMES[sensor],
        "statistic_id": "pacific_day_mean",
        "statistic_name": "mean_of_complete_pacific_local_day",
        "units": SENSOR_UNITS[sensor],
        "timezone": "America/Los_Angeles",
        "time_basis": "ndbc_observation_timestamp_utc",
        "measurement_method": "ndbc_stdmet_mean_of_valid_samples_on_a_complete_pacific_day",
        "window_aggregation": "unweighted_mean_of_complete_pacific_days",
        "sensor_field": "stdmet",
    }


def contracted_specs() -> list[dict]:
    specs = [usgs_spec(code, statistic) for code, statistic in USGS_FEATURE_PAIRS]
    specs.extend(ndbc_spec(station, sensor) for station in NDBC_STATIONS for sensor in NDBC_SENSORS)
    return specs


def feature_schema() -> dict:
    return {
        "table_version": TABLE_VERSION,
        "role": "retrospective_research_daily_feature_table",
        "operational_asof_backtest": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "forecast_time_availability_verified": False,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "horizon_pacific_calendar_days": HORIZON_DAYS,
        "window_days": WINDOW_DAYS,
        "window_rule": (
            "For target date T the issue cutoff C is T minus 7 America/Los_Angeles "
            "calendar days. The window is C-7 through C-1 inclusive, which is T-14 "
            "through T-8. A day on C or T is outside the window. A window with any "
            "incomplete or missing day has a null feature value."
        ),
        "min_complete_pacific_hours": MIN_COMPLETE_PACIFIC_HOURS,
        "min_complete_span_hours": int(MIN_COMPLETE_SPAN.total_seconds() // 3600),
        "ndbc_complete_day": (
            "A Pacific-local day is complete when valid samples cover at least 18 "
            "distinct local clock hours and at least 17 hours from the first valid "
            "sample to the last. Fewer hours leave the daily value null."
        ),
        "usgs_complete_day": (
            "A USGS daily statistic is one calendar date with timezone "
            "none_daily_calendar_date. Instantaneous timestamps are not converted "
            "into that date."
        ),
        "turbidity_statistics_are_separate": ["00001", "00002", "00008", "00003"],
        "daily_mean_turbidity_is_not_built_from_min_max_or_median": True,
        "instantaneous_series_not_merged": True,
        "missing_values": "null",
        "imputation": "none",
        "zero_fill": "none",
        "http_404_policy": "http_404_is_not_proof_observations_never_existed",
        "wdfw_label_column": "wdfw_chinook_retained_cpue",
        "odfw_encounter_cpue": "excluded_from_this_table",
        "reason_codes": list(REASON_PRIORITY) + ["observed", "provisional_value"],
        "columns": list(TABLE_COLUMNS),
        "features_in_contract": [item["feature_id"] for item in contracted_specs()],
        "staged_sensors_not_aggregated": [
            "NDBC GST",
            "NDBC PRES",
            "NDBC ATMP",
            "NDBC DPD",
            "NDBC APD",
            "NDBC MWD",
            "NDBC WDIR",
            "NDBC DEWP",
            "USGS uv instantaneous",
            "USGS qw discrete samples",
        ],
    }


def _blank(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "none", "nat"} else text


def _calendar(value) -> date:
    """Normalize a date, Timestamp, or ISO day. A time-of-day is not a USGS day."""
    if isinstance(value, pd.Timestamp):
        if value.tzinfo is not None:
            raise EnvironmentFeatureError("expected_a_calendar_date")
        if value.hour or value.minute or value.second or value.microsecond:
            raise EnvironmentFeatureError("expected_a_calendar_date")
        return value.date()
    if isinstance(value, datetime):
        raise EnvironmentFeatureError("expected_a_calendar_date")
    if isinstance(value, date):
        return value
    text = _blank(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise EnvironmentFeatureError("expected_a_calendar_date")
    return date.fromisoformat(text)


def _as_date(value) -> date:
    return _calendar(value)


def _number(value) -> float | None:
    text = _blank(value)
    if text == "":
        return None
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _is_usgs_sentinel(value) -> bool:
    text = _blank(value).lower()
    if text in {"-999999", "eqp", "ice", "ssn", "dis", "mnt", "rat", "bkw", "***"}:
        return True
    number = _number(value)
    return number == -999999


def _is_ndbc_sentinel(sensor: str, value) -> bool:
    text = _blank(value).upper()
    if text in SENTINELS[sensor] or text in {"MM", "NA", "N/A", "-"}:
        return True
    number = _number(value)
    return number is not None and any(number == float(marker) for marker in SENTINELS[sensor])


def _join_unique(values) -> str:
    cleaned = sorted({_blank(value) for value in values if _blank(value)})
    return ",".join(cleaned)


def _minmax(values) -> tuple[str, str]:
    cleaned = sorted({_blank(value) for value in values if _blank(value)})
    if not cleaned:
        return "", ""
    return cleaned[0], cleaned[-1]


def _reason_counts(reasons: list[str]) -> str:
    counts = Counter(reasons)
    return ";".join(f"{key}={counts[key]}" for key in sorted(counts))


def _primary_reason(reasons: list[str]) -> str:
    present = set(reasons)
    for reason in REASON_PRIORITY:
        if reason in present:
            return reason
    if present <= USABLE_REASONS and "provisional_value" in present:
        return "provisional_value"
    if present == {"observed"}:
        return "observed"
    raise EnvironmentFeatureError(f"unclassified_day_reasons: {sorted(present)}")


def _empty_day(reason: str, detail: str) -> dict:
    return {
        "reason_code": reason,
        "reason_detail": detail,
        "value": None,
        "quality_flag": "not_applicable",
        "sensor_generation": "",
        "units": "",
        "source_sha256": "",
        "source_url": "",
        "retrieved_utc": "",
        "last_modified": "",
        "source_class": "",
        "valid_sample_count": 0,
        "distinct_pacific_hours": None,
    }


def usgs_daily_from_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize USGS daily rows. Instantaneous timestamps raise."""
    if frame.empty:
        return pd.DataFrame()
    rows = []
    seen: dict[tuple, dict] = {}
    for record in frame.to_dict(orient="records"):
        status = _blank(record.get("record_status")).lower()
        if status == "missing" and _blank(record.get("date")):
            raise EnvironmentFeatureError("dated_absence_row_needs_review")
        if status == "missing":
            continue
        time_basis = _blank(record.get("time_basis")) or "usgs_daily_calendar_date"
        time_raw = _blank(record.get("time_raw") or record.get("date"))
        if time_basis != "usgs_daily_calendar_date" or "T" in time_raw or _blank(record.get("timezone")) not in {"", "none_daily_calendar_date"}:
            raise EnvironmentFeatureError("instantaneous_not_merged")
        day = _as_date(record.get("date"))
        code = _blank(record.get("parameter_code"))
        statistic = _blank(record.get("statistic_id"))
        key = (_blank(record.get("station")) or USGS_SITE, code, statistic, day.isoformat())
        if key in seen:
            raise EnvironmentFeatureError("duplicate_daily_key")
        exclusion = _blank(record.get("exclusion_reason"))
        sentinel = _is_usgs_sentinel(record.get("value")) or _is_usgs_sentinel(record.get("value_raw"))
        if sentinel or exclusion == "sentinel_or_remark_not_a_measurement":
            built = _empty_day("sentinel_not_a_measurement", "sentinel_excluded")
        elif status == "valid":
            value = _number(record.get("value"))
            if value is None:
                raise EnvironmentFeatureError("valid_row_without_a_finite_value")
            built = _empty_day("observed", "complete_window")
            built["value"] = value
            built["quality_flag"] = "approved"
        elif status == "provisional":
            value = _number(record.get("value"))
            if value is None:
                raise EnvironmentFeatureError("provisional_row_without_a_finite_value")
            built = _empty_day("provisional_value", "contains_provisional_days")
            built["value"] = value
            built["quality_flag"] = "provisional"
        elif status == "rejected" and (sentinel or "sentinel" in exclusion):
            built = _empty_day("sentinel_not_a_measurement", "sentinel_excluded")
        elif status == "rejected":
            raise EnvironmentFeatureError(f"rejected_usgs_row_not_a_daily_value: {exclusion or 'unspecified'}")
        else:
            raise EnvironmentFeatureError(f"unknown_record_status: {status}")
        unit_name = _blank(record.get("unit_name"))
        raw_unit = _blank(record.get("unit_of_measure"))
        if built["value"] is not None:
            canonical = PARAMETER_SPECS[code]["units"].get(raw_unit, unit_name)
            expected = next(iter(PARAMETER_SPECS[code]["units"].values()))
            if canonical != expected:
                raise EnvironmentFeatureError("unit_not_interchangeable")
            built["units"] = expected
        built.update({
            "observation_date": day,
            "feature_id": feature_id("usgs", key[0], code, statistic),
            "station": key[0],
            "parameter_code": code,
            "parameter_name": PARAMETER_SPECS[code]["name"],
            "statistic_id": statistic,
            "statistic_name": STATISTIC_NAMES[statistic],
            "timezone": "none_daily_calendar_date",
            "time_basis": "usgs_daily_calendar_date",
            "measurement_method": PARAMETER_SPECS[code]["method"],
            "sensor_generation": _blank(record.get("time_series_id")),
            "source_sha256": _blank(record.get("source_sha256")),
            "source_url": _blank(record.get("source_url")),
            "retrieved_utc": _blank(record.get("retrieved_utc")),
            "last_modified": _blank(record.get("last_modified") or record.get("last_modified_utc")),
            "source_class": "usgs_daily",
            "valid_sample_count": 1 if built["value"] is not None else 0,
        })
        seen[key] = built
        rows.append(built)
    return pd.DataFrame(rows)


def ndbc_daily_from_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """Aggregate timezone-aware NDBC samples onto complete Pacific-local days."""
    if frame.empty:
        return pd.DataFrame()
    required = {"timestamp_utc", "station", "sensor", "value"}
    missing = required - set(frame.columns)
    if missing:
        raise EnvironmentFeatureError(f"ndbc_tidy_missing_fields: {sorted(missing)}")
    work = frame.copy()
    work["timestamp_utc"] = pd.to_datetime(work["timestamp_utc"], utc=True, format="ISO8601")
    if work["timestamp_utc"].isna().any():
        raise EnvironmentFeatureError("ndbc_timestamp_unparsed")
    if work.duplicated(["station", "sensor", "timestamp_utc"]).any():
        raise EnvironmentFeatureError("duplicate_observation_timestamp")
    work["sensor"] = work["sensor"].astype(str)
    unknown = sorted(set(work["sensor"]) - set(NDBC_SENSORS))
    if unknown:
        raise EnvironmentFeatureError(f"ndbc_sensor_not_in_feature_contract: {unknown}")
    work["numeric"] = pd.to_numeric(work["value"], errors="coerce")
    sentinel = pd.Series(False, index=work.index)
    text = work["value"].map(_blank).str.upper()
    for sensor in NDBC_SENSORS:
        mask = work["sensor"].eq(sensor)
        markers = {float(item) for item in SENTINELS[sensor]}
        labels = {item.upper() for item in SENTINELS[sensor]} | {"MM", "NA", "N/A", "-"}
        sentinel = sentinel | (mask & (work["numeric"].isin(markers) | text.isin(labels)))
    valid = work.loc[~sentinel & work["numeric"].notna()].copy()
    sentinel_only = work.loc[sentinel].copy()
    rows = []
    if not valid.empty:
        local = valid["timestamp_utc"].dt.tz_convert(LOCAL_TZ)
        valid["observation_date"] = local.dt.date
        valid["local_hour"] = local.dt.hour
        valid["local_stamp"] = local
        grouped = valid.groupby(["station", "sensor", "observation_date"], sort=True)
        summary = grouped["numeric"].agg(valid_sample_count="count", value="mean")
        summary["distinct_pacific_hours"] = grouped["local_hour"].nunique()
        summary["span"] = grouped["local_stamp"].max() - grouped["local_stamp"].min()
        for column in ("source_sha256", "source_url", "retrieved_utc", "last_modified", "source_class"):
            if column in valid.columns:
                summary[column] = grouped[column].agg(_join_unique)
            else:
                summary[column] = ""
        summary = summary.reset_index()
        for record in summary.to_dict(orient="records"):
            complete = (
                int(record["distinct_pacific_hours"]) >= MIN_COMPLETE_PACIFIC_HOURS
                and record["span"] >= MIN_COMPLETE_SPAN
            )
            if complete:
                built = _empty_day("observed", "complete_pacific_day")
                built["value"] = float(record["value"])
                built["quality_flag"] = "publication_unproven"
            else:
                built = _empty_day("incomplete_day", "partial_pacific_day")
            spec = ndbc_spec(str(record["station"]), str(record["sensor"]))
            built.update(_ndbc_identity(spec, record))
            built["valid_sample_count"] = int(record["valid_sample_count"])
            built["distinct_pacific_hours"] = int(record["distinct_pacific_hours"])
            rows.append(built)
    if not sentinel_only.empty:
        local = sentinel_only["timestamp_utc"].dt.tz_convert(LOCAL_TZ)
        sentinel_only["observation_date"] = local.dt.date
        present = {(row["station"], row["parameter_code"], row["observation_date"]) for row in rows}
        grouped = sentinel_only.groupby(["station", "sensor", "observation_date"], sort=True)
        summary = grouped.size().rename("sentinel_count").to_frame()
        for column in ("source_sha256", "source_url", "retrieved_utc", "last_modified", "source_class"):
            if column in sentinel_only.columns:
                summary[column] = grouped[column].agg(_join_unique)
            else:
                summary[column] = ""
        for record in summary.reset_index().to_dict(orient="records"):
            day = _calendar(record["observation_date"])
            key = (str(record["station"]), str(record["sensor"]), day)
            if key in present:
                continue
            spec = ndbc_spec(str(record["station"]), str(record["sensor"]))
            built = _empty_day("sentinel_not_a_measurement", "sentinel_excluded")
            record["observation_date"] = day
            built.update(_ndbc_identity(spec, record))
            rows.append(built)
    return pd.DataFrame(rows)


def _ndbc_identity(spec: dict, record: dict) -> dict:
    day = _calendar(record["observation_date"])
    return {
        "observation_date": day,
        "feature_id": spec["feature_id"],
        "station": spec["station"],
        "parameter_code": spec["parameter_code"],
        "parameter_name": spec["parameter_name"],
        "statistic_id": spec["statistic_id"],
        "statistic_name": spec["statistic_name"],
        "units": spec["units"] if record.get("value") is not None and spec else spec["units"],
        "timezone": spec["timezone"],
        "time_basis": spec["time_basis"],
        "measurement_method": spec["measurement_method"],
        "sensor_generation": "stdmet",
        "source_sha256": _blank(record.get("source_sha256")),
        "source_url": _blank(record.get("source_url")),
        "retrieved_utc": _blank(record.get("retrieved_utc")),
        "last_modified": _blank(record.get("last_modified")),
        "source_class": _blank(record.get("source_class")),
    }


def _coverage_dates(daily: pd.DataFrame, station: str) -> set[date]:
    if daily.empty or "station" not in daily:
        return set()
    return set(daily.loc[daily["station"].astype(str).eq(station), "observation_date"])


def meta_from_daily(
    daily: pd.DataFrame,
    spec: dict,
    *,
    captured_through: date,
    unavailable_dates: set[date] | None = None,
    evidence: list[dict] | None = None,
    presence: str | None = None,
    reason_detail: str = "",
    covered_dates: set[date] | None = None,
) -> dict:
    """Describe one series without filling dates the capture does not contain."""
    feature = spec["feature_id"]
    block = daily.loc[daily["feature_id"].eq(feature)].copy() if not daily.empty else daily
    usable = pd.DataFrame()
    if not block.empty:
        usable = block.loc[block["reason_code"].isin(USABLE_REASONS)]
    if presence is None:
        if not usable.empty:
            presence = "observed"
        elif block.empty:
            presence = "absent_series"
        else:
            presence = "observed"
    if presence not in {"observed", "absent_series"}:
        raise EnvironmentFeatureError("unknown_series_presence")
    first = min(_calendar(item) for item in usable["observation_date"]) if not usable.empty else None
    last = max(_calendar(item) for item in usable["observation_date"]) if not usable.empty else None
    generations = set()
    if not usable.empty:
        generations = {_blank(item) for item in usable["sensor_generation"] if _blank(item)}
    return {
        **spec,
        "presence": presence,
        "reason_detail": reason_detail,
        "first_observed": first,
        "last_observed": last,
        "captured_through": captured_through,
        "unavailable_dates": set(unavailable_dates or ()),
        "covered_dates": set(covered_dates if covered_dates is not None else _coverage_dates(daily, spec["station"])),
        "evidence": list(evidence or []),
        "sensor_generations": sorted(generations),
        "rows": block,
    }


def _classify_absent_day(meta: dict, day: date) -> dict:
    if meta["presence"] == "absent_series":
        detail = meta.get("reason_detail") or "series_not_published"
        return _empty_day("absent_series", detail)
    if day in meta["unavailable_dates"] and day not in meta["covered_dates"]:
        return _empty_day("unavailable_file", "http_404_not_proof_observations_never_existed")
    if day > meta["captured_through"]:
        detail = "after_last_captured_observation"
        if any(item["start"] <= day <= item["end"] and item.get("file_status") == "http_404" for item in meta["evidence"]):
            detail = "after_last_captured_observation_http_404_also_recorded"
        return _empty_day("beyond_capture", detail)
    first = meta["first_observed"]
    last = meta["last_observed"]
    if first is not None and day < first:
        return _empty_day("absent_series", "before_series_start")
    if first is not None and last is not None and first < day < last:
        return _empty_day("internal_gap", "inside_observed_span")
    if last is not None and day > last:
        return _empty_day("internal_gap", "covered_by_capture_without_a_valid_sample")
    return _empty_day("internal_gap", "no_row_for_calendar_day")


def _index_days(block: pd.DataFrame) -> dict[date, dict]:
    indexed: dict[date, dict] = {}
    if block is None or block.empty:
        return indexed
    for record in block.to_dict(orient="records"):
        day = _calendar(record["observation_date"])
        record["observation_date"] = day
        if day in indexed:
            raise EnvironmentFeatureError("duplicate_daily_key")
        indexed[day] = record
    return indexed


def _evidence_bits(meta: dict, start: date, end: date) -> tuple[str, str, str, str]:
    matches = [
        item for item in meta["evidence"]
        if item["start"] <= end and item["end"] >= start
    ]
    return (
        _join_unique(item.get("source_sha256", "") for item in matches),
        _join_unique(item.get("source_url", "") for item in matches),
        _join_unique(item.get("retrieved_utc", "") for item in matches),
        _join_unique(item.get("source_class", "") for item in matches),
    )


def _absence_interpretation(reason: str) -> str:
    if reason == "observed":
        return "observed_value"
    if reason == "provisional_value":
        return "provisional_value_kept"
    if reason == "unavailable_file":
        return "http_404_is_not_proof_observations_never_existed"
    return "missing_is_not_zero"


def build_feature_table(
    series: list[dict],
    targets: list[date],
    labels: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build one row per target date and contracted series."""
    label_map = _label_map(labels)
    built = []
    for target in targets:
        if not isinstance(target, date) or isinstance(target, datetime):
            raise EnvironmentFeatureError("target_must_be_a_calendar_date")
        cutoff = issue_cutoff(target)
        start, end = observation_window(target)
        days = [start + timedelta(days=offset) for offset in range(WINDOW_DAYS)]
        if days[-1] != end or target in days or cutoff in days or any(day >= cutoff for day in days):
            raise EnvironmentFeatureError("cutoff_leakage")
        label = label_map.get(target.isoformat(), {})
        for meta in series:
            indexed = meta.get("day_index")
            if indexed is None:
                indexed = _index_days(meta["rows"])
                meta["day_index"] = indexed
            day_rows = []
            for day in days:
                if day >= cutoff or day >= target:
                    raise EnvironmentFeatureError("cutoff_leakage")
                found = None if meta["presence"] == "absent_series" else indexed.get(day)
                day_rows.append(found if found is not None else _classify_absent_day(meta, day))
            reasons = [row["reason_code"] for row in day_rows]
            usable = [row for row in day_rows if row["reason_code"] in USABLE_REASONS and row["value"] is not None]
            generations = {_blank(row.get("sensor_generation")) for row in usable if _blank(row.get("sensor_generation"))}
            units = {_blank(row.get("units")) for row in usable if _blank(row.get("units"))}
            if len(units) > 1:
                raise EnvironmentFeatureError("unit_not_interchangeable")
            reason = _primary_reason(reasons)
            value = None
            quality = "not_applicable"
            detail = _join_unique(row.get("reason_detail", "") for row in day_rows if row["reason_code"] == reason)
            if len(usable) == WINDOW_DAYS and reason in USABLE_REASONS:
                if len(generations) > 1:
                    reason = "mixed_sensor_generation"
                    detail = "mixed_sensor_generation"
                else:
                    value = float(sum(float(row["value"]) for row in usable) / WINDOW_DAYS)
                    if reason == "provisional_value":
                        quality = "provisional"
                        detail = detail or "contains_provisional_days"
                    elif meta["origin"] == "ndbc":
                        quality = "publication_unproven"
                        detail = detail or "publication_time_unproven"
                    else:
                        quality = "approved"
                        detail = detail or "approved_daily_statistics"
            observation_dates = [
                day.isoformat() for day, row in zip(days, day_rows)
                if row["reason_code"] in USABLE_REASONS and value is not None
            ]
            if value is not None and observation_dates != [day.isoformat() for day in days]:
                raise EnvironmentFeatureError("cutoff_leakage")
            if any(date.fromisoformat(item) >= cutoff for item in observation_dates):
                raise EnvironmentFeatureError("cutoff_leakage")
            hashes = _join_unique(row.get("source_sha256", "") for row in day_rows)
            urls = _join_unique(row.get("source_url", "") for row in day_rows)
            retrieved = [row.get("retrieved_utc", "") for row in day_rows]
            modified = [row.get("last_modified", "") for row in day_rows]
            source_class = _join_unique(row.get("source_class", "") for row in day_rows)
            if not hashes:
                evidence_hash, evidence_url, evidence_retrieved, evidence_class = _evidence_bits(meta, start, end)
                hashes = evidence_hash
                urls = urls or evidence_url
                retrieved = retrieved or [evidence_retrieved]
                source_class = source_class or evidence_class
            retrieved_min, retrieved_max = _minmax(retrieved)
            modified_min, modified_max = _minmax(modified)
            generation = ",".join(sorted(generations))
            if reason == "absent_series" and not generation:
                generation = ""
            built.append({
                "target_date": target.isoformat(),
                "target_year": target.year,
                "issue_cutoff_date": cutoff.isoformat(),
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "window_day_count": WINDOW_DAYS,
                "complete_day_count": len(usable) if reason != "mixed_sensor_generation" else 0,
                "feature_id": meta["feature_id"],
                "station": meta["station"],
                "sensor_generation": generation,
                "parameter_code": meta["parameter_code"],
                "parameter_name": meta["parameter_name"],
                "statistic_id": meta["statistic_id"],
                "statistic_name": meta["statistic_name"],
                "units": meta["units"],
                "timezone": meta["timezone"],
                "time_basis": meta["time_basis"],
                "measurement_method": meta["measurement_method"],
                "window_aggregation": meta["window_aggregation"],
                "value": value,
                "reason_code": reason,
                "reason_detail": detail,
                "quality_flag": quality,
                "day_reason_counts": _reason_counts(reasons),
                "absence_interpretation": _absence_interpretation(reason),
                "eligible_for_retrospective_research": value is not None and reason in USABLE_REASONS,
                "eligible_as_approved_observations": value is not None and quality == "approved",
                "publication_vintage": PUBLICATION_VINTAGE,
                "forecast_time_availability_verified": False,
                "approved_for_training": False,
                "approved_for_modeling": False,
                "operational_asof_backtest": False,
                "observation_dates": ",".join(observation_dates),
                "source_sha256": hashes,
                "source_url": urls,
                "retrieved_utc_min": retrieved_min,
                "retrieved_utc_max": retrieved_max,
                "last_modified_min": modified_min,
                "last_modified_max": modified_max,
                "source_class": source_class,
                "wdfw_chinook_retained_cpue": label.get("wdfw_chinook_retained_cpue"),
                "wdfw_august_reason": label.get("wdfw_august_reason", ""),
                "wdfw_label_in_research_rows": bool(label.get("wdfw_label_in_research_rows", False)),
                "table_version": TABLE_VERSION,
            })
    result = pd.DataFrame(built, columns=list(TABLE_COLUMNS))
    _assert_no_cutoff_leakage(result)
    return result


def _assert_no_cutoff_leakage(frame: pd.DataFrame) -> None:
    for record in frame.to_dict(orient="records"):
        target = date.fromisoformat(record["target_date"])
        cutoff = date.fromisoformat(record["issue_cutoff_date"])
        start = date.fromisoformat(record["window_start"])
        end = date.fromisoformat(record["window_end"])
        if cutoff != issue_cutoff(target) or (start, end) != observation_window(target):
            raise EnvironmentFeatureError("cutoff_leakage")
        if end >= cutoff or cutoff >= target:
            raise EnvironmentFeatureError("cutoff_leakage")
        if not record["observation_dates"]:
            continue
        used = [date.fromisoformat(item) for item in str(record["observation_dates"]).split(",")]
        if target in used or cutoff in used or any(day >= cutoff or day > end or day < start for day in used):
            raise EnvironmentFeatureError("cutoff_leakage")


def _label_map(labels: pd.DataFrame | None) -> dict[str, dict]:
    if labels is None or labels.empty:
        return {}
    forbidden = [
        column for column in labels.columns
        if any(marker in column for marker in ODFW_LABEL_MARKERS)
    ]
    if forbidden:
        raise EnvironmentFeatureError("odfw_encounter_cpue_must_stay_separate: " + ",".join(forbidden))
    required = {"target_date", "wdfw_chinook_retained_cpue", "wdfw_august_reason", "wdfw_label_in_research_rows"}
    if not required.issubset(labels.columns):
        raise EnvironmentFeatureError("wdfw_label_columns_missing")
    if labels["target_date"].duplicated().any():
        raise EnvironmentFeatureError("duplicate_wdfw_label_date")
    mapped = {}
    for record in labels.to_dict(orient="records"):
        cpue = record["wdfw_chinook_retained_cpue"]
        number = None if cpue is None or (isinstance(cpue, float) and math.isnan(cpue)) or _blank(cpue) == "" else float(cpue)
        mapped[str(record["target_date"])] = {
            "wdfw_chinook_retained_cpue": number,
            "wdfw_august_reason": _blank(record["wdfw_august_reason"]),
            "wdfw_label_in_research_rows": bool(record["wdfw_label_in_research_rows"]),
        }
    return mapped


def summarize_eligibility(frame: pd.DataFrame) -> dict:
    """Count eligible rows and missingness by feature, station, and year."""
    if list(frame.columns) != list(TABLE_COLUMNS):
        raise EnvironmentFeatureError("feature_table_columns_changed")
    if frame.empty:
        raise EnvironmentFeatureError("feature_table_empty")
    if frame["operational_asof_backtest"].any() or frame["approved_for_training"].any() or frame["approved_for_modeling"].any():
        raise EnvironmentFeatureError("research_table_marked_operational")
    if frame["forecast_time_availability_verified"].any():
        raise EnvironmentFeatureError("publication_availability_marked_verified")
    if not frame["publication_vintage"].eq(PUBLICATION_VINTAGE).all():
        raise EnvironmentFeatureError("vintage_label_missing")
    features = []
    for feature, block in frame.groupby("feature_id", sort=True):
        features.append(_feature_summary(str(feature), block))
    stations = []
    for station, block in frame.groupby("station", sort=True):
        stations.append({
            "station": str(station),
            "feature_rows": int(len(block)),
            "eligible_for_retrospective_research": int(block["eligible_for_retrospective_research"].sum()),
            "eligible_as_approved_observations": int(block["eligible_as_approved_observations"].sum()),
            "reason_counts": _count_column(block["reason_code"]),
        })
    research = frame.loc[frame["wdfw_label_in_research_rows"].astype(bool)]
    return {
        "table_version": TABLE_VERSION,
        "role": "retrospective_research_feature_eligibility",
        "operational_asof_backtest": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "forecast_time_availability_verified": False,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "horizon_pacific_calendar_days": HORIZON_DAYS,
        "window_days": WINDOW_DAYS,
        "min_complete_pacific_hours": MIN_COMPLETE_PACIFIC_HOURS,
        "http_404_is_not_proof_observations_never_existed": True,
        "wdfw_retained_cpue_column": "wdfw_chinook_retained_cpue",
        "odfw_encounter_cpue_excluded": True,
        "target_rows": int(frame["target_date"].nunique()),
        "feature_rows": int(len(frame)),
        "wdfw_research_label_rows": int(research["target_date"].nunique()) if not research.empty else 0,
        "by_feature": features,
        "by_station": stations,
    }


def _count_column(series: pd.Series) -> dict[str, int]:
    return {str(key): int(value) for key, value in series.astype(str).value_counts().sort_index().items()}


def _feature_summary(feature: str, block: pd.DataFrame) -> dict:
    research = block.loc[block["wdfw_label_in_research_rows"].astype(bool)]
    by_year = []
    for year, year_block in block.groupby("target_year", sort=True):
        by_year.append({
            "year": int(year),
            "targets": int(len(year_block)),
            "eligible_for_retrospective_research": int(year_block["eligible_for_retrospective_research"].sum()),
            "eligible_as_approved_observations": int(year_block["eligible_as_approved_observations"].sum()),
            "provisional_eligible_rows": int(
                (year_block["eligible_for_retrospective_research"] & year_block["reason_code"].eq("provisional_value")).sum()
            ),
            "reason_counts": _count_column(year_block["reason_code"]),
        })
    return {
        "feature_id": feature,
        "station": str(block["station"].iloc[0]),
        "parameter_code": str(block["parameter_code"].iloc[0]),
        "statistic_id": str(block["statistic_id"].iloc[0]),
        "statistic_name": str(block["statistic_name"].iloc[0]),
        "units": str(block["units"].iloc[0]),
        "sensor_generation": _join_unique(block["sensor_generation"]),
        "targets": int(len(block)),
        "eligible_for_retrospective_research": int(block["eligible_for_retrospective_research"].sum()),
        "eligible_as_approved_observations": int(block["eligible_as_approved_observations"].sum()),
        "reason_counts": _count_column(block["reason_code"]),
        "by_year": by_year,
        "audited_wdfw_chinook_research_dates": {
            "dates": int(research["target_date"].nunique()) if not research.empty else 0,
            "eligible_for_retrospective_research": int(research["eligible_for_retrospective_research"].sum()) if not research.empty else 0,
            "eligible_as_approved_observations": int(research["eligible_as_approved_observations"].sum()) if not research.empty else 0,
            "reason_counts": _count_column(research["reason_code"]) if not research.empty else {},
        },
    }


def _read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _url_span(url: str) -> tuple[date, date] | None:
    match = DATETIME_SPAN.search(url)
    if not match:
        return None
    return date.fromisoformat(match.group(1)), date.fromisoformat(match.group(2))


def _evidence_from_frame(frame: pd.DataFrame, *, source_class: str, file_status: str = "captured") -> list[dict]:
    evidence = []
    if frame.empty:
        return evidence
    for (sha, url, retrieved), block in frame.groupby(
        ["source_sha256", "source_url", "retrieved_utc"], dropna=False, sort=True
    ):
        span = _url_span(_blank(url))
        dated = [date.fromisoformat(item) for item in block["date"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", _blank(item))]
        if span is None and dated:
            span = (min(dated), max(dated))
        if span is None:
            continue
        evidence.append({
            "start": span[0],
            "end": span[1],
            "source_sha256": _blank(sha),
            "source_url": _blank(url),
            "retrieved_utc": _blank(retrieved),
            "source_class": source_class,
            "file_status": file_status,
        })
    return evidence


def _load_usgs(recovery_dir: Path) -> tuple[pd.DataFrame, list[dict]]:
    paths = list((recovery_dir / "pinned_usgs").glob("usgs_14246900_*_observations.csv"))
    paths.extend(sorted((recovery_dir / "staged").glob("usgs_14246900_*.csv")))
    if not paths:
        raise EnvironmentFeatureError("usgs_capture_files_missing")
    frames = [_read_csv(path) for path in paths]
    raw = pd.concat(frames, ignore_index=True)
    if "station" in raw and not raw["station"].astype(str).eq(USGS_SITE).all():
        raise EnvironmentFeatureError("usgs_station_mismatch")
    daily = usgs_daily_from_rows(raw)
    evidence_by_feature: dict[str, list[dict]] = {}
    details: dict[str, str] = {}
    for spec in contracted_specs():
        if spec["origin"] != "usgs":
            continue
        mask = (
            raw["parameter_code"].eq(spec["parameter_code"])
            & raw["statistic_id"].eq(spec["statistic_id"])
        )
        block = raw.loc[mask]
        evidence_by_feature[spec["feature_id"]] = _evidence_from_frame(block, source_class="usgs_daily")
        reasons = {_blank(item) for item in block.get("exclusion_reason", []) if _blank(item)}
        if "no_daily_mean_published_in_requested_window" in reasons:
            details[spec["feature_id"]] = "series_not_published"
        elif reasons and block["record_status"].eq("missing").all():
            details[spec["feature_id"]] = "series_not_published_in_captured_response"
    return daily, [
        {"feature_id": spec["feature_id"], "evidence": evidence_by_feature.get(spec["feature_id"], []), "reason_detail": details.get(spec["feature_id"], "")}
        for spec in contracted_specs() if spec["origin"] == "usgs"
    ]


def _load_ndbc(archive_dir: Path, recovery_dir: Path) -> tuple[pd.DataFrame, dict]:
    frames = []
    evidence: dict[str, list[dict]] = {ndbc_spec(station, sensor)["feature_id"]: [] for station in NDBC_STATIONS for sensor in NDBC_SENSORS}
    for year in range(2014, 2026):
        audit = _read_audit_sources(archive_dir / f"environment_{year}_audit.json")
        for station in NDBC_STATIONS:
            path = archive_dir / f"ndbc_{station}_historical_{year}_observations.csv"
            if not path.is_file():
                raise EnvironmentFeatureError(f"pinned_ndbc_observations_missing: {path.name}")
            wide = _read_csv(path)
            source = audit[station]
            tidy = _melt_ndbc(wide, station=station, source=source)
            frames.append(tidy)
            span_start, span_end = date(year, 1, 1), date(year, 12, 31)
            for sensor in NDBC_SENSORS:
                evidence[ndbc_spec(station, sensor)["feature_id"]].append({
                    "start": span_start,
                    "end": span_end,
                    "source_sha256": source["source_sha256"],
                    "source_url": source["source_url"],
                    "retrieved_utc": source["retrieved_utc"],
                    "source_class": "qc_yearly",
                    "file_status": "captured",
                })
    for station in NDBC_STATIONS:
        path = recovery_dir / "staged" / f"ndbc_{station}_2026_observations.csv"
        if not path.is_file():
            raise EnvironmentFeatureError(f"recovered_ndbc_observations_missing: {path.name}")
        wide = _read_csv(path)
        tidy = _melt_ndbc(wide, station=station, source=None)
        frames.append(tidy)
        grouped = tidy.groupby(["source_sha256", "source_url", "retrieved_utc", "source_class"], dropna=False)
        for key, _block in grouped:
            sha, url, retrieved, source_class = key
            for sensor in NDBC_SENSORS:
                evidence[ndbc_spec(station, sensor)["feature_id"]].append({
                    "start": date(2026, 1, 1),
                    "end": date(2026, 12, 31),
                    "source_sha256": _blank(sha),
                    "source_url": _blank(url),
                    "retrieved_utc": _blank(retrieved),
                    "source_class": _blank(source_class),
                    "file_status": "captured",
                })
    markers = _ndbc_markers(recovery_dir)
    tidy_all = pd.concat(frames, ignore_index=True)
    daily = ndbc_daily_from_tidy(tidy_all)
    captured_through = {}
    for station, block in tidy_all.groupby("station"):
        stamps = pd.to_datetime(block["timestamp_utc"], utc=True, format="ISO8601").dt.tz_convert(LOCAL_TZ)
        captured_through[str(station)] = stamps.max().date()
    return daily, {"evidence": evidence, "captured_through": captured_through, "markers": markers}


def _read_audit_sources(path: Path) -> dict[str, dict]:
    payload = json.loads(path.read_text())
    sources = {}
    for station in NDBC_STATIONS:
        source = payload.get("sources", {}).get(f"ndbc_{station}_historical", {})
        if not source.get("sha256"):
            raise EnvironmentFeatureError(f"pinned_ndbc_source_hash_missing: {path.name} {station}")
        sources[station] = {
            "source_sha256": source["sha256"],
            "source_url": _blank(source.get("url")),
            "retrieved_utc": _blank(payload.get("retrieved_utc")),
            "source_class": "qc_yearly",
        }
    return sources


def _melt_ndbc(wide: pd.DataFrame, *, station: str, source: dict | None) -> pd.DataFrame:
    keep = [column for column in ("timestamp_utc", "source_sha256", "source_url", "retrieved_utc", "source_class", "last_modified") if column in wide.columns]
    melted = wide.melt(id_vars=keep, value_vars=list(NDBC_SENSORS), var_name="sensor", value_name="value")
    melted["station"] = station
    if source is not None:
        melted["source_sha256"] = source["source_sha256"]
        melted["source_url"] = source["source_url"]
        melted["retrieved_utc"] = source["retrieved_utc"]
        melted["source_class"] = source["source_class"]
    for column in ("source_sha256", "source_url", "retrieved_utc", "source_class", "last_modified"):
        if column not in melted:
            melted[column] = ""
    return melted


def _ndbc_markers(recovery_dir: Path) -> list[dict]:
    notes = []
    for path in sorted((recovery_dir / "markers").glob("ndbc_*.json")):
        payload = json.loads(path.read_text())
        notes.append({
            "key": payload.get("key", path.stem),
            "http_status": payload.get("http_status"),
            "status": payload.get("status"),
            "url": payload.get("url") or payload.get("urls"),
            "retrieved_utc": payload.get("retrieved_utc"),
            "interpretation": "http_404_is_not_proof_observations_never_existed",
        })
    return notes


def load_wdfw_august_labels(model_dir: Path, quality_dir: Path, historical_dir: Path) -> tuple[pd.DataFrame, dict, dict]:
    """Attach WDFW retained Chinook labels. ODFW encounter CPUE stays out."""
    from .provisional_eval import load_audited_views, select_audited_august

    view, qa, lineage = load_audited_views(model_dir, quality_dir, historical_dir)
    forbidden = [column for column in view.columns if any(marker in column for marker in ODFW_LABEL_MARKERS)]
    if forbidden:
        raise EnvironmentFeatureError("odfw_encounter_cpue_must_stay_separate")
    selected, selection = select_audited_august(view, qa, "chinook")
    labels = qa[["date", "chinook_reason"]].rename(
        columns={"date": "target_date", "chinook_reason": "wdfw_august_reason"}
    ).copy()
    labels["target_date"] = pd.to_datetime(labels["target_date"]).dt.strftime("%Y-%m-%d")
    parsed = pd.to_datetime(labels["target_date"])
    if (len(labels) != 13 * 31 or labels["target_date"].duplicated().any()
            or not parsed.dt.month.eq(8).all()
            or set(parsed.dt.year) != set(range(2014, 2027))):
        raise EnvironmentFeatureError("wdfw_august_audit_does_not_cover_2014_2026")
    if labels["wdfw_august_reason"].eq("").any() or labels["wdfw_august_reason"].isna().any():
        raise EnvironmentFeatureError("august_wdfw_reason_missing")
    retained = selected[["date", "chinook_cpue"]].rename(
        columns={"date": "target_date", "chinook_cpue": "wdfw_chinook_retained_cpue"}
    )
    labels = labels.merge(retained, on="target_date", how="left", validate="one_to_one")
    labels["wdfw_label_in_research_rows"] = labels["wdfw_chinook_retained_cpue"].notna()
    if labels["target_date"].duplicated().any():
        raise EnvironmentFeatureError("duplicate_wdfw_label_date")
    return labels, selection, lineage


def build_series_from_captures(archive_dir: Path, recovery_dir: Path) -> tuple[list[dict], dict]:
    usgs_daily, usgs_notes = _load_usgs(recovery_dir)
    ndbc_daily, ndbc_info = _load_ndbc(archive_dir, recovery_dir)
    daily = pd.concat([usgs_daily, ndbc_daily], ignore_index=True) if not usgs_daily.empty or not ndbc_daily.empty else pd.DataFrame()
    notes = {item["feature_id"]: item for item in usgs_notes}
    series = []
    for spec in contracted_specs():
        if spec["origin"] == "usgs":
            block = daily.loc[daily["feature_id"].eq(spec["feature_id"])] if not daily.empty else daily
            usable_dates = []
            if not block.empty:
                usable_dates = [_calendar(item) for item in block.loc[block["reason_code"].isin(USABLE_REASONS), "observation_date"]]
            captured_through = max(usable_dates) if usable_dates else date(2026, 11, 14)
            note = notes[spec["feature_id"]]
            presence = "observed" if usable_dates else "absent_series"
            series.append(meta_from_daily(
                daily,
                spec,
                captured_through=captured_through,
                evidence=note["evidence"],
                presence=presence,
                reason_detail=note["reason_detail"] or ("series_not_published" if presence == "absent_series" else ""),
            ))
        else:
            station_through = ndbc_info["captured_through"][spec["station"]]
            feature_daily = daily.loc[daily["feature_id"].eq(spec["feature_id"])] if not daily.empty else daily
            usable = feature_daily.loc[feature_daily["reason_code"].isin(USABLE_REASONS)] if not feature_daily.empty else feature_daily
            sentinel_days = (
                not feature_daily.empty
                and feature_daily["reason_code"].eq("sentinel_not_a_measurement").any()
            )
            presence = "observed" if not usable.empty or sentinel_days else "absent_series"
            detail = "source_does_not_observe" if presence == "absent_series" else ""
            series.append(meta_from_daily(
                daily,
                spec,
                captured_through=station_through,
                evidence=ndbc_info["evidence"][spec["feature_id"]],
                presence=presence,
                reason_detail=detail,
                covered_dates=set(feature_daily["observation_date"]) if not feature_daily.empty else set(),
            ))
    return series, {"ndbc_unavailable_files": ndbc_info["markers"], "daily_rows": int(len(daily))}


def run_feature_audit(
    *,
    archive_dir: Path,
    recovery_dir: Path,
    model_dir: Path,
    quality_dir: Path,
    historical_dir: Path,
    ridge_path: Path,
    protected: list[Path],
    table_path: Path,
    schema_path: Path,
    report_path: Path,
    reproduction_command: str,
) -> dict:
    archive_dir = Path(archive_dir)
    recovery_dir = Path(recovery_dir)
    outputs = [Path(table_path), Path(schema_path), Path(report_path)]
    for output in outputs:
        assert_safe_output(output.parent, [archive_dir, recovery_dir, ridge_path, *protected])
    archive_before = hash_directory_files(archive_dir)
    recovery_before = hash_directory_files(recovery_dir)
    ridge_before = sha256_file(ridge_path)
    if ridge_before != FROZEN_RIDGE_SHA256:
        raise EnvironmentFeatureError("frozen_ridge_sha256_mismatch_before_feature_table")
    protected_before = {str(path): sha256_file(path) for path in protected}
    series, capture_notes = build_series_from_captures(archive_dir, recovery_dir)
    labels, selection, lineage = load_wdfw_august_labels(model_dir, quality_dir, historical_dir)
    targets = [date.fromisoformat(item) for item in labels["target_date"]]
    features = build_feature_table(series, targets, labels)
    eligibility = summarize_eligibility(features)
    schema = feature_schema()
    archive_after = hash_directory_files(archive_dir)
    recovery_after = hash_directory_files(recovery_dir)
    ridge_after = sha256_file(ridge_path)
    protected_after = {str(path): sha256_file(path) for path in protected}
    frozen = verify_frozen_hashes(archive_before, archive_after, ridge_sha=ridge_after)
    frozen["frozen_ridge_sha256_before"] = ridge_before
    frozen["recovery_capture_unchanged"] = recovery_before == recovery_after
    frozen["protected_files_unchanged"] = protected_before == protected_after
    frozen["protected_file_mismatches"] = sorted(
        key for key in protected_before if protected_before.get(key) != protected_after.get(key)
    )
    if not frozen["pinned_archive_unchanged"] or not frozen["frozen_ridge_unchanged"]:
        raise EnvironmentFeatureError("frozen_hash_changed_during_feature_table")
    if not frozen["recovery_capture_unchanged"] or not frozen["protected_files_unchanged"]:
        raise EnvironmentFeatureError("captured_or_issuance_bytes_changed")
    report = {
        **eligibility,
        "generated_from": "captured_files_only",
        "downloads": "none",
        "future_requests": "none",
        "model_fit": "none",
        "wdfw_selection": selection,
        "wdfw_lineage_sha256": lineage,
        "capture_notes": capture_notes,
        "frozen": frozen,
        "schema": schema,
        "reproduction_command": reproduction_command,
        "table_sha256": "",
    }
    table_bytes = features.to_csv(index=False, na_rep="").encode("utf-8")
    schema_bytes = _dumps(schema)
    table_info = write_versioned(table_path, table_bytes)
    schema_info = write_versioned(schema_path, schema_bytes)
    report["table_sha256"] = table_info["sha256"]
    report["table_bytes"] = table_info["bytes"]
    report["schema_sha256"] = schema_info["sha256"]
    report["outputs"] = {"table": table_info, "schema": schema_info}
    report_info = write_versioned(report_path, _dumps(report))
    report["outputs"]["report"] = report_info
    if sha256_file(ridge_path) != FROZEN_RIDGE_SHA256:
        raise EnvironmentFeatureError("frozen_ridge_sha256_mismatch_after_write")
    return report


def _dumps(payload) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True, default=_json_default) + "\n").encode("utf-8")


def _json_default(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value)!r}")


def main(argv=None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--recovery-dir", type=Path, required=True)
    parser.add_argument("--model-views-dir", type=Path, required=True)
    parser.add_argument("--quality-dir", type=Path, required=True)
    parser.add_argument("--historical-dir", type=Path, required=True)
    parser.add_argument("--ridge", type=Path, required=True)
    parser.add_argument("--protect", type=Path, action="append", required=True)
    parser.add_argument("--table", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    command = " ".join([
        sys.executable,
        "-m chrome_ai.environment_feature_table",
        f"--archive-dir {args.archive_dir.resolve()}",
        f"--recovery-dir {args.recovery_dir.resolve()}",
        f"--model-views-dir {args.model_views_dir.resolve()}",
        f"--quality-dir {args.quality_dir.resolve()}",
        f"--historical-dir {args.historical_dir.resolve()}",
        f"--ridge {args.ridge.resolve()}",
        *[f"--protect {path.resolve()}" for path in args.protect],
        f"--table {args.table.resolve()}",
        f"--schema {args.schema.resolve()}",
        f"--report {args.report.resolve()}",
    ])
    report = run_feature_audit(
        archive_dir=args.archive_dir,
        recovery_dir=args.recovery_dir,
        model_dir=args.model_views_dir,
        quality_dir=args.quality_dir,
        historical_dir=args.historical_dir,
        ridge_path=args.ridge,
        protected=args.protect,
        table_path=args.table,
        schema_path=args.schema,
        report_path=args.report,
        reproduction_command=command,
    )
    print(
        f"table={TABLE_VERSION} rows={report['feature_rows']} "
        f"research_labels={report['wdfw_research_label_rows']} "
        f"ridge_unchanged={report['frozen']['frozen_ridge_unchanged']}"
    )
    if not report["frozen"]["frozen_ridge_unchanged"] or not report["frozen"]["protected_files_unchanged"]:
        raise SystemExit("frozen files changed")
    return report


if __name__ == "__main__":
    main()
