"""Synthetic and contract tests for environmental vintage snapshots.

Clock injection in this file is synthetic. These tests do not download, do not
read the pinned archive, and do not fit a model.
"""
import json
from pathlib import Path
import time

import pytest

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_recovery import PARSER_VERSION, FetchResult, usgs_daily_url
from chrome_ai.environment_vintage_snapshot import (
    DEFAULT_REQUESTS,
    DEMONSTRATION_SCHEMA,
    EARLY_CUTOFF,
    FROZEN_RIDGE_SHA256,
    ISSUANCE_SHA256,
    PRESERVED_FEATURE_TABLE_SHA256,
    SNAPSHOT_VERSION,
    WEEK_END,
    WEEK_START,
    SnapshotError,
    _UtcClock,
    canonical,
    classify_timestamp,
    index_staging,
    main,
    parse_cutoff,
    publish_snapshot,
    publish_tree,
    seal_current_usgs_discharge_week,
    seal_version,
    select_inputs,
    snapshot_files,
    synthetic_failure_report,
    validate_real_demonstration,
    _synthetic_quality,
    _synthetic_seal,
    _one_request,
    _rewrite_seal,
)


ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_REPORT = ROOT / "research_results" / "environment_vintage_snapshot_synthetic_results.json"
DEMONSTRATION = ROOT / "research_results" / "environment_vintage_snapshot_demonstration.json"


def test_canonical_encoding_matches_the_cloud_capture_identity():
    from chrome_ai.cloud_source_archive import canonical as cloud_canonical

    sample = {"source_sha256": "abc", "station": USGS_SITE, "nested": {"b": 1, "a": None}}
    assert canonical(sample) == cloud_canonical(sample)


def test_cli_does_not_accept_a_backdated_clock():
    with pytest.raises(SystemExit):
        main(["seal-current-usgs-week", "--staging", "staging", "--clock", "2020-01-01T00:00:00+00:00"])
    with pytest.raises(SystemExit):
        main(["snapshot", "--cutoff", "2026-11-15T00:00:00+00:00", "--staging", "s", "--output", "o", "--as-of", "2020-01-01"])


def test_naive_cutoff_is_rejected(tmp_path):
    code = main([
        "snapshot",
        "--cutoff", "2026-11-15 00:00:00",
        "--staging", str(tmp_path / "staging"),
        "--output", str(tmp_path / "runs"),
    ])
    assert code == 2


def test_seal_refuses_to_backdate_the_archive_clock(tmp_path):
    with pytest.raises(SnapshotError, match="refusing_to_backdate_archive_seal"):
        _synthetic_seal(
            tmp_path,
            response_completed_utc="2026-05-02T00:00:00+00:00",
            clock=_UtcClock(now=lambda: parse_cutoff("2026-05-01T00:00:00+00:00")),
        )


def test_event_time_before_cutoff_is_unavailable_when_retrieval_is_after(tmp_path):
    _synthetic_seal(
        tmp_path,
        body=b"january-observation",
        quality_state=_synthetic_quality("15", "Provisional", "2026-01-15"),
        observation_start="2026-01-15",
        observation_end="2026-01-15",
        measured_dates=["2026-01-15"],
        response_completed_utc="2026-11-15T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-11-15T00:00:00+00:00")),
    )
    decision = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-06-01T00:00:00+00:00"))[0]
    assert decision["status"] == "unavailable"
    assert decision["reason"] == "response_completed_after_cutoff"
    assert decision["selected"] is None
    assert decision["usable_for_forecast_input"] is False


