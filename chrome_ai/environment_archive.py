"""Archive and validate NOAA/NDBC and USGS environmental histories for Buoy 10.

This intentionally does not feed models directly: data quality, historical
coverage and publication timing must be audited before feature promotion.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
from io import BytesIO
import json
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd

from .refresh_sources import download_bytes
from .ndbc_history import parse_ndbc_stdmet, summarize_ndbc_daily

USGS_DAILY = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items"
# Lower Columbia station from the original Chrome AI research scripts.
USGS_SITE = "USGS-14246900"
USGS_CODES = ("00060", "00010", "63680")  # flow, temperature, turbidity
NDBC_STATIONS = ("46029", "46243")  # Columbia River Bar, Clatsop Spit
MIN_YEAR, MAX_YEAR = 2014, 2026


class EnvironmentSourceError(ValueError):
    """Unexpected or truncated environmental source data."""


def source_urls(year: int, station: str = USGS_SITE) -> dict[str, str]:
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError("Research environment years restricted to 2014–2026")
    query = {
        "monitoring_location_id": station,
        "parameter_code": ",".join(USGS_CODES),
        "statistic_id": "00003",  # daily mean
        "datetime": f"{year}-01-01/{year}-12-31",
        "limit": "10000",
        "f": "json",
    }
    urls = {"usgs_lower_columbia_daily": f"{USGS_DAILY}?{urlencode(query)}"}
    for station_id in NDBC_STATIONS:
        urls[f"ndbc_{station_id}_historical"] = (
            "https://www.ndbc.noaa.gov/data/historical/stdmet/"
            f"{station_id}h{year}.txt.gz"
        )
    return urls


def parse_usgs_daily(raw: bytes, *, year: int, site: str = USGS_SITE) -> pd.DataFrame:
    """Parse daily mean streamflow/temp/turbidity with units and QA preserved."""
    try:
        payload = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise EnvironmentSourceError("USGS API did not return JSON") from exc
    if payload.get("type") != "FeatureCollection":
        raise EnvironmentSourceError("Unexpected USGS response, not FeatureCollection")
    features = payload.get("features")
    if not isinstance(features, list):
        raise EnvironmentSourceError("Missing USGS features list")
    if any(link.get("rel") == "next" for link in payload.get("links", [])):
        raise EnvironmentSourceError("Paginated USGS response; refusing truncated history")
    if not features:
        raise EnvironmentSourceError(f"No daily USGS observations for {site} {year}")
    rows = []
    for feature in features:
        p = feature.get("properties", {})
        if p.get("monitoring_location_id") != site:
            raise EnvironmentSourceError("USGS site mismatch")
        code = str(p.get("parameter_code", ""))
        if code not in USGS_CODES or str(p.get("statistic_id")) != "00003":
            raise EnvironmentSourceError(f"Unexpected USGS parameter/statistic: {code}")
        day = pd.to_datetime(p.get("time"), errors="coerce")
        if pd.isna(day) or day.year != year:
            raise EnvironmentSourceError("USGS observation date outside requested year")
        try:
            value = float(p["value"]) if p.get("value") is not None else float("nan")
        except (ValueError, TypeError) as exc:
            raise EnvironmentSourceError("Non-numeric USGS value") from exc
        rows.append({
            "date": day.date().isoformat(), "station": site,
            "parameter_code": code, "statistic_id": "00003",
            "value": value, "unit_of_measure": p.get("unit_of_measure"),
            "approval_status": str(p.get("approvals_status", p.get("approval_status", ""))),
            "last_modified_utc": p.get("last_modified"),
            "time_series_id": p.get("time_series_id", p.get("timeseries_id")),
        })
    result = pd.DataFrame(rows)
    if result.duplicated(["date", "station", "parameter_code"]).any():
        raise EnvironmentSourceError("Duplicate same-day USGS series; resolve before staging")
    return result.sort_values(["date", "parameter_code"]).reset_index(drop=True)


def validate_ndbc_archive(raw: bytes, *, station: str, year: int) -> dict:
    """Check gzip and header only; do not assume 46243 measures every field."""
    try:
        data = gzip.decompress(raw)
    except (OSError, EOFError) as exc:
        raise EnvironmentSourceError("Invalid NDBC gzip historical file") from exc
    if len(data) > 40_000_000:
        raise EnvironmentSourceError("NDBC uncompressed file too large")
    lines = data.splitlines()
    if len(lines) < 2:
        raise EnvironmentSourceError("NDBC archive lacks observation rows")
    header = lines[0].decode("utf-8", errors="replace").upper()
    if not all(item in header for item in ("YY", "MM", "DD")):
        raise EnvironmentSourceError("Unexpected NDBC standard meteorology header")
    observed_rows = sum(1 for row in lines[1:] if row.strip() and not row.lstrip().startswith(b"#"))
    if observed_rows == 0:
        raise EnvironmentSourceError("NDBC archive lacks data observations")
    return {"station": station, "year": year, "raw_rows_estimate": observed_rows,
            "uncompressed_bytes": len(data), "header": header[:250]}


def archive_environment(
    year: int, output_dir: Path, *,
    fetch=download_bytes, usgs_site: str = USGS_SITE,
) -> dict:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "year": year, "review_required": True,
        "approved_for_modeling": False,
        "feature_publication_times_verified": False,
        "sources": {}, "errors": [],
    }
    for name, url in source_urls(year, usgs_site).items():
        entry = {"url": url, "status": "failed"}
        try:
            raw = fetch(url)
            sha = hashlib.sha256(raw).hexdigest()
            if name.startswith("usgs"):
                parsed = parse_usgs_daily(raw, year=year, site=usgs_site)
                staged_path = output_dir / f"{name}_{year}_staged.csv"
                staged_path.parent.mkdir(parents=True, exist_ok=True)
                staged_path.write_text(parsed.to_csv(index=False))
                (output_dir / f"{name}_{year}_raw.json").write_bytes(raw)
                entry["staged_sha256"] = hashlib.sha256(
                    staged_path.read_bytes()
                ).hexdigest()
                entry["observations"] = len(parsed)
                entry["parameter_coverage"] = {
                    p: int(count) for p, count in
                    parsed.groupby("parameter_code").size().items()
                }
            else:
                station_id = name.split("_")[1]
                raw_path = output_dir / f"{name}_{year}.txt.gz"
                raw_path.write_bytes(raw)
                entry.update(validate_ndbc_archive(raw, station=station_id, year=year))
                observed, field_audit = parse_ndbc_stdmet(
                    raw, station=station_id, year=year,
                )
                daily = summarize_ndbc_daily(observed)
                detail = output_dir / f"{name}_{year}_observations.csv"
                daily_path = output_dir / f"{name}_{year}_daily.csv"
                observed.to_csv(detail, index=False)
                daily.to_csv(daily_path, index=False)
                entry.update(field_audit)
                entry["daily_rows"] = len(daily)
                entry["daily_august_utc_rows"] = int(
                    daily["date_utc"].str.slice(5, 7).eq("08").sum()
                )
                entry["observations_sha256"] = hashlib.sha256(
                    detail.read_bytes()
                ).hexdigest()
                entry["daily_sha256"] = hashlib.sha256(
                    daily_path.read_bytes()
                ).hexdigest()
            entry.update({"status": "staged_needs_review", "sha256": sha,
                          "download_bytes": len(raw)})
        except (OSError, ValueError, KeyError) as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            report["errors"].append(f"{name}: {entry['error']}")
        report["sources"][name] = entry
    (output_dir / f"environment_{year}_audit.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/environment"))
    args = parser.parse_args(argv)
    report = archive_environment(args.year, args.output_dir)
    for name, source in report["sources"].items():
        print(f"{name}: {source['status']}"
              f" ({source.get('observations', source.get('raw_rows_estimate', 'no'))} rows)")
    if report["errors"]:
        raise SystemExit(f"{len(report['errors'])} environmental feed(s) require review")
    print("Raw and staged environmental history archived; no model was retrained.")


if __name__ == "__main__":
    main()
