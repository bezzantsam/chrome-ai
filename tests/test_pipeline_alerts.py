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
    # 5 original critical workflows + restore rehearsal + the two offsite workflows.
    assert len(alerts.MONITORED) == 8
    # Always-expected schedules: the original 4 plus the monthly restore rehearsal.
    # The offsite schedules are only expected once the principal enables the offsite destination.
    assert len(alerts.STALE_WORKFLOWS) == 5
    assert set(alerts.OFFSITE_STALE_WORKFLOWS) <= set(alerts.MONITORED)
    assert all(alerts.MONITORED[k].endswith(".yml")
               for k in alerts.MONITORED)
    assert "chrome-ai-private-backup.yml" in alerts.MONITORED.values()
