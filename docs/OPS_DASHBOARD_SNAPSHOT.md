# Private research-operations snapshot (`chrome_ai.ops_snapshot`)

Read-only, **private**, versioned JSON (`chrome-ai-ops-snapshot-v1`) for the private research-operations dashboard in the local
frontend (`chrome-ai-web`, route `/ops`, local-only). It changes no model, prediction, preregistration decision or schema, reads no database,
creates no cloud resource and contains no credential.

## Where things live (and why)

| Piece | Home | Reason |
|---|---|---|
| Snapshot exporter, contract validator, registry | this private repo (Python) | it only reads existing verified contracts and needs the private modules |
| Dashboard view, adapter, zod contract, MOCK fixture | `chrome-ai-web` (frontend repo, no remote yet) | standing rule: no frontend code, deployment logic or credentials in this repo |
| The snapshot file itself | a gitignored private directory (`.private/ops/`), never committed, never published | it can hold forecast values and ledger identifiers |

The browser never talks to Supabase or any privileged table. The frontend reads **one local file** on the server side at build/dev
time, validates it, and renders it. When no snapshot exists it shows an explicit empty state, or (only on request, only locally) clearly
labelled MOCK data.

## What is real

Every section is assembled from an existing contract; nothing is recomputed scientifically.

| Section | Source (reused, not duplicated) | When it is "unavailable" |
|---|---|---|
| `model_identity` | `attestations/2027/*.json`, `cloud_automation.MODEL_SHA`, stored model bytes in a ledger bundle | attestation missing -> `unverified`; no ledger -> `partially_verified` |
| `historical_performance` | `outputs/seasonal_baseline_comparison/` re-verified against the digests in its own manifest; **test split only**, expanding window; flags `approved_for_modeling`, `2027_data_used`, ... must be false | no outputs dir -> `unavailable`; any digest or flag mismatch -> `integrity_failed` and **no numbers** |
| `ingestion_health` | archived captures per source (`portfolio_health.EXPECTED_SOURCES`, `FEED_STALE_AFTER` = 16 days) and `shadow_ledger_audit.capture_history_of` (valid/invalid captures, N=3 / 24 h retraction states) | no ledger bundle |
| `lineage` | `shadow_ledger_audit.audit` (vintages, hash chain, violations, coverage) and, optionally, `ledger_anchor.verify_anchors` | no ledger bundle |
| `forecasts` | the **primary seven-day vintage** of each target day, only if the audit passed (and anchors, if checked, passed). Otherwise `no_valid_forecast`, a reason per day and **no number** | no ledger, failed audit, failed anchors, day outside the 2027 season, no audited vintage |
| `provisional_2027` | stored diagnostic evaluation snapshots, always `UNAPPROVED`; protocol seal state read from the protocol JSON when present (never decided here); error values withheld when the audit fails | no ledger bundle |
| `registry` | `infra/registry/model_registry.json` (`model_registry.py`): species / water / model; one real entry, no invented future models | never |

`validate_snapshot` is the contract. It is also enforced when the file is built (`SnapshotError`) and mirrored by the frontend's zod
schema. Invariants include: never `MOCK`, always classified private/unapproved, `content_sha256` matches, a forecast number exists only on a `valid`
day, a failed audit never coexists with a valid forecast, no scoring-approved row, no sealed protocol with unresolved decisions, no
credential-looking text.

## Use

```bash
python -m chrome_ai.ops_snapshot --out ../chrome-ai-web/.private/ops/snapshot.json \
    [--backup-dir <verified backup bundle>] [--outputs-dir outputs] [--anchors-repo <anchors clone>] [--as-of YYYY-MM-DD]
```

`--out` is checked **before anything is read or built** and is refused unless it is a new `*.json` file under a `.private/` directory that is
outside this repository, passes through no `public`/`docs`/`static`/`dist`/`build`/`out`/`.next`/`node_modules`/`fixtures`/`screens`/`.github`/`tests`
directory, is not a symlink (a symlinked parent is resolved first, and the *resolved* path must satisfy every rule), and, when it sits in a
git working tree such as the frontend, is git-ignored and untracked. The file is created with `O_EXCL | O_NOFOLLOW`, mode 0600 (parent 0700);
an existing file is never overwritten. The CLI always writes `origin = private_ledger` with the pinned frozen model: it has no flag for
a synthetic snapshot or another model. Without `--backup-dir` the ledger sections say so and
forecasts are `no_valid_forecast`; that is the correct state until an audited ledger bundle is supplied.

