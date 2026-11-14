# Disaster recovery of the 2027 ledger: rehearsed procedure and proof

Scope: total loss of the Supabase project (or its pause/deletion). Survivors by design: the **encrypted Object-Lock bucket**, the
**`ledger-anchors` git branch** (plus any witness commit / pinned public key kept elsewhere), the **backup key**, and the git repository.
Nothing here touches cloud: the rehearsal is `tests/test_dr_rehearsal.py` (local PostgreSQL + moto/fake S3, 49 tests).

## Procedure (every step is automated and fails closed)

```bash
# 0. an EMPTY PostgreSQL you control (new Supabase project or local). Rebuild the pinned schema (disposable-name guard applies to apply only):
CHROME_AI_SCHEMA_DSN=... python -m chrome_ai.ledger_schema apply
# 1. fetch the newest complete encrypted copy, decrypt and verify it (PR #17). Never falls back silently:
CHROME_AI_OFFSITE_* (bucket, endpoint, key, credentials) python -m chrome_ai.offsite_backup fetch-verify --work-dir W
# 2. load it into the real schema in ONE transaction; rows must re-hash to the backup's digests or everything rolls back
CHROME_AI_RESTORE_DSN=... python -m chrome_ai.ledger_restore restore --bundle-dir W/restored
# 3. prove it: digests, full ledger audit, anchor chain (+ signature, + witness commit), schema fingerprint, security posture
CHROME_AI_RESTORE_DSN=... python -m chrome_ai.ledger_restore verify --bundle-dir W/restored \
    --anchors-repo <clone of the ledger-anchors branch> --as-of <YYYY-MM-DD> --public-key <pinned key> --expect-commit <witness commit>
```

**Accept the recovery only if step 3 prints `"status": "pass"`.** A `fail` with `anchor_check_failed` / `history_deleted_since_anchor`
means the copy you restored is **older than what was anchored** (a rollback): look for a newer copy before resuming anything. Without
anchors (`anchors_missing`) the recovered ledger is *never* accepted. After acceptance, the application role must be created with a
real password by the owner (the migrations create it NOLOGIN) and the schema compared (`diff-expected`).

## What the rehearsal proves (both fake-CLI S3 and moto with Object Lock)

Synthetic 2027 season, seeded in two stages (backup+anchor after 10 issuances, then the full season with same-day revised NOAA
vintages, revised WDFW counts, a retracted day, an outage page and two stored evaluations). The database is **dropped**, every local
bundle and work directory is **deleted**, and the ledger is rebuilt from the bucket, key and anchor repository only. Then:

* all 9 tables match **row-for-row** (independent MD5 digest over every row, not the exporter's), including original timestamps and the original `project_identity` row;
* issuances, accepted observations, captures, the audit result, the hash-chain head, the **revision report** (by `report_sha256`), the **scoring replay** (full outcome hash, MAE values) and both stored evaluation snapshots equal the pre-disaster values;
* the recovered database is append-only and least-privilege again, and keeps accepting new vintages that still extend the anchored chain;
* the schema fingerprint equals the pinned one; the CLI path works.

Hostile cases (each must fail, and does): **missing key** (nothing downloaded or restored); **wrong key** (`wrong_key`); **corrupted** and
**truncated** offsite copy (refused, bucket healed afterwards); **rollback** (newest copy damaged, recovery falls back to the older
valid copy: the restore itself succeeds but the anchors report `history_deleted_since_anchor`, so recovery is **not accepted**);
**no anchors**, **deleted anchor files**, **forged anchors under another key**; **incomplete restore** (crash mid-load leaves the database
empty and the retry succeeds; missing/truncated/bit-flipped bundle tables; non-empty target; a schema with an extra column; rows
deleted by hand are reported against the backup digest); an **owner who disables the trigger and edits a forecast**, or inserts a
back-dated vintage (detected by the audit and by every anchor); a backup exported in a **non-UTC session** (refused loudly).

## Findings fixed by the rehearsal
1. Restoring left the rebuild's own `project_identity` row (with a rebuild timestamp) in place, so the identity table could never match the backup. The restore now replaces it inside the same transaction (trigger re-enabled before commit).
2. Backup digests include each timestamp's rendered UTC offset, so an export depended on the role's `TimeZone`. The exporter now pins `set local time zone 'UTC'` (inside its read-only repeatable-read transaction).

## Limits (not proven)
* A real Supabase project, the real pooler, real S3/R2/B2 Object Lock semantics and real latency were not used.
* **Only the newest anchor is lost?** Deleting only the **latest** anchor leaves a valid shorter chain; a ledger that merely grew still extends it. Only a **witness commit** pinned outside GitHub (`--expect-commit`) detects it (tested). Owner must record witness commits.
* Anchors prove append-only consistency *since the anchor*; edits made before the first anchor or between anchors are not detectable. The weekly cadence bounds the window; the backup cadence bounds data loss (RPO = time since last verified offsite copy, up to the backup schedule: nothing newer than the last copy can be recovered).
* The backup key is a single point of failure: lose it and the offsite copies are unreadable. Escrow is an owner decision (see the checklist).
* Server acceptance time is the database clock; a restored ledger keeps the original timestamps, it cannot re-prove them.
* RTO was not measured on production-sized data (the rehearsal restores a few thousand rows in seconds).
