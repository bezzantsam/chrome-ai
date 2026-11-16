"""Expected estuary classifications for the repair acceptance.

This module does not import the production estuary classifier. Callers compare
its results with production output. A production result is never the expected
value.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
STATION = "9439040"
TABLE_VERSION = "estuary-temperature-feature-table/1"
ENVIRONMENT_TABLE_VERSION = "environment-feature-table/1"
CAPTURE_START = date(2014, 1, 1)
CAPTURE_THROUGH = date(2026, 11, 15)
NOTICE_LITERAL = "2026-10-08 23:00:00"
MIN_HOURS = 18
MIN_SPAN = timedelta(hours=17)
SENTINELS = {"", "-9999", "-999", "9999", "999", "mm", "nan", "none", "null"}
MANUAL_RUNS = (
    (date(2007, 11, 1), date(2014, 5, 14), "documented_sensor_drift"),
    (date(2017, 1, 10), date(2017, 2, 8), "documented_manual_qc_rejection"),
    (date(2017, 12, 1), date(2017, 12, 2), "documented_manual_qc_rejection"),
)


def notice_expectation() -> dict:
    """The sensor text has no offset. UTC and Pacific readings are assumptions."""
    if "Z" in NOTICE_LITERAL or "+" in NOTICE_LITERAL or NOTICE_LITERAL.endswith("UTC"):
        raise AssertionError("oracle literal unexpectedly carries an offset")
    naive = datetime(2026, 10, 8, 23, 0)
    if naive.tzinfo is not None:
        raise AssertionError("wall time was given a timezone")
    utc_reading = naive.replace(tzinfo=timezone.utc)
    pacific_reading = naive.replace(tzinfo=PACIFIC)
    return {
        "literal": NOTICE_LITERAL,
        "timestamp_has_explicit_offset": False,
        "status": "unproven",
        "candidates_are_source_facts": False,
        "utc_reading": utc_reading,
        "pacific_reading": pacific_reading,
        "earlier": min(utc_reading, pacific_reading),
        "later": max(utc_reading, pacific_reading),
    }


def gmt_dates_touched_by_pacific_day(day: date) -> tuple[date, date]:
    """GMT dates that a Pacific civil day actually overlaps.

    One endpoint date is not the whole Pacific day. The overlap is computed
    from the zone, including a day that changes offset.
    """
    start = datetime(day.year, day.month, day.day, tzinfo=PACIFIC)
    last = start + timedelta(days=1) - timedelta(seconds=1)
    return start.astimezone(timezone.utc).date(), last.astimezone(timezone.utc).date()


def _span_covers(day: date, spans: list[dict]) -> bool:
    for span in spans:
        if span["start"] <= day <= span["end"]:
            return True
    return False


def pacific_day_fully_inside_no_data(day: date, spans: list[dict]) -> bool:
    first, second = gmt_dates_touched_by_pacific_day(day)
    return _span_covers(first, spans) and _span_covers(second, spans)


def partial_no_data_gmt_date(day: date, spans: list[dict]) -> date | None:
    """The single covered GMT date when the Pacific day is only partly inside."""
    first, second = gmt_dates_touched_by_pacific_day(day)
    covered = [item for item in (first, second) if _span_covers(item, spans)]
    if len(covered) != 1:
        return None
    return covered[0]


def _manual(day: date) -> str:
    matches = [reason for start, end, reason in MANUAL_RUNS if start <= day <= end]
    if len(matches) > 1:
        raise AssertionError("overlapping manual runs")
    return matches[0] if matches else ""


def _qc(flag: str) -> str:
    raw = "" if flag is None else str(flag).strip()
    if raw == "":
        return "qc_flag_missing"
    parts = raw.split(",")
    if len(parts) != 3:
        return "qc_flag_unrecognized"
    try:
        flags = tuple(int(part) for part in parts)
    except ValueError:
        return "qc_flag_unrecognized"
    if any(item not in (0, 1) for item in flags):
        return "qc_flag_unrecognized"
    if any(item == 1 for item in flags):
        return "qc_excluded"
    return ""


def classify_sample(stamp: datetime, value: str, flag: str = "0,0,0") -> str:
    """Classify one aware sample without asking the production helper."""
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise AssertionError("sample timestamp needs an offset")
    notice = notice_expectation()
    if stamp.astimezone(timezone.utc) >= notice["earlier"]:
        return "dissemination_disabled"
    local_day = stamp.astimezone(PACIFIC).date()
    manual = _manual(local_day)
    if manual:
        return manual
    qc = _qc(flag)
    if qc:
        return qc
    text = "" if value is None else str(value).strip().lower()
    if text in SENTINELS:
        return "sentinel_not_a_measurement"
    try:
        float(value)
    except (TypeError, ValueError):
        return "sentinel_not_a_measurement"
    return "observed"


def _accepted(samples: list[dict]) -> list[tuple[datetime, float]]:
    accepted = []
    for sample in samples:
        if classify_sample(sample["stamp"], sample["value"], sample.get("flag", "0,0,0")) != "observed":
            continue
        accepted.append((sample["stamp"].astimezone(timezone.utc), float(sample["value"])))
    return accepted


def classify_present_day(day: date, samples: list[dict], spans: list[dict]) -> dict:
    """Expected row for a Pacific day that has stored samples."""
    reasons = [
        classify_sample(sample["stamp"], sample["value"], sample.get("flag", "0,0,0"))
        for sample in samples
    ]
    manual = _manual(day)
    accepted = _accepted(samples)
    if manual:
        reason, detail, value = manual, "noaa_coops_114_manual_flag", None
    elif not accepted:
        for candidate in (
            "dissemination_disabled",
            "qc_excluded",
            "qc_flag_missing",
            "qc_flag_unrecognized",
            "sentinel_not_a_measurement",
        ):
            if candidate in reasons:
                reason = candidate
                break
        else:
            reason = "sentinel_not_a_measurement"
        detail = reason
        value = None
    else:
        hours = {stamp.astimezone(PACIFIC).hour for stamp, _value in accepted}
        span = max(stamp for stamp, _value in accepted) - min(stamp for stamp, _value in accepted)
        if len(hours) < MIN_HOURS or span < MIN_SPAN:
            if "dissemination_disabled" in reasons:
                reason = "dissemination_disabled"
                detail = "disabled_hours_left_the_pacific_day_incomplete"
            else:
                reason = "incomplete_day"
                detail = "fewer_than_18_local_hours_or_shorter_than_17_hours"
            value = None
        else:
            reason = "observed"
            detail = "qc_accepted_hourly_mean"
            value = sum(item for _stamp, item in accepted) / len(accepted)
    covered = partial_no_data_gmt_date(day, spans)
    if reason == "qc_excluded" and covered is not None:
        reason = "qc_excluded_partial_day_inside_api_no_data_response"
        detail = f"qc_excluded stored hours; api_reported_no_data covers GMT {covered.isoformat()}"
        value = None
    return {"reason": reason, "detail": detail, "value": value, "sample_count": len(samples)}


def classify_empty_day(day: date, spans: list[dict]) -> dict:
    """Expected row when the Pacific day has no stored sample."""
    manual = _manual(day)
    if manual:
        reason, detail = manual, "noaa_coops_114_manual_flag"
    elif pacific_day_fully_inside_no_data(day, spans):
        reason = "api_reported_no_data"
        detail = "coops_datagetter_no_data_message_is_not_proof_observations_never_existed"
    elif CAPTURE_START <= day <= CAPTURE_THROUGH:
        reason = "internal_gap"
        detail = "no_hourly_sample_inside_requested_span"
        notice = notice_expectation()
        start = datetime(day.year, day.month, day.day, tzinfo=PACIFIC)
        if start >= notice["later"]:
            detail += ";unzoned_sensor_notice_does_not_establish_this_absence"
    elif day < CAPTURE_START:
        reason, detail = "absent_series", "before_capture_start"
    else:
        reason, detail = "beyond_capture", "after_last_captured_observation"
    return {"reason": reason, "detail": detail, "value": None, "sample_count": 0}
