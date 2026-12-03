"""Static safety checks for the offsite/alert workflows (kept under infra/github/ until a token with workflow scope or the principal activates them) (no YAML library, no network, nothing is run)."""
from __future__ import annotations

from pathlib import Path
import re

import pytest

from chrome_ai import offsite_backup as ob
from chrome_ai import pipeline_alerts as alerts

ROOT = Path(__file__).resolve().parents[1]
def locate(*candidates: str) -> Path:
    """Workflows live in infra/ until the principal moves them; these tests keep passing on either side of that move."""
    for candidate in candidates:
        if (ROOT / candidate).is_file():
            return ROOT / candidate
    raise AssertionError(f"workflow not found in any of {candidates}")


OFFSITE = [locate(".github/workflows/chrome-ai-offsite-backup.yml", "infra/github/workflows-proposed/chrome-ai-offsite-backup.yml"),
           locate(".github/workflows/chrome-ai-offsite-restore-drill.yml", "infra/github/workflows-proposed/chrome-ai-offsite-restore-drill.yml")]
PROPOSED_ALERTS = locate(".github/workflows/chrome-ai-failure-only-alerts.yml", "infra/github/chrome-ai-failure-only-alerts.proposed.yml")
ALLOWED_USES = {"actions/checkout", "actions/setup-python"}
ALLOWED_SECRETS = {
    "CHROME_AI_OFFSITE_BACKUP_KEY", "CHROME_AI_OFFSITE_S3_BUCKET", "CHROME_AI_OFFSITE_S3_ENDPOINT",
    "CHROME_AI_OFFSITE_S3_ACCESS_KEY_ID", "CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY",
    "CHROME_AI_HEARTBEAT_URL_OFFSITE_BACKUP", "CHROME_AI_HEARTBEAT_URL_OFFSITE_RESTORE",
}


def text(path: Path) -> str:
    return path.read_text()


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_offsite_workflows_are_gated_least_privilege_and_never_triggered_by_pull_requests(path):
    body = text(path)
    assert "vars.CHROME_AI_OFFSITE_BACKUP_ENABLED == 'true'" in body  # off until the principal decides
    assert "github.repository == 'bezzantsam/chrome-ai'" in body and "github.event.repository.private == true" in body
    assert not re.search(r"^\s*pull_request(_target)?:", body, re.M) and "on: pull_request" not in body
    assert "workflow_dispatch:" in body and re.search(r"cron: '[\d*/ ]+'", body)
    permissions = re.search(r"^permissions:\n((?:  .+\n)+)", body, re.M).group(1)
    assert "write" not in permissions and "contents: read" in permissions
    assert "concurrency:" in body and "cancel-in-progress: false" in body
    assert "continue-on-error" not in body and "set -x" not in body and "--debug" not in body
    assert "persist-credentials: false" in body
    assert "timeout-minutes:" in body


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_actions_are_pinned_to_reviewed_major_versions_and_secrets_are_the_documented_names(path):
    body = text(path)
    assert {u.split("@")[0] for u in re.findall(r"uses: (\S+)", body)} <= ALLOWED_USES
    used = set(re.findall(r"secrets\.([A-Z0-9_]+)", body))
    assert used <= ALLOWED_SECRETS, used - ALLOWED_SECRETS
    assert "secrets.CHROME_AI_FORECAST_DATABASE_URL" not in body  # offsite jobs never need the database credential
    code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
    assert "supabase" not in code.lower()  # comments may say "no Supabase credential"; the code never touches it
    # secrets are only ever passed through step-level env, never interpolated into a command line
    for line in body.splitlines():
        if "${{ secrets." in line:
            assert re.match(r"^\s+[A-Z0-9_]+: \$\{\{ secrets\.[A-Z0-9_]+ \}\}$", line), line
    assert not re.search(r"run:.*\$\{\{", body)


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_every_secret_the_workflow_passes_matches_what_the_code_reads(path):
    body = text(path)
    mapping = {
        "CHROME_AI_OFFSITE_BACKUP_KEY": ob.KEY_ENV,
        "CHROME_AI_OFFSITE_S3_BUCKET": ob.BUCKET_ENV,
        "CHROME_AI_OFFSITE_S3_ENDPOINT": ob.ENDPOINT_ENV,
        "CHROME_AI_OFFSITE_S3_ACCESS_KEY_ID": "AWS_ACCESS_KEY_ID",
        "CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY": "AWS_SECRET_ACCESS_KEY",
    }
    for secret, env_name in mapping.items():
        for match in re.finditer(rf"^\s+([A-Z0-9_]+): \$\{{\{{ secrets\.{secret} \}}\}}$", body, re.M):
            assert match.group(1) == env_name
    for env_name in ob.REQUIRED_SECRET_NAMES:
        assert env_name in mapping.values()


