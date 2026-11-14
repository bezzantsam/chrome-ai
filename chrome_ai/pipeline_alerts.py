"""Fail-only, *actionable* Chrome-AI alerts for critical private workflows.

An alert says what failed (workflow, run, failing job and step), why it matters
for the forecast ledger or its backups, what to do now, what NOT to do, and how
to confirm recovery. There is at most one *open* GitHub issue per incident key
(``failure:<workflow file>`` or ``stale:<workflow file>``): a repeat occurrence
UPDATES that issue (occurrence counter, latest run; a short comment for the first
few repeats) instead of opening another. Manually closing an issue re-arms it.

Not activated is not failed: a workflow whose activation switch (repository
variable) is off produces an informational "not activated" status and NO incident,
and its freshness is not expected. Activated and then failing or stale is a real
incident. See ``activation_state``.

Optional extra routing, off unless the named secret exists (a principal decision,
see docs/OPERATIONS_RUNBOOK.md): ``CHROME_AI_ALERT_WEBHOOK_URL`` receives one short
message for each NEW incident, and ``CHROME_AI_HEARTBEAT_URL`` is pinged by jobs so
an external dead-man's switch notices when GitHub itself stops running them.
Messages contain only workflow, step names and the run link: no credentials, no data.
No PII and no DB credentials are ever handled here.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
import re
import sys
from urllib.error import URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

REPOSITORY = "bezzantsam/chrome-ai"
MONITORED = {
    "Chrome AI scheduled private shadow issuance": "chrome-ai-shadow-cloud.yml",
    "Chrome AI permanent official-source archive": "chrome-ai-cloud-sources.yml",
    "Chrome AI 2027 WDFW prospective outcome evaluator": "chrome-ai-wdfw-outcome-eval.yml",
    "Chrome AI private portfolio health dashboard": "chrome-ai-portfolio-health.yml",
    "Chrome AI independent private app-data backup": "chrome-ai-private-backup.yml",
    "Chrome AI disposable PostgreSQL restore rehearsal": "chrome-ai-restore-drill.yml",
    "Chrome AI offsite encrypted backup": "chrome-ai-offsite-backup.yml",
    "Chrome AI offsite restore rehearsal": "chrome-ai-offsite-restore-drill.yml",
}
# These are existing expected cadences, with room for GitHub scheduling delays.
STALE_WORKFLOWS = {
    "Chrome AI scheduled private shadow issuance": 3,
    "Chrome AI permanent official-source archive": 12,
    "Chrome AI private portfolio health dashboard": 12,
    "Chrome AI independent private app-data backup": 12,
    # Monthly cron (2nd of the month) plus GitHub scheduling slack.
    "Chrome AI disposable PostgreSQL restore rehearsal": 40,
}
# Only expected once the principal enables the offsite destination (repository variable
# CHROME_AI_OFFSITE_BACKUP_ENABLED=true), so an unconfigured account never raises false alerts.
OFFSITE_STALE_WORKFLOWS = {
    "Chrome AI offsite encrypted backup": 12,
    "Chrome AI offsite restore rehearsal": 40,
}
OFFSITE_FLAG_ENV = "CHROME_AI_OFFSITE_BACKUP_ENABLED"
WEBHOOK_ENV = "CHROME_AI_ALERT_WEBHOOK_URL"
HEARTBEAT_ENV = "CHROME_AI_HEARTBEAT_URL"


NOT_ACTIVATED = "not_activated"
ACTIVE = "activated"
# Workflows that do nothing until the principal switches them on (repository variable == "true").
ACTIVATION_FLAGS = {
    "Chrome AI offsite encrypted backup": OFFSITE_FLAG_ENV,
    "Chrome AI offsite restore rehearsal": OFFSITE_FLAG_ENV,
}
MAX_ISSUE_PAGES = 10
MAX_RECURRENCE_COMMENTS = 5
TRACK_BEGIN = "<!-- chrome-ai-tracking:begin -->"
TRACK_END = "<!-- chrome-ai-tracking:end -->"
KEY_MARKER = re.compile(r"<!-- chrome-ai-incident-key: ([a-z0-9:._-]{1,120}) -->")
OCCURRENCE_MARKER = re.compile(r"<!-- chrome-ai-occurrences: (\d{1,6}) -->")
LAST_SEEN_MARKER = re.compile(r"<!-- chrome-ai-last-seen: ([A-Za-z0-9._:-]{1,64}) -->")


def activation_state(workflow: str, env) -> str:
    """ACTIVE unless this workflow has an activation switch that is not exactly 'true' (case-insensitive, like Actions)."""
    flag = ACTIVATION_FLAGS.get(workflow)
    if flag is None:
        return ACTIVE
    return ACTIVE if (env.get(flag) or "").strip().lower() == "true" else NOT_ACTIVATED


def activation_guard(workflow: str, env) -> dict:
    """In-job guard used by the offsite workflows: 'activated' only if the switch is on AND this is the real private repo.

    This is a second layer beside the job-level ``if``: if the file is moved into .github/workflows or the job
    condition is edited, the job still performs no backup work unless it is explicitly enabled.
    """
    reasons = []
    flag = ACTIVATION_FLAGS.get(workflow)
    if flag is None:
        reasons.append("this workflow has no activation switch")
    elif activation_state(workflow, env) != ACTIVE:
        reasons.append(f"repository variable {flag} is not 'true'")
    if (env.get("GITHUB_REPOSITORY") or "") != REPOSITORY:
        reasons.append("not running in the expected repository")
    if (env.get("CHROME_AI_REPO_PRIVATE") or "").strip().lower() != "true":
        reasons.append("repository is not confirmed private")
    return {"status": "activated" if not reasons else "not_activated", "workflow": workflow, "reasons": reasons}


def classify_run(workflow: str, *, conclusion: str, branch: str, repository: str, env) -> tuple[str, str | None]:
    """(status, incident title or None). Not activated never produces an incident, whatever the conclusion."""
    if workflow not in MONITORED or repository != REPOSITORY or branch != "main":
        return "not_an_actionable_main_branch_failure", None
    if activation_state(workflow, env) == NOT_ACTIVATED:
        return "not_activated_no_incident", None
    title = failure_title(workflow, conclusion=conclusion, branch=branch, repository=repository)
    return ("failure_incident", title) if title else ("not_an_actionable_main_branch_failure", None)


def incident_key(kind: str, workflow: str) -> str:
    if kind not in {"failure", "stale"} or workflow not in MONITORED:
        raise ValueError("unknown incident")
    return f"{kind}:{MONITORED[workflow]}"


def expected_schedules(offsite_enabled: bool) -> dict[str, int]:
    return {**STALE_WORKFLOWS, **(OFFSITE_STALE_WORKFLOWS if offsite_enabled else {})}


def aware_utc(ts: str) -> datetime:
    value = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Workflow timestamp must include UTC offset")
    return value.astimezone(timezone.utc)


def failure_title(workflow: str, *, conclusion: str,
                  branch: str, repository: str) -> str | None:
    if (repository != REPOSITORY or branch != "main"
            or conclusion != "failure" or workflow not in MONITORED):
        return None
    return f"Chrome-AI alert: {workflow} failed"


def stale_titles(last_success: dict[str, str | None], now: datetime,
                 schedules: dict[str, int] | None = None) -> list[str]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Staleness check needs timezone-aware clock")
    now = now.astimezone(timezone.utc)
    titles = []
    for name, max_days in (STALE_WORKFLOWS if schedules is None else schedules).items():
        last = last_success.get(name)
        if not last or aware_utc(last) < now - timedelta(days=max_days):
            titles.append(f"Chrome-AI alert: {name} has not succeeded recently")
    return titles


def api(method: str, resource: str, token: str, body=None):
    if not token:
        raise RuntimeError("GitHub Actions token not configured")
    url = f"https://api.github.com/repos/{REPOSITORY}/{resource.lstrip('/')}"
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "chrome-ai-private-failure-watchdog",
    }
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    with urlopen(Request(url, data=raw, headers=headers, method=method),
                 timeout=20) as response:
        return json.load(response)


def list_open_issues(token: str) -> list[dict]:
    """All open issues (not PRs), page by page, so a busy tracker can never hide an existing incident."""
    found = []
    for page in range(1, MAX_ISSUE_PAGES + 1):
        batch = api("GET", f"issues?state=open&per_page=100&page={page}", token)
        found += [i for i in batch if "pull_request" not in i]
        if len(batch) < 100:
            break
    return found


def find_open_incident(issues: list[dict], title: str, key: str | None) -> dict | None:
    for issue in issues:
        body = issue.get("body") or ""
        marker = KEY_MARKER.search(body)
        if (key and marker and marker.group(1) == key) or issue.get("title") == title:
            return issue
    return None


def tracking_block(occurrences: int, seen_id: str, label: str) -> str:
    return "\n".join([
        TRACK_BEGIN,
        f"<!-- chrome-ai-occurrences: {occurrences} -->",
        f"<!-- chrome-ai-last-seen: {seen_id} -->",
        f"**Occurrences while this issue is open:** {occurrences}. **Latest:** {label}.",
        TRACK_END,
    ])


def record_incident(title: str, explanation: str, token: str, *, key: str | None = None,
                    seen_id: str = "first", label: str = "this report") -> str:
    """'created', 'updated' (a new occurrence was recorded on the existing issue) or 'unchanged' (same occurrence again)."""
    if len(title) > 240 or not title.startswith("Chrome-AI alert: "):
        raise ValueError("Refuse unsafe alert title")
    existing = find_open_incident(list_open_issues(token), title, key)
    if existing is None:
        body = (
            "**Action needed: a Chrome-AI automated pipeline failed or stopped running.**\n\n" + explanation +
            "\n\nThis is a *failure-only* notification, not a routine status update. The system won't open another "
            "issue for this incident while this issue remains open; repeats update the counter below.\n\n" +
            (f"<!-- chrome-ai-incident-key: {key} -->\n" if key else "") + tracking_block(1, seen_id, label)
        )
        api("POST", "issues", token, {"title": title, "body": body})
        return "created"
    number, body = existing.get("number"), existing.get("body") or ""
    last = LAST_SEEN_MARKER.search(body)
    if not isinstance(number, int) or (last and last.group(1) == seen_id):
        return "unchanged"
    count = OCCURRENCE_MARKER.search(body)
    occurrences = (int(count.group(1)) if count else 1) + 1
    block = tracking_block(occurrences, seen_id, label)
    if TRACK_BEGIN in body and TRACK_END in body:
        body = body[:body.index(TRACK_BEGIN)] + block + body[body.index(TRACK_END) + len(TRACK_END):]
    else:
        body = body + "\n\n" + block
    api("PATCH", f"issues/{number}", token, {"body": body})
    if occurrences <= MAX_RECURRENCE_COMMENTS + 1:
        api("POST", f"issues/{number}/comments", token, {"body": (
            f"Still happening: occurrence {occurrences} ({label}). This issue is updated for each new occurrence; "
            "close it only after the verification step in the description passes.")})
    return "updated"


def create_if_new(title: str, explanation: str, token: str) -> bool:
    """Backward-compatible: True only if a NEW issue was opened for this title."""
    return record_incident(title, explanation, token) == "created"


def latest_successful_workflow(name: str, token: str) -> str | None:
    filename = MONITORED[name]
    records = api(
        "GET",
        f"actions/workflows/{quote(filename)}/runs"
        "?branch=main&status=success&per_page=1",
        token,
    )
    runs = records.get("workflow_runs", [])
    return (runs[0].get("run_started_at") or runs[0]["created_at"]) if runs else None


# --------------------------------------------------------------------------
# Actionable explanations
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Runbook:
    purpose: str
    impact: str
    steps: tuple[str, ...]
    verify: str


_COMMON_DO_NOT = (
    "Do not paste database URLs, passwords, tokens or the offsite encryption key into this issue, a comment, a PR or chat.",
    "Do not edit, delete or 'fix' rows in the Supabase ledger by hand: forecasts, model bytes and source captures are immutable evidence.",
    "Do not backfill, back-date or re-issue forecasts, and do not treat missing observations as zero catch.",
    "Do not disable the failing workflow to make the alert go away; close this issue only after the check below passes.",
)
_VERIFY_LEDGER = (
    "The next run is green, and the private health report still shows 31 original forecasts, 1 issuance and an unchanged frozen model SHA."
)

RUNBOOKS: dict[str, Runbook] = {
    "Chrome AI scheduled private shadow issuance": Runbook(
        "Issues the dated 2027 shadow forecasts with the frozen model, or verifies the model read-only before the season.",
        "A missed issuance date cannot be repaired later: the forecast would be back-dated and is excluded from the "
        "prospective evaluation. Before July 25, 2027 this is a preflight, so nothing is lost yet.",
        (
            "Open the failed run and read the first red step; note it here.",
            "If the step is a dependency install or a network error, re-run the workflow once (Actions > Re-run failed jobs).",
            "If it is the model or ledger verification, STOP: run the private health report workflow and compare the frozen model SHA and the 31 original rows. A mismatch is a security incident, not a retry.",
            "If it is the database connection, check the Supabase project is not paused and that the GitHub secret CHROME_AI_FORECAST_DATABASE_URL still exists (Settings > Secrets). Do not paste it anywhere.",
        ),
        _VERIFY_LEDGER,
    ),
    "Chrome AI permanent official-source archive": Runbook(
        "Captures raw WDFW, NOAA, NDBC and ODFW pages with SHA-256 into the private ledger.",
        "A missed capture leaves a permanent gap in the evidence of what was published when. It cannot be recreated later.",
        (
            "Open the failed run and find which source family failed (the step or log names it).",
            "A single provider outage or TLS error: re-run once later the same day. A format-change error means the source changed shape: do NOT loosen the parser, open an issue to review the new format.",
            "If every source fails, check the Supabase project and the secret CHROME_AI_FORECAST_DATABASE_URL.",
        ),
        "The next run records new retrieval events for every source family and zero failures.",
    ),
    "Chrome AI 2027 WDFW prospective outcome evaluator": Runbook(
        "Stages official WDFW outcomes and scores only forecasts issued exactly seven days ahead.",
        "A failure delays diagnostics only; nothing is promoted automatically. Wrong scoring would damage the prospective claim, so failures fail closed.",
        (
            "Open the failed run; read the first red step.",
            "If a source-format or validation guard fired, leave it fired: review the new WDFW page before changing any parser.",
            "If it is infrastructure (install, network, database), re-run once.",
        ),
        "The next run completes and reports unchanged ledger counts; no scores are written outside the 2027 season gate.",
    ),
    "Chrome AI private portfolio health dashboard": Runbook(
        "Weekly read-only integrity and freshness report of the ledger.",
        "You lose the weekly independent check that the 31 original forecasts and the model SHA are intact.",
        (
            "Open the failed run; read the first red step.",
            "If an integrity gate fired (model SHA, 31 forecasts, hash mismatch), treat it as an incident: do not re-run until you have compared the private backup artifact against the ledger.",
            "If it is infrastructure, re-run once.",
        ),
        "A green run uploads a new private health artifact whose safeguards all pass.",
    ),
    "Chrome AI independent private app-data backup": Runbook(
        "Weekly consistent read-only export of all nine app tables, re-verified offline, kept as a private GitHub artifact.",
        "The newest verified copy is getting older. Artifacts expire after 90 days, so a long outage silently ends your only copy outside Supabase.",
        (
            "Open the failed run; read the first red step.",
            "If 'Export and verify' failed on a database error, check the Supabase project is running and the secret CHROME_AI_FORECAST_DATABASE_URL exists.",
            "If verification failed (digest, row count, model SHA, 31 forecasts), treat it as a possible data-integrity incident: do not overwrite anything and compare with the last good artifact.",
            "Run the workflow manually (Actions > Run workflow) after fixing the cause. Then check the offsite copy workflow ran after it.",
        ),
        "A new chrome-ai-cloud-backup-* artifact exists from a green run, and the offsite copy job succeeds after it.",
    ),
    "Chrome AI disposable PostgreSQL restore rehearsal": Runbook(
        "Monthly proof that the latest backup can actually be restored into a throwaway PostgreSQL and matches its digests.",
        "A backup that was never restored is only a hope. A failing rehearsal means the newest backup may not be restorable.",
        (
            "Open the failed run; read the first red step.",
            "'Fetch latest successful REAL private backup' failed: no verified backup artifact is available. Run the private backup workflow first.",
            "A restore or digest step failed: the backup format or the schema changed. Do not rely on that backup; take a fresh one and re-run the rehearsal.",
        ),
        "The rehearsal prints disposable_postgres_app_data_restored_and_sha_verified with 9 tables and 31 original forecasts.",
    ),
    "Chrome AI offsite encrypted backup": Runbook(
        "Seals the newest verified backup with AES-256-GCM, uploads it to the independent bucket, then downloads and re-verifies the stored copy.",
        "There is no fresh copy outside GitHub and Supabase. Until this passes, losing the repository or its artifacts loses the backup.",
        (
            "Open the failed run; read the first red step.",
            "'Offsite is configured' failed: a required secret is missing. The message names it. Creating the destination account and credentials is a principal decision (docs/OFFSITE_BACKUP.md).",
            "'Fetch latest private backup' failed or says the backup is too old: run the private backup workflow first.",
            "'Upload' or 'read back' failed: check bucket name, endpoint and credential expiry at the storage provider. A read-back mismatch means the stored object is NOT usable; do not delete older copies.",
            "A 'Wrong encryption key' message means the GitHub secret no longer matches the key used earlier. Find the original key in your password manager; never generate a new one over an old one.",
        ),
        "A green run prints offsite_copy_stored_and_read_back_verified, and the bucket lists a new bundle with its sidecar.",
    ),
    "Chrome AI offsite restore rehearsal": Runbook(
        "Monthly: download the newest offsite copy, decrypt it, verify it and restore it into a disposable PostgreSQL.",
        "The offsite copy exists but has not been proven restorable, or the key no longer matches it.",
        (
            "Open the failed run; read the first red step.",
            "Wrong key or authentication failure: the key in GitHub no longer matches the bundles. Recover the original key from the password manager before anything else.",
            "'No complete offsite copy': the offsite backup job has not produced one; fix that workflow first.",
            "A restore step failed: treat the newest offsite copy as unverified and take a fresh backup, then re-run both offsite workflows.",
        ),
        "The rehearsal prints offsite_copy_fetched_and_verified then disposable_postgres_app_data_restored_and_sha_verified.",
    ),
}

CONFIG_HINT = "A required secret or setting is missing or empty. This is a configuration problem, not a code bug."
STEP_HINTS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern, re.I), hint) for pattern, hint in (
        (r"configured|secret", CONFIG_HINT),
        (r"install|setup-python|checkout|cache", "Dependency, checkout or runner setup failed. Usually transient: re-run once."),
        (r"\b(prove|tests?|pytest|safeguards?)\b", "The safety tests failed. An invariant was broken by a code or fixture change: do not bypass the tests."),
        (r"fetch latest|download|artifact", "The workflow could not obtain the input it needs (a backup artifact or offsite object)."),
        (r"upload|archive|\bs3\b|bucket", "Storing the copy failed. Check the destination bucket, endpoint and credential expiry."),
        (r"\brestor(e|ing)\b|disposable", "The restore rehearsal failed. The newest backup may not be restorable."),
        (r"\bexport\b|snapshot|database|supabase|preflight", "The database export or connection failed. Check the Supabase project status and the database secret."),
        (r"read.?back|seal|encrypt|decrypt|verify|verif", "A verification step failed. Treat the affected copy as unverified until a fresh one passes."),
    )
)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9 ,.:;()/'+_\-]")


def clean_name(value: object, limit: int = 120) -> str:
    """Step and job names are shown in issues: strip markdown/HTML/control characters."""
    return _SAFE_NAME.sub("", str(value))[:limit].strip() or "unnamed"


def classify_step(step: str) -> str:
    for pattern, hint in STEP_HINTS:
        if pattern.search(step):
            return hint
    return "The step name does not match a known category; open the run log and read the error text."


def failed_steps_from_jobs(payload: dict) -> list[dict]:
    """[{'job': name, 'step': name}] for every failed step of a workflow run (names only, never logs)."""
    found = []
    for job in payload.get("jobs", []):
        if job.get("conclusion") != "failure":
            continue
        steps = [step for step in job.get("steps", []) if step.get("conclusion") == "failure"]
        for step in steps or [{"name": "(job failed before any step result)"}]:
            found.append({"job": clean_name(job.get("name", "job")), "step": clean_name(step.get("name", "step"))})
    return found


def run_id_from_url(run_url: str) -> str | None:
    match = re.fullmatch(rf"https://github\.com/{re.escape(REPOSITORY)}/actions/runs/(\d{{1,20}})", run_url)
    return match.group(1) if match else None


def fetch_failed_steps(run_url: str, token: str) -> list[dict] | None:
    """None means the detail could not be fetched; the alert is still created."""
    run_id = run_id_from_url(run_url)
    if not run_id:
        return None
    try:
        return failed_steps_from_jobs(api("GET", f"actions/runs/{run_id}/jobs?per_page=50", token))
    except Exception:  # an alert must never be lost because the detail lookup failed
        return None


def failure_explanation(workflow: str, run_url: str, steps: list[dict] | None, *, head_sha: str = "") -> str:
    book = RUNBOOKS.get(workflow)
    lines = [
        "## What failed",
        f"- Workflow: **{clean_name(workflow)}**" + (f" ({book.purpose})" if book else ""),
        f"- Run: [open the failed run and read its log]({run_url})",
    ]
    if re.fullmatch(r"[0-9a-f]{40}", head_sha or ""):
        lines.append(f"- Commit: `{head_sha[:12]}`")
    flag = ACTIVATION_FLAGS.get(workflow)
    if flag:
        lines.append(f"- Activation: this workflow is ACTIVATED (repository variable `{flag}` is true), so this is a real incident, not a 'not activated yet' state.")
        if any(CONFIG_HINT == classify_step(item["step"]) for item in (steps or [])):
            lines += [
                "- **Activation incomplete:** the switch was turned on before every required secret was created. "
                f"Create the missing secrets listed in `docs/ACTIVATION_CHECKLIST.md`, or set `{flag}` back to anything but `true` to deactivate. "
                "Nothing was uploaded.",
            ]
    if steps:
        for item in steps[:6]:
            lines.append(f"- Failed job **{item['job']}**, step **{item['step']}**: {classify_step(item['step'])}")
    else:
        lines.append("- Failing step: could not be read automatically; open the run and find the first red step.")
    if book:
        lines += ["", "## Why it matters", book.impact, "", "## What to do now"]
        lines += [f"{n}. {step}" for n, step in enumerate(book.steps, 1)]
        lines += ["", "## How to confirm it is fixed", book.verify]
    lines += ["", "## What not to do"] + [f"- {item}" for item in _COMMON_DO_NOT]
    lines += ["", "Full runbook: `docs/OPERATIONS_RUNBOOK.md`."]
    return "\n".join(lines)


def stale_explanation(workflow: str, last_success: str | None, max_days: int, now: datetime) -> str:
    book = RUNBOOKS.get(workflow)
    file = MONITORED[workflow]
    when = "never (no successful run found on main)" if not last_success else (
        f"{aware_utc(last_success):%Y-%m-%d %H:%M} UTC ({(now - aware_utc(last_success)).days} days ago)")
    lines = [
        "## What is wrong",
        f"- **{clean_name(workflow)}** has not succeeded for more than {max_days} days. Last success: {when}.",
        f"- [Inspect recent runs of this workflow](https://github.com/{REPOSITORY}/actions/workflows/{file}).",
        "- This only means GitHub has not recorded a successful run in time. It does not say whether the underlying data is fresh.",
    ]
    if book:
        lines += ["", "## Why it matters", book.impact]
    lines += [
        "", "## What to do now",
        "1. Open the workflow's run list. If there are no recent runs at all, the schedule is not firing: GitHub disables "
        "scheduled workflows in a repository after 60 days without repository activity and can delay runs under load. Re-enable it and press 'Run workflow'.",
        "2. If runs exist but are red or skipped, open the newest one and follow its own alert issue.",
        "3. If the workflow was removed or renamed on purpose, update `MONITORED` in `chrome_ai/pipeline_alerts.py` in a reviewed PR.",
        "", "## How to confirm it is fixed",
        "A manual run of the workflow finishes green and appears under 'Actions' for the main branch.",
        "", "## What not to do"] + [f"- {item}" for item in _COMMON_DO_NOT] + [
        "", "Full runbook: `docs/OPERATIONS_RUNBOOK.md`."]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Optional routing outside GitHub (off unless the secret exists)
# --------------------------------------------------------------------------

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never follow redirects with alert content
        return None


def validate_outbound_url(url: str) -> str:
    """https only, a real DNS name (no IPs, localhost or internal names), no credentials in the URL."""
    parsed = urlparse((url or "").strip())
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise ValueError("Alert/heartbeat URL must be https with a host and no embedded credentials")
    try:
        ipaddress.ip_address(host)
        raise ValueError("Alert/heartbeat URL must use a DNS name, not an IP address")
    except ValueError as exc:
        if "DNS name" in str(exc):
            raise
    if host == "localhost" or "." not in host or host.endswith((".local", ".internal", ".lan", ".home", ".localhost")):
        raise ValueError("Alert/heartbeat URL must be a public DNS name")
    return parsed.geturl()


def _send(url: str, data: bytes | None, opener=None) -> int:
    request = Request(url, data=data, method="POST" if data is not None else "GET",
                      headers={"User-Agent": "chrome-ai-private-failure-watchdog",
                               **({"Content-Type": "application/json"} if data is not None else {})})
    with (opener or build_opener(_NoRedirect)).open(request, timeout=10) as response:
        return response.status


def notify_external(title: str, workflow: str, steps: list[dict] | None, run_url: str, webhook: str, *, opener=None) -> bool:
    """One short message for a NEW incident. Never raises: a broken channel must not hide the GitHub issue."""
    try:
        url = validate_outbound_url(webhook)
        step = f" Failed step: {steps[0]['step']}." if steps else ""
        text = f"[Chrome-AI] {clean_name(workflow)} FAILED.{step} Details and what to do: {run_url}"
        status = _send(url, json.dumps({"text": text, "content": text, "title": title}).encode("utf-8"), opener)
        return 200 <= status < 300
    except (URLError, OSError, ValueError) as exc:
        print(f"::warning::External alert channel did not accept the message ({type(exc).__name__}); the GitHub issue was still created.",
              file=sys.stderr)
        return False


def ping_heartbeat(kind: str, url: str, *, opener=None) -> str:
    """Dead-man's switch ping (healthchecks.io-style URLs: /start, success, /fail)."""
    if kind not in {"start", "success", "fail"}:
        raise ValueError("heartbeat kind must be start, success or fail")
    if not (url or "").strip():
        return "heartbeat_not_configured"
    try:
        base = validate_outbound_url(url).rstrip("/")
    except ValueError:
        print("::warning::The heartbeat URL secret is not a valid https public URL; no ping was sent (the URL is not shown).",
              file=sys.stderr)
        return "heartbeat_url_invalid"
    target = base if kind == "success" else f"{base}/{kind}"
    try:
        status = _send(target, None, opener)
    except (URLError, OSError) as exc:
        print(f"::warning::Heartbeat ping failed ({type(exc).__name__}); the external monitor will alert if it stays silent.",
              file=sys.stderr)
        return "heartbeat_ping_failed"
    return "heartbeat_sent" if 200 <= status < 300 else "heartbeat_ping_failed"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _append_file(env_name: str, text: str) -> None:
    path = os.environ.get(env_name, "")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError:
            pass  # a summary is a convenience; never fail a job over it


