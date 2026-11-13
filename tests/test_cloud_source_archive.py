"""Network-free tests for permanent, review-only cloud source archiving."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone

import pytest

from chrome_ai import cloud_source_archive as a
from chrome_ai.refresh_sources import source_specs


DAY = date(2026, 11, 12)
SOURCES = a.approved_source_specs(DAY)
RAW = b"<!DOCTYPE html><html><body>Buoy 10 official 2026 index</body></html>"


def _capture(raw=RAW, key="wdfw_buoy10_index", at=None):
    return a.make_capture(
        key, SOURCES[key]["url"], raw,
        at or datetime(2026, 11, 12, 12, 20, tzinfo=timezone.utc),
        today=DAY,
    )


def test_same_raw_bytes_sha_but_distinct_retrieval_vintages():
    first = _capture()
    second = _capture(at=datetime(2026, 11, 12, 13, 20, tzinfo=timezone.utc))
    assert first["sha256"] == second["sha256"]
    assert first["capture_id"] != second["capture_id"]
    assert first["data_status"] == "raw_needs_review"
    assert first["metadata"]["approved_for_training"] is False
    assert first["metadata"]["approved_for_scoring"] is False
    assert first["metadata"]["approved_for_forecast"] is False


def test_reject_unapproved_provider_and_wrong_source_url():
    with pytest.raises(ValueError, match="Unapproved source"):
        a.make_capture("unknown", "https://example.org", RAW,
                       datetime.now(timezone.utc), today=DAY)
    with pytest.raises(ValueError, match="Unapproved source"):
        a.make_capture("wdfw_buoy10_index", "https://attacker.invalid/page",
                       RAW, datetime.now(timezone.utc), today=DAY)


def test_reject_empty_and_non_html_source():
    for raw in (b"", b"error", b"<html>not the expected fishery</html>"):
        with pytest.raises(ValueError):
            _capture(raw=raw)
    with pytest.raises(ValueError):
        _capture(raw=b"x" * (a.MAX_SOURCE_BYTES + 1))


def test_realistic_validated_source_shapes_and_noaa_errors():
    assert a.validate_source(
        "odfw_columbia_weekly_report", SOURCES["odfw_columbia_weekly_report"]["url"],
        b"<html>Columbia weekly fishing report</html>", DAY,
    )["review_required"] is True
    raw = b"Date Time,Prediction,Type\n2026-11-12 04:00,8.2,H\n2026-11-12 09:00,-0.2,L\n"
    assert a.validate_source(
        "astoria_tide_predictions", SOURCES["astoria_tide_predictions"]["url"],
        raw, DAY,
    )["approved_for_scoring"] is False
    with pytest.raises(ValueError, match="NOAA"):
        a.validate_source("astoria_tide_predictions",
                          SOURCES["astoria_tide_predictions"]["url"],
                          b'{"error":"bad request"}', DAY)
    assert a.validate_source(
        "noaa_ndbc_46029_realtime",
        SOURCES["noaa_ndbc_46029_realtime"]["url"],
        b"#YY MM DD hh mm WDIR WSPD GST\n2026 11 12 12 00 180 4.1 5.0\n",
        DAY,
    )["approved_for_forecast"] is False


def test_naive_timestamp_rejected():
    with pytest.raises(ValueError, match="UTC offset"):
        _capture(at=datetime(2026, 11, 12, 12))


class FakeConn:
    def __init__(self, content=RAW):
        self.raw = content
        self.last = None
        self.last_query = ""
        self.objects = {}
        self.captures = {}
        self.write_ops = []

    def transaction(self):
        return nullcontext()

    def execute(self, query, args=None):
        self.last_query = query
        if "insert into" in query:
            self.write_ops.append(query)
            if "source_blobs" in query:
                self.objects.setdefault(args[0], args[1])
            elif "source_captures" in query:
                self.captures.setdefault(
                    args[0],
                    (args[1], args[2], args[3],
                     datetime.fromisoformat(args[4]), "raw_needs_review",
                     args[5].obj, datetime.fromisoformat(args[4])),
                )
        return self

    def fetchall(self):
        return [(a.PROJECT_REF,)]

    def fetchone(self):
        if "select current_user" in self.last_query:
            return (a.WRITER_ROLE,)
        if "from chrome_ai.source_blobs" in self.last_query:
            import hashlib
            digest = self.last_query  # query metadata never contains blob
            blob = next(iter(self.objects.values()))
            return (len(blob), hashlib.sha256(blob).hexdigest())
        if "from chrome_ai.source_captures" in self.last_query:
            return next(iter(self.captures.values()))
        raise AssertionError(f"Unexpected query: {self.last_query}")


def test_archive_verifies_bytes_and_refuses_to_rewrite():
    conn = FakeConn()
    payload = _capture()
    assert a.archive_capture(conn, payload) == payload["capture_id"]
    assert len(conn.objects) == 1 and len(conn.captures) == 1
    assert a.archive_capture(conn, payload) == payload["capture_id"]
    assert len(conn.objects) == 1 and len(conn.captures) == 1
    assert all("update chrome_ai" not in q.lower() for q in conn.write_ops)


def test_archive_rejects_conflicting_raw_bytes():
    conn = FakeConn()
    payload = _capture()
    conn.objects[payload["sha256"]] = b"corrupt"
    with pytest.raises(ValueError, match="integrity"):
        a.archive_capture(conn, payload)


def test_retired_tls_invalid_odfw_daily_source_excluded():
    assert "odfw_creel_index" not in SOURCES
    assert "odfw_columbia_weekly_report" in SOURCES
    assert SOURCES["odfw_columbia_weekly_report"]["type"] == "weekly_summary_research_only"
    with pytest.raises(ValueError, match="Unapproved source"):
        a.make_capture(
            "odfw_creel_index",
            source_specs(DAY)["odfw_creel_index"]["url"],
            b"<html>old site</html>",
            datetime.now(timezone.utc), today=DAY,
        )
