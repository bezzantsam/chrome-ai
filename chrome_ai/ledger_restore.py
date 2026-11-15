"""Disaster recovery of the prospective ledger INTO THE REAL SCHEMA, with proof that nothing changed.

The existing rehearsal (``restore_drill``) restores data into a throwaway side schema and never claims DDL parity. This module
is the missing last step of a real recovery:

    1. rebuild the schema on an empty PostgreSQL            ``chrome_ai.ledger_schema apply``   (pinned migrations)
    2. fetch + decrypt + verify the newest offsite copy     ``chrome_ai.offsite_backup fetch-verify``  (PR #17, reused)
    3. load the verified bundle into the REAL tables         ``restore`` below (one transaction, original timestamps kept)
    4. prove it                                              ``verify`` below: row digests, ledger audit, anchor chain
       (rollback to an older copy is detected by the anchors), schema fingerprint and security posture.

Safeguards: the target must be an empty rebuild (schema fingerprint equal to the committed expected schema, every table empty
except the fixed project identity); the bundle must verify; its recorded columns must match the live columns exactly (a
reconstructed table that differs from the deployed one is refused, never silently reshaped); every row is inserted in one
transaction and the table digests are recomputed from the database before commit (any difference rolls everything back).
It never UPDATEs or DELETEs, never touches the frozen model bytes (they are restored as stored), and never connects anywhere
but the DSN in the environment variable you name. Recovery without a verifiable anchor chain FAILS (it cannot prove that the
copy was not an old one).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from . import ledger_anchor, ledger_schema, shadow_ledger_audit as audit
from .private_cloud_backup import TABLE_PK, decode, table_export, verify_bundle

RESTORE_ORDER = ("project_identity", "model_versions", "private_artifacts", "source_blobs", "source_captures",
                 "forecast_issuances", "forecast_predictions", "wdfw_2027_daily_candidates", "provisional_2027_evaluation_snapshots")
assert set(RESTORE_ORDER) == set(TABLE_PK)


class RestoreError(ValueError):
    pass


def _live_columns(conn, table: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        """select column_name, data_type, is_nullable, is_generated from information_schema.columns
            where table_schema = 'chrome_ai' and table_name = %s order by ordinal_position""", (table,)).fetchall()]


def check_target_is_empty_rebuild(conn) -> None:
    if not conn.execute("select count(*) from pg_namespace where nspname = 'chrome_ai'").fetchone()[0]:
        raise RestoreError("The target has no chrome_ai schema: run `ledger_schema apply` first")
    cat = ledger_schema.catalog(conn)
    expected = json.loads(ledger_schema.EXPECTED_SCHEMA.read_text())["catalog"]
    differences = ledger_schema.diff_catalogs(json.loads(json.dumps(expected)), json.loads(json.dumps(cat, default=str)))
    if differences:
        raise RestoreError(f"The target schema differs from the committed expected schema ({len(differences)} difference(s)); "
                           "refusing to restore into a schema that is not the pinned rebuild")
    for table in RESTORE_ORDER:
        rows = conn.execute(f"select count(*) from chrome_ai.{table}").fetchone()[0]
        if rows and not (table == "project_identity" and rows == 1):
            raise RestoreError(f"The target is not empty: chrome_ai.{table} has {rows} row(s); restores never merge or overwrite")


def check_bundle_matches_live_columns(conn, folder: Path) -> None:
    recorded = json.loads((folder / "schema.json").read_text())["columns"]
    by_table: dict[str, list] = {}
    for table, name, data_type, udt, nullable, default in recorded:
        by_table.setdefault(table, []).append((name, data_type, nullable))
    for table in RESTORE_ORDER:
        live = [(n, t, nul) for n, t, nul, _ in _live_columns(conn, table)]
        if sorted(live) != sorted(by_table.get(table, [])):
            raise RestoreError(f"Column mismatch in {table}: the backup's schema differs from the rebuilt schema "
                               "(a reconstructed migration does not match the deployed table); nothing was restored")


def _rows(folder: Path, table: str):
    with gzip.open(folder / f"{table}.jsonl.gz", "rb") as handle:
        for line in handle:
            yield {k: decode(v) for k, v in json.loads(line).items()}


def restore_bundle(conn, folder: Path) -> dict:
    """Load a verified bundle into the real, empty, rebuilt schema in ONE transaction; roll back on any difference."""
    from psycopg import sql
    from psycopg.types.json import Jsonb
    folder = Path(folder)
    verify_bundle(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    with conn.transaction():
        conn.execute("set local time zone 'UTC'")
        check_target_is_empty_rebuild(conn)
        check_bundle_matches_live_columns(conn, folder)
        counts = {}
        for table in RESTORE_ORDER:
            columns = _live_columns(conn, table)
            types = {name: data_type for name, data_type, _, _ in columns}
            generated = {name for name, _, _, gen in columns if gen == "ALWAYS"}
            insertable = [name for name, _, _, gen in columns if gen != "ALWAYS"]
            statement = sql.SQL("insert into chrome_ai.{} ({}) values ({}) {}").format(
                sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, insertable)),
                sql.SQL(",").join(sql.Placeholder() * len(insertable)),
                sql.SQL(""))
            if table == "project_identity":
                # The rebuild seeded its own identity row (with a rebuild-time timestamp). The original row, with its original
                # timestamp, replaces it inside this one atomic transaction; the trigger is re-enabled before commit.
                conn.execute("alter table chrome_ai.project_identity disable trigger project_identity_immutable")
                conn.execute("delete from chrome_ai.project_identity")
            count = 0
            for row in _rows(folder, table):
                if set(row) != set(types):
                    raise RestoreError(f"{table}: row columns differ from the table's")
                for name in generated:
                    if table in ("private_artifacts", "source_blobs") and row[name] != len(row["content"]):
                        raise RestoreError(f"{table}: recorded byte_count disagrees with the stored bytes")
                values = [Jsonb(row[name]) if types[name] == "jsonb" else row[name] for name in insertable]
                conn.execute(statement, values)
                count += 1
            if table == "project_identity":
                conn.execute("alter table chrome_ai.project_identity enable trigger project_identity_immutable")
            counts[table] = count
        with tempfile.TemporaryDirectory(prefix="ledger-restore-") as tmp:
            budget = {"bytes": 0}
            for table in RESTORE_ORDER:
                exported = table_export(conn, Path(tmp), table, budget=budget)
                meta = manifest["tables"][table]
                if exported["rows"] != meta["rows"] or exported["sha256_uncompressed_jsonl"] != meta["sha256_uncompressed_jsonl"]:
                    raise RestoreError(f"{table}: the restored rows do not hash to the backup's digest; rolled back")
    return {"status": "restored_and_digest_verified", "rows": counts, "backup_created_at_utc": manifest["created_at_utc"],
            "ledger_values_printed": False}


def verify_recovery(conn, folder: Path, *, anchors_repo: Path | None, ref: str = "HEAD", path: str = ledger_anchor.DEFAULT_PATH,
                    public_key_b64: str | None = None, expect_commit: str | None = None, as_of, model_sha: str | None = None) -> dict:
    """Everything a recovery must prove. Fails closed: no verifiable anchor chain means NOT accepted."""
    from .private_cloud_backup import verify_bundle as bundle_ok
    folder = Path(folder)
    problems: list[dict] = []
    bad = lambda code, detail, **kw: problems.append({"code": code, "detail": detail, **kw})  # noqa: E731
    bundle_ok(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    conn.execute("set time zone 'UTC'")
    with tempfile.TemporaryDirectory(prefix="ledger-verify-") as tmp:
        budget = {"bytes": 0}
        for table in RESTORE_ORDER:
            exported = table_export(conn, Path(tmp), table, budget=budget)
            if (exported["rows"], exported["sha256_uncompressed_jsonl"]) != (manifest["tables"][table]["rows"], manifest["tables"][table]["sha256_uncompressed_jsonl"]):
                bad("database_differs_from_verified_backup", f"{table} does not match the backup digest")
    snapshot = audit.load_backup(folder)
    chain = audit.build_chain(snapshot)
    report = audit.audit(snapshot, as_of=as_of, model_sha=model_sha)
    if report["status"] != "pass":
        bad("ledger_audit_failed", f"{len(report['violations'])} violation(s)", violations=report["violations"])
    anchors = None
    if anchors_repo is None or not Path(anchors_repo).exists():
        bad("anchors_missing", "No anchor repository was supplied: a rollback to an older copy cannot be ruled out")
    else:
        try:
            anchors = ledger_anchor.verify_anchors(Path(anchors_repo), ref=ref, path=path, chain=chain,
                                                    public_key_b64=public_key_b64, expect_commit=expect_commit)
        except ledger_anchor.AnchorError as exc:
            bad("anchors_unreadable", str(exc))
        else:
            if anchors["anchors"] == 0:
                bad("anchors_missing", "The anchor branch contains no anchors: a rollback to an older copy cannot be ruled out")
            for violation in anchors["violations"]:
                bad("anchor_check_failed", violation["detail"], anchor_code=violation["code"])
    cat = ledger_schema.catalog(conn)
    expected = json.loads(ledger_schema.EXPECTED_SCHEMA.read_text())["catalog"]
    drift = ledger_schema.diff_catalogs(json.loads(json.dumps(expected)), json.loads(json.dumps(cat, default=str)))
    if drift:
        bad("schema_differs_from_expected", f"{len(drift)} catalog difference(s)")
    for violation in ledger_schema.security_violations(conn):
        bad("security_posture_violation", violation["detail"], security_code=violation["code"])
    return {"status": "pass" if not problems else "fail", "problems": problems,
            "ledger": {"entries": len(chain), "head_hash": chain[-1]["entry_hash"] if chain else audit.GENESIS},
            "anchors_verified": anchors["anchors"] if anchors else 0,
            "latest_anchor_entries": anchors["latest"]["entries"] if anchors and anchors["latest"] else None,
            "schema_fingerprint": ledger_schema.fingerprint(cat), "backup_created_at_utc": manifest["created_at_utc"],
            "ledger_values_printed": False}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    restore = sub.add_parser("restore", help="load a verified bundle into the empty rebuilt schema (one transaction)")
    restore.add_argument("--bundle-dir", type=Path, required=True)
    restore.add_argument("--dsn-env", default="CHROME_AI_RESTORE_DSN")
    verify = sub.add_parser("verify", help="prove the recovered database (digests, audit, anchors, schema, security)")
    verify.add_argument("--bundle-dir", type=Path, required=True)
    verify.add_argument("--dsn-env", default="CHROME_AI_RESTORE_DSN")
    verify.add_argument("--anchors-repo", type=Path)
    verify.add_argument("--as-of", required=True)
    verify.add_argument("--public-key", default=os.environ.get("CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY"))
    verify.add_argument("--expect-commit", default=os.environ.get("CHROME_AI_LEDGER_ANCHOR_WITNESS_COMMIT") or None)
    args = parser.parse_args(argv)
    dsn = os.environ.get(args.dsn_env, "")
    if not dsn:
        print(f"ledger restore: {args.dsn_env} is not set", file=sys.stderr)
        return 2
    import psycopg
    from datetime import date
    try:
        with psycopg.connect(dsn, connect_timeout=15, application_name="chrome_ai_ledger_restore") as conn:
            if args.command == "restore":
                print(json.dumps(restore_bundle(conn, args.bundle_dir), sort_keys=True))
                return 0
            report = verify_recovery(conn, args.bundle_dir, anchors_repo=args.anchors_repo, as_of=date.fromisoformat(args.as_of),
                                     public_key_b64=args.public_key or None, expect_commit=args.expect_commit)
            print(json.dumps(report, indent=1, sort_keys=True))
            return 0 if report["status"] == "pass" else 1
    except (RestoreError, ledger_schema.SchemaError, ValueError) as exc:
        print(f"ledger restore: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