def activation_report(env) -> list[dict]:
    """Informational state of every gated workflow: not a failure, never an incident."""
    return [{"workflow": name, "state": activation_state(name, env), "switch": flag}
            for name, flag in ACTIVATION_FLAGS.items()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--failed-run", action="store_true")
    group.add_argument("--check-freshness", action="store_true")
    group.add_argument("--heartbeat", choices=("start", "success", "fail"),
                       help="Ping CHROME_AI_HEARTBEAT_URL if configured (external dead-man's switch).")
    group.add_argument("--test-notification", action="store_true",
                       help="Send one test message to CHROME_AI_ALERT_WEBHOOK_URL; creates no issue.")
    group.add_argument("--activation-guard", metavar="WORKFLOW_NAME",
                       help="Print the activation state; set the step output 'activated'. Always exits 0: not activated is not a failure.")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if args.activation_guard:
        if args.activation_guard not in ACTIVATION_FLAGS:
            raise ValueError("Unknown gated workflow")
        result = activation_guard(args.activation_guard, os.environ)
        active = result["status"] == "activated"
        _append_file("GITHUB_OUTPUT", f"activated={'true' if active else 'false'}\n")
        if active:
            print(json.dumps(result))
        else:
            message = (f"NOT ACTIVATED (informational, not a failure): {args.activation_guard}. "
                       + "; ".join(result["reasons"]) + ". No backup work was done. See docs/ACTIVATION_CHECKLIST.md.")
            print(f"::notice title=Not activated::{message}")
            _append_file("GITHUB_STEP_SUMMARY", f"### Not activated\n{message}\n")
            print(json.dumps(result))
        return
    if args.heartbeat:
        print(json.dumps({"status": ping_heartbeat(args.heartbeat, os.environ.get(HEARTBEAT_ENV, ""))}))
        return
    if args.test_notification:
        webhook = os.environ.get(WEBHOOK_ENV, "")
        if not webhook:
            print(json.dumps({"status": "external_channel_not_configured",
                              "how": f"create the GitHub secret {WEBHOOK_ENV} (docs/OPERATIONS_RUNBOOK.md)"}))
            return
        ok = notify_external("Chrome-AI alert: routing test", "Alert routing test", None,
                             f"https://github.com/{REPOSITORY}/actions", webhook)
        print(json.dumps({"status": "test_message_sent" if ok else "test_message_failed"}))
        if not ok:
            sys.exit(1)
        return
    if args.failed_run:
        name = os.environ.get("CHROME_AI_WORKFLOW", "")
        status, title = classify_run(
            name,
            conclusion=os.environ.get("CHROME_AI_CONCLUSION", ""),
            branch=os.environ.get("CHROME_AI_BRANCH", ""),
            repository=os.environ.get("CHROME_AI_REPOSITORY", ""),
            env=os.environ,
        )
        if not title:
            detail = ({"workflow": name, "info": f"not activated: repository variable {ACTIVATION_FLAGS[name]} is not 'true'; no incident"}
                      if status == "not_activated_no_incident" else {})
            print(json.dumps({"status": status, **detail}))
            return
        run_link = os.environ.get("CHROME_AI_RUN_URL", "")
        if not run_link.startswith(
                f"https://github.com/{REPOSITORY}/actions/runs/"):
            raise ValueError("Invalid trusted private workflow run URL")
        steps = fetch_failed_steps(run_link, token)
        outcome = record_incident(
            title,
            failure_explanation(name, run_link, steps, head_sha=os.environ.get("CHROME_AI_HEAD_SHA", "")),
            token,
            key=incident_key("failure", name),
            seen_id=run_id_from_url(run_link) or "unknown",
            label=f"run {run_id_from_url(run_link) or 'unknown'}",
        )
        routed = None
        if outcome == "created" and os.environ.get(WEBHOOK_ENV, ""):
            routed = notify_external(title, name, steps, run_link, os.environ[WEBHOOK_ENV])
        print(json.dumps({"status": "new_alert_created" if outcome == "created" else "existing_open_alert",
                          **({"incident": outcome} if outcome != "created" else {}),
                          **({"external_channel": "sent" if routed else "failed"} if routed is not None else {})}))
        return

    offsite = activation_state("Chrome AI offsite encrypted backup", os.environ) == ACTIVE
    schedules = expected_schedules(offsite)
    inactive = [row for row in activation_report(os.environ) if row["state"] == NOT_ACTIVATED]
    if inactive:
        lines = ["### Not activated (informational, no incident)"] + [
            f"- {row['workflow']}: switch `{row['switch']}` is not `true`" for row in inactive]
        _append_file("GITHUB_STEP_SUMMARY", "\n".join(lines) + "\n")
        for row in inactive:
            print(f"::notice title=Not activated::{row['workflow']} is not activated (variable {row['switch']} is not 'true'); its schedule is not expected.")
    checks = {name: latest_successful_workflow(name, token) for name in schedules}
    now = datetime.now(timezone.utc)
    alerts = stale_titles(checks, now, schedules)
    for title in alerts:
        workflow = title.removeprefix("Chrome-AI alert: ").removesuffix(" has not succeeded recently")
        outcome = record_incident(
            title, stale_explanation(workflow, checks.get(workflow), schedules[workflow], now), token,
            key=incident_key("stale", workflow), seen_id=f"{now:%Y-%m-%d}", label=f"checked {now:%Y-%m-%d}")
        routed = None
        if outcome == "created" and os.environ.get(WEBHOOK_ENV, ""):
            routed = notify_external(title, workflow, None,
                                     f"https://github.com/{REPOSITORY}/actions/workflows/{MONITORED[workflow]}",
                                     os.environ[WEBHOOK_ENV])
        print(json.dumps({"workflow": workflow,
                          "status": "new_alert_created" if outcome == "created" else "existing_open_alert",
                          **({"incident": outcome} if outcome != "created" else {}),
                          **({"external_channel": "sent" if routed else "failed"} if routed is not None else {})}))
    if not alerts:
        print(json.dumps({"status": "all_required_workflows_recent_no_alerts",
                          "offsite_schedules_checked": offsite,
                          "not_activated": [row["workflow"] for row in inactive]}))


if __name__ == "__main__":
    main()
