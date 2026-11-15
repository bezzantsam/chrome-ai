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
2. The deployed writer's grants differ from the reconstructed least-privilege set (see section 6). A separate read-only Supabase catalog review found table-wide INSERT for `chrome_ai_forecast_writer` on the seven writable tables. The CHROME_AI_SCHEMA_DSN session-pooler CLI has not been run and has not passed.
3. Supabase-specific platform behaviour (pooler startup parameters, `postgres` role attributes, extension placement) is emulated, not exercised; no Supabase instance was touched.
4. Row-level seeding uses explicit timestamps (as a restore does). `archive_new_vintage` checks the DB clock against the claimed time, so 2027-dated synthetic vintages cannot go through the writer before 2027; the writer path was tested with real-time synthetic issuances.
5. Extension versions (pgcrypto) are not pinned by the migrations (the catalog records the extension name, not its version). The rebuild, the pinned fingerprint and all P1/P2 tests were verified identical on PostgreSQL **16, 17 and 18** (CI's runner image uses a newer major than my first local run, which exposed two version-dependent catalog details, both normalised: PostgreSQL 18 lists NOT NULL in `pg_constraint`, PostgreSQL 17 adds the owner's implicit `MAINTAIN`; `MAINTAIN` granted to the writer is detected on 17+). Supabase's actual major version was not checked.
6. CI's unit `tests` job installs neither `moto[server]` nor the `aws` CLI, so the moto-backed variants skip there (32 skips on PR #23 head `fa3f7bb`). `CHROME_AI_REQUIRE_INTEGRATION=1` turns every skip except two allow-listed ones into a failure. `.github/workflows/chrome-ai-integration.yml` is the job that sets that switch with a hash-locked install. On head `fa3f7bb` it passed on GitHub (942 passed, 1 skipped, Python 3.11 and 3.12). That pass is not a branch-protection requirement, and it does not transfer to later commits. See `docs/CI_REQUIRED_INTEGRATION.md`.

## 5. Production differences (Supabase project `pjwwdqlchncvhssbndwz`) - VERIFIED versus UNTESTED ASSUMPTION

Nothing in this section was observed on the live project. "VERIFIED" means observed on the local PostgreSQL servers and in the
repository during this review; "UNTESTED ASSUMPTION" means it is expected from the code or from general Supabase behaviour but was
**not** checked against the deployed database. The reconstructed migrations (`0000`, `0003`, `0004`, `0005`, and the verbatim-from-doc
`0002`) are **a reconstruction, not the confirmed live schema**. Only `chrome_ai_private_ledger_reference.sql` was an executable
artefact of the deployment, and even its applied state on the live project is unconfirmed until the read-only diff in section 6 is run.

### 5.1 PostgreSQL version

| Statement | Status |
|---|---|
| The rebuild, the pinned fingerprint, the security verifier and the whole restore rehearsal behave identically on PostgreSQL 16.15, 17.11 and 18.6 (local binaries) | **VERIFIED** (full suite run on each, see the PR handoff for counts) |
| Version-dependent catalog details exist and are normalised: 18 lists NOT NULL in `pg_constraint`; 17+ adds the owner's implicit `MAINTAIN`, and `MAINTAIN` granted to the writer is detected on 17+ | **VERIFIED** (found by CI, fixed in `a4cd4d4`, re-verified on 16/17/18) |
| GitHub's Ubuntu runner image is newer than PostgreSQL 16 | **VERIFIED**: the integration job log on PR #23 lists exactly one server, `/usr/lib/postgresql/18/bin/initdb` (major 18; the minor version is not logged). Earlier the first #22 CI run had failed on exactly the 17/18 differences. |
| Supabase runs a major version in 16-18 | **Reported by coordinator, not independently verified:** a read-only live audit found PostgreSQL **17.11**, the 9 expected tables, forced RLS on all 9 and 9 user-defined triggers. This agent never read the live `select version()`. 17.11 is inside the tested range 16-18 and equals the local 17.11 binaries. |
| The live schema equals the reconstruction | **NOT established.** The coordinator's audit is not a full equivalence check. In particular the reconstructed `0004_truncate_guard.sql` adds statement-level BEFORE TRUNCATE triggers on all 9 tables (in addition to the append-only row triggers); whether those are deployed is **unknown** (reported by coordinator, not independently verified). The reconstruction pins exactly **18** user-defined triggers (9 `*_immutable` row triggers + 9 `*_no_truncate` guards); a reported count of 9 is what the row triggers alone would give, which is **consistent with** the TRUNCATE guards being absent (an inference from a count, not an observation of trigger names). If they are absent, TRUNCATE on the ledger tables is stopped only by missing privilege, not by a trigger (the pre-existing state described in section 1). Only the full `fingerprint`/`diff-expected` of section 6 answers it; do not apply `0004` to the live project without owner review. |

