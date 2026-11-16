"""Independent NDBC and CO-OPS expectations.

The numbers come from the fixture bytes, the documented sentinel tables, and
``America/Los_Angeles``. This module does not import the production parsers
and does not treat their output as the expected value.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from json import dumps, loads
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
PARSER_VERSION = "environment-recovery/1"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# NOAA stdmet field names. The canonical unit is the contract for that name.
# A units comment in the file is embedded metadata. It is not the contract string.
NDBC_UNITS = {
    "WDIR": "degrees_true",
    "WSPD": "m_per_s",
    "GST": "m_per_s",
    "WVHT": "meters",
    "DPD": "seconds",
    "APD": "seconds",
    "MWD": "degrees_true",
    "PRES": "hPa",
    "ATMP": "degrees_C",
    "WTMP": "degrees_C",
    "DEWP": "degrees_C",
}
NDBC_LIMITS = {
    "WDIR": (Decimal("0"), Decimal("360")),
    "WSPD": (Decimal("0"), Decimal("90")),
    "GST": (Decimal("0"), Decimal("110")),
    "WVHT": (Decimal("0"), Decimal("40")),
    "DPD": (Decimal("0"), Decimal("40")),
    "APD": (Decimal("0"), Decimal("40")),
    "MWD": (Decimal("0"), Decimal("360")),
    "PRES": (Decimal("850"), Decimal("1100")),
    "ATMP": (Decimal("-60"), Decimal("55")),
    "WTMP": (Decimal("-3"), Decimal("40")),
    "DEWP": (Decimal("-80"), Decimal("55")),
}
# Direction 99 is a real heading. It is intentionally absent here.
NDBC_SENTINELS = {
    "WDIR": {"999", "999.0", "-99"},
    "MWD": {"999", "999.0", "-99"},
    "WSPD": {"99", "99.0", "999", "999.0"},
    "GST": {"99", "99.0", "999", "999.0"},
    "WVHT": {"99", "99.0", "999", "999.0"},
    "DPD": {"99", "99.0", "999", "999.0"},
    "APD": {"99", "99.0", "999", "999.0"},
    "PRES": {"9999", "9999.0", "9999.00"},
    "ATMP": {"999", "999.0", "999.00"},
    "WTMP": {"999", "999.0", "999.00"},
    "DEWP": {"999", "999.0", "999.00"},
}
NDBC_NAMES = tuple(NDBC_UNITS)
NDBC_PARAMETER_NAMES = {
    "WSPD": "wind_speed",
    "WVHT": "significant_wave_height",
    "WTMP": "sea_surface_temperature",
}
TEXT_MISSING = {"MM", "NA", "N/A", "-", ""}
COMPLETE_HOURS = 18
COMPLETE_SPAN = timedelta(hours=17)

COOPS_SENTINELS = {"", "-9999", "-999", "9999", "999", "mm", "nan", "none", "null"}
CELSIUS_REQUESTS = {"metric", "celsius", "deg_c", "degc", "degrees_celsius", "degree_celsius"}
FAHRENHEIT_REQUESTS = {"english", "fahrenheit", "deg_f", "degf", "degrees_fahrenheit"}
MANUAL_RUNS = (
    (date(2007, 11, 1), date(2014, 5, 14), "documented_sensor_drift"),
    (date(2017, 1, 10), date(2017, 2, 8), "documented_manual_qc_rejection"),
    (date(2017, 12, 1), date(2017, 12, 2), "documented_manual_qc_rejection"),
)
REPLACEMENT_START = date(2014, 5, 15)
PRIOR_GENERATION = "E1-DCP1-1993-deployment"
REPLACEMENT_GENERATION = "E1-DCP1-replacement-2014-05-15"
NOTICE_UTC = datetime(2026, 10, 8, 23, 0, tzinfo=timezone.utc)
# The station notice text has no timezone. The exclusion instant above is the
# earlier candidate already fixed by the estuary repair. It is not a field of
# the hourly body.
REQUEST_KEYS_ABSENT_FROM_COOPS_BODY = (
    "product",
    "sensor",
    "sensor_id",
    "time_zone",
    "timezone",
    "units",
    "interval",
    "datum",
    "parser_version",
)
COOPS_STRINGS_ABSENT_FROM_BODY = (
    "water_temperature",
    "degrees_celsius",
    "manual_flag",
    "E1",
    "degrees_C",
    "parser_version",
)


class SourceFormatError(ValueError):
    """The fixture bytes are not the series the request asked to read."""


def pacific_date(instant: datetime) -> date:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise SourceFormatError("timestamp_missing_timezone")
    return instant.astimezone(PACIFIC).date()


def _decimal(token: str) -> Decimal:
    return Decimal(token)


def _mean(values: list[Decimal]) -> Decimal:
    if not values:
        raise SourceFormatError("mean_of_empty_samples")
    return sum(values, Decimal("0")) / Decimal(len(values))


def _embedded_unit_tokens(header: list[str], comment: str) -> dict[str, str]:
    """Read the units comment. A missing comment does not invent a contract unit."""
    if not comment:
        return {}
    names = [item.upper() for item in header[5:]]
    tokens = comment.lstrip("#").split()[5:]
    return {
        name: token
        for name, token in zip(names, tokens)
        if name in NDBC_UNITS
    }


def _ndbc_header(lines: list[str]) -> tuple[list[str], dict[str, int], str]:
    first = next((line for line in lines if line.strip()), "")
    header = first.lstrip("#").split()
    if len(header) < 5 or [item.upper() for item in header[:5]] != ["YY", "MM", "DD", "HH", "MM"]:
        raise SourceFormatError(f"unsupported_ndbc_date_header:{header[:5]}")
    names = [item.upper() for item in header[5:]]
    indices: dict[str, int] = {}
    for name in NDBC_NAMES:
        matches = [index for index, item in enumerate(names, 5) if item == name]
        if len(matches) != 1:
            raise SourceFormatError(f"missing_or_ambiguous_ndbc_field:{name}")
        indices[name] = matches[0]
    comment = ""
    for line in lines[1:]:
        if line.lstrip().startswith("#"):
            comment = line.strip()
            break
    return header, indices, comment


def _clean_ndbc(token: str, field: str) -> Decimal | None:
    text = token.strip().upper()
    if text in TEXT_MISSING or text in NDBC_SENTINELS[field]:
        return None
    try:
        value = _decimal(text)
    except Exception as exc:
        raise SourceFormatError(f"unrecognized_{field}:{token}") from exc
    if any(value == _decimal(marker) for marker in NDBC_SENTINELS[field]):
        return None
    low, high = NDBC_LIMITS[field]
    if value < low or value > high:
        raise SourceFormatError(f"out_of_range_{field}:{token}")
    return value


def parse_ndbc_text(text: str, *, station: str, year: int) -> dict:
    """Read one stdmet document. ``station`` and ``year`` come from the request."""
    if station not in {"46029", "46243"} or not 2014 <= year <= 2026:
        raise SourceFormatError("unknown_ndbc_station_or_year")
    lines = text.splitlines()
    header, indices, units_comment = _ndbc_header(lines)
    embedded_units = _embedded_unit_tokens(header, units_comment)
    required = max(indices.values()) + 1
    samples: list[dict] = []
    excluded: list[dict] = []
    data_rows = 0
    hard_error = ""
    try:
        for position, line in enumerate(lines[1:], start=2):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            values = line.split()
            if len(values) < required:
                raise SourceFormatError(f"truncated_row:{position}")
            try:
                yy = int(values[0])
                if yy < 100:
                    yy += 2000 if yy < 50 else 1900
                month, day, hour, minute = (int(item) for item in values[1:5])
                stamp = datetime(yy, month, day, hour, minute, tzinfo=timezone.utc)
            except (TypeError, ValueError) as exc:
                raise SourceFormatError(f"invalid_timestamp:{position}") from exc
            data_rows += 1
            if yy != year:
                allowed = (
                    station == "46029"
                    and yy == year - 1
                    and month == 12
                    and day == 31
                    and hour == 23
                    and minute == 50
                    and data_rows == 1
                )
                if allowed:
                    excluded.append({
                        "source_line": position,
                        "timestamp_utc": stamp.isoformat(),
                        "reason": "leading_prior_year_dec31_2350_utc",
                        "kept_as_measurement": False,
                    })
                    continue
                raise SourceFormatError(f"observation_outside_{year}:{position}")
            measured = {}
            for name, index in indices.items():
                measured[name] = {
                    "token": values[index],
                    "value": _clean_ndbc(values[index], name),
                }
            if any(sample["timestamp_utc"] == stamp for sample in samples):
                raise SourceFormatError(f"duplicate_timestamp:{position}")
            samples.append({
                "timestamp_utc": stamp,
                "pacific_date": pacific_date(stamp),
                "fields": measured,
            })
    except SourceFormatError as exc:
        hard_error = str(exc)
        samples = []
        if not str(exc).startswith("observation_outside_"):
            excluded = []
            raise
    days: dict[tuple[str, str], dict] = {}
    if not hard_error:
        grouped: dict[tuple[str, date], list[dict]] = {}
        for sample in samples:
            for field, item in sample["fields"].items():
                grouped.setdefault((field, sample["pacific_date"]), []).append({
                    "timestamp_utc": sample["timestamp_utc"],
                    "token": item["token"],
                    "value": item["value"],
                })
        for (field, day), rows in grouped.items():
            valid = [row for row in rows if row["value"] is not None]
            sentinels = [row for row in rows if row["value"] is None]
            if not valid:
                days[(field, day.isoformat())] = {
                    "status": "sentinel_not_a_measurement" if sentinels else "absent",
                    "value": None,
                    "partial_mean_not_emitted": None,
                    "valid_samples": 0,
                    "distinct_pacific_hours": 0,
                    "quality_flag": "not_applicable",
                }
                continue
            local = [row["timestamp_utc"].astimezone(PACIFIC) for row in valid]
            hours = {item.hour for item in local}
            span = max(local) - min(local)
            partial = _mean([row["value"] for row in valid])
            complete = len(hours) >= COMPLETE_HOURS and span >= COMPLETE_SPAN
            days[(field, day.isoformat())] = {
                "status": "observed" if complete else "incomplete_day",
                "value": partial if complete else None,
                "partial_mean_not_emitted": None if complete else partial,
                "valid_samples": len(valid),
                "distinct_pacific_hours": len(hours),
                "span_seconds": int(span.total_seconds()),
                "quality_flag": "publication_unproven" if complete else "not_applicable",
            }
    return {
        "family": "ndbc",
        "encoding": "stdmet_text",
        "station_request": station,
        "year_request": year,
        "station_in_body": station in text,
        "header_fields": header,
        "units_comment": units_comment,
        "contract_units": dict(NDBC_UNITS),
        "embedded_unit_tokens": embedded_units,
        "contract_unit_string_in_body": {
            name: unit in text for name, unit in NDBC_UNITS.items()
        },
        "samples": samples,
        "excluded_boundary": excluded,
        "source_data_rows": data_rows,
        "hard_error": hard_error,
        "days": days,
        "parser_version_in_body": PARSER_VERSION in text,
    }


def ndbc_week_mean(facts: dict, field: str, days: list[str]) -> dict:
    """Unweighted mean of complete Pacific days. One incomplete day nulls it."""
    selected = []
    for day in days:
        item = facts["days"].get((field, day))
        if item is None or item["status"] != "observed" or item["value"] is None:
            return {
                "value": None,
                "reason": "incomplete_window" if item and item["status"] == "incomplete_day" else "missing_day",
                "quality_flag": "not_applicable",
            }
        selected.append(item["value"])
    return {
        "value": _mean(selected),
        "reason": "observed",
        "quality_flag": "publication_unproven",
        "day_count": len(selected),
    }


def _manual_reason(day: date) -> str:
    matches = [reason for start, end, reason in MANUAL_RUNS if start <= day <= end]
    if len(matches) > 1:
        raise SourceFormatError("overlapping_manual_rejection_runs")
    return matches[0] if matches else ""


def sensor_generation(day: date) -> str:
    if day < REPLACEMENT_START:
        return PRIOR_GENERATION
    return REPLACEMENT_GENERATION


def celsius_from_request(token: str, requested_units: str) -> Decimal | None:
    """Convert with the request's unit. The hourly body does not carry that unit."""
    units = requested_units.strip().lower()
    text = "" if token is None else str(token).strip()
    if text.lower() in COOPS_SENTINELS:
        return None
    try:
        number = Decimal(text)
    except Exception:
        return None
    if units in CELSIUS_REQUESTS:
        return number
    if units in FAHRENHEIT_REQUESTS:
        return (number - Decimal("32")) * Decimal("5") / Decimal("9")
    raise SourceFormatError("unit_not_interchangeable")


