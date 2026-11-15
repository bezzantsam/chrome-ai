# Offsite backup: activation checklist (issue #2, PR #17)

Everything in this package is **inactive** until a person completes this list. Nothing here creates an account, configures
paid storage, or schedules a job on its own. Steps marked **(you)** need your account, money or a secret; none was made,
guessed or faked. Names below are the only identifiers needed; values are yours alone and never go into a repo, issue,
comment, PR or chat.

Three independent switches keep the workflows off until you decide, in this order of strength:

1. the files are not in `.github/workflows/` (GitHub never runs them);
2. the job condition requires the repository variable `CHROME_AI_OFFSITE_BACKUP_ENABLED == 'true'` in the private repo;
3. an in-job guard (`python -m chrome_ai.pipeline_alerts --activation-guard ...`) re-checks the same variable and
   gates every later step, so a careless edit that deletes the job condition still leaves a workflow that does nothing.

Not activated is reported as `NOT ACTIVATED (informational, not a failure)` and **never** opens an incident. Once the variable
is `true`, a missing secret, a failed upload or a stale backup is a real failure incident (one open issue per incident).

## 0. Before you start (you)

- [ ] Read the "Principal decisions" in `docs/OFFSITE_BACKUP.md` (provider, cost, Supabase PITR) and decide.
- [ ] Merge PR #17 and its base branch (`feature/chinook-only-restore-drill`) to `main` (a person; the automation does not merge). The offsite code and
      `infra/github/requirements-offsite.lock` must be on `main` before the workflows run, because workflows run from `main`.

## 1. Create the destination (you)

- [ ] A **dedicated private** bucket at an S3-compatible provider (R2, B2, AWS S3, Wasabi, MinIO). Block all public access.
- [ ] **Versioning on.** If the provider supports it, **Object Lock on** (enabled at bucket creation; it cannot be added
      to most providers later) with a *default retention* of **at least 90 days**. Governance mode is a reasonable start;
      compliance mode cannot be shortened by anyone, including you, so choose it only deliberately.
- [ ] A dedicated access key for this job only, with the policy below.

### Minimal bucket policy (S3 IAM-style; adapt the syntax for R2/B2/Wasabi)

