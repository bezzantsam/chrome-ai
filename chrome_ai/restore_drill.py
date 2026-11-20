"""Isolated, disposable PostgreSQL data-restore rehearsal for Chrome-AI backups.

Read an existing verified GitHub Actions backup artifact; rebuild its *data*
schema in a transient local Postgres database; import all nine tables; enforce
primary/foreign keys; and verify row-by-row SHA-256 against the original archive.
Never connect to Supabase. NOT a production database schema/roles/PITR restore.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re

from .private_cloud_backup import (
    ORIGINAL_RUN, MODEL_SHA, TABLE_PK, decode, encode, verify_bundle,
)
from .cloud_source_archive import canonical

SCHEMA = "chrome_ai_rehearsal"
DB_NAME = "chrome_ai_rehearsal"
ALLOWED_TYPES = {
    "text": "text",
    "integer": "integer",
    "bigint": "bigint",
    "double precision": "double precision",
    "boolean": "boolean",
    "date": "date",
    "bytea": "bytea",
    "jsonb": "jsonb",
    "timestamp with time zone": "timestamptz",
    "timestamp without time zone": "timestamp",
    "numeric": "numeric",
    "smallint": "smallint",
    "character varying": "text",
}
# The simple, reviewed PK/FK subset that may be reconstituted safely.
FOREIGN_KEY_RE = re.compile(
    r"^FOREIGN KEY \(([a-z_][a-z_0-9]*)\) "
    r"REFERENCES chrome_ai\.([a-z_][a-z_0-9]*)"
    r"\(([a-z_][a-z_0-9]*)\)$"
)
PRIMARY_KEY_RE = re.compile(r"^PRIMARY KEY \(([a-z_][a-z_0-9]*)\)$")


def validate_disposable_db(dsn: str) -> None:
    """It must be impossible to point a restore at the live Supabase project."""
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(dsn)
    if (params.get("host") not in {"127.0.0.1", "::1", "localhost"}
            or params.get("dbname") != DB_NAME
            or not dsn
            or "supabase" in dsn.lower()):
        raise ValueError("Refusing restore: requires localhost, disposable database")


def columns_from_schema(source_schema: dict) -> dict:
    groups = defaultdict(list)
    for record in source_schema.get("columns", []):
        if len(record) != 6:
            raise ValueError("Unexpected exported column metadata")
        table, name, data_type, udt_name, nullable, default = record
        if (table not in TABLE_PK or data_type not in ALLOWED_TYPES
                or not re.fullmatch(r"[a-z_][a-z_0-9]*", name)
                or nullable not in {"YES", "NO"}):
            raise ValueError("Unsupported column table, name, type or nullability")
        if any(col[0] == name for col in groups[table]):
            raise ValueError("Duplicate database column")
        groups[table].append((name, ALLOWED_TYPES[data_type], nullable == "NO"))
    if set(groups) != set(TABLE_PK):
        raise ValueError("Backup does not describe all nine app-data tables")
    if any(TABLE_PK[table] not in [v[0] for v in values]
           for table, values in groups.items()):
        raise ValueError("Backup table without expected primary key")
    return dict(groups)


def reviewed_keys(schema: dict) -> tuple[list[tuple], list[tuple]]:
    """Return reviewed primary and foreign-key constraints; reject drift."""
    pks, fks = [], []
    for record in schema.get("constraints", []):
        if len(record) != 3:
            raise ValueError("Unexpected exported constraint metadata")
        table, name, definition = record
        if table not in TABLE_PK:
            raise ValueError("Constraint from unknown table")
        if definition.startswith("PRIMARY KEY"):
            match = PRIMARY_KEY_RE.fullmatch(definition)
            if not match or match[1] != TABLE_PK[table]:
                raise ValueError("Unsupported/changed primary-key constraint")
            pks.append((table, match[1]))
        elif definition.startswith("FOREIGN KEY"):
            match = FOREIGN_KEY_RE.fullmatch(definition)
            if not match or match[2] not in TABLE_PK:
                raise ValueError("Unsupported/changed foreign-key constraint")
            fks.append((table, match[1], match[2], match[3]))
        # CHECK and UNIQUE are recorded in schema.json but are not recreated
        # by this data-only restore drill. We explicitly never claim DDL parity.
    if set(pks) != set(TABLE_PK.items()) or len(pks) != len(TABLE_PK):
        raise ValueError("Missing/changed primary keys in original schema")
    if not fks:
        raise ValueError("Original backup contains no FK evidence")
    return pks, fks


def _encode_restored_row(names, values, archived):
    """Render reread instants in the original row's offset for its exact digest."""
    result = {}
    for name, value in zip(names, values, strict=True):
        if isinstance(value, datetime):
            original = decode(archived[name])
            if not isinstance(original, datetime) or original.utcoffset() is None:
                raise ValueError("Invalid archived database timestamp")
            result[name] = encode(value, timestamp_zone=original.tzinfo)
        else:
            result[name] = encode(value)
    return result


