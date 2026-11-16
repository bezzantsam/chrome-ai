# NOAA source binding

The environmental-input pipeline can seal NDBC stdmet and CO-OPS datagetter bodies. Scientific values, observation times, units, and quality flags come from those bytes. Editable seal fields do not replace the parse.

This contract is `environment-source-binding/1`. It is stored on new NDBC and CO-OPS seals as `source_binding`. The vintage seal contract stays `environment-vintage-capture-binding/2`. USGS seals omit `source_binding`, so their digests stay on the existing projection. Older seals are not rewritten and are not given a fabricated archive time.

A local body hash shows that the sealed bytes still match the derived rows. `local_body_hash_proves_remote_authenticity` and `local_body_hash_proves_historical_availability` stay false. `historical_archive_time_observed` stays false. Setting any of those flags true is rejected with `local_hash_does_not_prove_remote_or_historical_availability`.

## Supported formats

- `ndbc_stdmet_text`: NDBC standard meteorological text whose header starts with `#YY`.
- `ndbc_stdmet_gzip`: the same text in a gzip container. The request URL has to end in `.txt.gz`.
- `coops_datagetter_json`: a CO-OPS datagetter JSON document with `metadata` and `data`, or the documented no-data error object.

Forecast columns are NDBC `WTMP`, `WSPD`, and `WVHT`, plus CO-OPS hourly water temperature for station `9439040` in metric units, GMT, and interval `h`. The three NDBC series stay separate from estuary water temperature. Direct observations stay separate from the seven-day mean of daily means.

## What the body establishes

NDBC rows establish the sensor column, the header unit token when the unit row is present, the raw numeric token, and the UTC timestamp the parser assigns. The station id is not in the file. It is the station token in the request URL (`46029` or `46243` under `https://www.ndbc.noaa.gov/data/`). A text body addressed to a `.txt.gz` URL, or a gzip body addressed to a plain `.txt` URL, is `request_url_does_not_match_family`. The file does not prove whether that URL was the realtime or historical product, and it does not prove that the body is the complete response for the URL.

NDBC timestamps have no offset. The existing parser treats them as UTC. There is no quality-flag field. Missingness is the per-field sentinel token. `0.0` wind is a valid measurement. `999.0` dew point is a sentinel. Dew point is parsed for that check and is not a forecast series.

CO-OPS JSON establishes station `9439040`, the station name, each timestamp, the raw `v` token, and the raw `f` flags. Sensor `E1` and its generation are parser constants, not payload fields. Metric degrees Celsius and GMT are request URL fields, not payload fields. A seal that marks either of those as proved by the body is `source_binding_does_not_match_body`. English units, a non-hourly interval, another product, another time zone, or another station are rejected. An empty `v` with flags `1,1,1` is `qc_excluded`, not a zero. The API no-data object is `api_reported_no_data` and is not a usable input.

## Binding record

Each recognized seal records:

- `raw_body_sha256` of the captured bytes
- parser id (`environment-recovery/1` for NDBC, `environment-source-binding/1` for CO-OPS)
- request-provenance flags for station, sensor, units, timezone, product, and quality flags
- `derived_output_sha256`, the digest of the body projection

The derived digest is computed from the body. Recomputing `derived_input_sha256`, `scientific_binding_sha256`, and `source_binding.derived_output_sha256` after an edit does not make the seal valid. The selector reason is the specific disagreement, and `hash_mismatch` is also recorded.

An unedited seal whose sidecar hashes are recomputed stays selectable. Rejecting every input is not the success condition.

## Pipeline

`python -m chrome_ai.environment_input_bundle capture` can seal a CO-OPS datagetter response when capture is invoked. The corrected estuary table is still not a vintage seal. When no sealed CO-OPS capture is present, the series stays `corrected_daily_table_has_no_capture_seal`. A sealed CO-OPS body that misses the cutoff keeps the selector reason, including `response_completed_after_cutoff`.

Opaque NDBC or CO-OPS bytes can still be selected by the vintage digest path. The input bundle then returns `opaque_body_is_not_a_verified_source` and does not treat that selection as a forecast value. USGS FeatureCollection handling is unchanged.

