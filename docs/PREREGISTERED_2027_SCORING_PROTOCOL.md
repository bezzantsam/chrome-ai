# Preregistered 2027 scoring protocol (DRAFT: not preregistered until the owner decides and seals it)

Status: **`DRAFT_AWAITING_OWNER_DECISIONS`**. Private research document. It makes **no performance claim**, contains **no result**, changes **no model,
evaluator, schema or workflow**, and authorizes **no publication**. The machine-readable pinned record is
`infra/protocol/preregistered_2027_scoring_protocol.json`; `python -m chrome_ai.scoring_protocol check` verifies that this document,
the JSON, the quoted lines it cites and the code constants still agree, and `seal` refuses to run while any decision is unresolved.

## How to read this

* **Frozen** = already fixed by an existing frozen document, the attestation or code that is already tested. Each frozen item below cites `file:line`; the JSON additionally pins the quoted fragment on that line and a test fails if either moves or the value differs from the running constant. I derived nothing else.
* **OWNER DECISION REQUIRED** = not frozen anywhere. Each option is listed with its trade-offs; the order implies no preference and there is **no recommendation, default or preferred choice**. Decisions must be taken and sealed **before the first scheduled issuance on 2027-07-25** and, in any case, before any 2027 outcome exists (the first outcome can be captured after 2027-08-01 ends in Pacific time), so no choice can be informed by a result.
* There are ten decisions (OD-1 to OD-10). Until all are resolved the protocol is a draft and the stored evaluation remains a **provisional diagnostic with `scoring_approved = false`**.

## 1. Primary metric and baseline

Frozen:
* Target: `target` - WDFW lawful *retained* Chinook per sampled angler for August 1-31, 2027; not a catch probability or fishing advice: `docs/ML_OPERATIONS_ROADMAP.md:21`, `docs/PROSPECTIVE_2027_EVALUATION.md:7`.
* Forecast under test: `model` - the frozen model `7450d011...`, never edited, retrained or backdated; the 31 original November 2026 predictions are never used as a 2027 vintage: `docs/PROSPECTIVE_2027_EVALUATION.md:5`, `attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json:9`, `chrome_ai/cloud_automation.py:33` and the rule in `docs/PROSPECTIVE_2027_EVALUATION.md:7`.
* Vintage: `primary_vintage_rule` - the **first server-accepted** issuance whose America/Los_Angeles calendar date is exactly seven days before the target day: `docs/PROSPECTIVE_2027_EVALUATION.md:7`, `docs/SCHEDULED_CLOUD_ISSUANCE.md:51`, `chrome_ai/wdfw_prospective_eval.py:218`.
* Stored diagnostic: `diagnostic_only_status` - provisional absolute-error MAE of model vs the fixed seasonal baseline over independently paired days; `scoring_approved=false`; no official prospective skill claim until WDFW sample/retention QA and the publication-time/revision audit finish; zero pairs give `null` MAE: `docs/PROSPECTIVE_2027_EVALUATION.md:17`, `docs/PROSPECTIVE_2027_EVALUATION.md:34`, `chrome_ai/wdfw_prospective_eval.py:334`, `chrome_ai/wdfw_prospective_eval.py:319`, `chrome_ai/wdfw_prospective_eval.py:341`.
* Comparator in that diagnostic: `baseline_for_diagnostic` - the same-date fixed seasonal baseline stored in each issued row before the target day: `docs/ML_OPERATIONS_ROADMAP.md:57`, `chrome_ai/shadow_forecast.py:109`, `chrome_ai/wdfw_prospective_eval.py:322`.
* Neither 2027 experiment may use 2027 outcomes (`no_outcome_use`): `docs/ML_OPERATIONS_ROADMAP.md:24`, `docs/PORTFOLIO_MODEL_RESULTS.md:86`.

Not frozen (the formal confirmatory metric, extra comparators): **OD-1**, **OD-2** below. No threshold of success is proposed here.

## 2. Minimum eligible observations

Frozen: an *eligible pair* needs a first-accepted seven-day vintage, an observation with status `observed_unverified_regulations` (`observation_statuses`), and no revision or retraction conflict; everything else is excluded, never zero: `docs/PROSPECTIVE_2027_EVALUATION.md:11`, `chrome_ai/wdfw_prospective_eval.py:37`, `chrome_ai/wdfw_prospective_eval.py:43`, `chrome_ai/wdfw_prospective_eval.py:143`, `chrome_ai/wdfw_prospective_eval.py:319`, `chrome_ai/wdfw_prospective_eval.py:341`. At most 31 pairs are possible.