### 5.2 pgcrypto

| Statement | Status |
|---|---|
| The only pgcrypto function the schema uses is `extensions.digest(content, 'sha256')` inside the CHECK constraints of `private_artifacts` and `source_blobs`; the writer needs `USAGE` on schema `extensions` | **VERIFIED** (grep of the SQL; writer path tested) |
| Local servers ship pgcrypto 1.3 (PostgreSQL 16, 17) and 1.4 (PostgreSQL 18); the catalog fingerprint is identical on all three | **VERIFIED**, and it shows the fingerprint records the extension **name only**, not its version. A pgcrypto version difference on the live project would therefore not be caught by `diff-expected`. SHA-256 output does not depend on the pgcrypto version. |
| Supabase installs pgcrypto in schema `extensions`, executable by the application role | **UNTESTED ASSUMPTION** (the migrations create it there because the reference SQL calls `extensions.digest`) |

### 5.3 The writer role and its grants

| Statement | Status |
|---|---|
| In the reconstruction `chrome_ai_forecast_writer` is NOLOGIN here, has SELECT on 9 tables and column-level INSERT on 7, no UPDATE/DELETE/TRUNCATE/TRIGGER/REFERENCES/CREATE, and cannot make the ledger mutable; 23 weakenings are detected | **VERIFIED** locally (91 + 48 tests) |
| The deployed writer has exactly these grants, policies and column scope | **UNTESTED ASSUMPTION.** The deployed grants were never committed; docs only say "SELECT and INSERT with scoped policies". The live role is login-capable (`setup_forecast_secret.py` sets a password for it and the production URI logs in as it through the pooler), unlike the local NOLOGIN role; `roles` in the catalog does not record `rolcanlogin`, so that difference is invisible to `diff-expected`. |
| Server-assigned columns (`accepted_at_utc`, `created_*`, generated `byte_count`) are protected from the writer by column-level INSERT only | **VERIFIED** locally; live state **UNTESTED** |

### 5.4 Supabase roles and platform objects

| Role / object | Local rebuild | Live (all **UNTESTED ASSUMPTION**) |
|---|---|---|
| `anon`, `authenticated` | created NOLOGIN, `rolinherit = true` (pinned in `expected_schema.json`) | pre-exist with Supabase's own attributes (commonly NOINHERIT); expect `roles` and `role_memberships` rows to differ; **benign if they hold no grant on `chrome_ai`** (the security verifier checks that part) |
| `service_role` | not created | Has `BYPASSRLS`, so FORCE RLS does **not** constrain it; only table grants do. `0005` revokes from PUBLIC, `anon` and `authenticated` but does not name `service_role`. Whether it holds any grant on `chrome_ai` can only be read from the live ACLs: `table_acl` lists every grantee that has an entry, so it would appear in the live fingerprint. |
| `postgres` | table owner; not `rolsuper`; as owner it can disable triggers (residual risk, section 3) | Supabase's `postgres` is not a true superuser but is the owner of what the Supabase SQL tool creates, so the same owner-level residual risk applies. |
| `supabase_admin`, `authenticator`, `supabase_auth_admin`, `supabase_storage_admin`, `pgbouncer`, `dashboard_user`, `supabase_read_only_user` | none exist | exist; `supabase_admin` is a real superuser and bypasses every control here. Nothing in the repository tests them. |
| Default privileges | none | Supabase configures `ALTER DEFAULT PRIVILEGES` for `public`; whether any apply to schema `chrome_ai` is unknown. `table_acl` in the live fingerprint will show them. |
| `schema extensions` ACLs | writer USAGE, `postgres` CREATE/USAGE only | Supabase typically grants `extensions` USAGE to several API roles; expect extra `schema_acl` rows |

### 5.5 Pooler behaviour

Production connects through Supabase's **Session** pooler on port 5432: `cloud_automation.validate_writer_connection` rejects any other host or port (**VERIFIED** in code). Everything below about the pooler itself is **UNTESTED**; there is no pooler on the box (`pgbouncer` is not installed) and no Supabase instance was contacted.

