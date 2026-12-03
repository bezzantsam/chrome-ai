"""Audit actual August-day coverage in staged historical environmental data.

Counts days with at least one valid reading, not numbers of raw samples.
NDBC dates are UTC calendar dates and do NOT establish when measurements
were available to someone making a forecast. Research QA only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from .environment_backfill import verified_cached_year

NDBC_FIELDS = ("wspd", "wvht", "wtmp")
USGS_CODES = {"00060": "river_flow", "00010": "river_temp", "63680": "river_turbidity"}
SOURCES = ("ndbc_46029_historical", "ndbc_46243_historical")


def _august_dates(data: pd.DataFrame, column: str, year: int) -> pd.DataFrame:
    if column not in data:
        raise ValueError(f"Missing date column {column}")
    timestamps = pd.to_datetime(data[column], errors="coerce", utc=True)
    if timestamps.isna().any():
        raise ValueError("Invalid environmental dates")
    if not timestamps.dt.year.eq(year).all():
        raise ValueError(f"Environmental dates outside year {year}")
    result = data.copy()
    result["_day"] = timestamps.dt.strftime("%Y-%m-%d")
    return result.loc[timestamps.dt.month.eq(8)].copy()


def summarize_ndbc_august(data: pd.DataFrame, year: int) -> dict:
    """Return independent observed-day coverage for this station and year."""
    august = _august_dates(data, "date_utc", year)
    if august["_day"].duplicated().any():
        raise ValueError("Duplicate NDBC station-day rows")
    expected = [f"{key}_valid_samples" for key in NDBC_FIELDS]
    if not set(expected).issubset(august):
        raise ValueError(f"Missing NDBC coverage columns: {sorted(set(expected)-set(august))}")
    availability = {}
    for key, field in zip(NDBC_FIELDS, expected):
        counts = pd.to_numeric(august[field], errors="coerce")
        if counts.isna().any() or counts.lt(0).any() or counts.mod(1).ne(0).any():
            raise ValueError(f"Invalid daily sample counts: {field}")
        availability[key] = set(august.loc[counts.gt(0), "_day"])
    common = set.intersection(*(availability[k] for k in NDBC_FIELDS))
    return {
        "august_reported_days": len(august),
        "wind_days": len(availability["wspd"]),
        "wave_days": len(availability["wvht"]),
        "water_temp_days": len(availability["wtmp"]),
        "wind_wave_temp_same_day": len(common),
        "river_flow_days": None,
        "river_temp_days": None,
        "river_turbidity_days": None,
    }


def summarize_usgs_august(data: pd.DataFrame, year: int) -> dict:
    august = _august_dates(data, "date", year)
    needed = {"parameter_code", "value"}
    if not needed.issubset(august):
        raise ValueError("Missing USGS parameter/value fields")
    if august.duplicated(["_day", "parameter_code"]).any():
        raise ValueError("Duplicate USGS day-parameter records")
    if not august["parameter_code"].isin(USGS_CODES).all():
        raise ValueError("Unexpected USGS parameter code")
    vals = pd.to_numeric(august["value"], errors="coerce")
    return {
        "august_reported_days": august["_day"].nunique(),
        "wind_days": None,
        "wave_days": None,
        "water_temp_days": None,
        "wind_wave_temp_same_day": None,
        **{
            f"{field}_days": int(august.loc[
                august.parameter_code.eq(code) & vals.notna(), "_day"
            ].nunique())
            for code, field in USGS_CODES.items()
        },
    }


def run_audit(folder: Path, start_year: int, end_year: int) -> pd.DataFrame:
    if start_year < 2014 or end_year > 2026 or start_year > end_year:
        raise ValueError("Years must fall within 2014–2026")
    folder = Path(folder)
    output = []
    for year in range(start_year, end_year + 1):
        # Strict SHA-256 validation of raw and all derived files is required.
        if verified_cached_year(folder, year) is None:
            raise ValueError(f"{year}: environment archive missing or checksum mismatch")
        usgs = pd.read_csv(
            folder / f"usgs_lower_columbia_daily_{year}_staged.csv",
            dtype={"parameter_code": str}
        )
        output.append({
            "year": year, "source": "usgs_lower_columbia_daily",
            **summarize_usgs_august(usgs, year),
        })
        for source in SOURCES:
            marine = pd.read_csv(folder / f"{source}_{year}_daily.csv")
            output.append({
                "year": year, "source": source,
                **summarize_ndbc_august(marine, year),
            })
    result = pd.DataFrame(output)
    result["august_calendar_days"] = 31
    result["approved_for_modeling"] = False
    return result


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int, default=2014)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--environment-dir", type=Path,
                        default=Path("artifacts/environment"))
    args = parser.parse_args(argv)
    report = run_audit(args.environment_dir, args.start_year, args.end_year)
    output = args.environment_dir / "august_environment_day_coverage.csv"
    report.to_csv(output, index=False)
    cols = [
        "year", "source", "august_reported_days", "wind_days",
        "wave_days", "water_temp_days", "wind_wave_temp_same_day",
        "river_flow_days", "river_temp_days", "river_turbidity_days",
    ]
    print("CHROME AI — VERIFIED ENVIRONMENTAL AUGUST-DAY COVERAGE")
    print("Valid observed days out of 31; 1+ samples/day; NDBC dates in UTC.")
    print(report[cols].fillna("—").to_string(index=False))
    print("\nResearch QA only; observed same-day conditions are NOT forecast-safe.")
    print("Saved:", output)


if __name__ == "__main__":
    main()