Replace `BUCKET` with your bucket name. The prefix is fixed by the code (`chrome-ai/appdata-backups/`).
**There is intentionally no `s3:DeleteObject`, `s3:DeleteObjectVersion`, `s3:PutLifecycleConfiguration`,
`s3:PutBucketVersioning`, `s3:PutObjectRetention`, `s3:BypassGovernanceRetention` or any `s3:Put*Bucket*` action.**
The code cannot delete either (a verb allowlist plus tests), so a stolen CI credential cannot erase history.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListOnlyThePrefix",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::BUCKET",
      "Condition": { "StringLike": { "s3:prefix": ["chrome-ai/appdata-backups/*", "chrome-ai/appdata-backups/"] } }
    },
    {
      "Sid": "PutAndGetOnlyThePrefix",
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": "arn:aws:s3:::BUCKET/chrome-ai/appdata-backups/*"
    },
    {
      "Sid": "OptionalReadOnlyPosture",
      "Effect": "Allow",
      "Action": ["s3:GetBucketVersioning", "s3:GetObjectLockConfiguration"],
      "Resource": "arn:aws:s3:::BUCKET"
    }
  ]
}
```

`OptionalReadOnlyPosture` only powers the report line "versioning/Object Lock state"; if the provider refuses those calls
the job still succeeds and the report says the posture is unknown. With Object Lock, the default retention applies to every
new object automatically, so the credential needs no retention permission. Pruning old copies is done **by you**
(bucket lifecycle expiry that respects the lock, or by hand with an admin credential); `plan-retention` only prints a plan.

Versioning guidance: keep it on so an overwritten or "deleted" object stays recoverable; object names are unique
(timestamp plus digest prefix), so the job never overwrites. Add a lifecycle rule that expires **noncurrent** versions
after at least your Object Lock period, and aborts incomplete multipart uploads after 7 days (cost hygiene; unfinished
uploads are never treated as copies: a bundle is only complete when its sidecar exists and sizes match).

## 2. Recovery key (you): independent of GitHub and of the bucket

The key is the only thing that can open an offsite copy. If GitHub and your key store both fail, the data is gone.

**Generate** (on a trusted machine, not in a CI log):

```bash
python -m chrome_ai.offsite_backup generate-key
```

It prints a 256-bit key (base64) on stdout. Copy it directly into the stores below; do not paste it into chat, an issue,
a shell history you share, or a screenshot.

**Store it in two independent places**, neither of which is GitHub:

1. an offline-capable password manager entry (title: "Chrome AI offsite recovery key", noting the key id that every publish result and
   sidecar prints, a short fingerprint, so you can match key to copy), and
2. a physical or encrypted offline copy in a different location (a printed sheet in a safe, or an encrypted USB drive
   held somewhere else). GitHub's secret store is a *third* copy and does not count: secrets cannot be read back.

**Then** add it as the GitHub secret `CHROME_AI_OFFSITE_BACKUP_KEY` (section 3).

**Test-restore cadence:** the monthly offsite restore rehearsal proves the *GitHub* copy of the key works. Twice a year
(and after any change of password manager or safe), prove the *independent* copies work: on a clean machine, with only
the key from the offline store and a read-only credential, run

```bash
CHROME_AI_OFFSITE_BACKUP_KEY=... CHROME_AI_OFFSITE_S3_BUCKET=... AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
  python -m chrome_ai.offsite_backup fetch-verify --work-dir /tmp/offsite-restore-test
```

It must print `offsite_copy_fetched_and_verified`. Record the date; delete `/tmp/offsite-restore-test` afterwards.

**Rotation** (yearly, or immediately if the key may have leaked): never overwrite the old key. (a) generate a new key,
(b) store it in both offline places **first**, (c) replace the GitHub secret, (d) keep the old key, labelled with the
date range of the copies it protects, for as long as any copy sealed with it exists (each copy's sidecar names the key id;
a wrong-key failure lists the ids so you can find the right one), (e) run a manual backup, then `fetch-verify`.
Old copies are not re-encrypted automatically; to retire an old key, re-seal them from a verified restore, then let them expire.

**Loss consequences:** without the key every offsite copy is permanently unreadable (that is the point of client-side
encryption; no one, including the provider and this project, can recover it). The 90-day GitHub artifacts and Supabase
remain; take a new backup, generate a new key, store it in two places this time. If the key leaks: treat copies sealed
with it as exposed, rotate now, and consider whether the data in them (app data, no credentials) requires disclosure.

## 3. Secrets and variables (you)

Repository **secrets** (Settings > Secrets and variables > Actions > Secrets). Names only:

| Name | Required | Value |
|---|---|---|
| `CHROME_AI_OFFSITE_BACKUP_KEY` | yes | the key from `generate-key` |
| `CHROME_AI_OFFSITE_S3_BUCKET` | yes | bucket name only (not a URL) |
| `CHROME_AI_OFFSITE_S3_ACCESS_KEY_ID` | yes | the restricted access key id |
| `CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY` | yes | its secret |
| `CHROME_AI_OFFSITE_S3_ENDPOINT` | R2/B2/MinIO/Wasabi | `https://...` host; leave **unset** for AWS S3 |
| `CHROME_AI_HEARTBEAT_URL_OFFSITE_BACKUP`, `CHROME_AI_HEARTBEAT_URL_OFFSITE_RESTORE` | optional | dead-man's-switch ping URLs |
| `CHROME_AI_ALERT_WEBHOOK_URL` | optional | extra notification channel (the GitHub issue is the primary alert) |

Repository **variables** (same page, Variables tab):

| Name | Value |
|---|---|
| `CHROME_AI_OFFSITE_S3_REGION` | optional; default `auto` |
| `CHROME_AI_OFFSITE_BACKUP_ENABLED` | **set last**, to exactly `true` (case-insensitive); anything else, or unset, keeps everything off |

## 4. Move the files (a person with workflow permission)

The automation's token has no `workflow` scope and GitHub rejects pushes that touch `.github/workflows/`, so the files
ship in `infra/github/`. After the PR is merged, on a fresh branch from `main`:

```bash
git mv infra/github/workflows-proposed/chrome-ai-offsite-backup.yml       .github/workflows/chrome-ai-offsite-backup.yml
git mv infra/github/workflows-proposed/chrome-ai-offsite-restore-drill.yml .github/workflows/chrome-ai-offsite-restore-drill.yml
git mv -f infra/github/chrome-ai-failure-only-alerts.proposed.yml          .github/workflows/chrome-ai-failure-only-alerts.yml
```

- A fourth, independent file, `.github/workflows/chrome-ai-integration.yml`, is the CI job that turns every integration skip into a failure. It is on this branch and an earlier PR #23 head passed on GitHub with `CHROME_AI_REQUIRE_INTEGRATION=1`. See `docs/CI_REQUIRED_INTEGRATION.md`. Making `integration (3.11)` and `integration (3.12)` required checks is a separate branch-protection step and is not done here. The two offsite workflows above previously failed to parse as YAML (`--only-binary=:all: -r`); that is fixed and guarded by a test, but neither of them has run on GitHub yet.
- The third command **replaces** the existing alerts workflow with the version that knows about activation states and
  deduplication. Before committing it, replace every `<REVIEWED_COMMIT_SHA>` with the full SHA of the merge commit that
  contains `chrome_ai/pipeline_alerts.py` from PR #17 (`git rev-parse HEAD` on `main` after the merge).
- **Do not move** `infra/github/requirements-offsite.lock`, `requirements-offsite.in`, `action-pins.json` or
  `verify_pins.py`: the workflows and tests read them at that path.
- Before committing, run `python infra/github/verify_pins.py` (needs `gh` auth; read-only) to re-confirm every pinned
  action SHA still matches its upstream tag, and `python -m pytest tests/test_workflow_hardening.py tests/test_ops_workflows.py -q`
  (these tests accept the files in either location).
- Open a PR for the move so CI runs; merge it. The workflows are still **off** because the variable is not set.
- Until you complete section 5 the weekly freshness check does not expect these workflows.

## 5. First run: do it in this order (you)

1. [ ] Confirm `CHROME_AI_OFFSITE_BACKUP_ENABLED` is **unset**. Run `Chrome AI offsite encrypted backup` manually
       (Actions > Run workflow). Expected: the job is **skipped** by its condition (gate 2), the run is not red, and **no
       issue is opened**. This proves the safe default on the real runner. (The in-job guard, which prints `NOT ACTIVATED
       (informational, not a failure)` and skips every later step, is the second layer; it is proven by tests and only
       shows up if the job condition is ever removed.)
2. [ ] Make sure a green `Chrome AI independent private app-data backup` run exists within the last 9 days (run it if not).
3. [ ] Set the variable `CHROME_AI_OFFSITE_BACKUP_ENABLED=true`, **then immediately** run `Chrome AI offsite encrypted
       backup` manually. (The weekly freshness check treats an activated workflow that has never run as stale, so do not wait.)
4. [ ] Expected log lines: `offsite_backup_configured`, then `offsite_copy_stored_and_read_back_verified` with the bundle
       name, key id, complete-copy count, `stranded_objects` (should be empty) and the bucket posture (versioning/Object
       Lock), then a report-only retention plan (with one copy it keeps everything and prunes nothing; it deletes nothing, ever).
5. [ ] Look at the bucket: under `chrome-ai/appdata-backups/` exactly one `.caib` and one `.json` for this run. The `.json` has row
       counts, digests and a key id, no data. The `.caib` is opaque (`file` reports `data`).
6. [ ] Run `Chrome AI offsite restore rehearsal` manually. Expected: `offsite_copy_fetched_and_verified`, then
       `disposable_postgres_app_data_restored_and_sha_verified`.
7. [ ] Prove an alert is actionable and deduplicated: set the secret `CHROME_AI_OFFSITE_S3_BUCKET` to a wrong name, run the backup,
       confirm **one** issue titled for that workflow with the next steps and no secret values; run it again and confirm the
       same issue is updated (tracking block and a short comment), not duplicated. Restore the right bucket name, run again,
       confirm green, and close the issue.
8. [ ] Record the run URLs in issue #2. Only then call the offsite backup active.

## 6. Ongoing (you)

- Monthly: read the offsite rehearsal result (the alert workflow tells you if it did not run or failed).
- Twice a year: independent-key restore test (section 2). After any provider change: run it too.
- Yearly: key rotation; review the bucket policy and the Object Lock period; re-run `verify_pins.py` and update pins deliberately.
- Apply a retention plan only by hand: `python -m chrome_ai.offsite_backup plan-retention` (prints keep/prune and, with Object
  Lock, when each copy becomes deletable). The safeguards withhold any pruning if the newest copy is stale, no verified copy
  is named, or the verified copy is missing from the listing; the newest 4 and the newest verified copy are always kept.

## 7. Rollback

Rollback is cheap because nothing is deleted anywhere:

1. **Stop everything now:** set `CHROME_AI_OFFSITE_BACKUP_ENABLED` to `false` (or delete it). Within one run the guard
   makes both workflows no-ops, and the freshness check stops expecting them. No incident is raised for a deliberate stop.
2. **Remove the workflows:** `git mv .github/workflows/chrome-ai-offsite-backup.yml infra/github/workflows-proposed/` (and the
   restore drill), or `git rm` them, via a PR. To restore the previous alerts behaviour, revert the alerts workflow commit.
3. **Credentials:** deactivate the access key at the provider; delete the GitHub secrets you created (the key secret last,
   after confirming the offline copies of the key work).
4. **Data:** existing offsite copies remain and remain readable with the offline key. Under Object Lock they cannot be removed
   before retention ends, by design. Remove the bucket only if you intend to give up the copies; the GitHub artifacts
   (90 days) and Supabase are unaffected by any step above.
5. **Revert the code** only if needed: PR #17's changes to `chrome_ai/` are additive and can be reverted as one commit range without
   touching the primary backup, the restore drill, or the model.
