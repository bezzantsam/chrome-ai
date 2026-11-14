# Public historical-data release builder (review-only candidate)

Issue: [#10](https://github.com/bezzantsam/chrome-ai/issues/10). Module: `chrome_ai/public_release.py`.
Contract: `docs/contracts/` (v2 candidate, v2 promoted, legacy v1). Ownership: `docs/PUBLIC_CONTRACT_OWNERSHIP.md`.

**Status: operational as a local, offline candidate builder. Nothing is published.**
No code path copies to a public location, uploads, commits, deploys or contacts a network.

| Already operational (reused unchanged) | Added by this work | Proposed, not built |
|---|---|---|
| `staging.parse_wdfw` / `aggregate_wdfw` (closure, no-sample, stratum rules) | Deterministic candidate builder, verifier, promoted-payload formatter | Manifest signatures (e.g. signed commits) |
| `history.published_years`, snapshot `manifest.json` SHA convention | Privacy and model-data denylist, schema pins, negative tests | A CI job in the public repository that runs structural `verify` |
| Fail-closed, review-only rules in `AGENTS.md` | Contract v2 (candidate and promoted schemas) | Moving the canonical contract to the public site repository |

## Scope

Reviewed **August 2026** WDFW Buoy 10 **Chinook** observations only: sampled anglers, retained
Chinook and their ratio. No Coho, other years, tides, forecasts, model output, accuracy
statistic, or 2027 data. **Schema scope is deliberately unchanged:** sampled boats and the
excluded-date diagnostics stay in the internal `review-detail.json`. A public field for either
will be discussed only after a real consumer need is established.

## Two payload states, two contracts

| | Candidate (`chrome-public-observations-v2.candidate.schema.json`) | Promoted (`...v2.promoted.schema.json`) |
|---|---|---|
| `publication_status` | `candidate_not_promoted` | `approved_public_historical` |
| Review time | `reviewed_as_of_utc` | `reviewed_as_of_utc` |
| Release time | **none** (a candidate never claims a release) | `released_at_utc` |
| Link to candidate | n/a | `candidate_payload_sha256` |
| Where it may live | the git-ignored `artifacts/` folder | only the independently managed public site, via a human-reviewed PR |

Compatibility: the v1 schema (status `independently_reviewed_public_historical`,
`released_at_utc`, `source_updated_on`) is **unchanged and pinned byte for byte** as legacy.
v2 is a new versioned contract (`schema_version: 2`), so nothing was renamed under an unchanged
pin. v1 consumers are not affected; they simply do not receive v2 payloads. v2 renames
`source_updated_on` to `source_captured_on`, drops `released_at_utc` from candidates and adds
`reviewed_as_of_utc`. Both sides are tested (each payload kind validates against its own
schema and is rejected by the other).

### Source timestamp semantics
`source_captured_on` is the date the exact source bytes identified by `source_sha256` were
captured. It is **not** a WDFW modification date, and the baseline limitations say so. There is
deliberately no `agency_updated_on`: WDFW's page exposes no reliable dated evidence. If the
agency ever publishes one, it can be added in a later contract version.

## Commands

All commands are offline. Parsing needs `requirements-research.txt`; structural verification
needs only the Python standard library.

```bash
# 1. Build a candidate (three files; refuses to overwrite different content)
python -m chrome_ai.public_release build \
  --source-html path/to/wdfw_buoy10_index.html \
  --review-record path/to/review-record.json \
  --output-dir artifacts/public_release_candidate/buoy10-chinook-2026-08-v1
# (or --snapshot-dir artifacts/source_refresh, which checks manifest.json status/URL/SHA)

# 2a. FULL verification: re-derive from the original bytes and compare byte for byte
python -m chrome_ai.public_release verify --candidate-dir <dir> \
  --source-html ... --review-record ...

# 2b. WEAKER structural-only verification (no source, no review record)
python -m chrome_ai.public_release verify --candidate-dir <dir>

# 3. Structurally match an approval record to the candidate (NOT an authority check)
python -m chrome_ai.public_release check-promotion --candidate-dir <dir> --approval approval.json

# 4. Format the promoted payload into ONE new local file outside the candidate directory
python -m chrome_ai.public_release render-promoted --candidate-dir <dir> \
  --approval approval.json --output promoted-payload.json
```

`--as-of YYYY-MM-DD` sets the validation date (default today) and never changes output bytes.
Failures print `REFUSED: <reason>`, exit 2, and a failed build writes nothing.

### What structural-only verification does and does not prove
It checks that the three files are canonical, schema-valid, free of denylisted fields and
personal data, and agree with each other (hashes, counts, fingerprint, dates, release id,
contract pins). It prints "WEAKER CHECK" on stderr and reports
`"verification": "structural_only"`. It does **not** prove the numbers match WDFW's report: only
the full rebuild does. A consumer repository can run the weaker check in CI only if it vendors
`chrome_ai/public_release.py` and the two v2 schema files in the same `docs/contracts/` layout;
that vendoring is **proposed, not done**.

## Inputs

1. **Original WDFW HTML bytes** whose SHA-256 equals the review record pin.
2. **Review record** (strict key set, no identities), `record_version` 2:

```json
{
  "record_version": 2,
  "release_id": "buoy10-chinook-2026-08-v1",
  "decision": "approved_for_descriptive_2026_history_only",
  "source_sha256": "<64 hex: original WDFW HTML>",
  "observations_fingerprint_sha256": "<64 hex: sha256 of canonical JSON of the public rows>",
  "expected_counts": {"observed_days": 31, "sampled_anglers": 5087, "retained_chinook": 1373},
  "source_captured_on": "2026-11-13",
  "reviewed_as_of_utc": "2026-11-13T00:00:00Z",
  "extra_limitations": ["optional extra sentence, 10-600 characters"]
}
```

Wall-clock time is never read when building, so the same inputs give the same bytes.

## Outputs (`candidate/`)

| File | Audience | Content |
|---|---|---|
| `chrome-public-observations-v1.candidate.json` | the only file that may ever move toward a consumer | v2 candidate payload (file name kept for continuity with existing tooling) |
| `review-detail.json` | internal reviewers, **never publish** | sampled boats, per-day retention note, excluded dates with reasons, source dates outside scope |
| `manifest.json` | reviewers and CI | `candidate_not_promoted`, authority flags, source SHA, both schema pins, counts, fingerprint, file hashes |

## What is checked (fail closed)

* **Source:** SHA-256 equals the pin; HTML naming Buoy 10; a 2026 table exists; **no post-2026
  season heading**; parser rejects block the build; duplicate or multi-row dates refused; any
  row dated after `--as-of` refused.
* **Effort and counts:** integers; sampled anglers at least 1; retained Chinook at least 0;
  ratio recomputed from the integers (tolerance 1e-6) and at most 2.
* **Review pins:** observed days, total anglers, total retained Chinook and the observed-data
  fingerprint must equal the reviewed values.
* **Missing is not zero:** unsampled, zero-effort, Chinook-closed, unavailable and unlisted days
  are excluded and recorded with a reason in `review-detail.json`; a sampled day with zero
  retained fish is a real zero.
* **Schema:** pinned by SHA-256, enforced by a small built-in validator that refuses schema
  keywords it does not implement. `jsonschema` is optional; tests cross-check with it if present.
* **Privacy and authority:** a denylist of key names (forecast, prediction, model, skill,
  probability, error metrics, accuracy, ridge, shadow, attestation, artifact, email, phone,
  name, reviewer, review, rating, guide, customer, user, author, credentials) and of value
  patterns (emails, phones, database/credential URLs, private configuration names, reviewer
  attribution, web addresses, any "2027") applies to the review record, payload, detail,
  manifest and approval record. A candidate directory must hold exactly three files.

## Promotion policy (human review, not a JSON field)

1. The builder produces a **candidate only**; nothing is copied, uploaded or deployed.
2. The approval JSON (`declared_approver_role: principal`, hashes, dates) is **unauthenticated
   text**. It is not an identity check, a signature, or proof that the principal approved
   anything. `check-promotion` is a **structural hash-matching helper, not an authority gate**
   and says so on every run (`authority_verified: false`).
3. The only real authorization is **authenticated repository review**: a human opens a pull
   request in the independently managed public Chrome-AI site containing **only the explicitly
   approved promoted payload**, and branch protection plus required reviewers decide whether
   it merges. Signed commits or manifest signatures are a possible later addition.
4. `render-promoted` is formatting only: it writes one new `.json` file outside the candidate
   directory and never overwrites. It is a convenience for step 3, not a release.
5. Nothing in this repository can write to the public repository.

## Safe delivery to the independent site (proposed, not implemented)

A static, versioned, hash-pinned file is added to the public repository by the reviewed PR in
the policy above. The site needs no service-role key, no database URL and no runtime call into
this repository. A digest pin plus review is a check, not an immutable attestation.

## Tests

`tests/test_public_release.py` (offline, synthetic fixtures). Optional golden check against the
real archived WDFW bytes:

```bash
python -m pytest tests/test_public_release.py -q
CHROME_AI_WDFW_GOLDEN_HTML=path/to/wdfw_buoy10_index.html \
CHROME_AI_REVIEWED_ARTIFACT_JSON=path/to/chinook-2026-reviewed.json \
  python -m pytest tests/test_public_release.py -q
```
