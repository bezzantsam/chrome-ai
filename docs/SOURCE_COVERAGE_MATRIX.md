# Source coverage matrix

Read-only audit of the staged local archives. No agency download, no imputation, and no rewrite of production files, parsers, or ledgers. ODFW encounter CPUE and WDFW retained CPUE are separate series. Missing days, closed retention, rejected parser rows, zero effort, and negative passage counts were not turned into catch or count zeros.

## What ran

Worktree branch `agent/source-coverage-matrix`. Interpreter `/Users/sambezzant/chrome-ai/.venv/bin/python`. Artifacts root `/Users/sambezzant/chrome-ai/artifacts` (passed explicitly; not inferred from the year number and not copied).

```text
python -m pytest tests/test_source_coverage_matrix.py -q
python -m chrome_ai.source_coverage_matrix \
  --artifacts-root /Users/sambezzant/chrome-ai/artifacts \
  --output-dir outputs/source_coverage_matrix \
  --summary-json research_results/source_coverage_summary.json
```

Unit tests: 8 passed. They use synthetic frames only.

CLI exit code: **0**. Policy implemented here:

- Exit **0** when the audit finishes and the only gaps are scientific: missing days, closures, preserved negative source values, quarantines, files or variables not on disk, and astronomical tide predictions. Those gaps are still listed.
- Exit **2** on a configured integrity failure: checksum mismatch, duplicate natural key, a sentinel or negative count or closed-day CPUE stored as a real zero, or zero-effort positive catch stored as a CPUE. The finding files are written before that exit.

This run had **0 integrity failures**. Checksums matched. Natural keys were unique. No sentinel was stored as zero.

Detailed rows (gitignored): `outputs/source_coverage_matrix/findings.csv` (1159 findings). Compact counts: `research_results/source_coverage_summary.json`.

Status counts from that run: present 353, missing 425, closed 217, negative_source_value 136, unverified 20, rejected 8, duplicate 0, checksum_mismatch 0.

`approved_for_training` and `approved_for_modeling` stay false. Nothing here authorizes fitting or a forecast.

## WDFW retained CPUE

Series `wdfw_retained_chinook` and `wdfw_retained_coho`. Target is kept fish per sampled angler after summing stratum counts and effort. Not an ODFW encounter rate.

| Item | Count |
| --- | --- |
| Daily rows, 2014–2026 | 742 |
| Source stratum rows | 764 |
| Rejected source rows | 1 (2015, ambiguous date `'4'`, status `rejected`, not a zero-catch day) |
| Date span | 2014-08-01 through 2026-09-30 |
| Duplicate daily natural keys `(source, station, species, date)` | 0 |
| Duplicate stratum keys `(date, source_row)` | 0 |
| Recomputed CPUE vs staged daily CPUE | 742 days compared, 0 mismatches |

Recomputation used `aggregate_wdfw` only as a check: complete strata are summed, then divided. Stratum CPUE was not averaged. The staged table was not replaced.

In-table days with a retained CPUE (blank CPUE is not zero):

| Year | Daily rows | Span | Chinook CPUE days | Chinook blank | Coho CPUE days | Coho blank |
| --- | --- | --- | --- | --- | --- | --- |
| 2014 | 61 | Aug 1–Sep 30 | 29 | 32 | 55 | 6 |
| 2015 | 61 | Aug 1–Sep 30 | 25 | 36 | 53 | 8 |
| 2016 | 61 | Aug 1–Sep 30 | 50 | 11 | 50 | 11 |
| 2017 | 61 | Aug 1–Sep 30 | 24 | 37 | 24 | 37 |
| 2018 | 61 | Aug 1–Sep 30 | 37 | 24 | 41 | 20 |
| 2019 | 60 | Aug 1–Sep 29 | 49 | 11 | 54 | 6 |
| 2020 | 49 | Aug 10–Sep 27 | 13 | 36 | 13 | 36 |
| 2021 | 61 | Aug 1–Sep 30 | 23 | 38 | 53 | 8 |
| 2022 | 70 | Aug 1–Oct 9 | 33 | 37 | 52 | 18 |
| 2023 | 52 | Jul 31–Sep 20 | 41 | 11 | 41 | 11 |
| 2024 | 25 | Aug 1–Aug 25 | 24 | 1 | 24 | 1 |
| 2025 | 59 | Aug 1–Sep 28 | 33 | 26 | 50 | 9 |
| 2026 | 61 | Aug 1–Sep 30 | 35 | 26 | 60 | 1 |

August calendar is 13 × 31 = 403 species-days. Classification:

| August status | Chinook | Coho |
| --- | --- | --- |
| present (includes true zero kept with positive effort) | 328 | 344 |
| missing (not a zero) | 40 | 45 |
| closed (not a zero catch) | 26 | 13 |
| unverified | 9 | 1 |

