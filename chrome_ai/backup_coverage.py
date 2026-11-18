"""Compare a verified app-data backup with operator-retained archive-run evidence.

Evidence is supplied privately; this offline tool does not authenticate GitHub's
API, establish storage durability, or approve observations. It prints counts,
not capture identifiers, hashes, source bytes or forecast values.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re

from .private_cloud_backup import verify_bundle

BACKUP_WORKFLOW = "Chrome AI independent private app-data backup"
ARCHIVE_WORKFLOW = "Chrome AI permanent official-source archive"
HEX = re.compile(r"^[0-9a-f]{64}$")


def timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError("Evidence timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Evidence timestamp requires a timezone")
    return parsed.astimezone(timezone.utc)


def checked_run(run: dict, workflow: str) -> tuple[datetime, datetime]:
    if (not isinstance(run, dict) or run.get("workflowName") != workflow
            or run.get("event") not in {"schedule", "workflow_dispatch", "push"}
            or run.get("status") != "completed" or run.get("conclusion") != "success"
            or not isinstance(run.get("databaseId"), int) or isinstance(run["databaseId"], bool)
            or run["databaseId"] <= 0):
        raise ValueError("Run metadata is incomplete or does not identify a successful workflow")
    start, end = timestamp(run.get("createdAt")), timestamp(run.get("updatedAt"))
    if end < start:
        raise ValueError("Run completion precedes its creation")
    return start, end


def identity(item: dict) -> tuple[str, str]:
    if not isinstance(item, dict):
        raise ValueError("Capture identity is malformed")
    capture, digest = item.get("capture_id"), item.get("sha256")
    if not isinstance(capture, str) or not isinstance(digest, str) or not HEX.fullmatch(capture) or not HEX.fullmatch(digest):
        raise ValueError("Capture identity is malformed")
    return capture, digest


def check_coverage(backup_dir: Path, evidence: dict) -> dict:
    verify_bundle(backup_dir)
    manifest = json.loads((backup_dir / "manifest.json").read_text())
    if not isinstance(evidence, dict):
        raise ValueError("Evidence must be an object")
    run = evidence.get("backup_run")
    start, end = checked_run(run, BACKUP_WORKFLOW)
    snapshot = timestamp(manifest.get("created_at_utc"))
    if not start <= snapshot <= end:
        raise ValueError("Backup snapshot is outside the supplied run")
    archives = evidence.get("archives")
    if not isinstance(archives, list) or not archives:
        raise ValueError("At least one archive run is required")
    with gzip.open(backup_dir / "source_captures.jsonl.gz", "rt", encoding="utf-8") as fh:
        present = {identity(json.loads(line)) for line in fh}
    with gzip.open(backup_dir / "source_blobs.jsonl.gz", "rt", encoding="utf-8") as fh:
        blobs = {json.loads(line).get("sha256") for line in fh}
    if any(digest not in blobs for _, digest in present):
        raise ValueError("Backup contains a capture without its referenced source blob")
    expected = set()
    ids = set()
    for entry in archives:
        if not isinstance(entry, dict):
            raise ValueError("Archive evidence is malformed")
        archive_run, result = entry.get("run"), entry.get("result")
        _, finished = checked_run(archive_run, ARCHIVE_WORKFLOW)
        if finished > snapshot:
            raise ValueError("Archive finished after the backup snapshot; coverage is unknown")
        if archive_run["databaseId"] in ids:
            raise ValueError("Duplicate archive run")
        ids.add(archive_run["databaseId"])
        if (not isinstance(result, dict) or result.get("status") != "archived_for_review"
                or result.get("failures") != [] or not isinstance(result.get("archived"), list)
                or not result["archived"]):
            raise ValueError("Archive result is incomplete or reports failures")
        pairs = [identity(item) for item in result["archived"]]
        if len(set(pairs)) != len(pairs):
            raise ValueError("Duplicate expected capture identity")
        expected.update(pairs)
    missing = expected - present
    return {"status": "complete" if not missing else "missing_expected_captures",
            "backup_run_id": run["databaseId"], "backup_event": run["event"],
            "backup_capture_count": len(present), "archive_run_count": len(archives),
            "expected_capture_count": len(expected), "matched_capture_count": len(expected) - len(missing),
            "missing_capture_count": len(missing), "run_metadata_authentication": "operator_supplied",
            "durability": "not_established"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--evidence-json", type=Path, required=True)
    args = parser.parse_args()
    report = check_coverage(args.backup_dir, json.loads(args.evidence_json.read_text()))
    print(json.dumps(report, sort_keys=True))
    if report["missing_capture_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
