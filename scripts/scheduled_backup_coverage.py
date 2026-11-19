"""Check an exact GitHub backup artifact using privately fetched archive evidence."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from chrome_ai.backup_coverage import (
    ARCHIVE_WORKFLOW,
    BACKUP_WORKFLOW,
    check_coverage,
    checked_run,
    identity,
    timestamp,
)
from chrome_ai.private_cloud_backup import MAX_UNCOMPRESSED_BYTES, TABLE_PK

REPO = "bezzantsam/chrome-ai"
ACTIONS = f"repos/{REPO}/actions"
BACKUP_ID = 417676870
ARCHIVE_ID = 416958591
CAPTURE_STEP = "Capture source bytes, hash and server timestamps"
PREFLIGHT_STEP = "Read-only archive preflight"
BUNDLE_FILES = {"manifest.json", "schema.json", *(f"{table}.jsonl.gz" for table in TABLE_PK)}
MAX_ZIP_CONTENT_BYTES = MAX_UNCOMPRESSED_BYTES + 5_000_000


def gh(*args: str) -> str:
    # Keep response bodies and CLI errors out of workflow output.
    result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError("GitHub evidence request failed")
    return result.stdout


def api(path: str, *filters: str, paginated: bool = False):
    args = ["api", "--method", "GET", f"{ACTIONS}/{path}"]
    if paginated:
        args += ["--paginate", "--slurp"]
    for value in filters:
        args += ["-f", value]
    return json.loads(gh(*args))


def metadata(run: dict, workflow_id: int, name: str) -> dict:
    if (run["workflow_id"] != workflow_id or run["name"] != name
            or run["head_branch"] != "main" or run["head_repository"]["full_name"] != REPO):
        raise ValueError("Run is outside the reviewed default-branch workflow")
    normalized = {
        "databaseId": run["id"], "workflowName": run["name"], "event": run["event"],
        "status": run["status"], "conclusion": run["conclusion"],
        "createdAt": run["run_started_at"], "updatedAt": run["updated_at"],
    }
    checked_run(normalized, name)
    return normalized


def capture_result(run: dict) -> dict | None:
    response = api(f"runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "per_page=100")
    jobs = response["jobs"]
    if len(jobs) != 1 or jobs[0]["name"] != "archive-official-raw-sources":
        raise ValueError("Archive attempt has an unexpected job layout")
    job = jobs[0]
    steps = {step["name"]: step["conclusion"] for step in job["steps"]}
    if (run["event"] == "workflow_dispatch" and steps.get(CAPTURE_STEP) == "skipped"
            and steps.get(PREFLIGHT_STEP) == "success"):
        return None
    if job["conclusion"] != "success" or steps.get(CAPTURE_STEP) != "success":
        raise ValueError("Archive attempt has no successful capture step")
    log = gh("api", "--allow-escape-sequences", f"{ACTIONS}/jobs/{job['id']}/logs")
    results = []
    for line in log.splitlines():
        _, _, body = line.partition(" ")  # GitHub job-log timestamp prefix
        if body.startswith("{"):
            candidate = json.loads(body)
            if isinstance(candidate, dict) and candidate.get("status") == "archived_for_review":
                results.append(candidate)
    if len(results) != 1:
        raise ValueError("Archive attempt has no unique completed capture result")
    return results[0]


def exact_attempt(run_id: int, number: int) -> dict:
    attempt = api(f"runs/{run_id}/attempts/{number}")
    if attempt["id"] != run_id or attempt["run_attempt"] != number:
        raise ValueError("GitHub returned unexpected run attempt metadata")
    return attempt


def successful_attempts(run: dict, workflow_id: int, name: str, snapshot: datetime):
    # GitHub's run listing reflects the latest attempt, even when that attempt
    # started or completed after the snapshot under review.
    for number in range(1, run["run_attempt"] + 1):
        attempt = exact_attempt(run["id"], number)
        if attempt["status"] != "completed" or attempt["conclusion"] != "success":
            continue
        normalized = metadata(attempt, workflow_id, name)
        if timestamp(normalized["updatedAt"]) <= snapshot:
            yield attempt, normalized


def archive_evidence(run: dict, snapshot: datetime) -> dict | None:
    captures = {}
    archive = None
    for attempt, normalized in successful_attempts(run, ARCHIVE_ID, ARCHIVE_WORKFLOW, snapshot):
        result = capture_result(attempt)
        if result is None:
            continue
        if result.get("failures") != [] or not isinstance(result.get("archived"), list):
            raise ValueError("Archive attempt result is incomplete")
        pairs = [identity(item) for item in result["archived"]]
        if not pairs or len(set(pairs)) != len(pairs):
            raise ValueError("Archive attempt result has invalid capture coverage")
        captures.update(zip(pairs, result["archived"]))
        archive = normalized
    if archive is None:
        return None
    return {"run": archive, "result": {"status": "archived_for_review",
                                         "failures": [], "archived": list(captures.values())}}


def listed_runs(workflow_id: int, *filters: str) -> list[dict]:
    pages = api(f"workflows/{workflow_id}/runs", "branch=main", *filters,
                "per_page=100", paginated=True)
    runs = [run for page in pages for run in page["workflow_runs"]]
    if len({run["id"] for run in runs}) != len(runs) or len(runs) != pages[0]["total_count"]:
        raise ValueError("Workflow run enumeration was incomplete")
    return runs


def previous_backup_start(backup: dict, snapshot: datetime) -> datetime:
    prior = listed_runs(BACKUP_ID, "event=schedule", f"created=<{backup['created_at']}")
    for run in sorted(prior, key=lambda item: timestamp(item["created_at"]), reverse=True):
        for attempt, normalized in successful_attempts(run, BACKUP_ID, BACKUP_WORKFLOW, snapshot):
            start = timestamp(attempt["created_at"])
            if normalized["event"] != "schedule" or not start < timestamp(backup["created_at"]):
                raise ValueError("Previous scheduled backup has inconsistent metadata")
            return start
    raise ValueError("No previous scheduled backup had completed successfully by the snapshot")


def evidence(backup: dict, backup_dir: Path) -> dict:
    normalized = metadata(backup, BACKUP_ID, BACKUP_WORKFLOW)
    snapshot = timestamp(json.loads((backup_dir / "manifest.json").read_text())["created_at_utc"])
    start = previous_backup_start(backup, snapshot)
    runs = listed_runs(ARCHIVE_ID, f"created={start.isoformat()}..{snapshot.isoformat()}")
    archives = [entry for run in runs if (entry := archive_evidence(run, snapshot)) is not None]
    return {"backup_run": normalized, "archives": archives}


def download_artifact(backup: dict, directory: Path) -> Path:
    run_id = backup["id"]
    name = f"chrome-ai-cloud-backup-{run_id}"
    start = timestamp(backup["run_started_at"])
    end = timestamp(backup["updated_at"])
    pages = api(f"runs/{run_id}/artifacts", f"name={name}", paginated=True)
    artifacts = [artifact for page in pages for artifact in page["artifacts"]
                 if artifact["name"] == name and artifact["workflow_run"]["id"] == run_id
                 and start <= timestamp(artifact["created_at"]) <= end]
    if len(artifacts) != 1 or artifacts[0]["expired"]:
        raise ValueError("Backup attempt artifact is missing or ambiguous")
    artifact = artifacts[0]
    digest = artifact["digest"]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Backup artifact has no supported digest")
    zip_path = directory / "artifact.zip"
    with zip_path.open("wb") as output:
        result = subprocess.run(
            ["gh", "api", "--allow-escape-sequences", f"{ACTIONS}/artifacts/{artifact['id']}/zip"],
            stdout=output, stderr=subprocess.DEVNULL, timeout=90,
        )
    if result.returncode:
        raise ValueError("Artifact download by ID failed")
    with zip_path.open("rb") as downloaded:
        if f"sha256:{hashlib.file_digest(downloaded, 'sha256').hexdigest()}" != digest:
            raise ValueError("Downloaded artifact digest does not match GitHub metadata")
    bundle = directory / "bundle"
    bundle.mkdir()
    with ZipFile(zip_path) as archive:
        files = archive.infolist()
        if (len(files) != len(BUNDLE_FILES) or {file.filename for file in files} != BUNDLE_FILES
                or sum(file.file_size for file in files) > MAX_ZIP_CONTENT_BYTES):
            raise ValueError("Backup ZIP has an unexpected layout or size")
        for file in files:
            with archive.open(file) as source, (bundle / file.filename).open("xb") as target:
                shutil.copyfileobj(source, target)
    return bundle


def verify_run(run_id: int, attempt: int, *, replay_dir: Path | None) -> dict:
    backup = exact_attempt(run_id, attempt)
    metadata(backup, BACKUP_ID, BACKUP_WORKFLOW)
    if replay_dir is not None:
        return check_coverage(replay_dir, evidence(backup, replay_dir))
    if backup["event"] != "schedule":
        raise ValueError("Live coverage requires a schedule-triggered backup")
    with TemporaryDirectory(prefix="private-backup-coverage-") as temp:
        folder = download_artifact(backup, Path(temp))
        return check_coverage(folder, evidence(backup, folder))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--replay-dir", type=Path, help="Use a retained bundle for replay only")
    args = parser.parse_args()
    mode = "replay" if args.replay_dir is not None else "scheduled_artifact"
    try:
        result = verify_run(args.run_id, args.attempt, replay_dir=args.replay_dir)
    except Exception:
        # The verifier, parsing errors and GitHub responses may contain private values.
        print(f"Backup archive coverage failed ({mode}). Evidence unavailable or invalid.")
        return 1
    counts = {key: value for key, value in result.items() if key.endswith("_count")}
    print(json.dumps({"mode": mode, "backup_event": result["backup_event"],
                      "status": result["status"], **counts}, sort_keys=True))
    return int(result["missing_capture_count"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
