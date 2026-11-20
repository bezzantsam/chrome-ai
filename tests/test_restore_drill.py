"""Safety and schema-drift unit tests for disposable Postgres data restore."""
from datetime import date, datetime, timezone
from decimal import Decimal
import pytest

from chrome_ai import restore_drill as r


def test_refuses_supabase_or_remote_database():
    for uri in (
        "host=aws-0-us-west-1.pooler.supabase.com dbname=postgres",
        "postgresql://postgres:pass@db.example.com:5432/chrome_ai_rehearsal",
        "postgresql://postgres:pass@127.0.0.1:5432/postgres",
        "postgresql://postgres:pass@127.0.0.1:5432/chrome_ai",
        "",
    ):
        with pytest.raises(ValueError, match="Refusing restore"):
            r.validate_disposable_db(uri)


def test_accepts_explicit_loopback_disposable_db_only():
    r.validate_disposable_db(
        "postgresql://restore:local@127.0.0.1:5432/chrome_ai_rehearsal"
    )


def sample_schema():
    names = {
        name: [
            name, key, "text", "text", "NO", None,
        ]
        for name, key in r.TABLE_PK.items()
    }
    cols = list(names.values())
    cols += [
        ["source_blobs", "content", "bytea", "bytea", "NO", None],
        ["source_captures", "accepted_at_utc",
         "timestamp with time zone", "timestamptz", "NO", "clock_timestamp()"],
        ["source_captures", "metadata", "jsonb", "jsonb", "NO", "'{}'::jsonb"],
    ]
    constraints = [
        [name, f"{name}_pkey", f"PRIMARY KEY ({key})"]
        for name, key in r.TABLE_PK.items()
    ]
    constraints.append([
        "source_captures", "source_captures_sha256_fkey",
        "FOREIGN KEY (sha256) REFERENCES chrome_ai.source_blobs(sha256)"
    ])
    cols.append(["source_captures", "sha256", "text", "text", "NO", None])
    return {"columns": cols, "constraints": constraints}


def test_only_nine_expected_table_types_and_primary_keys_allowed():
    schema = sample_schema()
    columns = r.columns_from_schema(schema)
    assert set(columns) == set(r.TABLE_PK)
    pks, fks = r.reviewed_keys(schema)
    assert len(pks) == 9
    assert fks == [("source_captures", "sha256", "source_blobs", "sha256")]
    schema["columns"][0][2] = "USER-DEFINED"
    with pytest.raises(ValueError, match="Unsupported"):
        r.columns_from_schema(schema)


def test_unknown_table_and_renamed_primary_key_fail_closed():
    schema = sample_schema()
    schema["columns"][0][0] = "surprise_added_table"
    with pytest.raises(ValueError, match="Unsupported"):
        r.columns_from_schema(schema)
    schema = sample_schema()
    schema["constraints"][0][2] = "PRIMARY KEY (unexpected)"
    with pytest.raises(ValueError, match="primary-key"):
        r.reviewed_keys(schema)


def test_sql_injection_in_fake_foreign_key_is_rejected():
    schema = sample_schema()
    schema["constraints"][-1][-1] += "; DROP SCHEMA public CASCADE;"
    with pytest.raises(ValueError, match="foreign-key"):
        r.reviewed_keys(schema)


def test_unrecognized_missing_or_duplicated_constraints_refused():
    schema = sample_schema()
    schema["constraints"].pop(0)
    with pytest.raises(ValueError, match="Missing/changed"):
        r.reviewed_keys(schema)
    schema = sample_schema()
    schema["constraints"].append(schema["constraints"][0])
    with pytest.raises(ValueError, match="Missing/changed"):
        r.reviewed_keys(schema)


def test_unsupported_column_name_rejected():
    schema = sample_schema()
    schema["columns"][0][1] = "run_id; drop table x"
    with pytest.raises(ValueError, match="Unsupported"):
        r.columns_from_schema(schema)

@pytest.mark.parametrize("archived_time", ["2026-11-01T01:30:00-07:00", "2026-11-01T01:30:00-08:00",
                                           "2026-11-01T08:30:00+00:00", "2026-11-01T14:15:00+05:45"])
def test_restore_hashes_actual_timestamp_using_archived_offset(archived_time):
    archived = {"instant": {"$pg_timestamptz": archived_time}, "numeric": {"$pg_numeric": "10.000"},
                "day": {"$pg_date": "2026-11-01"}, "json": {"text": archived_time}}
    actual = datetime.fromisoformat(archived_time).astimezone(timezone.utc)
    names = list(archived)
    values = (actual, Decimal("10.000"), date(2026, 11, 1), {"text": archived_time})
    assert r._encode_restored_row(names, values, archived) == archived
    wrong_instant = actual.replace(minute=actual.minute+1)
    assert r._encode_restored_row(names, (wrong_instant, *values[1:]), archived) != archived
    assert r._encode_restored_row(names, (*values[:1], Decimal("10.001"), *values[2:]), archived) != archived
