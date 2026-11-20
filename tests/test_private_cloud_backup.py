"""No-network private backup safety and round-trip tests."""
from contextlib import nullcontext
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
import gzip
import hashlib
import json

import pytest

from chrome_ai import private_cloud_backup as backup
from chrome_ai import retain_private_backup as retention


def test_typed_fields_round_trip():
    original = {
        "binary": b"\x00\xff\x01original source bytes",
        "date": date(2027, 8, 1),
        "timestamp": datetime(2027, 8, 2, 14, tzinfo=timezone.utc),
        "numeric": Decimal("0.0012000"),
        "metadata": [{"value": 3}, {"value": True}],
    }
    assert backup.decode(backup.encode(original)) == original
    with pytest.raises(ValueError, match="Naive"):
        backup.encode(datetime(2027, 8, 2))


class Desc:
    def __init__(self, name):
        self.name = name


class Cursor:
    def __init__(self, owner):
        self.owner = owner
        self.name = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql):
        assert sql.startswith("select * from chrome_ai.")
        self.name = sql.split("from chrome_ai.")[1].split(" ")[0]
        self.description = [Desc(k) for k in self.owner.records[self.name][0]]
        return self

    def __iter__(self):
        cols = [x.name for x in self.description]
        for row in self.owner.records[self.name]:
            yield tuple(row[k] for k in cols)


class FakeConn:
    def __init__(self):
        blob = b"<html>Original WDFW report bytes</html>"
        sha = hashlib.sha256(blob).hexdigest()
        self.blob = blob
        self.records = {table: [{key: f"{table}-id"}] for table, key in backup.TABLE_PK.items()}
        self.records["source_blobs"] = [{"sha256": sha, "content": blob}]
        self.records["private_artifacts"] = [{"sha256": sha, "content": blob}]
        self.records["forecast_predictions"] = [
            {"prediction_id": f"prediction-{i}", "run_id": backup.ORIGINAL_RUN}
            for i in range(31)
        ]
        self.records["project_identity"] = [{"project_ref": backup.PROJECT_REF}]
        self.original_count = 31

    def cursor(self, name):
        assert name.startswith("backup_")
        return Cursor(self)

    def execute(self, sql, args=None):
        assert "where run_id=%s" in sql
        assert args == (backup.ORIGINAL_RUN,)
        return self

    def fetchone(self):
        return (self.original_count,)


@pytest.fixture()
def fake_cloud(monkeypatch):
    conn = FakeConn()
    sha = hashlib.sha256(conn.blob).hexdigest()
    monkeypatch.setattr(backup, "MODEL_SHA", sha)
    monkeypatch.setattr(backup, "verify_connection", lambda conn: None)
    monkeypatch.setattr(backup, "read_frozen_model", lambda conn: conn.blob)
    monkeypatch.setattr(backup, "schema_metadata", lambda conn: {"tables": list(backup.TABLE_PK)})
    return conn


def test_complete_verified_export_and_original_bytes(fake_cloud, tmp_path):
    dest = tmp_path / "backup"
    result = backup.write_backup(
        fake_cloud, dest, now=datetime(2026, 11, 13, tzinfo=timezone.utc)
    )
    assert result["tables_verified"] == 9
    assert result["original_forecasts"] == 31
    assert backup.verify_bundle(dest) == result
    manifest = json.loads((dest / "manifest.json").read_text())
    assert set(manifest["tables"]) == set(backup.TABLE_PK)
    assert manifest["tables"]["forecast_predictions"]["rows"] == 31
    with gzip.open(dest / "source_blobs.jsonl.gz", "rb") as f:
        values = json.loads(next(f))
    assert backup.decode(values["content"]) == fake_cloud.blob
    assert not list(dest.glob("*password*"))


def test_original_model_must_match_sha(fake_cloud, tmp_path):
    fake_cloud.blob = b"tampered"
    with pytest.raises(ValueError, match="Original model"):
        backup.write_backup(fake_cloud, tmp_path / "backup",
                            now=datetime(2026, 11, 13, tzinfo=timezone.utc))


def test_original_forecasts_cannot_be_silently_truncated(fake_cloud, tmp_path):
    fake_cloud.original_count = 30
    with pytest.raises(ValueError, match="31 original"):
        backup.write_backup(fake_cloud, tmp_path / "backup",
                            now=datetime(2026, 11, 13, tzinfo=timezone.utc))


def test_modified_original_blob_detected_and_partial_folder_deleted(fake_cloud, tmp_path):
    fake_cloud.records["source_blobs"][0]["content"] = b"not original"
    dest = tmp_path / "backup"
    with pytest.raises(ValueError, match="SHA-256"):
        backup.write_backup(fake_cloud, dest,
                            now=datetime(2026, 11, 13, tzinfo=timezone.utc))
    assert not dest.exists()


