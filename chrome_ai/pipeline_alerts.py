"""Fail-only Chrome-AI GitHub Issues alerts for critical private workflows.

No email/SMS/news notifications, no PII and no DB credentials. Create at most
one *open* GitHub issue per distinct failing workflow or stale job; no repeated
issue comments. Manually closing an issue re-arms it for the next incident.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.parse import quote
from urllib.request import Request, urlopen

REPOSITORY = "bezzantsam/chrome-ai"
MONITORED = {
    "Chrome AI scheduled private shadow issuance": "chrome-ai-shadow-cloud.yml",
    "Chrome AI permanent official-source archive": "chrome-ai-cloud-sources.yml",
    "Chrome AI 2027 WDFW prospective outcome evaluator": "chrome-ai-wdfw-outcome-eval.yml",
    "Chrome AI private portfolio health dashboard": "chrome-ai-portfolio-health.yml",
    "Chrome AI independent private app-data backup": "chrome-ai-private-backup.yml",
}
# These are existing expected cadences, with room for GitHub scheduling delays.
STALE_WORKFLOWS = {
    "Chrome AI scheduled private shadow issuance": 3,
    "Chrome AI permanent official-source archive": 12,
    "Chrome AI private portfolio health dashboard": 12,
    "Chrome AI independent private app-data backup": 12,
}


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


def stale_titles(last_success: dict[str, str | None], now: datetime) -> list[str]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Staleness check needs timezone-aware clock")
    now = now.astimezone(timezone.utc)
    titles = []
    for name, max_days in STALE_WORKFLOWS.items():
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


def create_if_new(title: str, explanation: str, token: str) -> bool:
    if len(title) > 240 or not title.startswith("Chrome-AI alert: "):
        raise ValueError("Refuse unsafe alert title")
    issues = api("GET", "issues?state=open&per_page=100", token)
    # Do not count PRs as issues. Avoid spamming on every scheduled failure.
    if any("pull_request" not in issue and issue.get("title") == title
           for issue in issues):
        return False
    api("POST", "issues", token, {
        "title": title,
        "body": (
            "**Action needed: a Chrome-AI automated pipeline failed or stopped "
            "running.**\n\n" + explanation +
            "\n\nThis is a *failure-only* notification, not a routine status "
            "update. The system won't open another issue with this title "
            "while this issue remains open."
        ),
    })
    return True


def latest_successful_workflow(name: str, token: str) -> str | None:
    filename = MONITORED[name]
    records = api(
        "GET",
        f"actions/workflows/{quote(filename)}/runs"
        "?branch=main&status=success&event=schedule&per_page=1",
        token,
    )
    runs = records.get("workflow_runs", [])
    # A manual re-run keeps event=schedule but updates run_started_at. Use the
    # original run creation time so re-running old work cannot mask a missed run.
    return runs[0].get("created_at") if runs else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--failed-run", action="store_true")
    group.add_argument("--check-freshness", action="store_true")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if args.failed_run:
        name = os.environ.get("CHROME_AI_WORKFLOW", "")
        title = failure_title(
            name,
            conclusion=os.environ.get("CHROME_AI_CONCLUSION", ""),
            branch=os.environ.get("CHROME_AI_BRANCH", ""),
            repository=os.environ.get("CHROME_AI_REPOSITORY", ""),
        )
        if not title:
            print(json.dumps({"status": "not_an_actionable_main_branch_failure"}))
            return
        run_link = os.environ.get("CHROME_AI_RUN_URL", "")
        if not run_link.startswith(
                f"https://github.com/{REPOSITORY}/actions/runs/"):
            raise ValueError("Invalid trusted private workflow run URL")
        created = create_if_new(
            title,
            f"Workflow: **{name}**.\n\n"
            f"[Open failed run and inspect logs]({run_link}).\n\n"
            "Verify Supabase original hashes and the private GitHub backup "
            "before attempting repair. Never paste credentials into issues.",
            token,
        )
        print(json.dumps({"status": "new_alert_created" if created else "existing_open_alert"}))
        return

    checks = {
        name: latest_successful_workflow(name, token)
        for name in STALE_WORKFLOWS
    }
    alerts = stale_titles(checks, datetime.now(timezone.utc))
    for title in alerts:
        workflow = title.removeprefix("Chrome-AI alert: ").removesuffix(
            " has not succeeded recently"
        )
        file = MONITORED[workflow]
        created = create_if_new(
            title,
            f"Critical expected schedule: **{workflow}**.\n\n"
            f"[Inspect recent workflow runs](https://github.com/{REPOSITORY}/actions/workflows/{file}).\n\n"
            "This check uses the last successful GitHub Actions timestamp, "
            "not a claim that the underlying data is fresh.",
            token,
        )
        print(json.dumps({"workflow": workflow,
                          "status": "new_alert_created" if created else "existing_open_alert"}))
    if not alerts:
        print(json.dumps({"status": "all_required_workflows_recent_no_alerts"}))


if __name__ == "__main__":
    main()