True August zeros with positive effort, kept as observations rather than gaps: Chinook 11, Coho 27.

2024 WDFW table ends **2024-08-25**. August 26–31 are `missing` / `not_listed_in_agency_report` for both species. They were not fabricated. August 15 is also missing inside the published span (the one blank CPUE day in the 25-row 2024 table).

2015 Chinook August 29–31 are `closed` (`official_2015_chinook_retention_closed`). Coho on August 29 is missing (`not_sampled_or_zero_effort`), not closed; Coho August 30–31 have retained CPUE. The closure was not labeled zero catch.

2020 August 1–13 are `closed` for both species (`official_2020_preopening_no_salmon_fishery`), including days the table does not list. Chinook August 28–31 2020 are `closed`. Coho those days are missing (not sampled), not a zero and not a Chinook-style closure.

Other August Chinook closures from the source closed flag, not filled with zeros: 2021-08-27 through 2021-08-31 and 2022-08-31.

Unverified, left in the staged file, not set to zero:

- **2025-08-27** both species. Source row is 124 boats, 5 anglers, 3 Chinook kept, 141 Coho kept (staged CPUE 0.6 and 28.2). Status `unverified` with `inconsistent_cross_species_sample_effort`. The August quality table still says `observed_retained_cpue`. This audit does not delete the row.
- 9 Chinook illegal-retention days, which are also the 2018–2019 retention-note conflicts: 2018-08-25, 2018-08-26, 2018-08-29, 2018-09-03, 2019-08-21, 2019-08-24, 2019-08-25, 2019-08-30, 2019-08-31.
- 4 Chinook retention-note conflicts without the illegal flag: 2025-09-18 through 2025-09-21.

`historical_audit.json` `ready_for_modeling` is false. Its error list matches those conflicts plus one suspect fish-per-angler day (2025-08-27).

No zero-effort row had positive catch, and no zero-effort row had a stored CPUE of 0.

## ODFW encounter CPUE

Separate from WDFW. Basis was read from the staged `report_basis` column and compared with `odfw_reports/odfw_buoy10_YEAR_manifest.json` and `model_views/source_model_views_manifest.json`. They agree. The year number was not used to assign basis. Production files were not relabeled.

| Year | Staged rows | Basis | August rows | Zero-effort rows | Observed-effort rows | Effort column that is blank |
| --- | --- | --- | --- | --- | --- | --- |
| 2023 | 91 | estimated | 31 | 24 | 67 | `sampled_anglers` (91). Design is estimated angler trips, not a missing file |
| 2024 | 88 | sampled | 31 | 4 | 84 | `angler_trips` (88). Design is sampled anglers |
| 2025 | 92 | estimated | 31 | 8 | 84 | `sampled_anglers` (92) |
| 2026 | 92 | estimated | 31 | 8 | 84 | `sampled_anglers` (92) |

Model views: `odfw_estimated` 275 rows (2023+2025+2026), `odfw_sampled` 88 rows (2024), `wdfw` 742 rows. Manifest row counts match. `approved_for_training` is false. Same calendar day appears in both agencies on **197** days, matching `matched_agency_days`. Those days were not pooled and are not independent samples.

Excluded date labels with no numeric cells, not converted into dated zero rows:

- 2025: `1-Nov`, `2-Nov`
- 2026: `1-Nov`

Zero-effort rows have `sampling_status=zero_effort_not_model_label`. The printed `chinook_reported_rate` cell is 0 on those rows (24, 4, 8, 8). The model-view encounter columns (`chinook_encounter_cpue` / `chinook_sample_encounter_cpue` and the Coho twins) are null on every zero-effort row (0 leaked rates). This audit does not treat the printed 0 as catch CPUE. No zero-effort row had positive catch.

## Passage

52 staged FPC series (Bonneville and Willamette Falls × Chinook and Coho × 2014–2026).

Negative source values: **136 rows across 34 series**, identical to `passage_backfill_inventory.csv`. Each stays `negative_source_value` (example source value `-1` on Bonneville Chinook 2014-12-18 and 2014-12-20). Non-negative `adult_count` is missing on those rows. None were coerced to zero, and no year was dropped.

By year: 2014: 7, 2015: 9, 2016: 5, 2017: 3, 2018: 3, 2019: 8, 2020: 10, 2021: 11, 2022: 14, 2023: 30, 2024: 17, 2025: 18, 2026: 1.

Internal calendar gaps inside completed years, not filled: 112 series-days across 12 series. Largest: Willamette Falls Chinook and Coho 2020, 39 missing days each (327 rows, span still Jan 1–Dec 31). Also WFA 2022 (8 each), WFA 2023 (5 each), WFA 2015 (2 each), Bonneville Chinook and Coho 2014 and 2017 (1 each).

