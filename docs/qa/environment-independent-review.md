# Independent environment and Astoria estuary review

Reviewed commit: `036c7b43e1facbc719c7b9ffb75a7c4923621979`

Worktree: `/Users/sambezzant/chrome-ai-environment-review`

Remote: `origin` `https://github.com/bezzantsam/chrome-ai`

Branch: `agent/environment-independent-review`

HEAD at the start of the review was that commit, message “Add an unapproved Astoria estuary temperature series for the seven-day research window.” The worktree was clean. This review did not pull later implementation commits and did not edit production modules.

Both tables stay `unproven_historical_vintage`. Approved-for-training and approved-for-modeling stay false. This review does not fit a model and does not rank features by catch correlation.

The counted results are in `research_results/independent_environment_review/numerical_ledger.json`. Pytest output is in the same directory.

## Commands and results

Dedicated interpreter: `/tmp/chrome-ai-independent-review/venv/bin/python`

That environment was created with `python3 -m venv /tmp/chrome-ai-independent-review/venv` and `python -m pip install -r requirements-research.txt`. `/Users/sambezzant/chrome-ai/.venv` was not used and was not modified.

From the worktree:

```text
python -m pytest tests/independent_environment_review tests/test_estuary_temperature.py tests/test_environment_feature_table.py -q --tb=line -ra
```

Result: `39 passed, 3 xfailed` in 2.95s. Exit code 0.

The three `xfail(strict=True)` tests are expected failures. They are not passing tests. A default pytest exit code of 0 means the failures were expected. Running the same three with `--runxfail` exits 1:

```text
python -m pytest tests/independent_environment_review -q --runxfail --tb=line -k "unzoned or estuary_eligibility or boundary_day"
```

Result: `3 failed`. The mismatches are quoted under each defect.

Existing suites `tests/test_estuary_temperature.py` and `tests/test_environment_feature_table.py` passed. Two existing estuary tests still expect the current `dissemination_disabled` label for 2026-10-08 (`test_disable_day_with_short_accepted_hours_stays_null`, and the committed-audit assertion at `tests/test_estuary_temperature.py:417`). A repair has to update those assertions. The new tests state the repaired contract and will turn into strict XPASS failures once that contract is met.

Shared capture hashes recorded before the reads still matched after the reads. Eight of eight. The ledger records the additional file hashes used for the representative recomputations. No capture was rewritten, and no source was redownloaded.

## Agreements

Window contract, checked on every committed feature row: for August target T, the issue cutoff is T minus 7 Pacific calendar days and the window is T−14 through T−8. The cutoff day and the target day are outside the window. Environment window problems: 0 of 4836. Estuary eligible-window means: 0 problems of 310.

| Series | Rows | Unique keys | Eligible retrospective dates |
| --- | ---: | ---: | ---: |
| Environment features | 4836 | 4836 | see groups below |
| Estuary features | 403 | 403 | 310 |
| Estuary daily, 2014-01-01 through 2026-11-15 | 4702 | 4702 | 3377 observed days |

August targets are 13 years × 31 days = 403. Twelve environment features × 403 = 4836. WDFW labels agree across all 12 features on every date (`label_disagreements = 0`). Non-research dates: 75. Non-null WDFW retained CPUE on those dates: 0. `2025-08-27` has an empty CPUE and `wdfw_label_in_research_rows=False`. No ODFW encounter column is present. Station `9440422` does not appear in either feature table.

Environment eligible dates, then the joint dates where every member of the group is eligible on the same target:

| Group | Individual eligible dates | Joint eligible dates |
| --- | --- | ---: |
| 46029 wind, wave, temperature | 365, 363, 378 | 346 |
| 46243 wave and temperature | 393, 393 | 393 |
| 46243 wind | 0 (`absent_series` on all 403) | 0 |
| USGS turbidity max, min, median (`00001`, `00002`, `00008`) | 306, 306, 299 | 299 |
| USGS turbidity daily mean `00003` | 0 | 0 |
| USGS discharge and turbidity median | 396 and 299 | 292 |
| USGS river temperature, 46029 WTMP, 46243 WTMP | 0, 378, 393 | 0 |
| Estuary and 46029 WTMP | 310 and 378 | 285 |
| Estuary and 46243 WTMP | 310 and 393 | 300 |
| Estuary and USGS river temperature | 310 and 0 | 0 |