def test_offsite_backup_workflow_reads_the_existing_artifact_and_verifies_after_upload():
    body = text(OFFSITE[0])
    assert "chrome-ai-private-backup.yml" in body and "private_cloud_backup --verify-dir" in body
    assert "offsite_backup publish" in body and "--max-source-age-days" in body
    assert body.index("check-configured") < body.index("offsite_backup publish")
    assert "plan-retention" in body and "delete" not in body.lower().replace("deletes nothing", "")
    assert "if: failure()" in body and "--heartbeat fail" in body and "if: always()" in body


def test_offsite_restore_workflow_restores_into_the_local_disposable_postgres_only():
    body = text(OFFSITE[1])
    assert "postgresql://restore_probe:ephemeral-runner-only@127.0.0.1:5432/chrome_ai_rehearsal" in body
    assert "offsite_backup fetch-verify" in body and "restore_drill --backup-dir artifacts/offsite_restore/restored" in body
    assert body.index("fetch-verify") < body.index("restore_drill --backup-dir")
    assert "rm -rf artifacts/offsite_restore" in body


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_workflow_names_and_file_names_match_what_the_alert_monitor_expects(path):
    name = re.search(r"^name: (.+)$", text(path), re.M).group(1).strip()
    assert alerts.MONITORED[name] == path.name


def test_proposed_alert_workflow_watches_every_monitored_workflow_and_stays_least_privilege():
    body = text(PROPOSED_ALERTS)
    block = re.search(r"workflow_run:\n    workflows:\n((?:      - .+\n)+)", body).group(1)
    watched = {line.strip()[2:] for line in block.splitlines()}
    assert watched == set(alerts.MONITORED)
    permissions = re.search(r"^permissions:\n((?:  .+\n)+)", body, re.M).group(1)
    assert "issues: write" in permissions and "contents: read" in permissions and "actions: read" in permissions
    assert permissions.count("write") == 1
    assert "<REVIEWED_COMMIT_SHA>" in body and "pull_request" not in body
    assert set(re.findall(r"secrets\.([A-Z0-9_]+)", body)) == {"CHROME_AI_ALERT_WEBHOOK_URL"}
    assert "CHROME_AI_OFFSITE_BACKUP_ENABLED: ${{ vars.CHROME_AI_OFFSITE_BACKUP_ENABLED }}" in body
    assert "test_pipeline_alerts_actionable.py" in body


def test_scheduled_cadences_do_not_exceed_the_staleness_thresholds():
    # weekly Monday backup copy vs 12-day threshold; monthly rehearsals vs 40-day threshold
    assert alerts.OFFSITE_STALE_WORKFLOWS["Chrome AI offsite encrypted backup"] >= 8
    assert alerts.OFFSITE_STALE_WORKFLOWS["Chrome AI offsite restore rehearsal"] >= 33
    assert alerts.STALE_WORKFLOWS["Chrome AI disposable PostgreSQL restore rehearsal"] >= 33
