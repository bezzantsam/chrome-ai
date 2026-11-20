"""Read-only verified export of Chrome-AI app tables into PRIVATE GitHub artifacts.

This is a portable, integrity-checked *application-data* backup, not PostgreSQL
PITR, an automated restore, a public download, or immutable offsite storage.
It uses only Chrome-AI's existing limited DB writer credential for SELECTs.
"""
from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil

from .cloud_automation import ENV_NAME, MODEL_SHA, validate_writer_connection, read_frozen_model
from .cloud_source_archive import verify_connection, canonical

PROJECT_REF = "pjwwdqlchncvhssbndwz"
ORIGINAL_RUN = "20261111T083414941082Z-7450d011-fecdac1d"
BACKUP_FORMAT = "chrome-ai-appdata-backup-v1"
MAX_UNCOMPRESSED_BYTES = 750_000_000

# Explicit allowlist — new tables cannot silently be left out of a backup.
TABLE_PK = {
    "project_identity": "project_ref",
    "model_versions": "model_sha256",
    "private_artifacts": "sha256",
    "source_blobs": "sha256",
    "source_captures": "capture_id",
    "forecast_issuances": "run_id",
    "forecast_predictions": "prediction_id",
    "wdfw_2027_daily_candidates": "candidate_id",
    "provisional_2027_evaluation_snapshots": "snapshot_id",
}


def encode(value, *, timestamp_zone=None):
    """Round-trip type tags for original bytes and database scalar types."""
    if isinstance(value, (memoryview, bytes, bytearray)):
        return {"$pg_bytea_base64": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Naive database timestamp refused")
        if timestamp_zone is not None:
            value = value.astimezone(timestamp_zone)
        return {"$pg_timestamptz": value.isoformat()}
    if isinstance(value, date):
        return {"$pg_date": value.isoformat()}
    if isinstance(value, Decimal):
        return {"$pg_numeric": str(value)}
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, float):
        if not (-float("inf") < value < float("inf")):
            raise ValueError("Non-finite database number")
        return value
    if isinstance(value, list):
        return [encode(x, timestamp_zone=timestamp_zone) for x in value]
    if isinstance(value, dict):
        return {str(k): encode(v, timestamp_zone=timestamp_zone) for k, v in value.items()}
    raise TypeError(f"Unsupported database value type {type(value).__name__}")


def decode(value):
    if isinstance(value, list):
        return [decode(x) for x in value]
    if isinstance(value, dict):
        if len(value) == 1 and "$pg_bytea_base64" in value:
            return base64.b64decode(value["$pg_bytea_base64"], validate=True)
        if len(value) == 1 and "$pg_timestamptz" in value:
            return datetime.fromisoformat(value["$pg_timestamptz"])
        if len(value) == 1 and "$pg_date" in value:
            return date.fromisoformat(value["$pg_date"])
        if len(value) == 1 and "$pg_numeric" in value:
            return Decimal(value["$pg_numeric"])
        return {k: decode(v) for k, v in value.items()}
    return value


def schema_metadata(conn):
    """Capture DDL-oriented metadata as evidence (not an executable migration)."""
    table_names = {
        row[0] for row in conn.execute(
            "select table_name from information_schema.tables "
            "where table_schema='chrome_ai' and table_type='BASE TABLE'"
        ).fetchall()
    }
    if table_names != set(TABLE_PK):
        raise ValueError(
            f"Schema drift: expected {sorted(TABLE_PK)}; got {sorted(table_names)}"
        )
    columns = conn.execute(
        """
        select table_name,column_name,data_type,udt_name,is_nullable,column_default
          from information_schema.columns
         where table_schema='chrome_ai'
         order by table_name,ordinal_position
        """
    ).fetchall()
    if not columns:
        raise ValueError("Missing Chrome-AI column metadata")
    policies = conn.execute(
        """
        select tablename,policyname,cmd,roles,qual,with_check
          from pg_catalog.pg_policies
         where schemaname='chrome_ai'
         order by tablename,policyname
        """
    ).fetchall()
    rls = conn.execute(
        """
        select c.relname,c.relrowsecurity,c.relforcerowsecurity
          from pg_catalog.pg_class c
          join pg_catalog.pg_namespace n on c.relnamespace=n.oid
         where n.nspname='chrome_ai' and c.relkind='r'
         order by c.relname
        """
    ).fetchall()
    if {x[0] for x in rls} != set(TABLE_PK) or any(not a or not b for _, a, b in rls):
        raise ValueError("An app table is missing forced RLS")
    constraints = conn.execute(
        """
        select c.relname,con.conname,pg_catalog.pg_get_constraintdef(con.oid)
          from pg_catalog.pg_constraint con
          join pg_catalog.pg_class c on con.conrelid=c.oid
          join pg_catalog.pg_namespace n on c.relnamespace=n.oid
         where n.nspname='chrome_ai' order by c.relname,con.conname
        """
    ).fetchall()
    return {
        "columns": [list(x) for x in columns],
        "policies": [list(x) for x in policies],
        "forced_rls": [list(x) for x in rls],
        "constraints": [list(x) for x in constraints],
    }


