"""A requested bundle is ready only when every requested series is usable."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from chrome_ai.environment_input_bundle import (
    ESTUARY_PIN_REASON,
    InputBundleError,
    _seal_usgs_rows,
    _week,
    run_input_bundle,
)
from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS, InputRequest, parse_cutoff

TARGET = date(2026, 11, 15)
CUTOFF = "2026-11-08T16:00:00+00:00"
RESPONSE = "2026-11-08T14:00:00+00:00"
ARCHIVE = "2026-11-08T15:00:00+00:00"
BODY_UNITS = {
    "00010": "deg C",
    "00060": "ft^3/s",
    "63680": "FNU",
}


def _run(staging: Path, output: Path, **kwargs):
    return run_input_bundle(
        cutoff=parse_cutoff(kwargs.pop("cutoff", CUTOFF)),
        target=kwargs.pop("target", TARGET),
        output_dir=output,
        staging=staging,
        requests=kwargs.pop("requests", DEFAULT_REQUESTS[:1]),
        label=kwargs.pop("label", "readiness"),
        synthetic=kwargs.pop("synthetic", True),
        capture=False,
        **kwargs,
    )


def _seal(staging: Path, request: InputRequest, values: list[str], **kwargs) -> None:
    _seal_usgs_rows(
        staging,
        _week(values, kwargs.pop("approval", "Approved")),
        response_completed_utc=kwargs.pop("response", RESPONSE),
        archive_utc=kwargs.pop("archive", ARCHIVE),
        parameter=request.parameter_code,
        statistic=request.statistic_id,
        unit=BODY_UNITS[request.parameter_code],
    )


def _series(manifest: dict, parameter: str, statistic: str, *, station: str | None = None) -> dict:
    found = [
        item for item in manifest["series"]
        if item["parameter_code"] == parameter
        and item["statistic_id"] == statistic
        and (station is None or item["station"] == station)
    ]
    assert len(found) == 1
    return found[0]


def _assert_not_approved(manifest: dict) -> None:
    assert manifest["success_declared"] is False
    assert manifest["approved_for_modeling"] is False
    assert manifest["approved_for_public_forecast"] is False
    assert manifest["approved_for_training"] is False
    assert manifest["forecast_time_availability_verified"] is False
    assert manifest["public_forecast_issued"] is False
    assert manifest["model_inference_called"] is False
    assert manifest["values_filled"] is False
    assert manifest["zero_fill"] == "none"
    assert manifest["imputation"] == "none"
    assert manifest["window_start"] == "2026-11-01"
    assert manifest["window_end"] == "2026-11-07"
    assert manifest["target_date"] == "2026-11-15"
    for row in manifest["series"]:
        assert row["approved_for_modeling"] is False
        assert row["approved_for_training"] is False
        assert row["forecast_time_availability_verified"] is False


def test_zero_usable_series_is_not_a_ready_bundle(tmp_path):
    result = _run(tmp_path / "staging", tmp_path / "out", requests=DEFAULT_REQUESTS, label="none-usable")
    manifest = result["manifest"]
    assert manifest["counts"] == {
        "by_class": manifest["counts"]["by_class"],
        "series": 13,
        "unavailable": 13,
        "usable": 0,
    }
    assert manifest["readiness"] == "inputs_not_ready"
    assert len(manifest["series"]) == 13
    assert all(row["value"] is None for row in manifest["series"])
    assert all(row["usable_for_forecast_input"] is False for row in manifest["series"])
    estuary = _series(manifest, "water_temperature", "hourly", station="9439040")
    assert estuary["unavailable_reason"] == ESTUARY_PIN_REASON
    discharge = _series(manifest, "00060", "00003")
    assert discharge["unavailable_reason"] == "missing_capture"
    assert discharge["unavailable_class"] == "missing_data"
    _assert_not_approved(manifest)


def test_missing_required_series_is_not_a_ready_bundle(tmp_path):
    staging = tmp_path / "staging"
    _seal(staging, DEFAULT_REQUESTS[4], ["11", "12", "13", "14", "15", "16", "17"])
    result = _run(staging, tmp_path / "out", requests=DEFAULT_REQUESTS, label="partial-required")
    manifest = result["manifest"]
    assert manifest["counts"]["usable"] == 1
    assert manifest["counts"]["unavailable"] == 12
    assert manifest["counts"]["series"] == 13
    assert len(manifest["series"]) == 13
    assert manifest["readiness"] == "inputs_not_ready"
    turbidity = _series(manifest, "63680", "00003")
    assert turbidity["value"] == 14
    assert turbidity["units"] == "FNU"
    assert turbidity["usable_for_forecast_input"] is True
    for statistic in ("00001", "00002", "00008"):
        missing = _series(manifest, "63680", statistic)
        assert missing["value"] is None
        assert missing["usable_for_forecast_input"] is False
        assert missing["unavailable_reason"] == "missing_capture"
    assert _series(manifest, "00060", "00003")["value"] is None
    assert _series(manifest, "water_temperature", "hourly", station="9439040")["unavailable_reason"] == ESTUARY_PIN_REASON
    offshore = _series(manifest, "WTMP", "hourly", station="46029")
    assert offshore["value"] is None
    assert offshore["unavailable_reason"] == "missing_capture"
    _assert_not_approved(manifest)


def test_all_but_one_usable_series_is_not_a_ready_bundle(tmp_path):
    requests = DEFAULT_REQUESTS[:6]
    staging = tmp_path / "staging"
    _seal(staging, requests[1], ["8"] * 7)
    _seal(staging, requests[2], ["11", "12", "13", "14", "15", "16", "17"])
    _seal(staging, requests[3], ["1", "2", "3", "4", "5", "6", "7"])
    _seal(staging, requests[4], ["3"] * 7)
    _seal(staging, requests[5], ["2", "3", "4", "5", "6", "7", "8"])
    result = _run(staging, tmp_path / "out", requests=requests, label="all-but-one")
    manifest = result["manifest"]
    assert manifest["counts"]["series"] == 6
    assert manifest["counts"]["usable"] == 5
    assert manifest["counts"]["unavailable"] == 1
    assert len(manifest["series"]) == 6
    assert manifest["readiness"] == "inputs_not_ready"
    missing = _series(manifest, "00060", "00003")
    assert missing["value"] is None
    assert missing["unavailable_reason"] == "missing_capture"
    assert _series(manifest, "00010", "00003")["value"] == 8
    assert _series(manifest, "63680", "00001")["value"] == 14
    assert _series(manifest, "63680", "00002")["value"] == 4
    assert _series(manifest, "63680", "00003")["value"] == 3
    assert _series(manifest, "63680", "00008")["value"] == 5
    _assert_not_approved(manifest)


def test_complete_single_series_request_is_ready_for_inspection(tmp_path):
    staging = tmp_path / "staging"
    _seal(staging, DEFAULT_REQUESTS[0], ["10", "20", "30", "40", "50", "60", "70"])
    result = _run(staging, tmp_path / "out", requests=DEFAULT_REQUESTS[:1], label="complete-one")
    manifest = result["manifest"]
    row = _series(manifest, "00060", "00003")
    assert manifest["counts"]["series"] == 1
    assert manifest["counts"]["usable"] == 1
    assert manifest["counts"]["unavailable"] == 0
    assert manifest["readiness"] == "research_inputs_ready_for_inspection"
    assert row["value"] == 40
    assert row["usable_for_forecast_input"] is True
    assert row["quality_flag"] == "approved"
    assert row["eligible_as_approved_observations"] is True
    _assert_not_approved(manifest)


def test_complete_provisional_series_is_ready_without_agency_approval(tmp_path):
    staging = tmp_path / "staging"
    _seal(staging, DEFAULT_REQUESTS[0], ["1", "2", "3", "4", "5", "6", "7"], approval="Provisional")
    result = _run(staging, tmp_path / "out", requests=DEFAULT_REQUESTS[:1], label="provisional-one")
    manifest = result["manifest"]
    row = _series(manifest, "00060", "00003")
    assert row["value"] == 4
    assert row["quality_flag"] == "provisional"
    assert row["provisional"] is True
    assert row["eligible_as_approved_observations"] is False
    assert row["usable_for_forecast_input"] is True
    assert manifest["readiness"] == "research_inputs_ready_for_inspection"
    _assert_not_approved(manifest)


def test_complete_multi_series_request_is_ready_for_inspection(tmp_path):
    requests = DEFAULT_REQUESTS[:2]
    staging = tmp_path / "staging"
    _seal(staging, requests[0], ["10", "20", "30", "40", "50", "60", "70"])
    _seal(staging, requests[1], ["8"] * 7)
    result = _run(staging, tmp_path / "out", requests=requests, label="complete-two")
    manifest = result["manifest"]
    assert manifest["counts"]["series"] == 2
    assert manifest["counts"]["usable"] == 2
    assert manifest["counts"]["unavailable"] == 0
    assert manifest["readiness"] == "research_inputs_ready_for_inspection"
    assert _series(manifest, "00060", "00003")["value"] == 40
    assert _series(manifest, "00010", "00003")["value"] == 8
    assert _series(manifest, "00010", "00003")["value"] != 40
    _assert_not_approved(manifest)


def test_measured_zero_is_a_usable_required_input(tmp_path):
    staging = tmp_path / "staging"
    _seal(staging, DEFAULT_REQUESTS[0], ["0"] * 7)
    _seal(staging, DEFAULT_REQUESTS[1], ["8"] * 7)
    result = _run(
        staging, tmp_path / "out", requests=DEFAULT_REQUESTS[:2], label="measured-zero",
    )
    manifest = result["manifest"]
    discharge = _series(manifest, "00060", "00003")
    assert discharge["value"] == 0
    assert discharge["value"] is not None
    assert discharge["usable_for_forecast_input"] is True
    assert _series(manifest, "00010", "00003")["value"] == 8
    assert manifest["counts"]["usable"] == 2
    assert manifest["readiness"] == "research_inputs_ready_for_inspection"
    _assert_not_approved(manifest)


def test_stale_incomplete_corrupt_and_late_required_inputs_are_not_ready(tmp_path):
    complete = ["10", "20", "30", "40", "50", "60", "70"]
    request = DEFAULT_REQUESTS[:1]

    stale_dir = tmp_path / "stale"
    _seal(stale_dir, DEFAULT_REQUESTS[0], complete)
    stale = _run(
        stale_dir, tmp_path / "stale-out", requests=request, label="stale", max_observation_age_days=0,
    )
    stale_row = _series(stale["manifest"], "00060", "00003")
    assert stale_row["value"] is None
    assert stale_row["stale"] is True
    assert stale_row["unavailable_reason"] == "stale_observation"
    assert stale["manifest"]["readiness"] == "inputs_not_ready"
    assert len(stale["manifest"]["series"]) == 1

    gap_dir = tmp_path / "gap"
    gap_rows = [row for row in _week(complete) if row[0] != "2026-11-04"]
    _seal_usgs_rows(
        gap_dir, gap_rows,
        response_completed_utc=RESPONSE, archive_utc=ARCHIVE,
        parameter="00060", statistic="00003", unit="ft^3/s",
    )
    gap = _run(gap_dir, tmp_path / "gap-out", requests=request, label="incomplete")
    gap_row = _series(gap["manifest"], "00060", "00003")
    assert gap_row["value"] is None
    assert gap_row["value"] != 0
    assert gap_row["unavailable_class"] == "incomplete_window"
    assert gap["manifest"]["readiness"] == "inputs_not_ready"

    corrupt_dir = tmp_path / "corrupt"
    _seal(corrupt_dir, DEFAULT_REQUESTS[0], complete)
    next((corrupt_dir / "captures").glob("*/body.bin")).write_bytes(b"corrupted")
    corrupt = _run(corrupt_dir, tmp_path / "corrupt-out", requests=request, label="corrupt")
    corrupt_row = _series(corrupt["manifest"], "00060", "00003")
    assert corrupt_row["value"] is None
    assert corrupt_row["value"] != 40
    assert corrupt_row["unavailable_reason"] == "hash_mismatch"
    assert corrupt_row["unavailable_class"] == "integrity_failure"
    assert corrupt["manifest"]["readiness"] == "inputs_not_ready"

    late_response = tmp_path / "late-response"
    _seal(
        late_response, DEFAULT_REQUESTS[0], ["5"] * 7,
        response="2026-11-09T18:00:00+00:00", archive="2026-11-09T18:00:00+00:00",
    )
    late = _run(late_response, tmp_path / "late-out", requests=request, label="after-response")
    late_row = _series(late["manifest"], "00060", "00003")
    assert late_row["value"] is None
    assert late_row["value"] != 5
    assert late_row["unavailable_reason"] == "response_completed_after_cutoff"
    assert late["manifest"]["readiness"] == "inputs_not_ready"

    late_archive = tmp_path / "late-archive"
    _seal(
        late_archive, DEFAULT_REQUESTS[0], ["5"] * 7,
        response="2026-11-08T12:00:00+00:00", archive="2026-11-08T18:00:00+00:00",
    )
    archived = _run(late_archive, tmp_path / "archive-out", requests=request, label="after-archive")
    archived_row = _series(archived["manifest"], "00060", "00003")
    assert archived_row["value"] is None
    assert archived_row["value"] != 5
    assert archived_row["unavailable_reason"] == "local_archive_available_after_cutoff"
    assert archived["manifest"]["readiness"] == "inputs_not_ready"
    for manifest in (
        stale["manifest"], gap["manifest"], corrupt["manifest"], late["manifest"], archived["manifest"],
    ):
        _assert_not_approved(manifest)


def test_replay_retains_the_original_readiness_decision_and_input_hashes(tmp_path):
    partial_staging = tmp_path / "partial-staging"
    partial_output = tmp_path / "partial-out"
    _seal(partial_staging, DEFAULT_REQUESTS[4], ["11", "12", "13", "14", "15", "16", "17"])
    first = _run(partial_staging, partial_output, requests=DEFAULT_REQUESTS, label="partial-replay")
    assert first["action"] == "created"
    assert first["manifest"]["readiness"] == "inputs_not_ready"
    manifest_path = Path(first["path"]) / "manifest.json"
    seal_path = Path(first["path"]) / "seal.json"
    before_manifest = manifest_path.read_bytes()
    before_seal = seal_path.read_bytes()
    before_hashes = [row["source_sha256"] for row in first["manifest"]["series"]]
    _seal(partial_staging, DEFAULT_REQUESTS[0], ["10", "20", "30", "40", "50", "60", "70"])
    second = _run(partial_staging, partial_output, requests=DEFAULT_REQUESTS, label="partial-replay")
    assert second["action"] == "unchanged"
    assert second["consulted_staging"] is False
    assert second["manifest"]["readiness"] == "inputs_not_ready"
    assert second["manifest"]["counts"]["usable"] == 1
    assert second["manifest_sha256"] == first["manifest_sha256"]
    assert manifest_path.read_bytes() == before_manifest
    assert seal_path.read_bytes() == before_seal
    assert [row["source_sha256"] for row in second["manifest"]["series"]] == before_hashes
    assert _series(second["manifest"], "00060", "00003")["value"] is None

    complete_staging = tmp_path / "complete-staging"
    complete_output = tmp_path / "complete-out"
    _seal(complete_staging, DEFAULT_REQUESTS[0], ["10", "20", "30", "40", "50", "60", "70"])
    ready = _run(complete_staging, complete_output, requests=DEFAULT_REQUESTS[:1], label="ready-replay")
    assert ready["manifest"]["readiness"] == "research_inputs_ready_for_inspection"
    ready_path = Path(ready["path"]) / "manifest.json"
    ready_bytes = ready_path.read_bytes()
    ready_hash = _series(ready["manifest"], "00060", "00003")["source_sha256"]
    _seal(
        complete_staging, DEFAULT_REQUESTS[0], ["99"] * 7,
        response="2026-11-08T15:10:00+00:00", archive="2026-11-08T15:20:00+00:00",
    )
    replay = _run(complete_staging, complete_output, requests=DEFAULT_REQUESTS[:1], label="ready-replay")
    assert replay["action"] == "unchanged"
    assert replay["consulted_staging"] is False
    assert replay["manifest"]["readiness"] == "research_inputs_ready_for_inspection"
    assert replay["manifest_sha256"] == ready["manifest_sha256"]
    assert ready_path.read_bytes() == ready_bytes
    assert _series(replay["manifest"], "00060", "00003")["value"] == 40
    assert _series(replay["manifest"], "00060", "00003")["source_sha256"] == ready_hash


def test_empty_duplicate_unknown_and_conflicting_requests_are_refused(tmp_path):
    discharge = DEFAULT_REQUESTS[0]
    cases = (
        ("empty_request", ()),
        ("duplicate_request_identity", (discharge, discharge)),
        ("unknown_request_requirement", (replace(discharge, family="satellite"),)),
        ("conflicting_request_declaration", (discharge, replace(discharge, unit_name="cfs"))),
        ("conflicting_request_declaration", (discharge, replace(discharge, timezone="UTC"))),
        ("conflicting_request_declaration", (discharge, replace(discharge, sensor="E2"))),
        ("conflicting_request_declaration", (discharge, replace(discharge, parameter_name="renamed"))),
    )
    for reason, requests in cases:
        output = tmp_path / reason / "out"
        with pytest.raises(InputBundleError, match=f"^{reason}$"):
            _run(tmp_path / reason / "staging", output, requests=requests, label=reason)
        assert list(output.rglob("manifest.json")) == []

    ghost = replace(discharge, parameter_code="99999", parameter_name="unlisted_discharge")
    published = _run(tmp_path / "known-family", tmp_path / "known-out", requests=(ghost,), label="unlisted")
    row = published["manifest"]["series"][0]
    assert row["parameter_code"] == "99999"
    assert row["family"] == "usgs"
    assert row["value"] is None
    assert row["unavailable_reason"] == "missing_capture"
    assert published["manifest"]["readiness"] == "inputs_not_ready"
    assert len(published["manifest"]["series"]) == 1