| Concern | What the code does (**VERIFIED** by reading and tests) | Live pooler (**UNTESTED ASSUMPTION**) |
|---|---|---|
| `SET ROLE` / session `SET` under a transaction-mode pooler | No production module issues `SET ROLE`. The only session settings are `set local time zone 'UTC'` and `set transaction ...` inside an explicit transaction (exporter) and `set local` inside the restore transaction. `SET LOCAL` lives and dies with its transaction, so it is also valid behind a transaction-mode pooler. | Session mode keeps one server session per client, so plain `SET` would also work; transaction mode (port 6543) is **refused** by the URI check, so it is never exercised. |
| `TimeZone` | Row digests include each timestamp's rendered offset, so a non-UTC session changes the digest. The exporter pins UTC per transaction; a non-UTC export is refused by the restore. New regression test: the real `main()` entry point on a connection whose **default** zone is Pacific (a role/database/pooler default) yields the same table digests as a UTC export; removing the pin fails it (mutation-checked). The chain, report and anchors normalise to UTC and were shown offset-independent (`test_ledger_anchor.py`). | The live default zone is probably UTC; this no longer matters for the exporter. A pooler or role that forces a startup `TimeZone` is covered by the same test. |
| Prepared statements | psycopg 3 prepares a statement server-side after 5 executions (`prepare_threshold=5`); the repository never changes it. | Safe in session mode; **would break** (or silently misbehave on older poolers) in transaction mode. This is one more reason the 5432-only check must stay. |
| Server-side (named) cursors | `table_export` uses `conn.cursor(name=...)`, which needs one transaction on one server session. The exporter opens exactly one `conn.transaction()`. | Fine in session mode; in transaction mode it works only because it is inside one transaction. |
| `read only` / isolation settings | Exporter: `set transaction isolation level repeatable read read only` as the first statement of the transaction; schema tool: `conn.read_only = True`. Both are per-transaction. | Expected to pass through; untested. |
| Statement/idle timeouts and pooler limits for a ~MB-scale export | `MAX_UNCOMPRESSED_BYTES` bounds the export; no timeout is configured by the code except `connect_timeout=15`. | Unknown. |

## 6. Live-schema comparison

Two different things must not be conflated.

**A. Read-only Supabase catalog review (done; not the CLI).** Project `pjwwdqlchncvhssbndwz`. Observed: PostgreSQL **17.11**,
pgcrypto **1.3**, nine `chrome_ai` tables with RLS enabled and forced. Table-wide INSERT for `chrome_ai_forecast_writer` on all
seven writable tables. Effective privilege checks show that this permits INSERT into fields intended to be database-assigned:
`byte_count`, `stored_at_utc`, `accepted_at_utc`, `source_kind`, `data_status`, `shadow_only`, `no_actual_outcomes_used`, and
`scoring_approved` where present. The live catalog also differs from `infra/sql/expected_schema.json`. No live grants or schema
were changed. `verify-security` already evaluates effective privileges (`has_column_privilege`), so a table-wide INSERT is flagged
as `writer_can_set_server_assigned_column` for each server-assigned column; a regression now locks that path.

**B. CHROME_AI_SCHEMA_DSN / session-pooler CLI (NOT run; has not passed).** Observed on the box: no database credential exists here
(checked environment variable **names** only: no `CHROME_AI_SCHEMA_DSN`, `CHROME_AI_FORECAST_DATABASE_URL`, `PG*`, `DATABASE_URL`,
`SUPABASE_*`; no `~/.pgpass`, no `pg_service.conf`, no Supabase CLI config; the `AWS_*` variables present point at the local moto
test server). The writer secret lives only in the GitHub Actions secret store and is deliberately not readable. Therefore the
read-only `fingerprint`, `diff-expected` and `verify-security` CLI commands have **not** been run against the session pooler and
have **not** passed. The catalog review in A is not a substitute for those commands.

The owner can run it with a **read-only login** on the **Session pooler**. The three read commands never write: `conn.read_only = True`,
catalog queries only, no data rows:

```bash
export CHROME_AI_SCHEMA_DSN='<session-pooler URI of a read-only role, sslmode=require>'     # name only; never commit or paste the value
python -m chrome_ai.ledger_schema fingerprint --out /tmp/live_catalog.json                  # prints the SHA-256, writes the catalog
python -m chrome_ai.ledger_schema diff-expected                                             # exit 0 = identical to infra/sql/expected_schema.json
python -m chrome_ai.ledger_schema verify-security                                           # 20+ named posture checks, read-only
unset CHROME_AI_SCHEMA_DSN
```

