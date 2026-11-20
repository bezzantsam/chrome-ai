# Chrome-AI 2027 outcome/evaluation pipeline (protected, research-only)

## Scientific contract

**Frozen:** Original November 2026 31-day August 2027 predictions are never edited, retrained, or backdated. The 2027 recurring forecast runner produces new issuances, each with its own time and SHA checks.

**Primary prospective vintage:** For any target day in **August 1–31, 2027**, select the **first server-accepted** frozen-model forecast issued on the calendar date exactly **seven days earlier in America/Los_Angeles**. No issuance on that day means *missing forecast coverage*, never a reconstructed or November-2026 forecast.

**Outcome source:** ONLY the exact SHA-verified WDFW Buoy 10 HTML captured in `chrome_ai.source_blobs`, referenced by `source_captures.capture_id`. The ODFW weekly summary, ODFW encounters, NOAA observed ocean conditions, and NOAA predicted tides are **not** WDFW retained-Chinook labels.

**Observation status:** A valid-looking row in an agency table is only `observed_unverified_regulations`, not a certified outcome. Missing report days are `not_yet_published` in coverage; explicitly unsampled rows, closed Chinook retention, conflicting notes, illegal retained fish, implausible per-angler rates, partial strata, and parser failures remain non-scoring. No auto zero fills. Original source rows (including private/charter sample strata) are preserved through the raw HTML SHA. All outcome rows are versioned per source capture and pinned parser `staging/0.6|prospective/1`.

**Source revisions:** If the same day appears with different retained counts, sampled-angler counts, observed rates, or sampling classifications across captured versions, the diagnostic pair is quarantined as a `source_revision_conflict` until manual review. Equal rates do not make revised counts equivalent. Captures with identical counts, rates and sample status remain eligible. Evaluation v2 records the source counts and capture identity for each version in private evidence. Earlier snapshots remain unchanged.

**Publication time:** The platform knows the first *captured and accepted* time, not the exact moment WDFW originally published the observation. This is not evidence that a missing outcome was published earlier. Only stage days that have fully ended in Pacific local time before that capture.

**Evaluation:** Private, append-only `provisional_2027_evaluation_snapshots` stores reproducible 31-day coverage evidence and provisional, diagnostic-only model vs fixed-seasonal-baseline MAE for independently paired rows. Explicit `scoring_approved=false`; **no official prospective skill claim** until WDFW sample/retention QA and agency publication-time/revision audit finish. A 0-pair evaluation has **null**, not zero, MAE.

The runner is allowed to process only **August 1, 2027 through March 31, 2028**, or perform a read-only preflight outside that period. It cannot change the existing forecast tables and uses the already configured `CHROME_AI_FORECAST_DATABASE_URL` restricted GitHub Actions secret. No new user password is required.

## Deployed private schema

The existing private Chrome-AI project `pjwwdqlchncvhssbndwz` now includes:

- `chrome_ai.wdfw_2027_daily_candidates`: one candidate per WDFW source capture/date/parser revision, source-capture FK, nullable CPUE and explicit sample status, no manual/automatic scoring approval
- `chrome_ai.provisional_2027_evaluation_snapshots`: content-addressed 31-day paired-coverage and null-safe MAE diagnostics with per-date source and forecast lineage. Never marked approved

Both use `FORCE ROW LEVEL SECURITY`, permit only the limited writer's SELECT+INSERT, have no browser grants, and reject UPDATE/DELETE. Both are **empty before 2027**. This schema was created with the connected Supabase SQL tool and is described here for audit; the doc is not an executable migration. To reproduce, use a reviewed and tested migration; do not auto-apply it across unrelated projects.

## Automation and acceptance

Entry point: `python -m chrome_ai.wdfw_prospective_eval --preflight` (read-only) or `--process` (only in time window). The scheduled GitHub action runs after each source capture, daily August–September and weekly in other months, with an unchanging tested SHA pin.

When processing, replay each archived WDFW capture accepted from midnight Pacific on August 2, 2027, the first instant an August target day has ended. Apply date eligibility at each capture's own acceptance time and verify its original bytes before staging. This catches captures accumulated during a missed run and retains separate capture lineage even for identical bytes. Retrying checks the same candidate rows and reuses the same snapshot if the evidence is identical.

The first 2026 preflight must complete with `preflight_no_writes`, no approved scoring rows and no changes to 31 original predictions. Subsequent 2027 processed runs must report newly published WDFW candidates; only later may they report provisional paired diagnostic days. Even then, **`approved_scoring_rows = 0`** until a separate review workflow is formally built.

Next work: independent regulations/retention verification, source-revision adjudication, true WDFW first-publication evidence, finalized explicit promotion of reviewed outcomes, independent backups and a read-only portfolio dashboard.