def restore_and_verify(conn, folder: Path) -> dict:
    """Restore into a fresh local PostgreSQL schema; leave prod untouched."""
    from psycopg import sql
    from psycopg.types.json import Jsonb

    expected = verify_bundle(folder)
    original_schema = json.loads((folder / "schema.json").read_text())
    manifest = json.loads((folder / "manifest.json").read_text())
    columns = columns_from_schema(original_schema)
    pks, fks = reviewed_keys(original_schema)
    # Refuse replay into any populated or preexisting rehearsal schema.
    schema_exists = conn.execute(
        "select count(*) from pg_namespace where nspname=%s", (SCHEMA,)
    ).fetchone()[0]
    if schema_exists:
        raise ValueError("Rehearsal schema exists; refuse to overwrite")
    with conn.transaction():
        conn.execute(sql.SQL("create schema {}").format(sql.Identifier(SCHEMA)))
        for table, specs in columns.items():
            statements = [
                sql.SQL("{} {} {}").format(
                    sql.Identifier(name),
                    sql.SQL(kind),
                    sql.SQL("not null" if required else "null"),
                )
                for name, kind, required in specs
            ]
            conn.execute(sql.SQL("create table {} ({})").format(
                sql.Identifier(SCHEMA, table), sql.SQL(",").join(statements)
            ))
        for table, key in pks:
            conn.execute(sql.SQL("alter table {} add primary key ({})").format(
                sql.Identifier(SCHEMA, table), sql.Identifier(key)
            ))
        # FK validation happens after loading to avoid dependency-order assumptions.
        restored_rows = {}
        for table, spec in columns.items():
            names = [name for name, _, _ in spec]
            values_sql = sql.SQL(",").join(sql.Placeholder() for _ in names)
            insert = sql.SQL("insert into {} ({}) values ({})").format(
                sql.Identifier(SCHEMA, table),
                sql.SQL(",").join(map(sql.Identifier, names)),
                values_sql,
            )
            count = 0
            with gzip.open(folder / f"{table}.jsonl.gz", "rt", encoding="utf-8") as source:
                for line in source:
                    row = json.loads(line)
                    if set(row) != set(names):
                        raise ValueError(f"Column mismatch during restore: {table}")
                    values = []
                    for name, kind, _ in spec:
                        item = decode(row[name])
                        values.append(Jsonb(item) if kind == "jsonb" and item is not None else item)
                    conn.execute(insert, values)
                    count += 1
            if count != manifest["tables"][table]["rows"]:
                raise ValueError(f"Incomplete loaded table: {table}")
            restored_rows[table] = count
        for table, source_column, referenced, reference_column in fks:
            conn.execute(sql.SQL(
                "alter table {} add foreign key ({}) references {} ({})"
            ).format(
                sql.Identifier(SCHEMA, table),
                sql.Identifier(source_column),
                sql.Identifier(SCHEMA, referenced),
                sql.Identifier(reference_column),
            ))
        # Re-extract every row in PK order, using the same typed-json canon as
        # the production exporter. This independently verifies round trip.
        for table, spec in columns.items():
            names = [name for name, _, _ in spec]
            stmt = sql.SQL("select {} from {} order by {}").format(
                sql.SQL(",").join(map(sql.Identifier, names)),
                sql.Identifier(SCHEMA, table), sql.Identifier(TABLE_PK[table])
            )
            h = hashlib.sha256()
            actual_count = 0
            with (conn.cursor() as cursor,
                  gzip.open(folder / f"{table}.jsonl.gz", "rt", encoding="utf-8") as source):
                cursor.execute(stmt)
                for record, line in zip(cursor, source, strict=True):
                    data = _encode_restored_row(names, record, json.loads(line))
                    h.update(canonical(data) + b"\n")
                    actual_count += 1
            if (actual_count != restored_rows[table]
                    or h.hexdigest() != manifest["tables"][table]["sha256_uncompressed_jsonl"]):
                raise ValueError(f"RESTORE DIGEST MISMATCH in {table}")
        original_count = conn.execute(
            sql.SQL("select count(*) from {} where run_id=%s").format(
                sql.Identifier(SCHEMA, "forecast_predictions")
            ), (ORIGINAL_RUN,),
        ).fetchone()[0]
        if original_count != 31 or expected["original_forecasts"] != 31:
            raise ValueError("Original 31 predictions failed restore")
        source_captures = conn.execute(
            sql.SQL("select count(*) from {}").format(
                sql.Identifier(SCHEMA, "source_captures")
            )
        ).fetchone()[0]
        if source_captures != expected["source_capture_rows"]:
            raise ValueError("Source snapshot records failed restore")

    return {
        "status": "disposable_postgres_app_data_restored_and_sha_verified",
        "restored_tables": len(restored_rows),
        "restored_rows_total": sum(restored_rows.values()),
        "restored_forecasts_original": original_count,
        "restored_source_captures": source_captures,
        "validated_primary_keys": len(pks),
        "validated_foreign_keys": len(fks),
        "backup_data_only": True,
        "production_modified": False,
        "independent_postgres_schema_and_roles_rebuilt": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    dsn = os.environ.get("RESTORE_DRILL_DATABASE_URL", "")
    validate_disposable_db(dsn)
    import psycopg
    with psycopg.connect(dsn, connect_timeout=10,
                         application_name="chrome_ai_disposable_pg_restore") as conn:
        report = restore_and_verify(conn, args.backup_dir)
    print(json.dumps(report, sort_keys=True))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as output:
            output.write("## Chrome-AI: successful isolated data-restore rehearsal\n")
            output.write(
                f"Reconstituted **{report['restored_tables']}** application tables, "
                f"**{report['restored_forecasts_original']}** immutable original "
                f"predictions and **{report['restored_source_captures']}** "
                "source-capture events. Every restored table's row-wise SHA-256 "
                "matched the private GitHub backup. No connection to production.\n\n"
            )
            output.write(
                "Only a **data-only restore drill**; full PostgreSQL DDL, roles, "
                "triggers, storage, PITR and a cross-provider retention policy "
                "still require an independent disaster-recovery plan.\n"
            )


if __name__ == "__main__":
    main()