2026 is a partial archive, not a zero tail: Bonneville through 2026-11-07 (311 rows, 54 trailing days not imputed), Willamette Falls through 2026-11-05 (309 rows, 56 trailing days not imputed). One 2026 negative is Bonneville Coho.

Duplicate `(source, station, species, date)` keys: 0.

## Environment

The inventory below is the coverage measured before the 2026-11-15 recovery. The recovery section records the files parsed and the observations downloaded after that inventory.

USGS lower Columbia daily staged files, 2014–2025: discharge `00060` is present every calendar day (365, or 366 in 2016, 2020, and 2024), including all 31 August days. Temperature `00010` and turbidity `63680` are **not on the staged table in any year**. The yearly file is on disk; the source response that was staged has no observations for those parameters. They were not stored as zeros. **2026 USGS is not on disk** (different from the missing parameters above).

NDBC daily valid-day counts are days with `*_valid_samples > 0`. Sentinel means and false zeros: **0** across 46029 and 46243, 2014–2025. Staged observation tables did not retain 99 / 999 / 9999 as measurements. Full per-year per-variable counts are in the summary JSON under `coverage.environment.ndbc_valid_days`.

Ranges of valid days (12 staged years, 2014–2025):

| Station | Variable | Valid days | August valid days | Reading |
| --- | --- | --- | --- | --- |
| 46029 | wind, gust, wave, period, pressure, air temp, water temp | 154–366 | 0–31 | Observed some years, gappy in others |
| 46243 | wave, dominant/average period, water temp | 318–366 | 30–31 | Observed; not a complete year every year |
| 46243 | wind, gust, pressure | 0–0 | 0 | **Source does not observe these in the staged files.** Files exist. Not “not on disk” and not zero |
| 46243 | air temp | 0 in 2014–2024; 43 in 2025 | 0 | Not a usable air-temperature series |

Notable 46029 gaps (valid days / calendar days), not zeros: 2015 wind and gust 246/365 with **0 August wind days**, 2015 waves 325/365 (11 August days); 2021 waves, DPD, and APD **154/365**; 2024 wind, gust, waves, periods, and pressure **198/366**. **2026 NDBC daily files for 46029 and 46243 are not on disk.**

46029 historical audits for **2014–2020** each record one excluded leading prior-year row, 31 Dec 23:50 UTC. Status `rejected`. Those rows are not target-year observations. No other boundary rows were in those audits.

### Environment recovery, retrieved 2026-11-15

Parser `environment-recovery/1`. Station remains `USGS-14246900`. NDBC stations remain `46029` and `46243`. Bonneville, Astoria `9439040`, and Longview `9440422` were not substituted. Outputs are under gitignored `artifacts/environment_recovery/`. The pinned `artifacts/environment/` files, the frozen Ridge file, and the 2026-11-11 issuance files were hashed before and after: 111 environment files unchanged, Ridge SHA-256 `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd` unchanged, issuance manifest `8497f4a6…`, prediction ledger `09e3c307…`, and tide CSV `fecdac1d…` unchanged. `approved_for_training` and `approved_for_modeling` are false. `forecast_time_availability_verified` is false. A download or `last_modified` timestamp from this run is not evidence the value existed at an earlier forecast cutoff.

Pinned 2014–2025 USGS responses were reparsed in place without rewriting them. Each self link requested `00060`, `00010`, and `63680` at statistic `00003`. Reparsed discharge day counts match the previous staged tables: 365, or 366 in 2016, 2020, and 2024. Raw SHA-256 values match `environment_YEAR_audit.json`. Temperature and turbidity daily-mean features are absent from those responses. The reparse writes an explicit missing row for each absent pair. It does not write a zero. The 2025 discharge file contains 343 `Approved` days and 22 `Provisional` days, 2025-12-10 through 2025-12-31. That split is already in the pinned staged CSV. It was not a new download.

New USGS daily captures, all statistic series kept separate:

| Series | 2014 | 2015–2025 observed days | 2026 | Catalog count |
| --- | --- | --- | --- | --- |
| Discharge `00060` daily mean `00003` | pinned, unchanged | pinned, unchanged | 311 provisional days, 2026-01-01 through 2026-11-14 | current series continues through 2026-11-14 |
| Turbidity `63680` daily maximum `00001`, unit `_FNU` | response had 0 features | 31, 229, 364, 337, 351, 365, 359, 363, 362, 366, 362 | 317 provisional days through 2026-11-14 | 3806 |
| Turbidity `63680` daily minimum `00002`, unit `_FNU` | response had 0 features | 31, 228, 364, 337, 352, 365, 362, 363, 362, 366, 362 | 317 provisional days through 2026-11-14 | 3809 |
| Turbidity `63680` daily median `00008`, unit `_FNU` | response had 0 features | 31, 228, 365, 337, 351, 364, 357, 363, 362, 366, 360 | 316 provisional days through 2026-11-14 | 3800 |
| Turbidity `63680` daily mean `00003` | 0 | 0 | 0 | no daily-mean row in the series catalog |
| Water temperature `00010` daily mean `00003` | 0 | 0 | 0 | series ends 2003-09-30, count 3326 |

Observed turbidity days through 2023 are approved. In 2024 each statistic has 29 approved days and 337 provisional days. 2025 and 2026 turbidity days are provisional. The three turbidity totals equal the current-generation series-catalog counts retrieved with the catalog response. 2015 turbidity begins 2015-11-21 and ends 2015-12-21 in this capture. Later years have internal gaps; those days are not filled. 2016 daily maximum is missing 137 days inside its first-to-last span. The same pattern, with different counts, is in the comparison JSON for the minimum and median.

2026 discharge is missing these days inside 2026-01-01 through 2026-11-14: `2026-04-09`, `2026-07-02`, `2026-07-31`, `2026-09-30`, `2026-10-01`, `2026-10-05`, `2026-10-15`. Days after 2026-11-14 are not in the response. They were not stored as zero discharge.

Water-temperature and turbidity daily-mean requests for `2014-01-01/2026-12-31` each returned a FeatureCollection with zero features. Discrete water-quality samples (`qw`, temperature count 548 through 2024-02-13) and instantaneous values (`uv`, turbidity count 4013, location text `Right bank dolphin`, through 2026-11-15) remain unstaged. They are different methods. The earlier turbidity generation marked `[(2)]` ended 2007-09-30 and was not requested.

NDBC 2026, retrieved the same afternoon. The historical year files `46029h2026.txt.gz` and `46243h2026.txt.gz` returned HTTP 404. January–August are the month-code gzip files. September is the plain-text `46029.txt` / `46243.txt` file in the September directory. October, November, and December month files returned HTTP 404. `realtime2` supplements the period after September. QC and realtime timestamps did not collide: 0 rejected duplicate rows. Sentinel and false-zero days: 0.

| Station | Variable | Valid days | First | Last | Gap inside the span |
| --- | --- | --- | --- | --- | --- |
| 46029 | wind, gust | 310 | 2026-01-01 | 2026-11-15 | 2026-04-14 through 2026-04-22 |
| 46029 | wave height, periods, pressure, water temperature | 319 | 2026-01-01 | 2026-11-15 | none |
| 46029 | air temperature | 207 | 2026-04-23 | 2026-11-15 | none inside that span; January–April 22 have no valid air-temperature samples |
| 46243 | wave height, periods, air temperature, water temperature | 319 | 2026-01-01 | 2026-11-15 | none |
| 46243 | wind, gust, pressure | 0 |  |  | files are present; these fields have no valid samples |

Days after 2026-11-15, including all of December, are not in the captured files. They were not imputed. NDBC timestamps are UTC observation times. The HTTP `Last-Modified` header on realtime is download metadata, not a forecast-availability time.

Row-level comparison, request URLs, response hashes, retrieval timestamps, and catalog notes are in `research_results/environment_recovery_coverage.json`.

### Retrospective feature table, built from the 2026-11-15 capture

Table version `environment-feature-table/1`. This is a research table for August target dates. It is not an operational as-of backtest. `publication_vintage` is `unproven_historical_vintage`. `forecast_time_availability_verified`, `approved_for_training`, `approved_for_modeling`, and `operational_asof_backtest` are false. A retrieval timestamp or USGS `last_modified` value from the capture does not establish that the observation was published at a past issuance. No model was fit. The frozen Ridge file and the 2026-11-11 issuance files were hashed before and after this build and were unchanged.

For target date T the issue cutoff is seven America/Los_Angeles calendar days earlier. The window is T−14 through T−8. The cutoff day and the target day stay out of the window. A window with any missing or incomplete day has a null value. NDBC samples are assigned to their Pacific-local date. A Pacific day is complete when valid samples cover at least 18 distinct local clock hours and at least 17 hours from the first valid sample to the last. USGS daily statistics stay on their labeled calendar date. Instantaneous series are not merged into those dates. Turbidity daily maximum `00001`, minimum `00002`, median `00008`, and daily mean `00003` stay in separate columns. The minimum, maximum, and median are not substituted for a daily mean.

