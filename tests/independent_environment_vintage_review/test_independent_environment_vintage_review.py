"""Independent review of the environmental vintage selector at a pinned commit.

Expected selections come from ``oracle.py``. That module does not import
``select_inputs``. Production output is the observed result, not the oracle.

Eight tests state a repaired contract and fail on this commit. They are marked
``xfail(strict=True)``. A default pytest run counts them as expected failures.
``--runxfail`` runs them as real failures. They are not passing tests.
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

import pytest

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_recovery import FetchResult
from chrome_ai.environment_vintage_snapshot import (
    DEFAULT_REQUESTS,
    WEEK_END,
    WEEK_START,
    InputRequest,
    SnapshotError,
    _UtcClock,
    index_recovery,
    index_staging,
    main,
    publish_snapshot,
    publish_tree,
    seal_current_usgs_discharge_week,
    seal_version,
    select_inputs,
    snapshot_files,
)
from tests.independent_environment_vintage_review.oracle import (
    ExpectedSelection,
    parse_instant,
    select_expected,
)

ROOT = Path(__file__).resolve().parents[2]
DEMONSTRATION = ROOT / "research_results" / "environment_vintage_snapshot_demonstration.json"
SEAL_DIR = Path(
    "/Users/sambezzant/chrome-ai-worktrees/environment-vintage-snapshots"
    "/artifacts/environment_vintage_snapshots/captures"
    "/d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb"
)
RECOVERY = Path("/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery")
ESTUARY = Path("/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature")
PINNED = Path("/Users/sambezzant/chrome-ai/artifacts/environment")
EARLY = "2026-01-01T00:00:00+00:00"
MID = "2026-11-10T00:00:00+00:00"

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
ESTUARY_REQUEST = {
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
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(value: dict) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _pretty(payload) -> bytes:
    return (
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
    ).encode("utf-8")


def _capture_identity(seal: dict) -> dict:
    return {
        "local_archive_available_utc": seal.get("local_archive_available_utc"),
        "parameter_code": seal.get("parameter_code"),
        "response_completed_utc": seal.get("response_completed_utc"),
        "source_sha256": seal.get("source_sha256"),
        "station": seal.get("station"),
        "statistic_id": seal.get("statistic_id"),
        "synthetic": bool(seal.get("synthetic")),
    }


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
        "note": "independent_review_fixture",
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


def _fact(**kwargs) -> dict:
    return kwargs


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
    """Seal one fixture and return the facts the oracle is allowed to see."""
    sensors = list(sensors or [series])
    observation_end = day if observation_end is None else observation_end
    quality_state = _quality(value, approval, day, series=series, unit_name=unit_name)
    sealed = seal_version(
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
        source_url="https://synthetic.example/independent-review",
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
    derived = _sha256(_canonical(quality_state))
    return _fact(
        agency_publication_time=agency_publication_time,
        agency_revision_time=agency_revision_time,
        actual_body_sha256=body_sha,
        actual_derived_sha256=derived,
        approval=approval,
        archive_recorded=True,
        bound_approval=approval,
        bound_observation_end=observation_end,
        bound_parameter_name=parameter_name,
        bound_sensors=list(sensors),
        bound_timezone=timezone_name,
        bound_unit=unit_name,
        bound_value=value,
        capture_id=sealed["capture_id"],
        current_approval=approval,
        current_value=value,
        domain=domain,
        family=family,
        incomplete=False,
        local_archive_available_utc=archive,
        observation_end=observation_end,
        observation_time_basis=observation_basis,
        parameter_code=parameter_code,
        parameter_name=parameter_name,
        recorded_derived_sha256=derived,
        recorded_source_sha256=body_sha,
        response_completed_utc=response,
        sensors=list(sensors),
        station=station,
        statistic_id=statistic_id,
        synthetic=synthetic,
        timezone=timezone_name,
        unit_name=unit_name,
        value=value,
    )


def _capture_dirs(staging: Path) -> list[Path]:
    captures = staging / "captures"
    return sorted(
        item for item in captures.iterdir() if item.is_dir() and not item.name.startswith(".")
    )


def _one_capture(staging: Path) -> Path:
    found = _capture_dirs(staging)
    if len(found) != 1:
        raise AssertionError(f"expected one capture, found {[item.name for item in found]}")
    return found[0]


def _read_seal(directory: Path) -> dict:
    return json.loads((directory / "seal.json").read_text())


def _write_seal(directory: Path, seal: dict) -> Path:
    identity = _capture_identity(seal)
    seal["capture_id"] = _sha256(_canonical(identity))
    dest = directory.parent / seal["capture_id"]
    if dest != directory:
        directory.rename(dest)
        directory = dest
    (directory / "seal.json").write_bytes(_pretty(seal))
    return directory


def _patch(staging: Path, changes: dict, *, capture_id: str | None = None) -> Path:
    found = _capture_dirs(staging)
    if capture_id is None:
        directory = _one_capture(staging)
    else:
        directory = next(item for item in found if item.name == capture_id)
    seal = _read_seal(directory)
    seal.update(changes)
    return _write_seal(directory, seal)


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
    rows = selected["quality_state"]["rows"]
    return rows[0]["value"]


def _approval(decision: dict) -> str | None:
    selected = decision.get("selected")
    if not selected:
        return None
    return selected["quality_state"]["rows"][0]["approval_status"]


def _matches(actual: dict, expected: ExpectedSelection) -> None:
    assert actual["status"] == expected.status
    assert actual["reason"] == expected.reason
    assert _value(actual) == expected.value
    assert actual["usable_for_forecast_input"] is expected.usable
    if expected.value is not None:
        assert _approval(actual) == expected.approval
    if expected.synthetic is not None and actual.get("selected"):
        assert actual["selected"]["synthetic"] is expected.synthetic
    assert actual["approved_for_training"] is False
    assert actual["agency_publication_time_used"] is False


def _observed(actual: dict) -> str:
    return (
        f"status={actual['status']} reason={actual['reason']} value={_value(actual)} "
        f"usable={actual['usable_for_forecast_input']} reasons={actual['reasons']}"
    )


def _agency_outcome(decision: dict) -> str | None:
    labeled = decision.get("agency_timestamp_outcome")
    if labeled:
        return labeled
    reasons = set(decision.get("reasons") or [])
    if "ambiguous_agency_timestamp" in reasons:
        return "ambiguous"
    if "agency_publication_after_cutoff" in reasons or "agency_revision_after_cutoff" in reasons:
        return "after_cutoff"
    if "at_or_before_cutoff" in reasons:
        return "at_or_before_cutoff"
    return None


def test_review_hasher_matches_the_seal_identity_bytes(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"identity-body",
        value="10",
        approval="Provisional",
        response="2026-02-01T00:00:00+00:00",
        archive="2026-02-01T00:00:00+00:00",
    )
    directory = _one_capture(tmp_path)
    seal = _read_seal(directory)
    assert directory.name == fact["capture_id"]
    assert _sha256(_canonical(_capture_identity(seal))) == directory.name
    assert seal["derived_input_sha256"] == fact["recorded_derived_sha256"]
    assert seal["source_sha256"] == fact["recorded_source_sha256"]
    assert _file_sha(directory / "body.bin") == fact["actual_body_sha256"]


def test_product_requests_keep_discharge_and_estuary_identity():
    discharge = DEFAULT_REQUESTS[0]
    for key, value in DISCHARGE.items():
        assert getattr(discharge, key) == value
    estuary = DEFAULT_REQUESTS[6]
    for key, value in ESTUARY_REQUEST.items():
        assert getattr(estuary, key) == value
    assert DISCHARGE["parameter_code"] != ESTUARY_REQUEST["parameter_code"]
    assert DISCHARGE["unit_name"] != ESTUARY_REQUEST["unit_name"]


def test_cli_has_no_clock_flag_that_backdates_a_real_seal():
    with pytest.raises(SystemExit):
        main(["seal-current-usgs-week", "--staging", "staging", "--clock", "2020-01-01T00:00:00+00:00"])


def test_sealer_refuses_an_archive_clock_before_response_completion(tmp_path):
    with pytest.raises(SnapshotError) as caught:
        seal_series(
            tmp_path,
            body=b"backdated",
            value="10",
            approval="Provisional",
            response="2026-04-02T00:00:00+00:00",
            archive="2026-04-01T00:00:00+00:00",
        )
    assert "refusing_to_backdate_archive_seal" in str(caught.value)


def test_naive_cutoff_is_rejected(tmp_path):
    seal_series(
        tmp_path,
        body=b"cutoff-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    with pytest.raises(SnapshotError) as caught:
        select_inputs(index_staging(tmp_path), (_request(DISCHARGE),), _instant("2026-04-01T00:00:00+00:00").replace(tzinfo=None))
    assert "cutoff_timestamp_missing_or_ambiguous" in str(caught.value)


def test_retrieval_after_the_cutoff_stays_out_of_the_snapshot(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"january-observation",
        value="15",
        approval="Provisional",
        response="2026-11-15T00:00:00+00:00",
        archive="2026-11-15T00:00:00+00:00",
        day="2026-01-15",
    )
    when = "2026-06-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, expected)
    assert expected.reason == "response_completed_after_cutoff"
    assert actual["selected"] is None
    assert "15" not in json.dumps(actual["selected"])


def test_archive_after_the_cutoff_stays_out_even_if_the_response_is_earlier(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"late-archive",
        value="15",
        approval="Provisional",
        response="2026-05-01T00:00:00+00:00",
        archive="2026-05-03T00:00:00+00:00",
    )
    early = "2026-05-02T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, early)
    actual = _decide(tmp_path, DISCHARGE, early)
    _matches(actual, expected)
    assert expected.reason == "local_archive_available_after_cutoff"
    assert "response_completed_after_cutoff" not in actual["reasons"]
    later = _decide(tmp_path, DISCHARGE, "2026-05-03T00:00:00+00:00")
    _matches(later, _expect([fact], DISCHARGE, "2026-05-03T00:00:00+00:00"))


def test_missing_and_naive_clocks_are_not_read_as_utc(tmp_path):
    missing_root = tmp_path / "missing"
    seal_series(
        missing_root,
        body=b"missing-clock",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    _patch(missing_root, {"response_completed_utc": ""})
    missing = _decide(missing_root, DISCHARGE, "2026-12-01T00:00:00+00:00")
    missing_fact = seal_series(
        tmp_path / "unused-missing",
        body=b"missing-clock",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    missing_fact["response_completed_utc"] = ""
    _matches(missing, _expect([missing_fact], DISCHARGE, "2026-12-01T00:00:00+00:00"))
    assert missing["reason"] == "missing_response_timestamp"

    ambiguous_root = tmp_path / "ambiguous"
    ambiguous_fact = seal_series(
        ambiguous_root,
        body=b"naive-clock",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    _patch(ambiguous_root, {"local_archive_available_utc": "2026-04-01 00:00:00"})
    ambiguous_fact["local_archive_available_utc"] = "2026-04-01 00:00:00"
    ambiguous = _decide(ambiguous_root, DISCHARGE, "2026-12-01T00:00:00+00:00")
    _matches(ambiguous, _expect([ambiguous_fact], DISCHARGE, "2026-12-01T00:00:00+00:00"))
    assert ambiguous["reason"] == "ambiguous_timestamp"
    kind, instant = parse_instant("2026-10-08 23:00:00")
    assert kind == "ambiguous" and instant is None


def test_selected_row_keeps_event_agency_response_archive_and_cutoff_apart(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"distinct-clocks",
        value="10",
        approval="Provisional",
        response="2026-03-02T00:00:00+00:00",
        archive="2026-03-04T00:00:00+00:00",
        day="2026-03-01",
        agency_publication_time="2026-03-03T00:00:00+00:00",
        agency_revision_time="2026-03-03T01:00:00+00:00",
    )
    when = "2026-03-05T00:00:00+00:00"
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, _expect([fact], DISCHARGE, when))
    selected = actual["selected"]
    clocks = {
        "event": selected["observation_end"],
        "agency_publication": selected["agency_publication_time"],
        "agency_revision": selected["agency_revision_time"],
        "response": selected["response_completed_utc"],
        "archive": selected["local_archive_available_utc"],
        "cutoff": actual["cutoff"],
    }
    assert len(set(clocks.values())) == len(clocks)
    assert actual["agency_publication_time_used"] is False
    assert selected["header_last_modified_is_agency_publication_time"] is False
    assert selected["usgs_last_modified_is_agency_publication_time"] is False
    assert selected["request_start_recorded"] is False


def test_previously_sealed_snapshot_keeps_the_older_revision(tmp_path):
    older = seal_series(
        tmp_path,
        body=b"revision-old",
        value="10",
        approval="Provisional",
        response="2026-02-01T00:00:00+00:00",
        archive="2026-02-01T00:00:00+00:00",
        agency_revision_time="2026-02-01T00:00:00+00:00",
    )
    when = "2026-02-01T00:00:00+00:00"
    first = _decide(tmp_path, DISCHARGE, when)
    _matches(first, _expect([older], DISCHARGE, when))
    published = publish_snapshot(
        tmp_path / "runs",
        [first],
        cutoff=_instant(when),
        requests=(_request(DISCHARGE),),
        label="revision",
    )
    manifest = Path(published["path"]) / "manifest.json"
    before = manifest.read_bytes()
    time.sleep(0.05)
    stamp = manifest.stat().st_mtime_ns
    newer = seal_series(
        tmp_path,
        body=b"revision-new",
        value="9",
        approval="Approved",
        response="2026-03-01T00:00:00+00:00",
        archive="2026-03-01T00:00:00+00:00",
        agency_revision_time="2026-03-01T00:00:00+00:00",
    )
    republished = publish_snapshot(
        tmp_path / "runs",
        [_decide(tmp_path, DISCHARGE, when)],
        cutoff=_instant(when),
        requests=(_request(DISCHARGE),),
        label="revision",
    )
    assert republished["action"] == "conflict"
    assert manifest.read_bytes() == before
    assert manifest.stat().st_mtime_ns == stamp
    stored = json.loads(before)
    assert stored["inputs"][0]["selected"]["quality_state"]["rows"][0]["value"] == "10"
    assert stored["inputs"][0]["selected"]["quality_state"]["rows"][0]["approval_status"] == "Provisional"
    assert '"value": "9"' not in before.decode()
    later = "2026-03-01T00:00:00+00:00"
    revised = _decide(tmp_path, DISCHARGE, later)
    _matches(revised, _expect([older, newer], DISCHARGE, later))
    assert _value(revised) == "9"
    assert _approval(revised) == "Approved"


def test_out_of_order_arrival_follows_archive_time_and_keeps_the_winner_qc(tmp_path):
    approved = seal_series(
        tmp_path,
        body=b"approved-first-archive",
        value="9",
        approval="Approved",
        response="2026-03-15T00:00:00+00:00",
        archive="2026-03-15T00:00:00+00:00",
        agency_revision_time="2026-03-01T00:00:00+00:00",
    )
    provisional = seal_series(
        tmp_path,
        body=b"provisional-later-archive",
        value="10",
        approval="Provisional",
        response="2026-03-31T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        agency_revision_time="2026-02-01T00:00:00+00:00",
    )
    when = "2026-05-01T00:00:00+00:00"
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, _expect([approved, provisional], DISCHARGE, when))
    selected = actual["selected"]
    assert selected["agency_revision_time"] == "2026-02-01T00:00:00+00:00"
    assert selected["local_archive_available_utc"] == "2026-04-01T00:00:00+00:00"
    assert selected["response_completed_utc"] == "2026-03-31T00:00:00+00:00"
    assert selected["observation_end"] == "2026-01-01"
    assert len({
        selected["agency_revision_time"],
        selected["local_archive_available_utc"],
        selected["response_completed_utc"],
        selected["observation_end"],
        actual["cutoff"],
    }) == 5
    assert len(actual["candidates"]) == 2


def test_same_archive_instant_with_different_bytes_conflicts(tmp_path):
    stamp = "2026-06-01T00:00:00+00:00"
    left = seal_series(
        tmp_path,
        body=b"dup-a",
        value="10",
        approval="Provisional",
        response=stamp,
        archive=stamp,
    )
    right = seal_series(
        tmp_path,
        body=b"dup-b",
        value="11",
        approval="Approved",
        response=stamp,
        archive=stamp,
    )
    actual = _decide(tmp_path, DISCHARGE, stamp)
    _matches(actual, _expect([left, right], DISCHARGE, stamp))
    assert actual["selected"] is None
    assert "10" not in json.dumps(actual.get("selected"))
    assert "11" not in json.dumps(actual.get("selected"))


def test_matching_dates_do_not_accept_another_station_parameter_statistic_or_unit(tmp_path):
    discharge = seal_series(
        tmp_path,
        body=b"real-discharge",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    other_station = seal_series(
        tmp_path,
        body=b"other-station",
        value="99",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        station="USGS-99999999",
    )
    turbidity = seal_series(
        tmp_path,
        body=b"turbidity-max",
        value="4.2",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        parameter_code="63680",
        parameter_name="turbidity",
        statistic_id="00001",
        statistic_name="daily_maximum",
        unit_name="FNU",
    )
    fahrenheit = seal_series(
        tmp_path,
        body=b"fahrenheit-body",
        value="32",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        unit_name="degrees_fahrenheit",
    )
    when = "2026-04-02T00:00:00+00:00"
    facts = [discharge, other_station, turbidity, fahrenheit]
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, _expect(facts, DISCHARGE, when))
    rendered = json.dumps(actual["selected"])
    assert _value(actual) == "10"
    assert "99" not in rendered
    assert "4.2" not in rendered
    assert "32" not in rendered


def test_honest_sensor_mismatch_is_not_accepted(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"sensor-e2",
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
    actual = _decide(tmp_path, ESTUARY_REQUEST, when)
    _matches(actual, _expect([fact], ESTUARY_REQUEST, when))
    assert actual["reason"] == "sensor_mismatch"
    assert actual["selected"] is None


def test_mixed_sensors_are_not_spliced(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"mixed-sensors",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
        sensors=["E1-a", "E1-b"],
    )
    actual = _decide(tmp_path, DISCHARGE, "2026-05-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-05-01T00:00:00+00:00"))
    assert actual["reason"] == "mixed_sensor_generation"


def test_legitimate_zero_stays_zero_and_stale_zero_is_not_usable(tmp_path):
    fresh = seal_series(
        tmp_path / "fresh",
        body=b"fresh-zero",
        value="0",
        approval="Approved",
        response="2026-11-14T00:00:00+00:00",
        archive="2026-11-14T00:00:00+00:00",
        day="2026-11-14",
    )
    fresh_decision = _decide(tmp_path / "fresh", DISCHARGE, "2026-11-15T00:00:00+00:00", max_age=14)
    _matches(fresh_decision, _expect([fresh], DISCHARGE, "2026-11-15T00:00:00+00:00", max_age=14))
    assert fresh_decision["legitimate_zero"] is True
    assert fresh_decision["usable_for_forecast_input"] is True

    old = seal_series(
        tmp_path / "old",
        body=b"old-zero",
        value="0",
        approval="Approved",
        response="2026-01-02T00:00:00+00:00",
        archive="2026-01-02T00:00:00+00:00",
        day="2026-01-01",
    )
    stale = _decide(tmp_path / "old", DISCHARGE, "2026-11-15T00:00:00+00:00", max_age=14)
    _matches(stale, _expect([old], DISCHARGE, "2026-11-15T00:00:00+00:00", max_age=14))
    assert stale["status"] == "stale"
    assert stale["legitimate_zero"] is True
    assert _value(stale) == "0"
    assert stale["usable_for_forecast_input"] is False


def test_body_tamper_before_indexing_drops_the_quality_payload(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"intact-body",
        value="4",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    body = _one_capture(tmp_path) / "body.bin"
    body.write_bytes(b"tampered-body")
    fact["actual_body_sha256"] = _sha256(b"tampered-body")
    actual = _decide(tmp_path, DISCHARGE, "2026-12-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-12-01T00:00:00+00:00"))
    assert actual["reason"] == "hash_mismatch"
    rendered = json.dumps(actual["candidates"])
    assert "quality_state" not in rendered
    assert "approval_status" not in rendered


def test_deleted_body_is_an_incomplete_capture(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"half-written",
        value="4",
        approval="Approved",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    (_one_capture(tmp_path) / "body.bin").unlink()
    fact["incomplete"] = True
    actual = _decide(tmp_path, DISCHARGE, "2026-12-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-12-01T00:00:00+00:00"))
    assert actual["reason"] == "incomplete_capture"
    assert actual["selected"] is None


def test_partial_directory_is_not_a_selected_snapshot(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"complete-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    partial = tmp_path / "captures" / ".partial-review-interrupted"
    partial.mkdir()
    (partial / "body.bin").write_bytes(b"interrupted-body-777777")
    (partial / "seal.json").write_text('{"value":"777777","station":"USGS-14246900"}')
    actual = _decide(tmp_path, DISCHARGE, "2026-05-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-05-01T00:00:00+00:00"))
    assert "777777" not in json.dumps(actual)
    assert partial.is_dir()
    assert (partial / "body.bin").read_bytes() == b"interrupted-body-777777"


def test_quality_edit_without_a_matching_derived_hash_is_rejected(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"quality-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    directory = _one_capture(tmp_path)
    seal = _read_seal(directory)
    seal["quality_state"]["rows"][0]["value"] = "9"
    seal["quality_state"]["rows"][0]["approval_status"] = "Approved"
    (directory / "seal.json").write_bytes(_pretty(seal))
    fact["current_value"] = "9"
    fact["current_approval"] = "Approved"
    fact["actual_derived_sha256"] = _sha256(_canonical(seal["quality_state"]))
    actual = _decide(tmp_path, DISCHARGE, "2026-05-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-05-01T00:00:00+00:00"))
    assert actual["reason"] == "hash_mismatch"
    assert actual["selected"] is None


def test_newer_capture_after_the_cutoff_does_not_count_as_fallback(tmp_path):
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
    actual = _decide(tmp_path, DISCHARGE, when)
    _matches(actual, _expect([older, newer], DISCHARGE, when))
    assert _value(actual) == "10"
    assert actual["reason"] == "selected"


def test_replay_returns_the_sealed_hash_rather_than_the_newest_file(tmp_path):
    older = seal_series(
        tmp_path,
        body=b"sealed-first",
        value="10",
        approval="Provisional",
        response="2026-02-01T00:00:00+00:00",
        archive="2026-02-01T00:00:00+00:00",
    )
    when = "2026-02-15T00:00:00+00:00"
    first = _decide(tmp_path, DISCHARGE, when)
    _matches(first, _expect([older], DISCHARGE, when))
    published = publish_snapshot(
        tmp_path / "runs",
        [first],
        cutoff=_instant(when),
        requests=(_request(DISCHARGE),),
        label="replay",
    )
    manifest_path = Path(published["path"]) / "manifest.json"
    sealed_bytes = manifest_path.read_bytes()
    seal_bytes = (manifest_path.parent / "seal.json").read_bytes()
    recorded = json.loads(seal_bytes)
    assert recorded["manifest_sha256"] == _sha256(sealed_bytes)
    seal_series(
        tmp_path,
        body=b"newest-file",
        value="9",
        approval="Approved",
        response="2026-02-10T00:00:00+00:00",
        archive="2026-02-10T00:00:00+00:00",
    )
    rerun = _decide(tmp_path, DISCHARGE, when)
    assert _value(rerun) == "9"
    conflicted = publish_snapshot(
        tmp_path / "runs",
        [rerun],
        cutoff=_instant(when),
        requests=(_request(DISCHARGE),),
        label="replay",
    )
    assert conflicted["action"] == "conflict"
    assert manifest_path.read_bytes() == sealed_bytes
    stored = json.loads(sealed_bytes)
    assert stored["inputs"][0]["selected"]["quality_state"]["rows"][0]["value"] == "10"
    assert stored["inputs"][0]["selected"]["source_sha256"] == older["recorded_source_sha256"]
    assert "newest-file" not in sealed_bytes.decode()


def test_repeated_publish_does_not_rewrite_a_sealed_run(tmp_path):
    payload = snapshot_files({"schema": "independent-review", "writer": "same"})
    dest = tmp_path / "run"
    first = publish_tree(dest, payload)
    manifest = dest / "manifest.json"
    time.sleep(0.05)
    stamp = manifest.stat().st_mtime_ns
    again = [publish_tree(dest, payload) for _ in range(3)]
    assert first["action"] == "created"
    assert [item["action"] for item in again] == ["unchanged", "unchanged", "unchanged"]
    assert manifest.read_bytes() == payload["manifest.json"]
    assert (dest / "seal.json").read_bytes() == payload["seal.json"]
    assert manifest.stat().st_mtime_ns == stamp
    assert json.loads((dest / "seal.json").read_text())["manifest_sha256"] == _sha256(payload["manifest.json"])


def test_same_body_reseal_does_not_move_the_archive_clock(tmp_path):
    first = seal_series(
        tmp_path,
        body=b"same-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    second = seal_series(
        tmp_path,
        body=b"same-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-05-01T00:00:00+00:00",
    )
    assert second["capture_id"] == first["capture_id"]
    assert len(_capture_dirs(tmp_path)) == 1
    seal = _read_seal(_one_capture(tmp_path))
    assert seal["local_archive_available_utc"] == "2026-04-01T00:00:00+00:00"
    early = _decide(tmp_path, DISCHARGE, "2026-04-15T00:00:00+00:00")
    _matches(early, _expect([first], DISCHARGE, "2026-04-15T00:00:00+00:00"))


def test_copying_a_seal_into_a_new_directory_does_not_invent_an_archive_time(tmp_path):
    source = tmp_path / "source"
    fact = seal_series(
        source,
        body=b"imported-body",
        value="10",
        approval="Provisional",
        response="2026-05-01T00:00:00+00:00",
        archive="2026-05-03T00:00:00+00:00",
    )
    imported = tmp_path / "imported"
    imported.mkdir()
    target = imported / "captures"
    os.makedirs(target, exist_ok=True)
    original = _one_capture(source)
    copied = target / original.name
    os.makedirs(copied)
    for item in original.iterdir():
        (copied / item.name).write_bytes(item.read_bytes())
        os.utime(copied / item.name, (time.time() - 10_000_000, time.time() - 10_000_000))
    os.utime(copied, (time.time() - 10_000_000, time.time() - 10_000_000))
    copied_seal = _read_seal(copied)
    assert copied_seal["local_archive_available_utc"] == "2026-05-03T00:00:00+00:00"
    assert copied_seal["response_completed_utc"] == "2026-05-01T00:00:00+00:00"
    assert copied_seal["synthetic"] is True
    actual = _decide(imported, DISCHARGE, "2026-05-02T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-05-02T00:00:00+00:00"))
    assert actual["reason"] == "local_archive_available_after_cutoff"
    assert actual["candidates"][0]["local_archive_available_utc"] == "2026-05-03T00:00:00+00:00"
    assert actual["candidates"][0]["synthetic"] is True


def test_injected_clock_on_the_week_sealer_stays_synthetic(tmp_path, monkeypatch):
    calls = {"n": 0}

    def read_once(target: str) -> FetchResult:
        calls["n"] += 1
        payload = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {
                    "monitoring_location_id": USGS_SITE,
                    "parameter_code": "00060",
                    "statistic_id": "00003",
                    "time": "2026-11-03",
                    "value": "140000",
                    "unit_of_measure": "ft^3/s",
                    "approval_status": "Provisional",
                    "qualifier": None,
                    "last_modified": "2026-11-04T00:00:00+00:00",
                    "time_series_id": "series-1",
                },
            }],
            "links": [],
            "timeStamp": "2026-11-15T00:00:00Z",
            "numberReturned": 1,
        }
        return FetchResult(
            url=target,
            http_status=200,
            body=json.dumps(payload).encode("utf-8"),
            retrieved_utc="",
            attempts=1,
        )

    def fail_open(*args, **kwargs):
        raise AssertionError("week sealer opened a network socket")

    monkeypatch.setattr("chrome_ai.environment_recovery._read_official", fail_open)
    clock = _clock("2026-11-15T18:00:00+00:00")
    sealed = seal_current_usgs_discharge_week(
        tmp_path,
        clock=clock,
        read_once=read_once,
        pause=lambda _seconds: None,
    )
    assert calls["n"] == 1
    assert sealed["synthetic"] is True
    assert sealed["agency_publication_time"] is None
    decision = _decide(tmp_path, DISCHARGE, "2026-11-15T18:00:00+00:00")
    assert decision["status"] == "selected"
    assert decision["selected"]["synthetic"] is True
    assert _value(decision) == "140000"
    assert decision["selected"]["usgs_last_modified_is_agency_publication_time"] is False
    before = _decide(tmp_path, DISCHARGE, "2026-11-15T17:00:00+00:00")
    assert before["selected"] is None
    assert before["reason"] == "response_completed_after_cutoff"


def test_selection_does_not_fetch(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("selection called the network")

    monkeypatch.setattr("chrome_ai.environment_vintage_snapshot.public_fetch", boom)
    fact = seal_series(
        tmp_path,
        body=b"local-only",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    actual = _decide(tmp_path, DISCHARGE, "2026-04-02T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-04-02T00:00:00+00:00"))


def test_http_404_marker_is_not_a_zero_observation(tmp_path):
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    (marker_dir / "missing_series.json").write_text(json.dumps({
        "http_status": 404,
        "key": "missing_series",
        "retrieved_utc": "2026-04-01T00:00:00+00:00",
        "status": "absent",
    }))
    _versions, absences, _notes = index_recovery(tmp_path)
    assert absences == [{
        "http_status": 404,
        "key": "missing_series",
        "note": "http_404_is_not_proof_the_observation_never_existed",
        "response_completed_utc": "2026-04-01T00:00:00+00:00",
        "status": "absent",
    }]
    decision = select_inputs(index_staging(tmp_path), (_request(DISCHARGE),), _instant("2026-05-01T00:00:00+00:00"))[0]
    assert decision["status"] == "missing"
    assert decision["selected"] is None
    assert decision["reason"] == "missing_capture"


def _run_process(script: str, args: list[str], result_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.Popen(
        [sys.executable, "-c", script, *args],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_concurrent_processes_publish_one_complete_run(tmp_path):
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
        published = publish_tree(Path(dest), snapshot_files({"schema": "independent-review", "writer": writer}))
        Path(result).write_text(json.dumps({"action": published["action"], "reason": published["reason"]}))
        """
    )
    left_result = tmp_path / "left.json"
    right_result = tmp_path / "right.json"
    left = _run_process(script, [str(ready), str(dest), "left", str(left_result)], left_result)
    right = _run_process(script, [str(ready), str(dest), "right", str(right_result)], right_result)
    time.sleep(0.2)
    ready.write_text(str(time.time() + 0.3))
    left_code = left.wait(timeout=30)
    right_code = right.wait(timeout=30)
    left_err = left.stderr.read()
    right_err = right.stderr.read()
    assert left_code == 0, left_err
    assert right_code == 0, right_err
    actions = sorted(json.loads(path.read_text())["action"] for path in (left_result, right_result))
    assert actions == ["conflict", "created"]
    assert list(tmp_path.glob(".partial-*")) == []
    manifest = (dest / "manifest.json").read_bytes()
    payloads = {
        snapshot_files({"schema": "independent-review", "writer": "left"})["manifest.json"],
        snapshot_files({"schema": "independent-review", "writer": "right"})["manifest.json"],
    }
    assert manifest in payloads
    seal = json.loads((dest / "seal.json").read_text())
    assert seal["manifest_sha256"] == _sha256(manifest)
    assert (dest / "seal.json").is_file()
    assert b"left" in manifest or b"right" in manifest
    assert not (b'"writer":"left"' in manifest and b'"writer":"right"' in manifest)


