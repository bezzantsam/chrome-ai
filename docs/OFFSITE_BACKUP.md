# Independent encrypted offsite backup (issue #2)

Status: **implemented, hardened and tested offline (including a full backup -> encrypted upload -> download -> decrypt ->
restore-into-PostgreSQL rehearsal against local fakes); NOT active.** Nothing is uploaded anywhere until the principal makes
the decisions below. No credential, key, bucket name or account exists in this repository. The step-by-step activation,
bucket policy, key custody, first-run verification and rollback are in **`docs/ACTIVATION_CHECKLIST.md`**.

## What exists today versus what this adds

| Copy | Where | Retention | Independent of | Restore proven |
|---|---|---|---|---|
| Live ledger | Supabase (Free) | database lifetime | - | n/a |
| Weekly verified export | private GitHub Actions artifact | **90 days** | Supabase | monthly disposable-Postgres rehearsal |
| **Offsite encrypted copy (new)** | **S3-compatible bucket at another provider** | policy below, long-term | Supabase **and** GitHub | monthly offsite restore rehearsal (new) |

The offsite copy is sealed **before** it leaves GitHub with AES-256-GCM. The bucket provider only ever holds ciphertext
plus a small sidecar (row counts, digests, key id; no data, no secrets).

## How it works (all in `chrome_ai/offsite_backup.py`)

1. **Source**: the newest successful `Chrome AI independent private app-data backup` artifact is downloaded by the offsite
   workflow (which has *no* Supabase credential) and re-verified offline with `private_cloud_backup --verify-dir`. A primary
   backup older than 9 days is refused, so a stalled primary backup is never masked by copying an old one.
2. **Seal**: only the eleven reviewed files are packed into a deterministic tar and sealed with AES-256-GCM. The header
   (format, key id, manifest SHA-256) is authenticated, so a bundle cannot be re-labelled.
3. **Upload**: bundle first, sidecar **last**. The sidecar is the atomic commit marker: a bundle without a sidecar, or a
   sidecar whose recorded size differs from the listing, is a *partial* copy and is never trusted, restored from or counted.
   Upload goes through the `aws` CLI (`s3 cp` only) against any S3-compatible endpoint; transient errors are retried 3 times,
   permanent ones (bad credential, no such bucket, access denied) fail at once with an allowlisted, human-readable code.
   Credentials and the endpoint travel only in the child process environment (never argv, never logs); the bucket name only
   appears inside `s3://` URIs.
4. **Read back**: the stored bundle is downloaded again, byte-compared, decrypted and run through the same offline verifier.
   An upload that cannot be read back and verified fails the job. This is the step that makes it a backup rather than a hope.
5. **Restore path**: `fetch-verify` downloads the newest complete copy, checks its digest, decrypts and verifies it.
   `--name` restores a specific copy; `--fallback-older N` steps back at most N complete copies only when the newer one is
   corrupt, partial or unreadable (never for a wrong key or a stale copy, which older copies cannot fix). The
   monthly offsite rehearsal then feeds the result into `restore_drill` against the local disposable PostgreSQL service.
6. **Retention**: `plan-retention` prints which copies a grandfather-father-son policy would keep or prune (newest 4 always;
   everything for 35 days; one per week for 12 weeks; one per month for 24 months; one per year forever). It is **plan-only**:
   the module cannot delete (an allowlist of aws verbs excludes delete, rm, lifecycle and object-lock writes, and a test
   enforces it), by design: use bucket lifecycle rules and Object Lock instead of giving a CI credential delete rights.
   Safeguards: the newest 4 copies and the newest *verified* copy are never proposed for pruning; **nothing** is proposed if no
   verified copy is named (`--verified-from-result`), if it is missing from the listing, or if the newest copy is older than
   10 days (a broken pipeline must not thin out the last good copies). With Object Lock the plan shows when each candidate
   becomes deletable. `bucket-posture` reports versioning and Object Lock read-only.

## Failure handling (what was audited and tested)

