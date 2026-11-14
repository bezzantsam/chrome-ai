# Reproducible prospective database (audit, rebuild, security proof)

Private research documentation. It changes **no model** (frozen `7450d011...`), **no historical prediction**, creates **no cloud
resource**, activates **no workflow** and applies **nothing** to the live Supabase project `pjwwdqlchncvhssbndwz`.

## 1. Audit: what version control represented before this work

Searched every branch of the stack (#1 -> #3 -> #4 -> #5 -> #6 -> #7 -> #8 -> #13/#15/#17/#18) and `main`.

| Object in the deployed schema (`chrome_ai`, 9 tables) | In version control before | Gap |
|---|---|---|
| `main` | **no SQL at all** | everything lives on feature branches |
| 5 core tables: `project_identity`, `model_versions`, `private_artifacts`, `forecast_issuances`, `forecast_predictions` | `infra/sql/chrome_ai_private_ledger_reference.sql` (executable) | assumes roles `anon`/`authenticated`, schema `extensions` and pgcrypto already exist |
| 2 source-archive tables `source_blobs`, `source_captures` | DDL only as a code block inside `docs/CLOUD_SOURCE_ARCHIVE.md` | not executable; no RLS/trigger statements |
| 2 prospective tables `wdfw_2027_daily_candidates`, `provisional_2027_evaluation_snapshots` | **prose only** (`docs/PROSPECTIVE_2027_EVALUATION.md`, "deployed with the Supabase SQL tool ... not an executable migration") | no DDL anywhere |
| Application role `chrome_ai_forecast_writer`, its grants and policies | **absent** (docs say "SELECT and INSERT with scoped policies"; the code inserts into 7 tables) | exact column/table scope unknown |
| Indexes beyond primary/unique keys | absent | |
| Row triggers on TRUNCATE | row triggers do not fire on TRUNCATE; nothing guarded it | `TRUNCATE` was only blocked by missing privilege |
| `accepted_at_utc` | server default only; a writer that passes the column explicitly would not be stopped by a grant that allows INSERT on the table | |
| Restore into the real schema | `restore_drill` loads data into a side schema (`chrome_ai_rehearsal`) with no triggers, RLS or roles | recovery could not recreate the append-only ledger |

## 2. What this work adds (`infra/sql/migrations/`, `chrome_ai/ledger_schema.py`, `chrome_ai/ledger_restore.py`)

Ordered, hash-pinned (`manifest.json`; changing any file without re-pinning is refused), idempotent where PostgreSQL allows:

1. `0000_prerequisites.sql` - NOLOGIN roles `anon`, `authenticated`, `chrome_ai_forecast_writer` (no superuser, no createrole/db, no replication, no bypassrls, noinherit); schema `extensions`; pgcrypto.
2. `chrome_ai_private_ledger_reference.sql` - applied **unchanged** (its sha256 is pinned).
3. `0002_source_archive.sql` - `source_blobs`/`source_captures` DDL **verbatim from the doc**, plus FORCE RLS and immutable triggers.
4. `0003_prospective_2027.sql` - **RECONSTRUCTED** from the code that reads/writes the tables and the frozen description (see caveat).
5. `0004_truncate_guard.sql` - statement-level BEFORE TRUNCATE triggers on all 9 tables.
6. `0005_writer_privileges.sql` - revokes everything from public/anon/authenticated; the writer gets SELECT on 9 tables and **column-level** INSERT on 7 (never the server-assigned columns: `accepted_at_utc`, `created_*`, generated `byte_count`), with policies `writer_select`/`writer_insert`. No UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, CREATE, no sequence use, no function creation.

Tools (all take a DSN from an **environment variable**, never a flag; `apply` only accepts a disposable database named `chrome_ai_(rebuild|dr|schema)*` on a local host):

```bash
python -m chrome_ai.ledger_schema apply            # empty database -> pinned schema (refuses an existing chrome_ai schema)
python -m chrome_ai.ledger_schema fingerprint      # catalog JSON + SHA-256 (tables, columns, constraints, indexes, triggers, functions, policies, ACLs, roles, memberships, extensions)
python -m chrome_ai.ledger_schema diff-expected    # compare a database to infra/sql/expected_schema.json
python -m chrome_ai.ledger_schema verify-security  # 20+ named posture checks (see below)
python -m chrome_ai.ledger_schema pin              # re-pin manifest after a reviewed migration change
```

### Reconstructed tables: caveat (owner action)
`0003_prospective_2027.sql` is **my reconstruction**, not a copy of what is deployed (the deployed DDL was never committed). It is
tested against every statement the production code issues (`stage_candidates`, `archive_evaluation`, reads in
`wdfw_prospective_eval`) and the documented contract (`scoring_approved` can never be true, seven statuses, null-safe MAE,
FK to `source_captures`/`model_versions`). It deliberately adds **no** invented cross-column or date checks. The live project may
differ in column order, defaults, constraint names or extra checks. **Run `fingerprint` read-only against the live project
(Session pooler, a read-only login) and diff it against `infra/sql/expected_schema.json` before relying on this for recovery.**
Until that diff is empty or explained, recovery from a backup is verified (row digests) but the schema equivalence with
production is *not* proven. Do not apply these migrations to the live project.

## 3. Security properties proven on a real, local PostgreSQL (`tests/test_ledger_schema_rebuild.py`, 91 tests)

Rebuilt from empty, twice, to the **same** fingerprint; then attacked as `chrome_ai_forecast_writer`, `anon` and `authenticated`:

* writer: UPDATE/DELETE on every ledger table, TRUNCATE, `ALTER TABLE ... DISABLE TRIGGER`, `ALTER ... DROP/ADD`, `DROP`, `CREATE TRIGGER`, `CREATE FUNCTION` in the ledger schema and `public`, SECURITY DEFINER functions it creates, `SET ROLE`, `SET session_replication_role = replica`, self-GRANT, back-dated or supplied `accepted_at_utc`, upsert (`ON CONFLICT DO UPDATE`), inserting into server-assigned columns, modifying observations (captures, candidates, blobs): each refused, **and data plus security posture re-checked unchanged afterwards**;
* `anon`/`authenticated`: no schema usage; cannot SELECT, INSERT, UPDATE/DELETE, TRUNCATE or ALTER any of the 9 tables;
* 23 deliberate weakenings (disable a trigger, drop FORCE RLS, grant UPDATE, add a permissive policy, make a function SECURITY DEFINER, add a role membership, ...) are each detected by `verify-security` by name;
* the real application code (`archive_new_vintage`, `archive_capture`, `stage_candidates`, `archive_evaluation`) runs as the least-privilege writer;
* `ledger_schema.py` and migrations contain no credential, no data, and do not alter existing columns.

**Residual risk (stated as a test, not hidden):** the database **owner** (and Supabase's `postgres` role) can disable a trigger, edit a row and re-enable it. No in-database control stops that. Detection is by the hash chain and the weekly anchors (see the runbook; proven in the rehearsal).

## 4. Remaining reproducibility gaps

1. **Live-schema equivalence unproven** (section 2 caveat): needs a read-only `fingerprint` of the live project compared with `expected_schema.json`.
2. The deployed writer's real grants/policies are unknown; the migrations define the *intended* least-privilege set. The live role should be compared (`verify-security` is read-only and can be run with a read-only login).
3. Supabase-specific platform behaviour (pooler startup parameters, `postgres` role attributes, extension placement) is emulated, not exercised; no Supabase instance was touched.
4. Row-level seeding uses explicit timestamps (as a restore does). `archive_new_vintage` checks the DB clock against the claimed time, so 2027-dated synthetic vintages cannot go through the writer before 2027; the writer path was tested with real-time synthetic issuances.
5. Extension versions (pgcrypto) are not pinned by the migrations (the catalog records the extension name, not its version). The rebuild, the pinned fingerprint and all P1/P2 tests were verified identical on PostgreSQL **16, 17 and 18** (CI's runner image uses a newer major than my first local run, which exposed two version-dependent catalog details, both normalised: PostgreSQL 18 lists NOT NULL in `pg_constraint`, PostgreSQL 17 adds the owner's implicit `MAINTAIN`; `MAINTAIN` granted to the writer is detected on 17+). Supabase's actual major version was not checked.
6. CI runs the PostgreSQL tests only where server binaries exist (GitHub's Ubuntu runners have them); moto-backed tests need `moto[server]` and the `aws` CLI. Set `CHROME_AI_REQUIRE_INTEGRATION=1` to make a missing dependency a failure rather than a skip.