def parse_qc_flag(token) -> str:
    raw = "" if token is None else str(token).strip()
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


def _coops_keys(payload: dict) -> set[str]:
    found: set[str] = set()
    if not isinstance(payload, dict):
        return found
    found.update(str(key) for key in payload)
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        found.update(str(key) for key in metadata)
    for item in payload.get("data") or []:
        if isinstance(item, dict):
            found.update(str(key) for key in item)
    return found


def _coops_absence(payload: dict) -> dict[str, bool]:
    text = dumps(payload, sort_keys=True)
    keys = _coops_keys(payload)
    absent = {name: name not in keys for name in REQUEST_KEYS_ABSENT_FROM_COOPS_BODY}
    absent.update({name: name not in text for name in COOPS_STRINGS_ABSENT_FROM_BODY})
    return absent


def parse_coops(payload: dict, *, request: dict) -> dict:
    """Read one CO-OPS payload. Product, sensor, and units come from ``request``."""
    absent = _coops_absence(payload)
    text = dumps(payload, sort_keys=True)
    if not isinstance(payload, dict):
        raise SourceFormatError("temperature_payload_must_be_an_object")
    if "error" in payload:
        error = payload["error"]
        if not isinstance(error, dict) or "No data was found" not in str(error.get("message", "")):
            raise SourceFormatError("unrecognized_api_error")
        return {
            "family": "coops",
            "hard_error": "",
            "reason": "api_reported_no_data",
            "value": None,
            "proof_observations_never_existed": False,
            "samples": [],
            "days": {},
            "body_station": "",
            "body_name": "",
            "request_fields_absent": absent,
            "station_in_body": False,
            "sensor_in_body": False,
            "unit_in_body": False,
            "product_in_body": False,
            "timezone_in_timestamp": False,
        }
    metadata = payload.get("metadata") or {}
    body_station = str(metadata.get("id", ""))
    body_name = str(metadata.get("name", ""))
    if body_station != request["station"]:
        return {
            "family": "coops",
            "hard_error": "refusing_to_splice_another_station",
            "reason": "body_station_is_not_the_request",
            "value": None,
            "samples": [],
            "days": {},
            "body_station": body_station,
            "body_name": body_name,
            "request_fields_absent": absent,
            "station_in_body": True,
            "sensor_in_body": "E1" in text,
            "unit_in_body": "degrees_celsius" in text,
            "product_in_body": "water_temperature" in text,
            "timezone_in_timestamp": False,
            "proof_observations_never_existed": False,
        }
    if body_name and body_name.lower() != "astoria":
        raise SourceFormatError("station_name_does_not_match_9439040")
    if request.get("timezone") != "gmt":
        raise SourceFormatError("coops_timestamp_offset_is_request_context")
    samples = []
    for item in payload.get("data") or []:
        raw_time = str(item.get("t", ""))
        if "Z" in raw_time or "+" in raw_time:
            raise SourceFormatError("body_timestamp_carries_an_offset")
        stamp = datetime.strptime(raw_time, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        day = pacific_date(stamp)
        celsius = celsius_from_request(item.get("v"), request["units"])
        flag_reason = parse_qc_flag(item.get("f"))
        manual = _manual_reason(day)
        if stamp >= NOTICE_UTC:
            reason = "dissemination_disabled"
        elif manual:
            reason = manual
        elif flag_reason:
            reason = flag_reason
        elif celsius is None:
            reason = "sentinel_not_a_measurement"
        else:
            reason = "observed"
        if any(sample["timestamp_utc"] == stamp for sample in samples):
            raise SourceFormatError("duplicate_observation_timestamp")
        samples.append({
            "timestamp_utc": stamp,
            "pacific_date": day,
            "source_token": "" if item.get("v") is None else str(item.get("v")),
            "flag_token": "" if item.get("f") is None else str(item.get("f")),
            "celsius": celsius if reason == "observed" else None,
            "rejected_celsius_not_emitted": None if reason == "observed" else celsius,
            "reason": reason,
            "sensor_generation": sensor_generation(day),
            "sensor_generation_in_body": sensor_generation(day) in text,
        })
    grouped: dict[date, list[dict]] = {}
    for sample in samples:
        grouped.setdefault(sample["pacific_date"], []).append(sample)
    days = {}
    for day, block in grouped.items():
        manual = _manual_reason(day)
        generations = {sample["sensor_generation"] for sample in block}
        observed = [sample for sample in block if sample["reason"] == "observed"]
        if len(generations) > 1:
            status, value, partial = "mixed_sensor_generation", None, None
            hours, usable = 0, 0
        elif manual:
            status, value, partial = manual, None, None
            hours, usable = 0, 0
        elif not observed:
            status = "sentinel_not_a_measurement"
            for candidate in (
                "dissemination_disabled",
                "qc_excluded",
                "qc_flag_missing",
                "qc_flag_unrecognized",
                "sentinel_not_a_measurement",
            ):
                if any(sample["reason"] == candidate for sample in block):
                    status = candidate
                    break
            value, partial, hours, usable = None, None, 0, 0
        else:
            local = [sample["timestamp_utc"].astimezone(PACIFIC) for sample in observed]
            hours = len({item.hour for item in local})
            span = max(local) - min(local)
            usable = len(observed)
            partial = _mean([sample["celsius"] for sample in observed])
            if hours < COMPLETE_HOURS or span < COMPLETE_SPAN:
                status = "incomplete_day"
                if any(sample["reason"] == "dissemination_disabled" for sample in block):
                    status = "dissemination_disabled"
                if day == pacific_date(NOTICE_UTC) and status == "incomplete_day":
                    status = "dissemination_disabled"
                value = None
            else:
                status, value = "observed", partial
                partial = None
        days[day.isoformat()] = {
            "status": status,
            "value": value,
            "partial_mean_not_emitted": partial,
            "valid_samples": usable,
            "distinct_pacific_hours": hours,
            "quality_flag": "publication_unproven" if status == "observed" else "not_applicable",
            "sensor_generation": sensor_generation(day),
            "sensor_generation_in_body": False,
            "manual_calendar_in_body": False,
        }
    return {
        "family": "coops",
        "hard_error": "",
        "reason": "",
        "value": None,
        "samples": samples,
        "days": days,
        "body_station": body_station,
        "body_name": body_name,
        "request_fields_absent": absent,
        "station_in_body": True,
        "sensor_in_body": False,
        "unit_in_body": False,
        "product_in_body": False,
        "timezone_in_timestamp": False,
        "proof_observations_never_existed": False,
    }


def coops_week_mean(facts: dict, days: list[str]) -> dict:
    selected = []
    for day in days:
        item = facts["days"].get(day)
        if item is None or item["status"] != "observed" or item["value"] is None:
            return {"value": None, "reason": "incomplete_window", "quality_flag": "not_applicable"}
        selected.append(item["value"])
    return {
        "value": _mean(selected),
        "reason": "observed",
        "quality_flag": "publication_unproven",
        "day_count": len(selected),
    }


def _ndbc_row(day: date, hour: int, **fields: str) -> str:
    stamp = datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC).astimezone(timezone.utc)
    defaults = {
        "WDIR": "180",
        "WSPD": "0.0",
        "GST": "1.0",
        "WVHT": "1.2",
        "DPD": "10",
        "APD": "6.0",
        "MWD": "200",
        "PRES": "1013.0",
        "ATMP": "14.0",
        "WTMP": "11.0",
        "DEWP": "9.0",
        "VIS": "99.0",
        "PTDY": "99.00",
        "TIDE": "99.00",
    }
    defaults.update(fields)
    order = (
        "WDIR", "WSPD", "GST", "WVHT", "DPD", "APD", "MWD", "PRES",
        "ATMP", "WTMP", "DEWP", "VIS", "PTDY", "TIDE",
    )
    head = (
        f"{stamp.year:04d} {stamp.month:02d} {stamp.day:02d} "
        f"{stamp.hour:02d} {stamp.minute:02d}"
    )
    return head + " " + " ".join(defaults[name] for name in order)


