# Estuary repair acceptance

Reviewed repair: `c82358ac6bc36de5f2c9f7d685f45121eca71fd2`

Branch under test: `agent/estuary-quality-repair`

Original independent review: `e3482ff73da9a09f51ab93b503d07beec0b00243`

Acceptance branch: `agent/estuary-repair-acceptance`

Worktree: `/Users/sambezzant/chrome-ai-worktrees/estuary-repair-acceptance`

The acceptance worktree started at that repair commit. Production modules, the predecessor artifacts, revision `research_results/estuary_temperature_quality_revision/2/`, PR #37, and the other workers' branches were not edited.

Expected day classifications come from `tests/independent_estuary_repair_acceptance/oracle.py`. That module does not import the production classifier.

## Conclusion

The three repairs hold on this commit. No remaining estuary defect was found by these checks.

- The sensor text `2026-10-08 23:00:00` stays unproven. It has no offset.
- Reading that wall time as UTC (`2026-10-08T23:00:00+00:00`) or as America/Los_Angeles (`2026-10-09T06:00:00+00:00`) is a processing assumption. October 2026 is PDT, UTC−7.
- Pacific 2026-10-08 keeps 16 accepted hours, 00:00 through 15:00 local, all before the earlier candidate. The day is `incomplete_day` and the value is null. The mean of those hours is not stored.
- A sample at the earlier candidate is `dissemination_disabled` under that assumption. The notice status stays `unproven`.
- Empty days from 2026-10-09 through 2026-11-15 are `internal_gap`, value null. The detail says the unzoned notice does not establish the absence. Those days are not relabeled as restored observations.
- The corrected eligibility envelope, its nested schema, the schema file, and every feature row use `estuary-temperature-feature-table/1`. The predecessor envelope still says `environment-feature-table/1`.
- Pacific 2026-06-30 keeps six QC-excluded hours and the no-data coverage of GMT 2026-06-30. The value stays null. A request range that contains only one of the two GMT dates does not mark the Pacific day as fully covered.

## Commands and local results

Research-only interpreter, no database driver: `/tmp/chrome-ai-estuary-acceptance/venv/bin/python`

Created with `python3 -m venv` and `pip install -r requirements-research.txt`. `psycopg` is not installed. `/Users/sambezzant/chrome-ai/.venv` was not used. No database was started.

```text
python -m pytest tests/independent_estuary_repair_acceptance tests/test_estuary_temperature.py tests/independent_environment_review -q --tb=line -ra
```

Result: `34 passed` in 7.51s. Exit code 0. The eight new acceptance tests are included. None skipped on this machine because the gitignored captures were present.

Declared cloud interpreter: `/tmp/chrome-ai-estuary-acceptance-cloud/venv/bin/python`

Created separately with `pip install -r requirements-cloud.txt` (`psycopg` 3.3.8). No database was started.

```text
python -m pytest tests -q --tb=line -ra
```

Result: `352 passed, 1787 warnings` in 38.71s. Exit code 0. That is the repair commit's suite plus the eight acceptance tests.

The same full command in the research-only environment: `5 failed, 347 passed, 1787 warnings` in 16.37s. Exit code 1. All five failures are `ModuleNotFoundError: No module named 'psycopg'`:

- `tests/test_cloud_automation.py::test_reject_administrator_or_wrong_pooler_or_weak_tls`
- `tests/test_cloud_automation.py::test_bootstrap_uri_percent_encodes_reserved_password_characters`
- `tests/test_cloud_source_archive.py::test_archive_verifies_bytes_and_refuses_to_rewrite`
- `tests/test_restore_drill.py::test_refuses_supabase_or_remote_database`
- `tests/test_restore_drill.py::test_accepts_explicit_loopback_disposable_db_only`

Those five are missing prerequisites. They pass in the environment that installs `requirements-cloud.txt`. They are not estuary implementation failures. The estuary acceptance tests passed in the environment without `psycopg`.

## Independent checks

