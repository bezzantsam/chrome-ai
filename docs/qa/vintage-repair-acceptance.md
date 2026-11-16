# Vintage repair acceptance

Reviewed repair: `bb72d6928d3ec465a6beea1a8ec2dfb750706c50`

Repair branch: `agent/environment-vintage-repair`

Repair parent: `1f50936099c91c963ed83cb9bc9d7974a0291b72`

Snapshot base: `d4c8abf8736e66bbc025d5ff3b270a3bd53f43e2` on `agent/environment-vintage-snapshots`

Original independent review: PR #37, head `1f50936099c91c963ed83cb9bc9d7974a0291b72`

Acceptance branch: `agent/vintage-repair-acceptance`

Worktree: `/Users/sambezzant/chrome-ai-worktrees/vintage-repair-acceptance`

The acceptance worktree started at the repair commit above. Production modules, the review report, the demonstration file, the estuary acceptance branch, and the repair branch were not edited.

The repair commit changes:

- `chrome_ai/environment_vintage_snapshot.py`
- `research_results/environment_vintage_repair/2/before_after.json`
- `tests/independent_environment_vintage_review/test_independent_environment_vintage_review.py`
- `tests/test_environment_vintage_repair.py`
- `tests/test_environment_vintage_snapshot.py`

The review-test edit removes the eight `xfail` marks. Those marks are not the acceptance evidence. The reproductions were executed.

Expected selections come from `tests/independent_environment_vintage_review/oracle.py`. That module does not import the production selector.

## Conclusion

The eight contract repairs hold on this commit. No remaining vintage defect was found by these checks.

- An archive time before response completion is `unavailable` / `contradictory_timestamps`. The value 10 is not selected. Refreshing `scientific_binding_sha256` does not make that clock usable.
- A newer capture archived at or before the cutoff, whose body no longer matches its seal, is `unavailable` / `older_version_selected_newer_ineligible`. The older value 10 is not restored.
- A version archived after the cutoff leaves the older eligible value selected. The later value 9 is not used.
- Relabeling the unit or the sensor, without a body that carries the new label, is `unavailable` / `hash_mismatch`. Values 32 and 12 are not selected.
- Moving `observation_end` forward does not clear staleness into a usable row. The day stays unusable, reason `hash_mismatch`.
- Rewriting the quality row to 999 and recomputing only `derived_input_sha256` does not select 999.
- A body replaced after indexing is not selected. A body replaced after `select_inputs` returns is not published as a usable row, and the published manifest does not carry the old hash as the selected source.
- The naive agency text `2026-03-01 00:00:00` is `ambiguous`. The aware stamp `2027-01-01T00:00:00+00:00` is `after_cutoff`. Neither row is selected.
- An aware agency time at or before the cutoff stays selected, with outcome `at_or_before_cutoff`.
- An empty agency time stays `unproven` on a legitimate capture. The oracle records that absence as no agency outcome. It is not treated as a parsed agency fact.

The captured USGS `USGS-14246900` daily-mean discharge body for 2026-11-01 through 2026-11-07 selects 109000, 117000, 115000, 123000, 140000, 145000, 140000, all Provisional. The body unit is `ft^3/s`. The selected unit is `cubic_feet_per_second`. Rewriting the seal to Fahrenheit and value 1, including a recomputed derived hash and binding digest, is `hash_mismatch`. The fixture files were unchanged after the test.

## What unsigned files do not prove

An opaque body has no parser output. Changing its unit and quality row, then writing a new `derived_input_sha256` and `scientific_binding_sha256` that match the edited seal, selects that edited seal. The body bytes stay `fahrenheit-bytes`. The published manifest sets `local_hashes_are_remote_tamper_proof_storage` to false. That selection is a trusted local seal, not an independent reading of the body.

A USGS FeatureCollection is different. The same style of rewrite is rejected because the body does not carry the new value or unit. The copied week is that case. Its original seal is schema `environment-vintage-capture/1` and has no binding digest. The body hash is the check.

`select_inputs` returns a point-in-time decision. Replacing the body after that return leaves the in-memory decision selected. `publish_snapshot` reads the body again and publishes `unavailable` / `hash_mismatch` with no selected value. The usable artifact is the manifest.

## Fixture

`tests/independent_vintage_repair_acceptance/fixtures/usgs_14246900_20261101_20261107/`

The body and seal are byte copies of capture `d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb`. They are a test fixture derived from that earlier capture, not a new live retrieval. No field was removed. No scientific payload or capture time was altered. The seal contains no credential and no machine path.

| File | SHA-256 |
| --- | --- |
| `body.bin` | `6ec2b6604de12519c0d108864977ad2038fa95212d1cba05911b7512c498366b` |
| `seal.json` | `23c44e9e0b4425dae82f370da3952f0f0d11328b0d00141b48222dd14b2cbefd` |