def test_older_revision_remains_selected_and_its_snapshot_is_not_rewritten(tmp_path):
    _synthetic_seal(
        tmp_path,
        body=b"old",
        quality_state=_synthetic_quality("10", "Provisional", "2026-01-01"),
        response_completed_utc="2026-02-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-02-01T00:00:00+00:00")),
    )
    cutoff = parse_cutoff("2026-02-01T00:00:00+00:00")
    first = select_inputs(index_staging(tmp_path), _one_request(), cutoff)[0]
    published = publish_snapshot(tmp_path / "runs", [first], cutoff=cutoff, requests=_one_request(), label="revision")
    manifest = Path(published["path"]) / "manifest.json"
    before = manifest.read_bytes()
    time.sleep(0.05)
    before_mtime = manifest.stat().st_mtime_ns
    replay = publish_snapshot(tmp_path / "runs", [first], cutoff=cutoff, requests=_one_request(), label="revision")
    assert replay["action"] == "unchanged"
    assert manifest.stat().st_mtime_ns == before_mtime

    _synthetic_seal(
        tmp_path,
        body=b"new",
        quality_state=_synthetic_quality("9", "Approved", "2026-01-01"),
        response_completed_utc="2026-03-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-03-01T00:00:00+00:00")),
    )
    still_old = select_inputs(index_staging(tmp_path), _one_request(), cutoff)[0]
    assert still_old["selected"]["quality_state"]["rows"][0]["value"] == "10"
    assert still_old["selected"]["quality_state"]["rows"][0]["approval_status"] == "Provisional"
    conflicted = publish_snapshot(tmp_path / "runs", [still_old], cutoff=cutoff, requests=_one_request(), label="revision")
    assert conflicted["action"] == "conflict"
    assert manifest.read_bytes() == before
    assert manifest.stat().st_mtime_ns == before_mtime
    later = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-03-01T00:00:00+00:00"))[0]
    assert later["status"] == "selected"
    assert later["selected"]["quality_state"]["rows"][0]["value"] == "9"
    assert later["selected"]["quality_state"]["rows"][0]["approval_status"] == "Approved"
    assert later["selected"]["synthetic"] is True
    assert later["agency_publication_time_used"] is False


def test_missing_and_ambiguous_timestamps_are_not_treated_as_utc(tmp_path):
    missing = tmp_path / "missing"
    _synthetic_seal(missing)
    _rewrite_seal(missing, response_completed_utc="")
    missing_decision = select_inputs(index_staging(missing), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert missing_decision["reason"] == "missing_response_timestamp"
    assert missing_decision["selected"] is None

    ambiguous = tmp_path / "ambiguous"
    _synthetic_seal(
        ambiguous,
        response_completed_utc="2026-04-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-04-01T00:00:00+00:00")),
    )
    _rewrite_seal(ambiguous, local_archive_available_utc="2026-04-01 00:00:00")
    ambiguous_decision = select_inputs(
        index_staging(ambiguous), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"),
    )[0]
    assert ambiguous_decision["reason"] == "ambiguous_timestamp"
    assert ambiguous_decision["selected"] is None
    kind, instant = classify_timestamp("2026-10-08 23:00:00")
    assert kind == "ambiguous" and instant is None