def test_offline_tamper_detected(fake_cloud, tmp_path):
    dest = tmp_path / "backup"
    backup.write_backup(fake_cloud, dest,
                        now=datetime(2026, 11, 13, tzinfo=timezone.utc))
    f = dest / "forecast_predictions.jsonl.gz"
    with gzip.open(f, "rb") as stream:
        content = stream.read()
    # Physically recompress a corrupted row; outer CRC will be correct,
    # but the independently stored original JSONL SHA must still fail.
    with gzip.open(f, "wb") as stream:
        stream.write(content.replace(b"prediction-0", b"prediction-X", 1))
    with pytest.raises(ValueError, match="digest/row/byte mismatch"):
        backup.verify_bundle(dest)


def test_schema_tamper_detected(fake_cloud, tmp_path):
    dest = tmp_path / "backup"
    backup.write_backup(fake_cloud, dest,
                        now=datetime(2026, 11, 13, tzinfo=timezone.utc))
    (dest / "schema.json").write_text('{"not": "original schema"}')
    with pytest.raises(ValueError, match="Schema metadata digest mismatch"):
        backup.verify_bundle(dest)


def test_existing_backup_is_not_overwritten(fake_cloud, tmp_path):
    dest = tmp_path / "backup"
    backup.write_backup(fake_cloud, dest, now=datetime.now(timezone.utc))
    with pytest.raises(FileExistsError, match="already exists"):
        backup.write_backup(fake_cloud, dest, now=datetime.now(timezone.utc))


def test_private_retention_copy_is_verified_and_never_overwritten(fake_cloud, tmp_path):
    source, copy = tmp_path / "source", tmp_path / "copy"
    backup.write_backup(fake_cloud, source, now=datetime.now(timezone.utc))
    result = retention.retain(source, copy)
    assert result["status"] == "local_copy_verified"
    assert result["independent_durability"] == "not_verified"
    assert result["tables_verified"] == 9
    assert copy.stat().st_mode & 0o077 == 0
    for path in source.iterdir():
        assert (copy / path.name).read_bytes() == path.read_bytes()
        assert (copy / path.name).stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        retention.retain(source, copy)


def test_private_retention_refuses_bad_or_nested_source(fake_cloud, tmp_path):
    source = tmp_path / "source"
    backup.write_backup(fake_cloud, source, now=datetime.now(timezone.utc))
    with pytest.raises(ValueError, match="outside"):
        retention.retain(source, source / "nested")
    (source / "schema.json").write_text("tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        retention.retain(source, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_private_retention_rejects_symlinked_manifest(fake_cloud, tmp_path):
    source = tmp_path / "source"
    backup.write_backup(fake_cloud, source, now=datetime.now(timezone.utc))
    manifest = source / "manifest.json"
    manifest.rename(source / "original-manifest.json")
    manifest.symlink_to("original-manifest.json")
    with pytest.raises(ValueError, match="symlinked"):
        retention.retain(source, tmp_path / "copy")


def test_unexpected_new_table_refused_during_metadata_capture():
    # Actual schema inventory must be an exact match; future migrations
    # must explicitly add new app tables to the export allowlist.
    sql = open(backup.__file__, encoding="utf-8").read()
    assert "table_names != set(TABLE_PK)" in sql
    assert "set transaction isolation level repeatable read read only" in sql

def test_table_export_canonicalizes_timestamp_only(fake_cloud, tmp_path):
    before = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/Los_Angeles"), fold=0)
    after = before.replace(fold=1)
    fake_cloud.records["forecast_issuances"] = [
        {"run_id": "one", "issued": before, "accepted": after, "date": date(2026, 11, 1),
         "numeric": Decimal("0.0012000"), "metadata": {"local_clock": "2026-11-01T01:30:00-08:00"}}
    ]
    backup.table_export(fake_cloud, tmp_path, "forecast_issuances", budget={"bytes": 0})
    with gzip.open(tmp_path / "forecast_issuances.jsonl.gz", "rt") as stream:
        values = json.loads(next(stream))
    assert values["issued"] == {"$pg_timestamptz": "2026-11-01T08:30:00+00:00"}
    assert values["accepted"] == {"$pg_timestamptz": "2026-11-01T09:30:00+00:00"}
    assert values["date"] == {"$pg_date": "2026-11-01"}
    assert values["numeric"] == {"$pg_numeric": "0.0012000"}
    assert values["metadata"] == {"local_clock": "2026-11-01T01:30:00-08:00"}