def test_concurrent_processes_seal_distinct_bodies_without_a_partial_winner(tmp_path):
    staging = tmp_path / "staging"
    ready = tmp_path / "ready"
    script = textwrap.dedent(
        """
        import json, sys, time
        from pathlib import Path
        from chrome_ai.environment_vintage_snapshot import _UtcClock, seal_version
        ready, staging, body, result = sys.argv[1:]
        deadline = time.time() + 30
        while not Path(ready).exists():
            if time.time() > deadline:
                raise SystemExit(2)
            time.sleep(0.005)
        start = float(Path(ready).read_text())
        while time.time() < start:
            time.sleep(0.001)
        instant = __import__("datetime").datetime.fromisoformat("2026-04-01T00:00:00+00:00")
        quality = {
            "agency_publication_time": None,
            "note": "independent_review_fixture",
            "parser_version": "independent-review-fixture/1",
            "rows": [{
                "approval_status": "Provisional",
                "date": "2026-01-01",
                "exclusion_reason": "",
                "qualifier": "",
                "record_status": "provisional",
                "time_series_id": "series-a",
                "unit_name": "cubic_feet_per_second",
                "usgs_last_modified": "",
                "value": body,
            }],
        }
        sealed = seal_version(
            Path(staging),
            body=body.encode(),
            family="usgs",
            domain="river",
            station="USGS-14246900",
            parameter_code="00060",
            parameter_name="discharge",
            statistic_id="00003",
            statistic_name="daily_mean",
            unit_name="cubic_feet_per_second",
            timezone_name="none_daily_calendar_date",
            sensors=["series-a"],
            quality_state=quality,
            response_completed_utc="2026-04-01T00:00:00+00:00",
            source_url="https://synthetic.example/independent-review",
            observation_start="2026-01-01",
            observation_end="2026-01-01",
            measured_dates=["2026-01-01"],
            observation_time_basis="usgs_daily_calendar_date",
            parser_version="independent-review-fixture/1",
            clock=_UtcClock(now=lambda instant=instant: instant),
            synthetic=True,
        )
        Path(result).write_text(json.dumps({"action": sealed["action"], "capture_id": sealed["capture_id"]}))
        """
    )
    left_result = tmp_path / "left.json"
    right_result = tmp_path / "right.json"
    left = _run_process(script, [str(ready), str(staging), "body-left", str(left_result)], left_result)
    right = _run_process(script, [str(ready), str(staging), "body-right", str(right_result)], right_result)
    time.sleep(0.2)
    ready.write_text(str(time.time() + 0.3))
    assert left.wait(timeout=30) == 0, left.stderr.read()
    assert right.wait(timeout=30) == 0, right.stderr.read()
    directories = _capture_dirs(staging)
    assert len(directories) == 2
    assert list((staging / "captures").glob(".partial-*")) == []
    bodies = {(item / "body.bin").read_bytes() for item in directories}
    assert bodies == {b"body-left", b"body-right"}
    for directory in directories:
        seal = _read_seal(directory)
        assert directory.name == seal["capture_id"]
        assert _file_sha(directory / "body.bin") == seal["source_sha256"]
        assert seal["synthetic"] is True