def test_hash_mismatch_and_incomplete_capture_drop_the_quality_payload(tmp_path):
    hashed = tmp_path / "hashed"
    _synthetic_seal(hashed, body=b"intact-body", quality_state=_synthetic_quality("4", "Approved", "2026-01-01"))
    next((hashed / "captures").glob("*/body.bin")).write_bytes(b"tampered-body")
    mismatch = select_inputs(index_staging(hashed), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert mismatch["reason"] == "hash_mismatch"
    assert mismatch["selected"] is None
    assert "quality_state" not in json.dumps(mismatch["candidates"])
    assert "approval_status" not in json.dumps(mismatch["candidates"])

    interrupted = tmp_path / "interrupted"
    _synthetic_seal(interrupted, body=b"half-written")
    next((interrupted / "captures").glob("*/body.bin")).unlink()
    incomplete = select_inputs(index_staging(interrupted), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert incomplete["reason"] == "incomplete_capture"
    assert incomplete["selected"] is None


def test_unit_station_and_sensor_mismatches_do_not_substitute(tmp_path):
    _synthetic_seal(tmp_path / "unit", unit_name="degrees_fahrenheit", body=b"fahrenheit")
    unit = select_inputs(index_staging(tmp_path / "unit"), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert unit["reason"] == "unit_mismatch"
    assert unit["selected"] is None

    _synthetic_seal(tmp_path / "station", station="USGS-99999999", body=b"other-station", quality_state=_synthetic_quality("99", "Approved", "2026-01-01"))
    station = select_inputs(index_staging(tmp_path / "station"), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert station["status"] == "missing"
    assert station["reason"] == "missing_capture"
    assert station["selected"] is None
    assert "99" not in json.dumps(station)

    estuary = DEFAULT_REQUESTS[6]
    _synthetic_seal(
        tmp_path / "sensor",
        family="coops",
        domain="estuary",
        station="9439040",
        parameter_code="water_temperature",
        parameter_name="estuary_water_temperature",
        statistic_id="hourly",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone_name="gmt",
        sensors=["E2"],
        observation_time_basis="timestamp",
        observation_end="2026-11-01T00:00:00+00:00",
        body=b"sensor-e2",
        quality_state={
            "agency_publication_time": None,
            "note": "synthetic_fixture",
            "parser_version": "synthetic-fixture/1",
            "rows": [{
                "approval_status": "Provisional",
                "date": "2026-11-01",
                "exclusion_reason": "",
                "qualifier": "",
                "record_status": "provisional",
                "time_series_id": "E2",
                "unit_name": "degrees_celsius",
                "usgs_last_modified": "",
                "value": "12",
            }],
        },
    )
    sensor = select_inputs(index_staging(tmp_path / "sensor"), (estuary,), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert sensor["reason"] == "sensor_mismatch"
    assert sensor["selected"] is None


def test_mixed_sensor_generation_is_not_spliced(tmp_path):
    _synthetic_seal(tmp_path, sensors=["E1-a", "E1-b"], body=b"mixed")
    decision = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
    assert decision["reason"] == "mixed_sensor_generation"
    assert decision["selected"] is None


def test_stale_observation_keeps_a_legitimate_zero(tmp_path):
    _synthetic_seal(
        tmp_path / "fresh",
        body=b"fresh-zero",
        quality_state=_synthetic_quality("0", "Approved", "2026-11-14"),
        observation_start="2026-11-14",
        observation_end="2026-11-14",
        measured_dates=["2026-11-14"],
        response_completed_utc="2026-11-14T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-11-14T00:00:00+00:00")),
    )
    fresh = select_inputs(
        index_staging(tmp_path / "fresh"),
        _one_request(),
        parse_cutoff("2026-11-15T00:00:00+00:00"),
        max_observation_age_days=14,
    )[0]
    assert fresh["status"] == "selected"
    assert fresh["legitimate_zero"] is True
    assert fresh["selected"]["quality_state"]["rows"][0]["value"] == "0"
    assert fresh["usable_for_forecast_input"] is True

    _synthetic_seal(
        tmp_path / "old",
        body=b"old-zero",
        quality_state=_synthetic_quality("0", "Approved", "2026-01-01"),
        response_completed_utc="2026-01-02T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-01-02T00:00:00+00:00")),
    )
    stale = select_inputs(
        index_staging(tmp_path / "old"),
        _one_request(),
        parse_cutoff("2026-11-15T00:00:00+00:00"),
        max_observation_age_days=14,
    )[0]
    assert stale["status"] == "stale"
    assert stale["reason"] == "stale_observation"
    assert stale["legitimate_zero"] is True
    assert stale["selected"]["quality_state"]["rows"][0]["value"] == "0"
    assert stale["usable_for_forecast_input"] is False


def test_late_arrival_uses_archive_time_rather_than_response_time(tmp_path):
    _synthetic_seal(
        tmp_path,
        body=b"late",
        response_completed_utc="2026-05-01T00:00:00+00:00",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-05-03T00:00:00+00:00")),
    )
    early = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-05-02T00:00:00+00:00"))[0]
    assert early["status"] == "unavailable"
    assert early["reason"] == "local_archive_available_after_cutoff"
    assert "response_completed_after_cutoff" not in early["reasons"]
    later = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-05-03T00:00:00+00:00"))[0]
    assert later["status"] == "selected"


def test_same_archive_time_with_different_bytes_is_a_conflict(tmp_path):
    stamp = "2026-06-01T00:00:00+00:00"
    _synthetic_seal(tmp_path, body=b"dup-a", response_completed_utc=stamp, clock=_UtcClock(now=lambda: parse_cutoff(stamp)))
    _synthetic_seal(
        tmp_path,
        body=b"dup-b",
        quality_state=_synthetic_quality("11", "Provisional", "2026-01-01"),
        response_completed_utc=stamp,
        clock=_UtcClock(now=lambda: parse_cutoff(stamp)),
    )
    decision = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff(stamp))[0]
    assert decision["status"] == "conflicted"
    assert decision["reason"] == "conflicted_duplicate"
    assert decision["selected"] is None


