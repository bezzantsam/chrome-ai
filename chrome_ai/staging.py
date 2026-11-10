"""Review-only WDFW creel and NOAA predicted-tide staging from hashed snapshots."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from io import StringIO
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup
import numpy as np
import pandas as pd

VERSION = "staging/0.6"
MONTHS = dict(jan=1, feb=2, mar=3, apr=4, may=5, jun=6, jul=7,
              aug=8, sep=9, sept=9, oct=10, nov=11, dec=12)


class SourceFormatError(ValueError):
    """Unrecognized source data; stop instead of inventing observations."""


def date_from_report(value: str, year: int) -> str:
    s = re.sub(r"\s+", " ", value.strip())
    match = re.fullmatch(r"([a-zA-Z]{3,4})\.?\s+(\d{1,2})\.?", s)
    if match:
        month, day = match.group(1).lower(), int(match.group(2))
    else:
        match = re.fullmatch(r"(\d{1,2})-([a-zA-Z]{3,4})\.?(?:-(\d{4}))?", s)
        if not match:
            raise SourceFormatError(f"Ambiguous date: {value!r}")
        day, month = int(match.group(1)), match.group(2).lower()
        if match.group(3) and int(match.group(3)) != year:
            raise SourceFormatError(f"Wrong year in date: {value!r}")
    if month not in MONTHS:
        raise SourceFormatError(f"Unknown month: {value!r}")
    try:
        return datetime(year, MONTHS[month], day).date().isoformat()
    except ValueError as exc:
        raise SourceFormatError(f"Invalid date: {value!r}") from exc


def nonnegative_number(value: str, field: str) -> float:
    s = value.strip().replace(",", "").replace("*", "")
    if not s or s in {"—", "–", "-"} or re.search(r"closed|no sampl", s, re.I):
        return np.nan
    if not re.fullmatch(r"\d+", s):
        raise SourceFormatError(f"Unrecognized {field}: {value!r}")
    return float(s)


def find_year_table(html: bytes | str, year: int | None = None):
    soup = BeautifulSoup(html, "html.parser")
    matches = []
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        name = heading.get_text(" ", strip=True)
        if not re.fullmatch(r"20\d{2}", name):
            continue
        for element in heading.find_all_next(["table", "h1", "h2", "h3", "h4", "h5", "h6"]):
            if element.name == "table":
                matches.append((int(name), element))
                break
            if re.fullmatch(r"20\d{2}", element.get_text(" ", strip=True)):
                break
    if not matches:
        raise SourceFormatError("No year-labeled WDFW creel tables")
    selected = year if year is not None else max(y for y, _ in matches)
    tables = [table for y, table in matches if y == selected]
    if len(tables) != 1:
        raise SourceFormatError(f"Expected one table for {selected}, found {len(tables)}")
    return selected, tables[0]


def parse_wdfw(html: bytes | str, year: int | None = None):
    """Return source rows and rejected rows; rejects block automated promotion."""
    selected, table = find_year_table(html, year)
    tr = table.find_all("tr")
    if not tr:
        raise SourceFormatError("Empty WDFW table")
    headers = [re.sub(r"[^a-z0-9]+", " ", c.get_text(" ", strip=True).lower()).strip()
               for c in tr[0].find_all(["th", "td"], recursive=False)]
    # WDFW changes table headers between recent and historical seasons.
    # Preserve the original column labels, but normalize known synonyms.
    aliases = {
        "date": ["date"],
        "boats": ["boats", "number of boats"],
        "anglers": ["anglers", "number of anglers"],
        "chinook kept": ["chinook kept"],
        "coho kept": ["coho kept"],
    }
    indices = {}
    for canonical, variants in aliases.items():
        matches = [i for i, header in enumerate(headers) if header in variants]
        if len(matches) != 1:
            raise SourceFormatError(f"Unknown or ambiguous WDFW {canonical} column: {headers}")
        indices[canonical] = matches[0]
    note_idx = next((i for i, col in enumerate(headers)
                     if col in {"comment", "comments", "retention allowed", "notes"}), None)
    rows, rejects = [], []
    previous_date = None
    previous_stratum_note = None
    for pos, element in enumerate(tr[1:], start=2):
        cells = [c.get_text(" ", strip=True)
                 for c in element.find_all(["td", "th"], recursive=False)]
        if not any(cells):
            continue
        try:
            # 2014-2015 report HTML uses row-spanned dates for a
            # second charter OR private-boat stratum. The 2015-09-16
            # continuation is "4 | 7 | [blank] | 0 | Private boats."
            # after a dated "Charters." row. The leading 4 is BOATS,
            # not an August/September day. Require a recognizable
            # complementary stratum, shape, and an immediately preceding
            # dated sampling stratum before assigning the same date.
            stratum_label = (
                cells[-1].strip() if cells and cells[-1] else ""
            )
            stratum_name = re.fullmatch(
                r"(?:private boats?|charters?)\.?\s*",
                stratum_label, re.I
            )
            prior_stratum_name = (
                re.fullmatch(
                    r"(?:private boats?|charters?)\.?\s*",
                    previous_stratum_note or "", re.I
                ) if previous_date is not None else None
            )
            short_continuation = bool(
                len(cells) == len(headers) - 1 and cells
                and re.fullmatch(r"\d[\d,]*", cells[0])
            )
            blank_date_continuation = bool(
                len(cells) == len(headers) and cells and not cells[0]
            )
            is_stratum_continuation = bool(
                stratum_name and prior_stratum_name
                and (short_continuation or blank_date_continuation)
                and stratum_name.group(0).lower().rstrip(". ")
                != prior_stratum_name.group(0).lower().rstrip(". ")
            )
            if is_stratum_continuation and short_continuation:
                cells = [""] + cells
            if len(cells) <= max(indices.values()):
                raise SourceFormatError("Missing WDFW columns")
            raw = {field: cells[i] for field, i in indices.items()}
            if not raw["date"]:
                if not is_stratum_continuation:
                    raise SourceFormatError(
                        "Undated row is not a recognized charter/private-boat stratum"
                    )
                day = previous_date
            else:
                day = date_from_report(raw["date"], selected)
                previous_date = day
                previous_stratum_note = None
            numbers = {key: nonnegative_number(raw[key], key)
                       for key in ["boats", "anglers", "chinook kept", "coho kept"]}
            note = cells[note_idx] if note_idx is not None and len(cells) > note_idx else ""
            lower = note.lower()
            sampled = bool(np.isfinite(numbers["anglers"]) and numbers["anglers"] > 0
                           and not re.search(r"no sampl|closed to salmon angling", lower))
            explicit = note_idx is not None and headers[note_idx] == "retention allowed"
            chinook_closed = bool(
                (explicit and "chinook" not in lower)
                or re.search(r"coho only|release all chinook|chinook retention closed", lower)
                or re.search(r"retention closed|closed", raw["chinook kept"], re.I)
            )
            # WDFW's older "Comments" tables may say "Hatchery Coho"
            # when that is the *only* legal retained species. Such rows
            # are not observed zero Chinook fishing-quality outcomes.
            if (note_idx is not None and headers[note_idx] in {"comment", "comments", "notes"}
                    and re.fullmatch(r"(?:hatchery )?coho", lower)):
                chinook_closed = True
            coho_closed = bool(
                (explicit and "coho" not in lower)
                or re.search(r"chinook only|release all coho|coho retention closed", lower)
                or re.search(r"retention closed|closed", raw["coho kept"], re.I)
            )
            # WDFW's 2018–2019 tables explicitly mark asterisked kept
            # Chinook as ILLEGAL retention reported to enforcement. The
            # numeric count is preserved for QA but cannot be a lawful
            # retained-Chinook CPUE training label, even without a note
            # in the individual row.
            chinook_illegal_asterisk = bool(
                selected in {2018, 2019} and "*" in raw["chinook kept"]
            )
            if chinook_illegal_asterisk:
                chinook_closed = True
            # The 2020 Aug 27 "Chinook retention closed" source comment
            # announces the *next day's* closure. Joint managers confirmed
            # Chinook retention remained legal THROUGH Aug 27; excluding
            # the day's 106 kept Chinook would erase a legitimate sample.
            # https://wdfw.wa.gov/sites/default/files/2020-08/08-27-20_fall_fact_sheet_no3_final.pdf
            future_effective_closure_notice = bool(
                selected == 2020 and day == "2020-08-27"
                and "chinook retention closed" in lower
            )
            if future_effective_closure_notice:
                chinook_closed = False
            # Source notes can contradict the recorded catch counts,
            # e.g., a "Chinook retention closed" note alongside 106 kept.
            # Flag ambiguity for agency verification rather than assuming
            # an enforcement date or treating a closed fishery as good CPUE.
            chinook_note_conflict = bool(
                chinook_closed and np.isfinite(numbers["chinook kept"])
                and numbers["chinook kept"] > 0
            )
            coho_note_conflict = bool(
                coho_closed and np.isfinite(numbers["coho kept"])
                and numbers["coho kept"] > 0
            )
            if stratum_name:
                previous_stratum_note = stratum_label
            else:
                previous_stratum_note = None
            rows.append({
                "date": day, "year": selected, "source_row": pos,
                "anglers": numbers["anglers"] if sampled else np.nan,
                "boats": numbers["boats"] if sampled else np.nan,
                "chinook_kept": numbers["chinook kept"] if sampled and not chinook_closed else np.nan,
                "coho_kept": numbers["coho kept"] if sampled and not coho_closed else np.nan,
                "sample_valid": sampled, "chinook_closed": chinook_closed,
                "coho_closed": coho_closed,
                "chinook_retention_note_conflict": chinook_note_conflict,
                "coho_retention_note_conflict": coho_note_conflict,
                "chinook_closure_notice_effective_after_day": future_effective_closure_notice,
                "chinook_illegal_retention_asterisk": chinook_illegal_asterisk,
                # Raw documented kept counts are distinct from legally kept
                # CPUE. Illegal retention still confirms at least that many
                # encountered fish. This is a lower-bound, reporting-biased
                # observation, never the same target as lawful harvest.
                "chinook_reported_kept_any_status": (
                    numbers["chinook kept"] if sampled else np.nan
                ),
                "coho_reported_kept_any_status": (
                    numbers["coho kept"] if sampled else np.nan
                ),
                "retention_notes": note, "raw_date": raw["date"],
            })
        except SourceFormatError as exc:
            rejects.append({"year": selected, "source_row": pos, "raw_cells": repr(cells),
                            "error": str(exc)})
    if not rows:
        raise SourceFormatError(f"No usable daily WDFW rows for {selected}")
    return (pd.DataFrame(rows),
            pd.DataFrame(rejects, columns=["year", "source_row", "raw_cells", "error"]))


def aggregate_wdfw(rows: pd.DataFrame) -> pd.DataFrame:
    """Sum catches and effort before forming CPUE; incomplete days stay missing."""
    records = []
    for day, block in rows.groupby("date", sort=True):
        record = {"date": day, "year": int(block.year.iloc[0]),
                  "source_rows": len(block), "sample_rows": int(block.sample_valid.sum())}
        for species in ("chinook", "coho"):
            valid = block.sample_valid & block[f"{species}_kept"].notna()
            valid &= ~block[f"{species}_closed"]
            complete = bool(valid.all())
            kept = float(block[f"{species}_kept"].sum()) if complete else np.nan
            effort = float(block.anglers.sum()) if complete else np.nan
            # Keep *reported fish caught* even if they were illegally
            # retained. Legal CPUE above is still NaN on prohibited days.
            # The separate raw-kept rate is an exploratory observation
            # signal, not a complete encounter rate (released fish unknown)
            # and not eligible for standard benchmark training.
            raw_col = f"{species}_reported_kept_any_status"
            complete_raw = bool(
                block.sample_valid.all()
                and block[raw_col].notna().all()
                and block.anglers.notna().all()
                and block.anglers.gt(0).all()
            )
            raw_kept = float(block[raw_col].sum()) if complete_raw else np.nan
            flagged_illegal = bool(
                species == "chinook"
                and block["chinook_illegal_retention_asterisk"].any()
            )
            flagged_count = (
                float(block.loc[
                    block["chinook_illegal_retention_asterisk"],
                    "chinook_reported_kept_any_status",
                ].sum())
                if flagged_illegal and complete_raw else np.nan
            )
            # A closed-species zero retained count is not evidence that no
            # fish were hooked and released. Preserve such a day as missing.
            raw_rate_usable = (
                complete_raw and raw_kept >= 0
                and (raw_kept > 0 or complete)
            )
            record.update({
                f"{species}_kept": kept,
                f"{species}_anglers": effort,
                f"{species}_cpue": (
                    kept / effort if complete and effort > 0 else np.nan
                ),
                f"{species}_complete": complete,
                f"{species}_reported_kept_any_status": raw_kept,
                f"{species}_reported_kept_any_status_cpue_candidate": (
                    raw_kept / float(block.anglers.sum())
                    if raw_rate_usable else np.nan
                ),
                f"{species}_retention_note_conflict": bool(
                    block[f"{species}_retention_note_conflict"].any()
                ),
            })
            if species == "chinook":
                record.update({
                    "chinook_illegal_retention_documented": flagged_illegal,
                    "chinook_documented_illegal_kept": flagged_count,
                })
        records.append(record)
    return pd.DataFrame(records)


def parse_noaa_predictions(data: bytes | str):
    """Only NOAA *predictions* in local station time; never observed tide."""
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig")
    frame = pd.read_csv(StringIO(data), dtype=str)
    frame.columns = frame.columns.str.strip()
    if not {"Date Time", "Prediction", "Type"}.issubset(frame.columns) or frame.empty:
        raise SourceFormatError("Unexpected or empty NOAA high/low prediction feed")
    dt = pd.to_datetime(frame["Date Time"].str.strip(), errors="coerce")
    height = pd.to_numeric(frame["Prediction"], errors="coerce")
    kind = frame["Type"].str.upper().str.strip()
    if dt.isna().any() or height.isna().any() or (~kind.isin(["H", "L"])).any():
        raise SourceFormatError("Invalid NOAA tide timestamp, height, or H/L type")
    events = pd.DataFrame({"datetime_local": dt, "predicted_height_ft": height, "type": kind})
    if events.duplicated(["datetime_local", "type"]).any():
        raise SourceFormatError("Duplicate NOAA tide event")
    events = events.sort_values("datetime_local").reset_index(drop=True)
    events["date"] = events.datetime_local.dt.strftime("%Y-%m-%d")
    highs = events[events.type == "H"].groupby("date").predicted_height_ft.max().rename("tide_high_ft")
    lows = events[events.type == "L"].groupby("date").predicted_height_ft.min().rename("tide_low_ft")
    daily = pd.concat([highs, lows], axis=1).sort_index().reset_index()
    daily["tide_range_ft"] = daily.tide_high_ft - daily.tide_low_ft
    return events, daily


def _digest(data: bytes):
    return hashlib.sha256(data).hexdigest()


def stage_snapshots(snapshot_dir: Path, output_dir: Path, year: int | None = None):
    """Create auditable CSVs/manifest; no retraining or auto-release occurs."""
    source_dir, output_dir = Path(snapshot_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    upstream = source_dir / "manifest.json"
    original_manifest = json.loads(upstream.read_text()) if upstream.exists() else {}
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "parser_version": VERSION, "review_required": True,
        "auto_retrain": False, "auto_publish_predictions": False,
        "upstream_manifest_sha256": _digest(upstream.read_bytes()) if upstream.exists() else None,
        "sources": {}, "errors": [],
    }
    sources = {"wdfw_buoy10_index": "wdfw_buoy10_index.html",
               "astoria_tide_predictions": "astoria_tide_predictions.csv"}
    for key, filename in sources.items():
        item = {"file": filename}
        try:
            if original_manifest and original_manifest["sources"][key]["status"] != "downloaded_needs_review":
                raise SourceFormatError(f"Upstream {key} was not downloaded successfully")
            raw = (source_dir / filename).read_bytes()
            item["sha256"] = _digest(raw)
            if original_manifest and original_manifest["sources"][key]["sha256"] != item["sha256"]:
                raise SourceFormatError(f"Checksum mismatch for {key}")
            if key == "wdfw_buoy10_index":
                rows, rejected = parse_wdfw(raw, year)
                daily = aggregate_wdfw(rows)
                rows.to_csv(output_dir / "wdfw_source_rows.csv", index=False)
                daily.to_csv(output_dir / "wdfw_daily_retained_cpue.csv", index=False)
                rejected.to_csv(output_dir / "wdfw_rejected_rows.csv", index=False)
                # Catch totals above plausible legal bag limits or obvious
                # effort inconsistencies require review before any use.
                # This also catches the documented 2025-08-27 source anomaly.
                suspicious = daily.loc[
                    (daily["coho_cpue"] > 3.0)
                    | (daily["chinook_cpue"] > 2.0)
                    | ((daily["sample_rows"] > 0)
                       & ((daily["chinook_anglers"] <= 0) | (daily["coho_anglers"] <= 0)))
                ].copy()
                suspicious.to_csv(output_dir / "wdfw_suspicious_days.csv", index=False)
                item.update({"year": int(rows.year.iloc[0]), "source_rows": len(rows),
                             "daily_rows": len(daily), "rejected_rows": len(rejected),
                             "suspicious_days": len(suspicious),
                             "status": "needs_manual_review"
                             if len(rejected) or len(suspicious) else "staged_needs_review"})
                if len(rejected):
                    report["errors"].append(f"WDFW rejected {len(rejected)} rows: inspect rejected_rows.csv")
                if len(suspicious):
                    report["errors"].append(f"WDFW flagged {len(suspicious)} suspicious days: inspect wdfw_suspicious_days.csv")
            else:
                events, daily = parse_noaa_predictions(raw)
                events.to_csv(output_dir / "astoria_predicted_tide_events.csv", index=False)
                daily.to_csv(output_dir / "astoria_predicted_tides_daily.csv", index=False)
                item.update({"event_rows": len(events), "daily_rows": len(daily),
                             "status": "staged_needs_review"})
        except (OSError, ValueError, UnicodeError, pd.errors.ParserError) as exc:
            item.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
            report["errors"].append(f"{key}: {item['error']}")
        report["sources"][key] = item
    (output_dir / "staging_manifest.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot-dir", type=Path, default=Path("artifacts/source_refresh"))
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/staged"))
    p.add_argument("--wdfw-year", type=int, default=None)
    args = p.parse_args(argv)
    result = stage_snapshots(args.snapshot_dir, args.output_dir, args.wdfw_year)
    for name, value in result["sources"].items():
        print(f"{name}: {value['status']}")
    if result["errors"]:
        raise SystemExit("Unresolved source or parse errors; nothing approved for modeling")
    print("Staged for manual review only; no model was retrained.")


if __name__ == "__main__":
    main()