def table_export(conn, folder: Path, table: str, *, budget: dict) -> dict:
    """Server-side cursor streams row data without keeping all bytes in RAM."""
    if table not in TABLE_PK:
        raise ValueError("Unrecognized Chrome-AI table")
    table_name = f"chrome_ai.{table}"
    output = folder / f"{table}.jsonl.gz"
    checksum = hashlib.sha256()
    total_rows = 0
    uncompressed = 0
    with gzip.GzipFile(filename=str(output), mode="wb", compresslevel=6, mtime=0) as gz:
        with conn.cursor(name=f"backup_{table}") as cursor:
            cursor.itersize = 20
            cursor.execute(f"select * from {table_name} order by {TABLE_PK[table]}")
            cols = [c.name for c in cursor.description]
            if not cols or TABLE_PK[table] not in cols:
                raise ValueError(f"Missing primary key in {table}")
            for values in cursor:
                row = {
                    name: encode(val, timestamp_zone=timezone.utc)
                    for name, val in zip(cols, values)
                }
                if table in {"source_blobs", "private_artifacts"}:
                    blob = decode(row["content"])
                    if not isinstance(blob, bytes) or hashlib.sha256(blob).hexdigest() != row["sha256"]:
                        raise ValueError(f"Original SHA-256 bytes not verified: {table}")
                    if table == "source_blobs" and len(blob) > 5_000_000:
                        raise ValueError("Oversized official source blob")
                line = canonical(row) + b"\n"
                uncompressed += len(line)
                budget["bytes"] += len(line)
                if budget["bytes"] > MAX_UNCOMPRESSED_BYTES:
                    raise ValueError("Backup exceeds configured export size; no partial artifact")
                gz.write(line)
                checksum.update(line)
                total_rows += 1
    return {
        "table": table,
        "file": output.name,
        "rows": total_rows,
        "sha256_uncompressed_jsonl": checksum.hexdigest(),
        "uncompressed_bytes": uncompressed,
        "compressed_bytes": output.stat().st_size,
    }


def verify_bundle(folder: Path) -> dict:
    """Verify every original data object and every uncompressed table digest."""
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if (manifest.get("format") != BACKUP_FORMAT
            or manifest.get("source_project_ref") != PROJECT_REF
            or set(manifest.get("tables", {})) != set(TABLE_PK)):
        raise ValueError("Backup manifest format, project or table coverage mismatch")
    schema_file = folder / "schema.json"
    if (schema_file.is_symlink() or not schema_file.is_file()
            or hashlib.sha256(schema_file.read_bytes()).hexdigest()
            != manifest.get("schema_sha256")):
        raise ValueError("Schema metadata digest mismatch")
    total_bytes = 0
    for table, meta in manifest["tables"].items():
        if meta["file"] != f"{table}.jsonl.gz":
            raise ValueError("Backup file name mismatch")
        file = folder / meta["file"]
        if file.is_symlink() or not file.is_file():
            raise ValueError("Backup data file is missing or a symlink")
        h = hashlib.sha256()
        row_count = 0
        content_size = 0
        with gzip.open(file, "rb") as gz:
            for line in gz:
                content_size += len(line)
                total_bytes += len(line)
                if total_bytes > MAX_UNCOMPRESSED_BYTES:
                    raise ValueError("Backup verification size limit exceeded")
                if not line.endswith(b"\n"):
                    raise ValueError("Truncated JSONL record")
                encoded = json.loads(line)
                if not isinstance(encoded, dict) or TABLE_PK[table] not in encoded:
                    raise ValueError("Backup row has no primary key")
                if table in {"source_blobs", "private_artifacts"}:
                    blob = decode(encoded["content"])
                    if hashlib.sha256(blob).hexdigest() != encoded["sha256"]:
                        raise ValueError(f"Archived source SHA mismatch in {table}")
                h.update(line)
                row_count += 1
        if (meta["rows"] != row_count or meta["uncompressed_bytes"] != content_size
                or meta["sha256_uncompressed_jsonl"] != h.hexdigest()):
            raise ValueError(f"Backup digest/row/byte mismatch in {table}")
    if manifest["tables"]["forecast_predictions"]["rows"] < 31:
        raise ValueError("Original forecast ledger is incomplete")
    if manifest["original_forecast_rows"] != 31:
        raise ValueError("Expected exactly 31 original predictions")
    if manifest["model_sha256"] != MODEL_SHA:
        raise ValueError("Unexpected trained model")
    return {
        "tables_verified": len(manifest["tables"]),
        "backup_bytes_uncompressed": total_bytes,
        "original_forecasts": manifest["original_forecast_rows"],
        "source_capture_rows": manifest["tables"]["source_captures"]["rows"],
    }


