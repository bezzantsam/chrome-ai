"""Alert states: not activated is informational, activated-and-failing/stale is an incident; one open issue per
incident key with updates instead of new issues; no secret ever reaches an issue body, comment, log or exit message."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from urllib.error import URLError

import pytest

from chrome_ai import pipeline_alerts as alerts

OFFSITE = "Chrome AI offsite encrypted backup"
OFFSITE_RESTORE = "Chrome AI offsite restore rehearsal"
BACKUP = "Chrome AI independent private app-data backup"
RUN_BASE = f"https://github.com/{alerts.REPOSITORY}/actions/runs/"
FLAG = alerts.OFFSITE_FLAG_ENV
TOKEN = "SENTINEL-GITHUB-TOKEN-0d41"


def jobs(step: str) -> dict:
    return {"jobs": [{"name": "offsite-copy", "conclusion": "failure", "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": "failure"}]}]}


class GitHubStore:
    """A tiny in-memory GitHub: paginated open issues, create, patch, comment, jobs and workflow runs."""

    def __init__(self, step="Seal, upload offsite, read the stored copy back and verify it", last_success=None, existing=()):
        self.issues = [dict(i) for i in existing]
        self.step, self.last_success = step, last_success or {}
        self.comments, self.log = [], []

    def __call__(self, method, resource, token, body=None):
        assert token == TOKEN
        self.log.append((method, resource))
        if method == "GET" and resource.startswith("issues?state=open"):
            page = int(resource.split("&page=")[1])
            open_issues = [i for i in self.issues if i.get("state", "open") == "open"]
            return open_issues[(page - 1) * 100: page * 100]
        if method == "POST" and resource == "issues":
            issue = {"number": 1000 + len(self.issues), "title": body["title"], "body": body["body"], "state": "open"}
            self.issues.append(issue)
            return issue
        if method == "PATCH" and resource.startswith("issues/"):
            number = int(resource.split("/")[1])
            next(i for i in self.issues if i["number"] == number)["body"] = body["body"]
            return {}
        if method == "POST" and resource.endswith("/comments"):
            self.comments.append((int(resource.split("/")[1]), body["body"]))
            return {}
        if "/jobs" in resource:
            return jobs(self.step)
        if resource.startswith("actions/workflows/"):
            name = next(n for n, f in alerts.MONITORED.items() if f in resource)
            when = self.last_success.get(name)
            return {"workflow_runs": [{"run_started_at": when, "created_at": when}] if when else []}
        raise AssertionError((method, resource))

    @property
    def open_alert_issues(self):
        return [i for i in self.issues if i.get("state", "open") == "open" and i["title"].startswith("Chrome-AI alert: ")]


@pytest.fixture()
def wired(monkeypatch):
    for key in ("CHROME_AI_WORKFLOW", "CHROME_AI_CONCLUSION", "CHROME_AI_BRANCH", "CHROME_AI_REPOSITORY", "CHROME_AI_RUN_URL",
                "CHROME_AI_HEAD_SHA", FLAG, alerts.WEBHOOK_ENV, alerts.HEARTBEAT_ENV, "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY",
                "GITHUB_REPOSITORY", "CHROME_AI_REPO_PRIVATE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    monkeypatch.setenv("CHROME_AI_REPOSITORY", alerts.REPOSITORY)
    monkeypatch.setenv("CHROME_AI_BRANCH", "main")

    def fire(store, workflow=OFFSITE, conclusion="failure", run=1, activated=True):
        monkeypatch.setattr(alerts, "api", store)
        monkeypatch.setenv("CHROME_AI_WORKFLOW", workflow)
        monkeypatch.setenv("CHROME_AI_CONCLUSION", conclusion)
        monkeypatch.setenv("CHROME_AI_RUN_URL", f"{RUN_BASE}{run}")
        if activated:
            monkeypatch.setenv(FLAG, "true")
        else:
            monkeypatch.delenv(FLAG, raising=False)
        alerts.main(["--failed-run"])
    return fire


def out(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


# ------------------------------------------------- not activated vs failed ----

@pytest.mark.parametrize("value,state", [(None, "not_activated"), ("", "not_activated"), ("false", "not_activated"),
                                         ("TRUE-ish", "not_activated"), ("1", "not_activated"), ("yes", "not_activated"),
                                         ("true", "activated"), (" True ", "activated")])
def test_activation_state_needs_exactly_true(value, state):
    env = {} if value is None else {FLAG: value}
    assert alerts.activation_state(OFFSITE, env) == state
    assert alerts.activation_state(OFFSITE_RESTORE, env) == state
    assert alerts.activation_state(BACKUP, env) == "activated"  # ungated workflows are always live


@pytest.mark.parametrize("conclusion", ["failure", "skipped", "cancelled", "success", "timed_out"])
def test_a_not_activated_workflow_never_produces_an_incident(wired, capsys, conclusion):
    store = GitHubStore()
    wired(store, conclusion=conclusion, activated=False)
    result = out(capsys)
    assert result["status"] == "not_activated_no_incident" and "not activated" in result["info"]
    assert store.log == [] and store.issues == []  # not even a GitHub API call


def test_an_activated_failing_workflow_is_a_real_incident_with_the_activation_note(wired, capsys):
    store = GitHubStore()
    wired(store, activated=True)
    assert out(capsys)["status"] == "new_alert_created"
    [issue] = store.open_alert_issues
    assert issue["title"] == f"Chrome-AI alert: {OFFSITE} failed"
    assert "ACTIVATED" in issue["body"] and "real incident" in issue["body"] and "Activation incomplete" not in issue["body"]


def test_activated_but_unconfigured_is_an_incident_that_says_activation_is_incomplete(wired, capsys):
    store = GitHubStore(step="Offsite is configured")
    wired(store, activated=True)
    body = store.open_alert_issues[0]["body"]
    assert "Activation incomplete" in body and "docs/ACTIVATION_CHECKLIST.md" in body and FLAG in body
    assert "Nothing was uploaded" in body


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "success"])
def test_an_activated_non_failure_is_not_an_incident(wired, capsys, conclusion):
    store = GitHubStore()
    wired(store, conclusion=conclusion, activated=True)
    assert out(capsys)["status"] == "not_an_actionable_main_branch_failure" and store.issues == []


def test_a_failure_on_a_branch_or_fork_is_not_an_incident_even_when_activated():
    assert alerts.classify_run(OFFSITE, conclusion="failure", branch="feature/x", repository=alerts.REPOSITORY, env={FLAG: "true"})[1] is None
    assert alerts.classify_run(OFFSITE, conclusion="failure", branch="main", repository="evil/fork", env={FLAG: "true"})[1] is None


def test_freshness_not_activated_reports_information_and_opens_nothing_for_offsite(wired, monkeypatch, capsys, tmp_path):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    recent = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    store = GitHubStore(last_success={n: recent for n in alerts.MONITORED})
    monkeypatch.setattr(alerts, "api", store)
    alerts.main(["--check-freshness"])
    captured = capsys.readouterr()
    result = json.loads(captured.out.strip().splitlines()[-1])
    assert result["status"] == "all_required_workflows_recent_no_alerts" and result["offsite_schedules_checked"] is False
    assert set(result["not_activated"]) == {OFFSITE, OFFSITE_RESTORE}
    assert "::notice title=Not activated::" in captured.out and "Not activated (informational, no incident)" in summary.read_text()
    assert store.issues == []


def test_freshness_not_activated_opens_nothing_even_if_the_offsite_workflows_never_ran(wired, monkeypatch, capsys):
    recent = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    store = GitHubStore(last_success={n: recent for n in alerts.STALE_WORKFLOWS})  # offsite: no runs at all
    monkeypatch.setattr(alerts, "api", store)
    alerts.main(["--check-freshness"])
    assert store.issues == []


def test_freshness_activated_and_never_run_or_stale_is_an_incident(wired, monkeypatch, capsys):
    monkeypatch.setenv(FLAG, "true")
    now = datetime.now(timezone.utc)
    last = {n: (now - timedelta(hours=3)).isoformat() for n in alerts.STALE_WORKFLOWS}
    last[OFFSITE_RESTORE] = (now - timedelta(days=60)).isoformat()  # stale
    # OFFSITE has never run -> no entry
    store = GitHubStore(last_success=last)
    monkeypatch.setattr(alerts, "api", store)
    alerts.main(["--check-freshness"])
    titles = sorted(i["title"] for i in store.issues)
    assert titles == sorted([f"Chrome-AI alert: {OFFSITE} has not succeeded recently",
                             f"Chrome-AI alert: {OFFSITE_RESTORE} has not succeeded recently"])
    assert all("What to do now" in i["body"] for i in store.issues)


def test_freshness_activated_and_recent_is_quiet(wired, monkeypatch, capsys):
    monkeypatch.setenv(FLAG, "true")
    recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    store = GitHubStore(last_success={n: recent for n in alerts.MONITORED})
    monkeypatch.setattr(alerts, "api", store)
    alerts.main(["--check-freshness"])
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert result["status"] == "all_required_workflows_recent_no_alerts" and result["offsite_schedules_checked"] is True
    assert result["not_activated"] == [] and store.issues == []


# ----------------------------------------------------------- in-job guard ----

GOOD_GUARD_ENV = {FLAG: "true", "GITHUB_REPOSITORY": alerts.REPOSITORY, "CHROME_AI_REPO_PRIVATE": "true"}


def test_the_guard_activates_only_with_the_switch_the_right_repository_and_a_private_repo():
    assert alerts.activation_guard(OFFSITE, GOOD_GUARD_ENV)["status"] == "activated"
    for change, fragment in (({FLAG: "false"}, "is not 'true'"), ({FLAG: ""}, "is not 'true'"),
                             ({"GITHUB_REPOSITORY": "someone/fork"}, "expected repository"),
                             ({"CHROME_AI_REPO_PRIVATE": "false"}, "not confirmed private"),
                             ({"CHROME_AI_REPO_PRIVATE": ""}, "not confirmed private")):
        result = alerts.activation_guard(OFFSITE, {**GOOD_GUARD_ENV, **change})
        assert result["status"] == "not_activated" and any(fragment in r for r in result["reasons"]), change
    assert alerts.activation_guard(OFFSITE, {})["status"] == "not_activated"


def test_the_guard_cli_is_informational_exits_zero_and_gates_the_following_steps(wired, monkeypatch, capsys, tmp_path):
    output, summary = tmp_path / "out", tmp_path / "sum"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_REPOSITORY", alerts.REPOSITORY)
    monkeypatch.setenv("CHROME_AI_REPO_PRIVATE", "true")
    alerts.main(["--activation-guard", OFFSITE])  # switch unset: returns normally (exit code 0)
    shown = capsys.readouterr().out
    assert output.read_text() == "activated=false\n" and "NOT ACTIVATED (informational, not a failure)" in shown
    assert "docs/ACTIVATION_CHECKLIST.md" in summary.read_text()
    output.write_text("")
    monkeypatch.setenv(FLAG, "true")
    alerts.main(["--activation-guard", OFFSITE])
    assert output.read_text() == "activated=true\n"
    with pytest.raises(ValueError):
        alerts.main(["--activation-guard", BACKUP])  # only gated workflows have a guard


# ------------------------------------------------------------ deduplication ----

def test_the_same_failed_run_delivered_twice_opens_one_issue_and_changes_nothing(wired, capsys):
    store = GitHubStore()
    wired(store, run=11)
    wired(store, run=11)
    assert len(store.open_alert_issues) == 1 and out(capsys)["incident"] == "unchanged"
    assert [m for m, _ in store.log if m in {"PATCH"}] == [] and store.comments == []


def test_a_repeat_failure_updates_the_existing_issue_counter_instead_of_opening_another(wired, capsys):
    store = GitHubStore()
    wired(store, run=11)
    wired(store, run=12)
    wired(store, run=13)
    [issue] = store.open_alert_issues
    assert "**Occurrences while this issue is open:** 3" in issue["body"] and "run 13" in issue["body"]
    assert issue["body"].count("chrome-ai-tracking:begin") == 1 and issue["body"].count("chrome-ai-incident-key") == 1
    assert "failure:chrome-ai-offsite-backup.yml" in issue["body"]
    assert len(store.comments) == 2 and "occurrence 3" in store.comments[-1][1]
    assert out(capsys)["incident"] == "updated"
    assert issue["body"].count("What failed") == 1  # the explanation is never duplicated


def test_comment_noise_is_capped_but_the_counter_keeps_counting(wired):
    store = GitHubStore()
    for run in range(1, 21):
        wired(store, run=run)
    [issue] = store.open_alert_issues
    assert "**Occurrences while this issue is open:** 20" in issue["body"]
    assert len(store.comments) == alerts.MAX_RECURRENCE_COMMENTS
    assert len(store.open_alert_issues) == 1


def test_closing_the_issue_rearms_it_and_a_new_incident_opens_a_new_issue(wired):
    store = GitHubStore()
    wired(store, run=1)
    store.issues[0]["state"] = "closed"
    wired(store, run=2)
    assert len(store.issues) == 2 and len(store.open_alert_issues) == 1


def test_failure_and_stale_incidents_for_one_workflow_are_separate_keys(wired, monkeypatch):
    store = GitHubStore()
    wired(store, run=1)
    monkeypatch.setattr(alerts, "latest_successful_workflow", lambda name, token: None)
    monkeypatch.setattr(alerts, "api", store)
    alerts.main(["--check-freshness"])
    keys = [alerts.KEY_MARKER.search(i["body"]).group(1) for i in store.issues]
    assert keys.count("failure:chrome-ai-offsite-backup.yml") == 1 and "stale:chrome-ai-offsite-backup.yml" in keys
    assert len(keys) == len(set(keys))
    before = len(store.issues)
    alerts.main(["--check-freshness"])  # the same day again: nothing new and no change
    assert len(store.issues) == before


def test_pagination_finds_an_existing_incident_beyond_the_first_100_open_issues(wired):
    filler = [{"number": n, "title": f"unrelated {n}", "body": ""} for n in range(1, 151)]
    store = GitHubStore(existing=filler)
    wired(store, run=1)
    wired(store, run=2)
    assert len(store.open_alert_issues) == 1 and any("page=2" in r for _, r in store.log)


def test_pull_requests_and_edited_titles_are_handled(wired):
    store = GitHubStore()
    wired(store, run=1)
    store.issues[0]["title"] = "renamed by a human"  # the key marker still identifies the incident
    store.issues.append({"number": 5, "title": f"Chrome-AI alert: {OFFSITE} failed", "body": "", "pull_request": {}})
    wired(store, run=2)
    assert len([i for i in store.issues if "pull_request" not in i]) == 1
    assert "Occurrences while this issue is open:** 2" in store.issues[0]["body"]


def test_a_legacy_issue_without_tracking_markers_is_updated_in_place(wired):
    title = f"Chrome-AI alert: {BACKUP} failed"
    store = GitHubStore(existing=[{"number": 42, "title": title, "body": "old body"}])
    wired(store, workflow=BACKUP, run=7)
    assert len(store.issues) == 1 and "old body" in store.issues[0]["body"] and "Occurrences" in store.issues[0]["body"]


def test_incident_keys_are_closed_world():
    assert alerts.incident_key("failure", OFFSITE) == "failure:chrome-ai-offsite-backup.yml"
    for kind, name in (("other", OFFSITE), ("failure", "Chrome AI unknown")):
        with pytest.raises(ValueError):
            alerts.incident_key(kind, name)
    with pytest.raises(ValueError):
        alerts.record_incident("not an alert title", "x", TOKEN)


# ----------------------------------------------------------- secret leakage ----

WEBHOOK = "https://hooks.sentinel-hook-1a2b3c.example.net/services/T000/B000/XYZSENTINELPATH"
HEARTBEAT = "https://hc.sentinel-ping-4e5f6a.example.net/ping/SENTINEL-UUID-7b8c"
LEAK_TOKENS = ["sentinel-hook-1a2b3c", "XYZSENTINELPATH", "sentinel-ping-4e5f6a", "SENTINEL-UUID-7b8c", TOKEN]


def assert_clean(*texts):
    for text in texts:
        for token in LEAK_TOKENS:
            assert token not in text, token


def test_no_secret_url_or_token_reaches_issues_comments_stdout_or_stderr(wired, monkeypatch, capsys):
    store = GitHubStore()
    monkeypatch.setenv(alerts.WEBHOOK_ENV, WEBHOOK)
    monkeypatch.setenv(alerts.HEARTBEAT_ENV, HEARTBEAT)
    real = alerts.notify_external

    class Broken:  # a channel failure whose error text contains the URL, as real URL libraries do
        def open(self, request, timeout):
            raise URLError(f"cannot reach {request.full_url}")
    monkeypatch.setattr(alerts, "notify_external", lambda *a, **k: real(*a, **k, opener=Broken()))
    for run in (1, 2, 3):
        wired(store, run=run)
    captured = capsys.readouterr()
    bodies = [i["body"] for i in store.issues] + [c for _, c in store.comments] + [json.dumps(store.log)]
    assert_clean(captured.out, captured.err, *bodies)
    assert "::warning::" in captured.err  # the failure was visible, without the URL


def test_heartbeat_failures_and_invalid_urls_never_echo_the_url(monkeypatch, capsys):
    class Broken:
        def open(self, request, timeout):
            raise URLError(f"cannot reach {request.full_url}")
    assert alerts.ping_heartbeat("fail", HEARTBEAT, opener=Broken()) == "heartbeat_ping_failed"
    for bad in (HEARTBEAT.replace("https", "http"), "https://user:pw@hc.sentinel-ping-4e5f6a.example.net/x",
                "https://127.0.0.1/ping/SENTINEL-UUID-7b8c", "ftp://hc.sentinel-ping-4e5f6a.example.net/SENTINEL-UUID-7b8c"):
        assert alerts.ping_heartbeat("success", bad) == "heartbeat_url_invalid"
    monkeypatch.setenv(alerts.HEARTBEAT_ENV, HEARTBEAT.replace("https", "http"))
    alerts.main(["--heartbeat", "success"])
    captured = capsys.readouterr()
    assert_clean(captured.out, captured.err)
    assert "pw@" not in captured.err


def test_external_notification_text_contains_only_workflow_step_and_run_link():
    sent = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout):
            sent.append(request.data.decode())
            return Resp()
    assert alerts.notify_external("Chrome-AI alert: x failed", OFFSITE, [{"job": "j", "step": "Seal, upload"}],
                                  f"{RUN_BASE}9", WEBHOOK, opener=Opener())
    assert_clean(*sent)
    assert f"{RUN_BASE}9" in sent[0]
