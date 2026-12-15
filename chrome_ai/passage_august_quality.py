"""Audit FPC adult passage August coverage before any salmon-model feature test.

Missing calendar dates, explicit zeros, negative source values and unreported
counts remain distinct. Hash verification is required for all 52 source-years.
Historical publication-time availability is NOT verified.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .passage import SITES, SPECIES
from .passage_backfill import archived_manifest


STATUSES = {"reported", "not_reported", "negative_source_value_requires_review"}


def summarize_august(frame: pd.DataFrame, *, year: int, site: str, species: str) -> tuple[dict, pd.DataFrame]:
    """Return one August quality row and its flagged negative source rows."""
    required = {
        "date", "site", "species", "adult_count", "adult_count_source_value",
        "observation_status",
    }
    if not required.issubset(frame):
        raise ValueError(f"Missing passage columns: {sorted(required-set(frame))}")
    if frame.empty or not frame.site.eq(site).all() or not frame.species.eq(species).all():
        raise ValueError("Invalid source series or station/species mismatch")
    dates = pd.to_datetime(frame.date, errors="coerce")
    if dates.isna().any() or not dates.dt.year.eq(year).all() or dates.duplicated().any():
        raise ValueError("Missing, out-of-year, or duplicated passage dates")
    if not frame.observation_status.isin(STATUSES).all():
        raise ValueError("Unexpected observation status")
    clean = pd.to_numeric(frame.adult_count, errors="coerce")
    raw = pd.to_numeric(frame.adult_count_source_value, errors="coerce")
    neg = frame.observation_status.eq("negative_source_value_requires_review")
    reported = frame.observation_status.eq("reported")
    omitted = frame.observation_status.eq("not_reported")
    if (neg & ~(raw.lt(0) & clean.isna())).any():
        raise ValueError("Negative source value mishandled or overwritten")
    if (reported & ~(clean.notna() & clean.ge(0) & raw.eq(clean))).any():
        raise ValueError("Reported count invalid")
    if (omitted & clean.notna()).any():
        raise ValueError("Unreported passage falsely treated as a numeric count")
    a = frame.loc[dates.dt.month.eq(8)].copy()
    august = dates.loc[dates.dt.month.eq(8)]
    expected = {f"{year}-08-{day:02d}" for day in range(1, 32)}
    listed = set(august.dt.strftime("%Y-%m-%d"))
    missing_dates = sorted(expected - listed)
    if len(listed) != len(august):
        raise ValueError("Duplicate August passage date")
    neg_a = a.loc[a.observation_status.eq("negative_source_value_requires_review")].copy()
    zero_a = (a.observation_status.eq("reported") &
              pd.to_numeric(a.adult_count).eq(0))
    positive_a = (a.observation_status.eq("reported") &
                  pd.to_numeric(a.adult_count).gt(0))
    audit = {
        "year": year, "site": site, "species": species,
        "august_listed_days": len(listed),
        "august_unlisted_days": len(missing_dates),
        "august_unlisted_dates": "|".join(missing_dates),
        "august_positive_days": int(positive_a.sum()),
        "august_explicit_zero_days": int(zero_a.sum()),
        "august_negative_source_days": len(neg_a),
        "august_not_reported_days": int(
            a.observation_status.eq("not_reported").sum()),
        "approved_for_modeling": False,
    }
    flags = neg_a[["date", "site", "species", "adult_count_source_value"]].copy()
    flags.insert(0, "year", year)
    return audit, flags


def run_local(source_dir: Path, output_dir: Path, start_year: int = 2014,
              end_year: int = 2026) -> dict:
    if not 2014 <= start_year <= end_year <= 2026:
        raise ValueError("Date range must be within 2014–2026")
    rows, flags = [], []
    for year in range(start_year, end_year + 1):
        for site in SITES:
            for fish in SPECIES:
                audit = archived_manifest(source_dir, site=site, species=fish, year=year)
                if audit is None:
                    raise ValueError(f"Unverified or missing FPC archive: {year} {site} {fish}")
                stem = f"fpc_{SITES[site]['fpc_code'].lower()}_{fish}_{year}"
                df = pd.read_csv(source_dir / f"{stem}_staged.csv")
                row, flagged = summarize_august(df, year=year, site=site, species=fish)
                if row["august_negative_source_days"] != audit.get(
                    "august_negative_source_count_rows"
                ):
                    raise ValueError(f"August source flag count mismatch: {stem}")
                row["fpc_status"] = audit["status"]
                row["staged_sha256"] = audit["staged_sha256"]
                row["source_sha256"] = audit["csv_sha256"]
                rows.append(row)
                if not flagged.empty:
                    flags.append(flagged)
    coverage = pd.DataFrame(rows)
    negative = (pd.concat(flags, ignore_index=True) if flags else
                pd.DataFrame(columns=[
                    "year", "date", "site", "species", "adult_count_source_value",
                ]))
    output_dir.mkdir(parents=True, exist_ok=True)
    coverage.to_csv(output_dir / "august_fpc_coverage.csv", index=False)
    negative.to_csv(output_dir / "august_fpc_negative_values.csv", index=False)
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "source_review_only",
        "series_verified": len(coverage),
        "august_negative_source_rows": len(negative),
        "august_unlisted_calendar_dates": int(coverage.august_unlisted_days.sum()),
        "as_of_publication_times_verified": False,
        "zero_imputation_performed": False,
        "approved_for_training_or_forecasting": False,
        "prospective_2027_modified": False,
        "limitations": (
            "FPC documents that some historical zero-count days were not "
            "recorded, but unlisted dates are not zero-filled here. Source "
            "revision history and forecast-time availability not confirmed."
        ),
    }
    (output_dir / "manifest.json").write_text(json.dumps(report, indent=2)+"\n")
    return {"manifest": report, "coverage": coverage, "negative": negative}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-year", type=int, default=2014)
    p.add_argument("--end-year", type=int, default=2026)
    p.add_argument("--source-dir", type=Path, default=Path("artifacts/passage"))
    p.add_argument("--output-dir", type=Path,
                   default=Path("outputs/passage_august_quality"))
    args = p.parse_args(argv)
    data = run_local(args.source_dir, args.output_dir, args.start_year, args.end_year)
    c, negative = data["coverage"], data["negative"]
    print("CHROME AI — HISTORICAL FPC AUGUST AUDIT (NOT MODELING)")
    print("SHA-verified source series:", data["manifest"]["series_verified"])
    print("Summary by station and species:")
    cols = [
        "august_listed_days", "august_unlisted_days",
        "august_positive_days", "august_explicit_zero_days",
        "august_negative_source_days", "august_not_reported_days",
    ]
    print(c.groupby(["site", "species"])[cols].sum().to_string())
    print("\nBonneville Chinook, by year:")
    print(c.loc[c.site.eq("bonneville") & c.species.eq("chinook"),
                ["year", *cols]].to_string(index=False))
    print("\nNegative August source observations (never interpreted as zero):")
    print(negative.to_string(index=False) if not negative.empty else "None")
    print("\nNo missing dates filled, no data promoted, 2027 untouched.")
    print("Saved:", args.output_dir)


if __name__ == "__main__":
    main()
