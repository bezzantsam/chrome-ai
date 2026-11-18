"""Synthetic coverage tests; no source rows or production credentials."""
import gzip
import json
import pytest

from chrome_ai import backup_coverage as coverage


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(coverage, "verify_bundle", lambda path: {"tables_verified": 9})
    (tmp_path / "manifest.json").write_text(json.dumps({"created_at_utc": "2026-11-18T19:30:30Z"}))
    def write(name, rows):
        with gzip.open(tmp_path / name, "wt", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
    first = {"capture_id": "a" * 64, "sha256": "b" * 64}
    write("source_captures.jsonl.gz", [first])
    write("source_blobs.jsonl.gz", [{"sha256": first["sha256"]}])
    backup = {"databaseId": 2, "workflowName": coverage.BACKUP_WORKFLOW,
              "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
              "createdAt": "2026-11-18T19:30:00Z", "updatedAt": "2026-11-18T19:31:00Z"}
    archive = {"databaseId": 1, "workflowName": coverage.ARCHIVE_WORKFLOW,
               "event": "schedule", "status": "completed", "conclusion": "success",
               "createdAt": "2026-11-16T22:55:00Z", "updatedAt": "2026-11-16T22:56:00Z"}
    evidence = {"backup_run": backup, "archives": [{"run": archive, "result": {
        "status": "archived_for_review", "failures": [], "archived": [first]}}]}
    return tmp_path, evidence, write


def test_coverage_matches_and_labels_manual_vs_scheduled(prepared):
    path, evidence, _ = prepared
    report = coverage.check_coverage(path, evidence)
    assert report["status"] == "complete"
    assert (report["expected_capture_count"], report["matched_capture_count"]) == (1, 1)
    assert report["backup_event"] == "workflow_dispatch"
    assert report["durability"] == "not_established"
    evidence["backup_run"]["event"] = "schedule"
    assert coverage.check_coverage(path, evidence)["backup_event"] == "schedule"


def test_missing_or_changed_capture_is_reported_without_values(prepared):
    path, evidence, _ = prepared
    evidence["archives"][0]["result"]["archived"][0]["sha256"] = "c" * 64
    report = coverage.check_coverage(path, evidence)
    assert report["status"] == "missing_expected_captures"
    assert report["missing_capture_count"] == 1
    assert "c" * 64 not in json.dumps(report)


def test_capture_without_blob_is_rejected(prepared):
    path, evidence, write = prepared
    write("source_blobs.jsonl.gz", [])
    with pytest.raises(ValueError, match="without its referenced source blob"):
        coverage.check_coverage(path, evidence)


def test_late_archive_and_partial_failure_are_not_claimed_complete(prepared):
    path, evidence, _ = prepared
    entry = evidence["archives"][0]
    entry["run"]["updatedAt"] = "2026-11-18T20:00:00Z"
    with pytest.raises(ValueError, match="after the backup snapshot"):
        coverage.check_coverage(path, evidence)
    entry["run"]["updatedAt"] = "2026-11-16T22:56:00Z"
    entry["result"]["failures"] = [{"source": "example"}]
    with pytest.raises(ValueError, match="incomplete or reports failures"):
        coverage.check_coverage(path, evidence)


def test_unverified_backup_run_or_missing_run_timestamp_is_rejected(prepared):
    path, evidence, _ = prepared
    evidence["backup_run"]["conclusion"] = "failure"
    with pytest.raises(ValueError, match="successful workflow"):
        coverage.check_coverage(path, evidence)
    evidence["backup_run"]["conclusion"] = "success"
    del evidence["backup_run"]["createdAt"]
    with pytest.raises(ValueError, match="timestamp"):
        coverage.check_coverage(path, evidence)