def write_backup(conn, output: Path, *, now: datetime) -> dict:
    """Create atomically; refuse replacing a preexisting backup folder."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Backup time must be offset-aware")
    if output.exists():
        raise FileExistsError("Backup output already exists, refuse overwrite")
    verify_connection(conn)
    original_blob = read_frozen_model(conn)
    if not original_blob or hashlib.sha256(original_blob).hexdigest() != MODEL_SHA:
        raise ValueError("Original model was modified")
    original_rows = conn.execute(
        "select count(*) from chrome_ai.forecast_predictions where run_id=%s",
        (ORIGINAL_RUN,),
    ).fetchone()[0]
    if original_rows != 31:
        raise ValueError("31 original November 2026 forecasts missing")
    schema = schema_metadata(conn)
    output.mkdir(parents=True)
    try:
        (output / "schema.json").write_text(
            json.dumps(schema, sort_keys=True, indent=2, default=str) + "\n"
        )
        budget = {"bytes": 0}
        tables = {
            table: table_export(conn, output, table, budget=budget)
            for table in TABLE_PK
        }
        manifest = {
            "format": BACKUP_FORMAT,
            "source_project_ref": PROJECT_REF,
            "created_at_utc": now.astimezone(timezone.utc).isoformat(),
            "model_sha256": MODEL_SHA,
            "original_forecast_rows": original_rows,
            "tables": tables,
            "schema_sha256": hashlib.sha256((output / "schema.json").read_bytes()).hexdigest(),
            "scope": "private_application_data_not_full_postgres_or_PITR",
            "protected": "GitHub private Actions artifact; retain offline independent copy",
        }
        (output / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        )
        result = verify_bundle(output)
        if hashlib.sha256((output / "schema.json").read_bytes()).hexdigest() != manifest["schema_sha256"]:
            raise ValueError("Schema metadata digest mismatch")
        return result
    except BaseException:
        shutil.rmtree(output, ignore_errors=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-dir", type=Path,
                        help="Verify previously downloaded backup; no DB access")
    parser.add_argument("--output", type=Path,
                        default=Path("artifacts/private_cloud_backup"))
    args = parser.parse_args(argv)
    if args.verify_dir:
        print(json.dumps({"status": "verified_offline", **verify_bundle(args.verify_dir)},
                         sort_keys=True))
        return
    uri = os.environ.get(ENV_NAME, "")
    validate_writer_connection(uri)
    import psycopg
    with psycopg.connect(uri, connect_timeout=15,
                         application_name="chrome_ai_verified_private_backup") as conn:
        with conn.transaction():
            conn.execute("set transaction isolation level repeatable read read only")
            result = write_backup(conn, args.output, now=datetime.now(timezone.utc))
    # Never emit raw source rows, private artifacts, forecast values or passwords.
    print(json.dumps({"status": "independent_private_copy_verified", **result},
                     sort_keys=True))


if __name__ == "__main__":
    main()