The target list is the WDFW August quality audit: 13 × 31 = 403 dates, 2014–2026. `wdfw_chinook_retained_cpue` is attached only for the 328 research rows kept by `select_audited_august` for Chinook. That column is retained catch per sampled angler. ODFW encounter CPUE is not in the table. Null CPUE stays null. The 2025-08-27 research label is null because that date is quarantined for inconsistent sample effort; the August quality reason on the row is still `observed_retained_cpue`. Fifteen audit dates are absent from the WDFW model view and also have a null label: 2020-08-01 through 2020-08-09 (`official_2020_preopening_no_salmon_fishery`) and 2024-08-26 through 2024-08-31 (`not_listed_in_agency_report`).

Eligible means every day in the seven-day window has a numeric value. Approved-observation rows are the USGS windows whose days are all `Approved`. Provisional windows keep the numeric mean and are counted separately. NDBC windows can be eligible for retrospective research and are not approved observations, because publication time is unproven.

| Feature | Eligible / 403 | Approved observations | Research-label eligible / 328 | Null reason |
| --- | ---: | ---: | ---: | --- |
| USGS `00060` daily mean discharge | 396 | 372 | 321 | 7 internal gaps; 24 provisional eligible |
| USGS `00010` daily mean temperature | 0 | 0 | 0 | 403 absent series |
| USGS `63680` daily maximum turbidity | 306 | 213 | 242 | 62 absent before the series starts; 35 internal gaps; 93 provisional eligible |
| USGS `63680` daily minimum turbidity | 306 | 213 | 242 | same pattern as the maximum |
| USGS `63680` daily median turbidity | 299 | 206 | 235 | 62 absent; 42 internal gaps; 93 provisional eligible |
| USGS `63680` daily mean turbidity | 0 | 0 | 0 | 403 absent series |
| NDBC `46029` wind speed | 365 | 0 | 303 | 31 internal gaps, all in 2015; 7 incomplete days |
| NDBC `46029` wave height | 363 | 0 | 305 | 6 internal gaps; 34 incomplete days |
| NDBC `46029` sea temperature | 378 | 0 | 319 | 6 internal gaps; 19 incomplete days |
| NDBC `46243` wind speed | 0 | 0 | 0 | 403 absent series; the station does not observe wind |
| NDBC `46243` wave height | 393 | 0 | 320 | 10 incomplete days |
| NDBC `46243` sea temperature | 393 | 0 | 320 | 10 incomplete days |

2026 discharge windows are provisional. August 8 through August 14 are null because 2026-07-31 is an internal gap inside the captured span. Those seven dates were not filled with the neighboring days. Turbidity windows in 2014 and 2015 are absent because the current generation starts 2015-11-21. Every 2016 August turbidity window is an internal gap. Turbidity windows in 2024, 2025, and 2026 are provisional. On 2019-08-15 the maximum, minimum, and median window means are about 3.81, 1.86, and 2.89 FNU. The daily-mean turbidity feature on that date is null.

Eight NDBC 2026 requests returned HTTP 404: the historical year gzip and the October, November, and December month files for `46029` and `46243`. A 404 records an unavailable file. It is not proof that the observations never existed. August 2026 features use the captured QC and realtime files, which cover those dates. Days after the capture are not in this August table.

Files: `research_results/environment_feature_table.csv` (4,836 rows, SHA-256 `0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821`), `research_results/environment_feature_schema.json`, and `research_results/environment_feature_eligibility.json`. Synthetic fixture tests do not read these files. `test_committed_feature_audit_is_retrospective_and_has_no_cutoff_leakage` checks this committed audit.

```text
/Users/sambezzant/chrome-ai/.venv/bin/python -m chrome_ai.environment_feature_table \
  --archive-dir /Users/sambezzant/chrome-ai/artifacts/environment \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --model-views-dir /Users/sambezzant/chrome-ai/artifacts/model_views \
  --quality-dir /Users/sambezzant/chrome-ai/artifacts/quality_audit \
  --historical-dir /Users/sambezzant/chrome-ai/artifacts/historical \
  --ridge /Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issuance_manifest.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issued_shadow_predictions.jsonl \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/noaa_issued_predicted_tides.csv \
  --table /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/environment_feature_table.csv \
  --schema /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/environment_feature_schema.json \
  --report /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/environment_feature_eligibility.json
```

### Lower Columbia estuary temperature, Astoria 9439040

Table version `estuary-temperature-feature-table/1`. This is estuary water temperature at the Columbia mouth. It is a separate measurement from USGS daily-mean river temperature at `USGS-14246900` and from NDBC offshore sea temperature. The USGS `00010` / `00003` feature remains an absent series, 0 eligible dates out of 403. The environment feature table at SHA-256 `0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821` was not rewritten. The sentence above, that the USGS/NDBC recovery did not substitute Bonneville, Astoria, or Longview for that gauge, still describes that recovery.

