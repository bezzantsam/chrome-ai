# 2027 prospective Chinook shadow-forecast readiness: audit and integrity verifier

Scope: **read-only audit + offline tests.** No model, schema, workflow, schedule, forecast publication or accuracy claim
is changed or made here. The frozen 2027 model (`MODEL_SHA 7450d011...`) and the seven-day rule are untouched;
research/candidate data and public releases stay separate (nothing here reads or writes the public surface).

## What was audited

| Component | Finding |
|---|---|
| `shadow_forecast.issue` / `build_shadow_predictions` | Strictly-future dates only, aware UTC clock, `x`-mode files (never overwrites), per-row `prediction_id` = SHA-256 of the canonical row. Sound. |
| `cloud_automation` (runner) | Window 2027-07-25..08-24 enforced, issue-day crossing midnight refused, DB clock checked against claimed time (-30s..+600s) at insert, replay of the frozen model must reproduce the ledger, one transaction. Sound. |
| Ledger tables (`infra/sql/...reference.sql`) | `forecast_issuances` / `forecast_predictions` have RLS, `shadow_only`/`no_actual_outcomes_used` checks and update/delete-rejecting triggers. Append-only **inside the database**; **no cryptographic link between issuances** and no check outside the database. |
| `wdfw_prospective_eval` | Exactly-seven-Pacific-days vintage by **server** acceptance time, first-accepted wins, wrong model / contaminated vintage ignored; same-day, future and unfinished days never staged; statuses and missingness validated; value revisions quarantined; zero-pair error is `null`. Sound for what it covers. |
| Staging parser | Probed with blank, dash, `No Sample`, `0/0`, closed, negative, `nan`, duplicate and gap rows: none becomes a zero catch (blank/dash -> `incomplete_strata`, `0/0` -> `not_sampled`, malformed -> hard failure, gap day -> no row). A real `0 kept / N anglers` is the only zero. |

## Gaps found (and what this PR does about each)

| # | Gap | Evidence | Remedy in this PR |
|---|---|---|---|
| G1 | **No hash chain / no out-of-database proof of append-only history.** Anyone able to disable triggers (DB owner, restored copy, compromised admin) could rewrite or delete an issuance undetected. | `forecast_issuances` has no link column; nothing recomputes history. | `chrome_ai/shadow_ledger_audit.py`: SHA-256 chain over every issuance (ordered by server acceptance) incl. a digest of its stored predictions; a hash-only **anchor** file must remain a prefix. Detects delete, insert, re-order, back-date, rewrite (tests below). **Closed by the follow-up work** in [SHADOW_FORECAST_INTEGRITY.md](SHADOW_FORECAST_INTEGRITY.md): weekly anchors committed to a protected git branch, chained and verified from git objects, with an optional external signature and an optional Object-Lock copy. |
| G2 | **Stored prediction rows are trusted, not re-verified, at scoring time.** `wdfw_prospective_eval.read_inputs` reads DB values; the immutable ledger bytes are never compared. | `read_inputs` SQL. | Audit recomputes the ledger digest, every `prediction_id`, compares stored rows to the ledger bytes and (optionally) replays the frozen model on the archived NOAA bytes. A *consistently* rewritten ledger+digests is still caught (replay + anchor). |
| G3 | **"Frozen before the outcome existed" is true by construction but never asserted.** | `choose_seven_day_forecasts` / `evaluate`. | Audit asserts every stored prediction was server-accepted strictly before the first captured observation of its target, strictly before the target day, and every observation was captured after its day ended. A property test over random seasons shows it holds for production selection. |
| G4 | **A day WDFW later retracts is still scored.** The evaluator only compared candidate rows that exist; a capture that dropped a previously published day left no trace, so the old value was paired with `source_revision_conflict = false`. | Was a strict xfail; it now passes as `test_the_old_xfail_scenario_...` in `tests/test_wdfw_retraction.py`. | **Fixed (approved behaviour change).** `chrome_ai/wdfw_capture_history.py` re-parses every archived capture and applies explicit validity criteria V1-V6; a day absent from **3 consecutive valid captures spanning at least 24 h** becomes `retracted_pending_review` (a conflict, excluded, never zero); an outage, error/maintenance page, malformed, truncated or implausible capture is *not* a retraction; a reappearing day clears the conflict and the history is kept. See SHADOW_FORECAST_INTEGRITY.md. |
| G5 | **Divergent same-day vintages and observation revisions are silently ignored.** First accepted wins (correct), but a later same-day issuance with different values (e.g. revised NOAA predictions) was invisible. | `choose_seven_day_forecasts`. | **Closed.** `chrome_ai/revision_report.py` writes an explicit JSON + Markdown report: original and later vintages, run ids, capture hashes, field diffs, and which vintage is used for scoring (first accepted). The audit still reports `same_day_vintage_divergence`. |
| G6 | **Missed issuance days are only visible as a count.** | evaluation `eligible_forecast_days`. | `primary_vintage_coverage`: per target `primary_vintage_present` / `pending` / `missing_vintage_stays_missing` / `not_scheduled`; missing targets are never reconstructed or scored. |
| G7 | Timing sanity (claimed vs accepted, window) is only enforced at insert time. | `archive_new_vintage`. | Re-checked retroactively for every stored vintage, plus the manifest's declared seven-day target for its own issue day. |
| G8 | Content-addressed candidates and evaluation snapshots are never re-verified. | ids are SHA-256s of canonical content, never recomputed. | Audit recomputes `candidate_id`, `snapshot_id`, the error from its own evidence, null-on-zero-pairs, and that no scorable-looking value sits on an unscorable day. |