Adjacent cases, not only the repair author's examples:

- 2026-10-07, 24 clear hours at 15.5 °C, is `observed`. The notice does not move backward.
- One minute before `2026-10-08T23:00:00+00:00` stays `observed`. That instant and one minute after are `dissemination_disabled`. The policy status remains `unproven`.
- 2026-10-08 hours 00 through 16 include the earlier candidate. The day is `dissemination_disabled` and the value is null.
- Empty 2026-10-08 is `internal_gap` without the later-day notice suffix, because the Pacific day starts before both candidate readings.
- Empty 2026-10-09 and 2026-11-15 carry the suffix and stay null.
- 2026-11-16 is `beyond_capture` and null.
- 2014-05-14 with a complete-looking day stays `documented_sensor_drift` and null. 2014-05-15 at 14.0 °C is `observed`.
- Pacific 2026-06-30 touches GMT 2026-06-30 and GMT 2026-07-01. Pacific 2026-01-15, under PST, touches GMT 2026-01-15 and GMT 2026-01-16. A span that contains only the first GMT date leaves an empty Pacific day as `internal_gap`, not `api_reported_no_data`.
- QC-excluded hours on the morning of 2026-06-30, with a no-data span that covers only GMT 2026-07-01, record both facts and name GMT 2026-07-01. The value is null.
- When both GMT dates are inside the no-data span and QC-excluded hours are stored, the reason stays `qc_excluded`, the sample count stays 6, and the value stays null. The stored hours are not replaced by the no-data message.

The stored half-year body `9439040_2026-01-01_2026-06-30_hourly.json` is the no-data message. The body `9439040_2026-07-01_2026-11-15_hourly.json` holds the rows. October 8 contributes 16 rows, flags `0,0,0`, local hours 0 through 15, none at or after `2026-10-08T23:00:00+00:00`. June 30 contributes 6 rows, local hours 18 through 23, flags `1,1,1`, empty values. The probe `9439040_2026-06-30_2026-07-02_h.json` is also a no-data message. The rebuilt daily row still has sample count 6.

## Recount of revision 2

Daily calendar: 4,702 rows, 2014-01-01 through 2026-11-15, one row per date, same dates before and after.

Classification changes found by comparing the predecessor and corrected daily files directly: 40. Byte-level value changes: 0. Numeric changes at tolerance `1e-9`: 0. The committed `before_after.json` list matches that comparison.

| Dates | Count | Before | After | Values |
| --- | ---: | --- | --- | --- |
| 2026-06-30 | 1 | `qc_excluded` | `qc_excluded_partial_day_inside_api_no_data_response` | blank, blank |
| 2026-10-08 | 1 | `dissemination_disabled` | `incomplete_day` | blank, blank |
| 2026-10-09 through 2026-11-15 | 38 | `dissemination_disabled` | `internal_gap` | blank, blank |

August feature table: 403 rows, every `target_date` in August, one row per `(target_date, feature_id)`. Byte SHA-256 of the predecessor and the corrected file are both `2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285`. Because the bytes match, numeric equality is the same result, not a rounded substitute. Eligible dates: 310 before and 310 after. No feature value, reason, or eligibility change. Source selection SHA-256 `79c5bc3c7652fe8763c695285935ffd41f1f9c0acaf5dcec890a8efde2a8816e` is byte-identical. Corrected daily SHA-256 `ab6a96a50308108aeaef3ae20078d19f39e619ca9651783a197c6cc50240810d`. `before_after.json` SHA-256 `e8d64069f93dbbd047583c8fdbdf18aa3a573c9374bfb6f3b28a85e6f8e31335`. The report's predecessor hashes match the files on disk, including environment feature table `0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821`.

## Rebuild

The gitignored captures, model views, quality audit, historical views, frozen ridge, pinned environment archive, recovery archive, and the three 2026-11-11 issuance files were present. `build_estuary_quality_revision` wrote into a temporary directory. Socket connect was refused, and the injected fetch raises if called. Hashes of the capture, archive, recovery, ridge, issuance files, predecessor daily file, and environment table were equal before and after.