def test_replay_does_not_overwrite_and_a_different_payload_conflicts(tmp_path):
    payload = snapshot_files({"schema": "synthetic", "writer": "a"})
    other = snapshot_files({"schema": "synthetic", "writer": "b"})
    dest = tmp_path / "run"
    first = publish_tree(dest, payload)
    manifest = dest / "manifest.json"
    time.sleep(0.05)
    mtime = manifest.stat().st_mtime_ns
    replay = publish_tree(dest, payload)
    assert first["action"] == "created"
    assert replay["action"] == "unchanged"
    assert manifest.stat().st_mtime_ns == mtime
    conflicted = publish_tree(dest, other)
    assert conflicted["action"] == "conflict"
    assert manifest.read_bytes() == payload["manifest.json"]
    assert (dest / "seal.json").read_bytes() == payload["seal.json"]
    assert manifest.stat().st_mtime_ns == mtime


def test_concurrent_writers_leave_one_complete_payload(tmp_path):
    import threading

    left = snapshot_files({"schema": "synthetic", "writer": "left"})
    right = snapshot_files({"schema": "synthetic", "writer": "right"})
    dest = tmp_path / "run"
    barrier = threading.Barrier(2)
    results = []

    def run(payload):
        barrier.wait()
        results.append(publish_tree(dest, payload))

    threads = [threading.Thread(target=run, args=(left,)), threading.Thread(target=run, args=(right,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(item["action"] for item in results) == ["conflict", "created"]
    assert not list(tmp_path.glob(".partial-*"))
    surviving = (dest / "manifest.json").read_bytes()
    assert surviving in {left["manifest.json"], right["manifest.json"]}
    seal = json.loads((dest / "seal.json").read_text())
    assert seal["manifest_sha256"] == __import__("hashlib").sha256(surviving).hexdigest()


def test_domains_and_statistics_stay_separate(tmp_path):
    temperatures = {
        (item.domain, item.parameter_code)
        for item in DEFAULT_REQUESTS
        if item.parameter_code in {"00010", "water_temperature", "WTMP"}
    }
    assert temperatures == {
        ("river", "00010"),
        ("estuary", "water_temperature"),
        ("offshore", "WTMP"),
    }
    turbidity = {item.statistic_id for item in DEFAULT_REQUESTS if item.parameter_code == "63680"}
    assert turbidity == {"00001", "00002", "00003", "00008"}
    _synthetic_seal(tmp_path, body=b"discharge-only")
    decisions = select_inputs(index_staging(tmp_path), DEFAULT_REQUESTS, parse_cutoff("2026-12-01T00:00:00+00:00"))
    selected = [item for item in decisions if item["status"] == "selected"]
    assert len(selected) == 1
    assert selected[0]["parameter_code"] == "00060"
    assert selected[0]["statistic_id"] == "00003"
    assert all(item["parameter_code"] != "00060" or item["statistic_id"] == "00003" or item["status"] != "selected" for item in decisions)
    assert all(item["domain"] != "estuary" or item["status"] == "missing" for item in decisions)
    assert all(item["domain"] != "offshore" or item["status"] == "missing" for item in decisions)


def test_repeated_seal_of_the_same_body_does_not_move_the_archive_clock(tmp_path):
    first = _synthetic_seal(tmp_path, body=b"same-body")
    second = _synthetic_seal(
        tmp_path,
        body=b"same-body",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-12-01T00:00:00+00:00")),
    )
    assert second["action"] == "unchanged"
    assert second["capture_id"] == first["capture_id"]
    assert second["local_archive_available_utc"] == first["local_archive_available_utc"]
    assert len(list((tmp_path / "captures").glob("*"))) == 1


def _week_body(value: str = "0", approval: str = "Provisional") -> bytes:
    payload = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {
                "monitoring_location_id": USGS_SITE,
                "parameter_code": "00060",
                "statistic_id": "00003",
                "time": "2026-11-03",
                "value": value,
                "unit_of_measure": "ft^3/s",
                "approval_status": approval,
                "qualifier": None,
                "last_modified": "2026-11-04T00:00:00+00:00",
                "time_series_id": "series-1",
            },
        }],
        "links": [],
        "timeStamp": "2026-11-15T00:00:00Z",
        "numberReturned": 1,
    }
    return json.dumps(payload).encode("utf-8")


