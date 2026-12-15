"""Re-stage failed NOAA 46029 years using already-downloaded source gzip files.

No network calls. Previously successful USGS and 46243 artifacts are left
unchanged. A missing or wrong source is an error, not a zero measurement.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from .environment_archive import source_urls
from .ndbc_history import parse_ndbc_stdmet, summarize_ndbc_daily

NAME = "ndbc_46029_historical"


def restage_local_46029(folder: Path, year: int) -> dict:
    """Repair only a previously failed historical archive, preserving audit."""
    if not 2014 <= year <= 2026:
        raise ValueError("Restage allowed only for 2014–2026 historical years")
    folder = Path(folder)
    audit_path = folder / f"environment_{year}_audit.json"
    report = json.loads(audit_path.read_text())
    if report.get("year") != year or report.get("approved_for_modeling") is not False:
        raise ValueError("Missing matching review-only year audit")
    entry = report.get("sources", {}).get(NAME)
    if not isinstance(entry, dict):
        raise ValueError("Missing original 46029 source audit")
    expected_url = source_urls(year)[NAME]
    if entry.get("url") != expected_url:
        raise ValueError("Original source URL does not match expected NOAA archive")
    if entry.get("status") == "staged_needs_review":
        checked_files = {
            "sha256": folder / f"{NAME}_{year}.txt.gz",
            "observations_sha256": folder / f"{NAME}_{year}_observations.csv",
            "daily_sha256": folder / f"{NAME}_{year}_daily.csv",
        }
        for field, archived_file in checked_files.items():
            if (
                not archived_file.is_file()
                or not entry.get(field)
                or hashlib.sha256(archived_file.read_bytes()).hexdigest() != entry[field]
            ):
                raise ValueError(
                    f"Previously staged 46029 {field} checksum missing/mismatch; "
                    "manual archive review required"
                )
        return {"year": year, "status": "unchanged_already_staged",
                "raw_rows": entry.get("raw_observation_rows", entry.get("raw_rows_estimate")),
                "boundary_excluded": entry.get("excluded_prior_year_boundary_rows", 0)}
    if entry.get("status") != "failed":
        raise ValueError(f"Unexpected original 46029 status {entry.get('status')!r}")
    raw_path = folder / f"{NAME}_{year}.txt.gz"
    raw = raw_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if entry.get("sha256") and entry["sha256"] != sha:
        raise ValueError("Existing raw NOAA source checksum has changed")

    # Validation must finish before any manifest or derived file changes.
    observations, sensor_audit = parse_ndbc_stdmet(raw, station="46029", year=year)
    daily = summarize_ndbc_daily(observations)
    observations_path = folder / f"{NAME}_{year}_observations.csv"
    daily_path = folder / f"{NAME}_{year}_daily.csv"
    observations_csv = observations.to_csv(index=False).encode("utf-8")
    daily_csv = daily.to_csv(index=False).encode("utf-8")
    observations_path.write_bytes(observations_csv)
    daily_path.write_bytes(daily_csv)
    entry.update(sensor_audit)
    entry.update({
        "status": "staged_needs_review",
        "sha256": sha,
        "download_bytes": len(raw),
        "observations_sha256": hashlib.sha256(observations_csv).hexdigest(),
        "daily_sha256": hashlib.sha256(daily_csv).hexdigest(),
        "daily_rows": len(daily),
        "daily_august_utc_rows": int(
            daily["date_utc"].str.slice(5, 7).eq("08").sum()
        ),
        "restaged_from_existing_raw": True,
        "restaged_utc": datetime.now(timezone.utc).isoformat(),
        "original_retrieved_utc": report.get("retrieved_utc"),
        "approved_for_modeling": False,
        "time_available_at_forecast_verified": False,
    })
    entry.pop("error", None)
    report["errors"] = [
        e for e in report.get("errors", [])
        if not e.startswith(f"{NAME}:")
    ]
    audit_path.write_text(json.dumps(report, indent=2) + "\n")
    return {
        "year": year,
        "status": "staged_needs_review",
        "raw_rows": sensor_audit["raw_observation_rows"],
        "boundary_excluded": sensor_audit["excluded_prior_year_boundary_rows"],
        "valid_wind": sensor_audit["field_valid_rows"]["WSPD"],
        "valid_wave": sensor_audit["field_valid_rows"]["WVHT"],
        "valid_water_temp": sensor_audit["field_valid_rows"]["WTMP"],
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-year", type=int, default=2014)
    p.add_argument("--end-year", type=int, default=2020)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/environment"))
    args = p.parse_args(argv)
    if not 2014 <= args.start_year <= args.end_year <= 2026:
        p.error("Restage year range must be within 2014–2026")
    failures = []
    for year in range(args.start_year, args.end_year + 1):
        try:
            audit = restage_local_46029(args.output_dir, year)
            print(f"{year}: {audit['status']}, "
                  f"{audit['raw_rows']} year-specific observations, "
                  f"{audit['boundary_excluded']} boundary row(s) excluded, "
                  f"wind={audit.get('valid_wind')}, "
                  f"wave={audit.get('valid_wave')}, "
                  f"water_temp={audit.get('valid_water_temp')}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            message = f"{year}: {type(exc).__name__}: {exc}"
            failures.append(message)
            print(f"{message} — original files preserved")
    print(f"Restage completed: {args.end_year - args.start_year + 1 - len(failures)}"
          f" years without error, {len(failures)} requiring review. "
          "No models retrained.")
    if failures:
        raise SystemExit("Some local archives still require review; no data approved")


if __name__ == "__main__":
    main()
