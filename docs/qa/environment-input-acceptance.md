# Environmental input acceptance

Independent check of the seven-day environmental input bundle. This is not a scientific approval and it is not a security approval.

Reviewed checkpoint: `d8922cf5064a888ad8bb834aa3843c5339cfd414` on `agent/environment-input-rehearsal` (draft PR 41). The acceptance branch is `agent/environment-input-acceptance`, pinned to that commit. Production modules were not modified.

## Separate dependency

`agent/environment-source-binding` exists as a local worktree at the same SHA `d8922cf5064a888ad8bb834aa3843c5339cfd414`. It has no commits beyond that SHA, no upstream, and no pull request. It is not part of this review.

The rehearsal still records an open source-binding gap. Recovery, estuary, and pinned sidecars have no `local_archive_available_utc`. NDBC and CO-OPS publication times are unproven. No sealed capture for the 2026-11-15 target is archived on or before `2026-11-08`. A later binding repair would be a new checkpoint.

## How expected values were computed

`tests/independent_environment_input_acceptance/oracle.py` computes the issue day, the T-14 through T-8 window, Pacific calendar dates, and seven-day means. It does not call `issue_cutoff`, `observation_window`, `pacific_calendar_date`, or `select_inputs`.

The horizon is 7 days. The issue day is the Pacific calendar day seven days before the target. The window is the seven calendar days that end the day before the issue day. A naive cutoff is refused. A cutoff instant is accepted only when its Pacific date is that issue day.

## Independent numeric comparisons

| Case | Independent value | Emitted value |
| --- | --- | --- |
| Approved discharge 10, 20, 30, 40, 50, 60, 70 | 280/7 = 40 | 40, quality `approved`, eligible as approved |
| Provisional discharge 1 through 7 | 28/7 = 4 | 4, quality `provisional`, not eligible as approved |
| Measured zeros | 0 | 0, usable |
| Uneven discharge 1, 2, 3, 4, 5, 6, 8 | 29/7 | 29/7 |
| Leap-day window 2024-02-23 through 2024-02-29 | 28/7 = 4 | 4, window end `2024-02-29` |
| Turbidity mean 11 through 17 | 98/7 = 14 | 14 FNU |
| Turbidity max, min, and median | absent | null |
| River temperature, seven 8s | 8 | 8 degrees Celsius |
| Estuary temperature and both offshore temperatures | not substituted | null, not 8 |
| NDBC 46029 WTMP, seven Pacific days 10 through 16 | 91/7 = 13 | 13, quality `publication_unproven`, not eligible as approved |
| One NDBC hour of 11 | incomplete day | null, not 11 and not 0 |
| NDBC window 2025-12-31 through 2026-01-06 | year crossing, samples 9 and 10 | null, reason `ndbc_window_crosses_parser_year`, not 9.5 |
| Real USGS-14246900 discharge 109000, 117000, 115000, 123000, 140000, 145000, 140000 | 889000/7 = 127000, archive after the cutoff | null |

The real seal response `2026-11-15T20:16:57.377094+00:00` and archive `2026-11-15T20:16:57.388373+00:00` are both after cutoff `2026-11-08T16:00:00+00:00`. The selector reason is `response_completed_after_cutoff`. The seven provisional values remain evidence with `used_as_input` false. They were not moved earlier to obtain a usable mean.

An observation archived at the cutoff instant is included (mean 40). The same week archived one microsecond later is excluded at that cutoff and is included only when the cutoff itself is that later instant, which is still Pacific 2026-11-08. A response at `2026-11-08T12:00:00+00:00` with an archive at `2026-11-08T18:00:00+00:00` stays unavailable with reason `local_archive_available_after_cutoff`. The event dates are inside the window. The mean 5 is not emitted.

A missing day and a `-999999` sentinel stay null. They are not zero and they are not the mean of the remaining days. A newer eligible revision of 20 replaces 10. A newer pre-cutoff body that no longer matches its seal does not fall back to 10 (`older_version_selected_newer_ineligible`). A revision archived after the cutoff leaves the earlier mean of 10 in place. A complete week with `max_observation_age_days=0` is `stale_observation` and null, not 40.

Pacific cutoff checks that matched the oracle include 2026-11-09T07:30Z (still 2026-11-08), the 2025-12-25 issue day for target 2026-01-01 (window 2025-12-18 through 2025-12-24), the 2024-03-10 spring-forward instants 09:30Z and 10:30Z, and the 2026-11-01 fall-back instants 08:30Z and 09:30Z. `2026-11-09T08:30Z`, `2024-03-11T07:00Z`, and `2026-11-02T08:00Z` are the next Pacific day and are refused. A naive cutoff is refused.

## Lineage and replay

For the synthetic USGS weeks, the body SHA-256 stored in the seal matches the raw body bytes, and the manifest mean matches the values parsed from those bytes. The manifest parser version matches the seal. Approved, provisional, and publication-unproven flags stay distinct. Turbidity statistics are not copied onto each other. River temperature is not copied into the estuary or offshore series. Catch-outcome and model-inference flags stay false.

The portable discharge fixture is a byte copy of the vintage acceptance fixture, which was itself a byte copy of the earlier local capture. Body SHA-256 `6ec2b6604de12519c0d108864977ad2038fa95212d1cba05911b7512c498366b`. Seal SHA-256 `23c44e9e0b4425dae82f370da3952f0f0d11328b0d00141b48222dd14b2cbefd`. It is not a new download. Replaying the published run with an empty staging directory returns `unchanged` and does not consult the newer directory. The discharge value stays null.

