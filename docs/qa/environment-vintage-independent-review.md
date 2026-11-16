# Independent environmental vintage snapshot review

Reviewed commit: `d4c8abf8736e66bbc025d5ff3b270a3bd53f43e2`

Worktree: `/Users/sambezzant/chrome-ai-worktrees/environment-vintage-independent-review`

Remote: `origin` `https://github.com/bezzantsam/chrome-ai`

Branch: `agent/environment-vintage-independent-review`

Base: `agent/environment-vintage-snapshots`

HEAD at the start of the review was that commit, message “Record which environmental capture the local archive can prove it held at a cutoff.” The worktree was clean. This review did not pull later implementation commits and did not edit `chrome_ai/environment_vintage_snapshot.py`. The PR #35 review, its branch, and its three defect reproductions were left in place.

Expected selections come from `tests/independent_environment_vintage_review/oracle.py`. That module does not import `select_inputs`. Production output is the observed result.

The counted results are in `research_results/independent_environment_vintage_review/numerical_ledger.json`. Pytest output is in the same directory.

## Commands and results

Dedicated interpreter: `/tmp/chrome-ai-vintage-independent-review/venv/bin/python`

That environment was created with `python3 -m venv /tmp/chrome-ai-vintage-independent-review/venv` and `python -m pip install -r requirements-research.txt`. The local interpreter is Python 3.14.7. `/Users/sambezzant/chrome-ai/.venv` was not used and was not modified. The suite makes no network request, starts no database, and calls no model.

From the worktree:

```text
python -m pytest tests/independent_environment_vintage_review -q --tb=line -ra
```

Result: `34 passed, 8 xfailed` in 2.28s. Exit code 0.

The eight `xfail(strict=True)` tests are expected failures. They are not passing tests. A default pytest exit code of 0 means the failures were expected. Running those eight with `--runxfail` exits 1:

```text
python -m pytest tests/independent_environment_vintage_review -q --runxfail --tb=line -ra -k "contradictory or ineligible_newer or relabeled or observation_end_edit or quality_rewrite or body_changed_after or naive_and_future"
```

Result: `8 failed, 34 deselected` in 0.46s. Exit code 1. The mismatches are quoted under each defect.

The review file contains 42 tests: 34 passing, 8 expected failures. On this machine the gitignored USGS week body and the recovery, estuary, and pinned sidecars were present, so the two dependency tests passed. A checkout without those files skips them and records that absence as a dependency limitation.