NDBC_HEADER = (
    "#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP VIS PTDY TIDE\n"
    "#yr mo dy hr mn degT m/s m/s m sec sec degT hPa degC degC degC nmi hPa ft\n"
)
SENTINEL_FIELDS = {
    "WDIR": "999",
    "WSPD": "99.0",
    "GST": "99.0",
    "WVHT": "99.00",
    "DPD": "99",
    "APD": "99.0",
    "MWD": "999",
    "PRES": "9999.0",
    "ATMP": "999.0",
    "WTMP": "999.0",
    "DEWP": "999.0",
    "VIS": "99.0",
    "PTDY": "99.00",
    "TIDE": "99.00",
}


def _ndbc_document(rows: list[str]) -> str:
    return NDBC_HEADER + "\n".join(rows) + "\n"


def _complete_ndbc_day(day: date, wtmp: str) -> list[str]:
    rows = []
    for hour in range(18):
        rows.append(_ndbc_row(
            day,
            hour,
            WDIR="99" if hour == 0 else "180",
            WSPD="0.0",
            WVHT="1.2",
            WTMP=wtmp,
        ))
    return rows


def _coops_hour(day: date, hour: int, value: str, flag: str = "0,0,0") -> dict:
    stamp = datetime(day.year, day.month, day.day, hour, tzinfo=PACIFIC).astimezone(timezone.utc)
    return {"f": flag, "t": stamp.strftime("%Y-%m-%d %H:%M"), "v": value}


