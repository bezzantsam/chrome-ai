# Combined readiness and source-binding acceptance

Independent check of draft PR #45. This is not a scientific approval and it is not a security approval. Production modules were not edited.

## Pinned commit

Reviewed implementation: `bd36ee86daa6db1850781822818b7529b801d35d` on `agent/environment-input-readiness`.

Parent: `89ff3f80c9cf8bf665b82c7ce797c654c7f643b6`.

Message: "Require every requested series before a research input bundle is ready."

Blob `chrome_ai/environment_input_bundle.py`: `4538e7a3455d4ad8747fc1e5f5fa60ccc33fdf24`.

Blob `chrome_ai/environment_source_binding.py`: `64e69367424025e1f9960a362045983d05e1b473`. The source-binding file is unchanged from the parent. A depth-1 checkout compares these working-tree blobs. Ancestry is checked only when the commit object is present.

PR #42 remains `625731d2cbb02cfb323d6c48aa6c87b4aece3dd2`. Its report, its strict expected-failure marker, and the portable USGS discharge fixture were left on that branch. PR #44 remains `b094d5d0e78efa2f047f7ee4db40ee7d2b4d56b1`. Its report and fixtures were left on that branch.

## Discrepancy 1: readiness marker

Disposition: the repair holds. The new acceptance records it as an ordinary passing assertion.

`_bundle_readiness` returns `research_inputs_ready_for_inspection` only when the request contains at least one series and `counts["usable"]` equals `counts["series"]`. Every other count is `inputs_not_ready`.

`test_missing_required_series_is_not_a_ready_bundle` seals only the turbidity mean, requests the thirteen default series, and requires:

- usable 1, unavailable 12, series 13
- `success_declared` false
- readiness `inputs_not_ready`

That assertion passed on this commit with no expected-failure marker. The same tree still publishes a ready bundle when every requested series is usable. The approved discharge week 10 through 70 has mean 40 and readiness `research_inputs_ready_for_inspection`. Seven measured zeros publish 0 with the same ready label.

## Discrepancy 2: gzip body at the realtime text URL

Disposition: fixture error in the earlier pipeline acceptance. The implementation refusal matches the captured bytes and the documented contract.

The pipeline helper compressed synthetic stdmet with `gzip.compress` and supplied those bytes to the URL the bundle requests, `https://www.ndbc.noaa.gov/data/realtime2/46029.txt`.

Evidence:

- NDBC realtime access (https://www.ndbc.noaa.gov/faq/rt_data_access.shtml) names the standard meteorological file `station_id.txt`. The example retrieval is `https://www.ndbc.noaa.gov/data/realtime2/41002.txt`.
- The existing realtime parent `ndbc_46029_realtime2_2026.bin` is SHA-256 `2827ce1a403f88c4c44a9ef17ab2493aa6d91bcb87fa0d4652a753025d153358`. Its first bytes are `#YY  MM DD hh mm`. Its recorded URL is `https://www.ndbc.noaa.gov/data/realtime2/46029.txt`.
- Python `http.client` sends `Accept-Encoding: identity` and states that it does not support `x-gzip` or `x-deflate`. `urlopen` therefore stores the entity body. HTTP Content-Encoding is a transfer representation of that text resource. It is a different object from a `.txt.gz` archive file.
- NDBC's data index (https://www.ndbc.noaa.gov/faq/dataindex.shtml) says files for prior months and years are compressed with GNU gzip. The historical parent `ndbc_46029_historical_2016.txt.gz` is SHA-256 `5c8da2fc1423cdc363ce07bb1f77b154aa5f10b1c5a557c272b5c26d26389657`. Its header is `1f 8b 08 08`, the FNAME flag is set, and the original filename inside the member is `46029h2016.txt`. Its recorded URL ends in `46029h2016.txt.gz`.
- `gzip.compress` writes flag byte `0x00` and no filename. That member is still a gzip archive body. It is the wrong body for the realtime `.txt` URL.
- `docs/ENVIRONMENT_SOURCE_BINDING.md` requires `request_url_does_not_match_family` for a gzip body submitted at a realtime `.txt` URL.

The new pipeline fixture stores the plain stdmet text. The seven Pacific days 10 through 16 still have independent mean 13, and the bundle publishes 13 with quality `publication_unproven`. The negative test submits `gzip.compress` of that same text to the realtime `.txt` capture. The capture outcome is `request_url_does_not_match_family`, `sealed` is false, the series value is null, and readiness is `inputs_not_ready`.

## Discrepancy 3: gzip body at `realtime2/46029.txt.gz`

Disposition: fixture error in the earlier source-binding acceptance. The implementation behavior is the documented contract. It is not a defect against that contract.

The earlier positive sealed `gzip.compress` of the synthetic week at `https://www.ndbc.noaa.gov/data/realtime2/46029.txt.gz`. NDBC does not publish that filename. Realtime standard meteorological data is `46029.txt`. Historical and prior-month files are the GNU gzip archives, named `46029hYYYY.txt.gz` or `46029` plus a month code and year, then `.txt.gz`. The NDBC historical download page describes the `.txt.gz` link as the compressed file and the `.txt` link as a separate text view.

The binding contract says a gzip container requires a URL ending in `.txt.gz`, and that the file does not prove whether the URL was the realtime or historical product. The filename rule accepts `46029h2026.txt.gz`. The corrected positive uses `https://www.ndbc.noaa.gov/data/historical/stdmet/46029h2026.txt.gz` with a gzip member of the same week text. The projection matches the independent text oracle: WTMP 16 degrees_C, wind 0 m/s, and wave height 1.2 meters. The honest gzip seal satisfies the payload check against those gzip bytes.

Two invalid combinations remain required refusals, both `request_url_does_not_match_family`:

- plain stdmet text addressed to the historical `.txt.gz` URL
- a gzip member addressed to `https://www.ndbc.noaa.gov/data/realtime2/46029.txt`

The portable historical subset fixture remains a recompressed member (flag byte `0x00`). Its hash is not the parent archive hash. That limitation was already recorded on the subset fixture. This acceptance did not replace it and did not download a new capture.

## Positive controls

A refusal of every input is not acceptance. On this commit the required suites publish:

- approved USGS discharge mean 40, ready for inspection
- measured zeros, value 0, ready for inspection
- NDBC realtime text week, offshore water temperature 13 degrees_C, `publication_unproven`
- NDBC gzip archive at the historical `.txt.gz` URL, same row tokens as the text oracle, week means 16 degrees_C, 0 m/s, and 1.2 meters
- CO-OPS week mean 8 degrees_celsius, `publication_unproven`
- manifest field `local_hashes_are_remote_tamper_proof_storage` false, and `capture.network_used` false

Recomputed sidecar hashes still leave an edited `degrees_F` seal at `unit_not_supported_by_body`. Proof flags set true remain `local_hash_does_not_prove_remote_or_historical_availability`.

## Local results

Required tests are offline. The socket `connect` path is refused. Python 3.14.7, 3.11.15, and 3.12.16 each reported the same counts.

| Suite | Passed | Failed | Skipped | Xfailed | Deselected |
| --- | ---: | ---: | ---: | ---: | ---: |
| `tests/independent_environment_input_acceptance` excluding `optional_real_archive` | 22 | 0 | 0 | 0 | 2 |
| `tests/independent_environment_source_binding_acceptance` | 28 | 0 | 0 | 0 | 0 |

The optional archive comparison found both parent trees on this machine, so it passed rather than skipped:

| Suite | Passed | Failed | Skipped | Xfailed | Deselected |
| --- | ---: | ---: | ---: | ---: | ---: |
| `optional_real_archive` | 2 | 0 | 0 | 0 | 22 |

One optional test compares the committed USGS week fixture with the gitignored original capture. The other reads the gitignored NDBC realtime and 2016 historical parents and checks the bytes described above. A skip of either test is a missing local file. It is not a pass.

## GitHub Actions

Acceptance workflow on `87489ca3d21f56c0c2788f5909031b8dda6e208d`, Python 3.11 and 3.12, both pull_request run `43869614539` and push run `43869607304`:

| Step | Result |
| --- | --- |
| Required environmental input acceptance | 22 passed, 0 failed, 0 skipped, 0 xfailed, 2 deselected |
| Required source-binding acceptance | 28 passed, 0 failed, 0 skipped, 0 xfailed |
| Optional original-archive comparison | 2 skipped, 0 failed, 22 deselected |

The two skips are the gitignored USGS week archive and the gitignored NDBC parent captures. Each skip reason is `dependency limitation`. A skip is not a pass.

Research workflow pull_request run `43869614809`, Python 3.11 and 3.12: 493 passed, 0 failed, 6 skipped, 0 xfailed. The six skips are archive-dependent files absent from the checkout:

- `test_optional_original_archive`: gitignored USGS week archive
- `test_optional_ndbc_parent_bytes`: gitignored NDBC realtime and 2016 historical parents
- `test_readable_seal_body_matches_the_demonstration_rows`: gitignored USGS week body
- `test_demonstration_candidates_match_readable_sidecar_clocks`: gitignored recovery captures
- `test_real_discharge_week_selects_and_a_relabeled_copy_does_not`: gitignored USGS week capture
- `test_real_demonstration_replays_without_changing_protected_bytes`: gitignored seal and protected research files

Those skips are not passes. Python 3.12 also reported 1787 warnings.
