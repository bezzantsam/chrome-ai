"""NOAA stdmet and CO-OPS bodies have to support the sealed forecast input.

Opaque bytes can still exercise vintage plumbing. They are not a verified
real-source input. A local hash does not prove remote authenticity or that
the bytes were in the archive at an earlier cutoff.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import shutil

import pandas as pd
import pytest

from chrome_ai.environment_feature_table import ndbc_daily_from_tidy, observation_window
from chrome_ai.environment_input_bundle import (
    _seal_fetched_ndbc,
    run_input_bundle,
)
from chrome_ai.environment_recovery import FetchResult, parse_ndbc_payload, sha256_bytes
from chrome_ai.environment_source_binding import (
    COOPS_PARSER_VERSION,
    SOURCE_BINDING_SCHEMA,
    project_supported_body,
    recognize_format,
    stdmet_column_rows,
)
from chrome_ai.environment_vintage_snapshot import (
    BINDING_CONTRACT,
    DEFAULT_REQUESTS,
    _UtcClock,
    _binding_digest,
    canonical,
    dumps,
    index_staging,
    parse_cutoff,
    seal_version,
    select_inputs,
)
from chrome_ai.estuary_temperature import (
    REPLACEMENT_GENERATION,
    daily_from_samples,
    data_url,
    samples_from_payload,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "environment_source_binding"
PROVENANCE = json.loads((FIXTURES / "provenance.json").read_text())
REALTIME_URL = PROVENANCE["parents"]["ndbc_46029_realtime2_2026"]["url"]
HISTORICAL_URL = PROVENANCE["parents"]["ndbc_46029_historical_2016"]["url"]
COOPS_PARENT_URL = PROVENANCE["parents"]["coops_9439040_2016_h2"]["url"]
COOPS_NODATA_URL = PROVENANCE["parents"]["coops_9439040_2026_h1_no_data"]["url"]
REALTIME_WHEN = "2026-11-15T17:46:48.586463+00:00"
REALTIME_CUTOFF = "2026-11-16T07:00:00+00:00"
REALTIME_TARGET = date(2026, 11, 22)
AUGUST_WHEN = "2016-08-15T15:00:00+00:00"
AUGUST_CUTOFF = "2016-08-15T16:00:00+00:00"
AUGUST_TARGET = date(2016, 8, 22)
LATE_WHEN = "2026-11-15T19:10:39.336646+00:00"
WTMP = next(
    item for item in DEFAULT_REQUESTS
    if item.family == "ndbc" and item.station == "46029" and item.parameter_code == "WTMP"
)
ESTUARY = next(item for item in DEFAULT_REQUESTS if item.family == "coops")
MUTATIONS = {
    "value": "value_not_supported_by_body",
    "unit": "unit_not_supported_by_body",
    "sensor": "sensor_not_supported_by_body",
    "date": "observation_not_supported_by_body",
    "quality": "quality_flag_not_supported_by_body",
}


def _body(name: str) -> bytes:
    body = (FIXTURES / name).read_bytes()
    assert sha256_bytes(body) == PROVENANCE["fixtures"][name]["sha256"]
    assert recognize_format(body) == PROVENANCE["fixtures"][name]["format"]
    return body


def _clock(stamp: str) -> _UtcClock:
    return _UtcClock(now=lambda: parse_cutoff(stamp))


def _run(staging: Path, output: Path, request, *, cutoff: str, target: date, **kwargs):
    return run_input_bundle(
        cutoff=parse_cutoff(cutoff),
        target=target,
        output_dir=output,
        staging=staging,
        requests=(request,),
        label="source-binding",
        synthetic=True,
        **kwargs,
    )


def _capture_realtime(staging: Path, output: Path):
    body = _body("ndbc_46029_realtime2_2026-11-08_2026-11-14.txt")

    def read_once(url: str) -> FetchResult:
        assert url == REALTIME_URL
        return FetchResult(url=url, http_status=200, body=body, retrieved_utc=REALTIME_WHEN, attempts=1)

    return _run(
        staging, output, WTMP, cutoff=REALTIME_CUTOFF, target=REALTIME_TARGET,
        capture=True, clock=_clock(REALTIME_WHEN), read_once=read_once, pause=lambda _seconds: None, min_interval=0,
    )


def _seal_historical(staging: Path, when: str) -> None:
    result = FetchResult(
        url=HISTORICAL_URL,
        http_status=200,
        body=_body("ndbc_46029_historical_2016-08-08_2016-08-14.txt.gz"),
        retrieved_utc=when,
        attempts=1,
    )
    _seal_fetched_ndbc(staging, [WTMP], result, _clock(when), synthetic=True, year=2016)


def _capture_coops(staging: Path, output: Path, when: str, cutoff: str):
    body = _body("coops_9439040_2016-08-08_2016-08-14.json")

    def read_once(url: str) -> FetchResult:
        assert "units=metric" in url and "interval=h" in url and "time_zone=gmt" in url
        assert "station=9439040" in url and "product=water_temperature" in url
        return FetchResult(url=url, http_status=200, body=body, retrieved_utc=when, attempts=1)

    return _run(
        staging, output, ESTUARY, cutoff=cutoff, target=AUGUST_TARGET,
        capture=True, clock=_clock(when), read_once=read_once, pause=lambda _seconds: None, min_interval=0,
    )


def _decision(staging: Path, request, cutoff: str) -> dict:
    return select_inputs(index_staging(staging), (request,), parse_cutoff(cutoff))[0]


def _copy_seal(source: Path, dest: Path) -> tuple[Path, dict]:
    shutil.copytree(source, dest)
    directory = next(
        item for item in (dest / "captures").iterdir()
        if item.is_dir() and not item.name.startswith(".")
    )
    seal = json.loads((directory / "seal.json").read_text())
    return directory, seal


def _store(directory: Path, seal: dict) -> None:
    seal["derived_input_sha256"] = sha256_bytes(canonical(seal["quality_state"]))
    digest = _binding_digest(seal)
    seal["source_binding"]["derived_output_sha256"] = digest
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    (directory / "seal.json").write_bytes(dumps(seal))


def _mutate(seal: dict, kind: str) -> None:
    rows = seal["quality_state"]["rows"]
    if kind == "value":
        rows[0]["value"] = "123.4"
    elif kind == "unit":
        seal["unit_name"] = "degrees_F"
        for row in rows:
            row["unit_name"] = "degrees_F"
    elif kind == "sensor":
        if seal["family"] == "ndbc":
            seal["sensors"] = ["WSPD"]
            for row in rows:
                row["time_series_id"] = "WSPD"
        else:
            seal["sensors"] = ["E2"]
    elif kind == "date":
        rows[0]["date"] = "2014-01-01T00:00:00+00:00"
        seal["observation_start"] = rows[0]["date"]
        seal["measured_dates"] = [row["date"] for row in rows if row["record_status"] == "valid"]
    elif kind == "quality":
        if seal["family"] == "coops":
            rows[0]["qualifier"] = "1,0,0"
        else:
            rows[0]["record_status"] = "rejected"
            rows[0]["exclusion_reason"] = "edited_flag"
            seal["measured_dates"] = [row["date"] for row in rows if row["record_status"] == "valid"]
    else:
        raise AssertionError(kind)


def _assert_usable(series: dict, *, expected: float) -> None:
    assert series["usable_for_forecast_input"] is True
    assert series["value"] == expected
    assert series["value"] not in {None, 0, 0.0}
    assert series["complete_day_count"] == 7
    assert series["quality_flag"] == "publication_unproven"
    assert series["eligible_as_approved_observations"] is False
    assert series["historical_archive_time_observed"] is False
    assert series["local_body_hash_proves_remote_authenticity"] is False
    assert series["local_body_hash_proves_historical_availability"] is False
    assert series["observations_are_not_the_window_value"] is True
    assert series["value_kind"] == "complete_7d_mean_of_daily_means"
    assert series["statistic_id"] == "hourly"
    assert "estuary_dependency" not in series


def _ndbc_daily_mean(body: bytes, target: date) -> float:
    start, _end = observation_window(target)
    frame, _audit = parse_ndbc_payload(body, station="46029", year=start.year)
    tidy = []
    for record in frame.to_dict(orient="records"):
        stamp = record["timestamp_utc"]
        if isinstance(stamp, datetime):
            text = stamp.astimezone(timezone.utc).isoformat()
        else:
            text = str(stamp)
        tidy.append({
            "sensor": "WTMP",
            "station": "46029",
            "timestamp_utc": text,
            "value": record.get("WTMP"),
        })
    daily = ndbc_daily_from_tidy(pd.DataFrame(tidy))
    values = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        matches = [
            row for row in daily.to_dict(orient="records")
            if row["observation_date"] == day and row["reason_code"] == "observed"
        ]
        assert len(matches) == 1
        values.append(float(matches[0]["value"]))
    return float(sum(values) / 7)


def _coops_daily_mean(body: bytes, target: date) -> float:
    samples = samples_from_payload(json.loads(body), requested_units="metric", provenance={})
    daily = daily_from_samples(samples)
    start, _end = observation_window(target)
    indexed = {str(row["observation_date"])[:10]: row for row in daily.to_dict(orient="records")}
    values = []
    generations = set()
    for offset in range(7):
        row = indexed[(start + timedelta(days=offset)).isoformat()]
        assert row["reason_code"] == "observed"
        generations.add(row["sensor_generation"])
        values.append(float(row["value"]))
    assert generations == {REPLACEMENT_GENERATION}
    return float(sum(values) / 7)


def test_fixture_bytes_match_provenance_and_supported_formats():
    assert PROVENANCE["new_network_capture"] is False
    assert PROVENANCE["local_hash_proves_remote_authenticity"] is False
    assert PROVENANCE["local_hash_proves_historical_availability"] is False
    seen = {recognize_format(_body(name)) for name in PROVENANCE["fixtures"]}
    assert seen == {"ndbc_stdmet_text", "ndbc_stdmet_gzip", "coops_datagetter_json"}
    assert recognize_format(b"sensor-e2") is None
    assert recognize_format(b"discharge-only") is None
    assert recognize_format(b"\x1f\x8bnot-a-stdmet-gzip") is None
    feature = json.dumps({"type": "FeatureCollection", "features": []}).encode()
    assert recognize_format(feature) is None
    no_data = _body("coops_9439040_2026-01-01_2026-06-30_no_data.json")
    assert sha256_bytes(no_data) == PROVENANCE["parents"]["coops_9439040_2026_h1_no_data"]["sha256"]


def test_positive_controls_remain_usable_and_keep_source_meaning(tmp_path):
    realtime_body = _body("ndbc_46029_realtime2_2026-11-08_2026-11-14.txt")
    historical_body = _body("ndbc_46029_historical_2016-08-08_2016-08-14.txt.gz")
    coops_body = _body("coops_9439040_2016-08-08_2016-08-14.json")
    realtime = _capture_realtime(tmp_path / "rt-stage", tmp_path / "rt-out")
    rt = realtime["manifest"]["series"][0]
    _assert_usable(rt, expected=_ndbc_daily_mean(realtime_body, REALTIME_TARGET))
    assert rt["window_statistic_id"] == "pacific_day_mean"
    assert rt["parameter_name"] == "offshore_water_temperature"
    assert realtime["manifest"]["capture"]["network_used"] is False
    assert realtime["manifest"]["series"][0]["parser_version"] == "environment-recovery/1"
    seal = json.loads(next((tmp_path / "rt-stage" / "captures").glob("*/seal.json")).read_text())
    binding = seal["source_binding"]
    assert binding["schema"] == SOURCE_BINDING_SCHEMA
    assert binding["raw_body_sha256"] == sha256_bytes(realtime_body)
    assert binding["derived_output_sha256"] == seal["scientific_binding_sha256"] == _binding_digest(seal)
    assert binding["station_established_by_body"] is False
    assert binding["station_source"] == "request_url"
    assert binding["sensor_established_by_body"] is True
    assert binding["timezone_established_by_body"] is False
    assert binding["quality_flags_established_by_body"] is False
    assert binding["historical_archive_time_observed"] is False
    assert seal["seal_contract"] == BINDING_CONTRACT
    assert seal["synthetic"] is True

    historical_stage = tmp_path / "hist-stage"
    _seal_historical(historical_stage, AUGUST_WHEN)
    historical = _run(
        historical_stage, tmp_path / "hist-out", WTMP, cutoff=AUGUST_CUTOFF, target=AUGUST_TARGET,
    )
    offshore = historical["manifest"]["series"][0]
    _assert_usable(offshore, expected=_ndbc_daily_mean(historical_body, AUGUST_TARGET))
    assert offshore["value"] != rt["value"]

    coops = _capture_coops(tmp_path / "coops-stage", tmp_path / "coops-out", AUGUST_WHEN, AUGUST_CUTOFF)
    estuary = coops["manifest"]["series"][0]
    _assert_usable(estuary, expected=_coops_daily_mean(coops_body, AUGUST_TARGET))
    assert estuary["window_statistic_id"] == "pacific_complete_hourly_mean"
    assert estuary["parameter_name"] == "estuary_water_temperature"
    assert estuary["sensor_generation"] == REPLACEMENT_GENERATION
    assert estuary["parser_version"] == COOPS_PARSER_VERSION
    assert estuary["value"] != offshore["value"]
    assert estuary["value"] != rt["value"]
    coops_seal = json.loads(next((tmp_path / "coops-stage" / "captures").glob("*/seal.json")).read_text())
    assert coops_seal["source_binding"]["station_established_by_body"] is True
    assert coops_seal["source_binding"]["sensor_established_by_body"] is False
    assert coops_seal["source_binding"]["units_established_by_body"] is False
    assert coops_seal["source_binding"]["product_established_by_body"] is False
    assert coops_seal["source_binding"]["quality_flags_established_by_body"] is True
    assert coops_seal["sensors"] == ["E1"]
    parent, failure = project_supported_body(coops_body, {**coops_seal, "source_url": COOPS_PARENT_URL})
    assert failure is None and parent is not None
    assert "begin_date=20160701" in COOPS_PARENT_URL
    assert parent["observation_start"].startswith("2016-08-08")
    assert sha256_bytes(coops_body) != PROVENANCE["parents"]["coops_9439040_2016_h2"]["sha256"]


def test_real_2026_retrieval_does_not_make_the_august_window_available(tmp_path):
    _seal_historical(tmp_path / "ndbc", LATE_WHEN)
    offshore = _run(
        tmp_path / "ndbc", tmp_path / "ndbc-out", WTMP, cutoff=AUGUST_CUTOFF, target=AUGUST_TARGET,
    )["manifest"]["series"][0]
    assert offshore["usable_for_forecast_input"] is False
    assert offshore["value"] is None
    assert offshore["selector_reason"] == "response_completed_after_cutoff"
    assert offshore["unavailable_reason"] == "response_completed_after_cutoff"
    assert "historical_archive_time_observed" not in offshore

    coops = _capture_coops(tmp_path / "coops", tmp_path / "coops-out", LATE_WHEN, AUGUST_CUTOFF)
    estuary = coops["manifest"]["series"][0]
    assert coops["manifest"]["capture"]["outcomes"][0]["sealed"] is True
    assert estuary["usable_for_forecast_input"] is False
    assert estuary["value"] is None
    assert estuary["selector_reason"] == "response_completed_after_cutoff"
    assert estuary["unavailable_reason"] == "response_completed_after_cutoff"
    assert estuary["unavailable_class"] == "unavailable_at_cutoff"
    assert "estuary_dependency" not in estuary


@pytest.mark.parametrize("fmt", ["ndbc_stdmet_text", "ndbc_stdmet_gzip", "coops_datagetter_json"])
@pytest.mark.parametrize("kind", list(MUTATIONS))
def test_recomputed_sidecar_does_not_validate_an_edited_projection(tmp_path, fmt, kind):
    if fmt == "ndbc_stdmet_text":
        _capture_realtime(tmp_path / "before", tmp_path / "before-out")
        request, cutoff = WTMP, REALTIME_CUTOFF
    elif fmt == "ndbc_stdmet_gzip":
        _seal_historical(tmp_path / "before", AUGUST_WHEN)
        request, cutoff = WTMP, AUGUST_CUTOFF
    else:
        _capture_coops(tmp_path / "before", tmp_path / "before-out", AUGUST_WHEN, AUGUST_CUTOFF)
        request, cutoff = ESTUARY, AUGUST_CUTOFF
    before = _decision(tmp_path / "before", request, cutoff)
    assert before["status"] == "selected"
    assert before["reason"] == "selected"
    directory, seal = _copy_seal(tmp_path / "before", tmp_path / "after")
    original_digest = seal["source_binding"]["derived_output_sha256"]
    _mutate(seal, kind)
    _store(directory, seal)
    assert seal["source_binding"]["derived_output_sha256"] != original_digest
    after = _decision(tmp_path / "after", request, cutoff)
    assert after["status"] != "selected"
    assert after["reason"] == MUTATIONS[kind]
    assert "hash_mismatch" in after["reasons"]
    if kind == "value":
        rejected = _run(tmp_path / "after", tmp_path / "after-out", request, cutoff=cutoff, target=(
            REALTIME_TARGET if fmt == "ndbc_stdmet_text" else AUGUST_TARGET
        ))
        series = rejected["manifest"]["series"][0]
        assert series["usable_for_forecast_input"] is False
        assert series["value"] is None
        assert series["unavailable_reason"] == "value_not_supported_by_body"


def test_honest_recompute_stays_usable(tmp_path):
    _capture_realtime(tmp_path / "before", tmp_path / "before-out")
    directory, seal = _copy_seal(tmp_path / "before", tmp_path / "after")
    _store(directory, seal)
    decision = _decision(tmp_path / "after", WTMP, REALTIME_CUTOFF)
    assert decision["status"] == "selected"
    rerun = _run(tmp_path / "after", tmp_path / "after-out", WTMP, cutoff=REALTIME_CUTOFF, target=REALTIME_TARGET)
    expected = _ndbc_daily_mean(_body("ndbc_46029_realtime2_2026-11-08_2026-11-14.txt"), REALTIME_TARGET)
    _assert_usable(rerun["manifest"]["series"][0], expected=expected)


def test_proof_flags_and_request_provenance_are_not_body_facts(tmp_path):
    _capture_realtime(tmp_path / "ndbc", tmp_path / "ndbc-out")
    directory, seal = _copy_seal(tmp_path / "ndbc", tmp_path / "proof")
    seal["source_binding"]["local_body_hash_proves_remote_authenticity"] = True
    _store(directory, seal)
    # The scientific digest does not include the proof flag, so this rewrite
    # restores the original derived hash after the flag edit.
    proof = _decision(tmp_path / "proof", WTMP, REALTIME_CUTOFF)
    assert proof["reason"] == "local_hash_does_not_prove_remote_or_historical_availability"
    assert "hash_mismatch" in proof["reasons"]

    directory, seal = _copy_seal(tmp_path / "ndbc", tmp_path / "station-flag")
    seal["source_binding"]["station_established_by_body"] = True
    _store(directory, seal)
    flagged = _decision(tmp_path / "station-flag", WTMP, REALTIME_CUTOFF)
    assert flagged["reason"] == "source_binding_does_not_match_body"

    directory, seal = _copy_seal(tmp_path / "ndbc", tmp_path / "url")
    seal["source_url"] = REALTIME_URL.replace("46029.txt", "46243.txt")
    _store(directory, seal)
    relabeled = _decision(tmp_path / "url", WTMP, REALTIME_CUTOFF)
    assert relabeled["reason"] == "station_request_disagrees_with_url"
    assert seal["station"] == "46029"

    _capture_coops(tmp_path / "coops", tmp_path / "coops-out", AUGUST_WHEN, AUGUST_CUTOFF)
    directory, seal = _copy_seal(tmp_path / "coops", tmp_path / "sensor-flag")
    seal["source_binding"]["sensor_established_by_body"] = True
    _store(directory, seal)
    sensor = _decision(tmp_path / "sensor-flag", ESTUARY, AUGUST_CUTOFF)
    assert sensor["reason"] == "source_binding_does_not_match_body"


def test_zero_is_not_a_sentinel_and_rejected_rows_stay_unusable():
    zero = _body("ndbc_46029_2016-02-01_1550_zero_wspd.txt")
    wind, failure = stdmet_column_rows(zero, station="46029", column="WSPD")
    assert failure is None
    assert wind[0]["value"] == "0.0"
    assert wind[0]["record_status"] == "valid"
    dew, failure = stdmet_column_rows(zero, station="46029", column="DEWP")
    assert failure is None
    assert dew[0]["value"] == "999.0"
    assert dew[0]["record_status"] == "missing"
    assert dew[0]["exclusion_reason"] == "sentinel_not_a_measurement"
    projected, failure = project_supported_body(zero, {
        "family": "ndbc", "parameter_code": "DEWP", "source_url": HISTORICAL_URL, "station": "46029",
    })
    assert projected is None
    assert failure == "sensor_not_in_forecast_contract"

    qc = _body("coops_9439040_2016-07-28_qc_excluded.json")
    projected, failure = project_supported_body(qc, {
        "family": "coops", "source_url": COOPS_PARENT_URL, "station": "9439040",
    })
    assert failure is None and projected is not None
    assert projected["quality_state"]["rows"][0]["record_status"] == "rejected"
    assert projected["quality_state"]["rows"][0]["exclusion_reason"] == "qc_excluded"
    assert projected["quality_state"]["rows"][0]["value"] == ""
    assert projected["measured_dates"] == []

    # Synthetic on purpose: no captured CO-OPS row in these fixtures has a numeric zero.
    synthetic_zero = json.dumps({
        "data": [{"f": "0,0,0", "t": "2016-08-08 12:00", "v": "0.0"}],
        "metadata": {"id": "9439040", "lat": "46.2073", "lon": "-123.7683", "name": "Astoria"},
    }).encode()
    projected, failure = project_supported_body(synthetic_zero, {
        "family": "coops", "source_url": COOPS_PARENT_URL, "station": "9439040",
    })
    assert failure is None and projected is not None
    assert projected["quality_state"]["rows"][0]["value"] == "0.0"
    assert projected["quality_state"]["rows"][0]["record_status"] == "valid"


def test_unsupported_real_source_bodies_return_explicit_reasons():
    text = _body("ndbc_46029_2016-02-01_1550_zero_wspd.txt")
    changed = text.replace(b"degC  degC  degC", b"degC  degF  degC", 1)
    assert changed != text
    projected, failure = project_supported_body(changed, {
        "family": "ndbc", "parameter_code": "WTMP", "source_url": REALTIME_URL, "station": "46029",
    })
    assert projected is None and failure == "ndbc_header_unit_mismatch"
    gzip_body = _body("ndbc_46029_historical_2016-08-08_2016-08-14.txt.gz")
    projected, failure = project_supported_body(gzip_body, {
        "family": "ndbc", "parameter_code": "WTMP", "source_url": REALTIME_URL, "station": "46029",
    })
    assert projected is None and failure == "request_url_does_not_match_family"
    projected, failure = project_supported_body(b"#not a stdmet file\n", {
        "family": "ndbc", "parameter_code": "WTMP", "source_url": REALTIME_URL, "station": "46029",
    })
    assert projected is None and failure == "source_body_unparseable"

    no_data = _body("coops_9439040_2026-01-01_2026-06-30_no_data.json")
    projected, failure = project_supported_body(no_data, {
        "family": "coops", "source_url": COOPS_NODATA_URL, "station": "9439040",
    })
    assert projected is None and failure == "api_reported_no_data"
    foreign = json.loads(_body("coops_9439040_2016-07-28_qc_excluded.json"))
    foreign["metadata"]["id"] = "9440910"
    projected, failure = project_supported_body(json.dumps(foreign).encode(), {
        "family": "coops", "source_url": COOPS_PARENT_URL, "station": "9439040",
    })
    assert projected is None and failure == "refusing_to_splice_another_station"
    renamed = json.loads(_body("coops_9439040_2016-07-28_qc_excluded.json"))
    renamed["metadata"]["name"] = "Other"
    projected, failure = project_supported_body(json.dumps(renamed).encode(), {
        "family": "coops", "source_url": COOPS_PARENT_URL, "station": "9439040",
    })
    assert projected is None and failure == "station_name_does_not_match_9439040"

    week = _body("coops_9439040_2016-08-08_2016-08-14.json")
    base = data_url(date(2016, 8, 8), date(2016, 8, 14))
    replacements = {
        "product": ("air_temperature", "unsupported_product"),
        "interval": ("6", "unsupported_interval"),
        "units": ("english", "unit_not_supported_by_body"),
        "time_zone": ("lst", "request_url_does_not_match_family"),
        "station": ("9440910", "station_request_disagrees_with_url"),
    }
    for field, (value, reason) in replacements.items():
        current = base.split(f"{field}=")[1].split("&")[0]
        url = base.replace(f"{field}={current}", f"{field}={value}", 1)
        projected, failure = project_supported_body(week, {
            "family": "coops", "source_url": url, "station": "9439040",
        })
        assert failure == reason, field
        assert projected is None
    projected, failure = project_supported_body(week, {
        "family": "ndbc", "parameter_code": "WTMP", "source_url": REALTIME_URL, "station": "46029",
    })
    assert projected is None and failure == "source_family_not_supported_by_body"


def test_selected_opaque_noaa_bytes_are_not_a_verified_forecast_input(tmp_path):
    cutoff = "2026-12-01T16:00:00+00:00"
    target = date(2026, 12, 8)
    when = "2026-11-20T00:00:00+00:00"
    common = dict(
        response_completed_utc=when,
        observation_start="2026-11-18T00:00:00+00:00",
        observation_end="2026-11-18T00:00:00+00:00",
        measured_dates=["2026-11-18T00:00:00+00:00"],
        clock=_clock(when),
        synthetic=True,
        parser_version="environment-recovery/1",
        statistic_id="hourly",
        quality_state={
            "note": "opaque plumbing fixture",
            "rows": [{
                "approval_status": "",
                "date": "2026-11-18T00:00:00+00:00",
                "exclusion_reason": "",
                "qualifier": "",
                "record_status": "valid",
                "time_series_id": "WTMP",
                "unit_name": "degrees_C",
                "usgs_last_modified": "",
                "value": "11.0",
            }],
        },
    )
    seal_version(
        tmp_path / "ndbc",
        body=b"opaque-ndbc",
        family="ndbc",
        domain="offshore",
        station="46029",
        parameter_code="WTMP",
        parameter_name="offshore_water_temperature",
        statistic_name="water_temperature",
        unit_name="degrees_C",
        timezone_name="UTC",
        sensors=["WTMP"],
        source_url=REALTIME_URL,
        observation_time_basis="ndbc_observation_timestamp_utc",
        **common,
    )
    decision = _decision(tmp_path / "ndbc", WTMP, cutoff)
    assert decision["status"] == "selected"
    offshore = _run(
        tmp_path / "ndbc", tmp_path / "ndbc-out", WTMP, cutoff=cutoff, target=target,
    )["manifest"]["series"][0]
    assert offshore["usable_for_forecast_input"] is False
    assert offshore["value"] is None
    assert offshore["unavailable_reason"] == "opaque_body_is_not_a_verified_source"
    assert offshore["unavailable_class"] == "unsupported_series"

    coops_quality = json.loads(json.dumps(common["quality_state"]))
    coops_quality["rows"][0]["time_series_id"] = ""
    coops_quality["rows"][0]["unit_name"] = "degrees_celsius"
    seal_version(
        tmp_path / "coops",
        body=b"opaque-coops",
        family="coops",
        domain="estuary",
        station="9439040",
        parameter_code="water_temperature",
        parameter_name="estuary_water_temperature",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone_name="gmt",
        sensors=["E1"],
        source_url=COOPS_PARENT_URL,
        observation_time_basis="coops_observation_timestamp_gmt",
        response_completed_utc=when,
        observation_start="2026-11-18T00:00:00+00:00",
        observation_end="2026-11-18T00:00:00+00:00",
        measured_dates=["2026-11-18T00:00:00+00:00"],
        clock=_clock(when),
        synthetic=True,
        parser_version=COOPS_PARSER_VERSION,
        statistic_id="hourly",
        quality_state=coops_quality,
    )
    decision = _decision(tmp_path / "coops", ESTUARY, cutoff)
    assert decision["status"] == "selected"
    estuary = _run(
        tmp_path / "coops", tmp_path / "coops-out", ESTUARY, cutoff=cutoff, target=target,
    )["manifest"]["series"][0]
    assert estuary["usable_for_forecast_input"] is False
    assert estuary["unavailable_reason"] == "opaque_body_is_not_a_verified_source"
    assert estuary["unavailable_class"] == "unsupported_series"
    assert "estuary_dependency" not in estuary