Environment variable names: `CHROME_AI_SCHEMA_DSN` (default; any other name via `--dsn-env`). Share `/tmp/live_catalog.json`
(structure only: names, ACLs, constraint text; no rows) rather than the DSN. Expect some **benign** differences from section 5.4 (role
attributes of `anon`/`authenticated`, extra `extensions` schema ACLs, the writer's login attribute is not in the catalog) and treat
differences in constraints, defaults, column order or triggers of the four reconstructed tables as the real finding.

## 7. Compatibility with the scoring protocol (#21) and an open decision

Reviewed by reading and by merging #21 into #22 in a scratch worktree (clean merge, `scoring_protocol check` and its 13 tests pass on the
merge). Facts relevant to **OD-10** (how a day could ever become approved), without choosing an option:

* `scoring_approved` is forbidden in three independent layers today: the reconstructed CHECK `scoring_approved = false` on both
  prospective tables (`0003`), the audit (`scoring_approved_set`, `candidate_id_of` hashes `scoring_approved: False`, the snapshot check
  requires `unapproved_provisional_only`), and the pinned catalog (`expected_schema.json`, `ledger_schema.py`).
* Option A (in-database approval workflow) therefore needs, as one reviewed change: a new migration `0006` (never edit `0003`; the
  manifest pins its hash) replacing the CHECK and adding an append-only approval table, a re-pinned `manifest.json` and
  `expected_schema.json`, changes to `shadow_ledger_audit.candidate_id_of`/`scoring_approved_set` (the candidate content address would
  change if the flag ever became true, which must not rewrite historical identifiers), `wdfw_prospective_eval` (two hard-coded `False`),
  and tests for every layer. Nothing was changed here.
* Options B and C need no schema change; the CHECK then remains the right posture.


## 8. Least-privilege remediation analysis (proposal only; not applied)

Traced the writer INSERT paths. The seven writable tables and the columns each path actually supplies:

| Table | Writer-supplied columns | Evidence |
|---|---|---|
| `private_artifacts` | `sha256`, `artifact_type`, `content` | `cloud_import._insert_artifacts`, called by `cloud_automation.archive_new_vintage` |
| `source_blobs` | `sha256`, `content` | `cloud_source_archive.archive_capture` |
| `source_captures` | `capture_id`, `source_key`, `source_url`, `sha256`, `retrieved_at_utc`, `metadata` | `cloud_source_archive.archive_capture` |
| `forecast_issuances` | `run_id`, `forecast_year`, `claimed_issued_at_utc`, `model_sha256`, `noaa_sha256`, `prediction_ledger_sha256`, `local_manifest_sha256`, `source_object_key`, `predictions_object_key`, `forecast_count`, `first_forecast_date`, `last_forecast_date` | `cloud_automation.archive_new_vintage` |
| `forecast_predictions` | `prediction_id`, `run_id`, `forecast_date_local`, `predicted_retained_chinook_cpue`, `fixed_seasonal_baseline_cpue`, `tide_high_ft`, `tide_low_ft`, `tide_range_ft`, `regulation_status` | `cloud_automation.archive_new_vintage` |
| `wdfw_2027_daily_candidates` | `candidate_id`, `capture_id`, `forecast_date_local`, `parser_version`, `source_strata`, `sampled_strata`, `sample_status`, `chinook_kept`, `sampled_anglers`, `observed_retained_cpue` | `wdfw_prospective_eval.stage_candidates` |
| `provisional_2027_evaluation_snapshots` | `snapshot_id`, `evaluation_version`, `model_sha256`, `scoring_status`, `scoring_approved`, `coverage_days`, `eligible_forecast_days`, `observed_candidate_days`, `paired_diagnostic_days`, `revision_conflict_days`, `provisional_model_mae`, `provisional_baseline_mae`, `evidence` | `wdfw_prospective_eval.archive_evaluation` |

None of those paths supplies `byte_count`, `stored_at_utc`, `accepted_at_utc`, `source_kind`, `data_status`, `shadow_only`, or `no_actual_outcomes_used`. `scoring_approved` is supplied only on the snapshot table (hardcoded `False`); it is server-assigned on candidates and is not supplied there. The reconstructed `0005_writer_privileges.sql` grants already match this matrix. The reported live catalog has table-wide INSERT on the seven tables, which is wider than the code needs.

Column-scoped INSERT grants can therefore preserve the legitimate writes while blocking the server-assigned columns: the application never lists those columns, and the tables have defaults (`clock_timestamp()`, generated `byte_count`, fixed status/kind/shadow flags). Narrowing the live grants to the columns above would not change the writer paths.

