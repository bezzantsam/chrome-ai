# Public historical-data release builder (review-only candidate)

Issue: [#10](https://github.com/bezzantsam/chrome-ai/issues/10). Module: `chrome_ai/public_release.py`.

**Status: operational as a local, offline candidate builder. Nothing is published.**
There is no code path that copies, uploads, commits, deploys or contacts a network.
The principal alone decides whether a candidate becomes a public release.

| Already operational (reused unchanged) | Added here | Proposed, not built |
|---|---|---|
| `staging.parse_wdfw` / `aggregate_wdfw` (closure, no-sample and stratum rules) | Deterministic exporter, verifier and promotion *checker* | Signing the manifest (e.g. git commit signature or sigstore) |
| `history.published_years`, snapshot manifest SHA convention | Privacy and model-data denylist, schema pin, negative tests | A CI job in the public repo that runs `verify` on every data PR |
| Fail-closed, review-only rules in `AGENTS.md` | `docs/contracts/` vendored copy of the proposed v1 contract | Contract v1.1 (see "Contract alignment") |

## Scope

Reviewed **August 2026** WDFW Buoy 10 **Chinook** observations only: sampled anglers,
retained Chinook, and the ratio of the two. No Coho, no other years, no tides, no
forecasts, no model output, no accuracy statistic, no 2027 data of any kind.

## Commands

All commands are offline and need only `requirements-research.txt`.

```bash
# 1. Build a candidate (writes three files; refuses to overwrite different content)
python -m chrome_ai.public_release build \
  --source-html path/to/wdfw_buoy10_index.html \
  --review-record path/to/review-record.json \
  --output-dir artifacts/public_release_candidate/buoy10-chinook-2026-08-v1
# (or --snapshot-dir artifacts/source_refresh, which checks manifest.json status/URL/SHA)

# 2. Independently re-derive the candidate from the original bytes and compare byte for byte
python -m chrome_ai.public_release verify --source-html ... --review-record ... \
  --candidate-dir artifacts/public_release_candidate/buoy10-chinook-2026-08-v1

# 3. Check a principal approval record against the candidate. This promotes nothing.
python -m chrome_ai.public_release check-promotion \
  --candidate-dir artifacts/public_release_candidate/buoy10-chinook-2026-08-v1 \
  --approval path/to/principal-approval.json
```

`--as-of YYYY-MM-DD` sets the validation date (default today). It never changes the
output bytes. Failures print `REFUSED: <reason>` and exit 2; a failed build writes nothing.
`artifacts/` is git-ignored, so a candidate cannot be committed by accident.

## Inputs

1. **Original WDFW HTML bytes** (from `refresh_sources` snapshots or the private source
   archive). The SHA-256 must equal the pin in the review record.
2. **Review record** (principal-controlled JSON, strict key set, no identities):

```json
{
  "record_version": 1,
  "release_id": "buoy10-chinook-2026-08-v1",
  "decision": "approved_for_descriptive_2026_history_only",
  "reviewed_on": "2026-11-13",
  "source_sha256": "<64 hex: original WDFW HTML>",
  "observations_fingerprint_sha256": "<64 hex: pinned observed-data fingerprint>",
  "expected_counts": {"observed_days": 31, "sampled_anglers": 5087, "retained_chinook": 1373},
  "source_updated_on": "2026-11-13",
  "release_as_of_utc": "2026-11-13T00:00:00Z",
  "extra_limitations": ["optional extra sentence, 10-600 characters"]
}
```

The fingerprint is `sha256(canonical_json(observations))` over the exact public rows.
Wall-clock time is never read when building, so the same inputs give the same bytes.

## Outputs (`candidate/`)

| File | Audience | Content |
|---|---|---|
| `chrome-public-observations-v1.candidate.json` | the only file a consumer may ever receive | exact v1 contract payload |
| `review-detail.json` | internal reviewers, **never publish** | sampled boats, per-day retention note, every excluded date with a reason, source dates outside scope |
| `manifest.json` | reviewers and CI | `status: candidate_not_promoted`, authority flags, source SHA, schema pin, counts, fingerprint, file hashes |

All files are canonical JSON (sorted keys, compact separators, ASCII, one trailing newline).

## What is checked (fail closed)

* **Source:** SHA-256 equals the pin; HTML containing Buoy 10; a 2026 table exists; **no
  post-2026 season heading**; parser rejects (bad dates, unknown cells) block the build;
  duplicate or multi-row dates are refused; any row dated after `--as-of` is refused.
* **Effort and counts:** integers only, sampled anglers at least 1, retained Chinook at
  least 0, ratio recomputed from the integers (tolerance 1e-6) and at most 2.
* **Review pins:** observed days, total anglers, total retained Chinook and the
  observed-data fingerprint must equal the reviewed values.
* **Missing is not zero:** the existing parser's classification decides inclusion.
  Unsampled days, zero-effort rows, Chinook retention closed or not allowed, unavailable
  counts and dates absent from WDFW's table are **excluded** and recorded with a reason in
  `review-detail.json`. A day sampled with zero retained fish is a real zero and is
  included. Excluded days never alter any denominator.
* **Schema:** the vendored contract is pinned by SHA-256 (`SCHEMA_SHA256`); a small
  built-in validator enforces it and refuses any schema keyword it does not implement.
  `jsonschema` is not a dependency; the tests cross-check with it when it is installed.
* **Privacy and authority:** a denylist of key names (forecast, prediction, model, skill,
  probability, mae/rmse/r2, accuracy, ridge, shadow, attestation, artifact, email, phone,
  name, reviewer, review, rating, guide, customer, user, author, secret/token/credential,
  DSN...) and value patterns (emails, phone numbers, database/credential URLs, private
  configuration names, reviewer attribution, web addresses, any "2027") is applied to the
  review record, payload, detail and manifest. The candidate directory must hold exactly
  the three files; extra files such as `*.pkl`, `*.joblib` or attestations are refused.

## Promotion gate

1. The exporter produces a **candidate only**. `manifest.json` states `promoted: false`,
   `auto_publish: false`, `principal_promotion_required: true`.
2. The principal writes an approval record (no name, only the role):

```json
{"approval_version": 1, "decision": "approved_for_public_release",
 "approver_role": "principal", "release_id": "...",
 "payload_sha256": "...", "manifest_sha256": "...", "approved_on": "2026-11-13"}
```

3. `check-promotion` verifies that the record matches the candidate's hashes, ids and
   dates, then prints `promotable: true, actions_taken: []`. It copies nothing.
4. A human then opens a pull request in the public frontend repository containing
   **only** the payload file. That repository's CODEOWNERS and its own pinned hashes are
   the final gate. Nothing in this repository can write to it.

## Proposed safe delivery to the independent site (not implemented)

Static, versioned, hash-pinned file committed to the public repository by a reviewed PR.
The site needs no service-role key, no database URL and no runtime call into this
repository. The public repository's CI can run `verify` (without `--source-html`) to
re-check schema, privacy denylist and self-consistency of the payload and manifest.
A digest pin plus review is a *check*, not an immutable attestation.

## Contract alignment and open points

The payload is exactly the proposed `chrome-public-observations-v1` object
(`source_updated_on` and `limitations` included) and validates against it.
Points where the contract and the user's requirements diverge, kept outside the payload
rather than breaking the contract:

* **Sampled boats** are required by this ticket but the v1 observation object has
  `additionalProperties: false`. Boats are kept in `review-detail.json`. A v1.1 could add
  an optional `sampled_boats`.
* **Exclusions** (closed, unsampled, unlisted) are kept in `review-detail.json`. The
  contract only says such dates must be omitted; a v1.1 could publish an optional list.
* **`publication_status`** is a constant `independently_reviewed_public_historical`.
  A candidate file carries it before promotion, so `manifest.json` and the file name
  (`.candidate.json`) carry the real state. Consider a `candidate` value or renaming at
  promotion.
* **`source_updated_on`**: WDFW's page exposes no machine-readable update date. The
  review record supplies it, meaning "the date this exact source SHA was captured".
* **`released_at_utc`** comes from the review record's `release_as_of_utc`, not the
  clock, to keep output deterministic. Promotion should use a date on or after it.
* The contract schema in `docs/contracts/` is a verbatim copy of the one in the
  `chrome-ai-web` prototype; its `$id` still points at the RateMyGuidePNW repository.

## Tests

`tests/test_public_release.py` (offline, synthetic fixtures). Run:

```bash
python -m pytest tests/test_public_release.py -q
# optional golden check against the real archived WDFW bytes
CHROME_AI_WDFW_GOLDEN_HTML=path/to/wdfw_buoy10_index.html \
CHROME_AI_REVIEWED_ARTIFACT_JSON=path/to/chinook-2026-reviewed.json \
  python -m pytest tests/test_public_release.py -q
```
