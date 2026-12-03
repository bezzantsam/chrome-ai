"""Incremental, resumable review-only USGS/NDBC environmental backfill.

Download/stage year-by-year; verify all raw and derived checksums before
skipping. Partial years or source failures remain explicitly visible. This
never authorizes historical environmental features for deployment.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import pandas as pd

from .environment_archive import archive_environment

SOURCES = ("usgs_lower_columbia_daily", "ndbc_46029_historical", "ndbc_46243_historical")


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verified_cached_year(folder: Path, year: int) -> dict | None:
    manifest = folder / f"environment_{year}_audit.json"
    if not manifest.exists():
        return None
    try:
        report = json.loads(manifest.read_text())
        if report.get("year") != year or report.get("approved_for_modeling") is not False:
            return None
        entries = report.get("sources", {})
        if set(SOURCES) != set(entries):
            return None
        for name in SOURCES:
            item = entries[name]
            if item.get("status") != "staged_needs_review":
                return None
            if name.startswith("usgs"):
                paths = {
                    "sha256": folder / f"{name}_{year}_raw.json",
                    "staged_sha256": folder / f"{name}_{year}_staged.csv",
                }
            else:
                paths = {
                    "sha256": folder / f"{name}_{year}.txt.gz",
                    "observations_sha256": folder / f"{name}_{year}_observations.csv",
                    "daily_sha256": folder / f"{name}_{year}_daily.csv",
                }
                if "field_valid_rows" not in item:
                    return None
            for field, path in paths.items():
                if not path.exists() or _hash(path) != item.get(field):
                    return None
        return report
    except (OSError, ValueError, KeyError):
        return None


def backfill_environment(
    output_dir: Path, *,
    start_year: int = 2025,
    end_year: int = 2025,
    resume: bool = True,
    delay_seconds: float = 1.0,
    archive_func=archive_environment,
    sleep_func=time.sleep,
) -> dict:
    if start_year < 2014 or end_year > 2026 or start_year > end_year:
        raise ValueError("Environment backfill restricted to 2014–2026")
    if delay_seconds < 0:
        raise ValueError("Delay must be >= 0")
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    summary = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "start_year": start_year,
        "end_year": end_year,
        "review_required": True,
        "approved_for_modeling": False,
        "verified_publication_times": False,
        "records": [],
        "errors": [],
    }
    downloaded = 0
    for year in range(start_year, end_year + 1):
        prior = verified_cached_year(folder, year) if resume else None
        reused = prior is not None
        if reused:
            report = prior
        else:
            if downloaded and delay_seconds:
                sleep_func(delay_seconds)
            downloaded += 1
            report = archive_func(year, folder)
        for name in SOURCES:
            source = report.get("sources", {}).get(name, {})
            entry = {
                "year": year, "source": name,
                "status": source.get("status", "failed"),
                "reused_valid_archive": reused,
                "raw_rows": source.get("raw_rows_estimate",
                                       source.get("observations", 0)),
                "valid_wind_rows": source.get("field_valid_rows", {}).get("WSPD"),
                "valid_wave_rows": source.get("field_valid_rows", {}).get("WVHT"),
                "valid_water_temp_rows": source.get("field_valid_rows", {}).get("WTMP"),
                "daily_rows": source.get("daily_rows"),
                "parameter_coverage": source.get("parameter_coverage"),
                "raw_sha256": source.get("sha256"),
            }
            if entry["status"] != "staged_needs_review":
                entry["error"] = source.get("error", "Missing or unexpected source")
                summary["errors"].append(f"{year} {name}: {entry['error']}")
            summary["records"].append(entry)
        (folder / "environment_backfill_inventory.json").write_text(
            json.dumps(summary, indent=2) + "\n"
        )
    pd.DataFrame(summary["records"]).to_csv(
        folder / "environment_backfill_inventory.csv", index=False
    )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int, default=2025)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/environment"))
    parser.add_argument("--delay-seconds", type=float, default=1.0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    summary = backfill_environment(
        args.output_dir, start_year=args.start_year, end_year=args.end_year,
        resume=not args.force, delay_seconds=args.delay_seconds,
    )
    for item in summary["records"]:
        print(f"{item['year']} {item['source']}: {item['status']}, "
              f"{item['raw_rows']} raw rows, "
              f"wave={item['valid_wave_rows']}, wind={item['valid_wind_rows']}, "
              f"water_temp={item['valid_water_temp_rows']}")
    if summary["errors"]:
        raise SystemExit("Environmental archive incomplete; review inventory JSON")
    print("Environmental history staged for manual review only; no model trained.")


if __name__ == "__main__":
    main()