Estuary daily reasons: `observed` 3377, `api_reported_no_data` 911, `documented_sensor_drift` 134, `internal_gap` 108, `qc_excluded` 86, `dissemination_disabled` 39, `documented_manual_qc_rejection` 32, `incomplete_day` 15. Every non-observed value is blank, and every observed value is present. Feature reasons: `observed` 310, `api_reported_no_data` 62, `qc_excluded` 31. Research-label rows: 328. Research-label rows that are also estuary-eligible: 245. Approved estuary observations: 0. Eligible estuary values span 19.84404761904762 °C to 22.89404761904762 °C. Feature-row `table_version` is `estuary-temperature-feature-table/1`.

Representative recomputation, using the captured daily numbers directly and not the production window function:

- USGS-14246900 discharge `00060/00003`, 2019-08-01 through 2019-08-07: 160000, 164000, 147000, 143000, 140000, 140000, 146000. Mean 148571.42857142858 cubic feet per second. The 2019-08-15 feature matches.
- Turbidity maximum `63680/00001`: 4.2, 4.0, 3.8, 3.9, 3.7, 3.6, 3.5. Mean 3.814285714285714 FNU. Matches.
- Turbidity median `63680/00008`: 3.0, 2.9, 2.9, 3.0, 2.9, 2.7, 2.8. Mean 2.8857142857142857 FNU. Matches.
- Turbidity minimum `63680/00002`: 2.0, 2.0, 1.9, 2.0, 1.8, 1.7, 1.6. Mean 1.8571428571428572 FNU. Matches, and it is distinct from the maximum and the median.
- Turbidity daily mean `63680/00003` and river temperature `00010/00003` are `absent_series`.
- NDBC 46029 WTMP, same seven Pacific days, recomputed from `ndbc_46029_historical_2019_observations.csv` with `ZoneInfo("America/Los_Angeles")`, sentinel `999` removed, and the 18-hour / 17-hour completeness rule applied in this review: daily means 17.808333333333334, 17.566666666666666, 16.808333333333334, 16.273913043478263, 17.027272727272727, 16.2, 16.579166666666666. Seven-day mean 16.894812252964424 °C. The committed feature matches. August 4 has 23 hours and August 5 has 22; both still meet the completeness rule.
- Staged 2026 discharge is missing 2026-07-31. The recomputed means match the committed provisional values: 2026-08-01 is 128142.85714285714, 2026-08-07 is 137285.7142857143, 2026-08-15 is 123857.14285714286, and 2026-08-31 is 114714.28571428571. Targets 2026-08-08 and 2026-08-14 include the missing day and are `internal_gap`.

Estuary checks that agree with the daily table:

- 2014-05-14 is `documented_sensor_drift` and blank. 2014-05-15 is observed, 14.775 °C, sensor generation `E1-DCP1-replacement-2014-05-15`. That value is the hourly mean. It is not the flagged-file daily product 14.791666666666666.
- 2014-08-01 feature is 20.624404761904763 °C. 2019-08-15 feature is 21.628778467908905 °C. Each eligible window equals the unweighted mean of its seven observed daily rows.
- 2023-10-11 and 2023-12-31 are `internal_gap` inside a retrieved span. 2024-01-01, 2024-08-01, and 2026-06-29 are `api_reported_no_data`. The detail says the CO-OPS message is not proof that observations never existed. 2026-07-01 and 2026-08-01 are `qc_excluded` with empty flag `1,1,1` values.
- Synthetic Pacific spring-forward 2026-03-08 has 23 hours and no hour 2. The production daily mean matches the independent sample mean. 2026-03-08 07:00 UTC is Pacific 2026-03-07, and 08:00 UTC is Pacific 2026-03-08.
- Synthetic fall-back 2025-11-02 has 25 samples, clock hour 1 twice, offsets −07:00 and −08:00, and 24 distinct clock hours. The daily value is the unweighted mean of the 25 samples, so the repeated hour is weighted twice. That matches the written sample-mean rule. The NDBC tidy aggregator does the same on a 2026-11-01 fixture.
- An 18-hour span of exactly 17 hours is complete. Seventeen samples spanning 16 hours are `incomplete_day`.

## Confirmed defects

Production code was not changed. Each repair below is a suggestion for the implementation owner.

### 1. Unzoned sensor message is published as UTC, and 2026-10-08 is relabeled

Location:

- Sensor message, with no offset: `2026-10-08 23:00:00&Suspect Data - Data failed to meet QC standards - under review.` Status 0. File `sensors_9439040.json`, sensor E1.
- `notices_9439040.json` does not contain `2026-10-08 23:00:00`.
- `chrome_ai/estuary_temperature.py:79` says the notice has no timezone and that exclusion starts at the earlier candidate. Line 80 then sets `DISSEMINATION_DISABLED_AT` to `datetime(2026, 10, 8, 23, 0, tzinfo=timezone.utc)`.
- `feature_schema()` line 725 publishes `dissemination_disabled_at_utc` as `2026-10-08T23:00:00+00:00`. The committed schema and eligibility report repeat that key.
- `docs/SOURCE_COVERAGE_MATRIX.md:238` says the message has no timezone and then states that samples at or after 2026-10-08 23:00 UTC are excluded.
- Lines 389–392 change an `incomplete_day` into `dissemination_disabled` when the Pacific date of that assumed UTC instant is the same day.
- Lines 508–509 label every empty day on or after 2026-10-09 as `dissemination_disabled` before the no-data and internal-gap checks.

Data key: `estuary_temperature_daily.csv` observation date `2026-10-08`.

Stored samples are 16 QC-clear hours, `2026-10-08T00:00:00-07:00` through `2026-10-08T15:00:00-07:00`, flags `0,0,0`. The last sample is 15:00 PDT, which is 22:00 UTC. October 2026 is still PDT (UTC−7). Reading `23:00` as UTC is 16:00 PDT on 2026-10-08. Reading it as Pacific is 23:00 PDT, which is 06:00 UTC on 2026-10-09. Every stored sample is before both readings. The uncertainty interval between those readings contains no stored sample. Sixteen distinct hours and a 15-hour span fail the completeness rule under either reading.

Expected: reason `incomplete_day`, value null, 16 distinct hours. The schema records that the source timestamp has no explicit offset and that its timezone status is `unproven`. It does not publish `dissemination_disabled_at_utc` as an established fact.

Actual: reason `dissemination_disabled`, detail `notice_timestamp_falls_inside_the_pacific_day_and_accepted_hours_are_short`, value blank, `distinct_local_hours` 16, `sample_count` 16. Schema key `dissemination_disabled_at_utc` is `2026-10-08T23:00:00+00:00`.

`--runxfail` assertion: `dissemination_disabled != incomplete_day` at `tests/independent_environment_review/test_independent_environment_review.py:435`.

Scope: the daily classification of 2026-10-08, plus the 38 following empty days through 2026-11-15 (`2026-10-09` detail `no_samples_after_the_sensor_notice`). Those 38 dates are after the message under both candidate readings, because both readings fall on Pacific 2026-10-08. Their values are already null. The August feature table does not use 2026-10-08 or later. August 2026 windows are July 18 through August 23, and those windows are `qc_excluded`. The temperature numbers do not change. A later consumer of the daily series, or of the schema timestamp, is told that a UTC cutoff is established and that a coverage-incomplete day was dissemination-disabled.

Suggested repair: record both candidate instants and `timestamp_has_explicit_offset: false` with status `unproven`. Keep 2026-10-08 as `incomplete_day` while every stored sample precedes both candidates. A documented policy may still choose the earlier candidate for later empty days, and the reason text has to say that the timezone is an assumption.

Regression: `test_unzoned_sensor_message_stays_unresolved_when_samples_precede_both_candidates`, marked `xfail(strict=True)`.

### 2. Estuary eligibility envelope uses the environment table version

Location:

- `chrome_ai/environment_feature_table.py:859` sets `"table_version": TABLE_VERSION`, and that constant is `environment-feature-table/1`.
- `chrome_ai/estuary_temperature.py:1345` assigns `eligibility = summarize_eligibility(features)`.
- Lines 1376–1378 spread that dictionary into the estuary report and replace `role`. They do not replace `table_version`.
- Data key: `research_results/estuary_temperature_eligibility.json` top-level `table_version` at line 1217.

Expected: `estuary-temperature-feature-table/1`.

Actual: `environment-feature-table/1`. Nested `schema.table_version` at line 1103, `source_selection.table_version` at line 1209, and every feature-row `table_version` are already `estuary-temperature-feature-table/1`. The role was replaced and is `retrospective_estuary_temperature_eligibility`.

`--runxfail` assertion: `environment-feature-table/1 != estuary-temperature-feature-table/1` at `test_independent_environment_review.py:459`.

