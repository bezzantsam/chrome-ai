"""Rebuild the private prospective ledger schema from version control, fingerprint it, and check its security posture.

* ``apply``   runs the pinned migrations in ``infra/sql/migrations`` (the deployed-schema reference file first, unchanged) into
              an EMPTY, LOCAL, disposable database. It refuses anything that looks like the live Supabase project.
* ``fingerprint`` reads the PostgreSQL catalog (read-only: tables, columns, constraints, indexes, triggers, functions, RLS,
              policies, grants, role attributes) and prints a canonical JSON document and its SHA-256. Run it with a read-only
              credential against the live project and diff it with ``infra/sql/expected_schema.json`` to find drift.
* ``verify-security`` evaluates the append-only guarantees from that catalog (no browser grants, no UPDATE/DELETE/TRUNCATE/TRIGGER
              for the application role, no server-assigned column insertable by it, RLS forced, rejection triggers present, no
              SECURITY DEFINER function, no role escalation) and lists violations.

Nothing here connects anywhere by itself: the DSN comes from a named environment variable. Nothing writes outside the database
named by that variable, and ``apply`` is the only command that writes at all.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_DIR = ROOT / "infra" / "sql" / "migrations"
MANIFEST = MIGRATION_DIR / "manifest.json"
EXPECTED_SCHEMA = ROOT / "infra" / "sql" / "expected_schema.json"
SCHEMA = "chrome_ai"
WRITER = "chrome_ai_forecast_writer"
BROWSER_ROLES = ("anon", "authenticated")
TABLES = ("project_identity", "model_versions", "private_artifacts", "source_blobs", "source_captures", "forecast_issuances",
          "forecast_predictions", "wdfw_2027_daily_candidates", "provisional_2027_evaluation_snapshots")
WRITER_INSERT_TABLES = ("private_artifacts", "source_blobs", "source_captures", "forecast_issuances", "forecast_predictions",
                        "wdfw_2027_daily_candidates", "provisional_2027_evaluation_snapshots")
SERVER_ASSIGNED = {   # columns whose value must come from the database, never from the application credential
    "private_artifacts": ("byte_count", "stored_at_utc"),
    "source_blobs": ("byte_count", "stored_at_utc"),
    "source_captures": ("accepted_at_utc", "data_status"),
    "forecast_issuances": ("accepted_at_utc", "shadow_only", "no_actual_outcomes_used", "source_kind"),
    "forecast_predictions": ("accepted_at_utc",),
    "wdfw_2027_daily_candidates": ("accepted_at_utc", "scoring_approved"),
    "provisional_2027_evaluation_snapshots": ("accepted_at_utc",),
}
LOCAL_DB_NAME = re.compile(r"^chrome_ai_(rebuild|dr|schema)[a-z0-9_]*$")
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


class SchemaError(ValueError):
    pass


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode()


# ------------------------------------------------------------------------------------------------- migrations ----

def migration_files() -> list[Path]:
    """Ordered files, hash-checked against the manifest (a changed migration needs a deliberate manifest update)."""
    manifest = json.loads(MANIFEST.read_text())
    files = []
    for entry in manifest["files"]:
        path = (MIGRATION_DIR / entry["path"]).resolve()
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise SchemaError(f"{entry['path']} does not match its pinned hash in manifest.json")
        files.append(path)
    return files


def write_manifest() -> dict:
    ordered = ["0000_prerequisites.sql", "../chrome_ai_private_ledger_reference.sql", "0002_source_archive.sql",
               "0003_prospective_2027.sql", "0004_truncate_guard.sql", "0005_writer_privileges.sql"]
    manifest = {"_comment": ("Ordered, hash-pinned schema build for an EMPTY PostgreSQL. The second file is the unchanged declarative reference "
                             "of the deployed schema; it is applied, never copied. Regenerate with `python -m chrome_ai.ledger_schema pin`."),
                "files": [{"path": p, "sha256": hashlib.sha256((MIGRATION_DIR / p).read_bytes()).hexdigest()} for p in ordered]}
    return manifest


def validate_disposable_dsn(dsn: str) -> None:
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(dsn)
    if (params.get("host") not in {"127.0.0.1", "::1", "localhost"} and not str(params.get("host", "")).startswith("/")) \
            or not LOCAL_DB_NAME.fullmatch(params.get("dbname", "")) or "supabase" in dsn.lower():
        raise SchemaError("Refusing to build: needs a local socket or loopback host and a database named chrome_ai_rebuild*/chrome_ai_dr*/chrome_ai_schema*")


def apply_migrations(conn) -> list[str]:
    """Apply every migration to an empty database. Refuses a database that already has the chrome_ai schema."""
    if conn.execute("select count(*) from pg_namespace where nspname = %s", (SCHEMA,)).fetchone()[0]:
        raise SchemaError("The chrome_ai schema already exists; refusing to build over it")
    applied = []
    files = migration_files()
    with conn.transaction():
        for path in files:
            conn.execute(path.read_text())
            applied.append(path.name)
    return applied


# --------------------------------------------------------------------------------------------------- catalog ----

def catalog(conn) -> dict:
    """Everything that defines the ledger's behaviour and security, read from the catalog only."""
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
    tables = q("""select c.relname, c.relrowsecurity, c.relforcerowsecurity, pg_get_userbyid(c.relowner)
                    from pg_class c join pg_namespace n on n.oid = c.relnamespace
                   where n.nspname = %s and c.relkind in ('r','p') order by 1""", SCHEMA)
    columns = q("""select table_name, column_name, data_type, udt_name, is_nullable, column_default, is_generated, generation_expression
                     from information_schema.columns where table_schema = %s order by table_name, ordinal_position""", SCHEMA)
    constraints = q("""select c.relname, k.conname, k.contype, pg_get_constraintdef(k.oid)
                         from pg_constraint k join pg_class c on c.oid = k.conrelid join pg_namespace n on n.oid = c.relnamespace
                        where n.nspname = %s and k.contype <> 'n' order by 1, 2""", SCHEMA)   # PostgreSQL 18 lists NOT NULL here; they are in `columns`
    indexes = q("select tablename, indexname, indexdef from pg_indexes where schemaname = %s order by 1, 2", SCHEMA)
    triggers = q("""select c.relname, t.tgname, t.tgenabled, pg_get_triggerdef(t.oid)
                      from pg_trigger t join pg_class c on c.oid = t.tgrelid join pg_namespace n on n.oid = c.relnamespace
                     where n.nspname = %s and not t.tgisinternal order by 1, 2""", SCHEMA)
    functions = q("""select p.proname, pg_get_function_identity_arguments(p.oid), p.prosecdef, p.proconfig, md5(p.prosrc), pg_get_userbyid(p.proowner)
                       from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = %s order by 1, 2""", SCHEMA)
    policies = q("""select tablename, policyname, permissive, roles, cmd, qual, with_check from pg_policies
                     where schemaname = %s order by 1, 2""", SCHEMA)
    table_acl = q("""select c.relname, case a.grantee when 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end, a.privilege_type, a.is_grantable
                       from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
                      where n.nspname = %s and c.relkind in ('r','p') and not (a.privilege_type = 'MAINTAIN' and a.grantee = c.relowner)   -- PostgreSQL 17+ adds the owner's implicit MAINTAIN
                      order by 1, 2, 3""", SCHEMA)
    column_acl = q("""select c.relname, t.attname, case a.grantee when 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end, a.privilege_type
                        from pg_attribute t join pg_class c on c.oid = t.attrelid join pg_namespace n on n.oid = c.relnamespace,
                             aclexplode(t.attacl) a
                       where n.nspname = %s and t.attacl is not null and not t.attisdropped order by 1, 2, 3, 4""", SCHEMA)
    schema_acl = q("""select n.nspname, case a.grantee when 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end, a.privilege_type
                        from pg_namespace n, aclexplode(n.nspacl) a where n.nspname in (%s, 'extensions') order by 1, 2, 3""", SCHEMA)
    roles = q("""select rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls
                   from pg_roles where rolname = any(%s) order by 1""", [list(BROWSER_ROLES) + [WRITER]])
    memberships = q("""select pg_get_userbyid(m.member), pg_get_userbyid(m.roleid) from pg_auth_members m
                        where pg_get_userbyid(m.member) = any(%s) order by 1, 2""", [list(BROWSER_ROLES) + [WRITER]])
    extensions = q("select extname from pg_extension where extname = 'pgcrypto'")
    return {"format": "chrome-ai-ledger-schema-catalog-v1", "schema": SCHEMA, "tables": tables, "columns": columns,
            "constraints": constraints, "indexes": indexes, "triggers": triggers, "functions": functions, "policies": policies,
            "table_acl": table_acl, "column_acl": column_acl, "schema_acl": schema_acl, "roles": roles,
            "role_memberships": memberships, "extensions": extensions}


