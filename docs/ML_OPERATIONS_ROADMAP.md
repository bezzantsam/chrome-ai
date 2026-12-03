# Chrome-AI: Portfolio-grade ML platform and prospective operations

**Project direction, November 2026:** Chinook-first product and ML engineering portfolio. Coho remains an honest seasonal reference until new, independently validated information justifies a more complex model. Commercialization is optional and strictly downstream of operational/prospective quality.

## Measurable definition of "done"

The platform should demonstrate the entire lifecycle, not just a notebook score:

1. Obtain official source data on a schedule, store original bytes/checksums and fail loudly when a source changes.
2. Produce a clean, source-specific, typed daily dataset with explicit closure/no-sample/missing status.
3. Reproduce the calendar + NOAA predicted-tide Ridge baseline, whole-year historical evaluations and a frozen model version.
4. **Issue future-date shadow predictions before the target dates.** Every prediction must retain UTC issued time, target date, immutable model version, raw tide-source checksum, features and separate seasonal baseline.
5. Persist the issuance record in an independently timestamped, durable and append-only remote destination. A local JSONL file and its hash are not alone evidence of an independent timestamp.
6. After the season, ingest actual official WDFW catch/effort *as observations* on a separate path. Compare each scored historical forecast with the originally issued and locked predictions; never regenerate an expired forecast in order to claim forward performance.
7. Run CI tests, freshness/source-anomaly checks and drift/performance reports; serve a read-only portfolio dashboard that distinguishes experimental shadow output, historical evaluation and verified prospective accuracy.
8. Keep a year-independent workflow for a **new model version only after the preceding season has been independently evaluated and a human approves promotion**. No silent automatic retraining or same-year training on target outcomes.
9. Only after adequate validation, source rights/usage review, dependable uptime and a clear disclosure of limitations, consider subscription billing. No promise of fish, trip success or individual catch probability.

## Scientific contracts

- **Primary target:** WDFW lawful *retained* Chinook per sampled angler. It is not the probability of personally catching a Chinook, not an encounter metric, and depends on fishing regulations and sampling.
- **Model v1:** `Ridge(alpha=10)`, `StandardScaler` after median imputation, four ordered features: `august_day`, `tide_high_ft`, `tide_low_ft`, `tide_range_ft`. NOAA astronomical predictions must be sourced **before the forecast date**, at Astoria station 9439040, datum MLLW, feet, station-local date. No same-day catch, observed river, observed marine, or future fish passage features.
- **Research evidence:** November 2026 year-ahead retrospective matched rows gave Chinook Ridge **MAE 0.1014** versus fixed seasonal baseline **0.1116** (9.18% reduction; 9/11 years). These are post-selection outcomes, not prospective performance. Coho tree is only 0.10% ahead of seasonal; retain the simpler reference.
- **Separate 2027 experiments:** The predeclared sunrise high/low ±150-minute category schedule remains frozen. The Ridge shadow experiment is **a new separately identified prospective candidate** and must never change the sunrise threshold, categories, target definitions or prior timestamps. Neither can use 2027 catch outcomes to generate 2027 forecasts.
- **Regulations:** Legal retention status is not forecast by Ridge. Currently `regulation_status = not_verified_for_fishing_date`. Do not transform predicted *conditional retained-CPUE index* into fishing advice on closed or unknown-rule days.
- **Sources:** Preserve raw original agency documents, negative values, missing dates, exclusion reasons and source-version SHA-256. The verified 2015 Aug 29–31 closure, 2020 season boundaries and quarantined WDFW 2025-08-27 effort anomaly remain untouched. The available 2024 WDFW download has no Aug 26–31 rows, including in its raw HTML; do not fabricate six entries from indexed snippets.

## Milestone 1 — shadow model and local prospective issuance (implemented)

`chrome_ai.shadow_model` registers a **distinct** research-only, versioned model file from the already audited 2014–2026 historical training view. Registration is explicit, uses exclusive creation (never silently overwrites a model version), records training source hashes, and never enables paid/public forecasts.

```bash
python -m chrome_ai.shadow_model
```

`chrome_ai.shadow_forecast` downloads **future NOAA tide predictions** for a requested year's August, requires all 31 days to have high and low tide predictions, computes predictions for strictly future dates, and writes a fresh issuance directory containing the actual NOAA CSV, JSONL predictions, hashes and an audit manifest. It **does not write actual outcomes or modify the frozen sunrise experiment**.

```bash
python -m chrome_ai.shadow_forecast --year 2027
```

The earliest model registration and issuance should happen before August 2027; afterward, subsequent runs only issue for dates that have not yet begun in Astoria local time. Outputs are under `artifacts/shadow_models` and `outputs/prospective_shadow`, both ignored by Git to avoid accidental publication. The existing `chrome_ai.research_model_package` and its deliberately historical-only scorer remain unchanged. The shadow module represents a deliberate, explicit *separate prospective research track*, not an implicit promotion of that historical package. The 2027 sunrise hypothesis is not rewritten.

**Local issuance is NOT yet a fully scheduled or independently archived product.** A SHA-256 chain proves file integrity only relative to a preserved copy; on-device files can be deleted/rewritten, so the production-quality timestamp and backup requirement below is important.

## Milestone 2 — autonomous ingestion and independent ledger (next)

