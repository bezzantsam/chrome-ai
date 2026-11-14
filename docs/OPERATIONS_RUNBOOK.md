# Chrome-AI operations runbook (alerts, backups, recovery)

Written for a person who has just received an alert and wants to know what to do. Every automated alert links here.

## How alerts reach you

| Layer | What it does | Needs an account? |
|---|---|---|
| 1. GitHub Issue (active) | One open issue per failing critical workflow or stale schedule. The body says what failed (workflow, run, failed job and step), why it matters, what to do now, what not to do, and how to confirm the fix. No repeats while it is open; closing it re-arms it. Whether it emails you depends on your GitHub notification settings (Watching: Issues for this repo). | no |
| 2. Optional webhook (off by default) | One short message per NEW incident to a URL you provide in the GitHub secret `CHROME_AI_ALERT_WEBHOOK_URL` (Slack/Discord/ntfy/Teams or any HTTPS endpoint). Contains workflow, first failed step and the run link only. https and public DNS names only, no redirects. A failing channel never blocks the GitHub issue. Test it: run the alerts workflow manually, which sends a test message. | **yes: principal decision** |
| 3. Optional dead-man's switch (off by default) | Backup and rehearsal jobs ping a heartbeat URL (`CHROME_AI_HEARTBEAT_URL_OFFSITE_BACKUP`, `CHROME_AI_HEARTBEAT_URL_OFFSITE_RESTORE`) at start, success and failure. An external monitor (for example healthchecks.io) alerts you if a ping does **not** arrive, which covers GitHub itself being down, schedules being disabled, or the watchdog failing. | **yes: principal decision** |

GitHub-only monitoring cannot detect GitHub-side outages. Layer 3 is the only layer that can.

## What each alert means and the first thing to do

Alerts name the workflow. The same text is generated from `RUNBOOKS` in `chrome_ai/pipeline_alerts.py`; this table is the short form.

| Alert for workflow | Likely meaning | First action |
|---|---|---|
| Scheduled private shadow issuance | Model verification or a dated forecast issuance failed. A missed date cannot be repaired later. | Read the first red step. Infrastructure error: re-run once. Model or ledger verification error: **stop**, run the health report, compare the model SHA and the 31 original rows. |
| Permanent official-source archive | A source family could not be captured. | Re-run once later. A format-change error means the source changed: review it, do not loosen the parser. |
| 2027 WDFW outcome evaluator | Staging or scoring guard fired or infrastructure failed. | Leave guards fired; review the source change. Re-run once only for infrastructure errors. |
| Private portfolio health dashboard | The weekly integrity report did not complete. | An integrity gate means incident: compare the private backup with the ledger before re-running. |
| Independent private app-data backup | The weekly verified export failed. The newest copy is aging; artifacts expire after 90 days. | Check Supabase is not paused and the secret exists; run the workflow manually after fixing. |
| Disposable PostgreSQL restore rehearsal | The latest backup could not be restored in a throwaway database. | Take a fresh backup first, then re-run. Do not trust the older backup until the rehearsal passes. |
| Offsite encrypted backup | No fresh independent copy. | Read the failing step: missing secret (principal decision), stale primary backup (run it first), upload or read-back failure (check bucket, endpoint, credential expiry), wrong key (find the original key). |
| Offsite restore rehearsal | The offsite copy was not proven restorable. | Wrong key or authentication failure: recover the original key from the password manager before anything else. |
| "has not succeeded recently" | GitHub has not recorded a successful scheduled run in time. | Check the schedule still fires (GitHub disables schedules after 60 days of repository inactivity), re-enable, press **Run workflow**. |

## Reading an alert: failed, stale, or merely not activated

- **One open issue per incident** (key `failure:<workflow file>` or `stale:<workflow file>`). A repeat failure updates that
  issue's tracking block and adds at most a few short comments; it never opens a second issue. Close the issue after a green run.
- **`NOT ACTIVATED (informational, not a failure)`** appears in a job log when the offsite switch
  (`CHROME_AI_OFFSITE_BACKUP_ENABLED`) is not `true`. It is not an incident and nothing needs fixing; see `docs/ACTIVATION_CHECKLIST.md`.
- **Activation incomplete**: the switch is `true` but a required secret is missing. This **is** an incident; the issue names the secret.
- **Offsite stranded objects / partial copy**: a `.caib` without its `.json` sidecar is not a copy. Re-run the backup; do not hand-delete anything while a restore may be needed.
- Restore from the offsite copy: `fetch-verify` (add `--fallback-older 2` if the newest copy is corrupt or partial; never for a wrong key).

## Things nobody should do during an incident

- Edit, delete or re-insert ledger rows, model bytes or source captures. They are immutable evidence.
- Back-date or re-issue a forecast, or backfill a missed day. A missed day is logged as missed.
- Treat closed, unsampled or missing dates as zero catch.
- Paste a database URL, token, webhook URL or the offsite encryption key into an issue, PR, comment or chat.
- Disable a failing workflow so the alert disappears.

## Recovery scenarios

**Supabase project lost or corrupted (application data).**
1. Do not write to anything. Pick the newest verified copy: first the offsite copy (`python -m chrome_ai.offsite_backup fetch-verify` with the offsite secrets in a trusted environment), otherwise the newest `chrome-ai-cloud-backup-*` artifact.
2. Verify offline: `python -m chrome_ai.private_cloud_backup --verify-dir <dir>`; confirm 9 tables, 31 original forecasts, and the frozen model SHA.
3. Rebuild the schema from `infra/sql/chrome_ai_private_ledger_reference.sql` in a **new** project (roles, forced RLS, append-only triggers), then import rows from the verified export. The restore drill proves the data side only; the schema side is a manual, reviewed step. Never point the drill at a production database.

**Offsite key lost.** Offsite copies are unrecoverable by design. The GitHub artifacts (90 days) remain; take a new backup, generate a new key, and store it in two places this time.

**GitHub repository or artifacts lost.** The offsite copy plus its key is the recovery path. This is why the offsite copy is independent of GitHub.

## Verification cadence

| Check | Cadence | Where |
|---|---|---|
| Verified app-data export | weekly (Sun) | `chrome-ai-private-backup.yml` |
| Offsite sealed copy + read-back | weekly (Mon) | `chrome-ai-offsite-backup.yml` (inactive in `infra/github/workflows-proposed/` until moved per `docs/ACTIVATION_CHECKLIST.md` and enabled) |
| Restore rehearsal from artifact | monthly (2nd) | `chrome-ai-restore-drill.yml` |
| Restore rehearsal from offsite copy | monthly (3rd) | `chrome-ai-offsite-restore-drill.yml` (inactive in `infra/github/workflows-proposed/` until moved per `docs/ACTIVATION_CHECKLIST.md` and enabled) |
| Freshness watchdog | weekly | `chrome-ai-failure-only-alerts.yml` (proposed update in `infra/github/`) |
| Real manual drill of alert routing | after any change, and quarterly | run the alerts workflow manually |
