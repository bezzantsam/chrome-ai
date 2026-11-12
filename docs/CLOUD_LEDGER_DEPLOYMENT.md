# Chrome-AI cloud ledger: existing setup, private archive and safe first import

## Exact cloud environment

- Dedicated Supabase **chrome-ai** project, ref \`pjwwdqlchncvhssbndwz\`, in \`us-west-1\`, inside the existing **Ratemyguidepnw.com** Free organization. Supabase quoted $0/month at creation.
- Dashboard: https://supabase.com/dashboard/project/pjwwdqlchncvhssbndwz
- This is **not** the separate paused \`rate-my-guides\` project. NEVER give the Chrome-AI importer credentials for another database.

## Server-side schema already created and checked

The private \`chrome_ai\` Postgres schema currently holds five tables:

| Table | Role |
|---|---|
| \`model_versions\` | Immutable SHA-identified Chinook Ridge model metadata and archival reference |
| \`forecast_issuances\` | One unique issuance ID, original claimed issue timestamp plus independent DB acceptance timestamp, source/model/ledger/manifest checksums |
| \`forecast_predictions\` | One unmodified model prediction per (issuance, August date), NOAA features and same-date seasonal baseline |
| \`private_artifacts\` | Exact original model JSON, NOAA CSV, forecast JSONL and issuance manifest bytes, each with SHA-256 enforced *by Postgres pgcrypto* |
| \`project_identity\` | Fixed project ref to stop accidentally importing to a different Supabase project |

Verified in the actual project: RLS enabled and forced on all five tables, no public/anonymous/authenticated grants on the private schema, no RLS policies, and one \`BEFORE UPDATE OR DELETE\` immutability trigger per table. The security adviser's \`rls_enabled_no_policy\` informational notice is **intentional default deny**. These protections prevent ordinary application edits, but database owners and infrastructure operators can still administer the database. Do **not** claim it is WORM storage or disaster-recovery redundant.

The project is not exposed through Supabase's browser-facing Data API. The importer uses a private PostgreSQL connection and does not require or embed a Supabase API/service role key.

## First 2027 issuance: already independently hash-attested

The first 31 shadow prediction rows were issued on the Mac at the locally declared \`2026-11-11T08:34:14.941082+00:00\`. A checksum-only attestation was later committed to this **private** GitHub repository, commit \`0576d15\`. This is external evidence the raw files with those hashes existed by GitHub's later commit timestamp; it does not independently certify the original local issue clock.

Original model SHA-256:
\`7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd\`.

Original NOAA SHA-256:
\`fecdac1d4602eca1f3ac2105e336d6435fe26292961668b5f5bcbabff410b73c\`.

**There are no imported rows yet.** The original model and source/prediction files are on the user's Mac; the public/checksum-only attestation does NOT contain these 31 values.

## Implemented importer, how to operate

\`chrome_ai.cloud_import\` works with the already-created local records. It verifies every original file's SHA, checks each field of the GitHub attestation, parses and replays the **same frozen model** against the **same saved NOAA bytes** to confirm its 31 predictions, and never modifies the originals. It requires source, model and issued forecast dates to be consistent. It refuses a conflicting model or previously imported issuance. If rerun after a successful identical import, it verifies and reports \`already_imported_and_verified\`; it does not create duplicates.

**Step 1 — safe offline check, no cloud credentials:** from the user's existing Chrome-AI virtual environment and project root:

\`\`\`bash
git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pip install -r requirements-cloud.txt && python -m chrome_ai.cloud_import
\`\`\`

Expected: \`DRY RUN PASSED\`, exactly 31 original rows and four matching artifact hashes. Does not write to Supabase.

**Step 2 — one-time real upload:** Open your **Chrome-AI project**, select **Connect > Session pooler** (IPv4-compatible; direct connects often require IPv6), copy the actual **PostgreSQL connection URI**, and replace its \`[YOUR-PASSWORD]\` placeholder **locally**. Use Chrome-AI project credentials only. Do not paste a connection string, password or service key into ChatGPT, GitHub, or email. On your Mac, use a hidden interactive prompt so the full URI does not appear in shell command history:

\`\`\`bash
CHROME_AI_DATABASE_URL="$(python -c 'import getpass; print(getpass.getpass("Paste Chrome-AI Postgres URI: "))')" python -m chrome_ai.cloud_import --upload
\`\`\`

The importer requires a matching Chrome-AI project reference in the connection's host or pooler username, TLS, and a matching private DB project identity. The library's connection is encrypted; if the user's URI supplies \`sslmode=verify-full\` and a valid CA, it is preserved rather than downgraded.

**Upload transaction:** saves the four raw artifacts to the private checksum-enforced Postgres \`bytea\` archive, registers the model, records the original issued time separate from server-accepted time, and inserts all 31 predictions. Postgres either commits *all* records or rolls them all back. Artifacts and predictions are queried again by checksum/count/values before commit. No automatic retraining, no fishing advice, and no subscription activation.

**No secrets are committed** and no credentials are required for the offline research unit tests. Psycopg is pinned in \`requirements-cloud.txt\`; the research-only requirements remain unchanged.

## Still to build

The private Postgres archive is a verified **first off-device copy**, but it is not a separate object-storage backup and the Free project can be paused after inactivity. Next milestones are redundant private object storage/backups, a least-privilege forecast-writer identity, fully unattended GitHub Actions model-load + NOAA refresh + issuance, and actual WDFW observation ingestion with strictly pre-issued forecast scoring. None is active until tested.

Preserve the separate 2027 frozen sunrise tidal-state hypothesis. Forecast-index values are **WDFW retained Chinook per sampled angler**, not individual catch probabilities or legal-open assurances. No paid predictions should be issued from this shadow dataset.
