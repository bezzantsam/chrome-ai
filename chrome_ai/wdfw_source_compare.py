"""Safely compare current WDFW Buoy 10 report with archived original HTML.

Never overwrite artifacts/source_refresh or artifacts/historical: both remain
reproducible frozen snapshots until a separately approved promotion.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pandas as pd
from bs4 import BeautifulSoup

from .history import published_years
from .refresh_sources import download_bytes
from .staging import (
    SourceFormatError, aggregate_wdfw, date_from_report, parse_wdfw
)

OFFICIAL_URL = "https://wdfw.wa.gov/fishing/reports/creel/buoy10"


class WdfwRevisionError(ValueError):
    """Cannot trust current or historic WDFW raw report provenance."""


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _daily_by_year(raw: bytes, year: int) -> dict:
    rows, rejects = parse_wdfw(raw, year=year)
    daily = aggregate_wdfw(rows)
    if daily.date.duplicated().any():
        raise WdfwRevisionError(f"{year}: duplicate daily WDFW date")
    return {"daily": daily.set_index("date", drop=False),
            "source_rows": len(rows), "rejected_rows": len(rejects)}


def compare_source_versions(
    baseline: bytes, current: bytes,
    *, years=range(2014, 2027),
) -> dict:
    """Compare parsed daily counts, completeness and dates, not HTML whitespace."""
    old_years, new_years = set(published_years(baseline)), set(published_years(current))
    wanted = sorted(set(int(y) for y in years))
    if not wanted or any(y < 2014 or y > 2026 for y in wanted):
        raise WdfwRevisionError("Compare only WDFW 2014–2026 historical years")
    if not set(wanted).issubset(old_years & new_years):
        raise WdfwRevisionError(
            "WDFW current/previous report missing required historical years: "
            + str(sorted(set(wanted) - (old_years & new_years)))
        )
    rows = []
    for year in wanted:
        old, new = _daily_by_year(baseline, year), _daily_by_year(current, year)
        before, after = old["daily"], new["daily"]
        add = sorted(set(after.index) - set(before.index))
        deleted = sorted(set(before.index) - set(after.index))
        comparable = sorted(set(before.columns) & set(after.columns))
        compare_cols = [
            col for col in comparable if col not in {"source_rows"}
        ]
        changed = [
            date for date in sorted(set(before.index) & set(after.index))
            if not before.loc[date, compare_cols].equals(
                after.loc[date, compare_cols]
            )
        ]
        august_added = [d for d in add if d[5:7] == "08"]
        new_august = after.loc[after.date.str.slice(5, 7).eq("08")]
        entries = []
        for day in august_added:
            hit = after.loc[day]
            entries.append({
                "date": day, "chinook_kept": (
                    None if pd.isna(hit.chinook_kept) else float(hit.chinook_kept)
                ), "coho_kept": (
                    None if pd.isna(hit.coho_kept) else float(hit.coho_kept)
                ), "sampled_anglers": (
                    None if pd.isna(hit.coho_anglers) else float(hit.coho_anglers)
                ), "chinook_cpue_eligible": bool(hit.chinook_complete),
                "coho_cpue_eligible": bool(hit.coho_complete),
            })
        rows.append({
            "year": year,
            "old_dates": len(before), "new_dates": len(after),
            "august_expected_days": 31,
            "new_august_unlisted_dates": [
                f"{year}-08-{day:02d}" for day in range(1, 32)
                if f"{year}-08-{day:02d}" not in after.index
            ],
            "old_source_rows": old["source_rows"],
            "new_source_rows": new["source_rows"],
            "old_rejected_rows": old["rejected_rows"],
            "new_rejected_rows": new["rejected_rows"],
            "added_dates": add, "deleted_dates": deleted,
            "changed_parsed_dates": changed,
            "new_august_dates": len(new_august),
            "new_august_valid_chinook": int(new_august.chinook_cpue.notna().sum()),
            "new_august_valid_coho": int(new_august.coho_cpue.notna().sum()),
            "added_august_observations": entries,
        })
    return {
        "status": "compare_needs_review",
        "approved_for_modeling": False, "promoted_to_historical": False,
        "automated_training": False,
        "old_sha256": digest(baseline), "current_sha256": digest(current),
        "changed_raw_html": digest(baseline) != digest(current),
        "year_comparison": rows,
    }


def diagnose_wdfw_html(raw: bytes, *, years=(2015, 2024)) -> list[dict]:
    """Inspect ALL tables under each year heading, not only the first one.

    This is diagnostic only. A report may visually have all days but place
    them in multiple HTML tables, so comparing the current parser output
    against itself cannot detect the missing second table.
    """
    soup = BeautifulSoup(raw, "html.parser")
    result = []
    for year in years:
        heads = [
            h for h in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
            if h.get_text(" ", strip=True) == str(year)
        ]
        if len(heads) != 1:
            raise WdfwRevisionError(
                f"{year}: expected exactly one year heading, got {len(heads)}"
            )
        sections = []
        for node in heads[0].find_all_next(
            ["table", "h1", "h2", "h3", "h4", "h5", "h6"]
        ):
            if node.name.startswith("h") and node.get_text(" ", strip=True).isdigit():
                if len(node.get_text(" ", strip=True)) == 4:
                    break
            if node.name != "table":
                continue
            tr = node.find_all("tr")
            header = (
                [cell.get_text(" ", strip=True)
                 for cell in tr[0].find_all(["td", "th"], recursive=False)]
                if tr else []
            )
            date_labels = []
            parsed_dates = []
            for row in tr[1:]:
                cells = row.find_all(["td", "th"], recursive=False)
                if not cells:
                    continue
                label = cells[0].get_text(" ", strip=True)
                if not label:
                    continue
                try:
                    parsed = date_from_report(label, year)
                except SourceFormatError:
                    continue
                date_labels.append(label)
                parsed_dates.append(parsed)
            sections.append({
                "table_number": len(sections) + 1,
                "header": header,
                "raw_table_rows": max(len(tr) - 1, 0),
                "date_row_count": len(parsed_dates),
                "first_date": parsed_dates[0] if parsed_dates else None,
                "last_date": parsed_dates[-1] if parsed_dates else None,
                "late_august_dates": [
                    d for d in parsed_dates if d.startswith(f"{year}-08-")
                    and int(d[-2:]) >= 26
                ],
            })
        rows, rejected = parse_wdfw(raw, year=year)
        parsed = aggregate_wdfw(rows)
        parsed_days = set(parsed.date.astype(str))
        html_days = set().union(
            *(set(section["late_august_dates"]) for section in sections)
        )
        result.append({
            "year": year, "source_sha256": digest(raw),
            "parser_daily_rows": len(parsed),
            "html_tables_in_year_section": len(sections),
            "tables": sections,
            "late_august_html_dates_missing_from_parser": sorted(
                html_days - parsed_days
            ),
            "rejected_source_rows": rejected.to_dict(orient="records"),
        })
    return result


def stage_comparison(
    old_snapshot_dir: Path, output_dir: Path, *,
    fetch=download_bytes,
) -> dict:
    prior = Path(old_snapshot_dir)
    archive = prior / "wdfw_buoy10_index.html"
    raw = archive.read_bytes()
    manifest_path = prior / "manifest.json"
    if not manifest_path.is_file():
        raise WdfwRevisionError("WDFW original snapshot manifest is missing")
    saved = json.loads(manifest_path.read_text())
    meta = saved["sources"]["wdfw_buoy10_index"]
    if (meta.get("status") != "downloaded_needs_review"
            or meta.get("url") != OFFICIAL_URL
            or meta.get("sha256") != digest(raw)):
        raise WdfwRevisionError("WDFW frozen original snapshot SHA/URL mismatch")
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    result = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_url": OFFICIAL_URL,
        "original_raw_sha256": digest(raw),
        "status": "failed", "approved_for_modeling": False,
        "promoted_to_historical": False, "automated_training": False,
    }
    try:
        fresh = fetch(OFFICIAL_URL)
        if not isinstance(fresh, bytes) or len(fresh) < 500:
            raise WdfwRevisionError("WDFW response empty or not HTML-sized")
        # Retain the entire source document, even when its table schema
        # changes. SHA and compare JSON document any unexpected version.
        (out / "wdfw_buoy10_fresh.html").write_bytes(fresh)
        detail = compare_source_versions(raw, fresh)
        result.update(detail)
        result["status"] = "compare_needs_review"
        result["fresh_source_filename"] = "wdfw_buoy10_fresh.html"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    (out / "wdfw_snapshot_comparison.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--old-snapshot-dir", type=Path, default=Path("artifacts/source_refresh"))
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/wdfw_revision_review"))
    p.add_argument("--local-html", type=Path, default=None,
                   help="Optional browser-saved WDFW Buoy 10 webpage HTML if fetch is blocked")
    p.add_argument("--diagnose", action="store_true",
                   help="Inspect 2015 rejected rows and every 2024 HTML table "
                        "in already-downloaded fresh report, no network or writes")
    args = p.parse_args(argv)
    if args.diagnose:
        fresh_path = args.output_dir / "wdfw_buoy10_fresh.html"
        if not fresh_path.is_file():
            raise SystemExit("Missing fresh saved WDFW snapshot; first run "
                             "python -m chrome_ai.wdfw_source_compare")
        results = diagnose_wdfw_html(fresh_path.read_bytes())
        for item in results:
            print(f"YEAR {item['year']}: parser={item['parser_daily_rows']} "
                  f"dates; {item['html_tables_in_year_section']} HTML tables")
            for table in item["tables"]:
                print(f" table {table['table_number']}: "
                      f"{table['date_row_count']} date rows "
                      f"({table['first_date']} .. {table['last_date']}); "
                      f"late-Aug dates={table['late_august_dates']}")
                print(f"   headers={table['header']}")
            print("late August dates present in raw HTML but missed by "
                  "parser:", item["late_august_html_dates_missing_from_parser"])
            print("rejected source rows:", json.dumps(
                item["rejected_source_rows"], ensure_ascii=False
            ))
        print("Diagnosis only: archived source, staged data and models unchanged.")
        return
    fetch = download_bytes
    if args.local_html is not None:
        fetch = lambda _url: args.local_html.read_bytes()
    report = stage_comparison(
        args.old_snapshot_dir, args.output_dir, fetch=fetch
    )
    if report["status"] == "failed":
        raise SystemExit(f"WDFW comparison needs review: {report.get('error')}")
    for entry in report["year_comparison"]:
        if (entry["added_dates"] or entry["deleted_dates"]
                or entry["changed_parsed_dates"] or entry["new_rejected_rows"]):
            print(f"{entry['year']}: archived={entry['old_dates']}, "
                  f"fresh={entry['new_dates']}, added={entry['added_dates']}, "
                  f"removed={entry['deleted_dates']}, changed={len(entry['changed_parsed_dates'])}, "
                  f"rejected={entry['new_rejected_rows']}")
            if entry["year"] == 2024:
                for item in entry["added_august_observations"]:
                    print(f"  {item['date']}: Chinook kept={item['chinook_kept']}, "
                          f"Coho kept={item['coho_kept']}, "
                          f"sampled anglers={item['sampled_anglers']}")
    recent = next(
        (record for record in report["year_comparison"]
         if record["year"] == 2024), None
    )
    if recent and recent["new_august_unlisted_dates"]:
        print("2024 WDFW source still lacks these August dates even after "
              "refresh:", recent["new_august_unlisted_dates"])
        print("Official indexed text may include updates absent from this "
              "download. Obtain independently verifiable original HTML "
              "before changing staged 2024 records; --local-html accepts "
              "a browser-saved copy.")
    print("New WDFW source kept separately for inspection. "
          "No historical data overwritten or models trained.")


if __name__ == "__main__":
    main()
