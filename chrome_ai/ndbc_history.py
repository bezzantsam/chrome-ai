"""Review-only parsing of NOAA NDBC standard meteorological archives.

The archived .txt.gz standard-met files are UTC observations in metric units.
A 52,000-line archive does NOT mean every one of the 52,000 lines has valid
wave/wind/water temperature values. Missing sensors are common.

Outputs are retrospective daily summaries; they are NEVER as-of forecast
features without separately verified publication timestamps and safe lags.
"""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
import re

import numpy as np
import pandas as pd

SENSOR_UNITS = {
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
SENSOR_LIMITS = {
    "WDIR": (0, 360),
    "WSPD": (0, 90),
    "GST": (0, 110),
    "WVHT": (0, 40),
    "DPD": (0, 40),
    "APD": (0, 40),
    "MWD": (0, 360),
    "PRES": (850, 1100),
    "ATMP": (-60, 55),
    "WTMP": (-3, 40),
    "DEWP": (-80, 55),
}
# Missing values are per-field NOAA sentinels, not universal "all nines".
# Do NOT mark WDIR=99 or MWD=99 as missing: valid directional headings.
SENTINELS = {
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
SENSOR_NAMES = tuple(SENSOR_UNITS)
MAX_UNCOMPRESSED_BYTES = 40_000_000


class NdbcFormatError(ValueError):
    """Unsupported or inconsistent historical meteorological archive."""


def _decode_archive(raw: bytes) -> list[str]:
    try:
        decompressed = gzip.decompress(raw)
    except (OSError, EOFError) as exc:
        raise NdbcFormatError("Invalid NOAA NDBC gzip payload") from exc
    if len(decompressed) > MAX_UNCOMPRESSED_BYTES:
        raise NdbcFormatError("NDBC file exceeds size limit")
    try:
        return decompressed.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise NdbcFormatError("NDBC file not valid text") from exc


def _clean_measurement(token: str, field: str) -> float:
    t = token.strip().upper()
    if t in {"MM", "NA", "N/A", "-", ""} or t in SENTINELS[field]:
        return np.nan
    try:
        value = float(t)
    except (ValueError, OverflowError) as exc:
        raise NdbcFormatError(f"Unrecognized {field} measurement {token!r}") from exc
    if not np.isfinite(value):
        raise NdbcFormatError(f"Nonfinite {field} measurement {token!r}")
    # NOAA sometimes pads a numeric sentinel with extra decimal zeros.
    # Check the numeric value per field rather than text representation.
    if any(value == float(marker) for marker in SENTINELS[field]):
        return np.nan
    minimum, maximum = SENSOR_LIMITS[field]
    if not minimum <= value <= maximum:
        # Non-sentinel extreme values must be audited, not treated as good.
        raise NdbcFormatError(f"Out-of-range {field} measurement {token!r}")
    return value


def parse_ndbc_stdmet(raw: bytes, *, station: str, year: int) -> tuple[pd.DataFrame, dict]:
    """Parse the stable measurement prefix; ignore unneeded ambiguous tail fields.

    Some NOAA files print adjacent VIS/TIDE header fields without a space.
    We only take the named, individually delimited meteorological sensors.
    """
    if station not in {"46029", "46243"} or not 2014 <= year <= 2026:
        raise ValueError("Unknown NDBC station or historical year")
    lines = _decode_archive(raw)
    first = next((line for line in lines if line.strip()), "")
    header = first.lstrip("#").split()
    if len(header) < 5 or [x.upper() for x in header[:5]] != [
        "YY", "MM", "DD", "HH", "MM"
    ]:
        raise NdbcFormatError(f"Unsupported NDBC date header: {header[:5]}")
    measurement_fields = [x.upper() for x in header[5:]]
    indices = {}
    for name in SENSOR_NAMES:
        matches = [i for i, x in enumerate(measurement_fields, 5) if x == name]
        if len(matches) != 1:
            raise NdbcFormatError(f"Missing/ambiguous NDBC field {name}")
        indices[name] = matches[0]
    required_count = max(indices.values()) + 1
    records = []
    excluded_boundary_rows = []
    source_data_row_count = 0
    for position, line in enumerate(lines[1:], start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        values = line.split()
        if len(values) < required_count:
            raise NdbcFormatError(f"Row {position}: truncated meteorology data")
        try:
            yy = int(values[0])
            if yy < 100:
                yy += 2000 if yy < 50 else 1900
            mm, dd, hour, minute = (int(v) for v in values[1:5])
            timestamp = datetime(yy, mm, dd, hour, minute, tzinfo=timezone.utc)
        except (ValueError, TypeError) as exc:
            raise NdbcFormatError(f"Row {position}: invalid timestamp") from exc
        source_data_row_count += 1
        if yy != year:
            # NOAA's 46029 historical archives for 2014–2020 contain a
            # single leading 23:50 UTC observation from Dec 31 of the prior
            # year. Keep its original text in the raw gzip archive and audit
            # its exclusion rather than treating it as a target-year value.
            # Any other date drift, repeated boundary, or non-leading
            # out-of-year observation remains a hard failure.
            if (
                station == "46029"
                and yy == year - 1 and mm == 12 and dd == 31
                and hour == 23 and minute == 50
                and source_data_row_count == 1
            ):
                excluded_boundary_rows.append({
                    "source_line": position,
                    "timestamp_utc": timestamp.isoformat(),
                    "reason": "leading_prior_year_dec31_2350_utc",
                })
                continue
            raise NdbcFormatError(f"Row {position}: observation outside {year}")
        record = {
            "timestamp_utc": timestamp,
            "date_utc": timestamp.date().isoformat(),
            "station": station,
        }
        for name, index in indices.items():
            try:
                record[name] = _clean_measurement(values[index], name)
            except NdbcFormatError as exc:
                raise NdbcFormatError(f"Row {position}: {exc}") from exc
        records.append(record)
    if not records:
        raise NdbcFormatError("No meteorological observation rows")
    frame = pd.DataFrame(records).sort_values("timestamp_utc").reset_index(drop=True)
    duplicates = int(frame.timestamp_utc.duplicated().sum())
    if duplicates:
        raise NdbcFormatError(f"Duplicate UTC observation timestamps: {duplicates}")
    availability = {f: int(frame[f].notna().sum()) for f in SENSOR_NAMES}
    days = {f: int(frame.loc[frame[f].notna(), "date_utc"].nunique()) for f in SENSOR_NAMES}
    audit = {
        "station": station, "year": year,
        "timestamp_definition": "UTC_observation_not_publication",
        "raw_observation_rows": len(frame),
        "source_data_rows_in_archive": source_data_row_count,
        "excluded_prior_year_boundary_rows": len(excluded_boundary_rows),
        "excluded_boundary_observations": excluded_boundary_rows,
        "field_valid_rows": availability,
        "field_days_with_measurement": days,
        "sensor_units": SENSOR_UNITS,
        "time_available_at_forecast_verified": False,
        "august_utc_observation_rows": int(
            frame.timestamp_utc.dt.month.eq(8).sum()
        ),
        "approved_for_modeling": False,
    }
    return frame, audit


def summarize_ndbc_daily(frame: pd.DataFrame) -> pd.DataFrame:
    """Daily retrospective observations with per-variable coverage.

    The daily mean/max aggregates use *the entire calendar day* in UTC and
    cannot be used for a same-day fishing forecast. This is for QA/history.
    """
    if frame.empty:
        raise NdbcFormatError("Cannot summarize an empty observation table")
    metrics = ("WSPD", "GST", "WVHT", "DPD", "APD", "PRES", "ATMP", "WTMP")
    groups = frame.groupby(["station", "date_utc"], sort=True)
    counts = groups.size().rename("raw_observations")
    result = counts.to_frame()
    for name in metrics:
        result[f"{name.lower()}_valid_samples"] = groups[name].count()
        result[f"{name.lower()}_daily_mean"] = groups[name].mean()
        if name in {"WSPD", "GST", "WVHT"}:
            result[f"{name.lower()}_daily_max"] = groups[name].max()
    return result.reset_index()