- Reuse the existing GitHub Actions source-refresh workflow and forecast-ahead NOAA feed; separate source downloads, parsing, QA, scoring, publishing and observing into independently retryable stages.
- Put a pinned, approved-for-*shadow-only* model artifact (the one created on Mac) in an authenticated artifact registry. Never ask GitHub Actions to retrain from uncommitted Mac-only data.
- Store original fetched NOAA bytes in durable object storage; record retrieval timestamp, SHA and immutable object version. Record each forecast in append-only Postgres (e.g., Supabase) with `prediction_id`, `issued_at_utc`, `forecast_date_local`, `model_id`, `model_sha256`, `noaa_sha256`, features, value and baseline. Block UPDATE/DELETE for this ledger, limit writer permissions, back up the database and preserve independent service timestamps. Do not put private API keys in Git or public browser code.
- Configure daily or weekly scheduled issuance in season; a run that fails QA emits an explicit error, NOT a null-as-zero forecast or an invented last-known value. Repeated runs can create multiple **timestamped forecast vintages**; declare in advance which horizon (e.g., first 7-day-ahead forecast) will be scored.
- Add job logs, CI, alerts only for actual failed executions/stale forecasts, archive retention monitoring and reproducible run manifests.

## Milestone 3 — prospective scoring and read-only site

- After 2027 actual WDFW observations are published, ingest them with original retrieval timestamps and WDFW source-quality checks. Closure/no-sample/unknown outcomes are excluded, never converted to zeros.
- Join actual outcomes to the *previously issued chosen forecast vintage* on source, species and target date, preserving immutable prediction values. Evaluate MAE and skill vs a **same-date frozen seasonal baseline**, by year as the independent unit; also measure rank-of-day usefulness, missing coverage, error by tide/run period, source publication delay and potentially usefulness for booking trip dates.
- Report first the 2027 prospective results with coverage/CI caveats. Do not claim a particular user's catch probability.
- Build a lightweight read-only dashboard (e.g., Vercel frontend + an API/DB) for data provenance, model cards, issued forecasts, evaluation and availability. Separate shadow research pages from any later customer-facing forecast page.

## Milestone 4 — scalable annual lifecycle and optional billing

- Define annual `model_version` and `dataset_version` contracts independent of the year. 2028 can use the 2027-locked version unchanged or a separately approved new fit, but each model must be identified in every prediction.
- Maintain reproducible feature definitions, historical source vintages, evaluation metrics, approval/release log and rollback. Add low-volume Stripe annual billing and auth **only after** the model/product is ready to offer safely.
- Keep app deployment/UX, subscriptions, model training and actual-outcome evaluation as different services. No automated backfill should rewrite an already-issued forecast.

## Bounded cleanup and immediate next actions

**Stop** 2024 WDFW backfill after one final independently verifiable official-source attempt. The locally diagnosed fresh raw HTML itself has only 25 dates through Aug 25, 2024, so this is not a parser problem. If authentic primary document rows for Aug 26–31 cannot be obtained, leave those six days unresolved, explicitly record missing/closed statuses where sourced, and freeze dataset v1. Do not spend weeks optimizing this research table.

**Next action:** Pull and run tests; register the one-time shadow model artifact. Then run first 2027 NOAA tide forecast issuance and inspect all 31 dated rows. The following engineering task is remote immutable persistence and unattended scheduling, not more historical feature ablations. Do not claim the job is automated in the cloud until that stage is genuinely operational.


## Immediate GitHub attestation of the FIRST 2027 shadow issuance

The user's Mac run on 2026-11-11 finished successfully with **206 tests passed** and created the frozen `chinook-wdfw-ridge-2014-2026-shadow-v1` from **328** audited observations, SHA-256 `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`. NOAA source SHA-256 `fecdac1d4602eca1f3ac2105e336d6435fe26292961668b5f5bcbabff410b73c`. Issued 31 August 2027 shadow predictions at 2026-11-11T08:34:14.941082+00:00 under `outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d`. No future outcomes were used. These first records are stored locally only.

`chrome_ai.forecast_attestation` verifies the model JSON and its hash against the original NOAA and JSONL files and the issuance manifest, checks that all predictions are for future dates, then writes a **public hash-only JSON commitment** to a *tracked* `attestations/2027/` path. It does **not** reveal model coefficients, daily predicted CPUE or sensitive credentials. The attestation uses exclusive file creation and rejects missing/tampered issue bytes. Committing the attestation to GitHub creates independent server-time evidence that the hashed records existed at the commit; it is not a guarantee against later admin deletion or force-push and it is not a substitute for durable raw-file backups. The later Postgres ledger and immutable remote object backup remain required for full automation.

Command from repo root after pulling branch:

```bash
python -m chrome_ai.forecast_attestation --issuance-dir outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d && git add attestations/2027 && git commit -m "Attest first 2027 Chinook shadow forecasts" && git push origin feature/staged-source-ingestion
```

This does not issue another forecast or train a different model. After the push, independently verify the GitHub commit and the exact `attestations/2027/` JSON. Continue the separate Cloud DB and scheduled issuance implementation next.

**Infrastructure isolation:** the connected Supabase account currently contains only an inactive `rate-my-guides` project. Do not reuse, restart or mutate that unrelated project for Chrome-AI. A separate Chrome-AI database/project must be provisioned intentionally before connecting scheduled issuance. The operational persistence layer has not yet been provisioned.