def fingerprint(cat: dict) -> str:
    return hashlib.sha256(_canonical(cat)).hexdigest()


def catalog_incomplete(cat: dict) -> list[str]:
    """Required objects whose absence must not be reported as a pass."""
    missing = []
    tables = {r[0] for r in cat.get("tables", [])}
    if tables != set(TABLES):
        missing.append(f"tables: expected {sorted(TABLES)}, found {sorted(tables)}")
    if not any(r[0] == "pgcrypto" for r in cat.get("extensions", [])):
        missing.append("extension pgcrypto is absent")
    roles = {r[0] for r in cat.get("roles", [])}
    if WRITER not in roles:
        missing.append(f"role {WRITER} is absent")
    return missing




def diff_catalogs(expected: dict, actual: dict) -> list[dict]:
    """Human-readable differences per catalog section (rows only in one side)."""
    out = []
    for section in sorted(set(expected) | set(actual)):
        if section in ("format", "schema"):
            continue
        a = {json.dumps(r, default=str, sort_keys=True) for r in expected.get(section, [])}
        b = {json.dumps(r, default=str, sort_keys=True) for r in actual.get(section, [])}
        for row in sorted(a - b):
            out.append({"section": section, "missing_from_actual": json.loads(row)})
        for row in sorted(b - a):
            out.append({"section": section, "unexpected_in_actual": json.loads(row)})
    return out


