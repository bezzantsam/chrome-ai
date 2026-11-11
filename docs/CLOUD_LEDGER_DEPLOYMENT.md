# Chrome-AI cloud database — initial provisioned state

**Provisioned:** November 11, 2026. Connected Supabase organization `Ratemyguidepnw.com` (Free plan), project **`chrome-ai`**, project reference `pjwwdqlchncvhssbndwz`, region `us-west-1`. Supabase quoted **$0/month** for project creation. **This project is separate from the paused `rate-my-guides` project.** Never use the RateMyGuidePNW project for Chrome-AI records.

Dashboard: https://supabase.com/dashboard/project/pjwwdqlchncvhssbndwz

## What has actually been deployed

A **private, non-exposed** Postgres schema `chrome_ai` exists in that project, containing three empty append-only tables:

| Table | Primary key | Purpose |
|---|---|---|
| `chrome_ai.model_versions` | model SHA-256 | Registered, SHA-linked research model identity, cutoff year, target and optional artifact-storage key |
| `chrome_ai.forecast_issuances` | `run_id` | Original claimed UTC issuance, independent DB acceptance timestamp, model + NOAA + ledger + local manifest hashes, forecast coverage |
| `chrome_ai.forecast_predictions` | `prediction_id` | Exactly one dated Chinook model prediction per `(run_id,forecast_date_local)`, matched frozen seasonal baseline and NOAA tide features |

Database guards:
- The custom schema is **not exposed through Supabase's Data API**. Usage/relation grants for `public`, `anon`, and `authenticated` are revoked.
- Each table has enabled and forced RLS with no policies. Security Advisor's three informational `rls_enabled_no_policy` notices are intentional fail-closed behavior, NOT a reason to grant public access.
- `BEFORE UPDATE OR DELETE` triggers invoke `chrome_ai.reject_ledger_mutation()` and reject rewriting previously registered models, issuances or prediction rows. Database administrators can still change triggers or delete a project; **this is application append-only protection, not independently immutable WORM storage**.
- Primary/foreign keys, unique dates within a run, strict NOAA feature consistency, SHA patterns and explicit prohibition on public/paid model approval are enforced.
- The database's `accepted_at_utc` timestamp records **when Supabase accepted the imported record**; it must never be presented as the original November 11 Mac issuance time.
- Verified via direct SQL against the new project: all three tables exist, RLS is enabled, and one immutability trigger is present on each.

**Important: ZERO forecast rows have yet been imported.** The 31 original 2027 JSONL predictions, NOAA source bytes and full registered model JSON still reside on the user's Mac. Their SHA-only attestation exists in the private GitHub repository at `attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json`, commit `0576d15`. An attestation is not a backup of the source data or prediction values. Do not claim the ML pipeline is running in the cloud or has independent permanent retention yet.

## Next implementation steps

1. Safely register the exact Mac model and attested issuance using the checksums already committed; never reconstruct the 31 values from screenshots or dates. Build a dedicated importer that verifies all three raw files against the attestation, then uses a **server-only secret connection** to insert an atomic model/issuance/prediction transaction, idempotently. The original local claimed timestamp and independent Supabase import timestamp must both be retained.
2. Store exact model JSON, NOAA CSV and prediction JSONL in private, versioned, redundantly backed-up object storage. Recompute SHA-256 after upload. Cloud DB rows alone are insufficient for reconstructing the model/inputs.
3. Once secret storage and append-only insertion are verified, enable scheduled GitHub Actions job. Restrict its account to a least-privilege write function/role; never grant `anon` or browser users permission to write these tables, never commit a service key, and don't rely on a paused Free project for critical unattended operations.
4. Declare prospective scoring vintage/horizon before August 2027. After WDFW publishes results, ingest actuals into a separate vetted table and score only predictions genuinely issued before their target dates. Keep 2027 sunrise experiment frozen and separate.
5. Integrate read-only site and independent performance monitoring later, after the ledger is durable.

**Avoid avoidable cloud bills.** The organization is currently Free and Supabase quoted $0/month to create this project. Future upgrades, storage/usage limits or subscription infrastructure are distinct decisions requiring cost review.
