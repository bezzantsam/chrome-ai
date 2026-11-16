# NOAA CO-OPS and NDBC source-binding acceptance

Independent acceptance of the completed source-binding commit. The suite compares that commit with an oracle that parses the fixture bytes with `Decimal` and `zoneinfo`. The adapter's parser output is not the oracle.

## Pinned commit

Reviewed implementation: `89ff3f80c9cf8bf665b82c7ce797c654c7f643b6`.

Parent: `d8922cf5064a888ad8bb834aa3843c5339cfd414`.

Message: "Bind NDBC and CO-OPS forecast inputs to the captured response bytes."

The acceptance checkout imports `chrome_ai.environment_source_binding` from this worktree. The test `test_source_binding_module_is_the_pinned_commit` requires that file's git blob to equal `89ff3f80c9cf8bf665b82c7ce797c654c7f643b6:chrome_ai/environment_source_binding.py`. Production modules were not edited for this acceptance.

Draft implementation PR #43 remains the owner's PR. This acceptance does not mark it ready and does not merge it.

## Preserved readiness finding

PR #42 remains at `625731d2cbb02cfb323d6c48aa6c87b4aece3dd2`. Its report, its strict xfail `test_missing_required_series_is_not_a_ready_bundle`, and the portable USGS discharge fixture were not edited.

On the pinned commit, `chrome_ai/environment_input_bundle.py` line 1197 is still:

`readiness` is `research_inputs_ready_for_inspection` when `counts["usable"]` is non-zero, and `inputs_not_ready` otherwise.

A bundle with one usable series and required series missing still receives the ready label. Source-binding results below do not change that finding.

## Fixtures

All files under `tests/independent_environment_source_binding_acceptance/fixtures/` are explicit synthetic fixtures. `provenance.json` records `network_download: false`, `copied_from_real_capture: false`, and `remote_authentication: false`. No NOAA response was downloaded for this suite. The implementation's own 2016 and November 2026 fixture files were left untouched and were not used as this oracle.

## Source formats exercised

| Format | What was run |
| --- | --- |
| `ndbc_stdmet_text` | Week, complete day, incomplete day, 2014 boundary, DST file, and the glued header case in the offline suite |
| `ndbc_stdmet_gzip` | Gzip of the same week bytes, sealed and checked against the text oracle |
| `coops_datagetter_json` | Week, complete day, measured zero, flags, sentinels, drift, replacement, manual rejection, dissemination notice, english token, no-data message, Longview |

NDBC station `46029` is request identity taken from the URL filename. The week body does not contain `46029` or the contract string `degrees_C`. The header comment token for WTMP is `degC`. The projection unit is `degrees_C` with `unit_source` `stdmet_header_row` and `station_established_by_body` false.

CO-OPS station `9439040` and the quality flag are in the body. Product, sensor `E1`, interval, timezone, requested units, parser version, sensor generation, and the manual-flag calendar are request or calendar context. The projection records `station_established_by_body` true, `units_established_by_body` false, `sensor_established_by_body` false, and `quality_flags_established_by_body` true. Timestamps in the body have no offset. GMT is the request.

## Independent expected values

NDBC Pacific day 2026-08-01, 18 hours, span 17 hours: WTMP mean 11, WSPD mean 0, WVHT mean 1.2. Hour-0 WDIR token `99` stays a heading. WDIR `999`, WTMP `999.0`, WSPD `99.0`, and `MM` stay missing. Incomplete 2026-08-02 hours 0–4 have partial mean 22, and that partial mean stays unemitted. The 2014 boundary file keeps `10.5` at 2014-01-01T00:00:00Z and excludes the leading 2013-12-31 23:50Z `8.0` row for station 46029. Week 2026-08-01 through 2026-08-07: WTMP 16 `degrees_C`, WSPD 0 `m_per_s`, WVHT 1.2 `meters`.

CO-OPS complete 2026-08-01 mean is 11 `degrees_celsius`. Measured-zero day 2026-08-05 is 0. Flagged samples 16.5, 16.6, 16.7, 16.8, and 16.9 stay rejected, and the one clear sample does not become the daily mean. Sentinel tokens stay missing. Drift day 2014-05-14 stays null. Replacement day 2014-05-15 stays observed. Manual day 2017-01-10 stays null. Notice instant 2026-10-08 23:00Z stays rejected and the Pacific day stays null. Week 2026-08-01 through 2026-08-07 mean is 8 `degrees_celsius`. Quality of an observed complete day is `publication_unproven`.

## Checkpoint against the pinned commit

Target 2026-08-15. Cutoff 2026-08-08T15:00:00Z. Response and archive clock 2026-08-08T14:00:00Z. `run_input_bundle` was called with `capture=False`.

Positive pipeline results, each usable, quality `publication_unproven`, and all three proof flags false:

- WTMP 16 `degrees_C`
- WSPD 0 `m_per_s`
- WVHT 1.2 `meters`
- CO-OPS water temperature 8 `degrees_celsius`

The manifest field `local_hashes_are_remote_tamper_proof_storage` is false. `capture.network_used` is false. An honest text seal and an honest gzip seal both satisfy `_payload_mismatch` against their own bytes.

Adapter row tokens, record status, and exclusion reasons match the independent oracle for the week columns, the gzip copy, the sentinel day, WDIR, the 46029 boundary file, the CO-OPS week, flags, measured zero, sentinels, drift, replacement, manual rejection, and the dissemination notice.

## Negative results

Offline claim checker, acceptance hash recomputed after each edit, remote authentication false, and the unsigned-capture limitation kept out of the defect list:

- NDBC numeric, unit, statistic, timestamp, quality, parser version, station-as-body-field, parameter swap, and sentinel-as-zero
- NDBC incomplete partial mean 22 emitted after a rewritten hash
- CO-OPS sensor `E2`, product claimed as a body field, parser version, quality, unit, and restored rejected value 16.5

Pinned adapter and pipeline:

- Seal unit changed to `degrees_F`, `scientific_binding_sha256` recomputed, and `source_binding.derived_output_sha256` recomputed. Disagreement is `unit_not_supported_by_body`. The body projection remains `degrees_C`. The pipeline request was also `degrees_F`. The published value is null and the unavailable reason is `unit_not_supported_by_body`.
- Proof flags set true on an otherwise matching seal. The body rows stay the oracle rows. The disagreement is `local_hash_does_not_prove_remote_or_historical_availability`. That code is separate from a value or unit defect.
- Plain stdmet bytes with a URL ending `.txt.gz` return `request_url_does_not_match_family`.
- Station 46243 against the 46029 boundary file returns `source_body_unparseable` and no projection. The oracle names that hard error `observation_outside_2014`. No `10.5` mean is emitted.
- English request URL returns `unit_not_supported_by_body` and no projection.
- No-data message returns `api_reported_no_data` and no projection.
- Longview body `9440422` returns `refusing_to_splice_another_station` and no projection.
- The five-hour incomplete NDBC day sealed alone does not publish a week mean. Its row tokens remain the hourly observations.

Freshness clocks sit outside the offline acceptance hash. A response and archive after the cutoff are chronology defects. They are separate from parser and body defects, and separate from the unsigned-capture limitation.

## Local execution

Command: `python -m pytest tests/independent_environment_source_binding_acceptance -q -ra`

| Python | Passed | Failed | Skipped | Expected failures |
| --- | ---: | ---: | ---: | ---: |
| 3.14.7 | 28 | 0 | 0 | 0 |
| 3.11.15 | 28 | 0 | 0 | 0 |
| 3.12.16 | 28 | 0 | 0 | 0 |

Pytest 9.2.0 in each dedicated virtualenv. A skip would not count as a pass. This run has no skip. The GitHub Actions counts below are the job summaries for the two acceptance commits.

The socket `connect` hook in this package's `conftest.py` refuses network connections during the suite.

## GitHub Actions on fa8ca628

Checkout is depth 1, so commit `89ff3f80c9cf8bf665b82c7ce797c654c7f643b6` was not present as a git object. `test_source_binding_module_is_the_pinned_commit` failed before it could compare the module. The checkpoint and the other acceptance tests passed. This was a harness failure. The scientific results above came from the local runs, which have the full commit.

| Run | Workflow | Python | Passed | Failed | Skipped | Expected failures |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 43857186867 pull_request | source-binding acceptance | 3.11 | 27 | 1 | 0 | 0 |
| 43857186867 pull_request | source-binding acceptance | 3.12 | 27 | 1 | 0 | 0 |
| 43857177674 push | source-binding acceptance | 3.11 | 27 | 1 | 0 | 0 |
| 43857177674 push | source-binding acceptance | 3.12 | 27 | 1 | 0 | 0 |
| 43857186915 pull_request | research tests | 3.11 | 460 | 1 | 4 | 0 |
| 43857186915 pull_request | research tests | 3.12 | 460 | 1 | 4 | 0 |

The one failure in every job is the pin test. The module blob recorded from the pinned commit is `64e69367424025e1f9960a362045983d05e1b473`. A later checkout compares the working file with that blob. When the commit object is present, the test also checks that the commit is an ancestor and that its stored blob matches.

## GitHub Actions on b625981

Head `b62598188e320e3ff650c89421bc7b67e3f19ca4`. Parent `fa8ca628e4394f57335a401a440a01e8ab44dffe`. All three runs completed with conclusion success. Pytest printed no failures and no expected failures. The acceptance jobs printed no skips. The research jobs printed 4 skips in the broader suite. This acceptance package contributed none of those skips.

| Run | Workflow | Python | Passed | Failed | Skipped | Expected failures |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 43857696822 pull_request | source-binding acceptance | 3.11 | 28 | 0 | 0 | 0 |
| 43857696822 pull_request | source-binding acceptance | 3.12 | 28 | 0 | 0 | 0 |
| 43857688943 push | source-binding acceptance | 3.11 | 28 | 0 | 0 | 0 |
| 43857688943 push | source-binding acceptance | 3.12 | 28 | 0 | 0 | 0 |
| 43857696857 pull_request | research tests | 3.11 | 461 | 0 | 4 | 0 |
| 43857696857 pull_request | research tests | 3.12 | 461 | 0 | 4 | 0 |

## Remaining untested assumptions

The production scientific digest covers the seal's rows, dates, units, sensors, station, and parser version. It does not cover the derived daily or week mean. The bundle recomputes that mean from the body. This suite did not find a sealed daily-mean field that could be rewritten while leaving the rows unchanged.

The adapter rejects `units=english` before sample conversion. The offline oracle still computes 32 F as 0 C for an english request, and that day stays incomplete. The adapter does not emit that 0 C sample. A metric URL over the same token `32` would be read as 32 C, because the body does not carry the unit. That pairing was refused at the english URL and was not published as a week mean.

CO-OPS URL `begin_date` and `end_date` are not compared with the observation span in the body. One metric contract URL was used for every CO-OPS projection.

Sensor-generation labels stay calendar rules. Drift and manual rows are rejected by the adapter. The week bundle's `sensor_generation` string was not asserted.

The implementation's historical and realtime fixture files were not reparsed by this oracle. No live NOAA service was called. An unsigned local capture remains unauthenticated history even when the body and the projection agree.
