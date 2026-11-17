"""Independent acceptance of the vintage repair.

Expected selections come from the PR #37 oracle. This file does not import
``select_inputs`` into that oracle, and a removed xfail mark is not evidence.
Reviewed repair: bb72d6928d3ec465a6beea1a8ec2dfb750706c50.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_recovery import sha256_bytes
from chrome_ai.environment_vintage_snapshot import (
    _UtcClock,
    _binding_digest,
    canonical,
    dumps,
    index_staging,
    publish_snapshot,
    publish_tree,
    seal_version,
    select_inputs,
    snapshot_files,
)
from chrome_ai.environment_vintage_snapshot import InputRequest
from tests.independent_environment_vintage_review.oracle import (
    ExpectedSelection,
    parse_instant,
    select_expected,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "usgs_14246900_20261101_20261107"
)
DEMONSTRATION = ROOT / "research_results" / "environment_vintage_snapshot_demonstration.json"
DEMONSTRATION_SHA256 = "3bbb119446f5e8d706498dc8751c88393d9f49f435ce9760ae5f71ad5a51cb96"
BODY_SHA256 = "6ec2b6604de12519c0d108864977ad2038fa95212d1cba05911b7512c498366b"
SEAL_SHA256 = "23c44e9e0b4425dae82f370da3952f0f0d11328b0d00141b48222dd14b2cbefd"

DISCHARGE = {
    "domain": "river",
    "family": "usgs",
    "station": USGS_SITE,
    "parameter_code": "00060",
    "parameter_name": "discharge",
    "statistic_id": "00003",
    "statistic_name": "daily_mean",
    "unit_name": "cubic_feet_per_second",
    "timezone": "none_daily_calendar_date",
    "sensor": "",
}
ESTUARY = {
    "domain": "estuary",
    "family": "coops",
    "station": "9439040",
    "parameter_code": "water_temperature",
    "parameter_name": "estuary_water_temperature",
    "statistic_id": "hourly",
    "statistic_name": "hourly",
    "unit_name": "degrees_celsius",
    "timezone": "gmt",
    "sensor": "E1",
}


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _file_sha(path: Path) -> str:
    return _sha256(path.read_bytes())


def _instant(stamp: str):
    kind, parsed = parse_instant(stamp)
    if kind != "parsed" or parsed is None:
        raise AssertionError(f"fixture timestamp is not timezone-aware: {stamp!r}")
    return parsed


def _clock(stamp: str) -> _UtcClock:
    instant = _instant(stamp)
    return _UtcClock(now=lambda instant=instant: instant)


def _request(spec: dict) -> InputRequest:
    return InputRequest(**spec)


def _quality(value: str, approval: str, day: str, *, series: str, unit_name: str) -> dict:
    status = "valid" if str(approval).lower() == "approved" else "provisional"
    return {
        "agency_publication_time": None,
        "note": "independent_acceptance_fixture",
        "parser_version": "independent-review-fixture/1",
        "rows": [{
            "approval_status": approval,
            "date": day,
            "exclusion_reason": "",
            "qualifier": "",
            "record_status": status,
            "time_series_id": series,
            "unit_name": unit_name,
            "usgs_last_modified": "",
            "value": value,
        }],
    }


def seal_series(
    staging: Path,
    *,
    body: bytes,
    value: str,
    approval: str,
    response: str,
    archive: str,
    day: str = "2026-01-01",
    station: str = USGS_SITE,
    parameter_code: str = "00060",
    parameter_name: str = "discharge",
    statistic_id: str = "00003",
    statistic_name: str = "daily_mean",
    unit_name: str = "cubic_feet_per_second",
    timezone_name: str = "none_daily_calendar_date",
    sensors: list[str] | None = None,
    family: str = "usgs",
    domain: str = "river",
    observation_end: str | None = None,
    observation_basis: str = "usgs_daily_calendar_date",
    synthetic: bool = True,
    agency_publication_time: str | None = None,
    agency_revision_time: str | None = None,
    series: str = "series-a",
) -> dict:
    """Seal one synthetic capture and return the facts the oracle may see."""
    sensors = list(sensors or [series])
    observation_end = day if observation_end is None else observation_end
    quality_state = _quality(value, approval, day, series=series, unit_name=unit_name)
    seal_version(
        staging,
        body=body,
        family=family,
        domain=domain,
        station=station,
        parameter_code=parameter_code,
        parameter_name=parameter_name,
        statistic_id=statistic_id,
        statistic_name=statistic_name,
        unit_name=unit_name,
        timezone_name=timezone_name,
        sensors=sensors,
        quality_state=quality_state,
        response_completed_utc=response,
        source_url="https://synthetic.example/independent-acceptance",
        observation_start=day,
        observation_end=observation_end,
        measured_dates=[day],
        observation_time_basis=observation_basis,
        parser_version="independent-review-fixture/1",
        clock=_clock(archive),
        synthetic=synthetic,
        agency_publication_time=agency_publication_time,
        agency_revision_time=agency_revision_time,
    )
    body_sha = _sha256(body)
    derived = _sha256(canonical(quality_state))
    return {
        "agency_publication_time": agency_publication_time,
        "agency_revision_time": agency_revision_time,
        "actual_body_sha256": body_sha,
        "actual_derived_sha256": derived,
        "approval": approval,
        "archive_recorded": True,
        "bound_approval": approval,
        "bound_observation_end": observation_end,
        "bound_parameter_name": parameter_name,
        "bound_sensors": list(sensors),
        "bound_timezone": timezone_name,
        "bound_unit": unit_name,
        "bound_value": value,
        "current_approval": approval,
        "current_value": value,
        "domain": domain,
        "family": family,
        "incomplete": False,
        "local_archive_available_utc": archive,
        "observation_end": observation_end,
        "observation_time_basis": observation_basis,
        "parameter_code": parameter_code,
        "parameter_name": parameter_name,
        "recorded_derived_sha256": derived,
        "recorded_source_sha256": body_sha,
        "response_completed_utc": response,
        "sensors": list(sensors),
        "station": station,
        "statistic_id": statistic_id,
        "synthetic": synthetic,
        "timezone": timezone_name,
        "unit_name": unit_name,
        "value": value,
    }


def _captures(staging: Path) -> list[Path]:
    root = staging / "captures"
    return sorted(item for item in root.iterdir() if item.is_dir() and not item.name.startswith("."))


def _one(staging: Path) -> Path:
    found = _captures(staging)
    if len(found) != 1:
        raise AssertionError(f"expected one capture, found {[item.name for item in found]}")
    return found[0]


def _rewrite(directory: Path, changes: dict) -> Path:
    seal = json.loads((directory / "seal.json").read_text())
    seal.update(changes)
    identity = {
        "local_archive_available_utc": seal.get("local_archive_available_utc"),
        "parameter_code": seal.get("parameter_code"),
        "response_completed_utc": seal.get("response_completed_utc"),
        "source_sha256": seal.get("source_sha256"),
        "station": seal.get("station"),
        "statistic_id": seal.get("statistic_id"),
        "synthetic": bool(seal.get("synthetic")),
    }
    seal["capture_id"] = _sha256(canonical(identity))
    dest = directory.parent / seal["capture_id"]
    if dest != directory:
        directory.rename(dest)
    (dest / "seal.json").write_bytes(dumps(seal))
    return dest


def _decide(staging: Path, request: dict, when: str, *, max_age: int | None = None, versions=None) -> dict:
    payload = index_staging(staging) if versions is None else versions
    return select_inputs(
        payload,
        (_request(request),),
        _instant(when),
        max_observation_age_days=max_age,
    )[0]


def _expect(facts: list[dict], request: dict, when: str, *, max_age: int | None = None) -> ExpectedSelection:
    return select_expected(facts, request, _instant(when), max_age_days=max_age)


def _value(decision: dict) -> str | None:
    selected = decision.get("selected")
    if not selected:
        return None
    return selected["quality_state"]["rows"][0]["value"]


def _approval(decision: dict) -> str | None:
    selected = decision.get("selected")
    if not selected:
        return None
    return selected["quality_state"]["rows"][0]["approval_status"]


def _observed(actual: dict) -> str:
    return (
        f"status={actual['status']} reason={actual['reason']} value={_value(actual)} "
        f"usable={actual['usable_for_forecast_input']} agency={actual.get('agency_timestamp_outcome')} "
        f"reasons={actual['reasons']}"
    )


def _matches(actual: dict, expected: ExpectedSelection) -> None:
    assert actual["status"] == expected.status, _observed(actual)
    assert actual["reason"] == expected.reason, _observed(actual)
    assert _value(actual) == expected.value, _observed(actual)
    assert actual["usable_for_forecast_input"] is expected.usable, _observed(actual)
    assert actual["approved_for_training"] is False
    assert actual["agency_publication_time_used"] is False
    if expected.value is not None:
        assert _approval(actual) == expected.approval
    if expected.synthetic is not None and actual.get("selected"):
        assert actual["selected"]["synthetic"] is expected.synthetic
    if expected.agency_timestamp_outcome in {"ambiguous", "after_cutoff", "at_or_before_cutoff"}:
        assert actual["agency_timestamp_outcome"] == expected.agency_timestamp_outcome, _observed(actual)
    elif expected.status == "selected" and expected.agency_timestamp_outcome is None:
        assert actual["agency_timestamp_outcome"] == "unproven", _observed(actual)


def _publish(staging: Path, decision: dict, request: dict, when: str) -> dict:
    published = publish_snapshot(
        staging / "runs",
        [decision],
        cutoff=_instant(when),
        requests=(_request(request),),
        label="acceptance",
    )
    return json.loads((Path(published["path"]) / "manifest.json").read_text())


def _body_rows(body: bytes) -> list[dict]:
    payload = json.loads(body)
    rows = []
    for feature in payload["features"]:
        props = feature["properties"]
        rows.append({
            "approval_status": props.get("approval_status"),
            "date": str(props.get("time"))[:10],
            "parameter_code": str(props.get("parameter_code")),
            "station": props.get("monitoring_location_id"),
            "statistic_id": str(props.get("statistic_id")),
            "unit_of_measure": props.get("unit_of_measure"),
            "value": None if props.get("value") is None else str(props.get("value")),
        })
    return sorted(rows, key=lambda row: row["date"])


def test_fixture_bytes_match_the_recorded_source_hash():
    provenance = json.loads((FIXTURE / "provenance.json").read_text())
    body = (FIXTURE / "body.bin").read_bytes()
    seal_bytes = (FIXTURE / "seal.json").read_bytes()
    assert provenance["bytes_transformed"] is False
    assert provenance["fields_removed"] == []
    assert provenance["scientific_payload_altered"] is False
    assert provenance["capture_times_altered"] is False
    assert provenance["credentials_present"] is False
    assert provenance["machine_specific_paths_present"] is False
    assert "not a new live retrieval" in provenance["label"]
    assert _sha256(body) == provenance["body_sha256"] == provenance["source_sha256"] == BODY_SHA256
    assert _sha256(seal_bytes) == provenance["seal_sha256"] == SEAL_SHA256
    assert sha256_bytes(body) == BODY_SHA256
    seal = json.loads(seal_bytes)
    assert seal["source_sha256"] == BODY_SHA256
    assert seal["synthetic"] is False
    assert seal["schema"] == "environment-vintage-capture/1"
    assert seal.get("scientific_binding_sha256") in (None, "")
    assert "/Users/" not in seal_bytes.decode("utf-8")


def test_honest_opaque_capture_stays_usable_and_unproven_agency_time_is_not_a_fact(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"discharge-only",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    when = "2026-05-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, expected)
    assert expected.status == "selected"
    assert expected.value == "10"
    assert expected.usable is True
    assert actual["agency_timestamp_outcome"] == "unproven"
    manifest = _publish(tmp_path, actual, DISCHARGE, when)
    chosen = manifest["inputs"][0]
    assert chosen["status"] == "selected"
    assert chosen["usable_for_forecast_input"] is True
    assert chosen["selected"]["quality_state"]["rows"][0]["value"] == "10"
    assert chosen["selected"]["source_sha256"] == _sha256(b"discharge-only")
    assert manifest["local_hashes_are_remote_tamper_proof_storage"] is False


def test_aware_agency_time_at_or_before_cutoff_stays_selected(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"agency-before-cutoff",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        agency_publication_time="2026-03-15T00:00:00+00:00",
    )
    when = "2026-06-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    assert expected.agency_timestamp_outcome == "at_or_before_cutoff"
    assert expected.status == "selected"
    _matches(_decide(tmp_path, DISCHARGE, when), expected)


def test_contradictory_archive_before_response_is_rejected(tmp_path):
    seal_series(
        tmp_path,
        body=b"contradictory-clocks",
        value="10",
        approval="Provisional",
        response="2026-04-02T00:00:00+00:00",
        archive="2026-04-02T00:00:00+00:00",
    )
    directory = _rewrite(_one(tmp_path), {"local_archive_available_utc": "2026-04-01T00:00:00+00:00"})
    seal = json.loads((directory / "seal.json").read_text())
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    (directory / "seal.json").write_bytes(dumps(seal))
    fact = seal_series(
        tmp_path / "oracle-only",
        body=b"contradictory-clocks",
        value="10",
        approval="Provisional",
        response="2026-04-02T00:00:00+00:00",
        archive="2026-04-02T00:00:00+00:00",
    )
    fact["local_archive_available_utc"] = "2026-04-01T00:00:00+00:00"
    when = "2026-04-03T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    assert expected.reason == "contradictory_timestamps"
    assert expected.value is None
    assert expected.usable is False
    _matches(actual, expected)
    assert actual["reason"] != "incomplete_capture"
    assert actual["selected"] is None
    assert _value(actual) != "10"


def test_ineligible_newer_revision_does_not_keep_the_older_value(tmp_path):
    older = seal_series(
        tmp_path,
        body=b"older-good",
        value="10",
        approval="Provisional",
        response="2026-02-01T00:00:00+00:00",
        archive="2026-02-01T00:00:00+00:00",
    )
    newer = seal_series(
        tmp_path,
        body=b"newer-good",
        value="9",
        approval="Approved",
        response="2026-03-01T00:00:00+00:00",
        archive="2026-03-01T00:00:00+00:00",
    )
    when = "2026-03-02T00:00:00+00:00"
    before = _decide(tmp_path, DISCHARGE, when)
    _matches(before, _expect([older, newer], DISCHARGE, when))
    assert _value(before) == "9"
    newer_dir = next(item for item in _captures(tmp_path) if (item / "body.bin").read_bytes() == b"newer-good")
    (newer_dir / "body.bin").write_bytes(b"newer-tampered")
    newer["actual_body_sha256"] = _sha256(b"newer-tampered")
    expected = _expect([older, newer], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    assert expected.reason == "older_version_selected_newer_ineligible"
    assert expected.value is None
    _matches(actual, expected)
    assert _value(actual) != "10"


def test_post_cutoff_version_does_not_invalidate_the_older_eligible_value(tmp_path):
    older = seal_series(
        tmp_path,
        body=b"held-at-cutoff",
        value="10",
        approval="Provisional",
        response="2026-02-01T00:00:00+00:00",
        archive="2026-02-01T00:00:00+00:00",
    )
    newer = seal_series(
        tmp_path,
        body=b"arrived-later",
        value="9",
        approval="Approved",
        response="2026-03-01T00:00:00+00:00",
        archive="2026-03-01T00:00:00+00:00",
    )
    when = "2026-02-15T00:00:00+00:00"
    expected = _expect([older, newer], DISCHARGE, when)
    assert expected.status == "selected"
    assert expected.value == "10"
    assert expected.reason == "selected"
    _matches(_decide(tmp_path, DISCHARGE, when), expected)


def test_relabeled_unit_stays_bound_to_the_sealed_unit(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"fahrenheit-bytes",
        value="32",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        unit_name="degrees_fahrenheit",
    )
    when = "2026-05-01T00:00:00+00:00"
    before = _decide(tmp_path, DISCHARGE, when)
    _matches(before, _expect([fact], DISCHARGE, when))
    assert before["reason"] == "unit_mismatch"
    _rewrite(_one(tmp_path), {"unit_name": "cubic_feet_per_second"})
    fact["unit_name"] = "cubic_feet_per_second"
    expected = _expect([fact], DISCHARGE, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, expected)
    assert _value(actual) != "32"


def test_opaque_recomputed_binding_is_a_local_assumption(tmp_path):
    """Unsigned opaque bytes cannot prove a unit. A matching new digest is a new local seal."""
    seal_series(
        tmp_path,
        body=b"fahrenheit-bytes",
        value="32",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        unit_name="degrees_fahrenheit",
    )
    directory = _one(tmp_path)
    seal = json.loads((directory / "seal.json").read_text())
    seal["unit_name"] = "cubic_feet_per_second"
    seal["quality_state"]["rows"][0]["unit_name"] = "cubic_feet_per_second"
    seal["derived_input_sha256"] = _sha256(canonical(seal["quality_state"]))
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    (directory / "seal.json").write_bytes(dumps(seal))
    when = "2026-05-01T00:00:00+00:00"
    actual = _decide(tmp_path, DISCHARGE, when)
    assert (directory / "body.bin").read_bytes() == b"fahrenheit-bytes"
    assert actual["status"] == "selected"
    assert actual["selected"]["synthetic"] is True
    assert _value(actual) == "32"
    assert actual["unit_name"] == "cubic_feet_per_second"
    manifest = _publish(tmp_path, actual, DISCHARGE, when)
    assert manifest["local_hashes_are_remote_tamper_proof_storage"] is False
    assert manifest["inputs"][0]["selected"]["source_sha256"] == _sha256(b"fahrenheit-bytes")


def test_relabeled_sensor_stays_bound_to_the_sealed_sensor(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"sensor-e2-bytes",
        value="12",
        approval="Provisional",
        response="2026-11-01T00:00:00+00:00",
        archive="2026-11-02T00:00:00+00:00",
        day="2026-11-01",
        station="9439040",
        parameter_code="water_temperature",
        parameter_name="estuary_water_temperature",
        statistic_id="hourly",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone_name="gmt",
        sensors=["E2"],
        family="coops",
        domain="estuary",
        observation_end="2026-11-01T00:00:00+00:00",
        observation_basis="timestamp",
        series="E2",
    )
    when = "2026-12-01T00:00:00+00:00"
    before = _decide(tmp_path, ESTUARY, when)
    _matches(before, _expect([fact], ESTUARY, when))
    assert before["reason"] == "sensor_mismatch"
    _rewrite(_one(tmp_path), {"sensors": ["E1"]})
    fact["sensors"] = ["E1"]
    expected = _expect([fact], ESTUARY, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    actual = _decide(tmp_path, ESTUARY, when)
    _matches(actual, expected)
    assert _value(actual) != "12"


def test_observation_end_edit_does_not_make_the_day_usable(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"old-observation",
        value="10",
        approval="Provisional",
        response="2026-01-02T00:00:00+00:00",
        archive="2026-01-02T00:00:00+00:00",
        day="2026-01-01",
    )
    when = "2026-11-15T00:00:00+00:00"
    before = _decide(tmp_path, DISCHARGE, when, max_age=14)
    _matches(before, _expect([fact], DISCHARGE, when, max_age=14))
    assert before["status"] == "stale"
    assert before["usable_for_forecast_input"] is False
    _rewrite(_one(tmp_path), {"observation_end": "2026-11-14", "measured_dates": ["2026-11-14"]})
    fact["observation_end"] = "2026-11-14"
    expected = _expect([fact], DISCHARGE, when, max_age=14)
    assert expected.status == "unavailable"
    assert expected.reason == "hash_mismatch"
    assert expected.usable is False
    assert expected.value is None
    actual = _decide(tmp_path, DISCHARGE, when, max_age=14)
    _matches(actual, expected)
    assert actual["usable_for_forecast_input"] is False


def test_quality_rewrite_with_a_new_derived_hash_does_not_select_999(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"original-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    directory = _one(tmp_path)
    seal = json.loads((directory / "seal.json").read_text())
    seal["quality_state"]["rows"][0]["value"] = "999"
    seal["quality_state"]["rows"][0]["approval_status"] = "Approved"
    seal["quality_state"]["rows"][0]["record_status"] = "valid"
    seal["derived_input_sha256"] = _sha256(canonical(seal["quality_state"]))
    _rewrite(directory, {
        "quality_state": seal["quality_state"],
        "derived_input_sha256": seal["derived_input_sha256"],
    })
    fact["current_value"] = "999"
    fact["current_approval"] = "Approved"
    fact["actual_derived_sha256"] = seal["derived_input_sha256"]
    fact["recorded_derived_sha256"] = seal["derived_input_sha256"]
    when = "2026-05-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, expected)
    assert _value(actual) != "999"


def test_body_changed_after_indexing_is_not_published_as_usable(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"indexed-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    when = "2026-05-01T00:00:00+00:00"
    versions = index_staging(tmp_path)
    body = _one(tmp_path) / "body.bin"
    indexed_hash = fact["recorded_source_sha256"]
    body.write_bytes(b"changed-between-index-and-select")
    fact["actual_body_sha256"] = _file_sha(body)
    expected = _expect([fact], DISCHARGE, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    actual = _decide(tmp_path, DISCHARGE, when, versions=versions)
    _matches(actual, expected)
    manifest = _publish(tmp_path, actual, DISCHARGE, when)
    published = manifest["inputs"][0]
    assert published["selected"] is None
    assert published["status"] == "unavailable"
    assert published["reason"] == "hash_mismatch"
    assert published["usable_for_forecast_input"] is False
    assert indexed_hash not in json.dumps(published["selected"])

    fresh = tmp_path / "after-select"
    fact_b = seal_series(
        fresh,
        body=b"indexed-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    selected = _decide(fresh, DISCHARGE, when)
    _matches(selected, _expect([fact_b], DISCHARGE, when))
    Path(selected["_body_path"]).write_bytes(b"changed-between-select-and-publish")
    manifest_b = _publish(fresh, selected, DISCHARGE, when)
    published_b = manifest_b["inputs"][0]
    assert selected["status"] == "selected"
    assert selected["usable_for_forecast_input"] is True
    assert published_b["selected"] is None
    assert published_b["usable_for_forecast_input"] is False
    assert published_b["reason"] == "hash_mismatch"
    assert fact_b["recorded_source_sha256"] not in json.dumps(published_b["selected"])


def test_torn_publication_read_does_not_publish_the_old_value(tmp_path, monkeypatch):
    seal_series(
        tmp_path,
        body=b"indexed-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    when = "2026-05-01T00:00:00+00:00"
    decision = _decide(tmp_path, DISCHARGE, when)
    body = Path(decision["_body_path"])
    original_read = Path.read_bytes
    state = {"n": 0}

    def torn(self):
        if Path(self) != body:
            return original_read(self)
        state["n"] += 1
        if state["n"] == 1:
            payload = original_read(self)
            self.write_bytes(b"torn-during-publication-read")
            return payload
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", torn)
    manifest = _publish(tmp_path, decision, DISCHARGE, when)
    assert state["n"] >= 2
    assert manifest["inputs"][0]["selected"] is None
    assert manifest["inputs"][0]["reason"] == "hash_mismatch"
    assert manifest["inputs"][0]["usable_for_forecast_input"] is False


def test_naive_and_future_agency_timestamps_are_explicit_and_unselected(tmp_path):
    naive_root = tmp_path / "naive"
    naive = seal_series(
        naive_root,
        body=b"naive-agency",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        agency_publication_time="2026-03-01 00:00:00",
    )
    future_root = tmp_path / "future"
    future = seal_series(
        future_root,
        body=b"future-agency",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        agency_publication_time="2027-01-01T00:00:00+00:00",
    )
    when = "2026-06-01T00:00:00+00:00"
    naive_expected = _expect([naive], DISCHARGE, when)
    future_expected = _expect([future], DISCHARGE, when)
    assert naive_expected.agency_timestamp_outcome == "ambiguous"
    assert naive_expected.status == "unavailable"
    assert naive_expected.value is None
    assert future_expected.agency_timestamp_outcome == "after_cutoff"
    assert future_expected.status == "unavailable"
    assert future_expected.value is None
    _matches(_decide(naive_root, DISCHARGE, when), naive_expected)
    _matches(_decide(future_root, DISCHARGE, when), future_expected)


def test_captured_usgs_week_selects_the_body_values_and_rejects_a_recomputed_relabel(tmp_path):
    body = (FIXTURE / "body.bin").read_bytes()
    seal_bytes = (FIXTURE / "seal.json").read_bytes()
    before = (_sha256(body), _sha256(seal_bytes))
    parsed = _body_rows(body)
    assert [row["value"] for row in parsed] == [
        "109000", "117000", "115000", "123000", "140000", "145000", "140000",
    ]
    assert all(row["approval_status"] == "Provisional" for row in parsed)
    assert all(row["unit_of_measure"] == "ft^3/s" for row in parsed)
    assert all(row["station"] == USGS_SITE for row in parsed)
    assert all(row["parameter_code"] == "00060" and row["statistic_id"] == "00003" for row in parsed)
    seal = json.loads(seal_bytes)
    staging = tmp_path / "staging"
    copied = staging / "captures" / seal["capture_id"]
    copied.mkdir(parents=True)
    (copied / "body.bin").write_bytes(body)
    (copied / "seal.json").write_bytes(seal_bytes)
    when = "2026-11-16T00:00:00+00:00"
    decision = _decide(staging, DISCHARGE, when)
    assert decision["status"] == "selected"
    assert decision["reason"] == "selected"
    assert decision["usable_for_forecast_input"] is True
    assert decision["agency_timestamp_outcome"] == "unproven"
    assert decision["agency_publication_time_used"] is False
    assert decision["selected"]["synthetic"] is False
    assert decision["unit_name"] == "cubic_feet_per_second"
    rows = decision["selected"]["quality_state"]["rows"]
    assert [row["date"] for row in rows] == [row["date"] for row in parsed]
    assert [row["value"] for row in rows] == [row["value"] for row in parsed]
    assert [row["approval_status"] for row in rows] == [row["approval_status"] for row in parsed]
    manifest = _publish(staging, decision, DISCHARGE, when)
    assert manifest["inputs"][0]["selected"]["source_sha256"] == BODY_SHA256
    assert manifest["local_hashes_are_remote_tamper_proof_storage"] is False

    edited = json.loads((copied / "seal.json").read_text())
    edited["unit_name"] = "degrees_fahrenheit"
    edited["quality_state"]["rows"][0]["value"] = "1"
    edited["quality_state"]["rows"][0]["unit_name"] = "degrees_fahrenheit"
    edited["derived_input_sha256"] = _sha256(canonical(edited["quality_state"]))
    edited["scientific_binding_sha256"] = _binding_digest(edited)
    (copied / "seal.json").write_bytes(dumps(edited))
    rejected = _decide(staging, DISCHARGE, when)
    assert rejected["status"] == "unavailable"
    assert rejected["reason"] == "hash_mismatch"
    assert rejected["selected"] is None
    assert rejected["usable_for_forecast_input"] is False
    assert _value(rejected) != "1"
    assert (FIXTURE / "body.bin").read_bytes() == body
    assert (FIXTURE / "seal.json").read_bytes() == seal_bytes
    assert (_sha256(body), _sha256(seal_bytes)) == before


def test_committed_demonstration_bytes_are_unchanged():
    assert _file_sha(DEMONSTRATION) == DEMONSTRATION_SHA256
    report = json.loads(DEMONSTRATION.read_text())
    assert report["synthetic"] is False
    assert report["local_hashes_are_remote_tamper_proof_storage"] is False
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert report["model_inference_called"] is False


def test_concurrent_processes_publish_one_complete_manifest(tmp_path):
    dest = tmp_path / "shared-run"
    ready = tmp_path / "ready"
    script = textwrap.dedent(
        """
        import json, sys, time
        from pathlib import Path
        from chrome_ai.environment_vintage_snapshot import publish_tree, snapshot_files
        ready, dest, writer, result = sys.argv[1:]
        deadline = time.time() + 30
        while not Path(ready).exists():
            if time.time() > deadline:
                raise SystemExit(2)
            time.sleep(0.005)
        start = float(Path(ready).read_text())
        while time.time() < start:
            time.sleep(0.001)
        published = publish_tree(Path(dest), snapshot_files({"schema": "acceptance", "writer": writer}))
        Path(result).write_text(json.dumps({"action": published["action"], "reason": published["reason"]}))
        """
    )
    left_result = tmp_path / "left.json"
    right_result = tmp_path / "right.json"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    left = subprocess.Popen(
        [sys.executable, "-c", script, str(ready), str(dest), "left", str(left_result)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    right = subprocess.Popen(
        [sys.executable, "-c", script, str(ready), str(dest), "right", str(right_result)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(0.2)
    ready.write_text(str(time.time() + 0.3))
    left_code = left.wait(timeout=30)
    right_code = right.wait(timeout=30)
    assert left_code == 0, left.stderr.read()
    assert right_code == 0, right.stderr.read()
    actions = sorted(json.loads(path.read_text())["action"] for path in (left_result, right_result))
    assert actions == ["conflict", "created"]
    manifest = (dest / "manifest.json").read_bytes()
    payloads = {
        snapshot_files({"schema": "acceptance", "writer": "left"})["manifest.json"],
        snapshot_files({"schema": "acceptance", "writer": "right"})["manifest.json"],
    }
    assert manifest in payloads
    seal = json.loads((dest / "seal.json").read_text())
    assert seal["manifest_sha256"] == _sha256(manifest)
    assert not (b'"writer":"left"' in manifest and b'"writer":"right"' in manifest)