GitHub Actions run [43801743611](https://github.com/bezzantsam/chrome-ai/actions/runs/43801743611) tested review commit `2add91ce8738fc73e5cd6c8878b1621c4952ed18`. The workflow is “Chrome AI research tests”, command `python -m pytest tests -q`.

| Job | Result | Duration |
| --- | --- | --- |
| tests (3.11) | 385 passed, 2 skipped, 8 xfailed | 15.49s |
| tests (3.12) | 385 passed, 2 skipped, 8 xfailed, 1787 warnings | 10.58s |

Both jobs concluded success. The eight xfailed results are still expected failures. The log does not print skip names because the workflow omits `-ra`. This repository has one `pytest.skip`, and the prior commit `d4c8abf8736e66bbc025d5ff3b270a3bd53f43e2` reported 353 passed. 353 plus the 32 review tests that do not need gitignored files is 385. The two skips are the week-body test and the sidecar-clock test.

## Agreements

These checks passed against the oracle or against bytes on disk.

Cutoff exclusion:

- A response completed after the cutoff stays out. The selected value is empty and the reason is `response_completed_after_cutoff`.
- An archive time after the cutoff stays out when the response completed earlier. The reason is `local_archive_available_after_cutoff`.
- A missing response is `missing_response_timestamp`. A naive response or archive clock is `ambiguous_timestamp`. Neither is read as UTC.
- A naive cutoff raises `cutoff_timestamp_missing_or_ambiguous`.
- The sealer refuses an archive clock earlier than response completion with `refusing_to_backdate_archive_seal`.
- The production CLI has no `--clock` flag.

Distinct clocks on a selected row: observation end, agency publication, agency revision, response completion, local archive availability, and the forecast cutoff remain separate fields. `header_last_modified_is_agency_publication_time` and `usgs_last_modified_is_agency_publication_time` stay false. `request_start_recorded` stays false. `agency_publication_time_used` stays false when the agency field is empty.

Sealed history:

- Publishing a later revision of the same run returns `conflict`. The manifest bytes and mtime stay on the older Provisional value. A fresh selection at a later cutoff can see the Approved revision. The sealed file does not.
- Out-of-order arrival, with both versions eligible, follows `local_archive_available_utc`. The later archive wins and its QC status is the one copied onto the selected row. Candidate summaries omit `approval_status`. This is the archive-time policy exercised by the passing test.
- Two different bodies archived at the same instant are `conflicted_duplicate`. The selected value is empty.
- A newer capture whose archive time is after the cutoff leaves the older eligible value selected. That is exclusion of a future archive, and the reason remains `selected`.
- Resealing the same body and the same derived quality hash returns the existing capture id and does not move the archive clock.
- Copying a sealed directory into a new folder and setting the directory mtime into the past keeps the sealed archive timestamp and the synthetic flag. The copy stays unavailable before that archive time.

Identity mismatches that the selector already rejects:

- Another station, parameter, statistic, or unit on the same dates is not substituted for the requested discharge series.
- An honest sensor `E2` against an `E1` request is `sensor_mismatch`.
- Two sensors on one seal are `mixed_sensor_generation`.
- A measured zero stays zero. A fresh zero is usable. A stale zero stays zero and `usable_for_forecast_input` is false.
- Tampering `body.bin` before `index_staging` is `hash_mismatch`, and the decision omits `quality_state` and `approval_status`.
- Editing `quality_state` without updating `derived_input_sha256` is `hash_mismatch`.
- A deleted body and a `.partial-*` directory are `incomplete_capture` and are not selected.
- An HTTP 404 marker is counted as an absence. It is not stored as a zero, and the request stays `missing_capture`.

Replay and writers:

- The on-disk manifest hash matches `hashlib.sha256` of those bytes. Adding a newer file and publishing again returns `conflict`. The sealed manifest still holds the first source hash.
- A repeated publish of the same bytes returns `unchanged` and does not rewrite the file.
- Two processes, started together through a ready-file barrier and isolated temporary paths, publish one complete run: one `created` and one `conflict`. No `.partial-*` directory remains. The surviving manifest is exactly one writer’s bytes, and `seal.json` `manifest_sha256` equals the hash of that manifest.
- Two processes sealing different bodies both survive, each directory name equals its capture id, and each body hash equals `source_sha256`.
- A process that writes `.partial-*` and is stopped with SIGTERM does not promote that directory. The already sealed value stays selected.

Synthetic evidence stays labeled. `seal_current_usgs_discharge_week` with an injected clock sets `synthetic` true, leaves `agency_publication_time` empty, and does not call the network reader on the selection path. A cutoff before that injected response excludes the row.

Product request identities stay distinct. Discharge is USGS-14246900 `00060/00003` `cubic_feet_per_second`. Estuary temperature is station 9439040, sensor E1, hourly, `degrees_celsius`, timezone `gmt`.

## Real demonstration

`research_results/environment_vintage_snapshot_demonstration.json` is 670,748 bytes. SHA-256 `3bbb119446f5e8d706498dc8751c88393d9f49f435ce9760ae5f71ad5a51cb96`. Schema `environment-vintage-snapshot-demonstration/1`. `synthetic` is false. `model_inference_called` and `catch_outcomes_attached` are false. Approved-for-training and approved-for-modeling are false. `local_hashes_are_remote_tamper_proof_storage` is false. `values_filled` and `stations_spliced` are false. Absence markers: 8. Note: `http_404_is_not_proof_the_observation_never_existed`.

The committed-report test reads that JSON. It does not recompute the week from `body.bin`.

| Cutoff | Instant | Selected series | Primary reasons |
| --- | --- | ---: | --- |
| `before_retrieval` | 2026-01-01T00:00:00+00:00 | 0 of 13 | `response_completed_after_cutoff` on all 13 |
| `after_legacy_retrieval_before_seal` | 2026-11-10T00:00:00+00:00 | 0 of 13 | 9 `local_archive_availability_unproven`, 4 `response_completed_after_cutoff` |
| `at_new_seal` | 2026-11-15T20:16:57.388373+00:00 | 1 of 13 | the discharge seal; the other 12 `local_archive_availability_unproven` |

The four mid-cutoff series whose response completed after 2026-11-10 are USGS-14246900 turbidity `63680/00001`, `63680/00002`, `63680/00008`, and Astoria `9439040` hourly water temperature. Mid-cutoff discharge reports `local_archive_availability_unproven` from the pinned audits retrieved on 2026-11-09. Those audits have an empty `local_archive_available_utc`.

The one selected series is USGS-14246900 `00060/00003` river discharge. `synthetic` is false. Agency publication time is empty and was not used. HTTP `Last-Modified` is empty. HTTP Date is `Sun, 15 Nov 2026 20:16:57 GMT`. Response completion is `2026-11-15T20:16:57.377094+00:00`. Local archive availability is `2026-11-15T20:16:57.388373+00:00`, equal to the late cutoff and later than the mid cutoff. Observation start, observation end, response completion, archive availability, and HTTP Date are five distinct values.

Reported rows, all Provisional, unit name `cubic_feet_per_second`:

| Date | Value |
| --- | --- |
| 2026-11-01 | 109000 |
| 2026-11-02 | 117000 |
| 2026-11-03 | 115000 |
| 2026-11-04 | 123000 |
| 2026-11-05 | 140000 |
| 2026-11-06 | 145000 |
| 2026-11-07 | 140000 |

The gitignored seal was readable on this machine at capture id `d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb`. `body.bin` is 6,308 bytes. SHA-256 `6ec2b6604de12519c0d108864977ad2038fa95212d1cba05911b7512c498366b`. That equals `seal.json` `source_sha256` and the demonstration’s sealed capture. `seal.json` is 4,810 bytes, SHA-256 `23c44e9e0b4425dae82f370da3952f0f0d11328b0d00141b48222dd14b2cbefd`. Derived hash `bac006544eefa0a277c944ab6cf8688c2de3811b915c67d1d0f5b092d7260184`. The body is a USGS FeatureCollection. Each of the seven features is monitoring location USGS-14246900, parameter `00060`, statistic `00003`, unit `ft^3/s`, and the same date, value, approval, and `last_modified` as the demonstration row. The seal’s `unit_name` is `cubic_feet_per_second`. Agency publication time on the seal is empty. `synthetic` is false. Hashes of the body, the seal, and the demonstration were equal before and after the read.

The sidecar test compared the demonstration with files that already existed:

- 12 pinned `environment_*_audit.json` files. Each `pinned:<year>:usgs_lower_columbia_daily` candidate matches that audit’s `retrieved_utc` and `usgs_lower_columbia_daily` SHA-256. The 2014 candidate was retrieved `2026-11-09T12:02:04.316562+00:00`, source hash `ce3c81df64462ef39f6403479b039b539e6d1cb6abc974119d019089b180a8c3`. The 2025 candidate was retrieved `2026-11-09T11:53:06.857654+00:00`, source hash `1cdf0bcc74f01ec873ad04b7352b38e1e7b825243e6e9fc31c70d2b45c678b20`. All 12 retrievals are at or before the mid cutoff, and each candidate records `local_archive_availability_recorded` false.
- Recovery body `usgs_14246900_00060_00003_2026.bin`, 209,639 bytes, SHA-256 `9ef392a5053b81a2ff4390b2cb524493c7d8913dbca9c361388a32942d922e8b`, retrieved `2026-11-15T17:46:29.109293+00:00`. That retrieval is after the mid cutoff. The demonstration candidate carries the same hash and the same retrieval time, and its archive time is empty.
- 8 marker files, each HTTP 404, matching `absence_marker_count`.
- 26 estuary hourly metadata files. Every recorded retrieval is after the mid cutoff, and the estuary candidate retrieval times are a subset of those metadata times.
- Turbidity `63680` statistics `00001`, `00002`, and `00008` candidate retrieval times equal the recovery metadata retrieval times, and each series reason at the mid cutoff is `response_completed_after_cutoff`.

The test hashed 78 files before those reads and the same 78 after. The maps were equal. A later read-only digest of the same 78 current files is SHA-256 `7fb74cadbaa4bd0e2159092599c784f1a9fe3ca03c82ffab67740c3e8d5c4f01`. No capture was rewritten, and no source was redownloaded.

## Confirmed defects

Production code was not changed. Each repair below is a suggestion for the implementation owner. All eight failed under `--runxfail` and are `xfail(strict=True)` in the default run.

### 1. A rewritten seal can archive the body before the response completed

Location: `chrome_ai/environment_vintage_snapshot.py` `_blocking_reasons` lines 413–470. The sealer at lines 894–896 raises `refusing_to_backdate_archive_seal` when the archive clock is earlier than response completion. `_blocking_reasons` does not compare the two instants once a seal exists. `_seal_identity` lines 743–752 includes both timestamps, so a rewritten `seal.json` can keep a matching `capture_id`.

Reproduction: seal body `contradictory-clocks` with response and archive both `2026-04-02T00:00:00+00:00`, then set `local_archive_available_utc` to `2026-04-01T00:00:00+00:00` and recompute the capture id. Select USGS-14246900 `00060/00003` at cutoff `2026-04-03T00:00:00+00:00`.

Expected: status `unavailable`, reason `contradictory_timestamps`, selected value empty.

Actual: `status=selected reason=selected value=10 usable=True reasons=['selected']`. The reason is not `incomplete_capture`, so the identity hash is consistent.

`--runxfail` assertion: `test_independent_environment_vintage_review.py:1319`.

Impact: a snapshot can treat a body as locally available before the response that produced it finished. Forecast cutoff membership then rests on an impossible order of clocks.

Suggested repair: when both clocks parse and the archive instant is earlier than response completion, append `contradictory_timestamps` and leave the row unselected.

Regression: `test_contradictory_archive_before_response_is_not_selected`.

### 2. An ineligible newer revision falls back to the older value

Location: `select_inputs` lines 592–614. Eligible seals are ranked by archive time. A newer candidate that already has blocking reasons is ignored, and the older eligible seal is stored with reason `selected`.

Reproduction: seal Provisional value `10` archived `2026-02-01T00:00:00+00:00`, then Approved value `9` archived `2026-03-01T00:00:00+00:00`. At cutoff `2026-03-02T00:00:00+00:00` the selected value is `9`. Replace the newer `body.bin` with `newer-tampered` and select again at the same cutoff.

Expected: status `unavailable`, reason `older_version_selected_newer_ineligible`, selected value empty. A repair that leaves the selected value empty also satisfies the assertion.

Actual, after the tamper: `status=selected reason=selected value=10 usable=True reasons=['selected']`. The decision presents the older Provisional value as the ordinary selection.

`--runxfail` assertion: `test_independent_environment_vintage_review.py:1354`.

Impact: a sealed forecast input can silently keep a superseded value after a later archive member fails its hash check. The reason text does not say that a newer candidate was rejected.

Suggested repair: if any candidate has an archive time later than the eligible winner and that time is still at or before the cutoff, and that candidate is ineligible, leave `selected` empty and record `older_version_selected_newer_ineligible`. A candidate archived after the cutoff can continue to leave the older eligible value selected. That case already passes.

Regression: `test_ineligible_newer_revision_is_not_a_silent_older_selection`.

### 3. Unit, sensor, observation end, and quality metadata sit outside the capture hash

Location: `_seal_identity` lines 743–752 hashes `local_archive_available_utc`, `parameter_code`, `response_completed_utc`, `source_sha256`, `station`, `statistic_id`, and `synthetic`. `derived_input_sha256` is the hash of `quality_state` only. `index_staging` trusts `unit_name`, `sensors`, `observation_end`, and a quality payload whose derived hash matches. `_version_from_capture_dir` line 796 flags a hash mismatch only when the body hash or that derived hash disagrees.

Four reproductions, each after an honest mismatch or an honest stale result:

- Unit. Body `fahrenheit-bytes`, value `32`, `unit_name` `degrees_fahrenheit`. The first decision is `unit_mismatch`. Patch `unit_name` to `cubic_feet_per_second` and recompute the capture id. Expected selected value empty. Actual: `status=selected reason=selected value=32 usable=True reasons=['selected']`. Assertion line 1382.
- Sensor. Body `sensor-e2-bytes`, value `12`, sensors `["E2"]`, against the E1 estuary request. The first decision is `sensor_mismatch`. Rewrite `sensors` to `["E1"]`. Expected selected value empty. Actual: `status=selected reason=selected value=12 usable=True reasons=['selected']`. Assertion line 1424.
- Observation end. Body `old-observation`, value `10`, observation day `2026-01-01`, cutoff `2026-11-15`, maximum age 14 days. The first decision is `stale` and unusable. Patch `observation_end` and `measured_dates` to `2026-11-14`. Expected status `stale` or `unavailable`, usable false, and any selected row still ending `2026-01-01`. Actual: `status=selected reason=selected value=10 usable=True reasons=['selected']`. Assertion line 1451.
- Quality. Body `original-body`, parsed value `10` Provisional. Set the quality row to `999` Approved and set `derived_input_sha256` to the hash of that new quality object. Expected selected value empty, and the value is not `999`. Actual: `status=selected reason=selected value=999 usable=True reasons=['selected']`. Assertion line 1485.

Impact: dates and the body hash can stay constant while the selected unit, sensor, age, or numeric value changes. A reader that trusts the snapshot hash has not verified the bytes that determined the scientific identity.

Suggested repair: include `unit_name`, `sensors`, `timezone`, `parameter_name`, `observation_end`, and `derived_input_sha256` in the capture identity, or parse the quality rows from `body.bin` at selection time. A quality edit that also updates `derived_input_sha256` must not remain selected unless the body supports the new rows.

Regressions: `test_relabeled_unit_is_not_accepted_because_the_dates_match`, `test_relabeled_sensor_is_not_accepted_because_the_dates_match`, `test_observation_end_edit_does_not_clear_staleness`, `test_quality_rewrite_with_a_new_derived_hash_stays_bound_to_the_body`.

### 4. Selection keeps the hash taken at index time

Location: `index_staging` reads `body.bin` once. `select_inputs` consumes that in-memory version. `publish_snapshot` lines 1467–1492 writes the decision and does not hash the file again.

Reproduction: seal body `indexed-body`, value `10`. Call `index_staging`. Replace `body.bin` with `changed-between-index-and-select`. Call `select_inputs` with the indexed versions and publish the decision.

Expected: selected value empty, or the published `source_sha256` equals the hash of the bytes now in `body.bin`.

Actual: `status=selected reason=selected value=10 usable=True reasons=['selected']`. Published `source_sha256` is `adfffc11e9d52b18372ca8e9b69c2078d82a3a17541a80e18fdac7896a55f079`. The file hash is `2b4769676e289a42ec6c8470d5b177d723e5fb427f285c47262ce5222dce9356`.

`--runxfail` assertion: `test_independent_environment_vintage_review.py:1519`.

Impact: the manifest can name a body the snapshot directory no longer contains. A tamper between validation and selection is accepted.

Suggested repair: hash `body.bin` again inside `select_inputs` and `publish_snapshot`. Refuse the selection when the file hash differs from the indexed hash.

Regression: `test_body_changed_after_indexing_is_not_the_selected_bytes`.

### 5. Naive and future agency timestamps are copied onto a selected row

Location: `seal_version` lines 875–879 keeps a naive `agency_publication_time` token. `select_inputs` line 611 copies that field onto a selected decision. Line 567 sets `agency_publication_time_used` false and adds no agency-time reason. The same path applies to a parsed agency time after the cutoff.

Reproduction: two seals, both response and archive `2026-04-01T00:00:00+00:00`, value `10`, cutoff `2026-06-01T00:00:00+00:00`. One agency publication time is `2026-03-01 00:00:00`. The other is `2027-01-01T00:00:00+00:00`.

Expected: the naive token is classified `ambiguous`. The future token is classified `after_cutoff`. `agency_publication_time_used` false, by itself, is not that classification.

Actual, both rows: status `selected`, reason `selected`, usable true.

```text
naive status=selected reasons=['selected'] agency='2026-03-01 00:00:00'
future status=selected reasons=['selected'] agency='2027-01-01T00:00:00+00:00' usable=True
```

`--runxfail` assertion: `test_independent_environment_vintage_review.py:1566`.

Impact: a forecast row can carry an agency clock that is not an instant, or an agency clock after the cutoff, while remaining usable. The false `agency_publication_time_used` flag does not name the outcome.

Suggested repair: classify a naive agency publication or revision time as `ambiguous_agency_timestamp`, and a time after the cutoff as `agency_publication_after_cutoff` or `agency_revision_after_cutoff`. Leave those rows unselected until the outcome is explicit.

Regression: `test_naive_and_future_agency_timestamps_have_explicit_outcomes`.

## Expected limitations

These are properties of the available evidence. They are not counted as the eight defects.

- Recovery, estuary, and pinned captures record response completion and do not record `local_archive_available_utc`. They stay unavailable at every cutoff, including a cutoff after retrieval, with reason `local_archive_availability_unproven`. The demonstration states that limitation.
- HTTP `Last-Modified` and USGS `last_modified` are not agency publication times. The sealed week’s agency publication vintage is unproven.
- Local content hashes are not remote tamper-proof storage.
- An HTTP 404 is evidence about a response. It is not proof that the observation never existed.
- The gitignored week body and the other worktree captures are absent from a clean checkout. The two tests that read them skip, and that skip is a dependency limitation.

## Untested claims

- Remote durability of a sealed snapshot, and any storage beyond the local directory.
- Per-statistic seals for NDBC month files and for pinned multi-parameter USGS audits. Those captures remain `statistic_not_sealed_separately` in the product selector. This review did not split them.
- A live USGS or CO-OPS response, a database, a cloud object, or a model output. `demonstrate()` was not called.
- The three PR #35 environment-table defects. This review does not re-score them.

## Missing inputs

The week body and the 78 sidecar files used above were present for the local run. No successful raw-data reproduction was filled in for a missing file. A run that skips the two dependency tests has not reproduced the seven Provisional values or the sidecar clocks.
