# Independent encrypted offsite backup (issue #2)

Status: **implemented and tested offline; NOT active.** Nothing is uploaded anywhere until the principal makes the
decisions below. No credential, key, bucket name or account exists in this repository.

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
3. **Upload**: bundle first, sidecar last (a sidecar marks a complete copy) with the `aws` CLI against any S3-compatible
   endpoint. Credentials come only from environment variables.
4. **Read back**: the stored bundle is downloaded again, byte-compared, decrypted and run through the same offline verifier.
   An upload that cannot be read back and verified fails the job. This is the step that makes it a backup rather than a hope.
5. **Restore path**: `fetch-verify` downloads the newest complete copy, checks its digest, decrypts and verifies it. The
   monthly offsite rehearsal then feeds the result into `restore_drill` against the local disposable PostgreSQL service.
6. **Retention**: `plan-retention` prints which copies a grandfather-father-son policy would keep or prune (newest 4 always;
   everything for 35 days; one per week for 12 weeks; one per month for 24 months; one per year forever). It deletes
   nothing, by design: use bucket lifecycle rules and Object Lock instead of giving a CI credential delete rights.

Failures are explicit and actionable: wrong key (names the key ids, never the key), tampered or truncated bundle, stale
source, missing secrets (names the exact GitHub secret to create), provider errors (summarised, provider text is not copied).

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
   automation's GitHub token has no `workflow` scope and GitHub rejects pushes that touch `.github/workflows/`. To activate
   (a person with workflow permission, after review):
   `git mv infra/github/workflows-proposed/chrome-ai-offsite-backup.yml infra/github/workflows-proposed/chrome-ai-offsite-restore-drill.yml .github/workflows/`
   and replace `infra/github/chrome-ai-failure-only-alerts.proposed.yml` into `.github/workflows/chrome-ai-failure-only-alerts.yml`
   (fill in `<REVIEWED_COMMIT_SHA>`). On `main`, this repository's convention is a pinned launcher that checks out a reviewed commit SHA;
   convert the offsite workflows that way too, as was done for the existing backup and restore workflows.

## First activation checklist

- [ ] Bucket created with versioning (and Object Lock if available); restricted credential created.
- [ ] Key generated; stored in the password manager **and** the GitHub secret.
- [ ] Secrets and `CHROME_AI_OFFSITE_BACKUP_ENABLED=true` set.
- [ ] Run `Chrome AI offsite encrypted backup` manually: it must print `offsite_copy_stored_and_read_back_verified`.
- [ ] Run `Chrome AI offsite restore rehearsal` manually: `offsite_copy_fetched_and_verified`, then
      `disposable_postgres_app_data_restored_and_sha_verified`.
- [ ] Look at the bucket: one `.caib` and one `.json` per run; nothing readable in the `.caib`.
- [ ] Deliberately break something harmless (for example, run with a wrong bucket name once) and confirm the alert issue says what to do.
- [ ] Only then call the offsite backup active, and record the run URLs in issue #2.

## Not covered (be honest in any claim)

Application data only: not PITR, not Supabase roles/auth, not a full database image, and the restore drill recreates tables from
column metadata rather than the original DDL, triggers or policies. A true disaster-recovery claim additionally needs the Supabase
decision above and a rehearsal of recreating the project (schema, roles, RLS, append-only triggers) from the reference SQL.
