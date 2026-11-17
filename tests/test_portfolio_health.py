"""Offline tests: private portfolio report must be read-only, exact and nonpromotional."""
from datetime import date, datetime, timezone, timedelta

import pytest
from chrome_ai import portfolio_health as h


class FakeConn:
    def __init__(self, *, original=31, candidate=0, snapshots=0, sources=None,
                 latest=None, forecasts=None):
        self.original = original
        self.candidate = candidate
        self.snapshots = snapshots
        self.sources = sources or [
            (key, 2, 1, datetime(2026, 11, 12, tzinfo=timezone.utc))
            for key in h.EXPECTED_SOURCES
        ]
        self.latest = latest
        self.forecasts = forecasts or []
        self.executed = []

    def execute(self, query, args=None):
        self.executed.append((query, args))
        lower = query.lower()
        if "where run_id=%s" in lower:
            self.next = (self.original,)
        elif "count(*) from chrome_ai.forecast_predictions)" in lower:
            self.next = (31, 1)
        elif "count(*) from chrome_ai.source_blobs)" in lower:
            self.next = (4, 8)
        elif "group by source_key" in lower:
            self.next = self.sources
        elif "select p.forecast_date_local" in lower:
            self.next = self.forecasts
        elif "count(*) from chrome_ai.wdfw_2027_daily_candidates)" in lower:
            self.next = (self.candidate, self.snapshots)
        elif "provisional_model_mae" in lower and "order by" in lower:
            self.next = self.latest
        else:
            raise AssertionError(f"Unexpected SQL: {query}")
        return self

    def fetchone(self):
        return self.next

    def fetchall(self):
        return self.next


@pytest.fixture
def stubbed(monkeypatch):
    monkeypatch.setattr(h, "verify_connection", lambda conn: None)
    monkeypatch.setattr(h, "read_frozen_model", lambda conn: b"test-verified-model")


def test_original_archive_and_sources_report_without_inventing_future_results(stubbed):
    conn = FakeConn()
    report = h.build_report(conn, now=datetime(2026, 11, 13, tzinfo=timezone.utc))
    assert report["frozen_model_verified"]
    assert report["forecast"]["original_november_2026_rows"] == 31
    assert report["forecast"]["exact_seven_day_2027_coverage"] == 0
    assert report["evaluation"]["unapproved_candidate_rows"] == 0
    assert report["evaluation"]["latest_provisional_model_mae"] is None
    assert not report["evaluation"]["independent_prospective_skill_approved"]
    assert report["warnings"] == []
    assert all(q.lstrip().lower().startswith("select") for q, _ in conn.executed)
    assert "No 2027 skill claim" in h.markdown(report)


def test_frozen_original_31_must_remain_complete(stubbed):
    with pytest.raises(ValueError, match="incomplete"):
        h.build_report(FakeConn(original=30), now=datetime.now(timezone.utc))


def test_source_absence_and_staleness_warn_without_fake_zero_metrics(stubbed):
    report = h.build_report(
        FakeConn(sources=[("wdfw_buoy10_index", 1, 1,
                           datetime(2026, 10, 1, tzinfo=timezone.utc))]),
        now=datetime(2026, 11, 13, tzinfo=timezone.utc),
    )
    assert len(report["warnings"]) == 4
    assert report["evaluation"]["latest_provisional_model_mae"] is None
    assert report["sources"]["providers"][1]["last_accepted_utc"] is None


@pytest.mark.parametrize("now, age, expected, limit", [
    (datetime(2027, 8, 20, tzinfo=timezone.utc), timedelta(days=3), "current", 3),
    (datetime(2027, 8, 20, tzinfo=timezone.utc), timedelta(days=3, seconds=1), "stale", 3),
    (datetime(2027, 11, 20, tzinfo=timezone.utc), timedelta(days=16), "current", 16),
    (datetime(2027, 11, 20, tzinfo=timezone.utc), timedelta(days=16, seconds=1), "stale", 16),
    (datetime(2027, 9, 20, tzinfo=timezone.utc), timedelta(seconds=-1), "future_timestamp", 3),
    (datetime(2027, 8, 1, tzinfo=timezone.utc), timedelta(days=6), "current", 16),
    (datetime(2027, 8, 4, tzinfo=timezone.utc), timedelta(days=4), "stale", 3),
])
def test_capture_freshness_uses_archive_cadence_and_rejects_future_timestamps(now, age, expected, limit):
    assert h.capture_freshness(now - age, now=now) == (expected, limit)


def test_capture_freshness_does_not_claim_observation_eligibility(stubbed):
    now = datetime(2027, 8, 20, tzinfo=timezone.utc)
    report = h.build_report(FakeConn(sources=[
        ("wdfw_buoy10_index", 1, 1, now + timedelta(seconds=1)),
    ]), now=now)
    sources = report["sources"]
    assert sources["providers"][0]["capture_freshness"] == "future_timestamp"
    assert sources["providers"][1]["capture_freshness"] == "missing"
    assert "not observation freshness or model eligibility" in sources["freshness_scope"]
    assert any("future timestamp" in warning for warning in report["warnings"])


def test_precise_seven_day_coverage_not_original_november_forecast(stubbed):
    day = date(2027, 8, 1)
    valid = (day, .3, .2, "jul25-run",
             datetime(2027, 7, 25, 13, tzinfo=timezone.utc),
             h.MODEL_SHA, True, True)
    original = (day, .4, .2, h.ORIGINAL_RUN,
                datetime(2026, 11, 11, tzinfo=timezone.utc),
                h.MODEL_SHA, True, True)
    report = h.build_report(
        FakeConn(forecasts=[original, valid]),
        now=datetime(2027, 8, 2, tzinfo=timezone.utc),
    )
    assert report["forecast"]["exact_seven_day_2027_coverage"] == 1


def test_unexpected_preseason_observations_are_not_promoted(stubbed):
    report = h.build_report(
        FakeConn(candidate=1, snapshots=1, latest=(0, None, None, False)),
        now=datetime(2026, 11, 13, tzinfo=timezone.utc),
    )
    assert any("Unexpected pre-season" in warning for warning in report["warnings"])
    assert not report["evaluation"]["independent_prospective_skill_approved"]


def test_approved_evaluation_is_anomaly_not_supported(stubbed):
    with pytest.raises(ValueError, match="Unexpected approved"):
        h.build_report(
            FakeConn(latest=(1, .2, .3, True)),
            now=datetime(2027, 9, 1, tzinfo=timezone.utc),
        )


def test_html_escapes_source_labels_and_excludes_database_secret(stubbed):
    result = h.build_report(FakeConn(),
        now=datetime(2026, 11, 13, tzinfo=timezone.utc))
    result["sources"]["providers"][0]["label"] = '<script>alert("x")</script>'
    page = h.html(result)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "CHROME_AI_FORECAST_DATABASE_URL" not in page
    assert "Private Model Operations" in page


def test_naive_clock_rejected(stubbed):
    with pytest.raises(ValueError, match="timezone-aware"):
        h.build_report(FakeConn(), now=datetime(2026, 11, 13))
