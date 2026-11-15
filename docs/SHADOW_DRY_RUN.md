# Local 2027 shadow-forecast dry run

This is a synthetic acceptance drill for the Buoy 10 Chinook shadow path. It freezes one local issuance from bytes already in hand. It does not download agency files, open a database, refit the pinned Ridge candidate, or score a real 2027 fishery.

WDFW retained CPUE is the only target. The rate is kept fish per sampled angler, not a probability of catch. An ODFW encounter series is refused. Attached observations are checked for time and identity, then excluded from the feature row. Model inputs are August day and NOAA astronomical high, low, and range.

The default as-of is `2027-07-25T20:00:00+00:00`, which is 13:00 Pacific. The scoring vintage is the fishing date seven Pacific calendar days later, `2027-08-01`. The other August rows stay in the ledger and are not that vintage. A missing later outcome stays missing. A closed day or a zero-effort day is not stored as zero catch.

The issuance manifest written by `issue()` is not rewritten after it is sealed. The dry-run contract is a separate `dry_run_seal.json`. Evaluation writes outside that folder and checks the manifest, ledger, tide bytes, and seal hash before it scores.

## Command

From this worktree, with the project virtualenv:

```bash
PYTHONPATH=. python -m chrome_ai.shadow_dry_run \
  --output-root /tmp/chrome-shadow-dry-run \
  --summary-json research_results/shadow_dry_run_acceptance.json
```

The summary records `synthetic_acceptance: true` and `real_fisheries_performance: false`. Its model SHA-256 is the fixture fit in that interpreter. It is not `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`. Two replays on the same interpreter match byte for byte. The checked-in summary is evidence from the interpreter that produced it, not a cross-version numeric oracle.

The local Python 3.14.7 run froze 31 August rows. The primary row is 2027-08-01, predicted retained CPUE 0.13085268469305514, with fixture tides 8.01 / -0.99 / 9.0. No observation row entered the features. That number is the synthetic fixture's output, not a fisheries-performance claim.

## Tests

```bash
PYTHONPATH=. python -m pytest tests/test_shadow_dry_run.py -q --tb=short -p no:cacheprovider
PYTHONPATH=. python -m pytest tests -q --tb=line -p no:cacheprovider
```

Failure cases covered with synthetic fixtures: missing source, duplicate natural key, stale observation, checksum mismatch, naive as-of, as-of after the reference clock, snapshot retrieved after as-of, future observation, same-day outcome, ODFW encounter target, closed catch stored as zero, and a rewritten manifest or seal.

## Still blocked for deployment

Remote immutable storage is not verified. The production scheduler and the live database are not part of this drill. PR #22 still needs a read-only fingerprint before its reconstructed 2027 tables can be trusted, and those migrations must not be applied to the live project from this work. PR #23 remains a merge conflict. This drill does not promote the Ridge candidate and does not revive the residual-tide experiment.
