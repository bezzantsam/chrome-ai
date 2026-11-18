"""Fail-only issue alert policy, mocked API and staleness checks."""
from datetime import datetime, timezone, timedelta
import pytest

from chrome_ai import pipeline_alerts as alerts


def test_only_main_failure_from_original_repo_alerts():
    n = "Chrome AI permanent official-source archive"
    title = alerts.failure_title(
        n, conclusion="failure", branch="main", repository=alerts.REPOSITORY
    )
    assert title == f"Chrome-AI alert: {n} failed"
    for conclusion in ("success", "cancelled", "skipped"):
        assert alerts.failure_title(
            n, conclusion=conclusion, branch="main",
            repository=alerts.REPOSITORY,
        ) is None
    assert alerts.failure_title(
        n, conclusion="failure", branch="feature/foo",
        repository=alerts.REPOSITORY,
    ) is None
    assert alerts.failure_title(
        n, conclusion="failure", branch="main",
        repository="outsider/malicious",
    ) is None
    assert alerts.failure_title(
        "Chrome AI research tests", conclusion="failure",
        branch="main", repository=alerts.REPOSITORY
    ) is None


def test_preflight_health_and_weekly_backup_staleness_are_distinct():
    current = datetime(2026, 11, 13, 19, tzinfo=timezone.utc)
    recent = {name: (current - timedelta(hours=7)).isoformat()
              for name in alerts.STALE_WORKFLOWS}
    assert alerts.stale_titles(recent, current) == []
    recent["Chrome AI scheduled private shadow issuance"] = (
        current - timedelta(days=4)).isoformat()
    assert alerts.stale_titles(recent, current) == [
        "Chrome-AI alert: Chrome AI scheduled private shadow issuance has not succeeded recently"
    ]
    recent["Chrome AI independent private app-data backup"] = None
    assert len(alerts.stale_titles(recent, current)) == 2


def test_stale_dates_require_timezone():
    with pytest.raises(ValueError, match="timezone-aware"):
        alerts.stale_titles({}, datetime(2026, 11, 13))
    with pytest.raises(ValueError, match="UTC offset"):
        alerts.aware_utc("2026-11-13T19:00:00")


def test_manual_or_push_success_cannot_hide_a_missed_schedule(monkeypatch):
    """Only a scheduled success should reset the scheduled-run watchdog."""
    from urllib.parse import parse_qs, urlsplit

    now = datetime(2026, 11, 18, tzinfo=timezone.utc)
    recent_push = {"event": "push", "created_at": now.isoformat(), "run_started_at": now.isoformat()}
    old_time = (now - timedelta(days=20)).isoformat()
    old_schedule = {"event": "schedule", "created_at": old_time, "run_started_at": old_time}

    def fake_api(method, resource, token, body=None):
        assert method == "GET"
        params = parse_qs(urlsplit(resource).query)
        assert params.get("branch") == ["main"]
        assert params.get("status") == ["success"]
        assert params.get("per_page") == ["1"]
        return {"workflow_runs": [old_schedule if params.get("event") == ["schedule"] else recent_push]}

    monkeypatch.setattr(alerts, "api", fake_api)
    name = "Chrome AI private portfolio health dashboard"
    latest = alerts.latest_successful_workflow(name, "test-token")
    assert alerts.stale_titles({k: latest if k == name else now.isoformat() for k in alerts.STALE_WORKFLOWS}, now) == [
        f"Chrome-AI alert: {name} has not succeeded recently"
    ]


def test_no_scheduled_success_remains_missing(monkeypatch):
    monkeypatch.setattr(alerts, "api", lambda *args, **kwargs: {"workflow_runs": []})
    assert alerts.latest_successful_workflow("Chrome AI private portfolio health dashboard", "test-token") is None


def test_manual_rerun_does_not_refresh_original_schedule_time(monkeypatch):
    now = datetime(2026, 11, 18, tzinfo=timezone.utc)
    old_time = (now - timedelta(days=20)).isoformat()
    rerun = {"event": "schedule", "run_attempt": 2, "created_at": old_time, "run_started_at": now.isoformat()}
    monkeypatch.setattr(alerts, "api", lambda *args, **kwargs: {"workflow_runs": [rerun]})
    name = "Chrome AI private portfolio health dashboard"
    latest = alerts.latest_successful_workflow(name, "test-token")
    assert latest == old_time
    assert alerts.stale_titles({k: latest if k == name else now.isoformat() for k in alerts.STALE_WORKFLOWS}, now) == [
        f"Chrome-AI alert: {name} has not succeeded recently"
    ]


def test_missing_original_creation_time_is_not_replaced_by_rerun_time(monkeypatch):
    rerun = {"event": "schedule", "run_started_at": "2026-11-18T00:00:00Z"}
    monkeypatch.setattr(alerts, "api", lambda *args, **kwargs: {"workflow_runs": [rerun]})
    assert alerts.latest_successful_workflow("Chrome AI private portfolio health dashboard", "test-token") is None


def test_deduplicated_issue_creation(monkeypatch):
    calls = []
    def fake_api(method, resource, token, body=None):
        calls.append((method, resource, body))
        if method == "GET":
            return [
                {"title": "Chrome-AI alert: already exists"},
                {"title": "Chrome-AI alert: other issue", "pull_request": {}},
            ]
        return {"number": 72}
    monkeypatch.setattr(alerts, "api", fake_api)
    assert not alerts.create_if_new(
        "Chrome-AI alert: already exists", "reason", "token"
    )
    assert len(calls) == 1
    assert alerts.create_if_new(
        "Chrome-AI alert: new failure", "reason", "token"
    )
    assert calls[-1][0] == "POST"
    assert calls[-1][2]["title"] == "Chrome-AI alert: new failure"
    assert "failure-only" in calls[-1][2]["body"]


def test_no_long_or_untrusted_title(monkeypatch):
    with pytest.raises(ValueError, match="unsafe"):
        alerts.create_if_new("fake news", "", "token")
    with pytest.raises(ValueError, match="unsafe"):
        alerts.create_if_new("Chrome-AI alert: " + "a" * 300, "", "token")


def test_each_critical_workflow_has_exact_source_filename():
    assert len(alerts.MONITORED) == 5
    assert len(alerts.STALE_WORKFLOWS) == 4
    assert all(alerts.MONITORED[k].endswith(".yml")
               for k in alerts.MONITORED)
    assert "chrome-ai-private-backup.yml" in alerts.MONITORED.values()
