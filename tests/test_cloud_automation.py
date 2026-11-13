"""Offline safety tests for cloud-scheduled frozen Chinook inference."""
from datetime import date, datetime, timezone
import hashlib

import pytest

from chrome_ai import cloud_automation as cloud


def test_exact_seven_calendar_day_scoring_window():
    assert cloud.primary_target(date(2027, 7, 25)) == date(2027, 8, 1)
    assert cloud.primary_target(date(2027, 8, 24)) == date(2027, 8, 31)
    assert cloud.primary_target(date(2027, 8, 1)) == date(2027, 8, 8)
    assert cloud.primary_target(date(2027, 7, 24)) is None
    assert cloud.primary_target(date(2027, 8, 25)) is None
    assert cloud.primary_target(date(2026, 11, 12)) is None


def test_outside_window_skips_even_with_no_database_secret(monkeypatch):
    monkeypatch.delenv(cloud.ENV_NAME, raising=False)
    result = cloud.run(clock=lambda: datetime(2026, 11, 12, 12, tzinfo=timezone.utc))
    assert result["status"] == "outside_predeclared_window_no_write"


def test_preflight_requires_dedicated_secret(monkeypatch):
    monkeypatch.delenv(cloud.ENV_NAME, raising=False)
    with pytest.raises(ValueError, match="Missing required"):
        cloud.run(preflight=True)


def test_reject_administrator_or_wrong_pooler_or_weak_tls():
    base = "postgresql://chrome_ai_forecast_writer.pjwwdqlchncvhssbndwz:test@aws-0-us-west-1.pooler.supabase.com:5432/postgres?sslmode=require"
    cloud.validate_writer_connection(base)
    with pytest.raises(ValueError, match="dedicated least-privilege"):
        cloud.validate_writer_connection(base.replace(
            "chrome_ai_forecast_writer.pjwwdqlchncvhssbndwz", "postgres.pjwwdqlchncvhssbndwz"
        ))
    with pytest.raises(ValueError, match="dedicated least-privilege"):
        cloud.validate_writer_connection(base.replace(
            "pjwwdqlchncvhssbndwz", "another-project"
        ))
    with pytest.raises(ValueError, match="dedicated least-privilege"):
        cloud.validate_writer_connection(base.replace(
            "sslmode=require", "sslmode=disable"
        ))
    with pytest.raises(ValueError, match="dedicated least-privilege"):
        cloud.validate_writer_connection(base.replace(":5432/", ":6543/"))


class FakeConn:
    def __init__(self, blob, *, valid_identity=True, model_id=None):
        self.blob = blob
        self.valid_identity = valid_identity
        self.model_id = model_id or cloud.MODEL_SHA

    def execute(self, sql, params=None):
        if "project_identity" in sql:
            value = cloud.PROJECT_REF if self.valid_identity else "unrelated"
            self.value = [(value,)]
        else:
            self.value = (
                cloud.MODEL_ID if self.model_id == cloud.MODEL_SHA else "not-the-model",
                cloud._artifact_key(cloud.MODEL_SHA),
                "frozen_model_json", self.blob,
            )
        return self

    def fetchall(self):
        return self.value

    def fetchone(self):
        return self.value


def test_model_bytes_must_match_pinned_sha_and_project(monkeypatch):
    contents = b'{"fixture":"frozen"}'
    monkeypatch.setattr(cloud, "MODEL_SHA", hashlib.sha256(contents).hexdigest())
    assert cloud.read_frozen_model(FakeConn(contents)) == contents
    with pytest.raises(ValueError, match="altered"):
        cloud.read_frozen_model(FakeConn(contents + b"tampered"))
    with pytest.raises(ValueError, match="Incorrect Chrome-AI"):
        cloud.read_frozen_model(FakeConn(contents, valid_identity=False))
    with pytest.raises(ValueError, match="altered"):
        cloud.read_frozen_model(FakeConn(contents, model_id="wrong"))


def test_aware_clock_required():
    with pytest.raises(ValueError, match="timezone-aware"):
        cloud.run(clock=lambda: datetime(2027, 7, 25, 13))


def test_bootstrap_uri_percent_encodes_reserved_password_characters():
    from chrome_ai.setup_forecast_secret import pooler_uri
    from psycopg.conninfo import conninfo_to_dict

    password = "Aa%?/,:#@+$whatever"
    for role in ("postgres", cloud.WRITER_ROLE):
        uri = pooler_uri(role, password)
        parsed = conninfo_to_dict(uri)
        assert parsed["password"] == password
        assert parsed["user"] == f"{role}.{cloud.PROJECT_REF}"
        assert parsed["host"] == cloud.POOLER_HOST
        assert parsed["sslmode"] == "require"
