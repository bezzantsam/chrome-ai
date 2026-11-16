"""Independent forecast-window and daily-mean oracle.

Expected dates and means are computed here. This module does not import the
production window helpers or the vintage selector.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
HORIZON_DAYS = 7
WINDOW_DAYS = 7

# Acceptance reading of USGS sentinels. A sentinel is not a measurement and
# is not a zero.
USGS_SENTINELS = frozenset({"-999999", "eqp", "ice", "ssn", "dis", "mnt", "rat", "bkw", "***"})
USGS_UNIT_NAMES = {
    "ft^3/s": "cubic_feet_per_second",
    "ft3/s": "cubic_feet_per_second",
    "deg C": "degrees_celsius",
    "degC": "degrees_celsius",
    "FNU": "FNU",
    "_FNU": "FNU",
}


def issue_day(target: date) -> date:
    """America/Los_Angeles calendar day seven days before the forecast target."""
    return target - timedelta(days=HORIZON_DAYS)


def observation_bounds(target: date) -> tuple[date, date]:
    """Inclusive T-14 through T-8. Both ends are before the issue day."""
    end = issue_day(target) - timedelta(days=1)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    return start, end


def window_days(target: date) -> tuple[date, ...]:
    start, _end = observation_bounds(target)
    return tuple(start + timedelta(days=offset) for offset in range(WINDOW_DAYS))


def pacific_calendar_day(instant: datetime) -> date:
    """Pacific calendar date of an aware instant. A naive clock is refused."""
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("naive_or_ambiguous_instant")
    return instant.astimezone(PACIFIC).date()


def cutoff_is_issue_day(target: date, cutoff: datetime) -> bool:
    return pacific_calendar_day(cutoff) == issue_day(target)


def seven_day_mean(values: tuple[float | None, ...] | list[float | None]) -> float | None:
    """Unweighted mean of seven measurements. A gap or rejection is not a mean."""
    if len(values) != WINDOW_DAYS or any(item is None for item in values):
        return None
    return float(sum(float(item) for item in values) / WINDOW_DAYS)


def parse_instant(value: str | None) -> datetime | None:
    if value is None or value == "":
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("naive_or_ambiguous_instant")
    return parsed.astimezone(timezone.utc)


def instant_after_cutoff(instant: datetime | None, cutoff: datetime) -> bool:
    if instant is None:
        return False
    return instant.astimezone(timezone.utc) > cutoff.astimezone(timezone.utc)


def _usgs_measurement(raw) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if text.lower() in USGS_SENTINELS or text == "":
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if number == -999999:
        return None
    return number


def usgs_window_values(
    body: bytes,
    *,
    target: date,
    parameter_code: str,
    statistic_id: str,
) -> tuple[tuple[float | None, ...], str]:
    """Read one USGS daily series from raw FeatureCollection bytes.

    The seven returned positions follow T-14 through T-8. A day with no
    measurement is None. Feature order in the file is not trusted.
    """
    import json

    payload = json.loads(body)
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise ValueError("body_is_not_a_feature_collection")
    found: dict[date, tuple[float | None, str]] = {}
    unit_name = ""
    for feature in payload.get("features") or []:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            continue
        if str(properties.get("parameter_code") or "") != parameter_code:
            continue
        if str(properties.get("statistic_id") or "") != statistic_id:
            continue
        day_text = str(properties.get("time") or "")[:10]
        day = date.fromisoformat(day_text)
        measurement = _usgs_measurement(properties.get("value"))
        raw_unit = str(properties.get("unit_of_measure") or "")
        if measurement is not None:
            unit_name = USGS_UNIT_NAMES.get(raw_unit, raw_unit)
        if day in found:
            raise ValueError(f"duplicate_daily_key: {day.isoformat()}")
        found[day] = (measurement, str(properties.get("approval_status") or ""))
    values = []
    for day in window_days(target):
        values.append(found.get(day, (None, ""))[0])
    return tuple(values), unit_name


def ndbc_wtmp_window(raw: bytes, target: date) -> tuple[float | None, ...]:
    """Pacific-day means for WTMP. A day needs 18 hours spanning at least 17 hours.

    Fewer samples stay missing. They are not averaged with the hours that exist
    and they are not replaced with zero. The bytes are the realtime ``.txt``
    resource. A gzip member is an archive file and is not decoded here.
    """
    if raw.startswith(b"\x1f\x8b"):
        raise ValueError("gzip_member_is_an_archive_body_not_the_realtime_txt_resource")
    text = raw.decode("utf-8")
    raw_lines = [line for line in text.splitlines() if line.strip()]
    header = raw_lines[0].lstrip("#").split()
    wtmp_index = [item.upper() for item in header].index("WTMP")
    samples: dict[date, list[tuple[datetime, float]]] = {}
    for line in raw_lines[1:]:
        if line.lstrip().startswith("#"):
            continue
        parts = line.split()
        stamp = datetime(
            int(parts[0]),
            int(parts[1]),
            int(parts[2]),
            int(parts[3]),
            int(parts[4]),
            tzinfo=timezone.utc,
        )
        value = float(parts[wtmp_index])
        if value == 999.0:
            continue
        local = stamp.astimezone(PACIFIC)
        samples.setdefault(local.date(), []).append((local, value))
    window = []
    for day in window_days(target):
        rows = samples.get(day, [])
        hours = {item[0].hour for item in rows}
        if len(rows) < 2:
            window.append(None)
            continue
        span = max(item[0] for item in rows) - min(item[0] for item in rows)
        if len(hours) < 18 or span < timedelta(hours=17):
            window.append(None)
            continue
        window.append(float(sum(item[1] for item in rows) / len(rows)))
    return tuple(window)
