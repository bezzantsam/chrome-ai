"""Download and stage official ODFW Buoy 10 daily creel PDF tables.

Oregon *sampled* and *estimated* reports may have very different sampling
denominators and cannot silently share a catch-rate target. Parsing is
source-specific, transparent, and review-only: no model training or prediction.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import pandas as pd

from .refresh_sources import download_bytes

SOURCE_ROOT = "https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/docs"
REPORT_YEARS = (2023, 2024, 2025, 2026)
MONTHS = {"jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11}
DATE_RE = re.compile(r"^(\d{1,2})-([A-Za-z]{3})$", re.IGNORECASE)
COLS = (
    "boats", "effort_count", "chinook_kept", "coho_kept",
    "steelhead_kept", "total_kept", "chinook_reported_rate",
    "coho_reported_rate", "steelhead_reported_rate",
    "total_reported_rate", "chinook_released", "coho_released",
    "steelhead_released",
)
PARSER_VERSION = "odfw-buoy10-pdf/0.3"
# Report versions can change even at the same official URL (2026 has
# appeared as a sampled summary). Determine methodology from the actual PDF
# title and header, not a static year-to-basis map. Raw hashes track revisions.


class OdfwFormatError(ValueError):
    """Unrecognized, incomplete or contradictory ODFW report."""


def report_url(year: int) -> str:
    if year not in REPORT_YEARS:
        raise ValueError("ODFW daily PDF source years limited to 2023–2026")
    return f"{SOURCE_ROOT}/B10_{year}.pdf"


def _normalize(value: str | None) -> str:
    return (str(value or "").strip()
            .replace("‐", "-").replace("‑", "-")
            .replace("–", "-").replace("—", "-").replace("−", "-"))


def report_basis(text: str, year: int) -> str:
    """Identify the actual ODFW PDF methodology without trusting reading order.

    PDF column extraction often interleaves merged heading cells, breaking
    adjacent phrases such as "Estimated Released Catch" or "Anglers Sampled".
    The official report title explicitly distinguishes the two methodologies;
    check independent vocabulary as a second, order-insensitive validation.
    """
    normalized = re.sub(r"\s+", " ", text.lower())
    if not re.search(rf"\b{year}\s+oregon\s+buoy\s+10\b", normalized):
        raise OdfwFormatError("ODFW PDF year/area title mismatch or missing")
    estimated_title = re.search(
        rf"\b{year}\s+oregon\s+buoy\s+10\s+catch\s+summary\s+report\b",
        normalized,
    )
    sampled_title = re.search(
        rf"\b{year}\s+oregon\s+buoy\s+10\s+sample\s+summary\s+report\b",
        normalized,
    )
    if bool(estimated_title) == bool(sampled_title):
        raise OdfwFormatError(
            "Cannot uniquely distinguish ODFW estimated catch/trips "
            "from sampled fish/anglers; do not mix reporting methods"
        )
    basis = "estimated" if estimated_title else "sampled"
    required_words = (
        ("estimated", "angler", "retained", "released")
        if basis == "estimated"
        else ("sampled", "angler", "kept", "released")
    )
    if not all(re.search(rf"\b{word}", normalized) for word in required_words):
        raise OdfwFormatError(
            f"ODFW {year} {basis} title conflicts with PDF table header vocabulary"
        )
    return basis

def _parse_int(s: str | None, field: str) -> int:
    cleaned = _normalize(s).replace(",", "").replace(" ", "")
    if not re.fullmatch(r"\d+", cleaned):
        raise OdfwFormatError(f"Expected nonnegative integer for {field}: {s!r}")
    return int(cleaned)


def _parse_rate(s: str | None, field: str) -> float:
    cleaned = _normalize(s).replace(",", "").replace(" ", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
        raise OdfwFormatError(f"Expected reported rate for {field}: {s!r}")
    return float(cleaned)


def _daily_cells(table: list[list[str | None]], *, year: int,
                 skipped_rows: list[dict]):
    """Yield date rows using PDF cell geometry; audit incomplete date labels.

    The 2025/2026 source tables may have a sequence of date-only
    November labels, including 1-Nov and 2-Nov, with no numeric cells.
    Record each extracted label as incomplete and exclude it from catch
    outcomes; never assume these days mean zero effort/catch or closed season.
    Incomplete dates in August–October, or partially populated November
    dates, remain hard parse errors. All resulting tables stay unapproved.
    """
    for position, row in enumerate(table, start=1):
        cells = [_normalize(c) for c in row]
        matches = [i for i, c in enumerate(cells) if DATE_RE.fullmatch(c)]
        if not matches:
            continue
        if len(matches) != 1:
            raise OdfwFormatError("Multiple daily date cells in one extracted table row")
        i = matches[0]
        fields = cells[i + 1:]
        # Trailing entirely empty *grid* cells are not measurements.
        while fields and not fields[-1]:
            fields.pop()
        if len(fields) != len(COLS):
            preceding_cells = [x for x in cells[:i] if x]
            left_is_week_label = all(
                re.fullmatch(r"Week\s*\d{1,2}", x, re.IGNORECASE)
                for x in preceding_cells
            )
            date_match = DATE_RE.fullmatch(cells[i])
            is_november = (
                date_match is not None and date_match.group(2).lower() == "nov"
            )
            if (year in {2025, 2026} and is_november
                    and not fields and left_is_week_label):
                skipped_rows.append({
                    "source_table_row": position, "date_label": cells[i],
                    "reason": "november_date_label_without_numeric_cells",
                })
                continue
            raise OdfwFormatError(
                f"Date {cells[i]}: expected {len(COLS)} numeric columns, "
                f"found {len(fields)}; inspect PDF table extraction"
            )
        yield cells[i], fields

def parse_odfw_table_rows(
    tables: list[list[list[str | None]]], *, year: int, basis: str,
) -> pd.DataFrame:
    """Normalize dates/catches/effort, auditing arithmetic and PDF column shift."""
    if year not in REPORT_YEARS or basis not in {"sampled", "estimated"}:
        raise ValueError("Unrecognized ODFW source year or reporting method")
    records = []
    skipped_rows = []
    for table_index, table in enumerate(tables, start=1):
        current_skips = []
        for raw_date, fields in _daily_cells(
            table, year=year, skipped_rows=current_skips
        ):
            match = DATE_RE.fullmatch(raw_date)
            assert match is not None
            month_key = match.group(2).lower()
            if month_key not in MONTHS:
                raise OdfwFormatError(f"Unexpected ODFW fishing month {month_key}")
            try:
                day = date(year, MONTHS[month_key], int(match.group(1)))
            except ValueError as exc:
                raise OdfwFormatError(f"Invalid fishing date {raw_date!r}") from exc
            row = {"date": day.isoformat(), "report_year": year,
                   "report_basis": basis, "fishery_area": "oregon_buoy10"}
            for key, value in zip(COLS, fields):
                row[key] = (_parse_rate(value, key)
                            if "rate" in key else _parse_int(value, key))
            if (row["chinook_kept"] + row["coho_kept"]
                    + row["steelhead_kept"] != row["total_kept"]):
                raise OdfwFormatError(f"{day}: retained catch totals disagree")
            effort = row["effort_count"]
            if effort == 0:
                if any(row[s] for s in (
                    "chinook_kept", "coho_kept", "steelhead_kept",
                    "chinook_released", "coho_released", "steelhead_released",
                )):
                    raise OdfwFormatError(f"{day}: catch with zero effort")
                row["sampling_status"] = "zero_effort_not_model_label"
            else:
                row["sampling_status"] = "observed_effort"
                for species in ("chinook", "coho", "steelhead"):
                    calculated = row[f"{species}_kept"] / effort
                    if abs(calculated - row[f"{species}_reported_rate"]) > .021:
                        raise OdfwFormatError(
                            f"{day}: {species} reported kept/angler rate "
                            "disagrees with kept fish and effort"
                        )
            # Crucial: "reported" releases in SAMPLE PDFs and "estimated"
            # releases in ESTIMATE PDFs are not interchangeable units.
            row["effort_definition"] = (
                "estimated_angler_trips" if basis == "estimated"
                else "sampled_anglers"
            )
            if basis == "estimated":
                row["angler_trips"] = effort
                row["sampled_anglers"] = None
            else:
                row["angler_trips"] = None
                row["sampled_anglers"] = effort
            row["release_definition"] = (
                "estimated_released_catch" if basis == "estimated"
                else "released_fish_reported"
            )
            row["source_dataset"] = "odfw_" + basis
            row["approved_for_modeling"] = False
            records.append(row)
        skipped_rows.extend([
            {"source_table": table_index, **entry} for entry in current_skips
        ])
    if not records:
        raise OdfwFormatError("No daily ODFW Buoy 10 table rows extracted")
    data = pd.DataFrame(records).sort_values("date").reset_index(drop=True)
    if data.date.duplicated().any():
        raise OdfwFormatError("Duplicate ODFW dates across PDF pages or tables")
    august = data.date.str.slice(5, 7).eq("08")
    if august.sum() != 31:
        raise OdfwFormatError(
            f"August ODFW daily coverage incomplete: {august.sum()}/31"
        )
    data.attrs["excluded_incomplete_date_labels"] = skipped_rows
    return data


def extract_report(raw: bytes, year: int) -> tuple[pd.DataFrame, str, dict]:
    if not raw.startswith(b"%PDF-"):
        raise OdfwFormatError("ODFW source was not a PDF file")
    try:
        import pdfplumber
    except ImportError as exc:
        raise OdfwFormatError(
            "pdfplumber is required; install requirements-research.txt"
        ) from exc
    from io import BytesIO
    try:
        with pdfplumber.open(BytesIO(raw)) as pdf:
            if not pdf.pages or len(pdf.pages) > 30:
                raise OdfwFormatError("Unexpected ODFW PDF page count")
            page_texts = [page.extract_text() or "" for page in pdf.pages]
            basis = report_basis("\n".join(page_texts), year)
            tables = []
            for page in pdf.pages:
                tables.extend(page.extract_tables({
                    "vertical_strategy": "lines",
                    "horizontal_strategy": "lines",
                    "intersection_tolerance": 5,
                }))
            result = parse_odfw_table_rows(tables, year=year, basis=basis)
            return result, basis, {
                "pages": len(pdf.pages), "extracted_tables": len(tables),
                "source_daily_rows": len(result),
                "august_rows": int(result.date.str.slice(5, 7).eq("08").sum()),
                "observed_effort_rows": int(
                    result.sampling_status.eq("observed_effort").sum()
                ),
                "zero_effort_rows": int(
                    result.sampling_status.eq("zero_effort_not_model_label").sum()
                ),
                "excluded_incomplete_date_labels": result.attrs.get(
                    "excluded_incomplete_date_labels", []
                ),
            }
    except OdfwFormatError:
        raise
    except Exception as exc:
        raise OdfwFormatError(f"Unable to parse ODFW PDF table: {exc}") from exc


def snapshot_odfw_report(year: int, output_dir: Path, *, fetch=download_bytes) -> dict:
    """Download, hash and stage with no automatic promotion."""
    url = report_url(year)
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    report = {
        "year": year, "source_url": url,
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "parser_version": PARSER_VERSION,
        "status": "failed", "review_required": True,
        "approved_for_modeling": False, "automated_training": False,
        "warning": "Manual validation of year-specific headers, sampling methods,"
                   " daily counts, zero effort and fishery closures required.",
    }
    try:
        raw = fetch(url)
        raw_path = folder / f"odfw_buoy10_{year}_raw.pdf"
        raw_path.write_bytes(raw)
        report["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        data, basis, stats = extract_report(raw, year)
        data_path = folder / f"odfw_buoy10_{year}_staged.csv"
        data.to_csv(data_path, index=False)
        report.update(stats)
        report["report_basis"] = basis
        report["source_dataset"] = "odfw_" + basis
        report["staged_sha256"] = hashlib.sha256(data_path.read_bytes()).hexdigest()
        report["status"] = "staged_needs_review"
    except (OSError, ValueError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    (folder / f"odfw_buoy10_{year}_manifest.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-year", type=int, default=2023)
    p.add_argument("--end-year", type=int, default=2026)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/odfw_reports"))
    p.add_argument("--local-pdf-dir", type=Path, default=None,
                   help="Optional trusted browser-downloaded official B10_YEAR.pdf files")
    args = p.parse_args(argv)
    if not 2023 <= args.start_year <= args.end_year <= 2026:
        p.error("Only 2023–2026 official ODFW PDF reports are currently supported")
    errors = []
    for year in range(args.start_year, args.end_year + 1):
        fetch = download_bytes
        if args.local_pdf_dir is not None:
            local_file = args.local_pdf_dir / f"B10_{year}.pdf"
            fetch = lambda _url, path=local_file: path.read_bytes()
        item = snapshot_odfw_report(year, args.output_dir, fetch=fetch)
        print(f"{year}: {item['status']}, "
              f"{item.get('source_daily_rows', 0)} daily rows, "
              f"basis={item.get('report_basis', 'unverified')}")
        if item["status"] == "failed":
            errors.append(f"{year}: {item.get('error', 'unknown failure')}")
    if errors:
        raise SystemExit("ODFW PDF import needs review: " + "; ".join(errors))
    print("ODFW daily PDFs staged. Manual approval required; no models trained.")


if __name__ == "__main__":
    main()