def test_synthetic_week_sealer_reuses_the_recovery_parser_and_does_not_refetch(tmp_path):
    calls = {"n": 0}
    url = usgs_daily_url(parameter_code="00060", statistic_id="00003", start=WEEK_START, end=WEEK_END)

    def read_once(target: str) -> FetchResult:
        calls["n"] += 1
        assert target == url
        return FetchResult(url=target, http_status=200, body=_week_body(), retrieved_utc="", attempts=1)

    clock = _UtcClock(now=lambda: parse_cutoff("2026-11-15T18:00:00+00:00"))
    first = seal_current_usgs_discharge_week(tmp_path, clock=clock, read_once=read_once, pause=lambda _seconds: None)
    second = seal_current_usgs_discharge_week(tmp_path, clock=clock, read_once=read_once, pause=lambda _seconds: None)
    assert calls["n"] == 1
    assert first["synthetic"] is True
    assert second["action"] == "unchanged"
    assert first["parser_version"] == PARSER_VERSION
    row = first["quality_state"]["rows"][0]
    assert row["value"] == "0"
    assert row["approval_status"] == "Provisional"
    assert row["record_status"] == "provisional"
    assert row["usgs_last_modified"] == "2026-11-04T00:00:00+00:00"
    assert first["agency_publication_time"] is None
    decision = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-11-15T18:00:00+00:00"))[0]
    assert decision["status"] == "selected"
    assert decision["legitimate_zero"] is True
    assert decision["selected"]["parser_version"] == PARSER_VERSION
    assert decision["forecast_time_availability_verified"] is False
    before = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-11-15T17:00:00+00:00"))[0]
    assert before["reason"] == "response_completed_after_cutoff"


def test_header_last_modified_is_not_an_agency_publication_time(tmp_path):
    seal = seal_version(
        tmp_path,
        body=b"header",
        family="usgs",
        domain="river",
        station=USGS_SITE,
        parameter_code="00060",
        parameter_name="discharge",
        statistic_id="00003",
        statistic_name="daily_mean",
        unit_name="cubic_feet_per_second",
        timezone_name="none_daily_calendar_date",
        sensors=["series-a"],
        quality_state=_synthetic_quality("3", "Provisional", "2026-01-01"),
        response_completed_utc="2026-11-01T00:00:00+00:00",
        source_url="https://synthetic.example/header",
        observation_start="2026-01-01",
        observation_end="2026-01-01",
        measured_dates=["2026-01-01"],
        observation_time_basis="usgs_daily_calendar_date",
        parser_version="synthetic-fixture/1",
        clock=_UtcClock(now=lambda: parse_cutoff("2026-11-01T00:00:00+00:00")),
        synthetic=True,
        header_last_modified="Fri, 10 Jul 2026 14:44:04 GMT",
        agency_publication_time="2026-10-08 23:00:00",
    )
    decision = select_inputs(index_staging(tmp_path), _one_request(), parse_cutoff("2026-11-01T00:00:00+00:00"))[0]
    assert seal["header_last_modified"] == "Fri, 10 Jul 2026 14:44:04 GMT"
    assert seal["header_last_modified_is_agency_publication_time"] is False
    assert seal["usgs_last_modified_is_agency_publication_time"] is False
    assert seal["agency_publication_time"] == "2026-10-08 23:00:00"
    assert decision["agency_publication_time_used"] is False
    assert decision["status"] == "unavailable"
    assert decision["reason"] == "ambiguous_agency_timestamp"
    assert decision["agency_timestamp_outcome"] == "ambiguous"
    assert decision["selected"] is None
    assert decision["usable_for_forecast_input"] is False


