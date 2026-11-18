# Private backup coverage and recovery

The existing private GitHub backup is an application-data export with 90-day artifact retention. It is not a full PostgreSQL backup, point-in-time recovery, or independent long-term storage. The existing disposable PostgreSQL restore drill validates application data only. No new destination or recurring workflow is activated by this package.

## Retain an existing verified backup

The retention helper is reused from the previously reviewed research integration candidate. It verifies the source, copies only the known backup files into a new mode-0700 directory with mode-0600 files, refuses overwrite or a nested destination, re-verifies the copy and compares file hashes. A successful local copy does **not** prove the destination is independently durable, encrypted, offsite or recoverable.

```sh
python -m chrome_ai.retain_private_backup \
  --source /PRIVATE/EXISTING/BACKUP \
  --destination /EXISTING/PRIVATE/VOLUME/NEW-UNUSED-BACKUP-DIR
```

Do not put backups, run evidence, observations, prediction values or their fingerprints in public repos, build logs or artifacts. A failed copy may leave a partial private directory; inspect it and choose a new unused directory rather than overwriting.

## Prove coverage for specific archive runs

First download the private backup and obtain the exact GitHub run metadata using `gh run view RUN_ID --json databaseId,event,status,conclusion,createdAt,updatedAt,workflowName`. Privately obtain each successful source-archive run's `archived_for_review` JSON result from that run's log. Save both in a private evidence file with mode 0600, shaped as:

```json
{
  "backup_run": {"databaseId": 100, "workflowName": "Chrome AI independent private app-data backup", "event": "schedule", "status": "completed", "conclusion": "success", "createdAt": "2026-11-18T19:30:00Z", "updatedAt": "2026-11-18T19:31:00Z"},
  "archives": [{"run": {"databaseId": 99, "workflowName": "Chrome AI permanent official-source archive", "event": "schedule", "status": "completed", "conclusion": "success", "createdAt": "2026-11-16T22:55:00Z", "updatedAt": "2026-11-16T22:56:00Z"}, "result": {"status": "archived_for_review", "failures": [], "archived": [{"capture_id": "<64-character-capture-id>", "sha256": "<64-character-source-sha256>"}]}}]
}
```

Replace the illustrative IDs, times, events and archive array with the **actual** run metadata and entire archive result; these placeholders are not real captures. Include every archive run whose coverage must be established. The program checks the backup's existing table and blob integrity, requires a completed successful archive before the backup snapshot, checks each expected capture identity and its referenced verified blob, and reports counts without printing hashes. It fails on absent records, failed/incomplete runs, mismatched identities, orphaned blobs and archives newer than the snapshot. The report says `schedule` or `workflow_dispatch`; a manual backup must never be called scheduled.

```sh
python -m chrome_ai.backup_coverage \
  --backup-dir /PRIVATE/EXISTING/BACKUP \
  --evidence-json /PRIVATE/EVIDENCE.json
```

Run metadata and results are operator-supplied evidence, not authenticated by this offline program. Compare the run IDs and events with GitHub's run pages and protect that evidence. A result covers only the supplied archive runs; it does not prove that no other captures exist, that an agency observation is approved or model-eligible, or that the destination is durable.

## Restore and destination decision

Use the existing `chrome-ai-restore-drill.yml` only with its isolated ephemeral PostgreSQL service. It automatically selects the latest successful backup at execution time; verify the selected run and restored capture count, and do not dispatch it while another backup can supersede the intended run. The drill does not reconstruct production roles, policies, triggers or a full database/PITR backup. Never restore blindly into production.

The one remaining external decision is an authorized **private, independently durable backup destination and its key custody/retention policy**. No destination is configured by these changes. The existing draft PR #17 offers an encrypted S3-compatible path and plan-only retention; it is not activated or verified against a live provider. Once an owner selects and authorizes a destination, independently review its current code and credentials scope, perform read-back and an isolated restore, and record actual retention and cost. Do not configure paid services or claim durability merely because an upload succeeded.