Astoria `9439040` is the CO-OPS NWLON and Lower Columbia River PORTS tide station at 46.207306 N, 123.7683 W. Water-temperature sensor E1 on DCP 1 is 13.712947 ft below MLLW. Retrieved metadata reports status disabled. The sensor message is `2026-10-08 23:00:00&Suspect Data - Data failed to meet QC standards - under review.` The message carries no timezone. The literal timestamp stays unproven. A processing rule may exclude a stored sample at or after the earlier candidate, the wall time read as UTC, and that rule is an assumption rather than a source fact. It does not relabel a short day whose accepted samples end before both candidates, and it does not turn an empty retrieved day into `dissemination_disabled`. Longview `9440422` is the other official CO-OPS water-temperature station inside the lower Columbia box used here. Its E1 sensor is 7.844488 ft below MLLW and was enabled at retrieval. It is upstream. None of its observations were downloaded, and none were spliced into Astoria.

NOAA Technical Report NOS CO-OPS 114 says the Astoria E1 sensor deployed in 1993 drifted upward from November 2007 through May 2014, and that the replacement sensor then dropped and stayed level. The official file `9439040_final_daily_flagged.csv` marks every calendar day from 2007-11-01 through 2014-05-14 with `manual_flag=1`. 2014-05-15 is unflagged. That file is the rejection calendar. Its daily means are not the feature values. The same file also flags 2017-01-10 through 2017-02-08 and 2017-12-01 through 2017-12-02. Those days are null. The file ends 2023-10-10. A later complete day can still be retrospective research. The end of that review does not prove the value was published at a past forecast cutoff.

The feature series is hourly `water_temperature`, GMT, metric, from 2014-01-01 through the capture clock 2026-11-15. The derived daily statistic is `pacific_complete_hourly_mean`: the unweighted mean of QC-accepted hourly samples on a Pacific day with at least 18 distinct America/Los_Angeles clock hours and a span of at least 17 hours. The August feature is the unweighted mean of T−14 through T−8. One missing, rejected, or incomplete day makes the window null. Feature id `coops:9439040:E1:water_temperature:pacific_complete_hourly_mean:complete_7d_mean`. The sensor generation changes on 2014-05-15 to `E1-DCP1-replacement-2014-05-15`. Every eligible August window uses that generation. A present value has `quality_flag=publication_unproven`. Approved observations: 0. `forecast_time_availability_verified` is false.

| Year | Eligible / 31 August dates | Research-label eligible | Null reason |
| --- | ---: | ---: | --- |
| 2014 | 31 | 28/28 | |
| 2015 | 31 | 25/25 | |
| 2016 | 31 | 29/29 | |
| 2017 | 31 | 24/24 | |
| 2018 | 31 | 27/27 | |
| 2019 | 31 | 24/24 | |
| 2020 | 31 | 13/13 | |
| 2021 | 31 | 23/23 | |
| 2022 | 31 | 28/28 | |
| 2023 | 31 | 24/24 | |
| 2024 | 0 | 0/24 | `api_reported_no_data` |
| 2025 | 0 | 0/28 | `api_reported_no_data` |
| 2026 | 0 | 0/31 | `qc_excluded` |

Eligible August windows: 310/403. Research-label eligible: 245/328. The 2014–2023 windows fall inside the manual-review calendar. 2014-05-14 is the last drift day and is null. 2014-05-15 is the replacement sensor; its Pacific hourly mean is 14.775 °C. The 2014-08-01 window is 20.624 °C. The 2019-08-15 window is 21.629 °C. Eligible August windows span 19.844 °C to 22.894 °C.

Half-year requests for 2024, 2025, and 2026-01-01 through 2026-06-30 returned `No data was found. This product may not be offered at this station at the requested time.` August 2024, August 2025, June 2026, and a six-minute week of 2024-08-01 through 2024-08-07 returned the same message. Six-minute samples are not the feature. The message is not proof that observations never existed. Those days stay null. They were not filled from Longview, from the USGS gauge, or from an offshore buoy.

