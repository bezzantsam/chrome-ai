"""Check an exact GitHub backup artifact using privately fetched archive evidence."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from chrome_ai.backup_coverage import (
    ARCHIVE_WORKFLOW,
    BACKUP_WORKFLOW,
    check_coverage,
    checked_run,
    timestamp,
)

REPO = "bezzantsam/chrome-ai"
ACTIONS = f"repos/{REPO}/actions"
BACKUP_ID = 417676870
ARCHIVE_ID = 416958591
CAPTURE_STEP = "Capture source bytes, hash and server timestamps"
PREFLIGHT_STEP = "Read-only archive preflight"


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


def evidence(backup: dict, backup_dir: Path) -> dict:
    normalized = metadata(backup, BACKUP_ID, BACKUP_WORKFLOW)
    snapshot = timestamp(json.loads((backup_dir / "manifest.json").read_text())["created_at_utc"])
    previous = api(
        f"workflows/{BACKUP_ID}/runs", "branch=main", "event=schedule", "status=success",
        f"created=<{backup['created_at']}", "per_page=1",
    )["workflow_runs"]
    if len(previous) != 1:
        raise ValueError("Previous successful scheduled backup could not be established")
    metadata(previous[0], BACKUP_ID, BACKUP_WORKFLOW)
    start = timestamp(previous[0]["created_at"])
    if snapshot <= start:
        raise ValueError("Backup coverage window is invalid")
    pages = api(
        f"workflows/{ARCHIVE_ID}/runs", "branch=main", "status=success",
        f"created={start.isoformat()}..{snapshot.isoformat()}", "per_page=100", paginated=True,
    )
    runs = [run for page in pages for run in page["workflow_runs"]]
    if len(runs) != pages[0]["total_count"]:
        raise ValueError("Archive run enumeration was incomplete")
    archives = []
    for run in runs:
        archive = metadata(run, ARCHIVE_ID, ARCHIVE_WORKFLOW)
        if timestamp(archive["updatedAt"]) > snapshot:
            continue
        result = capture_result(run)
        if result is not None:
            archives.append({"run": archive, "result": result})
    return {"backup_run": normalized, "archives": archives}


def verify_run(run_id: int, *, replay_dir: Path | None) -> dict:
    backup = api(f"runs/{run_id}")
    metadata(backup, BACKUP_ID, BACKUP_WORKFLOW)
    if backup["id"] != run_id:
        raise ValueError("Backup run identity mismatch")
    if replay_dir is not None:
        return check_coverage(replay_dir, evidence(backup, replay_dir))
    if backup["event"] != "schedule":
        raise ValueError("Live coverage requires a schedule-triggered backup")
    name = f"chrome-ai-cloud-backup-{run_id}"
    artifacts = api(f"runs/{run_id}/artifacts", f"name={name}")["artifacts"]
    if len(artifacts) != 1 or artifacts[0]["name"] != name or artifacts[0]["expired"]:
        raise ValueError("The exact scheduled backup artifact is missing or ambiguous")
    with TemporaryDirectory(prefix="private-backup-coverage-") as temp:
        folder = Path(temp)
        gh("run", "download", str(run_id), "--repo", REPO, "--name", name, "--dir", temp)
        return check_coverage(folder, evidence(backup, folder))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--replay-dir", type=Path, help="Use a retained bundle for replay only")
    args = parser.parse_args()
    mode = "replay" if args.replay_dir is not None else "scheduled_artifact"
    try:
        result = verify_run(args.run_id, replay_dir=args.replay_dir)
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