A sealed run stays byte-identical after a newer capture is added to staging. An output directory that has a partial manifest and no seal returns `incomplete_existing_run` and does not gain a seal. Two concurrent processes against the same output produced actions `created` and `unchanged`, one manifest, and the mean 40. Replacing the body after the staging index was read, and before selection re-read it, produced a null value with an integrity failure rather than a number from the replacement bytes.

A missing discharge capture is `missing_capture`, class `missing_data`, value null, readiness `inputs_not_ready`. An opaque selected body is `selected_body_is_not_a_usgs_feature_collection`, class `unsupported_series`, value null. Editing the seal unit, a quality-row value, or the parser version on a FeatureCollection makes the body disagree with the seal. The result is `hash_mismatch` and a null value, not the edited number and not the original mean.

## Mutation checks

The checker accepted a valid approved mean of 40 and a measured zero. Disposable copies were then rejected:

| Defect introduced in the copy | Checker code |
| --- | --- |
| Window start moved from 2026-11-01 to 2026-11-02 | `window_shift` |
| After-cutoff series given value 40 and marked usable | `after_cutoff_admitted` |
| Discharge unit changed to `degrees_celsius` | `unit_substitution` |
| Missing-day value changed from null to 0 | `missing_converted_to_zero` |
| Source hash replaced with 64 zeroes | `stale_source_hash` |

The implementation branch was not edited for these checks.

## Confirmed defect

`chrome_ai/environment_input_bundle.py` sets `readiness` to `research_inputs_ready_for_inspection` when `counts["usable"]` is non-zero.

Reproduction:

```bash
python -m pytest tests/independent_environment_input_acceptance/test_environment_input_acceptance.py::test_missing_required_series_is_not_a_ready_bundle --runxfail -q
```

The request is the 13-series default set. Only turbidity mean 14 is sealed. Expected readiness `inputs_not_ready`. Actual readiness `research_inputs_ready_for_inspection`. Counts are usable 1, unavailable 12, series 13. `success_declared` is false. The twelve missing values stay null. They are not zero-filled.

The bundle declares no optional series. Under the rehearsal's 13 required series, a missing required series is a non-ready bundle. A request that contains only one series, and that series is complete, remains ready. That positive path passed.

Affected inputs are every series in the request other than the usable one. A downstream reader that treats the readiness string as "the requested bundle is complete" would continue while discharge, the other turbidity statistics, estuary temperature, or offshore temperature are absent.

Suggested repair: set readiness to `research_inputs_ready_for_inspection` only when `counts["usable"] == counts["series"]` and `counts["series"]` is positive. Leave `success_declared` false. Do not fill the missing series. The strict expected-failure test above is the regression. It will pass once that predicate changes.

## Local counts

Required command:

```bash
python -m pytest tests/independent_environment_input_acceptance -q -ra -m "not optional_real_archive"
```

Python 3.11, 3.12, and 3.14 each reported 20 passed, 1 deselected, 1 xfailed, 0 failed, 0 skipped. The xfailed test is the readiness defect above. The deselected test is the optional archive comparison.

Optional command, this machine, where the gitignored original archive is present:

```bash
python -m pytest tests/independent_environment_input_acceptance -q -ra -m optional_real_archive
```

Python 3.11, 3.12, and 3.14 each reported 1 passed, 21 deselected. The fixture bytes matched the original archive. That local pass is not a clean-checkout result.

Network connect was refused inside the acceptance process. No source data was downloaded. No model was fit.

## CI

Acceptance evidence commit `74d4ff524f94d5a67bc8c95bb54c955e59b8d9bd`. All three workflow runs on that SHA succeeded.

Environmental input acceptance pull request [43848125005](https://github.com/bezzantsam/chrome-ai/actions/runs/43848125005):

- Python 3.11 required: 20 passed, 1 deselected, 1 xfailed in 4.94s. Optional: 1 skipped, 21 deselected in 1.33s.
- Python 3.12 required: 20 passed, 1 deselected, 1 xfailed in 4.20s. Optional: 1 skipped, 21 deselected in 1.11s.

The optional skip text on both versions is `dependency limitation: the original gitignored USGS week archive is not in this checkout`. That skip is not a pass.

Environmental input acceptance push [43848117618](https://github.com/bezzantsam/chrome-ai/actions/runs/43848117618):

- Python 3.11 required: 20 passed, 1 deselected, 1 xfailed in 4.91s. Optional: 1 skipped, 21 deselected in 1.26s.
- Python 3.12 required: 20 passed, 1 deselected, 1 xfailed in 3.82s. Optional: 1 skipped, 21 deselected in 0.90s.

The same optional skip text. The xfailed test on every acceptance job is `test_missing_required_series_is_not_a_ready_bundle`.

Chrome AI research tests pull request [43848124957](https://github.com/bezzantsam/chrome-ai/actions/runs/43848124957):

- Python 3.11: 430 passed, 5 skipped, 1 xfailed in 24.44s.
- Python 3.12: 430 passed, 5 skipped, 1 xfailed, 1787 warnings in 19.34s.

`pytest -q` does not print the five skip reasons. They are the four pre-existing missing-archive tests plus the optional fixture comparison: the author real-demonstration replay, the vintage-repair real discharge week, the two vintage-review archive comparisons, and `test_committed_fixture_matches_the_original_archive_bytes`. The xfailed test is the readiness defect. None of those skips is a pass.

## Untested

The bounded network capture command was not executed. Tests inject the reader. The recovery, estuary, and pinned directories used by the committed demonstration are not in a clean checkout, so this run does not reproduce that demonstration's candidate count of 14. The discharge body, seal clocks, evidence values, and null input were checked from the portable fixture. The frozen feature-table hash recorded in the demonstration JSON is still `0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821`. NDBC and CO-OPS agency publication times were not given a new proof. Concurrent publication was two processes, not a long overlap. No forecast was issued.