def test_interrupted_process_does_not_promote_a_partial_capture(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"already-sealed",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    script = textwrap.dedent(
        """
        import os, sys, time
        from pathlib import Path
        staging = Path(sys.argv[1])
        partial = staging / "captures" / f".partial-{os.getpid()}-killed"
        partial.mkdir()
        (partial / "body.bin").write_bytes(b"killed-before-rename-777777")
        (partial / "seal.json").write_text('{"value":"777777"}')
        print("READY", flush=True)
        time.sleep(60)
        """
    )
    proc = _run_process(script, [str(tmp_path)], tmp_path / "unused")
    deadline = time.time() + 30
    assert proc.stdout is not None
    while time.time() < deadline:
        line = proc.stdout.readline()
        if "READY" in line:
            break
    else:
        proc.kill()
        raise AssertionError(proc.stderr.read() if proc.stderr else "writer did not start")
    proc.terminate()
    proc.wait(timeout=10)
    partials = list((tmp_path / "captures").glob(".partial-*"))
    assert len(partials) == 1
    assert (partials[0] / "body.bin").read_bytes() == b"killed-before-rename-777777"
    actual = _decide(tmp_path, DISCHARGE, "2026-05-01T00:00:00+00:00")
    _matches(actual, _expect([fact], DISCHARGE, "2026-05-01T00:00:00+00:00"))
    assert "777777" not in json.dumps(actual)
    assert _value(actual) == "10"


@pytest.mark.xfail(
    strict=True,
    reason="A consistent capture id whose archive time is before response completion is selected.",
)
def test_contradictory_archive_before_response_is_not_selected(tmp_path):
    seal_series(
        tmp_path,
        body=b"contradictory-clocks",
        value="10",
        approval="Provisional",
        response="2026-04-02T00:00:00+00:00",
        archive="2026-04-02T00:00:00+00:00",
    )
    _patch(tmp_path, {"local_archive_available_utc": "2026-04-01T00:00:00+00:00"})
    fact = seal_series(
        tmp_path / "oracle-only",
        body=b"contradictory-clocks",
        value="10",
        approval="Provisional",
        response="2026-04-02T00:00:00+00:00",
        archive="2026-04-02T00:00:00+00:00",
    )
    fact["local_archive_available_utc"] = "2026-04-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, "2026-04-03T00:00:00+00:00")
    actual = _decide(tmp_path, DISCHARGE, "2026-04-03T00:00:00+00:00")
    assert actual["reason"] != "incomplete_capture"
    assert expected.reason == "contradictory_timestamps"
    assert actual["status"] == "unavailable" and actual["reason"] == "contradictory_timestamps" and actual["selected"] is None, _observed(actual)


@pytest.mark.xfail(
    strict=True,
    reason="A newer tampered revision falls back to the older value with reason selected.",
)
def test_ineligible_newer_revision_is_not_a_silent_older_selection(tmp_path):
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
    newer_dir = next(item for item in _capture_dirs(tmp_path) if item.name == newer["capture_id"])
    (newer_dir / "body.bin").write_bytes(b"newer-tampered")
    newer["actual_body_sha256"] = _sha256(b"newer-tampered")
    expected = _expect([older, newer], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    assert expected.reason == "older_version_selected_newer_ineligible"
    assert expected.value is None
    assert not (actual["status"] == "selected" and actual["reason"] == "selected"), _observed(actual)
    assert actual["selected"] is None or actual["reason"] == "older_version_selected_newer_ineligible"


@pytest.mark.xfail(
    strict=True,
    reason="Editing unit_name in seal.json, outside the capture hash, makes a mismatched series selected.",
)
def test_relabeled_unit_is_not_accepted_because_the_dates_match(tmp_path):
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
    _patch(tmp_path, {"unit_name": "cubic_feet_per_second"})
    fact["unit_name"] = "cubic_feet_per_second"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    assert actual["selected"] is None and _value(actual) is None, _observed(actual)


@pytest.mark.xfail(
    strict=True,
    reason="Editing sensors in seal.json, outside the capture hash, makes a mismatched sensor selected.",
)
def test_relabeled_sensor_is_not_accepted_because_the_dates_match(tmp_path):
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
    before = _decide(tmp_path, ESTUARY_REQUEST, when)
    _matches(before, _expect([fact], ESTUARY_REQUEST, when))
    assert before["reason"] == "sensor_mismatch"
    seal = _read_seal(_one_capture(tmp_path))
    seal["sensors"] = ["E1"]
    _write_seal(_one_capture(tmp_path), seal)
    fact["sensors"] = ["E1"]
    expected = _expect([fact], ESTUARY_REQUEST, when)
    actual = _decide(tmp_path, ESTUARY_REQUEST, when)
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    assert actual["selected"] is None and _value(actual) is None, _observed(actual)


@pytest.mark.xfail(
    strict=True,
    reason="Editing observation_end outside the capture hash clears staleness.",
)
def test_observation_end_edit_does_not_clear_staleness(tmp_path):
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
    _patch(tmp_path, {"observation_end": "2026-11-14", "measured_dates": ["2026-11-14"]})
    fact["observation_end"] = "2026-11-14"
    expected = _expect([fact], DISCHARGE, when, max_age=14)
    actual = _decide(tmp_path, DISCHARGE, when, max_age=14)
    assert expected.status in {"stale", "unavailable"}
    assert expected.usable is False
    assert actual["status"] in {"stale", "unavailable"} and actual["usable_for_forecast_input"] is False, _observed(actual)
    if actual.get("selected") is not None:
        assert actual["selected"]["observation_end"] == "2026-01-01"


@pytest.mark.xfail(
    strict=True,
    reason="Updating quality_state and derived_input_sha256 together selects rows that were not parsed from the body.",
)
def test_quality_rewrite_with_a_new_derived_hash_stays_bound_to_the_body(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"original-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    directory = _one_capture(tmp_path)
    seal = _read_seal(directory)
    seal["quality_state"]["rows"][0]["value"] = "999"
    seal["quality_state"]["rows"][0]["approval_status"] = "Approved"
    seal["quality_state"]["rows"][0]["record_status"] = "valid"
    seal["derived_input_sha256"] = _sha256(_canonical(seal["quality_state"]))
    _write_seal(directory, seal)
    fact["current_value"] = "999"
    fact["current_approval"] = "Approved"
    fact["actual_derived_sha256"] = seal["derived_input_sha256"]
    fact["recorded_derived_sha256"] = seal["derived_input_sha256"]
    when = "2026-05-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when)
    assert expected.value is None
    assert expected.reason == "hash_mismatch"
    assert actual["selected"] is None and _value(actual) != "999", _observed(actual)


@pytest.mark.xfail(
    strict=True,
    reason="select_inputs keeps the indexed body hash after the file bytes change.",
)
def test_body_changed_after_indexing_is_not_the_selected_bytes(tmp_path):
    fact = seal_series(
        tmp_path,
        body=b"indexed-body",
        value="10",
        approval="Provisional",
        response="2026-04-01T00:00:00+00:00",
        archive="2026-04-01T00:00:00+00:00",
    )
    versions = index_staging(tmp_path)
    body = _one_capture(tmp_path) / "body.bin"
    body.write_bytes(b"changed-between-index-and-select")
    fact["actual_body_sha256"] = _file_sha(body)
    when = "2026-05-01T00:00:00+00:00"
    expected = _expect([fact], DISCHARGE, when)
    actual = _decide(tmp_path, DISCHARGE, when, versions=versions)
    published = publish_snapshot(
        tmp_path / "runs",
        [actual],
        cutoff=_instant(when),
        requests=(_request(DISCHARGE),),
        label="stale-index",
    )
    manifest = json.loads((Path(published["path"]) / "manifest.json").read_text())
    recorded = None if manifest["inputs"][0]["selected"] is None else manifest["inputs"][0]["selected"]["source_sha256"]
    assert expected.reason == "hash_mismatch"
    assert expected.value is None
    assert actual["selected"] is None or recorded == fact["actual_body_sha256"], (
        _observed(actual) + f" recorded={recorded} body={fact['actual_body_sha256']}"
    )


@pytest.mark.xfail(
    strict=True,
    reason="Naive and future agency timestamps are copied onto a selected row without an explicit outcome.",
)
def test_naive_and_future_agency_timestamps_have_explicit_outcomes(tmp_path):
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
    naive_decision = _decide(naive_root, DISCHARGE, when)
    future_decision = _decide(future_root, DISCHARGE, when)
    assert _expect([naive], DISCHARGE, when).agency_timestamp_outcome == "ambiguous"
    assert _expect([future], DISCHARGE, when).agency_timestamp_outcome == "after_cutoff"
    problems = []
    if _agency_outcome(naive_decision) != "ambiguous":
        problems.append(
            f"naive status={naive_decision['status']} reasons={naive_decision['reasons']} "
            f"agency={naive_decision['agency_publication_time']!r}"
        )
    if _agency_outcome(future_decision) != "after_cutoff":
        problems.append(
            f"future status={future_decision['status']} reasons={future_decision['reasons']} "
            f"agency={future_decision['agency_publication_time']!r} "
            f"usable={future_decision['usable_for_forecast_input']}"
        )
    assert problems == []


def _load_demonstration() -> dict:
    return json.loads(DEMONSTRATION.read_text())


def _series(section: dict, parameter_code: str, statistic_id: str) -> dict:
    return next(
        item for item in section["inputs"]
        if item["parameter_code"] == parameter_code and item["statistic_id"] == statistic_id
    )


def test_committed_demonstration_keeps_later_retrievals_out_of_earlier_cutoffs():
    """Inspect the committed report. This does not recompute the sealed week from body bytes."""
    report = _load_demonstration()
    assert report["schema"] == "environment-vintage-snapshot-demonstration/1"
    assert report["synthetic"] is False
    assert report["model_inference_called"] is False
    assert report["catch_outcomes_attached"] is False
    assert report["approved_for_training"] is False
    assert report["approved_for_modeling"] is False
    assert report["local_hashes_are_remote_tamper_proof_storage"] is False
    assert report["values_filled"] is False
    assert report["stations_spliced"] is False
    assert report["absence_marker_count"] == 8
    assert report["absence_marker_note"] == "http_404_is_not_proof_the_observation_never_existed"
    early = report["cutoffs"]["before_retrieval"]
    mid = report["cutoffs"]["after_legacy_retrieval_before_seal"]
    late = report["cutoffs"]["at_new_seal"]
    assert early["cutoff"] == EARLY
    assert mid["cutoff"] == MID
    assert len(early["inputs"]) == len(mid["inputs"]) == len(late["inputs"]) == 13
    assert all(item["status"] != "selected" and item["selected"] is None for item in early["inputs"])
    assert all(item["reason"] == "response_completed_after_cutoff" for item in early["inputs"])
    assert all(item["status"] != "selected" and item["selected"] is None for item in mid["inputs"])
    mid_discharge = _series(mid, "00060", "00003")
    assert mid_discharge["reason"] == "local_archive_availability_unproven"
    pinned = [item for item in mid_discharge["candidates"] if item["origin"] == "pinned_audit"]
    assert len(pinned) == 12
    for candidate in pinned:
        kind, instant = parse_instant(candidate["response_completed_utc"])
        assert kind == "parsed" and instant is not None
        assert instant <= _instant(MID)
        assert candidate["local_archive_available_utc"] in (None, "")
        assert "local_archive_availability_unproven" in candidate["reasons"]
        assert candidate["synthetic"] is False
    late_responses = [
        item for item in mid["inputs"] if item["reason"] == "response_completed_after_cutoff"
    ]
    assert sorted((item["parameter_code"], item["statistic_id"], item["station"]) for item in late_responses) == [
        ("63680", "00001", USGS_SITE),
        ("63680", "00002", USGS_SITE),
        ("63680", "00008", USGS_SITE),
        ("water_temperature", "hourly", "9439040"),
    ]
    selected = [item for item in late["inputs"] if item["status"] == "selected"]
    assert len(selected) == 1
    chosen = selected[0]
    assert (chosen["station"], chosen["parameter_code"], chosen["statistic_id"], chosen["domain"]) == (
        USGS_SITE, "00060", "00003", "river",
    )
    assert chosen["selected"]["synthetic"] is False
    assert chosen["agency_publication_time"] is None
    assert chosen["agency_publication_time_used"] is False
    assert chosen["approved_for_training"] is False
    seal = chosen["selected"]
    clocks = [
        seal["observation_start"],
        seal["observation_end"],
        seal["response_completed_utc"],
        seal["local_archive_available_utc"],
        seal["header_date"],
    ]
    assert len(set(clocks)) == len(clocks)
    assert seal["local_archive_available_utc"] == late["cutoff"]
    response_kind, response_at = parse_instant(seal["response_completed_utc"])
    archive_kind, archive_at = parse_instant(seal["local_archive_available_utc"])
    assert response_kind == archive_kind == "parsed"
    assert response_at <= archive_at
    assert archive_at > _instant(MID)
    assert seal["header_last_modified"] in (None, "")
    assert seal["header_last_modified_is_agency_publication_time"] is False
    assert seal["usgs_last_modified_is_agency_publication_time"] is False
    rows = seal["quality_state"]["rows"]
    assert [row["date"] for row in rows] == [
        "2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04",
        "2026-11-05", "2026-11-06", "2026-11-07",
    ]
    assert rows[0]["date"] == WEEK_START and rows[-1]["date"] == WEEK_END
    assert all(row["approval_status"] == "Provisional" for row in rows)
    assert all(row["value"] not in {None, "", "0"} for row in rows)
    assert all(row["usgs_last_modified"] not in {seal["response_completed_utc"], seal["local_archive_available_utc"]} for row in rows)
    assert all(item["status"] != "selected" for item in late["inputs"] if item is not chosen)
    assert report["sealed_capture"]["source_sha256"] == seal["source_sha256"]
    assert report["sealed_capture"]["synthetic"] is False


def _skip_without(path: Path, label: str) -> None:
    if not path.exists():
        pytest.skip(f"dependency limitation: {label} is not in this checkout")


def _usgs_rows(body: bytes) -> list[dict]:
    payload = json.loads(body)
    rows = []
    for feature in payload["features"]:
        props = feature["properties"]
        rows.append({
            "approval_status": props.get("approval_status"),
            "date": str(props.get("time"))[:10],
            "last_modified": props.get("last_modified"),
            "location": props.get("monitoring_location_id"),
            "parameter_code": str(props.get("parameter_code")),
            "statistic_id": str(props.get("statistic_id")),
            "unit_of_measure": props.get("unit_of_measure"),
            "value": None if props.get("value") is None else str(props.get("value")),
        })
    return sorted(rows, key=lambda row: (row["date"], row["parameter_code"], row["statistic_id"]))


def test_readable_seal_body_matches_the_demonstration_rows():
    _skip_without(SEAL_DIR / "body.bin", "the gitignored USGS week body")
    _skip_without(SEAL_DIR / "seal.json", "the gitignored USGS week seal")
    body_path = SEAL_DIR / "body.bin"
    seal_path = SEAL_DIR / "seal.json"
    before = {body_path: _file_sha(body_path), seal_path: _file_sha(seal_path), DEMONSTRATION: _file_sha(DEMONSTRATION)}
    body = body_path.read_bytes()
    seal = json.loads(seal_path.read_text())
    report = _load_demonstration()
    parsed = _usgs_rows(body)
    assert _sha256(body) == seal["source_sha256"] == report["sealed_capture"]["source_sha256"]
    assert seal["synthetic"] is False
    assert seal["agency_publication_time"] is None
    assert len(parsed) == 7
    assert all(row["location"] == USGS_SITE for row in parsed)
    assert all(row["parameter_code"] == "00060" and row["statistic_id"] == "00003" for row in parsed)
    assert all(row["unit_of_measure"] == "ft^3/s" for row in parsed)
    chosen = next(item for item in report["cutoffs"]["at_new_seal"]["inputs"] if item["status"] == "selected")
    reported = chosen["selected"]["quality_state"]["rows"]
    assert [row["date"] for row in reported] == [row["date"] for row in parsed]
    for left, right in zip(reported, parsed):
        assert left["value"] == right["value"]
        assert left["approval_status"] == right["approval_status"]
        assert left["usgs_last_modified"] == right["last_modified"]
        assert left["unit_name"] == "cubic_feet_per_second"
    assert chosen["agency_publication_time"] is None
    after = {body_path: _file_sha(body_path), seal_path: _file_sha(seal_path), DEMONSTRATION: _file_sha(DEMONSTRATION)}
    assert before == after


def test_demonstration_candidates_match_readable_sidecar_clocks():
    for path, label in (
        (RECOVERY, "environment recovery captures"),
        (ESTUARY, "estuary captures"),
        (PINNED, "pinned environment audits"),
    ):
        _skip_without(path, label)
    files = [DEMONSTRATION]
    files.extend(sorted(PINNED.glob("environment_*_audit.json")))
    files.extend(sorted((RECOVERY / "markers").glob("*.json")))
    files.extend(sorted((RECOVERY / "raw").glob("*.meta.json")))
    files.append(RECOVERY / "raw" / "usgs_14246900_00060_00003_2026.bin")
    files.extend(sorted((ESTUARY / "hourly").glob("*.json.meta.json")))
    before = {path: _file_sha(path) for path in files if path.is_file()}
    report = _load_demonstration()
    mid = report["cutoffs"]["after_legacy_retrieval_before_seal"]
    discharge = _series(mid, "00060", "00003")
    by_label = {item["source_label"]: item for item in discharge["candidates"]}
    pinned_seen = 0
    for path in sorted(PINNED.glob("environment_*_audit.json")):
        audit = json.loads(path.read_text())
        source = (audit.get("sources") or {}).get("usgs_lower_columbia_daily")
        if not source:
            continue
        label = f"pinned:{audit.get('year')}:usgs_lower_columbia_daily"
        candidate = by_label[label]
        assert candidate["response_completed_utc"] == audit["retrieved_utc"]
        assert candidate["source_sha256"] == source["sha256"]
        assert candidate["local_archive_availability_recorded"] is False
        kind, instant = parse_instant(audit["retrieved_utc"])
        assert kind == "parsed" and instant is not None and instant <= _instant(MID)
        pinned_seen += 1
    assert pinned_seen == 12
    meta_path = RECOVERY / "raw" / "usgs_14246900_00060_00003_2026.bin.meta.json"
    meta = json.loads(meta_path.read_text())
    body = (RECOVERY / "raw" / "usgs_14246900_00060_00003_2026.bin").read_bytes()
    assert _sha256(body) == meta["sha256"]
    recovery = by_label["recovery:usgs_14246900_00060_00003_2026"]
    assert recovery["response_completed_utc"] == meta["retrieved_utc"]
    assert recovery["source_sha256"] == meta["sha256"]
    assert recovery["local_archive_available_utc"] in (None, "")
    kind, instant = parse_instant(meta["retrieved_utc"])
    assert kind == "parsed" and instant is not None and instant > _instant(MID)
    markers = list((RECOVERY / "markers").glob("*.json"))
    assert len(markers) == report["absence_marker_count"] == 8
    for marker_path in markers:
        marker = json.loads(marker_path.read_text())
        assert marker.get("http_status") == 404
        assert str(marker.get("value", "")) in {"", "None"}
    estuary_times = set()
    for path in (ESTUARY / "hourly").glob("*.json.meta.json"):
        meta = json.loads(path.read_text())
        estuary_times.add(meta.get("retrieved_utc"))
        kind, instant = parse_instant(meta.get("retrieved_utc"))
        assert kind == "parsed" and instant is not None and instant > _instant(MID)
    estuary = _series(mid, "water_temperature", "hourly")
    assert estuary["reason"] == "response_completed_after_cutoff"
    assert estuary["candidates"]
    assert {item["response_completed_utc"] for item in estuary["candidates"]} <= estuary_times
    for code, statistic in (("00001", "00001"), ("00002", "00002"), ("00008", "00008")):
        item = _series(mid, "63680", statistic)
        assert item["reason"] == "response_completed_after_cutoff"
        metas = list((RECOVERY / "raw").glob(f"usgs_14246900_63680_{statistic}_*.bin.meta.json"))
        assert metas
        retrieved = {json.loads(path.read_text())["retrieved_utc"] for path in metas}
        assert {candidate["response_completed_utc"] for candidate in item["candidates"]} == retrieved
    after = {path: _file_sha(path) for path in files if path.is_file()}
    assert before == after