## The verifier

```bash
# input: the verified weekly private backup artifact (already produced; contains every table the audit needs)
python -m chrome_ai.private_cloud_backup --verify-dir artifacts/primary      # existing offline digest check
python -m chrome_ai.shadow_ledger_audit --backup-dir artifacts/primary --as-of 2027-08-20
python -m chrome_ai.shadow_ledger_audit --backup-dir artifacts/primary --anchor anchors/2027-08-13.json   # must stay a prefix
python -m chrome_ai.shadow_ledger_audit --backup-dir artifacts/primary --write-anchor anchors/2027-08-20.json  # new hash-only anchor
```

Exit code `0` = every integrity check passed; `1` = at least one violation (`violations`, each with a stable `code`).
`review_findings` (revisions, retractions, divergent same-day vintages, unparseable captures, missing vintages) never
fail the audit: they are the cases that need a person. Output contains no forecast values, no credentials, no data rows.
It never writes to a database, trains, or opens the model for writing (enforced by a test); `--write-anchor` refuses to
overwrite and writes only the chain length and head hash.

**Anchor procedure (owner decision, not done here):** the chain only proves history if its head is stored where the
database administrator cannot edit it. The existing practice for checksum-only commitments (`attestations/`) is the
model: after each weekly backup, commit the anchor JSON (hash only) to the private repository and keep the previous ones.
Verifying with the most recent anchor then proves nothing earlier was altered, deleted or inserted.

## Tests (all offline, deterministic, synthetic future data)

`tests/test_shadow_ledger_audit.py` (58 tests) builds a 31-vintage synthetic 2027 season with the **real**
`shadow_forecast.issue` and the **real** `candidates_from_source` (fixture model, synthetic NOAA and WDFW pages; the real
frozen model file is never read): a clean season passes; each of the specific rewrites below fails with the named code (deleted,
edited, back-dated, inserted-early, consistently re-hashed ledger, swapped bytes, wrong model/year/window, claimed-time
skew, non-future target, missing/zero/rehashed observations, altered source bytes, tampered snapshots); revisions,
retractions, same-day divergence, missed days and genuine zeros behave as documented; 12 seeded random seasons assert
every invariant; the CLI round-trips a backup bundle, writes a hash-only anchor once, and detects later tampering.
The former strict `xfail` for G4 now passes; the new retraction, anchor, revision-report and frozen-model tests are listed in SHADOW_FORECAST_INTEGRITY.md.

## What is NOT proven

- Nothing here ran against the live Supabase project or real 2027 data (none exists yet); the audit is proven on synthetic data.
- The chain detects rewrites **relative to an anchor you keep elsewhere**; without anchors it only proves internal consistency.
- Server acceptance time is the database clock; the audit cannot prove that clock was honest.
- The WDFW first-publication time is unknowable; only *capture* time is evidenced (existing documented limit).
- No accuracy, skill or publication claim is made, and `approved_scoring_rows` stays 0.

## Decisions for the owner

Decisions 1 and 2 of the first version of this document were **approved** and are implemented in the follow-up commits
(anchors: `chrome_ai/ledger_anchor.py` + the inactive proposed workflow; retraction conflicts: `wdfw_capture_history.py`).
Still open: optionally run `shadow_ledger_audit` as a read-only step in the July preflight and every August after the backup
job, and every activation step listed in SHADOW_FORECAST_INTEGRITY.md.