Synthetic examples (artificial ledger and numbers, `origin = synthetic_fixture`) used by the frontend's contract tests live in
`docs/ops/examples/` and are regenerated with `PYTHONPATH=.:tests python tests/make_ops_example.py`.

## Protocol seal and frozen-model enforcement

* `protocol_state()` reports `sealed` / `preregistered` only when the seal file is exactly `<sha256>  <protocol file name>` (what
  `scoring_protocol.seal()` of PR #21 writes) and that digest equals the SHA-256 of the exact protocol bytes, no owner decision is unresolved,
  and the protocol states `PREREGISTERED`. A missing seal on a protocol that claims preregistration, a malformed, forged, oversized or symlinked seal,
  or a protocol edited after sealing gives the explicit state `invalid_seal` (not sealed, not preregistered, with `problems`); an unreadable protocol gives
  `invalid_protocol`. When PR #21's `chrome_ai.scoring_protocol` is importable and the file is its own protocol, its drift validation (`all_problems`) is also applied.
  A test proves equivalence with `scoring_protocol.seal_problems` when #21 is present. Owner decisions are listed, never decided.
* `origin = private_ledger` requires `model_sha256 == MODEL_SHA` (the constant in `cloud_automation`; the document's own `pinned_sha256` is not trusted). `origin = synthetic_fixture`
  may use synthetic hashes but carries the exact `synthetic_notice`, and a ledger that stores the frozen model or has an issuance made with it is real and
  cannot be labelled synthetic.

## Not done / limits

* No authenticated backend exists, so the snapshot is produced by an operator-run command, not on a schedule (no schedule or secret was touched).
* A real ledger section has only been exercised with the synthetic ledger; no live backup was read.
* OR/WA salmon and steelhead models do not exist: only the registry type, validation and adapter exist.
* Hashes and statuses are shown; the dashboard approves nothing.

## Operator diagnostics (`diagnostics`)

A private, derived reading of facts the snapshot already holds, so an operator can see *what is wrong and what the runbook says to do* without opening four
other sections. It adds no model, no score, no data source and no forecast number, and it is as private as the rest of the snapshot.

| Part | Content | Derived from |
|---|---|---|
| `ingestion.sources[]` | per source: `status` (`healthy`, `stale`, `never_captured`, `invalid_captures`, `structure_changed`), `last_success_utc`, `age_hours`, `threshold_hours` (16 days, the shared portfolio-health limit), `over_threshold_hours`, `failure_reason`, `operator_action` | the ledger's source captures; for WDFW a "success" is the last capture that parses as a valid page (`wdfw_capture_history`), not merely an accepted one |
| `vintage_window` | the last seven issue days (`as_of` - 6 .. `as_of`), each `present` / `missing` / `pending` / `not_scheduled` with its target day (issue day + 7) and `run_id`; `missing_issue_dates` lists the gaps | `shadow_ledger_audit.primary_vintage_coverage`, i.e. the ledger contract: one audited seven-day-ahead vintage per scheduled issue day. A gap is permanent and never an audit violation |
| `integrity_warnings[]` | `audit_failed`, `audit_review_findings`, `anchors_failed`, `anchors_not_checked`, `model_hash_mismatch`, `model_integrity_failed`, `model_bytes_mismatch`, `model_bytes_not_checked`, `attestation_missing`, `ledger_unavailable`, each with `severity` and the runbook action | the audit report, the anchor check and `model_identity` |

`operator_action` is **quoted** from `chrome_ai.pipeline_alerts.RUNBOOKS` (the text of `docs/OPERATIONS_RUNBOOK.md`), with the workflow name and the document path;
a test proves every suggested step is a runbook step. For a missed issue day the action carries the standing rule: never back-date, re-issue or backfill, and never
treat a missing date as zero catch.

`validate_snapshot` refuses diagnostics that look cleaner than their sources: a stale feed relabelled healthy, an `ingestion_health` "no captures" source that is not
`never_captured`, a failed audit / failed or unchecked anchors / unpinned model hash that is missing from the warnings, a `missing_issue_dates` list that is not exactly
the missing entries, or a window that does not end at `as_of`.

Baseline comparisons are not repeated here: `historical_performance` already carries the verified retrospective model-vs-seasonal-baseline results for the held-out
**test** years only (training metrics are deliberately not reported), and the dashboard labels both splits.

Regenerate the synthetic examples (one of them, `synthetic_degraded_ledger.json`, shows a missed issue day and a failing WDFW page) with
`PYTHONPATH=.:tests python tests/make_ops_example.py`.