Not frozen: how many pairs are enough for any comparative statement: **OD-3**.

## 3. Seven-day issuance deadlines and immutable records

Frozen (`issuance_window`, `missing_vintage`, `primary_vintage_rule`): issuance is accepted only on Pacific days 2027-07-25 to 2027-08-24 (targets Aug 1-31); the vintage for target day D is the first server-accepted issuance dated D-7 in Pacific time, so the **deadline for target D is the end of Pacific day D-7 by the database's clock**, with no grace period and no later substitute; a run whose claimed time disagrees with the database clock by outside -30 s..+600 s is rejected; a run that crosses local midnight is skipped, not backdated; a missing day stays missing coverage, never reconstructed or backfilled: `chrome_ai/cloud_automation.py:31`, `chrome_ai/cloud_automation.py:32`, `chrome_ai/cloud_automation.py:139`, `chrome_ai/cloud_automation.py:219`, `docs/SCHEDULED_CLOUD_ISSUANCE.md:49`, `docs/PROSPECTIVE_2027_EVALUATION.md:7`, `docs/SCHEDULED_CLOUD_ISSUANCE.md:49`, `docs/SCHEDULED_CLOUD_ISSUANCE.md:51`.

Immutable records (`append_only_limits`): issuances, predictions, captures, candidates and evaluation snapshots are append-only inside the database, but the database owner can still administer it and the project is not WORM storage: `docs/CLOUD_LEDGER_DEPLOYMENT.md:21`, `docs/SHADOW_FORECAST_INTEGRITY.md:7`. Out-of-database evidence is provided by the encrypted offsite backups, the weekly hash-only ledger anchors and the checksum attestation `attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json` (see docs/SHADOW_FORECAST_INTEGRITY.md, docs/DISASTER_RECOVERY_RUNBOOK.md when merged). The stacked PRs #17 and #18 must be merged and their activation steps done before these records exist in practice; that is an operational prerequisite, not a scientific choice.

## 4. Missing observations, retractions, revisions and incomplete captures

