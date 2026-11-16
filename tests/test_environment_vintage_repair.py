"""Positive controls for the environmental vintage repair.

The eight contract failures live in the independent review module. This file
proves legitimate captures still select, and that a recomputed sidecar hash
does not make a USGS FeatureCollection support a different value.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_recovery import FetchResult, sha256_bytes, sha256_file, usgs_daily_url
from chrome_ai.environment_vintage_snapshot import (
    BINDING_CONTRACT,
    _UtcClock,
    _binding_digest,
    _one_request,
    _rewrite_seal,
    _synthetic_quality,
    _synthetic_seal,
    _verified_body,
    canonical,
    dumps,
    index_staging,
    parse_cutoff,
    publish_snapshot,
    seal_current_usgs_discharge_week,
    select_inputs,
)
from tests.test_environment_vintage_snapshot import _week_body

REAL_SEAL = Path(
    "/Users/sambezzant/chrome-ai-worktrees/environment-vintage-snapshots"
    "/artifacts/environment_vintage_snapshots/captures"
    "/d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb"
)
REAL_VALUES = ["109000", "117000", "115000", "123000", "140000", "145000", "140000"]
ROOT = Path(__file__).resolve().parents[1]
REPAIR_RECORD = ROOT / "research_results" / "environment_vintage_repair" / "2" / "before_after.json"
DEMONSTRATION = ROOT / "research_results" / "environment_vintage_snapshot_demonstration.json"


def _decision(staging: Path, when: str):
    return select_inputs(index_staging(staging), _one_request(), parse_cutoff(when))[0]


def _capture(staging: Path) -> Path:
    found = [
        item for item in (staging / "captures").iterdir()
        if item.is_dir() and not item.name.startswith(".")
    ]
    assert len(found) == 1
    return found[0]


def _value(decision: dict) -> str | None:
    selected = decision.get("selected")
    if not selected:
        return None
    return selected["quality_state"]["rows"][0]["value"]


def test_honest_opaque_capture_is_selected_and_published(tmp_path):
    sealed = _synthetic_seal(tmp_path, body=b"discharge-only")
    assert sealed["seal_contract"] == BINDING_CONTRACT
    assert sealed["scientific_binding_sha256"] == _binding_digest(sealed)
    when = "2026-12-01T00:00:00+00:00"
    decision = _decision(tmp_path, when)
    assert decision["status"] == "selected"
    assert decision["reason"] == "selected"
    assert _value(decision) == "10"
    assert decision["usable_for_forecast_input"] is True
    assert decision["agency_timestamp_outcome"] == "unproven"
    assert decision["agency_publication_time_used"] is False
    published = publish_snapshot(
        tmp_path / "runs",
        [decision],
        cutoff=parse_cutoff(when),
        requests=_one_request(),
        label="honest",
    )
    manifest = json.loads((Path(published["path"]) / "manifest.json").read_text())
    selected = manifest["inputs"][0]["selected"]
    assert selected["quality_state"]["rows"][0]["value"] == "10"
    assert selected["source_sha256"] == sha256_bytes(b"discharge-only")
    assert "_body_path" not in manifest["inputs"][0]
    assert manifest["local_hashes_are_remote_tamper_proof_storage"] is False


def test_parser_backed_discharge_week_selects_and_a_recomputed_hash_does_not(tmp_path):
    url = usgs_daily_url(parameter_code="00060", statistic_id="00003", start="2026-11-01", end="2026-11-07")

    def read_once(target: str) -> FetchResult:
        assert target == url
        return FetchResult(url=target, http_status=200, body=_week_body("140000"), retrieved_utc="", attempts=1)

    clock = _UtcClock(now=lambda: parse_cutoff("2026-11-15T18:00:00+00:00"))
    sealed = seal_current_usgs_discharge_week(
        tmp_path, clock=clock, read_once=read_once, pause=lambda _seconds: None,
    )
    assert sealed["synthetic"] is True
    assert sealed["seal_contract"] == BINDING_CONTRACT
    when = "2026-11-15T18:00:00+00:00"
    decision = _decision(tmp_path, when)
    assert decision["status"] == "selected"
    assert _value(decision) == "140000"
    assert decision["unit_name"] == "cubic_feet_per_second"
    assert decision["selected"]["sensors"] == ["series-1"]

    directory = _capture(tmp_path)
    seal = json.loads((directory / "seal.json").read_text())
    seal["unit_name"] = "degrees_fahrenheit"
    seal["sensors"] = ["E1"]
    seal["observation_end"] = "2026-11-14"
    seal["measured_dates"] = ["2026-11-14"]
    seal["quality_state"]["rows"][0]["value"] = "999"
    seal["quality_state"]["rows"][0]["unit_name"] = "degrees_fahrenheit"
    seal["quality_state"]["rows"][0]["approval_status"] = "Approved"
    seal["derived_input_sha256"] = sha256_bytes(canonical(seal["quality_state"]))
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    (directory / "seal.json").write_bytes(dumps(seal))
    rejected = _decision(tmp_path, when)
    assert rejected["status"] == "unavailable"
    assert rejected["reason"] == "hash_mismatch"
    assert rejected["selected"] is None
    assert _value(rejected) != "999"


def test_recomputed_binding_does_not_make_a_backdated_archive_usable(tmp_path):
    _synthetic_seal(
        tmp_path,
        body=b"contradictory-clocks",
        response_completed_utc="2026-04-02T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-04-02T00:00:00+00:00")),
    )
    _rewrite_seal(tmp_path, local_archive_available_utc="2026-04-01T00:00:00+00:00")
    directory = _capture(tmp_path)
    seal = json.loads((directory / "seal.json").read_text())
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    assert seal["scientific_binding_sha256"]
    (directory / "seal.json").write_bytes(dumps(seal))
    decision = _decision(tmp_path, "2026-04-03T00:00:00+00:00")
    assert decision["reason"] != "incomplete_capture"
    assert decision["status"] == "unavailable"
    assert decision["reason"] == "contradictory_timestamps"
    assert decision["selected"] is None


def test_in_cutoff_failure_and_post_cutoff_arrival_stay_distinct(tmp_path):
    held = tmp_path / "held"
    _synthetic_seal(
        held,
        body=b"older-good",
        quality_state=_synthetic_quality("10", "Provisional", "2026-01-01"),
        response_completed_utc="2026-02-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-02-01T00:00:00+00:00")),
    )
    _synthetic_seal(
        held,
        body=b"arrived-later",
        quality_state=_synthetic_quality("9", "Approved", "2026-01-01"),
        response_completed_utc="2026-03-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-03-01T00:00:00+00:00")),
    )
    early = _decision(held, "2026-02-15T00:00:00+00:00")
    assert early["status"] == "selected"
    assert early["reason"] == "selected"
    assert _value(early) == "10"

    closed = tmp_path / "closed"
    _synthetic_seal(
        closed,
        body=b"older-good",
        quality_state=_synthetic_quality("10", "Provisional", "2026-01-01"),
        response_completed_utc="2026-02-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-02-01T00:00:00+00:00")),
    )
    _synthetic_seal(
        closed,
        body=b"newer-good",
        quality_state=_synthetic_quality("9", "Approved", "2026-01-01"),
        response_completed_utc="2026-03-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-03-01T00:00:00+00:00")),
    )
    newer = next(item for item in (closed / "captures").iterdir() if (item / "body.bin").read_bytes() == b"newer-good")
    (newer / "body.bin").write_bytes(b"newer-tampered")
    failed = _decision(closed, "2026-03-02T00:00:00+00:00")
    assert failed["status"] == "unavailable"
    assert failed["reason"] == "older_version_selected_newer_ineligible"
    assert failed["selected"] is None
    assert any("hash_mismatch" in item["reasons"] for item in failed["candidates"])
    assert any(item["reasons"] == [] for item in failed["candidates"])


def test_replacement_after_selection_is_not_published_with_the_old_value(tmp_path):
    _synthetic_seal(tmp_path, body=b"indexed-body")
    when = "2026-12-01T00:00:00+00:00"
    decision = _decision(tmp_path, when)
    assert _value(decision) == "10"
    original = decision["selected"]["source_sha256"]
    body = Path(decision["_body_path"])
    body.write_bytes(b"replaced-after-selection")
    published = publish_snapshot(
        tmp_path / "runs",
        [decision],
        cutoff=parse_cutoff(when),
        requests=_one_request(),
        label="replaced",
    )
    manifest = json.loads((Path(published["path"]) / "manifest.json").read_text())
    published_input = manifest["inputs"][0]
    assert decision["status"] == "selected"
    assert published_input["status"] == "unavailable"
    assert published_input["reason"] == "hash_mismatch"
    assert published_input["selected"] is None
    assert published_input["usable_for_forecast_input"] is False
    assert original not in json.dumps(published_input["selected"])


def test_torn_read_during_publication_drops_the_selected_value(tmp_path, monkeypatch):
    _synthetic_seal(tmp_path, body=b"indexed-body")
    when = "2026-12-01T00:00:00+00:00"
    decision = _decision(tmp_path, when)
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
    published = publish_snapshot(
        tmp_path / "runs",
        [decision],
        cutoff=parse_cutoff(when),
        requests=_one_request(),
        label="torn",
    )
    manifest = json.loads((Path(published["path"]) / "manifest.json").read_text())
    assert state["n"] >= 2
    assert manifest["inputs"][0]["selected"] is None
    assert manifest["inputs"][0]["reason"] == "hash_mismatch"
    assert manifest["inputs"][0]["usable_for_forecast_input"] is False


def test_concurrent_writer_never_returns_a_digest_for_a_different_payload(tmp_path):
    path = tmp_path / "body.bin"
    payloads = (b"alpha-payload", b"beta-payload-yyyy")
    path.write_bytes(payloads[0])
    stop = threading.Event()

    def writer():
        index = 0
        while not stop.is_set():
            path.write_bytes(payloads[index % 2])
            index += 1

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        for _ in range(200):
            payload, digest, consistent = _verified_body(path)
            if consistent:
                assert payload is not None
                assert sha256_bytes(payload) == digest
            else:
                assert payload is None
                assert digest == ""
    finally:
        stop.set()
        thread.join()


def test_real_discharge_week_selects_and_a_relabeled_copy_does_not(tmp_path):
    if not (REAL_SEAL / "body.bin").is_file() or not (REAL_SEAL / "seal.json").is_file():
        pytest.skip("dependency limitation: gitignored USGS week capture is not in this checkout")
    before = {
        "body": sha256_bytes((REAL_SEAL / "body.bin").read_bytes()),
        "seal": sha256_bytes((REAL_SEAL / "seal.json").read_bytes()),
    }
    staging = tmp_path / "staging"
    copied = staging / "captures" / REAL_SEAL.name
    copied.mkdir(parents=True)
    for name in ("body.bin", "seal.json"):
        (copied / name).write_bytes((REAL_SEAL / name).read_bytes())
    decision = _decision(staging, "2026-11-16T00:00:00+00:00")
    assert decision["status"] == "selected"
    assert decision["reason"] == "selected"
    assert decision["station"] == USGS_SITE
    assert decision["unit_name"] == "cubic_feet_per_second"
    assert decision["agency_timestamp_outcome"] == "unproven"
    assert decision["agency_publication_time_used"] is False
    rows = decision["selected"]["quality_state"]["rows"]
    assert [row["value"] for row in rows] == REAL_VALUES
    assert all(row["approval_status"] == "Provisional" for row in rows)
    assert decision["selected"]["synthetic"] is False

    seal = json.loads((copied / "seal.json").read_text())
    assert seal.get("seal_contract") in (None, "")
    assert seal.get("scientific_binding_sha256") in (None, "")
    seal["unit_name"] = "degrees_fahrenheit"
    seal["quality_state"]["rows"][0]["value"] = "1"
    seal["derived_input_sha256"] = sha256_bytes(canonical(seal["quality_state"]))
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    (copied / "seal.json").write_bytes(dumps(seal))
    rejected = _decision(staging, "2026-11-16T00:00:00+00:00")
    assert rejected["selected"] is None
    assert rejected["reason"] == "hash_mismatch"
    assert _value(rejected) != "1"
    after = {
        "body": sha256_bytes((REAL_SEAL / "body.bin").read_bytes()),
        "seal": sha256_bytes((REAL_SEAL / "seal.json").read_bytes()),
    }
    assert before == after


def test_repair_record_names_the_eight_cases_and_keeps_the_demonstration():
    report = json.loads(REPAIR_RECORD.read_text())
    assert report["schema"] == "environment-vintage-repair/2"
    assert report["baseline_commit"] == "1f50936099c91c963ed83cb9bc9d7974a0291b72"
    assert report["snapshot_implementation"] == "d4c8abf8736e66bbc025d5ff3b270a3bd53f43e2"
    assert report["local_hashes_are_remote_tamper_proof_storage"] is False
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert [item["test"] for item in report["cases"]] == [
        "test_contradictory_archive_before_response_is_not_selected",
        "test_ineligible_newer_revision_is_not_a_silent_older_selection",
        "test_relabeled_unit_is_not_accepted_because_the_dates_match",
        "test_relabeled_sensor_is_not_accepted_because_the_dates_match",
        "test_observation_end_edit_does_not_clear_staleness",
        "test_quality_rewrite_with_a_new_derived_hash_stays_bound_to_the_body",
        "test_body_changed_after_indexing_is_not_the_selected_bytes",
        "test_naive_and_future_agency_timestamps_have_explicit_outcomes",
    ]
    assert all(item["before"]["passed"] is False and item["after"]["passed"] is True for item in report["cases"])
    assert sha256_file(DEMONSTRATION) == report["unchanged"]["demonstration_sha256"]
