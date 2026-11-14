# Chrome-AI independent private backup & fail-only monitoring

> Follow-up (issue #2): an encrypted, read-back-verified **offsite copy**, actionable alert text, optional external routing and a
> dead-man's switch are described in `docs/OFFSITE_BACKUP.md` and `docs/OPERATIONS_RUNBOOK.md`. They are implemented and tested offline,
> and stay disabled until the principal chooses a destination and creates the named secrets.

As of November 13, 2026, this work is staged in PR #7. It uses the **existing** scoped `CHROME_AI_FORECAST_DATABASE_URL` GitHub Actions Secret, without any local credential setup.

## 1. What is backed up

Every `chrome_ai` application table in Supabase, including:

- `project_identity`, `model_versions`, original byte-perfect frozen `private_artifacts`
- `source_blobs` and `source_captures` for official WDFW, ODFW and NOAA evidence
- Immutable `forecast_issuances` and `forecast_predictions`
- `wdfw_2027_daily_candidates` and `provisional_2027_evaluation_snapshots` (currently empty)

The backup is generated from a PostgreSQL **REPEATABLE READ / READ ONLY** transaction for one internally consistent snapshot; no INSERT, UPDATE, DELETE, retraining, or model promotion is permitted.

On every run, the exporter rejects:

- Different Supabase project identity or unauthorized DB role
- Original model SHA mismatch, absent original data, or any of the 31 original forecasts missing
- Source blob bytes or forecast artifact bytes that fail their own SHA-256 checks
- Missing, renamed, or added app tables not included in the explicit backup inventory
- Missing forced RLS in the schema metadata
- Oversized export rather than publishing a partial backup

It writes nine gzip-compressed, typed JSONL tables plus `schema.json` (column definitions, constraints, RLS policies) and `manifest.json` (row counts, hashes, schema digest and original model identity). The entire directory is immediately reread and independently SHA/size/count verified. The original WDFW/NOAA/model file bytes are preserved as base64 text in their original table records.

**Important limitations:** This is an application-level export, **not** Supabase's full PostgreSQL instance, roles, auth, point-in-time recovery (PITR), DDL restore, or a tested one-click database restore. GitHub Actions private artifacts are a **separate provider copy from Supabase**, but are held by GitHub, not on offline media. They expire after **90 days** and will be deleted if the repository/artifact is removed. Future long-term archival requires separate cold storage, a true restore rehearsal, and possibly encrypted cross-provider copies. GitHub repository access controls remain critical.

### How to retrieve and verify, only if needed

Go to **GitHub → bezzantsam/chrome-ai → Actions → Chrome AI independent private app-data backup → latest successful run → Artifacts**, download `chrome-ai-cloud-backup-...` and unzip it to a private local folder. To verify the original snapshot offline:

```bash
python -m chrome_ai.private_cloud_backup --verify-dir /path/to/unzipped/backup
```

This verifier requires no database secret. **Do not upload a raw backup to a public repository**; it contains original raw source and frozen model bytes.

## 2. Failure-only issues and stale-job monitoring

A separate trusted GitHub Actions workflow watches the following critical workflow *failures on `main`*:

- Frozen forecast model verification/scheduled issuance
- Official raw source archiving
- WDFW 2027 scoring/QA
- Private portfolio health reporting
- Private app-data backups

One **open GitHub Issue** is created per failing workflow. Repeated failures while the issue remains open do **not** create repeat alerts, comments, or routine updates. Closing the issue re-arms alerts for a fresh incident.

Weekly watchdog checks lack of successful runs for only four currently expected schedules:

- Frozen-model cloud health preflight: 3 days
- Official source archive: 12 days
- Portfolio health dashboard: 12 days
- Private backup: 12 days

The outcome evaluator is not flagged as stale before the 2027 season; it still creates an issue if its workflow fails during processing. Workflow issues can be seen in the repository **Issues** tab. Whether GitHub sends an email/push notification depends on your GitHub account notification settings. The watchdog never sends routine “all good” notices.

No failure detector is infallible: GitHub itself, its Actions service, token authorization, issue permissions and schedules are external dependencies. For independent enterprise-grade monitoring, deploy a separate provider heartbeat later.

## 3. Deployment/verification gate

Do not call this feature “active” until the exact SHA-pinned private backup workflow has executed successfully and the GitHub artifact exists. Verify that:

- The generated backup includes all nine app tables and is internally SHA verified
- Supabase original counts are still 31 forecasts, 1 issuance, 4 model/issuance artifacts and 0 premature 2027 outcome records
- A later confirmed alert creates one GitHub Issue for a genuine failing workflow without repetitive duplicates

Fail-closed safety checks intentionally prevent routine “success” from hiding missing or altered evidence.