Frozen:
* Missing report days are `not_yet_published`; unsampled, closed-retention, conflicting-note, illegal-retention, implausible-rate (CPUE above 2.0 or negative/oversized counts), partial-strata and parser-failure rows are non-scoring; blank or partial strata are `incomplete_strata`, never zero: `docs/PROSPECTIVE_2027_EVALUATION.md:11`, `chrome_ai/wdfw_prospective_eval.py:37`, `chrome_ai/wdfw_prospective_eval.py:43`, `chrome_ai/wdfw_prospective_eval.py:143`.
* Revisions (`source_revisions`): same day with different valid values or classifications across captures is quarantined as `source_revision_conflict` until manual review, with no auto overwrite: `docs/PROSPECTIVE_2027_EVALUATION.md:13`, `chrome_ai/wdfw_prospective_eval.py:307`.
* Retractions and incomplete captures (`retraction_rule`, approved in PR #18, **open until merged**): a capture is *evidence* only if it passes V1-V6 (hash matches, structurally complete, 2027 section parses with no rejected row, headings never shrink, published days not emptied, plausible coverage); truncated, error, maintenance or implausible pages are no evidence; a day is `retracted_pending_review` only after **3 consecutive valid captures spanning at least 24 hours** omit it; a retracted day is a conflict, excluded from pairs, never zero; a recovered day clears the retraction conflict with the history kept: `docs/SHADOW_FORECAST_INTEGRITY.md:58`, `docs/SHADOW_FORECAST_INTEGRITY.md:63`, `docs/SHADOW_FORECAST_INTEGRITY.md:66`, `chrome_ai/wdfw_capture_history.py:38`, `chrome_ai/wdfw_capture_history.py:39`, `chrome_ai/wdfw_capture_history.py:40`, `chrome_ai/wdfw_capture_history.py:41`.
* Outcome source (`outcome_source`): only the SHA-verified WDFW Buoy 10 HTML archived in `source_blobs`/`source_captures`, parsed by the pinned parser `staging/0.6|prospective/1`; ODFW, NOAA observed conditions and tide predictions are never labels: `docs/PROSPECTIVE_2027_EVALUATION.md:9`, `docs/PROSPECTIVE_2027_EVALUATION.md:11`, `chrome_ai/wdfw_prospective_eval.py:29`, `chrome_ai/wdfw_prospective_eval.py:30`, `chrome_ai/wdfw_prospective_eval.py:35`. The platform knows only when WDFW data was *captured*, not when it was first published: `docs/PROSPECTIVE_2027_EVALUATION.md:9`.

Not frozen: who resolves quarantined days and how (**OD-5**), whether any resolved day re-enters scoring (**OD-5, OD-10**).

## 5. Independent evidence for WDFW retention rules

Frozen: a valid-looking agency row is only `observed_unverified_regulations`, not a certified outcome; the parser records "no independently reviewed 2027 regulation calendar yet"; forecasts carry `regulation_status = not_verified_for_fishing_date`; no official skill claim until retention QA finishes: `docs/PROSPECTIVE_2027_EVALUATION.md:11`, `docs/ML_OPERATIONS_ROADMAP.md:25`, `chrome_ai/wdfw_prospective_eval.py:148`.

Not frozen: what counts as independent evidence and how it is archived and checked: **OD-4**.

## 6. Conflict resolution and documented human review

Frozen: conflicts are quarantined pending manual review and never auto-overwritten; no approval workflow exists yet (`approved_scoring_rows = 0` until one is built): `docs/PROSPECTIVE_2027_EVALUATION.md:13`, `chrome_ai/wdfw_prospective_eval.py:307`, `docs/PROSPECTIVE_2027_EVALUATION.md:34`.

Not frozen: reviewer(s), blinding, record format, time limits (**OD-5**), and how a reviewed day becomes approved (**OD-10**). Whatever is chosen must be a written, dated record committed to the private repository **before** scores are recomputed, and must state whether the reviewer saw model values.

## 7. Uncertainty and negative-result reporting

Frozen: diagnostics are provisional and no skill claim exists; the roadmap requires reporting 2027 results with coverage and interval caveats and not claiming any individual's catch probability: `docs/PROSPECTIVE_2027_EVALUATION.md:17`, `docs/ML_OPERATIONS_ROADMAP.md:58`. One season is one year, so a year-level interval is not available. Evaluator window (`analysis_window`): the evaluator processes only 2027-08-01 through 2028-03-31: `docs/PROSPECTIVE_2027_EVALUATION.md:19`, `chrome_ai/wdfw_prospective_eval.py:34`.

Not frozen: the uncertainty method (**OD-6**), the commitment to report regardless of direction (**OD-7**), the analysis freeze date (**OD-8**) and the exploratory-analysis policy (**OD-9**).

Result-blind report template (a proposal, adopted only through OD-7): coverage table (31 target days: vintage present / missing, observation status, conflict state); number of eligible pairs; the primary metric exactly as sealed, with the sealed uncertainty method; the per-day paired table; every excluded day with its reason; every conflict and its review record; the revision report hash and ledger anchor state; all deviations from this protocol; and a statement that a null or unfavourable result is reported in the same form.

## 8. Decision register

### OD-1 - primary_metric: **OWNER DECISION REQUIRED**

Which single quantity is the confirmatory primary metric (if any)?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:17`, `docs/ML_OPERATIONS_ROADMAP.md:57`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `pooled_mae_difference` | Mean over eligible paired days of |baseline - observed| minus |model - observed| (CPUE units). | Same pair-wise quantity the stored diagnostic already holds; dominated by high-CPUE days; daily errors are serially dependent. |
| B | `pooled_mae_skill` | 1 - MAE(model) / MAE(baseline) over eligible paired days. | Comparable with the historical skill figures; undefined when baseline MAE is 0 and unstable when it is small. |
| C | `paired_win_fraction` | Fraction of eligible paired days on which the model's absolute error is smaller than the baseline's (ties reported separately). | Insensitive to outliers; ignores error magnitude. |
| D | `rank_agreement` | Rank correlation between predicted and observed values across eligible paired days, reported next to the baseline's. | Measures day-ranking usefulness; the seasonal baseline is smooth and may yield ties or little variation. |
| E | `descriptive_only` | No confirmatory metric: A-D are reported as descriptive statistics with no success criterion. | Cannot support a skill claim; removes the risk of choosing a metric after seeing outcomes. |

Must be decided before **2027-07-25** (the first scheduled issuance) so it cannot be influenced by any outcome.

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-2 - secondary_comparators: **OWNER DECISION REQUIRED**

Are any comparators beyond the stored fixed seasonal baseline reported, and which?

Frozen context: `docs/ML_OPERATIONS_ROADMAP.md:57`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `stored_baseline_only` | Only the baseline stored in each issued row. | Cannot be tuned after the fact; offers one comparator. |
| B | `pre_listed_additional` | The owner lists additional comparators now; each must be computable from information available before issuance and be written down before outcomes exist. | More context; each added comparator is another comparison to account for. |
| C | `none_declared_comparator_free` | Report the model's errors without a comparator. | Cannot judge skill. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-3 - minimum_eligible_observations: **OWNER DECISION REQUIRED**

What minimum number of eligible paired days is required before any comparative statement is made, and what is reported below it?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:17`, `chrome_ai/wdfw_prospective_eval.py:297`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `absolute_count` | A fixed integer N of eligible paired days (owner supplies N, 1..31). | Simple; ignores clustering in time. |
| B | `fraction_of_target_days` | A fraction of the 31 target days (owner supplies the fraction). | Scales with the window; equivalent to a count. |
| C | `count_and_spread` | A count N plus a minimum number of distinct calendar weeks with at least one pair (owner supplies both). | Guards against a result resting on one run period; adds a second threshold. |
| D | `no_minimum_always_labelled` | No minimum; every report states the number of pairs and is labelled inconclusive or descriptive. | Never withholds a result; relies on the reader to weigh small samples. |

Owner must also supply: N or fraction, reporting label when below the minimum.

Must be decided before **2027-07-25** (the first scheduled issuance) so it cannot be influenced by any outcome.

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-4 - retention_rule_evidence: **OWNER DECISION REQUIRED**

What independent evidence is required to treat a day's Chinook retention status as verified (removing 'unverified regulations')?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:11`, `docs/ML_OPERATIONS_ROADMAP.md:25`, `chrome_ai/wdfw_prospective_eval.py:148`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `archived_official_rule_notices` | Archive official WDFW fishing-rule notices and emergency rules as SHA-256-verified captures and require a matching rule for each day. | Official and independent of the catch table; needs a capture process and a reading rule for each notice. |
| B | `two_source_manual_check` | A reviewer confirms each day from two independent official sources and records both. | Flexible; labour-intensive and subjective unless the record format is fixed. |
| C | `closure_days_only` | Verify only days where a closure or restriction applies; other days stay 'unverified regulations'. | Less work; unclosed days can never be called verified. |
| D | `no_verification_claims_scoped` | No verification: every result is reported as 'unverified regulations' and scoring_approved stays false. | No new process; no official skill claim is possible. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-5 - conflict_resolution_and_review: **OWNER DECISION REQUIRED**

Who resolves quarantined conflicts (revisions, retractions, incomplete captures), by what record, and are they blind to model values?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:13`, `docs/SHADOW_FORECAST_INTEGRITY.md:66`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `owner_blind_record` | The owner decides each case from the archived captures only (model and baseline values hidden) and commits a written record before any scores are recomputed. | Cheap; a single reviewer. |
| B | `two_reviewers_blind` | Two reviewers decide independently, blind to model values; disagreements are listed and the day stays excluded. | Stronger; needs a second person. |
| C | `rules_only_no_override` | Fixed rules only (first capture wins or conflict days stay excluded permanently); no human override. | No discretion to bias; may exclude usable days. |
| D | `unblinded_owner` | The owner decides with all values visible. | Fastest; allows outcome-aware choices. |

Owner must also supply: reviewer(s), blinding, record format and location, time limit per conflict.

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-6 - uncertainty_method: **OWNER DECISION REQUIRED**

How is uncertainty of the primary metric quantified, if at all?

Frozen context: `docs/ML_OPERATIONS_ROADMAP.md:58`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `block_bootstrap_days` | Block bootstrap over consecutive paired days (owner fixes block length, resamples and interval level). | Respects serial dependence; few blocks with few days. |
| B | `paired_sign_or_signed_rank` | Paired sign test or signed-rank test on daily error differences (owner fixes the test and alpha). | Simple; assumes exchangeable days. |
| C | `date_block_permutation` | Permutation test that swaps model and baseline within date blocks. | Weaker assumptions; needs a block definition. |
| D | `descriptive_no_interval` | No interval; publish the full per-day paired table. | No distributional assumption; no inference. |
| E | `other_owner_specified` | Another method specified in full before July 25, 2027. | Must be unambiguous and computable from stored records. |

Owner must also supply: method, alpha or interval level, block length if any.

Note: One season gives one year, so year-level inference is not available.

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-7 - negative_and_null_result_reporting: **OWNER DECISION REQUIRED**

What is committed regardless of direction, and when?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:17`, `docs/ML_OPERATIONS_ROADMAP.md:58`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `same_private_report_always` | The same private report (template in the protocol document) is produced whatever the outcome. | Internal record only. |
| B | `private_report_plus_public_summary` | As A, plus a public summary of the result in either direction; any publication still needs separate explicit owner authorization at that time. | Counters selective reporting; publication is a later decision. |
| C | `no_commitment` | No advance commitment. | Leaves reporting to later discretion. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-8 - analysis_freeze_date: **OWNER DECISION REQUIRED**

When are the data and the protocol frozen for the primary analysis?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:19`, `chrome_ai/wdfw_prospective_eval.py:34`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `code_window_end` | At the end of the evaluator window, 2028-03-31. | Allows late WDFW publication and revisions; long wait. |
| B | `after_review_complete` | When all conflicts are adjudicated and OD-4 evidence is complete, with a dated freeze commit. | Tied to the work; open-ended without a latest date. |
| C | `fixed_calendar_date` | A fixed date chosen now (owner supplies it). | Predictable; late data may be missed. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-9 - exploratory_analysis_policy: **OWNER DECISION REQUIRED**

What analyses beyond the protocol are allowed, and how are they labelled?

Frozen context: `docs/ML_OPERATIONS_ROADMAP.md:57`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `protocol_only` | Only analyses written in the sealed protocol. | No forking paths; less to learn. |
| B | `exploratory_labelled_logged` | Others allowed if committed to the repository with a timestamp before they are run and labelled exploratory in every report. | Flexible; the owner must keep the log honest. |
| C | `unrestricted` | No restriction. | No protection against outcome-driven choices. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

### OD-10 - scoring_approval_mechanism: **OWNER DECISION REQUIRED**

How would a day or season ever move from provisional diagnostic to approved scoring?

Frozen context: `docs/PROSPECTIVE_2027_EVALUATION.md:34`, `docs/PROSPECTIVE_2027_EVALUATION.md:36`.

| Option | Label | What it means | Trade-offs (neutral) |
|---|---|---|---|
| A | `append_only_approval_workflow` | Build a reviewed, append-only approval workflow (schema change; the reconstructed schema currently forbids scoring_approved=true). | In-database record; needs migration and tests. |
| B | `approvals_outside_database` | Record approvals as signed commits in the private repository and compute approved scores offline from a verified backup. | No schema change; two systems to reconcile. |
| C | `never_promote` | Never promote; everything stays a provisional diagnostic. | Simplest; no official claim possible. |

Decision: _unresolved_ (value, decider, time and commit are recorded in the JSON when decided).

## 9. Sealing procedure

1. The owner fills `status`, `value`, `decided_by`, `decided_at_utc` and `decision_commit` for every decision in the JSON in a reviewed commit made before 2027-07-25 and before any 2027 outcome exists, and sets `status` to `PREREGISTERED` and `preregistered` to true.
2. `python -m chrome_ai.scoring_protocol check` must report no problems; `python -m chrome_ai.scoring_protocol seal` then writes the file's SHA-256 beside it (it refuses with any unresolved decision and never overwrites a seal).
3. Record the seal hash outside GitHub (as for the anchor witness commit). After sealing, any change is a visible deviation that every report must list.

## 10. What this document does not claim

No performance, skill or accuracy result, no recommended metric or threshold, no approval of any scoring, and no change to any frozen decision. Where two readings of a frozen document were possible I chose the stricter one and said so, and I listed the choice as a decision rather than making it.