`infra/sql/proposals/0006_column_scoped_insert_proposal.sql` is an **unapplied** proposal. It has preflight assertions that fail closed if the live catalog differs from the expected column sets or if RLS is not forced, post-change effective-privilege checks, and a commented rollback that restores table-wide INSERT. It is not in `manifest.json` and has not been run against Supabase.


## 9. Proposal 0006 adversarial review (not applied; production issue not fixed)

Reviewed against PostgreSQL privilege semantics on a disposable local cluster. Findings that changed the proposal:

* The original script was not atomic. With `ON_ERROR_STOP` off, a failed preflight DO block did not stop the following `REVOKE`/`GRANT`. The change is now one DO block: any raise aborts that transaction before a privilege change is committed.
* `REVOKE INSERT ON table` removes both table-level and column-level INSERT. `PUBLIC` INSERT survives a revoke from the writer. Table ownership bypasses grants. Role membership allows `SET ROLE` even when the writer is `NOINHERIT`. A `SECURITY DEFINER` function the writer can execute is another path. The preflight now fails closed on each of these.
* `has_table_privilege(..., 'INSERT')` is false for column-only grants on PostgreSQL 15, so it does distinguish table-wide INSERT here. The preflight also requires a table-level ACL entry.
* Generated columns (`byte_count`) reject a non-DEFAULT insert even with privilege. The other server-assigned columns are not generated and rely on the missing privilege plus a default. The preflight fails if a server-assigned column is `NOT NULL`, not generated, and has no default.
* The application write paths do not use `INSERT ... RETURNING`. They rely on a later `SELECT`, which the existing `SELECT` grant covers.
* Rollback now restores the exact prior INSERT ACLs captured in `chrome_ai._proposal_0006_prior_insert_grants`, not a uniform table-wide assumption. A non-uniform prior state fails the preflight and is not rewritten.

### Live-schema discrepancy classification

| Item | Status | Basis |
|---|---|---|
| PostgreSQL 17.11, pgcrypto 1.3 | Verified | Read-only Supabase catalog review |
| Nine `chrome_ai` tables, RLS enabled and forced | Verified | Same review |
| Table-wide INSERT for the writer on the seven writable tables | Verified | Same review; effective privileges permit server-assigned columns |
| Live catalog differs from `expected_schema.json` | Verified | Same review |
| Exact live column lists, defaults, constraints, extra columns | Unknown | Session-pooler CLI not run |
| No PUBLIC INSERT, no writer ownership, no role membership, no writer-executable SECURITY DEFINER | Assumed from reconstructed migrations; not verified live | CLI not run |
| Reconstructed `0005` column grants match the application INSERT paths | Verified in code and offline tests | Not a claim about production |
| Production is compatible with this proposal | Not claimed | Preflight fails closed on drift; CLI not run |

The proposal is technically ready for a separately authorized staging rehearsal against a disposable copy of the catalog. It is not an applied fix and has not been run against Supabase.


## 10. Staging rehearsal (disposable PostgreSQL 17.11; not the production fingerprint)

Ran on a throwaway PostgreSQL **17.11** cluster (matching the catalog-review major/minor). No Supabase connection, no credential, no live grant change.

**Proven offline:**
- The six pinned migrations rebuild to the committed `expected_schema.json` fingerprint (`bd851f7a5c60dfb2...`). `diff-expected` returns identical. `verify-security` returns pass.
- `fingerprint`, `diff-expected` and `verify-security` refuse to run when `CHROME_AI_SCHEMA_DSN` is unset (exit 2). Against a disposable DSN they run read-only.
- Applying the *documented catalog-review difference* (table-wide INSERT on the seven writable tables) makes the fingerprint differ, makes `diff-expected` report `table_acl` drift, and makes `verify-security` flag `writer_can_set_server_assigned_column` for every server-assigned column. This simulated fingerprint is **not** the production fingerprint.
- On every writable table, naming a server-assigned column is rejected (`InsufficientPrivilege`, or `GeneratedAlways` for `byte_count`).

**Still requires a separately authorized read-only session-pooler login:**
- The live `fingerprint`, `diff-expected` and `verify-security` against project `pjwwdqlchncvhssbndwz`.
- Confirmation of the exact live column lists, defaults, constraints, PUBLIC grants, ownership, role membership and SECURITY DEFINER functions.

Review of disaster recovery, source lineage, audit anchors, scoring isolation and the frozen-model boundary found no demonstrated defect that this assignment should repair. Existing DR, anchor and frozen-model tests cover those paths. No scoring policy or frozen model was changed.

The copy-paste runbook for the separately authorized read-only inspection is `docs/LIVE_CATALOG_INSPECTION_RUNBOOK.md`. It has not been executed against the live project.