# ------------------------------------------------------------------------------------------------- security ----

def security_violations(conn) -> list[dict]:
    """Append-only and least-privilege assertions evaluated on EFFECTIVE privileges (inheritance and PUBLIC included)."""
    out: list[dict] = []
    bad = lambda code, detail, **kw: out.append({"code": code, "detail": detail, **kw})  # noqa: E731
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    present = {r[0] for r in conn.execute("select c.relname from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname=%s and c.relkind in ('r','p')", (SCHEMA,)).fetchall()}
    if present != set(TABLES):
        bad("table_set_differs", f"expected {sorted(TABLES)}, found {sorted(present)}")
    existing = [t for t in TABLES if t in present]
    cat = catalog(conn)
    owners = {r[0]: r[3] for r in cat["tables"]}
    flags = {r[0]: (r[1], r[2]) for r in cat["tables"]}
    for table in existing:
        if flags[table] != (True, True):
            bad("rls_not_forced", f"{table} must have ROW LEVEL SECURITY enabled and forced")
        if owners[table] in (*BROWSER_ROLES, WRITER):
            bad("table_owned_by_unprivileged_role", f"{table} is owned by {owners[table]}")
    trig = {}
    for relname, name, enabled, definition in cat["triggers"]:
        trig.setdefault(relname, []).append((name, enabled, definition))
    for table in existing:
        rows = trig.get(table, [])
        row_guard = [d for n, e, d in rows if e == "O" and "BEFORE DELETE OR UPDATE" in d.replace("UPDATE OR DELETE", "DELETE OR UPDATE") and "FOR EACH ROW" in d and "reject_ledger_mutation" in d]
        truncate_guard = [d for n, e, d in rows if e == "O" and "BEFORE TRUNCATE" in d and "FOR EACH STATEMENT" in d and "reject_ledger_mutation" in d]
        if not row_guard:
            bad("update_delete_trigger_missing_or_disabled", f"{table} has no enabled BEFORE UPDATE OR DELETE rejection trigger")
        if not truncate_guard:
            bad("truncate_trigger_missing_or_disabled", f"{table} has no enabled BEFORE TRUNCATE rejection trigger")
    for name, args, secdef, config, _, owner in cat["functions"]:
        if secdef:
            bad("security_definer_function", f"{SCHEMA}.{name}({args}) is SECURITY DEFINER")
        if not config or not any(c.startswith("search_path=") for c in config):
            bad("function_search_path_not_pinned", f"{SCHEMA}.{name}({args}) does not pin search_path")
    roles = {r[0]: r for r in cat["roles"]}
    for role in (*BROWSER_ROLES, WRITER):
        if role not in roles:
            bad("role_missing", role)
            continue
        _, sup, _, createrole, createdb, repl, bypass = roles[role]
        if sup or createrole or createdb or repl or bypass:
            bad("role_has_escalating_attribute", f"{role} is superuser/createrole/createdb/replication/bypassrls")
    if any(m[0] in (*BROWSER_ROLES, WRITER) for m in cat["role_memberships"]):
        bad("role_is_member_of_another_role", str(cat["role_memberships"]))
    for role in [r for r in (*BROWSER_ROLES, WRITER) if r in roles]:
        owned = one("select count(*) from pg_class where relowner = (select oid from pg_roles where rolname = %s) and relnamespace = (select oid from pg_namespace where nspname = %s)", role, SCHEMA)
        if owned:
            bad("role_owns_ledger_objects", f"{role} owns {owned} object(s) in {SCHEMA}")
        if one("select has_schema_privilege(%s, %s, 'CREATE')", role, SCHEMA):
            bad("role_can_create_in_ledger_schema", role)
    table_privileges = TABLE_PRIVILEGES + (("MAINTAIN",) if conn.info.server_version >= 170000 else ())
    for role in [r for r in BROWSER_ROLES if r in roles]:
        if one("select has_schema_privilege(%s, %s, 'USAGE')", role, SCHEMA):
            bad("browser_role_has_schema_usage", role)
        for table in existing:
            for priv in table_privileges:
                if one("select has_table_privilege(%s, %s, %s)", role, f"{SCHEMA}.{table}", priv):
                    bad("browser_role_has_table_privilege", f"{role} has {priv} on {table}")
    if one("select has_schema_privilege('public', %s, 'USAGE') or has_schema_privilege('public', %s, 'CREATE')", SCHEMA, SCHEMA):
        bad("public_has_schema_privilege", "PUBLIC can use or create in the ledger schema")
    if WRITER in roles:
        for table in existing:
            rel = f"{SCHEMA}.{table}"
            if not one("select has_table_privilege(%s, %s, 'SELECT')", WRITER, rel):
                bad("writer_cannot_read", f"{WRITER} lacks SELECT on {table}")
            for priv in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", *table_privileges[7:]):
                if one("select has_table_privilege(%s, %s, %s)", WRITER, rel, priv):
                    bad("writer_has_forbidden_privilege", f"{WRITER} has table-level {priv} on {table}")
            columns = [r[0] for r in conn.execute("select column_name from information_schema.columns where table_schema=%s and table_name=%s", (SCHEMA, table)).fetchall()]
            for col in columns:
                for priv in ("UPDATE", "REFERENCES"):
                    if one("select has_column_privilege(%s, %s, %s, %s)", WRITER, rel, col, priv):
                        bad("writer_has_forbidden_privilege", f"{WRITER} has column-level {priv} on {table}.{col}")
                # Effective privilege: a table-wide INSERT grant makes has_column_privilege true for every column,
                # including the server-assigned ones. An explicit column grant does the same. Both are findings.
                if col in SERVER_ASSIGNED.get(table, ()) and one("select has_column_privilege(%s, %s, %s, 'INSERT')", WRITER, rel, col):
                    bad("writer_can_set_server_assigned_column", f"{WRITER} can INSERT {table}.{col}")
            can_insert = one("select has_table_privilege(%s, %s, 'INSERT')", WRITER, rel) or any(
                one("select has_column_privilege(%s, %s, %s, 'INSERT')", WRITER, rel, c) for c in columns)
            if can_insert != (table in WRITER_INSERT_TABLES):
                bad("writer_insert_scope_differs", f"{table}: writer INSERT should be {table in WRITER_INSERT_TABLES}")
        if not one("select has_schema_privilege(%s, %s, 'USAGE')", WRITER, SCHEMA):
            bad("writer_cannot_use_schema", WRITER)
    for table, name, permissive, pol_roles, cmd, _, _ in cat["policies"]:
        allowed = set(pol_roles) <= {WRITER}
        if not allowed or cmd not in ("SELECT", "INSERT"):
            bad("unexpected_policy", f"{table}.{name} applies {cmd} to {pol_roles}")
    return out