def test_synthetic_report_is_labeled_and_covers_the_failure_modes():
    report = synthetic_failure_report()
    assert report["synthetic"] is True
    assert report["clock_injection"] == "synthetic_only"
    assert report["model_inference_called"] is False
    names = {
        "event_before_cutoff_retrieval_after",
        "agency_revision",
        "missing_and_ambiguous_timestamps",
        "hash_mismatch_and_incomplete",
        "identity_mismatches",
        "stale_and_legitimate_zero",
        "late_arrival",
        "conflicted_duplicate",
        "replay_and_conflict",
        "concurrent_writers",
    }
    assert names <= set(report["scenarios"])
    assert report["scenarios"]["event_before_cutoff_retrieval_after"]["reason"] == "response_completed_after_cutoff"
    assert report["scenarios"]["agency_revision"]["older_value"] == "10"
    assert report["scenarios"]["agency_revision"]["later_value"] == "9"
    assert report["scenarios"]["agency_revision"]["immediate_replay"] == "unchanged"
    assert report["scenarios"]["agency_revision"]["revision_replay"] == "conflict"
    assert report["scenarios"]["agency_revision"]["older_manifest_keeps_provisional_value"] is True
    assert report["scenarios"]["missing_and_ambiguous_timestamps"]["missing_reason"] == "missing_response_timestamp"
    assert report["scenarios"]["missing_and_ambiguous_timestamps"]["ambiguous_reason"] == "ambiguous_timestamp"
    assert report["scenarios"]["hash_mismatch_and_incomplete"]["hash_selected"] is None
    assert report["scenarios"]["late_arrival"]["reason"] == "local_archive_available_after_cutoff"
    assert report["scenarios"]["conflicted_duplicate"]["status"] == "conflicted"
    assert report["scenarios"]["concurrent_writers"]["surviving_matches_one_writer"] is True
    assert report["scenarios"]["concurrent_writers"]["torn"] is False
    assert report["scenarios"]["stale_and_legitimate_zero"]["zero_value"] == "0"
    assert all(item["synthetic"] is True for item in report["scenarios"].values())


def test_committed_synthetic_report_matches_the_generator():
    assert json.loads(SYNTHETIC_REPORT.read_text()) == synthetic_failure_report()


def test_committed_real_demonstration_keeps_the_cutoff_contract():
    report = json.loads(DEMONSTRATION.read_text())
    validate_real_demonstration(report)
    assert report["schema"] == DEMONSTRATION_SCHEMA
    assert report["snapshot_version"] == SNAPSHOT_VERSION
    assert report["protected_hashes"]["preserved_feature_table"] == PRESERVED_FEATURE_TABLE_SHA256
    assert report["protected_hashes"]["ridge"] == FROZEN_RIDGE_SHA256
    for name, digest in ISSUANCE_SHA256.items():
        assert report["protected_hashes"][name] == digest
    early = report["cutoffs"]["before_retrieval"]
    assert early["cutoff"] == EARLY_CUTOFF
    assert all(item["status"] != "selected" for item in early["inputs"])
    late = report["cutoffs"]["at_new_seal"]["inputs"]
    chosen = next(item for item in late if item["status"] == "selected")
    assert chosen["unit_name"] == "cubic_feet_per_second"
    assert chosen["timezone"] == "none_daily_calendar_date"
    assert chosen["selected"]["source_sha256"] == report["sealed_capture"]["source_sha256"]
    assert report["local_hashes_are_remote_tamper_proof_storage"] is False


def test_snapshot_version_is_independent_of_the_recovery_parser():
    assert SNAPSHOT_VERSION != PARSER_VERSION