The stored 2026-07-01 through 2026-11-15 response contains rows. July and August hours are flag `1,1,1` with empty values, so every August 2026 window is `qc_excluded`. Accepted hours resume on 2026-09-04 through 2026-10-07, with holes. Those days are after every August 2026 window. Their daily `quality_flag` is `publication_unproven`, and the manual-review file does not cover them. Later short requests for 2026-06-30 through 2026-07-02 and for 2026-07-01 through 2026-07-03 returned the no-data message while the stored half-year body contains rows on those dates. The stored rows were kept. They stay QC-rejected rows, not measurements. Pacific 2026-06-30 has six evening QC-excluded hours and a no-data response over the earlier GMT date, so the repaired daily reason records both facts. 2026-10-08 has 16 accepted hours ending at 15:00 PDT, before both readings of the unzoned message, and the repaired reason is `incomplete_day` with a null value. Later empty days stay `internal_gap`. The predecessor tables under `research_results/` keep the earlier labels byte-for-byte. The repaired derived files are `research_results/estuary_temperature_quality_revision/2/`. That revision was rebuilt from the captured inputs with live fetch refused. The comparison found 40 daily classification changes, and every changed value stays null. `2026-06-30` moves from `qc_excluded` to `qc_excluded_partial_day_inside_api_no_data_response`. `2026-10-08` moves from `dissemination_disabled` to `incomplete_day`. `2026-10-09` through `2026-11-15` move from `dissemination_disabled` to `internal_gap`. August feature values, reason codes, and eligibility are unchanged: 310 eligible dates before and after. The corrected August feature table is byte-identical to the predecessor. The corrected eligibility envelope names `estuary-temperature-feature-table/1`. The environment table stays `environment-feature-table/1`.

Raw responses, the QC zip, the report PDF, station metadata, and the confirmatory probes are under gitignored `artifacts/estuary_temperature/`. The frozen Ridge file and the 2026-11-11 issuance were hashed before and after this build and were unchanged.

Predecessor files, unchanged: `research_results/estuary_temperature_daily.csv` (SHA-256 `010e2b88791c10cc1e754fa48087ebd5f954f20d381c10385d5cb5b810d5058e`), `research_results/estuary_temperature_feature_table.csv` (SHA-256 `2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285`), `research_results/estuary_temperature_schema.json` (SHA-256 `bf6169914fb253e294637479e4403d5d61f9830b2e2cdf85cd1ba8ed632adf8f`), `research_results/estuary_temperature_source_selection.json` (SHA-256 `79c5bc3c7652fe8763c695285935ffd41f1f9c0acaf5dcec890a8efde2a8816e`), and `research_results/estuary_temperature_eligibility.json` (SHA-256 `42528ef003b8052c50d822eeafcbcb069b8e046ba253d29c03645d682e7cbb51`). Synthetic fixture tests do not read these files. `test_committed_estuary_audit_is_retrospective_and_has_no_cutoff_leakage` checks this committed audit.

Corrected revision `research_results/estuary_temperature_quality_revision/2/`: daily `ab6a96a50308108aeaef3ae20078d19f39e619ca9651783a197c6cc50240810d`, feature table `2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285` (byte-identical to the predecessor), schema `1ef5dbce3d6f4a54c9aa9347019ec41b3a14dbe61d9a65d2dd86f29d669534a1`, source selection `79c5bc3c7652fe8763c695285935ffd41f1f9c0acaf5dcec890a8efde2a8816e` (byte-identical), eligibility `0214d40c0ec01be9465ecaa79fe80cecea65fd44bde11a37ab4c0fd7bb764b1a`, and `before_after.json` `e8d64069f93dbbd047583c8fdbdf18aa3a573c9374bfb6f3b28a85e6f8e31335`. The before/after file records the predecessor hashes, the input fingerprints, and each changed daily classification.

```text
/Users/sambezzant/chrome-ai/.venv/bin/python -m chrome_ai.estuary_temperature \
  --output-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --model-views-dir /Users/sambezzant/chrome-ai/artifacts/model_views \
  --quality-dir /Users/sambezzant/chrome-ai/artifacts/quality_audit \
  --historical-dir /Users/sambezzant/chrome-ai/artifacts/historical \
  --ridge /Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issuance_manifest.json \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/issued_shadow_predictions.jsonl \
  --protect /Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d/noaa_issued_predicted_tides.csv \
  --preserved-table /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/environment_feature_table.csv \
  --preserved-report /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/environment_feature_eligibility.json \
  --archive-dir /Users/sambezzant/chrome-ai/artifacts/environment \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --daily /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/estuary_temperature_daily.csv \
  --table /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/estuary_temperature_feature_table.csv \
  --schema /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/estuary_temperature_schema.json \
  --report /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/estuary_temperature_eligibility.json \
  --selection /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/research_results/estuary_temperature_source_selection.json \
  --min-interval 1.0
```

## Tides

Astoria high/low files `tides_historical/astoria_predicted_hilo_YEAR_*`, 2014–2026: every calendar day is present (365 or 366), August 31/31, 0 missing dates, 0 duplicate dates. Manifests say `data_kind=astronomical_hilo_predictions`, `historical_publication_verified=false`, `approved_for_training=false`. These are regenerated astronomical predictions, not historical issuance vintages and not observed water levels or catch outcomes. Dates after the audit clock in 2026 are still predictions.

