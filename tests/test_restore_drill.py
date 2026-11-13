"""Safety and schema-drift unit tests for disposable Postgres data restore."""
from datetime import datetime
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