The seven-day value is the unweighted mean of seven complete Pacific-local daily means. NDBC daily means use `pacific_day_mean`. CO-OPS daily means use `pacific_complete_hourly_mean`. Both usable series keep `quality_flag=publication_unproven` and `eligible_as_approved_observations=false`.

## Checked fixtures

The portable fixtures are `tests/fixtures/environment_source_binding/`. They are byte subsets of existing captures, except the no-data file, which is the complete parent response. The historical gzip container was recompressed, so its hash is not the parent archive hash. Sidecar paths and retrieval clocks were not copied. No new network capture was made.

```bash
python -m chrome_ai.environment_source_binding
python -m pytest tests/test_environment_source_binding.py -q
```

The fixture command prints each file hash and does not contact a network. The tests inject the reader.

For these fixtures the pipeline accepts:

- NDBC realtime `46029` text, retrieval `2026-11-15T17:46:48.586463+00:00`, target `2026-11-22`, cutoff `2026-11-16T07:00:00+00:00`. Seven complete days. The offshore water-temperature value is the mean of those daily means, `12.623494840076452`.
- NDBC historical `46029` gzip for Pacific `2016-08-08` through `2016-08-14`, with an injected clock `2016-08-15T15:00:00+00:00` and `synthetic=true`. The value is `15.439208074534163`. The same bytes sealed at the real `2026-11-15` retrieval are `response_completed_after_cutoff` for target `2016-08-22`.
- CO-OPS `9439040` for the same August window and the same injected clock. The estuary value is `20.107142857142858`, generation `E1-DCP1-replacement-2014-05-15`. It is not equal to either NDBC water-temperature mean. The real `2026-11-15T19:10:39.336646+00:00` retrieval is also after that August cutoff.

The injected August clock does not mean the bytes were in the archive on `2016-08-15`.

## Mutations

An honest seal is `selected`. After the edit below, the sidecar hashes were recomputed and the selector still rejected the capture. `hash_mismatch` was also present. The value edit is not a usable bundle input.

| Edit | Reason |
| --- | --- |
| Numeric token `123.4` | `value_not_supported_by_body` |
| Unit `degrees_F` | `unit_not_supported_by_body` |
| NDBC column `WSPD` or CO-OPS sensor `E2` while the parameter code stays | `sensor_not_supported_by_body` |
| Shifted observation time | `observation_not_supported_by_body` |
| NDBC record marked rejected, or CO-OPS flag `1,0,0` | `quality_flag_not_supported_by_body` |
| Proof flag set true | `local_hash_does_not_prove_remote_or_historical_availability` |

The same reasons are produced for `ndbc_stdmet_text`, `ndbc_stdmet_gzip`, and `coops_datagetter_json`.

## Unsupported bodies

These return an explicit reason and no forecast value:

- opaque non-stdmet bytes, including a selected plumbing fixture
- stdmet text the parser cannot read
- a header unit token that disagrees with the claimed column
- a gzip body submitted at a realtime `.txt` URL
- CO-OPS no-data, a foreign station, a mismatched station name
- non-metric units, a non-hourly interval, a non-GMT time zone, or another product
- a sensor outside `WTMP`, `WSPD`, and `WVHT`

USGS opaque plumbing such as `discharge-only` remains a digest-bound vintage fixture. It is not a verified NOAA source and it is still not a forecast window.

## Provenance that this binding does not prove

- The local hash does not prove a remote service sent the bytes.
- The local hash does not prove the bytes were archived at an earlier cutoff.
- NDBC station, realtime-versus-historical product, and UTC are request or parser conventions. The payload does not contain them.
- CO-OPS sensor `E1`, generation, metric units, GMT, and the product name are request or parser conventions. The JSON does not contain them.
- A fixture URL may be the parent request. The week extract is not claimed to be the full parent response. The no-data fixture is the full parent response.
- The August positive controls use an injected 2016 clock so the window can be tested. Their real retrievals are in November 2026.
- The corrected estuary table remains research evidence. It is not resealed here.
- Frozen Ridge, the baseline feature table, issuance files, and existing historical seals are unchanged.