**2027 tide files are not on disk.** They were not fabricated.

## Historic raw and checksums

`historic_raw/historical_source_inventory.json`: 31 records, 14 files on disk, 17 absent. On disk: NDBC 46029 stdmet gzip **2004–2013** (`downloaded_needs_review`) and ODFW Buoy 10 PDFs **2023–2026**. The gzip files were checksummed only. They were not parsed into daily observations. Absent, inventory status `failed`, not on disk: 1984–1987 and 1991–2003. That is absence of the file, not a zero wave year.

Each ODFW PDF under `historic_raw/` matches the bytes of `odfw_reports/odfw_buoy10_YEAR_raw.pdf` (no copy disagreement).

Manifest SHA-256 checks: **385 files checked, 385 matched, 0 missing claimed files, 0 mismatches.** That includes WDFW HTML and daily/stratum tables, August quality outputs, model views, ENSO manifest, ODFW raw PDFs and staged CSVs, FPC response/raw/staged/flag files, USGS raw JSON and staged CSV, NDBC gzip plus observation and daily CSV, tide raw/events/daily, and historic-raw inventory hashes.

## Still unapproved

- Model-view manifest `approved_for_training: false`, `review_required: true`.
- WDFW `ready_for_modeling: false`.
- ODFW staged rows `approved_for_modeling: false`.
- Passage manifests are review-only; negatives remain unresolved source values.
- Environment and tide manifests are not forecast-eligible. NDBC dates are UTC observation times, not publication times.
- The 2026-11-15 environment recovery is unapproved for training and modeling. The retrospective feature table built from it is also unapproved. It is not an operational forecast feature set.
- The Astoria `9439040` estuary temperature series is unapproved for training and modeling. A present value is `publication_unproven`. It is a separate measurement from the absent USGS daily-mean river temperature.
- August 2027 catch is **not on disk**. `artifacts/shadow_models/chinook_ridge_2027_v1.json` is on disk and was **not** read as an outcome and not used for fitting.

## Deliberately not imputed

- 2024-08-26 through 2024-08-31 WDFW.
- Other missing August creel days and in-table blank CPUE days.
- 2015 Chinook closure and 2020 preseason / Chinook closure days.
- 2025-08-27 CPUE (kept as staged numbers, marked unverified, not replaced).
- ODFW November labels that have no numeric cells.
- ODFW zero-effort days.
- Passage negatives, internal gaps, and 2026 days after the last staged observation.
- USGS daily-mean temperature and daily-mean turbidity, which the 2026-11-15 requests also returned with zero features. Daily turbidity minimum, maximum, and median were staged later as separate series; their internal gaps were not filled.
- Astoria days inside the documented drift run through 2014-05-14, the 2017 manual-flag runs, QC-rejected hours, incomplete Pacific days, CO-OPS no-data responses for 2024–2025 and January–June 2026, and any stored hour at or after the earlier candidate reading of the unzoned `2026-10-08 23:00:00` sensor message. That reading is a processing assumption. The captured series contains no such hour. `2026-10-08` stays incomplete, and later empty days stay internal gaps. Longview was not spliced into those days. The QC daily means were not copied in as hourly means.
- NDBC sensors with no valid samples, including 46243 wind, gust, and pressure in the 2026 capture. 2026 days after the last captured observation were not filled.
- Incomplete seven-day environmental windows, including the 2026 discharge windows for August 8 through August 14. The missing 2026-07-31 observation was left null.
- 2027 tides and 2027 catch.
- Pre-2014 NDBC years that are not on disk.

## Parser note (not patched)

No shared parser was modified.

`chrome_ai/salmon_quality_audit.py` still labels 2025-08-27 `observed_retained_cpue` for both species, while `historical_audit.json` counts one suspect fish-per-angler day and `provisional_eval` quarantines that date later. Evidence in the staged source row: 124 boats, 5 anglers, 3 Chinook kept, 141 Coho kept. Smallest fix, for the lead to integrate: mark that single date unverified for both species in the August quality reason, without deleting the staged row and without writing CPUE 0. Daily CPUE arithmetic on the other 742 days matched summed counts over effort, so this is a classification gap, not a checksum or aggregation bug.

`odfw_reports.py` stores the printed rate 0 on zero-effort rows and sets `zero_effort_not_model_label`. Model-view encounter CPUE is already null there. No patch proposed. Callers must not read `*_reported_rate` as the encounter target.

`artifacts/staged/wdfw_suspicious_days.csv` is the older single-year staging snapshot and is empty. The 2014–2026 historical daily file still contains 2025-08-27. That is two artifact generations, not a silent deletion.