Scope: the eligibility-report envelope. Feature values, daily values, and the nested schema version are unchanged. A reader that trusts the envelope version applies the environment-table contract to the estuary audit.

Suggested repair: after the spread in `run_estuary_audit`, set `report["table_version"]` from the estuary `TABLE_VERSION`.

Regression: `test_estuary_eligibility_report_names_the_estuary_table_version`, marked `xfail(strict=True)`.

### 3. Pacific 2026-06-30 keeps only the QC reason

Location:

- Daily key `2026-06-30` in `estuary_temperature_daily.csv`.
- Raw rows in `9439040_2026-07-01_2026-11-15_hourly.json`: six samples, `2026-06-30T18:00:00-07:00` through `23:00:00-07:00`, value empty, flag `1,1,1`.
- The January–June response is the CO-OPS no-data message through 2026-06-30 GMT. In PDT that covers the local morning through 16:59. Adjacent committed rows: 2026-06-29 is `api_reported_no_data`; 2026-07-01 is `qc_excluded` with 24 samples.
- `complete_daily_calendar` (`estuary_temperature.py:571`) keeps a day that already has samples and does not consult the no-data span. `_empty_observed_reason` then returns `qc_excluded`.

Expected: value null, and the reason preserves both facts. The regression name is `qc_excluded_partial_day_inside_api_no_data_response`, with `api_reported_no_data` in `reason_detail`. An equivalent reason that still records both the QC exclusion and the API no-data span would meet the same finding.

Actual: `reason_code` `qc_excluded`, `reason_detail` `qc_excluded`, value blank, `sample_count` 6, `distinct_local_hours` 0.

`--runxfail` assertion: `qc_excluded != qc_excluded_partial_day_inside_api_no_data_response` at `test_independent_environment_review.py:493`.

Scope: this daily classification. The value is already null. August feature windows begin on July 18 for the August 1 target, so 2026-06-30 is outside every August feature. The practical loss is that this mixed day is indistinguishable from a fully retrieved QC-rejected day such as 2026-07-01. The no-data message remains evidence about the response, not proof that the physical observations never existed.

Suggested repair: when a Pacific day contains QC-excluded rows and its earlier hours fall inside a no-data response, keep a reason that names both. Do not promote the day to a measurement.

Regression: `test_boundary_day_keeps_api_no_data_distinct_from_qc_exclusion`, marked `xfail(strict=True)`.

## Design questions

These are not counted as defects.

- `2025-08-27` has an empty retained CPUE and research flag false, while `wdfw_august_reason` is still `observed_retained_cpue`. The same text is on all 12 environment features and the estuary row. The coverage matrix already calls this a salmon quality-audit classification gap and a parser note. The join did not invent a catch value.
- Estuary feature rows whose reason is `api_reported_no_data` still carry `source_class` `coops_hourly_water_temperature`. The value is null.
- USGS `eligible_as_approved_observations` counts agency-approved daily values, including 372 discharge rows. `approved_for_modeling` and `forecast_time_availability_verified` stay false. Provisional discharge days stay in the retrospective numeric mean with reason `provisional_value`.
- Repeated clock hour 1 on a fall-back day is included twice in the sample mean. The completeness count uses distinct clock hours. That is the written contract.

## Untested areas

- The estuary builder was not re-run, and no API request was made. A missing response was not treated as proof that a measurement never existed.
- NDBC recomputation covers the 2019-08-01 through 2019-08-07 WTMP window at 46029, plus synthetic completeness and DST fixtures. Other buoy-days were checked through the committed table’s keys, reasons, and joint dates.
- The 2026 46243 wind series was not scanned row by row. The committed feature is `absent_series` on all 403 dates, which matches the contract that 46243 does not observe wind.
- Six-minute probe bodies were not re-aggregated. The schema says they are not feature values.
- The NOAA report PDF narrative was not re-read beyond the committed rejection calendar and the already recorded flag runs. The flagged file’s daily means were not used as feature values; the 2014-05-15 comparison shows the hourly mean instead.
- Forecast publication time is unproven. No issuance file, frozen ridge file, scheduler, database, or model was changed. SHA-256 of the frozen ridge recorded by the estuary report remains `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`. This review did not reopen that file.

## Missing inputs

Every capture used for a numeric recomputation was present locally. No successful raw-data reproduction was fabricated for a missing file.