def _coops_document(
    rows: list[dict],
    *,
    station: str = "9439040",
    name: str = "Astoria",
    lat: str = "46.2073",
    lon: str = "-123.7683",
) -> dict:
    return {
        "data": rows,
        "metadata": {"id": station, "lat": lat, "lon": lon, "name": name},
    }


def _complete_coops_day(day: date, value: str, flag: str = "0,0,0") -> list[dict]:
    return [_coops_hour(day, hour, value, flag) for hour in range(18)]


def _json_bytes(payload: dict) -> bytes:
    return (dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def build_fixture_bytes() -> dict[str, bytes]:
    """Explicit synthetic bodies. These are not NOAA downloads."""
    complete_rows = _complete_ndbc_day(date(2026, 8, 1), "10.0")
    for hour in range(9, 18):
        complete_rows[hour] = _ndbc_row(
            date(2026, 8, 1), hour, WDIR="180", WSPD="0.0", WVHT="1.2", WTMP="12.0",
        )
    complete_rows.append(_ndbc_row(date(2026, 8, 1), 18, **SENTINEL_FIELDS))
    complete_rows.append(_ndbc_row(
        date(2026, 8, 1),
        19,
        WDIR="MM", WSPD="MM", GST="MM", WVHT="MM", DPD="MM", APD="MM",
        MWD="MM", PRES="MM", ATMP="MM", WTMP="MM", DEWP="MM",
    ))
    incomplete = [
        _ndbc_row(date(2026, 8, 2), hour, WTMP=str(20 + hour), WSPD="1.0", WVHT="2.0")
        for hour in range(5)
    ]
    boundary = [
        "2013 12 31 23 50 180 1.0 1.0 1.0 10 6.0 200 1013.0 9.0 8.0 7.0 99.0 99.00 99.00",
        "2014 01 01 00 00 180 1.0 1.0 1.0 10 6.0 200 1013.0 9.0 10.5 7.0 99.0 99.00 99.00",
    ]
    dst = [
        "2026 03 08 07 30 180 1.0 1.0 1.0 10 6.0 200 1013.0 9.0 7.5 7.0 99.0 99.00 99.00",
        "2026 03 08 10 30 180 1.0 1.0 1.0 10 6.0 200 1013.0 9.0 8.5 7.0 99.0 99.00 99.00",
    ]
    week_rows = []
    for offset, value in enumerate(("10.0", "12.0", "14.0", "16.0", "18.0", "20.0", "22.0")):
        week_rows.extend(_complete_ndbc_day(date(2026, 8, 1) + timedelta(days=offset), value))
    flags = [
        _coops_hour(date(2026, 8, 3), 0, "16.5", "1,0,0"),
        _coops_hour(date(2026, 8, 3), 1, "16.6", "0,1,0"),
        _coops_hour(date(2026, 8, 3), 2, "16.7", "0,0,1"),
        _coops_hour(date(2026, 8, 3), 3, "16.8", ""),
        _coops_hour(date(2026, 8, 3), 4, "16.9", "0,0,0,0"),
        _coops_hour(date(2026, 8, 3), 5, "16.0", "0,0,0"),
    ]
    sentinels = [
        _coops_hour(date(2026, 8, 4), 0, "-9999"),
        _coops_hour(date(2026, 8, 4), 1, "999"),
        _coops_hour(date(2026, 8, 4), 2, "mm"),
        _coops_hour(date(2026, 8, 4), 3, ""),
    ]
    notice = [_coops_hour(date(2026, 10, 8), hour, "10.0") for hour in range(16)]
    notice.append({"f": "0,0,0", "t": "2026-10-08 23:00", "v": "10.0"})
    week = []
    for offset in range(7):
        week.extend(_complete_coops_day(date(2026, 8, 1) + timedelta(days=offset), "8.0"))
    documents = {
        "ndbc_46029_complete_20260801.txt": _ndbc_document(complete_rows).encode(),
        "ndbc_46029_incomplete_20260802.txt": _ndbc_document(incomplete).encode(),
        "ndbc_46029_boundary_2014.txt": _ndbc_document(boundary).encode(),
        "ndbc_46029_dst_20260308.txt": _ndbc_document(dst).encode(),
        "ndbc_46029_week_20260801_20260807.txt": _ndbc_document(week_rows).encode(),
        "coops_9439040_complete_20260801.json": _json_bytes(_coops_document(
            _complete_coops_day(date(2026, 8, 1), "10.0")[:9]
            + _complete_coops_day(date(2026, 8, 1), "12.0")[9:],
        )),
        "coops_9439040_zero_20260805.json": _json_bytes(
            _coops_document(_complete_coops_day(date(2026, 8, 5), "0")),
        ),
        "coops_9439040_flags_20260803.json": _json_bytes(_coops_document(flags)),
        "coops_9439040_sentinel_20260804.json": _json_bytes(_coops_document(sentinels)),
        "coops_9439040_drift_20140514.json": _json_bytes(
            _coops_document(_complete_coops_day(date(2014, 5, 14), "20.0")),
        ),
        "coops_9439040_replacement_20140515.json": _json_bytes(
            _coops_document(_complete_coops_day(date(2014, 5, 15), "14.8")),
        ),
        "coops_9439040_manual_20170110.json": _json_bytes(
            _coops_document(_complete_coops_day(date(2017, 1, 10), "8.0")),
        ),
        "coops_9439040_notice_20261008.json": _json_bytes(_coops_document(notice)),
        "coops_9439040_english_20260806.json": _json_bytes(
            _coops_document([_coops_hour(date(2026, 8, 6), 12, "32")]),
        ),
        "coops_9439040_nodata.json": _json_bytes({
            "error": {"message": "No data was found. This product may not be offered at this station at the requested time."},
        }),
        "coops_9440422_longview.json": _json_bytes(_coops_document(
            [_coops_hour(date(2026, 8, 1), 12, "18.0")],
            station="9440422",
            name="Longview",
            lat="46.1060",
            lon="-122.9542",
        )),
        "coops_9439040_week_20260801_20260807.json": _json_bytes(_coops_document(week)),
    }
    return documents


def load_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load_json(name: str) -> dict:
    return loads((FIXTURES / name).read_text(encoding="utf-8"))


def provenance_bytes(files: dict[str, bytes]) -> bytes:
    from hashlib import sha256

    document = {
        "copied_from_real_capture": False,
        "files": {name: sha256(payload).hexdigest() for name, payload in sorted(files.items())},
        "kind": "explicit_synthetic_fixture",
        "limitation": "unsigned_local_capture_is_not_remotely_authenticated_history",
        "network_download": False,
        "remote_authentication": False,
        "request_identity_not_read_from_the_body": {
            "coops": [
                "product",
                "sensor",
                "interval",
                "time_zone",
                "requested units",
                "parser version",
                "sensor generation",
                "manual-flag calendar",
            ],
            "ndbc": [
                "station",
                "contract unit string",
                "parser version",
                "pacific day statistic",
            ],
        },
    }
    return _json_bytes(document)


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    files = build_fixture_bytes()
    for name, payload in files.items():
        (FIXTURES / name).write_bytes(payload)
    (FIXTURES / "provenance.json").write_bytes(provenance_bytes(files))


if __name__ == "__main__":
    main()
