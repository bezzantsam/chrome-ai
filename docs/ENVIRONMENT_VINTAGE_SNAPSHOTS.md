# Environmental vintage snapshots

This layer records which environmental capture the local archive can prove it
had at a forecast cutoff. It is an input boundary. It does not attach catch,
call a model, fill missing days, substitute a station, or splice sensor
generations.

## Clocks

These times stay separate:

| Clock | Meaning |
| --- | --- |
| Observation or event time | When the environment was measured. A daily USGS value is a calendar date with no timezone. |
| Agency publication or revision time | Used only when the source actually supplies an aware timestamp. USGS `last_modified` and an HTTP `Last-Modified` header are not this time. |
| Response completion | `retrieved_utc` on an existing sidecar, or the fetch clock when a new body returns. |
| Local archive availability | The time a complete, hash-valid capture was sealed in this archive. Existing recovery, estuary, and pinned captures do not record it. |
| Forecast cutoff | The instant passed to `snapshot`. |

Strict selection keeps a version only when the capture is complete, its body
hash matches, and local archive availability is an aware timestamp at or
before the cutoff. A missing or unproven archive time is `unavailable`. The
selector does not fall back to a later revised body. A naive timestamp is
`ambiguous_timestamp` and is not read as UTC.

Sealing uses the real clock. A synthetic test may pass a clock. The CLI has
no flag that backdates a seal. A seal clock earlier than response completion
is refused.

## What is selected

Runs use the requests in `DEFAULT_REQUESTS`. River discharge, river
temperature, estuary temperature, and offshore temperature are different
requests. Turbidity maximum, minimum, mean, and median are different
requests. NDBC month files and pinned multi-parameter audits are cited as
candidates and are not selected as one statistic.

The one new official capture this layer adds is USGS `USGS-14246900`
parameter `00060` statistic `00003` for measured days inside 2026-11-01
through 2026-11-07. It is stored under the snapshot staging directory. A
second call returns that seal and does not download again. It does not fill
river temperature or any other statistic.

## Commands

From the `agent/environment-vintage-snapshots` worktree, with its own
virtual environment:

```bash
python -m chrome_ai.environment_vintage_snapshot seal-current-usgs-week \
  --staging artifacts/environment_vintage_snapshots \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issuance_manifest.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issued_shadow_predictions.jsonl \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/noaa_issued_predicted_tides.csv

python -m chrome_ai.environment_vintage_snapshot snapshot \
  --cutoff 2026-01-01T00:00:00+00:00 \
  --staging artifacts/environment_vintage_snapshots \
  --output artifacts/environment_vintage_snapshots/runs \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --estuary-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --pinned-dir /Users/sambezzant/chrome-ai/artifacts/environment

python -m chrome_ai.environment_vintage_snapshot demonstrate \
  --staging artifacts/environment_vintage_snapshots \
  --runs artifacts/environment_vintage_snapshots/runs \
  --report research_results/environment_vintage_snapshot_demonstration.json \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --estuary-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --pinned-dir /Users/sambezzant/chrome-ai/artifacts/environment \
  --preserved-table research_results/environment_feature_table.csv \
  --ridge /Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issuance_manifest.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issued_shadow_predictions.jsonl \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/noaa_issued_predicted_tides.csv

python -m chrome_ai.environment_vintage_snapshot synthetic-report \
  --output research_results/environment_vintage_snapshot_synthetic_results.json
```

`snapshot` and `demonstrate` write a run directory by renaming a finished
temporary directory into place. The same bytes are a replay and are not
opened for write. Different bytes are a conflict and the sealed directory
stays as it was. `synthetic-report` injects clocks and does not read live
captures. That command is a synthetic test, not a historical backdate.

The USGS fetch uses the existing recovery client: HTTPS only, the locked
Bonneville site, three attempts, a 45 second timeout, a 2 MB cap, and the
recovery retry pause. A 404 remains an absence marker, not proof that an
observation never existed.

## Limits

Existing sidecars can show that a response finished on 2026-11-09 or
2026-11-15. They cannot show that the bytes were in this archive at an
earlier forecast. Pinned audits also set forecast availability to
unverified. Those inputs stay unavailable at every cutoff, including a
cutoff after retrieval.

Local hashes and the no-overwrite check are not remote tamper-proof storage.
Nothing here is approved for training or modeling. Publication time for the
sealed discharge week remains unproven. The preserved environment feature
table, Frozen Ridge, and the 2026-11-11 issuance files are read only.