The demonstration file is unchanged: `3bbb119446f5e8d706498dc8751c88393d9f49f435ce9760ae5f71ad5a51cb96`.

## Commands and local results

Dedicated environments, `pip install -r requirements-research.txt`. No database driver was installed. `/Users/sambezzant/chrome-ai/.venv` was not used. No database was started. The tests refuse socket connect with `network_refused_for_vintage_acceptance`.

```text
python -m pytest tests/independent_vintage_repair_acceptance -q --tb=line -ra
```

| Interpreter | Result |
| --- | --- |
| Python 3.14.7, `/tmp/chrome-ai-vintage-acceptance/venv314` | 18 passed in 1.19s |
| Python 3.11.15, `/tmp/chrome-ai-vintage-acceptance/venv311b` | 18 passed in 1.19s |
| Python 3.12.16, `/tmp/chrome-ai-vintage-acceptance/py312` | 18 passed in 1.15s |

Required contract command, Python 3.11:

```text
python -m pytest tests/independent_vintage_repair_acceptance -q -ra -m "not optional_real_archive"
```

Result: `17 passed, 1 deselected`. Exit code 0. None skipped.

Optional original-archive command on this machine, where the gitignored archive is present: `1 passed, 17 deselected`. A checkout without that archive skips `test_committed_fixture_matches_the_original_archive_bytes` with `dependency limitation: the original gitignored USGS week archive is not in this checkout`. That skip is not a pass and is not a new retrieval. The required 17 tests do not read that directory.

The original eight reproductions, still in the review module and no longer marked `xfail`, Python 3.14:

```text
python -m pytest tests/independent_environment_vintage_review/test_independent_environment_vintage_review.py -q -ra -k "contradictory_archive_before_response or ineligible_newer_revision or relabeled_unit or relabeled_sensor or observation_end_edit or quality_rewrite_with_a_new_derived_hash or body_changed_after_indexing or naive_and_future_agency"
```

Result: `8 passed, 34 deselected` in 0.40s. Exit code 0. There is no `pytest.mark.xfail` under `tests/`.

The review module, the repair module, and the snapshot module together: `74 passed` in 31.93s. Exit code 0. Zero skipped on this machine because the gitignored week, recovery, estuary, and pinned archives were present. A clean checkout skips these three tests:

- `test_readable_seal_body_matches_the_demonstration_rows`
- `test_demonstration_candidates_match_readable_sidecar_clocks`
- `test_real_discharge_week_selects_and_a_relabeled_copy_does_not`

Those skips are dependency limitations of the ignored archives. They are not passes. The committed fixture covers the week contract without them.

## CI

`.github/workflows/vintage-repair-acceptance.yml` installs `requirements-research.txt` and runs the required marker, then the optional marker, on Python 3.11 and 3.12. It uses `actions/checkout@v4` with `contents: read`. The required step has no archive skip. The optional step skips on a clean checkout. A green optional step whose log says skipped is not an executed comparison with the original archive.

The repository research workflow still runs the full suite with `requirements-cloud.txt` on pull requests. This acceptance run does not start a database.

## Measured checks on the acceptance commit

Head `d7ec032628d2dbb5d2a0021f5b458b66a6da6bc6`. Checkout succeeded. No database was started.

Pull-request run [43819147865](https://github.com/bezzantsam/chrome-ai/actions/runs/43819147865), Vintage repair acceptance:

| Job | Required step | Optional step |
| --- | --- | --- |
| vintage acceptance (3.11) | 17 passed, 1 deselected in 1.11s | 1 skipped, 17 deselected in 0.26s |
| vintage acceptance (3.12) | 17 passed, 1 deselected in 1.23s | 1 skipped, 17 deselected in 0.34s |

Both optional steps printed:

```text
SKIPPED [1] tests/independent_vintage_repair_acceptance/test_optional_original_archive.py:33: dependency limitation: the original gitignored USGS week archive is not in this checkout
```

That skip is the comparison with the original archive. It is not an executed reproduction and it is not a pass. The required step did not skip. The same split is on push run [43819130563](https://github.com/bezzantsam/chrome-ai/actions/runs/43819130563): required 17 passed and 1 deselected on both Python versions; optional 1 skipped with the same reason.

Pull-request run [43819148015](https://github.com/bezzantsam/chrome-ai/actions/runs/43819148015), Chrome AI research tests, runs `python -m pytest tests -q` and does not print skip reasons:

| Job | Result |
| --- | --- |
| tests (3.11) | 418 passed, 4 skipped in 14.28s |
| tests (3.12) | 418 passed, 4 skipped, 1787 warnings in 21.78s |

The four skip call sites in this checkout are the two review-module archive tests, `test_real_discharge_week_selects_and_a_relabeled_copy_does_not`, and the optional fixture comparison above. Each skips when a gitignored archive is absent. The draft remains a draft.
