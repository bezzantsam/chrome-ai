"""Archive official source bytes and fetch-time evidence in private Supabase.

This is RAW, UNAPPROVED acquisition only. No fish observations, training labels,
2027 prospective scoring, forecast edits, model retraining, or public advice.
Source bytes are SHA-enforced and deduplicated; each retrieval gets a separate,
immutable time-stamped capture record. The cloud server has its own acceptance
time distinct from the claimed client retrieval time.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
import re

from .cloud_automation import (
    ENV_NAME, PROJECT_REF, WRITER_ROLE, validate_writer_connection,
)
from .refresh_sources import download_bytes, source_specs
from .staging import parse_noaa_predictions

MAX_SOURCE_BYTES = 5_000_000
SOURCE_KEYS = frozenset({
    "odfw_columbia_weekly_report",
    "wdfw_buoy10_index",
    "astoria_tide_predictions",
    "noaa_ndbc_46029_realtime",
})


def approved_source_specs(today: date) -> dict:
    """Current TLS-verified providers; the retired ODFW legacy host is excluded.

    The replacement is a WEEKLY Columbia report, not ODFW's old daily creel
    index. It cannot produce a WDFW-style daily fishing outcome.
    """
    specs = source_specs(today)
    specs.pop("odfw_creel_index", None)  # legacy host has invalid TLS hostname
    specs["odfw_columbia_weekly_report"] = {
        "url": "https://myodfw.com/recreation-report/fishing-report/columbia-zone",
        "type": "weekly_summary_research_only",
    }
    return specs


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("utf-8")


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def validate_source(key: str, url: str, raw: bytes, today: date) -> dict:
    """Fail closed on unexpected source, provider error response, or format."""
    specs = approved_source_specs(today)
    if key not in SOURCE_KEYS or key not in specs or url != specs[key]["url"]:
        raise ValueError("Unapproved source key or changed URL")
    if (not isinstance(raw, bytes) or not (1 <= len(raw) <= MAX_SOURCE_BYTES)
            or not raw.strip()):
        raise ValueError("Empty, oversized or non-byte source")
    # Only a narrowly chosen provider response format is archived.
    if key in {"wdfw_buoy10_index", "odfw_columbia_weekly_report"}:
        sample = raw[:20_000].lower()
        if b"<html" not in sample and b"<!doctype html" not in sample:
            raise ValueError("Official creel source did not return HTML")
        if (key == "wdfw_buoy10_index" and b"buoy" not in raw.lower()):
            raise ValueError("WDFW source does not identify Buoy 10")
    if key == "odfw_columbia_weekly_report" and b"columbia" not in raw.lower():
        raise ValueError("ODFW weekly page does not identify Columbia River")
    if key == "astoria_tide_predictions":
        sample = raw[:3000].decode("utf-8-sig", errors="replace")
        if not sample.lstrip().startswith("Date Time") or '"error"' in sample.lower():
            raise ValueError("NOAA returned an error or unexpected CSV")
        events, daily = parse_noaa_predictions(raw)
        if events.empty or daily.empty:
            raise ValueError("NOAA predicted tide source has no usable rows")
    if key == "noaa_ndbc_46029_realtime":
        # The raw real-time file is not licensed for forecast-ahead same-day
        # features; it is archived only as a retrospective observation feed.
        if not raw.lstrip().startswith(b"#") or b"WDIR" not in raw[:1000]:
            raise ValueError("NDBC realtime response missing known text header")
    return {
        "source_type": specs[key]["type"],
        "review_required": True,
        "approved_for_training": False,
        "approved_for_forecast": False,
        "approved_for_scoring": False,
        "capture_format": "verified_tls_original_bytes",
    }


def make_capture(key: str, url: str, raw: bytes, retrieved_at: datetime,
                 *, today: date) -> dict:
    if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
        raise ValueError("Capture time must include UTC offset")
    metadata = validate_source(key, url, raw, today)
    at = retrieved_at.astimezone(timezone.utc).isoformat()
    digest = sha256(raw)
    identity = {
        "source_key": key,
        "source_url": url,
        "sha256": digest,
        "retrieved_at_utc": at,
    }
    return {
        "capture_id": sha256(canonical(identity)),
        **identity,
        "data_status": "raw_needs_review",
        "metadata": metadata,
        "byte_count": len(raw),
        "content": raw,
    }


def verify_connection(conn) -> None:
    """Read-only identity and role checks; no privileged credentials."""
    if conn.execute("select current_user").fetchone() != (WRITER_ROLE,):
        raise ValueError("Not the dedicated limited Chrome-AI writer")
    if conn.execute("select project_ref from chrome_ai.project_identity").fetchall() != [(PROJECT_REF,)]:
        raise ValueError("Not the isolated Chrome-AI project")


def archive_capture(conn, payload: dict) -> str:
    """Insert data and capture in one transaction; exact duplicates are verified."""
    with conn.transaction():
        verify_connection(conn)
        conn.execute(
            "insert into chrome_ai.source_blobs(sha256, content) "
            "values (%s, %s) on conflict (sha256) do nothing",
            (payload["sha256"], payload["content"]),
        )
        blob = conn.execute(
            "select byte_count, encode(extensions.digest(content, 'sha256'), 'hex') "
            "from chrome_ai.source_blobs where sha256 = %s",
            (payload["sha256"],),
        ).fetchone()
        if blob != (payload["byte_count"], payload["sha256"]):
            raise ValueError("Cloud raw-source integrity check failed")
        conn.execute(
            """
            insert into chrome_ai.source_captures (
              capture_id, source_key, source_url, sha256,
              retrieved_at_utc, metadata
            ) values (%s,%s,%s,%s,%s,%s)
            on conflict (capture_id) do nothing
            """,
            (payload["capture_id"], payload["source_key"], payload["source_url"],
             payload["sha256"], payload["retrieved_at_utc"],
             __import__("psycopg").types.json.Jsonb(payload["metadata"])),
        )
        record = conn.execute(
            "select source_key, source_url, sha256, "
            "retrieved_at_utc, data_status, metadata, accepted_at_utc "
            "from chrome_ai.source_captures where capture_id = %s",
            (payload["capture_id"],),
        ).fetchone()
        if record is None:
            raise ValueError("Source capture is absent after archive write")
        key, url, sha, retrieved, status, metadata, accepted = record
        if (key != payload["source_key"] or url != payload["source_url"]
                or sha != payload["sha256"]
                or retrieved.astimezone(timezone.utc).isoformat()
                    != payload["retrieved_at_utc"]
                or status != "raw_needs_review"
                or metadata != payload["metadata"]):
            raise ValueError("Existing source capture conflicts with incoming evidence")
        if (accepted - retrieved).total_seconds() < -30:
            raise ValueError("Database timestamp precedes source retrieval")
        return payload["capture_id"]


def run(*, preflight: bool = False, fetch=download_bytes,
        clock=lambda: datetime.now(timezone.utc)) -> dict:
    conninfo = os.environ.get(ENV_NAME, "")
    validate_writer_connection(conninfo)
    import psycopg
    with psycopg.connect(conninfo, connect_timeout=15,
                         application_name="chrome_ai_source_archive") as conn:
        verify_connection(conn)
        if preflight:
            conn.execute("select count(*) from chrome_ai.source_blobs").fetchone()
            conn.execute("select count(*) from chrome_ai.source_captures").fetchone()
            return {"status": "source_archive_preflight_no_write"}

        today = clock().astimezone(timezone.utc).date()
        sources = approved_source_specs(today)
        successes, failures = [], []
        # Independent transactions: an unavailable ODFW webpage cannot erase
        # a valid WDFW or NOAA capture.
        for key, spec in sources.items():
            try:
                raw = fetch(spec["url"])
                retrieved = clock()
                payload = make_capture(key, spec["url"], raw, retrieved, today=today)
                capture_id = archive_capture(conn, payload)
                successes.append({
                    "source": key, "sha256": payload["sha256"],
                    "capture_id": capture_id, "byte_count": payload["byte_count"],
                })
            except Exception as exc:
                failures.append({"source": key, "error_type": type(exc).__name__,
                                 "detail": str(exc)[:200]})
        return {
            "status": "archived_for_review" if not failures else "partial_failure",
            "archived": successes,
            "failures": failures,
            "approved_observations": 0,
            "forecasts_changed": 0,
        }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="Database read only")
    mode.add_argument("--archive", action="store_true", help="Capture allowed raw providers")
    args = parser.parse_args(argv)
    output = run(preflight=args.preflight)
    print(json.dumps(output, sort_keys=True))
    if output.get("failures"):
        raise SystemExit("One or more sources failed; successful captures remain archived")


if __name__ == "__main__":
    main()
