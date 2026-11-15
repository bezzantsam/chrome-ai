# Local 2027 shadow-forecast rehearsal

This rehearsal exercises one local path: source snapshot, feature construction, inference, a first-write sealed issuance, a separate later observation, and evaluation. It does not download agency files, open a database, refit the pinned Ridge candidate, or score a real 2027 fishery.

There are two modes, and their results stay in separate sections.

Synthetic acceptance uses a deterministic tide fixture and a Ridge model fit inside the process on made-up rows. The model, inputs, outputs, and the later-observation MAE are synthetic. The model SHA-256 is not `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`.

Frozen-candidate replay reads the existing pinned Ridge file and an existing NOAA tide capture. It checks the model SHA-256 before inference. It does not replace, repin, or promote that file. The tide bytes keep the capture timestamp already recorded on that issuance. The rehearsal clock is injected and simulated. A replay is not a forecast that was issued on the original capture date, and it is not evidence that later-downloaded data were available then.

WDFW retained CPUE is the only target. The rate is kept fish per sampled angler, not a probability of catch. An ODFW encounter series is refused. Attached observations are checked for time and identity, then excluded from the feature row. Model inputs are August day and NOAA astronomical high, low, and range, in that order. Station `9439040`, datum MLLW, heights in feet, timezone America/Los_Angeles.

The default as-of is `2027-07-25T20:00:00+00:00`, which is 13:00 Pacific. The scoring vintage is the single fishing date seven Pacific calendar days later, `2027-08-01`. `issue(..., primary_horizon_days=7)` selects that row before the issuance directory is created. The other August rows stay in the ledger and are not that vintage. A missing, closed, unsampled, or zero-effort outcome stays missing and is not stored as zero catch.

The issuance manifest written by `issue()` is not rewritten after it is sealed. The dry-run contract is a separate `dry_run_seal.json`. Evaluation writes outside that folder and checks the manifest, ledger, tide bytes, and seal hash before and after it scores. The later observation in this command is a synthetic fixture even when the model is the pinned candidate.

## Command

From this worktree, with the project virtualenv. The frozen paths below are the local read-only candidate and the 2026-11-11 NOAA capture. If either file is missing, or the model hash does not match the pin, the command exits with a specific error and does not create the output directory or a success summary. `--output-root` must be a new directory; an existing issuance is left unchanged and the command fails closed. An identical summary already at `--summary-json` is left byte for byte. A different summary at that path fails closed.

```bash
PYTHONPATH=. python -m chrome_ai.shadow_dry_run --mode rehearsal \
  --model /Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json \
  --tide-snapshot /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/noaa_issued_predicted_tides.csv \
  --tide-manifest /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issuance_manifest.json \
  --output-root /tmp/chrome-shadow-rehearsal \
  --summary-json research_results/shadow_release_rehearsal.json
```

Synthetic acceptance alone, without the pinned candidate:

```bash
PYTHONPATH=. python -m chrome_ai.shadow_dry_run \
  --output-root /tmp/chrome-shadow-dry-run \
  --summary-json research_results/shadow_dry_run_acceptance.json
```

The summary records `real_fisheries_performance: false` and `prospective_skill_claim: false` on both sections. Two synthetic replays on the same interpreter match byte for byte. The checked-in summary is evidence from the interpreter that produced it, not a cross-version numeric oracle. GitHub CI does not have the gitignored model file. The suite fails closed on that absence and does not skip. A passing fail-closed test is not a successful candidate replay. The committed rehearsal JSON plus a local run of the command above, on a machine that has the pinned model and the 2026-11-11 capture, is the success record.

This branch also contains `.github/workflows/chrome-ai-integration.yml`. That job runs the same `pytest tests` suite with `CHROME_AI_REQUIRE_INTEGRATION=1` against disposable PostgreSQL and moto. A green job is not a branch-protection required check.

## Tests

These tests already run in the unit job `pytest tests` from `.github/workflows/chrome-ai-tests.yml`.

```bash
PYTHONPATH=. python -m pytest tests/test_shadow_dry_run.py tests/test_primary_scoring_vintage.py -q --tb=short -p no:cacheprovider
PYTHONPATH=. python -m pytest tests -q --tb=line -p no:cacheprovider
```

Behaviors covered: one designated seven-day scoring record; outcomes kept out of issuance features; missing, closed, unsampled, and zero-effort observations not converted to zero catch; WDFW retained CPUE refused when mixed with an ODFW or encounter series; wrong model and input hashes rejected before an issuance directory exists; a repeated or interrupted run cannot overwrite a sealed issuance; evaluation cannot modify the sealed forecast; tampering, duplicate observations, and invalid timestamps fail closed; synthetic results cannot be labeled as real-candidate or prospective performance.

## Still blocked for deployment

Remote immutable storage is not verified by this rehearsal. The production scheduler is not activated here, and the live database is not opened. PR #22's reconstructed schema is not fingerprinted against the live project until `CHROME_AI_SCHEMA_DSN` is set to a read-only session-pooler URI and `python -m chrome_ai.ledger_schema fingerprint` is run. Those migrations must not be applied from this work. A green integration job is not a branch-protection required check. This drill does not promote the Ridge candidate and does not revive the residual-tide experiment. Synthetic acceptance, a historical replay of previously captured bytes, and prospective evaluation of 2027 outcomes stay separate. Missing 2027 WDFW outcomes block accuracy validation only.