# ------------------------------------------------------------------------------------------------------- CLI ----

def _connect(env_name: str, *, write: bool):
    dsn = os.environ.get(env_name, "")
    if not dsn:
        raise SchemaError(f"{env_name} is not set")
    import psycopg
    if write:
        validate_disposable_dsn(dsn)
    return psycopg.connect(dsn, connect_timeout=15, application_name="chrome_ai_ledger_schema")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "fingerprint", "verify-security", "diff-expected"):
        p = sub.add_parser(name)
        p.add_argument("--dsn-env", default="CHROME_AI_SCHEMA_DSN", help="name of the environment variable holding the DSN")
        if name == "fingerprint":
            p.add_argument("--out", type=Path, help="write the catalog JSON here (never overwrites)")
    sub.add_parser("pin", help="rewrite infra/sql/migrations/manifest.json from the current files")
    args = parser.parse_args(argv)
    try:
        if args.command == "pin":
            MANIFEST.write_text(json.dumps(write_manifest(), indent=2) + "\n")
            return 0
        with _connect(args.dsn_env, write=args.command == "apply") as conn:
            if args.command == "apply":
                print(json.dumps({"applied": apply_migrations(conn)}))
                return 0
            conn.read_only = True
            cat = catalog(conn)
            if args.command == "fingerprint":
                if args.out:
                    with args.out.open("x", encoding="utf-8") as handle:
                        json.dump({"fingerprint_sha256": fingerprint(cat), "catalog": cat}, handle, indent=1, sort_keys=True, default=str)
                print(json.dumps({"fingerprint_sha256": fingerprint(cat)}))
                return 0
            if args.command == "diff-expected":
                incomplete = catalog_incomplete(cat)
                expected = json.loads(EXPECTED_SCHEMA.read_text())["catalog"]
                diffs = diff_catalogs(json.loads(json.dumps(expected)), json.loads(json.dumps(cat, default=str)))
                identical = not diffs and not incomplete
                print(json.dumps({"identical": identical, "incomplete": incomplete, "differences": diffs}, indent=1, sort_keys=True))
                return 0 if identical else 1
            incomplete = catalog_incomplete(cat)
            violations = [] if incomplete else security_violations(conn)
            status = "pass" if not violations and not incomplete else "fail"
            print(json.dumps({"status": status, "incomplete": incomplete, "violations": violations}, indent=1))
            return 0 if status == "pass" else 1
    except SchemaError as exc:
        print(f"ledger schema: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # connection and query failures must not print the DSN
        message = str(exc)
        dsn = os.environ.get(getattr(args, "dsn_env", ""), "")
        if dsn and dsn in message:
            message = message.replace(dsn, "<redacted-dsn>")
        print(f"ledger schema: {type(exc).__name__}: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