The rebuilt daily CSV, feature table, schema, and source selection are byte-identical to revision 2. The rebuilt eligibility report matches the committed report on `table_version`, nested schema version, `daily_sha256`, `table_sha256`, and `daily_reason_counts`. The rebuilt `before_after.json` matches the 40 classification changes, the empty value-change list, and 310 eligible August dates. Its output paths point at the temporary directory, so that manifest is not byte-identical to the committed file.

A clean checkout does not contain `artifacts/`. The rebuild test skips there with `dependency limitation: raw capture inputs are not in this checkout`. That skip is not a passing reproduction.

## CI

Run [43799750119](https://github.com/bezzantsam/chrome-ai/actions/runs/43799750119) on `c82358ac6bc36de5f2c9f7d685f45121eca71fd2` originally failed in `actions/checkout@v4` for both jobs. The error was:

```text
remote: Repository not found.
fatal: repository 'https://github.com/bezzantsam/chrome-ai/' not found
The process '/usr/bin/git' failed with exit code 128
```

Test steps did not run. The run was still failed when this acceptance started. It was rerun once with the existing workflow permissions. The rerun completed success:

| Job | Result |
| --- | --- |
| tests (3.11) | 344 passed in 17.92s |
| tests (3.12) | 344 passed, 1787 warnings in 19.00s |

Those 344 tests are the repair commit. They do not include this acceptance file. The focused workflow `.github/workflows/estuary-repair-acceptance.yml` installs `requirements-research.txt` and runs the estuary acceptance, estuary module tests, and the independent environment review. It uses `actions/checkout@v4` with `contents: read` and does not change repository visibility or checkout safeguards.

## Measured checks on the acceptance commit

Head `f764365b61aeb98440da2ddcd2c892f4a473435a`. Checkout succeeded on every job below. No database was started.

Pull-request run [43815337900](https://github.com/bezzantsam/chrome-ai/actions/runs/43815337900), Estuary repair acceptance:

| Job | Result |
| --- | --- |
| estuary acceptance (3.11) | 33 passed, 1 skipped in 3.07s |
| estuary acceptance (3.12) | 33 passed, 1 skipped in 2.11s |

Both jobs printed the same skip:

```text
SKIPPED [1] tests/independent_estuary_repair_acceptance/test_independent_estuary_repair_acceptance.py:472: dependency limitation: raw capture inputs are not in this checkout: estuary_temperature, model_views, quality_audit, historical, chinook_ridge_2027_v1.json, environment, environment_recovery, issuance_manifest.json, issued_shadow_predictions.jsonl, noaa_issued_predicted_tides.csv
```

That test is `test_rebuild_from_read_only_captures_matches_corrected_products`. The skip is the raw-capture rebuild. It is not an executed reproduction, and it is not a pass. The local research environment, where those gitignored inputs exist, ran the same command as 34 passed and 0 skipped, including the network-refused rebuild.

The branch push of the same commit, run [43815329251](https://github.com/bezzantsam/chrome-ai/actions/runs/43815329251), completed success with the same skip: estuary acceptance (3.11) 33 passed, 1 skipped in 1.91s; estuary acceptance (3.12) 33 passed, 1 skipped in 2.42s.

Pull-request run [43815337877](https://github.com/bezzantsam/chrome-ai/actions/runs/43815337877), Chrome AI research tests, installs `requirements-cloud.txt` and runs `python -m pytest tests -q`:

| Job | Result |
| --- | --- |
| tests (3.11) | 351 passed, 1 skipped in 15.60s |
| tests (3.12) | 351 passed, 1 skipped, 1787 warnings in 13.28s |

That command does not print the skip reason. The local run of the same suite with the captures present was 352 passed and 0 skipped. The one CI skip matches the rebuild test named by the acceptance workflow. The draft remains a draft.