| Situation | Behaviour |
|---|---|
| Missing/empty key, bucket, credentials, malformed endpoint | one error naming every missing secret; nothing is started, nothing partial is uploaded |
| Bucket over plain `http://` | refused (only the tests' loopback switch allows it; no workflow sets it) |
| Upload interrupted after the bundle | no sidecar, so the copy does not exist; the next run reports `stranded_objects`; a failed upload is a failed job |
| Sidecar present but bundle size differs / truncated bundle | `partial` or `corrupt`, rejected before decryption |
| Flipped ciphertext or header byte, renamed bundle, hostile sidecar | AES-GCM authentication (header is AAD) or digest check fails: `corrupt` |
| Wrong key | `wrong_key` naming both key ids (fingerprints, never the key) |
| Stale primary backup (> 9 days) or stale newest offsite copy | `stale`, no upload of an old copy |
| Future-dated or edited sidecar timestamps | age is taken from the authenticated manifest, not the editable sidecar |
| Secret leakage | sentinel-secret tests assert key, access keys, endpoint and webhook/heartbeat URLs never appear in stdout, stderr, exceptions, argv, issue bodies or comments |

## Tests

- `tests/test_offsite_backup.py`, `tests/test_offsite_hardening.py`: unit and fuzz tests (fake aws, hostile inputs, retention invariants over 300 random histories).
- `tests/test_alert_states.py`, `tests/test_pipeline_alerts_actionable.py`, `tests/test_pipeline_alerts.py`: alert states and deduplication.
- `tests/test_workflow_hardening.py`, `tests/test_ops_workflows.py`: static workflow audit (permissions, SHA pins, triggers, no expressions in shell, concurrency, hashes, activation gates).
- `tests/test_offsite_integration.py`: **end-to-end rehearsal** with a real throwaway PostgreSQL (initdb in a temp dir, loopback only), the real exporter, real sealing, and either a fake `aws` CLI or the real `aws` CLI against a local moto server. It verifies row counts, per-table checksums and schema equality after restore. It **skips cleanly** when PostgreSQL server binaries are not found
  and fails instead when `CHROME_AI_REQUIRE_INTEGRATION=1`. Locations: `CHROME_AI_TEST_PG_BIN` (directory with `initdb`, `pg_ctl`, `postgres`),
  `CHROME_AI_TEST_TOOLS_DIRS` (directories holding `aws` and `moto_server`); the default search includes `/usr/lib/postgresql/*/bin`, which exists on GitHub's Ubuntu runners.

Failures are explicit and actionable: wrong key (names the key ids, never the key), tampered or truncated bundle, stale
source, missing secrets (names the exact GitHub secret to create), provider errors (summarised, provider text is not copied).

## Alerts: "not activated" is not "failed"

| State | Meaning | Result |
|---|---|---|
| Not activated | `CHROME_AI_OFFSITE_BACKUP_ENABLED` is not `true` | informational `NOT ACTIVATED`; **no incident**; the weekly freshness check does not expect the workflow |
| Activated, failing | the variable is `true` and the run failed (including "activation incomplete": a secret is missing) | **one** open issue per incident key (`failure:<workflow file>`); repeats update a tracking block and add at most a few comments |
| Activated, stale | the variable is `true` and no successful run within 12 days (backup) / 40 days (rehearsal), including never run | **one** open issue per key (`stale:<workflow file>`) |

Issues contain workflow and step names, the run link and next steps only; never values.

## Principal decisions required (these need an account, billing or a secret; none was made or faked)

1. **Destination provider.** Any S3-compatible bucket works. Examples: Cloudflare R2, Backblaze B2, AWS S3, Wasabi.
   Pick one, create a **dedicated private bucket**, and choose its region. A small bucket (roughly 0.3 MB per weekly copy
   today) should cost cents per month, but confirm the provider's pricing, egress and minimum-retention rules.
2. **Immutability.** Enable bucket **versioning** and, where offered, **Object Lock (compliance or governance mode)** with a
   retention period of at least 90 days. Create a credential that can only `PutObject`/`GetObject`/`ListBucket` on this
   bucket and cannot delete or change lifecycle. Without this, a compromised CI secret could erase the offsite copies.
3. **Encryption key custody.** Generate once with `python -m chrome_ai.offsite_backup generate-key`. Store it **both** in
   the GitHub secret `CHROME_AI_OFFSITE_BACKUP_KEY` and in an offline password manager (or printed, in a safe). If the key is lost, every
   offsite copy is unrecoverable. Never rotate by overwriting: add a new key for new copies and keep the old one for old copies.
4. **Secrets and variables to create** (names only; values are yours):
   - Secrets: `CHROME_AI_OFFSITE_BACKUP_KEY`, `CHROME_AI_OFFSITE_S3_BUCKET`, `CHROME_AI_OFFSITE_S3_ACCESS_KEY_ID`,
     `CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY`, and `CHROME_AI_OFFSITE_S3_ENDPOINT` (an `https://` host, needed for R2/B2/MinIO; leave unset for AWS S3).
   - Optional variable `CHROME_AI_OFFSITE_S3_REGION` (default `auto`).
   - Then set the variable **`CHROME_AI_OFFSITE_BACKUP_ENABLED=true`**. Until then both new workflows are skipped and the
     freshness watchdog does not expect them, so nothing alerts about an unconfigured account.
5. **Supabase-level recovery (PITR, roles, DDL).** The application-data export does **not** replace point-in-time recovery.
   Supabase PITR needs a paid plan. Decide whether the portfolio justifies it; until then the restore guarantee is
   "application data as of the last weekly export", and the schema/roles/RLS are reproducible only from the reference SQL.
6. **Workflow activation.** The two new workflows are stored **inactive** in `infra/github/workflows-proposed/` because the
   automation's GitHub token has no `workflow` scope and GitHub rejects pushes that touch `.github/workflows/`. The exact
   `git mv` commands (including replacing the alerts workflow and filling in `<REVIEWED_COMMIT_SHA>`) are in
   `docs/ACTIVATION_CHECKLIST.md`, section 4. Third-party actions are pinned to full commit SHAs
   (`infra/github/action-pins.json`, checked against upstream tags by `infra/github/verify_pins.py`) and Python dependencies
   are installed with `--require-hashes` from `infra/github/requirements-offsite.lock`.

## First activation checklist

See `docs/ACTIVATION_CHECKLIST.md` (ordered steps, first-run verification, rollback).

## Not covered (be honest in any claim)

Application data only: not PITR, not Supabase roles/auth, not a full database image, and the restore drill recreates tables from
column metadata rather than the original DDL, triggers or policies. A true disaster-recovery claim additionally needs the Supabase
decision above and a rehearsal of recreating the project (schema, roles, RLS, append-only triggers) from the reference SQL.
