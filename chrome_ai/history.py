"""Stage every available WDFW Buoy 10 daily year from one official snapshot.

This is a historical backfill, not training or a forecast. Output remains
quarantined for review. Daily retained CPUE never mixes with ODFW encounters.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup
import pandas as pd

from .staging import SourceFormatError, aggregate_wdfw, parse_wdfw, VERSION

MIN_YEAR = 2014
MAX_DEVELOPMENT_YEAR = 2026


def published_years(html: bytes | str) -> list[int]:
    soup = BeautifulSoup(html, "html.parser")
    years = set()
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        caption = heading.get_text(" ", strip=True)
        if re.fullmatch(r"20\d{2}", caption):
            years.add(int(caption))
    return sorted(years)


def historical_backfill(
    snapshot_dir: Path,
    output_dir: Path,
    *,
    start_year: int = MIN_YEAR,
    end_year: int = MAX_DEVELOPMENT_YEAR,
) -> dict:
    """Parse each available report year and record failures explicitly.

    No new data is silently accepted into training. The audit must be reviewed
    alongside a source-quality report before any model input is promoted.
    """
    if start_year < MIN_YEAR or end_year > MAX_DEVELOPMENT_YEAR or start_year > end_year:
        raise ValueError("Historical WDFW years must be between 2014 and 2026")
    snapshot_dir = Path(snapshot_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    original_path = snapshot_dir / "wdfw_buoy10_index.html"
    raw = original_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    snapshot_manifest = snapshot_dir / "manifest.json"
    upstream = json.loads(snapshot_manifest.read_text()) if snapshot_manifest.exists() else {}
    source = upstream.get("sources", {}).get("wdfw_buoy10_index")
    if source is not None:
        if source.get("status") != "downloaded_needs_review":
            raise SourceFormatError("WDFW snapshot was not downloaded successfully")
        if source.get("sha256") != digest:
            raise SourceFormatError("WDFW snapshot SHA-256 mismatch")

    years_present = published_years(raw)
    rows_frames: list[pd.DataFrame] = []
    daily_frames: list[pd.DataFrame] = []
    reject_frames: list[pd.DataFrame] = []
    audits = []
    errors = []
    for year in range(start_year, end_year + 1):
        if year not in years_present:
            audits.append({"year": year, "status": "missing_year", "source_rows": 0,
                           "daily_rows": 0, "rejected_rows": 0})
            errors.append(f"{year}: year missing from source snapshot")
            continue
        try:
            rows, rejected = parse_wdfw(raw, year=year)
            daily = aggregate_wdfw(rows)
            # Retained catches cannot exceed plausible daily bag limits per
            # sampled angler; keep the anomalous raw row for inspection.
            suspect = daily.loc[(daily["chinook_cpue"] > 2.0)
                                | (daily["coho_cpue"] > 3.0)].copy()
            contradictory_notes = daily.loc[
                daily["chinook_retention_note_conflict"]
                | daily["coho_retention_note_conflict"]
            ].copy()
            status = ("needs_review" if not rejected.empty
                      or not suspect.empty or not contradictory_notes.empty
                      else "staged_needs_review")
            audits.append({
                "year": year, "status": status, "source_rows": len(rows),
                "daily_rows": len(daily), "rejected_rows": len(rejected),
                "suspicious_days": len(suspect),
                "retention_note_conflict_days": len(contradictory_notes),
                "retention_note_conflict_dates": contradictory_notes.date.tolist(),
                "chinook_documented_illegal_retention_days": int(
                    daily["chinook_illegal_retention_documented"].eq(True).sum()
                ),
                "chinook_documented_illegal_kept_fish": float(
                    daily["chinook_documented_illegal_kept"].sum(min_count=1)
                ) if daily["chinook_documented_illegal_kept"].notna().any() else None,
                "chinook_observed_days": int(daily["chinook_cpue"].notna().sum()),
                "coho_observed_days": int(daily["coho_cpue"].notna().sum()),
                "chinook_missing_days": int(daily["chinook_cpue"].isna().sum()),
                "coho_missing_days": int(daily["coho_cpue"].isna().sum()),
                "source_date_min": str(daily["date"].min()),
                "source_date_max": str(daily["date"].max()),
            })
            if not rejected.empty:
                reject_frames.append(rejected.assign(audit_reason="invalid_or_unrecognized"))
                errors.append(f"{year}: {len(rejected)} rejected source rows")
            if not suspect.empty:
                errors.append(f"{year}: {len(suspect)} suspect fish-per-angler observations")
            if not contradictory_notes.empty:
                errors.append(
                    f"{year}: {len(contradictory_notes)} retention-note/catch "
                    f"conflicts on {', '.join(contradictory_notes.date)}"
                )
            rows_frames.append(rows)
            daily_frames.append(daily)
        except (ValueError, KeyError) as exc:
            audits.append({"year": year, "status": "parse_failed",
                           "error": f"{type(exc).__name__}: {exc}"})
            errors.append(f"{year}: {type(exc).__name__}: {exc}")

    if rows_frames:
        pd.concat(rows_frames, ignore_index=True).to_csv(
            output_dir / "wdfw_all_years_source_rows.csv", index=False)
        daily = pd.concat(daily_frames, ignore_index=True).sort_values("date")
        if daily["date"].duplicated().any():
            errors.append("Duplicate day across year partitions")
        daily.to_csv(output_dir / "wdfw_daily_retained_cpue_2014_2026.csv", index=False)

    if reject_frames:
        pd.concat(reject_frames, ignore_index=True).to_csv(
            output_dir / "wdfw_all_years_rejected_rows.csv", index=False)
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_url": source.get("url") if source else
        "https://wdfw.wa.gov/fishing/reports/creel/buoy10",
        "source_sha256": digest,
        "snapshot_manifest_sha256": hashlib.sha256(snapshot_manifest.read_bytes()).hexdigest()
        if snapshot_manifest.exists() else None,
        "parser_version": VERSION,
        "requested_years": [start_year, end_year],
        "published_years_in_snapshot": years_present,
        "target_definition": "WDFW retained Chinook/Coho per sampled angler",
        "observation_unit": "date; sampled strata summed before division",
        "review_required": True,
        "auto_train": False,
        "auto_publish": False,
        "years": audits,
        "errors": errors,
        "ready_for_modeling": False,
    }
    (output_dir / "historical_audit.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot-dir", type=Path, default=Path("artifacts/source_refresh"))
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--start-year", type=int, default=MIN_YEAR)
    p.add_argument("--end-year", type=int, default=MAX_DEVELOPMENT_YEAR)
    args = p.parse_args(argv)
    report = historical_backfill(
        args.snapshot_dir, args.output_dir,
        start_year=args.start_year, end_year=args.end_year,
    )
    for year in report["years"]:
        print(f"{year['year']}: {year['status']} "
              f"({year.get('daily_rows', 0)} daily rows)")
    print(f"Historical backfill staged. {len(report['errors'])} audit warnings or failures.")
    print("Review historical_audit.json; no modeling or forecast is authorized.")
    if report["errors"]:
        raise SystemExit("Historical ingestion needs review; outputs remain unapproved")


if __name__ == "__main__":
    main()
