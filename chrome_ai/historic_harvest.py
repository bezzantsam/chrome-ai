"""Long-haul, resumable archive harvest: historical 46029 and ODFW Buoy 10 PDFs.

Pure acquisition with SHA-256 and fail-closed source format checks, no parser
promotion, no model training, no speculative zero catch/observations.
See NOAA station history for *published* stdmet coverage (1984–1987, 1991–2013).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import time

from .odfw_reports import REPORT_YEARS, report_url
from .refresh_sources import download_bytes

# NOAA NDBC station history lists no 46029 standard meteorological files for
# 1988–1990; do not request them or imply the missing years mean zero weather.
NDBC_EARLY_YEARS = tuple(range(1984, 1988)) + tuple(range(1991, 2014))
NDBC_BASE = "https://www.ndbc.noaa.gov/data/historical/stdmet"
NDBC_STATION = "46029"
PARSER_VERSION = "raw-source-harvest/0.1"


def tasks(*, start_year: int = 1984, end_year: int = 2013,
          include_odfw: bool = True) -> list[dict]:
    if not 1984 <= start_year <= end_year <= 2013:
        raise ValueError("Early NOAA 46029 raw archive range must be 1984–2013")
    entries = [
        {"key": f"ndbc_46029_stdmet_{year}", "kind": "ndbc_stdmet_gzip",
         "year": year, "filename": f"46029h{year}.txt.gz",
         "url": f"{NDBC_BASE}/46029h{year}.txt.gz"}
        for year in NDBC_EARLY_YEARS
        if start_year <= year <= end_year
    ]
    if include_odfw:
        entries += [
            {"key": f"odfw_buoy10_{year}", "kind": "odfw_buoy10_pdf",
             "year": year, "filename": f"B10_{year}.pdf", "url": report_url(year)}
            for year in REPORT_YEARS
        ]
    return entries


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _validate_payload(raw: bytes, kind: str) -> dict:
    if kind == "odfw_buoy10_pdf":
        if not raw.startswith(b"%PDF-") or len(raw) < 500:
            raise ValueError("ODFW response is not a plausible PDF")
        if b"%%EOF" not in raw[-4096:]:
            raise ValueError("ODFW PDF appears truncated (missing EOF)")
        return {"bytes": len(raw), "content_type_verified": "PDF signature and EOF"}
    if kind == "ndbc_stdmet_gzip":
        if not raw.startswith(b"\x1f\x8b"):
            raise ValueError("NDBC response is not a gzip archive")
        try:
            decoded = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise ValueError("NDBC archive gzip is corrupt or truncated") from exc
        if len(decoded) > 40_000_000:
            raise ValueError("NDBC uncompressed archive exceeds 40 MB")
        lines = decoded.splitlines()
        if len(lines) < 3 or not lines[0].lstrip().startswith(b"#"):
            raise ValueError("NDBC archive has no supported header/observations")
        return {"bytes": len(raw), "uncompressed_bytes": len(decoded),
                "raw_lines": len(lines), "header_preview": lines[0][:200].decode("latin-1"),
                "content_type_verified": "gzip CRC and header"}
    raise ValueError(f"Unexpected source kind {kind}")


def harvest(
    output_dir: Path, *, start_year: int = 1984, end_year: int = 2013,
    include_odfw: bool = True, fetch=download_bytes,
    retry_attempts: int = 2, courtesy_seconds: float = 1.2,
    sleep_func=time.sleep,
) -> dict:
    if retry_attempts < 1 or retry_attempts > 5 or courtesy_seconds < 0:
        raise ValueError("Retry attempts must be 1–5, delay must be nonnegative")
    items = tasks(start_year=start_year, end_year=end_year, include_odfw=include_odfw)
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    prior_path = folder / "historical_source_inventory.json"
    try:
        prior = json.loads(prior_path.read_text()) if prior_path.is_file() else {}
    except (ValueError, OSError):
        prior = {}
    existing = {row.get("key"): row for row in prior.get("records", [])
                if isinstance(row, dict)}
    result = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_list": "NDBC station 46029 published stdmet years 1984–1987, 1991–2013; ODFW 2023–2026",
        "source_inventory_url": "https://www.ndbc.noaa.gov/station_history.php?station=46029",
        "parser_version": PARSER_VERSION,
        "approved_for_modeling": False, "review_required": True,
        "training_or_prediction_triggered": False,
        "records": [], "failures": [],
    }
    for index, item in enumerate(items):
        path = folder / item["filename"]
        previous = existing.get(item["key"], {})
        reused = False
        record = {**item, "status": "failed", "reused": False}
        # Only skip existing bytes if source metadata, SHA, and format all match.
        if (previous.get("status") == "downloaded_needs_review"
                and previous.get("url") == item["url"]
                and previous.get("kind") == item["kind"]
                and path.is_file()):
            local = path.read_bytes()
            if _digest(local) == previous.get("sha256"):
                try:
                    fields = _validate_payload(local, item["kind"])
                    record.update({
                        "status": "downloaded_needs_review",
                        "sha256": _digest(local),
                        **fields, "reused": True,
                        "retrieved_utc": previous.get("retrieved_utc"),
                    })
                    reused = True
                except ValueError:
                    pass
        if not reused:
            if index > 0 and courtesy_seconds:
                sleep_func(courtesy_seconds)
            for attempt in range(1, retry_attempts + 1):
                try:
                    # pdf and gzip all fit under the download_bytes 5 MB cap.
                    raw = fetch(item["url"])
                    detail = _validate_payload(raw, item["kind"])
                    # Save only *after* a complete valid raw container is seen.
                    path.write_bytes(raw)
                    record.update({
                        "status": "downloaded_needs_review",
                        "sha256": _digest(raw), **detail,
                        "reused": False, "retrieved_utc":
                        datetime.now(timezone.utc).isoformat(),
                        "attempts": attempt,
                    })
                    break
                except (OSError, ValueError) as exc:
                    record["error"] = f"{type(exc).__name__}: {exc}"
                    if attempt < retry_attempts:
                        sleep_func(max(courtesy_seconds, 1.0))
        result["records"].append(record)
        if record["status"] == "failed":
            result["failures"].append(f"{item['key']}: {record.get('error', 'unknown')}")
        prior_path.write_text(json.dumps(result, indent=2) + "\n")
        print(f"{item['key']}: {record['status']}"
              f" ({'reused' if record['reused'] else 'download attempted'})",
              flush=True)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-year", type=int, default=1984)
    p.add_argument("--end-year", type=int, default=2013)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/historic_raw"))
    p.add_argument("--skip-odfw", action="store_true")
    p.add_argument("--delay-seconds", type=float, default=1.2)
    args = p.parse_args(argv)
    result = harvest(
        args.output_dir, start_year=args.start_year, end_year=args.end_year,
        include_odfw=not args.skip_odfw, courtesy_seconds=args.delay_seconds,
    )
    good = sum(x["status"] == "downloaded_needs_review" for x in result["records"])
    print(f"Historic raw archive: {good}/{len(result['records'])} fetched or verified, "
          f"{len(result['failures'])} failures. No models trained.",
          flush=True)
    if result["failures"]:
        raise SystemExit("Some historical sources need review; inventory retained")


if __name__ == "__main__":
    main()
