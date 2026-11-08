"""Incrementally backfill adult fish passage with source provenance and QA.

Defaults to one year (2025), both sites, both species. Opt in explicitly to
larger date ranges. Never promote staged data to training or predictions.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import pandas as pd

from .passage import SITES, SPECIES, fpc_request, snapshot_passage

VALID_STATES = {"staged_needs_review", "needs_review"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stem(site: str, species: str, year: int) -> str:
    return f"fpc_{SITES[site]['fpc_code'].lower()}_{species}_{year}"


def archived_manifest(output_dir: Path, *, site: str, species: str, year: int) -> dict | None:
    """Resume only when all source and generated files still match the audit."""
    stem = _stem(site, species, year)
    manifest_path = output_dir / f"{stem}_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        item = json.loads(manifest_path.read_text())
        if (item.get("site"), item.get("species"), item.get("year")) != (site, species, year):
            return None
        if item.get("status") not in VALID_STATES or item.get("approved_for_training") is not False:
            return None
        raw_path = output_dir / f"{stem}_raw.csv"
        parsed_path = output_dir / f"{stem}_staged.csv"
        if not raw_path.is_file() or not parsed_path.is_file():
            return None
        if _sha256(raw_path) != item.get("csv_sha256"):
            return None
        if _sha256(parsed_path) != item.get("staged_sha256"):
            return None
        flags_path = output_dir / f"{stem}_quality_flags.csv"
        if not flags_path.is_file() or _sha256(flags_path) != item.get("quality_flags_sha256"):
            return None
        parsed = pd.read_csv(parsed_path)
        if len(parsed) != item.get("observation_rows"):
            return None
        required = {"date", "site", "species", "adult_count", "observation_status"}
        if not required.issubset(parsed.columns):
            return None
        if not (parsed["site"] == site).all() or not (parsed["species"] == species).all():
            return None
        if parsed["date"].duplicated().any():
            return None
        return item
    except (ValueError, OSError, KeyError, pd.errors.ParserError):
        return None


def passage_backfill(
    output_dir: Path, *,
    start_year: int = 2025,
    end_year: int = 2025,
    sites: tuple[str, ...] = tuple(SITES),
    species: tuple[str, ...] = tuple(SPECIES),
    resume: bool = True,
    delay_seconds: float = 1.0,
    snapshot_func=snapshot_passage,
    sleep_func=time.sleep,
) -> dict:
    """Produce one retained manifest per site/species/year plus an inventory."""
    if start_year < 2014 or end_year > 2026 or start_year > end_year:
        raise ValueError("Backfill years must be within 2014–2026")
    if not sites or any(s not in SITES for s in sites) or len(set(sites)) != len(sites):
        raise ValueError("Choose unique valid passage sites")
    if not species or any(s not in SPECIES for s in species) or len(set(species)) != len(species):
        raise ValueError("Choose unique valid species")
    if delay_seconds < 0:
        raise ValueError("Courtesy delay cannot be negative")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "year_start": start_year, "year_end": end_year,
        "sites": list(sites), "species": list(species),
        "review_required": True, "approved_for_training": False,
        "forecast_eligible": False, "records": [], "errors": [],
    }
    attempts = 0
    for year in range(start_year, end_year + 1):
        for site in sites:
            for fish in species:
                item = archived_manifest(output_dir, site=site, species=fish, year=year) if resume else None
                reused = item is not None
                if not reused:
                    if attempts and delay_seconds:
                        sleep_func(delay_seconds)
                    attempts += 1
                    item = snapshot_func(output_dir, site=site, species=fish, year=year)
                entry = {
                    "year": year, "site": site, "species": fish,
                    "status": item.get("status", "failed"),
                    "reused_valid_archive": reused,
                    "observation_rows": item.get("observation_rows", 0),
                    "negative_source_count_rows": item.get("negative_source_count_rows", 0),
                    "missing_count_rows": item.get("missing_count_rows", 0),
                    "august_observation_rows": item.get("august_observation_rows", 0),
                    "august_negative_source_count_rows":
                        item.get("august_negative_source_count_rows", 0),
                    "source_sha256": item.get("csv_sha256"),
                    "staged_sha256": item.get("staged_sha256"),
                    "first_observation": item.get("first_observation"),
                    "last_observation": item.get("last_observation"),
                }
                if entry["status"] not in VALID_STATES:
                    entry["error"] = item.get("error", "Unrecognized snapshot result")
                    report["errors"].append(
                        f"{year} {site} {fish}: {entry['error']}"
                    )
                elif entry["status"] == "needs_review":
                    entry["warning"] = "Source-specific QA flags require review"
                report["records"].append(entry)
                # Checkpoint after every source to survive interruptions.
                _save_inventory(output_dir, report)
    return report


def _save_inventory(output_dir: Path, report: dict) -> None:
    (output_dir / "passage_backfill_inventory.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    pd.DataFrame(report["records"]).to_csv(
        output_dir / "passage_backfill_inventory.csv", index=False
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int, default=2025)
    parser.add_argument("--end-year", type=int, default=2025)
    parser.add_argument("--site", choices=["all", *SITES], default="all")
    parser.add_argument("--species", choices=["all", *SPECIES], default="all")
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/passage"))
    parser.add_argument("--delay-seconds", type=float, default=1.0)
    parser.add_argument("--force", action="store_true",
                        help="Re-download even when checked archived files are present")
    args = parser.parse_args(argv)
    sites = tuple(SITES) if args.site == "all" else (args.site,)
    species = tuple(SPECIES) if args.species == "all" else (args.species,)
    report = passage_backfill(
        args.output_dir, start_year=args.start_year, end_year=args.end_year,
        sites=sites, species=species, resume=not args.force,
        delay_seconds=args.delay_seconds,
    )
    for rec in report["records"]:
        print(
            f"{rec['year']} {rec['site']} {rec['species']}: {rec['status']} "
            f"({rec['observation_rows']} days, "
            f"{rec['negative_source_count_rows']} negative raw values, "
            f"{'reused' if rec['reused_valid_archive'] else 'downloaded'})"
        )
    print(f"{len(report['records'])} source-year records; "
          f"{len(report['errors'])} download/parse failures. "
          "All data remains unapproved.")
    if report["errors"]:
        raise SystemExit("Incomplete archive; inspect passage_backfill_inventory.json")


if __name__ == "__main__":
    main()
