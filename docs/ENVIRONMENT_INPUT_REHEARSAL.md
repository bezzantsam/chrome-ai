# Environmental input rehearsal

Research-only inputs for one forecast target. This command does not fit a model, attach catch outcomes, or issue a public forecast. Nothing here is approved for training or modeling.

The base is the validated vintage repair `bb72d6928d3ec465a6beea1a8ec2dfb750706c50`. The original snapshot implementation `d4c8abf8736e66bbc025d5ff3b270a3bd53f43e2` is not treated as the repaired selector.

For target date T the issue cutoff is the America/Los_Angeles calendar day T minus 7. The observation window is T-14 through T-8. The cutoff instant has to fall on that cutoff day. The bundle does not invent the instant from the date.

## Offline replay

```bash
python -m chrome_ai.environment_input_bundle replay \
  --cutoff 2026-11-08T16:00:00+00:00 \
  --target 2026-11-15 \
  --staging artifacts/environment_input_rehearsal/real/staging \
  --output artifacts/environment_input_rehearsal/real/runs \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --estuary-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --pinned-dir /Users/sambezzant/chrome-ai/artifacts/environment \
  --label real-captured-input
```

`2026-11-08T16:00:00+00:00` is 08:00 Pacific on the issue day for target `2026-11-15`. The window is `2026-11-01` through `2026-11-07`. A second run of the same command returns the sealed bundle and does not read newer captures.

## Bounded capture

```bash
python -m chrome_ai.environment_input_bundle capture \
  --cutoff 2026-11-08T16:00:00+00:00 \
  --target 2026-11-15 \
  --staging artifacts/environment_input_rehearsal/capture/staging \
  --output artifacts/environment_input_rehearsal/capture/runs \
  --attempts 3 \
  --timeout 45 \
  --max-bytes 2000000 \
  --min-interval 1 \
  --label bounded-capture
```

This is a manual opt-in. It uses `public_fetch` for USGS daily values, NDBC realtime2, and a CO-OPS datagetter water-temperature request, with at most 3 attempts, a 45 second timeout, a 2_000_000 byte cap, and a pause between requests. Fresh seals keep the retrieval clock. A CO-OPS datagetter body can be sealed when capture is invoked. The corrected estuary table stays pinned when no CO-OPS body is selected, and it is still not a vintage seal. This rehearsal did not execute the network command. Tests inject the reader. Source-byte binding for the NOAA bodies is described in `ENVIRONMENT_SOURCE_BINDING.md`.

## Request readiness

Every series in a request is required. This contract has no optional-series setting. `research_inputs_ready_for_inspection` requires a nonempty request and every requested series to satisfy the existing usability rules. A partial result remains in the bundle with each series value and reason, and the bundle readiness is `inputs_not_ready`. Missing values stay null. `success_declared` stays false. Training, modeling, and public-forecast approvals stay false. A ready research-input bundle is evidence that the requested series were usable for inspection. It is not a measure of forecast accuracy and it is not permission to publish.

An empty request, a repeated identity, two declarations of one series that disagree, or a family other than `usgs`, `ndbc`, or `coops` is refused before publication. Replay of a sealed run returns that run's readiness decision and input hashes.

## Measured real run

Target `2026-11-15`, cutoff `2026-11-08T16:00:00+00:00`. 13 required series: 0 usable, 13 unavailable.

The sealed USGS-14246900 discharge week is on disk. Response completion `2026-11-15T20:16:57.377094+00:00` and local archive `2026-11-15T20:16:57.388373+00:00` are both after the cutoff, so the selector reason is `response_completed_after_cutoff`. The seven provisional values 109000, 117000, 115000, 123000, 140000, 145000, and 140000 are evidence only. They are not the input value.

The other twelve series are unavailable. Twelve non-estuary series are `unavailable_at_cutoff` because their captured responses complete after this cutoff. The Astoria estuary series is `corrected_daily_table_has_no_capture_seal`. River temperature, turbidity maximum, minimum, and median, and offshore temperature are not filled from discharge or from each other.

## Estuary pin

Repair `c82358ac6bc36de5f2c9f7d685f45121eca71fd2` (draft PR 36). Acceptance `fa6745dfb1cb5efc9374ca97144be460cf5f0d5f` (draft PR 38). The corrected daily table remains research evidence. It was not copied into this branch and it is not a forecast input.

## Synthetic acceptance

`research_results/environment_input_rehearsal/1/synthetic_acceptance.json` is visibly synthetic. Positive controls produce means 40 (approved), 4 (provisional), 0 (measured zeros), and 20 (newer eligible revision). Missing days, rejected QC, a tampered revision, a stale observation, a corrupted body, a Pacific date boundary, and an interrupted directory stay unavailable. Replaying the approved run keeps 40 after a newer capture is added.

## Dependencies still open

Recovery, estuary, and pinned sidecars have no `local_archive_available_utc`, so they cannot become historical inputs. NDBC and CO-OPS publication times remain unproven. No sealed capture for this window is archived on or before `2026-11-08`. A bounded capture can seal a new retrieval only at the real clock, which does not make it available at this earlier cutoff.
