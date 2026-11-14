"""Actionable alert content, optional external routing and heartbeat: offline, no network."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import re
from urllib.error import URLError

import pytest

from chrome_ai import pipeline_alerts as alerts

RUN = f"https://github.com/{alerts.REPOSITORY}/actions/runs/43500000001"
NOW = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)
SHA = "a" * 40
JOBS = {"jobs": [
    {"name": "backed-up-and-verified", "conclusion": "failure", "steps": [
        {"name": "Set up job", "conclusion": "success"},
        {"name": "Export and verify consistent READ ONLY PostgreSQL app-data snapshot", "conclusion": "failure"},
        {"name": "Archive PRIVATE backup", "conclusion": "skipped"},
    ]},
    {"name": "other-job", "conclusion": "success", "steps": []},
]}


def test_every_monitored_workflow_has_a_complete_runbook():
    assert set(alerts.RUNBOOKS) == set(alerts.MONITORED)
    for name, book in alerts.RUNBOOKS.items():
        assert len(book.steps) >= 3, name
        assert book.purpose and book.impact and book.verify, name
        assert not re.search(r"postgres(ql)?://|password\s*=|ghp_", " ".join(book.steps), re.I)


def test_failed_steps_are_names_only_and_sanitised():
    assert alerts.failed_steps_from_jobs(JOBS) == [
        {"job": "backed-up-and-verified",
         "step": "Export and verify consistent READ ONLY PostgreSQL app-data snapshot"}]
    hostile = {"jobs": [{"name": "j`<img src=x onerror=1>", "conclusion": "failure", "steps": [
        {"name": "step](http://evil.example)\n# fake heading <script>alert(1)</script>", "conclusion": "failure"}]}]}
    [item] = alerts.failed_steps_from_jobs(hostile)
    for value in item.values():
        assert not re.search(r"[<>`\[\]\n]", value)
    assert alerts.failed_steps_from_jobs({"jobs": [{"name": "boot", "conclusion": "failure", "steps": []}]})[0]["step"].startswith("(job failed")
    assert alerts.failed_steps_from_jobs({}) == []


def test_failure_message_says_what_failed_why_what_to_do_what_not_to_do_and_how_to_verify():
    name = "Chrome AI independent private app-data backup"
    steps = alerts.failed_steps_from_jobs(JOBS)
    text = alerts.failure_explanation(name, RUN, steps, head_sha=SHA)
    for heading in ("## What failed", "## Why it matters", "## What to do now", "## How to confirm it is fixed", "## What not to do"):
        assert heading in text
    assert RUN in text and name in text and "`" + SHA[:12] + "`" in text
    assert "Export and verify" in text and "database export or connection failed" in text
    assert "1. " in text and "2. " in text
    assert "Do not paste database URLs" in text and "Do not backfill" in text
    assert "docs/OPERATIONS_RUNBOOK.md" in text


def test_failure_message_still_useful_when_step_detail_is_unavailable_or_workflow_unknown():
    text = alerts.failure_explanation("Chrome AI permanent official-source archive", RUN, None)
    assert "could not be read automatically" in text and "## What to do now" in text
    odd = alerts.failure_explanation("Some other workflow", RUN, None)
    assert "## What not to do" in odd and RUN in odd


@pytest.mark.parametrize("step,needle", [
    ("Offsite is configured", "secret or setting is missing"),
    ("Install database and test dependencies", "Dependency"),
    ("Prove backup and monitor safeguards without accessing live data", "safety tests failed"),
    ("Fetch latest successful REAL private backup", "could not obtain the input"),
    ("Read back and verify stored copy", "verification step failed"),
    ("Upload sealed bundle to bucket", "Storing the copy failed"),
    ("Verify and RESTORE every table", "restore rehearsal failed"),
    ("Something unrelated", "does not match a known category"),
])
def test_step_hints(step, needle):
    assert needle in alerts.classify_step(step)


def test_stale_message_explains_the_disabled_schedule_case_and_gives_the_run_list():
    name = "Chrome AI independent private app-data backup"
    text = alerts.stale_explanation(name, (NOW - timedelta(days=20)).isoformat(), 12, NOW)
    assert "60 days" in text and "Run workflow" in text and "20 days ago" in text
    assert "chrome-ai-private-backup.yml" in text and "## What not to do" in text
    never = alerts.stale_explanation(name, None, 12, NOW)
    assert "never" in never


def test_restore_rehearsal_and_offsite_schedules():
    base = alerts.expected_schedules(False)
    assert "Chrome AI disposable PostgreSQL restore rehearsal" in base
    assert not set(alerts.OFFSITE_STALE_WORKFLOWS) & set(base)
    assert set(alerts.OFFSITE_STALE_WORKFLOWS) <= set(alerts.expected_schedules(True))
    recent = {n: (NOW - timedelta(days=1)).isoformat() for n in alerts.expected_schedules(True)}
    assert alerts.stale_titles(recent, NOW, alerts.expected_schedules(True)) == []
    recent["Chrome AI disposable PostgreSQL restore rehearsal"] = (NOW - timedelta(days=41)).isoformat()
    assert alerts.stale_titles(recent, NOW, alerts.expected_schedules(True)) == [
        "Chrome-AI alert: Chrome AI disposable PostgreSQL restore rehearsal has not succeeded recently"]
    # default call (no schedules argument) is unchanged
    assert alerts.stale_titles({n: None for n in alerts.STALE_WORKFLOWS}, NOW) != []


# --------------------------------------------------------------- end to end ----

class FakeGitHub:
    def __init__(self, existing=(), jobs=JOBS, fail_jobs=False):
        self.existing, self.jobs, self.fail_jobs, self.posts = list(existing), jobs, fail_jobs, []

    def __call__(self, method, resource, token, body=None):
        assert token == "token-for-tests"
        if resource.startswith("issues?state=open"):
            return self.existing
        if resource.startswith("actions/runs/") and "/jobs" in resource:
            if self.fail_jobs:
                raise URLError("boom")
            return self.jobs
        if method == "POST" and resource == "issues":
            self.posts.append(body)
            return {"number": 99}
        if resource.startswith("actions/workflows/"):
            return {"workflow_runs": []}
        raise AssertionError(resource)


@pytest.fixture()
def env(monkeypatch):
    for key, value in {
        "GH_TOKEN": "token-for-tests",
        "CHROME_AI_WORKFLOW": "Chrome AI independent private app-data backup",
        "CHROME_AI_CONCLUSION": "failure", "CHROME_AI_BRANCH": "main",
        "CHROME_AI_REPOSITORY": alerts.REPOSITORY, "CHROME_AI_RUN_URL": RUN, "CHROME_AI_HEAD_SHA": SHA,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(alerts.WEBHOOK_ENV, raising=False)
    monkeypatch.delenv(alerts.OFFSITE_FLAG_ENV, raising=False)


def test_failed_run_opens_one_issue_naming_the_failed_step(env, monkeypatch, capsys):
    gh = FakeGitHub()
    monkeypatch.setattr(alerts, "api", gh)
    alerts.main(["--failed-run"])
    assert json.loads(capsys.readouterr().out) == {"status": "new_alert_created"}
    [issue] = gh.posts
    assert issue["title"] == "Chrome-AI alert: Chrome AI independent private app-data backup failed"
    assert "Export and verify consistent READ ONLY PostgreSQL" in issue["body"]
    assert "What to do now" in issue["body"] and "failure-only" in issue["body"]
    assert "token-for-tests" not in issue["body"]


def test_duplicate_failures_do_not_repeat_the_issue_or_the_external_message(env, monkeypatch, capsys):
    title = "Chrome-AI alert: Chrome AI independent private app-data backup failed"
    gh = FakeGitHub(existing=[{"title": title}])
    monkeypatch.setattr(alerts, "api", gh)
    monkeypatch.setenv(alerts.WEBHOOK_ENV, "https://hooks.example.net/abc")
    sent = []
    monkeypatch.setattr(alerts, "notify_external", lambda *a, **k: sent.append(a) or True)
    alerts.main(["--failed-run"])
    assert json.loads(capsys.readouterr().out)["status"] == "existing_open_alert"
    assert gh.posts == [] and sent == []


def test_issue_is_created_even_when_step_lookup_fails(env, monkeypatch, capsys):
    gh = FakeGitHub(fail_jobs=True)
    monkeypatch.setattr(alerts, "api", gh)
    alerts.main(["--failed-run"])
    assert "could not be read automatically" in gh.posts[0]["body"]


def test_run_url_must_be_this_repository(env, monkeypatch):
    monkeypatch.setattr(alerts, "api", FakeGitHub())
    assert alerts.run_id_from_url(RUN) == "43500000001"
    assert alerts.run_id_from_url("https://github.com/evil/chrome-ai/actions/runs/1") is None
    assert alerts.run_id_from_url(RUN + "/../../x") is None
    monkeypatch.setenv("CHROME_AI_RUN_URL", "https://evil.example/actions/runs/1")
    with pytest.raises(ValueError, match="Invalid trusted"):
        alerts.main(["--failed-run"])


def test_external_channel_gets_one_short_message_for_a_new_incident(env, monkeypatch, capsys):
    gh = FakeGitHub()
    monkeypatch.setattr(alerts, "api", gh)
    monkeypatch.setenv(alerts.WEBHOOK_ENV, "https://hooks.example.net/secret-path-123")
    requests = []

    class Resp:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout):
            requests.append((request.full_url, json.loads(request.data), timeout))
            return Resp()

    real = alerts.notify_external
    monkeypatch.setattr(alerts, "notify_external", lambda *a, **k: real(*a, **k, opener=Opener()))
    alerts.main(["--failed-run"])
    out = json.loads(capsys.readouterr().out)
    assert out == {"status": "new_alert_created", "external_channel": "sent"}
    [(url, payload, timeout)] = requests
    assert url == "https://hooks.example.net/secret-path-123" and timeout == 10
    assert "FAILED" in payload["text"] and RUN in payload["text"] and "Export and verify" in payload["text"]
    assert "token-for-tests" not in json.dumps(payload) and "secret-path-123" not in json.dumps(payload)


def test_a_broken_external_channel_never_hides_the_github_issue(env, monkeypatch, capsys):
    gh = FakeGitHub()
    monkeypatch.setattr(alerts, "api", gh)
    monkeypatch.setenv(alerts.WEBHOOK_ENV, "https://hooks.example.net/x")

    class Broken:
        def open(self, request, timeout):
            raise URLError("down")

    real = alerts.notify_external
    monkeypatch.setattr(alerts, "notify_external", lambda *a, **k: real(*a, **k, opener=Broken()))
    alerts.main(["--failed-run"])
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "new_alert_created", "external_channel": "failed"}
    assert "::warning::" in captured.err and len(gh.posts) == 1


@pytest.mark.parametrize("url", [
    "http://hooks.example.net/x", "https://user:pw@hooks.example.net/x", "https://127.0.0.1/x", "https://10.0.0.5/x",
    "https://[::1]/x", "https://localhost/x", "https://metadata/x", "https://printer.local/x", "https://db.internal/x",
    "ftp://hooks.example.net", "", "https:///x",
])
def test_outbound_urls_are_https_public_dns_names_only(url):
    with pytest.raises(ValueError):
        alerts.validate_outbound_url(url)


def test_valid_outbound_url_is_accepted():
    assert alerts.validate_outbound_url("https://hc-ping.com/abcd-1234") == "https://hc-ping.com/abcd-1234"


def test_redirects_are_never_followed():
    assert alerts._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example") is None


def test_heartbeat_kinds_and_not_configured():
    calls = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout):
            calls.append((request.get_method(), request.full_url))
            return Resp()

    assert alerts.ping_heartbeat("success", "", opener=Opener()) == "heartbeat_not_configured"
    assert alerts.ping_heartbeat("success", "https://hc-ping.com/uuid/", opener=Opener()) == "heartbeat_sent"
    assert alerts.ping_heartbeat("fail", "https://hc-ping.com/uuid", opener=Opener()) == "heartbeat_sent"
    assert alerts.ping_heartbeat("start", "https://hc-ping.com/uuid", opener=Opener()) == "heartbeat_sent"
    assert calls == [("GET", "https://hc-ping.com/uuid"), ("GET", "https://hc-ping.com/uuid/fail"),
                     ("GET", "https://hc-ping.com/uuid/start")]
    with pytest.raises(ValueError):
        alerts.ping_heartbeat("sideways", "https://hc-ping.com/uuid")
    # a misconfigured URL is a visible warning, never a crash and never echoed
    assert alerts.ping_heartbeat("success", "http://hc-ping.com/uuid") == "heartbeat_url_invalid"


def test_heartbeat_ping_failure_is_a_warning_not_a_crash(capsys):
    class Broken:
        def open(self, request, timeout):
            raise URLError("down")

    assert alerts.ping_heartbeat("success", "https://hc-ping.com/uuid", opener=Broken()) == "heartbeat_ping_failed"
    assert "::warning::" in capsys.readouterr().err


def test_heartbeat_cli_without_configuration_succeeds_quietly(monkeypatch, capsys):
    monkeypatch.delenv(alerts.HEARTBEAT_ENV, raising=False)
    alerts.main(["--heartbeat", "success"])
    assert json.loads(capsys.readouterr().out) == {"status": "heartbeat_not_configured"}


def test_test_notification_without_channel_says_how_to_configure_it(monkeypatch, capsys):
    monkeypatch.delenv(alerts.WEBHOOK_ENV, raising=False)
    alerts.main(["--test-notification"])
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "external_channel_not_configured" and alerts.WEBHOOK_ENV in out["how"]


def test_freshness_check_only_expects_offsite_schedules_when_enabled(env, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(alerts, "latest_successful_workflow", lambda name, token: seen.append(name) or None)
    gh = FakeGitHub()
    monkeypatch.setattr(alerts, "api", gh)
    alerts.main(["--check-freshness"])
    assert not set(alerts.OFFSITE_STALE_WORKFLOWS) & set(seen)
    assert len(gh.posts) == len(alerts.STALE_WORKFLOWS)
    capsys.readouterr()
    seen.clear()
    gh.posts.clear()
    monkeypatch.setenv(alerts.OFFSITE_FLAG_ENV, "true")
    alerts.main(["--check-freshness"])
    assert set(alerts.OFFSITE_STALE_WORKFLOWS) <= set(seen)
    assert len(gh.posts) == len(alerts.STALE_WORKFLOWS) + len(alerts.OFFSITE_STALE_WORKFLOWS)
    assert all("What to do now" in post["body"] for post in gh.posts)
