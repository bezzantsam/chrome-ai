"""The seven-day scoring row is sealed before the manifest is written."""
from datetime import datetime, timezone
import hashlib
import json

import pandas as pd
import pytest

from chrome_ai.cloud_automation import (
    ENV_NAME, HORIZON_DAYS, MODEL_ID, PROJECT_REF, _artifact_key,
)
from chrome_ai.shadow_forecast import issue, select_primary_scoring_record
from chrome_ai.shadow_model import create_spec
from tests.test_shadow_forecast import _model, _tides


def test_primary_row_is_seven_local_days_ahead_and_other_rows_are_not():
    issued = datetime(2027, 7, 25, 20, tzinfo=timezone.utc)  # 13:00 PDT
    records = []
    for day in range(1, 32):
        records.append({
            "forecast_date_local": f"2027-08-{day:02d}",
            "observations_used_from_forecast_year": False,
            "predicted_retained_chinook_cpue": 0.1,
        })
    chosen = select_primary_scoring_record(records, issued, horizon_days=7)
    assert chosen["forecast_date_local"] == "2027-08-01"
    assert chosen is records[0]


def test_same_day_past_dates_outcomes_and_a_missing_horizon_are_refused():
    issued = datetime(2027, 8, 10, 18, tzinfo=timezone.utc)
    future = {
        "forecast_date_local": "2027-08-17",
        "observations_used_from_forecast_year": False,
    }
    same_day = {
        "forecast_date_local": "2027-08-10",
        "observations_used_from_forecast_year": False,
    }
    with pytest.raises(ValueError, match="strictly future"):
        select_primary_scoring_record([same_day, future], issued)
    leaked = dict(future)
    leaked["actual_cpue"] = 0.4
    with pytest.raises(ValueError, match="outcome"):
        select_primary_scoring_record([leaked], issued)
    with pytest.raises(ValueError, match="Missing exact primary"):
        select_primary_scoring_record([
            {"forecast_date_local": "2027-08-11",
             "observations_used_from_forecast_year": False},
        ], issued)
    with pytest.raises(ValueError, match="fixed at 7"):
        select_primary_scoring_record([future], issued, horizon_days=3)


def test_issue_seals_horizon_in_the_first_manifest_and_leaves_row_schema(tmp_path):
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model()) + "\n")
    at = datetime(2027, 7, 25, 20, tzinfo=timezone.utc)
    report = issue(
        model_path, tmp_path / "out", year=2027, fetch=lambda url: _tides(),
        clock=lambda: at, primary_horizon_days=7,
    )
    folder = tmp_path / "out" / "2027" / report["run_id"]
    manifest_path = folder / "issuance_manifest.json"
    first = manifest_path.read_bytes()
    manifest = json.loads(first)
    assert manifest["primary_scoring_horizon_calendar_days"] == 7
    assert manifest["primary_scoring_target_date"] == "2027-08-01"
    assert manifest["non_primary_rows_are_not_the_scoring_vintage"] is True
    assert manifest["prediction_rows"] == 31
    assert manifest_path.read_bytes() == first
    rows = [json.loads(line) for line in (folder / "issued_shadow_predictions.jsonl").read_text().splitlines()]
    assert "primary_scoring_target_date" not in rows[0]
    assert "actual_cpue" not in rows[0]
    chosen = select_primary_scoring_record(
        rows, datetime.fromisoformat(manifest["issued_at_utc"]), horizon_days=7,
    )
    assert chosen["forecast_date_local"] == "2027-08-01"
    assert rows[-1]["forecast_date_local"] == "2027-08-31"


def test_issue_without_horizon_keeps_the_early_batch_unlabeled(tmp_path):
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model()) + "\n")
    at = datetime(2026, 11, 11, 16, tzinfo=timezone.utc)
    report = issue(
        model_path, tmp_path / "out", year=2027, fetch=lambda url: _tides(),
        clock=lambda: at,
    )
    manifest = json.loads(
        (tmp_path / "out" / "2027" / report["run_id"] / "issuance_manifest.json").read_text()
    )
    assert manifest["primary_scoring_horizon_calendar_days"] is None
    assert manifest["primary_scoring_target_date"] is None
    assert report["prediction_rows"] == 31


class _Conn:
    def __init__(self, blob, digest):
        self.blob = blob
        self.digest = digest

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.sql = sql
        return self

    def fetchall(self):
        return [(PROJECT_REF,)]

    def fetchone(self):
        return (MODEL_ID, _artifact_key(self.digest), "frozen_model_json", self.blob)


def test_scheduled_run_does_not_rewrite_the_sealed_manifest(monkeypatch, tmp_path):
    spec = create_spec(
        pd.DataFrame([
            {
                "date": f"{year}-08-{day:02d}", "year": year, "august_day": day,
                "tide_high_ft": 8.0, "tide_low_ft": -1.0, "tide_range_ft": 9.0,
                "chinook_cpue": 0.2,
            }
            for year in range(2014, 2027) for day in (1, 15)
        ]),
        {"fixture_sha256": "d" * 64},
        created_utc="2026-11-11T00:00:00+00:00",
    )
    blob = (json.dumps(spec) + "\n").encode()
    digest = hashlib.sha256(blob).hexdigest()
    monkeypatch.setattr("chrome_ai.cloud_automation.MODEL_SHA", digest)
    monkeypatch.setenv(
        ENV_NAME,
        "postgresql://chrome_ai_forecast_writer.pjwwdqlchncvhssbndwz:test"
        "@aws-0-us-west-1.pooler.supabase.com:5432/postgres?sslmode=require",
    )
    import psycopg
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: _Conn(blob, digest))
    archived = {}

    def archive(conn, folder, model_path):
        raw = (folder / "issuance_manifest.json").read_bytes()
        archived["manifest"] = json.loads(raw)
        archived["bytes"] = raw
        return {"status": "imported_and_verified", "prediction_rows": 31}

    monkeypatch.setattr("chrome_ai.cloud_automation.archive_new_vintage", archive)
    from chrome_ai.shadow_forecast import issue as real_issue

    def sealed_issue(model_path, output_root, **kwargs):
        return real_issue(model_path, output_root, fetch=lambda url: _tides(), **kwargs)

    monkeypatch.setattr("chrome_ai.cloud_automation.issue", sealed_issue)
    from chrome_ai.cloud_automation import run
    result = run(clock=lambda: datetime(2027, 7, 25, 20, tzinfo=timezone.utc))
    assert result["primary_target"] == "2027-08-01"
    assert result["primary_horizon_days"] == HORIZON_DAYS
    assert archived["manifest"]["primary_scoring_target_date"] == "2027-08-01"
    assert archived["manifest"]["primary_scoring_horizon_calendar_days"] == 7
    assert "actual_cpue" not in json.dumps(archived["manifest"])
