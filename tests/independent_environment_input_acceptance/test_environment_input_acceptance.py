"""Independent acceptance for the seven-day environmental input bundle.

Reviewed checkpoint: bd36ee86daa6db1850781822818b7529b801d35d.
Expected windows and means come from the oracle in this package.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from chrome_ai.environment_input_bundle import InputBundleError, run_input_bundle
from chrome_ai.environment_recovery import FetchResult
from chrome_ai.environment_vintage_snapshot import (
    DEFAULT_REQUESTS,
    _UtcClock,
    _synthetic_seal,
    parse_cutoff,
)
from tests.independent_environment_input_acceptance.checker import (
    AcceptanceDefect,
    BundleClaim,
    SeriesClaim,
    check_bundle,
)
from tests.independent_environment_input_acceptance.oracle import (
    cutoff_is_issue_day,
    issue_day,
    ndbc_wtmp_window,
    observation_bounds,
    pacific_calendar_day,
    parse_instant,
    seven_day_mean,
    usgs_window_values,
    window_days,
)
from tests.independent_environment_input_acceptance.support import (
    CUTOFF,
    FIXTURE,
    PINNED_BINDING_BLOB,
    PINNED_BUNDLE_BLOB,
    REVIEWED_SHA,
    TARGET,
    body_and_seal,
    request_for,
    run_bundle,
    seal_rows,
    series,
    stage_real_fixture,
)

PACIFIC = ZoneInfo("America/Los_Angeles")
ROOT = Path(__file__).resolve().parents[2]
REAL_REPORT = ROOT / "research_results" / "environment_input_rehearsal" / "1" / "real_demonstration.json"
RESPONSE = "2026-11-08T14:00:00+00:00"
ARCHIVE = "2026-11-08T15:00:00+00:00"
ESTUARY_REASON = "corrected_daily_table_has_no_capture_seal"


def _week(values: list[str], approval: str = "Approved", start: date = date(2026, 11, 1)) -> list[tuple[str, str, str]]:
    return [
        ((start + timedelta(days=offset)).isoformat(), value, approval)
        for offset, value in enumerate(values)
    ]


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _discharge_claim(
    body: bytes,
    seal: dict,
    *,
    clocks_allow: bool,
    unavailable_reason: str = "",
    quality: str = "approved",
    eligible: bool = True,
    target: date = TARGET,
) -> SeriesClaim:
    request = request_for("00060", "00003")
    values, unit = usgs_window_values(
        body, target=target, parameter_code="00060", statistic_id="00003",
    )
    if any(item is not None for item in values):
        assert unit == request.unit_name
    return SeriesClaim(
        domain=request.domain,
        station=request.station,
        parameter_code="00060",
        statistic_id="00003",
        unit=request.unit_name,
        daily_values=values,
        source_sha256=seal["source_sha256"],
        archive_utc=parse_instant(seal["local_archive_available_utc"]),
        response_completed_utc=parse_instant(seal["response_completed_utc"]),
        quality_flag=quality,
        eligible_as_approved=eligible,
        parser_version=seal["parser_version"],
        clocks_allow_selection=clocks_allow,
        unavailable_reason=unavailable_reason,
    )


def _bundle_claim(series_claims: tuple[SeriesClaim, ...], *, readiness: str, target: date = TARGET, cutoff: str = CUTOFF) -> BundleClaim:
    return BundleClaim(
        target=target,
        cutoff=parse_instant(cutoff),
        series=series_claims,
        expected_readiness=readiness,
    )


def _ready(values: tuple[float | None, ...]) -> str:
    return "research_inputs_ready_for_inspection" if seven_day_mean(values) is not None else "inputs_not_ready"


def test_reviewed_sha_is_the_pinned_checkpoint():
    """Working-tree blobs identify the reviewed commit on a depth-1 checkout."""
    assert REVIEWED_SHA == "bd36ee86daa6db1850781822818b7529b801d35d"
    root = Path(__file__).resolve().parents[2]
    binding = subprocess.run(
        ["git", "hash-object", "chrome_ai/environment_source_binding.py"],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    bundle = subprocess.run(
        ["git", "hash-object", "chrome_ai/environment_input_bundle.py"],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    assert binding == PINNED_BINDING_BLOB
    assert bundle == PINNED_BUNDLE_BLOB
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{REVIEWED_SHA}^{{commit}}"],
        cwd=root, check=False, capture_output=True, text=True,
    )
    if present.returncode == 0:
        committed_binding = subprocess.run(
            ["git", "rev-parse", f"{REVIEWED_SHA}:chrome_ai/environment_source_binding.py"],
            cwd=root, check=True, capture_output=True, text=True,
        ).stdout.strip()
        committed_bundle = subprocess.run(
            ["git", "rev-parse", f"{REVIEWED_SHA}:chrome_ai/environment_input_bundle.py"],
            cwd=root, check=True, capture_output=True, text=True,
        ).stdout.strip()
        assert committed_binding == PINNED_BINDING_BLOB
        assert committed_bundle == PINNED_BUNDLE_BLOB
        ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", REVIEWED_SHA, "HEAD"],
            cwd=root, check=False, capture_output=True, text=True,
        )
        assert ancestor.returncode == 0


def test_independent_calendar_covers_leap_month_and_daylight_boundaries():
    assert issue_day(TARGET) == date(2026, 11, 8)
    assert observation_bounds(TARGET) == (date(2026, 11, 1), date(2026, 11, 7))
    assert observation_bounds(date(2026, 1, 1)) == (date(2025, 12, 18), date(2025, 12, 24))
    assert observation_bounds(date(2024, 3, 8)) == (date(2024, 2, 23), date(2024, 2, 29))
    assert date(2024, 2, 29) in window_days(date(2024, 3, 8))
    assert pacific_calendar_day(parse_instant("2026-11-08T16:00:00+00:00")) == date(2026, 11, 8)
    assert pacific_calendar_day(parse_instant("2026-11-09T07:30:00+00:00")) == date(2026, 11, 8)
    assert pacific_calendar_day(parse_instant("2026-11-09T08:30:00+00:00")) == date(2026, 11, 9)
    assert pacific_calendar_day(parse_instant("2024-03-10T09:30:00+00:00")) == date(2024, 3, 10)
    assert pacific_calendar_day(parse_instant("2024-03-10T10:30:00+00:00")) == date(2024, 3, 10)
    assert pacific_calendar_day(parse_instant("2024-03-11T06:59:00+00:00")) == date(2024, 3, 10)
    assert pacific_calendar_day(parse_instant("2024-03-11T07:00:00+00:00")) == date(2024, 3, 11)
    assert pacific_calendar_day(parse_instant("2026-11-01T08:30:00+00:00")) == date(2026, 11, 1)
    assert pacific_calendar_day(parse_instant("2026-11-01T09:30:00+00:00")) == date(2026, 11, 1)
    assert pacific_calendar_day(parse_instant("2026-11-02T07:59:00+00:00")) == date(2026, 11, 1)
    assert pacific_calendar_day(parse_instant("2026-11-02T08:00:00+00:00")) == date(2026, 11, 2)
    assert cutoff_is_issue_day(TARGET, parse_instant(CUTOFF))
    assert seven_day_mean((10, 20, 30, 40, 50, 60, 70)) == 40
    assert seven_day_mean((1, 2, 3, 4, 5, 6, 7)) == 4
    assert seven_day_mean((0, 0, 0, 0, 0, 0, 0)) == 0
    assert seven_day_mean((1, 2, 3, 4, 5, 6, 8)) == 29 / 7
    assert seven_day_mean((10, 20, 30, None, 50, 60, 70)) is None
    with pytest.raises(ValueError, match="naive_or_ambiguous_instant"):
        pacific_calendar_day(datetime(2026, 11, 8, 16, 0))


def test_pipeline_windows_match_the_independent_calendar(tmp_path):
    cases = (
        (TARGET, "2026-11-08T16:00:00+00:00", True),
        (TARGET, "2026-11-09T07:30:00+00:00", True),
        (TARGET, "2026-11-09T08:30:00+00:00", False),
        (date(2026, 1, 1), "2025-12-25T16:00:00+00:00", True),
        (date(2024, 3, 8), "2024-03-01T16:00:00+00:00", True),
        (date(2024, 3, 17), "2024-03-10T09:30:00+00:00", True),
        (date(2024, 3, 17), "2024-03-10T10:30:00+00:00", True),
        (date(2024, 3, 17), "2024-03-11T06:59:00+00:00", True),
        (date(2024, 3, 17), "2024-03-11T07:00:00+00:00", False),
        (date(2026, 11, 8), "2026-11-01T08:30:00+00:00", True),
        (date(2026, 11, 8), "2026-11-01T09:30:00+00:00", True),
        (date(2026, 11, 8), "2026-11-02T07:59:00+00:00", True),
        (date(2026, 11, 8), "2026-11-02T08:00:00+00:00", False),
    )
    request = (request_for("00060", "00003"),)
    for target, cutoff, accepted in cases:
        label = f"{target.isoformat()}-{cutoff}"
        if not accepted:
            with pytest.raises(InputBundleError, match="cutoff_pacific_date_is_not_the_issue_cutoff"):
                run_bundle(tmp_path / label / "staging", tmp_path / label / "out", requests=request, label=label, target=target, cutoff=cutoff)
            continue
        result = run_bundle(
            tmp_path / label / "staging", tmp_path / label / "out",
            requests=request, label=label, target=target, cutoff=cutoff,
        )
        manifest = result["manifest"]
        start, end = observation_bounds(target)
        assert manifest["horizon_days"] == 7
        assert manifest["window_days"] == 7
        assert manifest["issue_cutoff_date"] == issue_day(target).isoformat()
        assert manifest["window_start"] == start.isoformat()
        assert manifest["window_end"] == end.isoformat()
        assert manifest["target_date"] == target.isoformat()
        assert end < issue_day(target) < target
        assert series(manifest, "00060", "00003")["value"] is None
    with pytest.raises(InputBundleError, match="cutoff_timestamp_missing_or_ambiguous"):
        run_input_bundle(
            cutoff=datetime(2026, 11, 8, 16, 0),
            target=TARGET,
            output_dir=tmp_path / "naive-out",
            staging=tmp_path / "naive-staging",
            requests=request,
            label="naive",
            synthetic=True,
        )


def test_exact_cutoff_includes_and_the_next_microsecond_excludes(tmp_path):
    rows = _week(["10", "20", "30", "40", "50", "60", "70"])
    request = (request_for("00060", "00003"),)
    included = tmp_path / "included"
    seal_rows(included / "staging", rows, response=CUTOFF, archive=CUTOFF)
    body, seal = body_and_seal(included / "staging")
    result = run_bundle(included / "staging", included / "out", requests=request, label="included")
    claim = _discharge_claim(body, seal, clocks_allow=True)
    check_bundle(result["manifest"], _bundle_claim((claim,), readiness="research_inputs_ready_for_inspection"))
    assert series(result["manifest"], "00060", "00003")["value"] == 40

    excluded = tmp_path / "excluded"
    later = "2026-11-08T16:00:00.000001+00:00"
    seal_rows(excluded / "staging", rows, response=later, archive=later)
    body, seal = body_and_seal(excluded / "staging")
    result = run_bundle(excluded / "staging", excluded / "out", requests=request, label="excluded")
    claim = _discharge_claim(
        body, seal, clocks_allow=False, unavailable_reason="response_completed_after_cutoff",
    )
    check_bundle(result["manifest"], _bundle_claim((claim,), readiness="inputs_not_ready"))
    assert series(result["manifest"], "00060", "00003")["value"] is None

    admitted_by_later_cutoff = tmp_path / "later-cutoff"
    seal_rows(admitted_by_later_cutoff / "staging", rows, response=later, archive=later)
    result = run_bundle(
        admitted_by_later_cutoff / "staging",
        admitted_by_later_cutoff / "out",
        requests=request,
        label="later-cutoff",
        cutoff=later,
    )
    assert pacific_calendar_day(parse_instant(later)) == date(2026, 11, 8)
    assert series(result["manifest"], "00060", "00003")["value"] == 40


def test_old_event_dates_with_a_late_archive_stay_unavailable(tmp_path):
    rows = _week(["5", "5", "5", "5", "5", "5", "5"])
    staging = tmp_path / "staging"
    seal_rows(
        staging, rows,
        response="2026-11-08T12:00:00+00:00",
        archive="2026-11-08T18:00:00+00:00",
    )
    body, seal = body_and_seal(staging)
    values, _unit = usgs_window_values(body, target=TARGET, parameter_code="00060", statistic_id="00003")
    assert seven_day_mean(values) == 5
    assert parse_instant(seal["response_completed_utc"]) <= parse_instant(CUTOFF)
    assert parse_instant(seal["local_archive_available_utc"]) > parse_instant(CUTOFF)
    result = run_bundle(staging, tmp_path / "out", requests=(request_for("00060", "00003"),), label="late-archive")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["usable_for_forecast_input"] is False
    assert row["unavailable_reason"] == "local_archive_available_after_cutoff"
    assert row["unavailable_class"] == "unavailable_at_cutoff"
    assert result["manifest"]["readiness"] == "inputs_not_ready"


def test_positive_means_match_the_raw_daily_values(tmp_path):
    request = (request_for("00060", "00003"),)
    cases = (
        ("approved", ["10", "20", "30", "40", "50", "60", "70"], "Approved", "approved", True, 40),
        ("provisional", ["1", "2", "3", "4", "5", "6", "7"], "Provisional", "provisional", False, 4),
        ("zero", ["0", "0", "0", "0", "0", "0", "0"], "Approved", "approved", True, 0),
        ("uneven", ["1", "2", "3", "4", "5", "6", "8"], "Approved", "approved", True, 29 / 7),
    )
    for name, numbers, approval, quality, eligible, expected in cases:
        root = tmp_path / name
        seal_rows(root / "staging", _week(numbers, approval), response=RESPONSE, archive=ARCHIVE)
        body, seal = body_and_seal(root / "staging")
        assert _sha256(body) == seal["source_sha256"]
        values, _unit = usgs_window_values(body, target=TARGET, parameter_code="00060", statistic_id="00003")
        assert seven_day_mean(values) == expected
        result = run_bundle(root / "staging", root / "out", requests=request, label=name)
        claim = _discharge_claim(body, seal, clocks_allow=True, quality=quality, eligible=eligible)
        check_bundle(result["manifest"], _bundle_claim((claim,), readiness="research_inputs_ready_for_inspection"))
        assert series(result["manifest"], "00060", "00003")["value"] == expected
        assert series(result["manifest"], "00060", "00003")["parser_version"] == seal["parser_version"]


def test_leap_day_window_mean_uses_february_29(tmp_path):
    target = date(2024, 3, 8)
    cutoff = "2024-03-01T16:00:00+00:00"
    rows = _week([str(item) for item in range(1, 8)], start=date(2024, 2, 23))
    assert rows[-1][0] == "2024-02-29"
    staging = tmp_path / "staging"
    seal_rows(
        staging, rows,
        response="2024-03-01T14:00:00+00:00",
        archive="2024-03-01T15:00:00+00:00",
    )
    body, seal = body_and_seal(staging)
    values, _unit = usgs_window_values(body, target=target, parameter_code="00060", statistic_id="00003")
    assert values[-1] == 7
    assert seven_day_mean(values) == 4
    result = run_bundle(
        staging, tmp_path / "out",
        requests=(request_for("00060", "00003"),),
        label="leap",
        target=target,
        cutoff=cutoff,
    )
    manifest = result["manifest"]
    assert manifest["window_start"] == "2024-02-23"
    assert manifest["window_end"] == "2024-02-29"
    claim = _discharge_claim(body, seal, clocks_allow=True, target=target)
    check_bundle(manifest, _bundle_claim((claim,), readiness="research_inputs_ready_for_inspection", target=target, cutoff=cutoff))
    assert series(manifest, "00060", "00003")["value"] == 4


def test_missing_and_rejected_days_are_not_zero_or_averaged(tmp_path):
    request = (request_for("00060", "00003"),)
    gap_rows = [row for row in _week(["10", "20", "30", "40", "50", "60", "70"]) if row[0] != "2026-11-04"]
    gap = tmp_path / "gap"
    seal_rows(gap / "staging", gap_rows, response=RESPONSE, archive=ARCHIVE)
    body, seal = body_and_seal(gap / "staging")
    values, _unit = usgs_window_values(body, target=TARGET, parameter_code="00060", statistic_id="00003")
    assert values[3] is None
    assert seven_day_mean(values) is None
    result = run_bundle(gap / "staging", gap / "out", requests=request, label="gap")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["value"] != 0
    assert row["usable_for_forecast_input"] is False
    assert row["unavailable_class"] == "incomplete_window"
    present = [item for item in values if item is not None]
    assert row["value"] != sum(present) / len(present)
    assert row["value"] != sum(present) / 7

    rejected = tmp_path / "rejected"
    seal_rows(
        rejected / "staging",
        _week(["10", "20", "30", "-999999", "50", "60", "70"]),
        response=RESPONSE,
        archive=ARCHIVE,
    )
    body, seal = body_and_seal(rejected / "staging")
    values, _unit = usgs_window_values(body, target=TARGET, parameter_code="00060", statistic_id="00003")
    assert values[3] is None
    result = run_bundle(rejected / "staging", rejected / "out", requests=request, label="rejected")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["unavailable_class"] == "rejected_qc"
    assert row["unavailable_reason"] == "sentinel_not_a_measurement"
    assert -999999 not in (row["value"],)


def test_revision_rules_keep_invalid_and_late_replacements_out(tmp_path):
    request = (request_for("00060", "00003"),)
    eligible = tmp_path / "eligible"
    seal_rows(
        eligible / "staging", _week(["10"] * 7),
        response="2026-11-07T00:00:00+00:00", archive="2026-11-07T01:00:00+00:00",
    )
    seal_rows(
        eligible / "staging", _week(["20"] * 7),
        response="2026-11-08T12:00:00+00:00", archive="2026-11-08T13:00:00+00:00",
    )
    result = run_bundle(eligible / "staging", eligible / "out", requests=request, label="newer-eligible")
    assert series(result["manifest"], "00060", "00003")["value"] == 20

    blocked = tmp_path / "blocked"
    seal_rows(
        blocked / "staging", _week(["10"] * 7),
        response="2026-11-07T00:00:00+00:00", archive="2026-11-07T01:00:00+00:00",
    )
    seal_rows(
        blocked / "staging", _week(["9"] * 7),
        response="2026-11-08T12:00:00+00:00", archive="2026-11-08T13:00:00+00:00",
    )
    newer = next(path for path in (blocked / "staging" / "captures").glob("*/body.bin") if b'"9"' in path.read_bytes())
    newer.write_bytes(b"tampered-body")
    result = run_bundle(blocked / "staging", blocked / "out", requests=request, label="newer-invalid")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["value"] != 10
    assert row["unavailable_reason"] == "older_version_selected_newer_ineligible"

    late = tmp_path / "late"
    seal_rows(
        late / "staging", _week(["10"] * 7),
        response="2026-11-07T00:00:00+00:00", archive="2026-11-07T01:00:00+00:00",
    )
    seal_rows(
        late / "staging", _week(["99"] * 7),
        response="2026-11-08T20:00:00+00:00", archive="2026-11-09T00:00:00+00:00",
    )
    result = run_bundle(late / "staging", late / "out", requests=request, label="after-cutoff-revision")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] == 10
    assert row["value"] != 99


def test_stale_complete_window_is_not_emitted_as_a_mean(tmp_path):
    staging = tmp_path / "staging"
    seal_rows(staging, _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    result = run_bundle(
        staging, tmp_path / "out",
        requests=(request_for("00060", "00003"),),
        label="stale",
        max_observation_age_days=0,
    )
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["stale"] is True
    assert row["unavailable_reason"] == "stale_observation"
    assert row["value"] != 40


def test_corrupt_body_and_inconsistent_metadata_are_not_usable(tmp_path):
    request = (request_for("00060", "00003"),)
    corrupt = tmp_path / "corrupt"
    seal_rows(corrupt / "staging", _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    next((corrupt / "staging" / "captures").glob("*/body.bin")).write_bytes(b"corrupted")
    result = run_bundle(corrupt / "staging", corrupt / "out", requests=request, label="corrupt")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["unavailable_reason"] == "hash_mismatch"
    assert row["unavailable_class"] == "integrity_failure"

    def edited(name: str, mutate) -> dict:
        root = tmp_path / name
        seal_rows(root / "staging", _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
        seal_path = next((root / "staging" / "captures").glob("*/seal.json"))
        payload = json.loads(seal_path.read_text())
        mutate(payload)
        seal_path.write_text(json.dumps(payload))
        published = run_bundle(root / "staging", root / "out", requests=request, label=name)
        return series(published["manifest"], "00060", "00003")

    unit_row = edited("unit", lambda payload: payload.__setitem__("unit_name", "degrees_celsius"))
    assert unit_row["value"] is None
    assert unit_row["usable_for_forecast_input"] is False
    assert unit_row["unavailable_reason"] == "hash_mismatch"

    def change_measurement(payload: dict) -> None:
        payload["quality_state"]["rows"][0]["value"] = "999"

    quality_row = edited("quality", change_measurement)
    assert quality_row["value"] is None
    assert quality_row["value"] != 999
    assert quality_row["unavailable_reason"] == "hash_mismatch"

    parser_row = edited("parser", lambda payload: payload.__setitem__("parser_version", "not-the-real-parser"))
    assert parser_row["value"] is None
    assert parser_row["usable_for_forecast_input"] is False
    assert parser_row["parser_version"] != "not-the-real-parser" or parser_row["usable_for_forecast_input"] is False


def test_missing_source_and_unsupported_body_are_not_complete(tmp_path):
    request = (request_for("00060", "00003"),)
    missing = run_bundle(tmp_path / "missing", tmp_path / "missing-out", requests=request, label="missing")
    row = series(missing["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["selector_reason"] == "missing_capture"
    assert row["unavailable_class"] == "missing_data"
    assert missing["manifest"]["readiness"] == "inputs_not_ready"
    assert missing["manifest"]["zero_fill"] == "none"

    opaque = tmp_path / "opaque"
    _synthetic_seal(
        opaque,
        body=b"not-a-feature-collection",
        response_completed_utc=RESPONSE,
        clock=_UtcClock(now=lambda: parse_cutoff(ARCHIVE)),
        observation_start="2026-11-01",
        observation_end="2026-11-07",
        measured_dates=["2026-11-01", "2026-11-07"],
    )
    result = run_bundle(opaque, tmp_path / "opaque-out", requests=request, label="opaque")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["unavailable_class"] == "unsupported_series"
    assert row["unavailable_reason"] == "selected_body_is_not_a_usgs_feature_collection"


def test_turbidity_statistics_and_temperature_domains_stay_separate(tmp_path):
    staging = tmp_path / "staging"
    seal_rows(
        staging, _week(["11", "12", "13", "14", "15", "16", "17"]),
        response=RESPONSE, archive=ARCHIVE, parameter="63680", statistic="00003", unit="FNU",
    )
    seal_rows(
        staging, _week(["8", "8", "8", "8", "8", "8", "8"]),
        response=RESPONSE, archive=ARCHIVE, parameter="00010", statistic="00003", unit="deg C",
    )
    result = run_bundle(staging, tmp_path / "out", requests=DEFAULT_REQUESTS, label="separate")
    manifest = result["manifest"]
    turbidity = series(manifest, "63680", "00003")
    assert turbidity["value"] == 14
    assert turbidity["units"] == "FNU"
    for statistic in ("00001", "00002", "00008"):
        other = series(manifest, "63680", statistic)
        assert other["value"] is None
        assert other["usable_for_forecast_input"] is False
    river = series(manifest, "00010", "00003")
    assert river["value"] == 8
    assert river["units"] == "degrees_celsius"
    assert river["domain"] == "river"
    discharge = series(manifest, "00060", "00003")
    assert discharge["value"] is None
    estuary = series(manifest, "water_temperature", "hourly", station="9439040")
    assert estuary["value"] is None
    assert estuary["domain"] == "estuary"
    assert estuary["unavailable_reason"] == ESTUARY_REASON
    assert estuary["value"] != 8
    for station in ("46029", "46243"):
        offshore = series(manifest, "WTMP", "hourly", station=station)
        assert offshore["domain"] == "offshore"
        assert offshore["value"] is None
        assert offshore["value"] != 8
        assert offshore["units"] == "degrees_C"
    assert manifest["catch_outcomes_attached"] is False
    assert manifest["model_inference_called"] is False
    assert manifest["success_declared"] is False
    assert manifest["counts"]["usable"] == 2
    assert manifest["counts"]["unavailable"] == 11
    assert manifest["counts"]["series"] == 13


def test_missing_required_series_is_not_a_ready_bundle(tmp_path):
    staging = tmp_path / "staging"
    seal_rows(
        staging, _week(["11", "12", "13", "14", "15", "16", "17"]),
        response=RESPONSE, archive=ARCHIVE, parameter="63680", statistic="00003", unit="FNU",
    )
    result = run_bundle(staging, tmp_path / "out", requests=DEFAULT_REQUESTS, label="partial-required")
    manifest = result["manifest"]
    assert manifest["counts"]["usable"] == 1
    assert manifest["counts"]["unavailable"] == 12
    assert manifest["success_declared"] is False
    assert manifest["readiness"] == "inputs_not_ready"


def _ndbc_bytes(samples: list[tuple[datetime, float]]) -> bytes:
    """Plain stdmet text, the entity stored for a realtime ``.txt`` request.

    A gzip member is the historical archive file. It is not this resource, and
    it is not the HTTP Content-Encoding of this URL.
    """
    lines = ["#YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP\n"]
    for stamp, wtmp in samples:
        utc = stamp.astimezone(timezone.utc)
        lines.append(
            f"{utc.year:04d} {utc.month:02d} {utc.day:02d} {utc.hour:02d} {utc.minute:02d} "
            f"180 4.0 5.0 1.5 8 6.0 270 1016.0 12.0 {wtmp:.1f} 9.0\n"
        )
    return "".join(lines).encode("utf-8")


def _capture_ndbc(staging: Path, output: Path, body: bytes, *, target: date, cutoff: str, clock: str) -> dict:
    request = request_for("WTMP", "hourly", family="ndbc", station="46029")

    def read_once(url: str) -> FetchResult:
        return FetchResult(url=url, http_status=200, body=body, retrieved_utc="", attempts=1)

    return run_input_bundle(
        cutoff=parse_cutoff(cutoff),
        target=target,
        output_dir=output,
        staging=staging,
        requests=(request,),
        label="ndbc",
        synthetic=True,
        capture=True,
        clock=_UtcClock(now=lambda: parse_cutoff(clock)),
        read_once=read_once,
        pause=lambda _seconds: None,
        min_interval=0,
    )


def test_ndbc_complete_week_mean_and_incomplete_day_stay_distinct(tmp_path):
    target = date(2026, 11, 22)
    cutoff = "2026-11-15T16:00:00+00:00"
    samples = []
    for offset in range(7):
        day = date(2026, 11, 8) + timedelta(days=offset)
        for hour in range(18):
            local = datetime(day.year, day.month, day.day, hour, 0, tzinfo=PACIFIC)
            samples.append((local, 10.0 + offset))
    body = _ndbc_bytes(samples)
    expected_days = ndbc_wtmp_window(body, target)
    assert expected_days == (10, 11, 12, 13, 14, 15, 16)
    assert seven_day_mean(expected_days) == 13
    result = _capture_ndbc(
        tmp_path / "complete", tmp_path / "complete-out", body,
        target=target, cutoff=cutoff, clock="2026-11-15T15:00:00+00:00",
    )
    row = series(result["manifest"], "WTMP", "hourly", station="46029")
    assert row["value"] == 13
    assert row["quality_flag"] == "publication_unproven"
    assert row["eligible_as_approved_observations"] is False
    assert row["units"] == "degrees_C"
    assert row["usable_for_forecast_input"] is True
    stored = next((tmp_path / "complete" / "captures").glob("*/body.bin")).read_bytes()
    assert _sha256(stored) == row["source_sha256"]
    assert ndbc_wtmp_window(stored, target) == expected_days

    sparse = _ndbc_bytes([
        (datetime(2026, 11, 8, 18, 0, tzinfo=timezone.utc), 11.0),
    ])
    sparse_result = _capture_ndbc(
        tmp_path / "sparse", tmp_path / "sparse-out", sparse,
        target=target, cutoff=cutoff, clock="2026-11-15T15:00:00+00:00",
    )
    sparse_row = series(sparse_result["manifest"], "WTMP", "hourly", station="46029")
    assert sparse_row["value"] is None
    assert sparse_row["value"] != 11
    assert sparse_row["value"] != 0
    assert sparse_row["unavailable_class"] == "incomplete_window"


def test_ndbc_window_that_crosses_a_year_is_not_a_partial_mean(tmp_path):
    target = date(2026, 1, 14)
    assert observation_bounds(target) == (date(2025, 12, 31), date(2026, 1, 6))
    body = _ndbc_bytes([
        (datetime(2025, 12, 31, 18, 0, tzinfo=timezone.utc), 9.0),
        (datetime(2025, 12, 31, 19, 0, tzinfo=timezone.utc), 10.0),
    ])
    result = _capture_ndbc(
        tmp_path / "cross", tmp_path / "cross-out", body,
        target=target,
        cutoff="2026-01-07T16:00:00+00:00",
        clock="2026-01-07T15:00:00+00:00",
    )
    row = series(result["manifest"], "WTMP", "hourly", station="46029")
    assert row["value"] is None
    assert row["value"] != 9.5
    assert row["unavailable_reason"] == "ndbc_window_crosses_parser_year"
    assert row["unavailable_class"] == "unsupported_series"


def test_gzip_archive_body_is_refused_at_the_realtime_txt_url(tmp_path):
    target = date(2026, 11, 22)
    cutoff = "2026-11-15T16:00:00+00:00"
    samples = []
    for offset in range(7):
        day = date(2026, 11, 8) + timedelta(days=offset)
        for hour in range(18):
            local = datetime(day.year, day.month, day.day, hour, 0, tzinfo=PACIFIC)
            samples.append((local, 10.0 + offset))
    text = _ndbc_bytes(samples)
    assert text.startswith(b"#")
    assert ndbc_wtmp_window(text, target) == (10, 11, 12, 13, 14, 15, 16)
    archive = gzip.compress(text)
    assert archive.startswith(b"\x1f\x8b")
    assert archive[3] == 0
    result = _capture_ndbc(
        tmp_path / "gzip-txt", tmp_path / "gzip-txt-out", archive,
        target=target, cutoff=cutoff, clock="2026-11-15T15:00:00+00:00",
    )
    row = series(result["manifest"], "WTMP", "hourly", station="46029")
    assert row["value"] is None
    assert row["value"] != 13
    assert row["usable_for_forecast_input"] is False
    outcomes = result["manifest"]["capture"]["outcomes"]
    assert len(outcomes) == 1
    assert outcomes[0]["sealed"] is False
    assert outcomes[0]["reason"] == "request_url_does_not_match_family"
    assert outcomes[0]["url"] == "https://www.ndbc.noaa.gov/data/realtime2/46029.txt"
    assert result["manifest"]["capture"]["network_used"] is False
    assert result["manifest"]["readiness"] == "inputs_not_ready"
    assert result["manifest"]["success_declared"] is False


def test_replay_ignores_a_newer_capture_and_an_interrupted_directory_is_not_promoted(tmp_path):
    request = (request_for("00060", "00003"),)
    staging = tmp_path / "staging"
    output = tmp_path / "out"
    seal_rows(staging, _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    first = run_bundle(staging, output, requests=request, label="replay")
    assert first["action"] == "created"
    manifest_path = Path(first["path"]) / "manifest.json"
    before = manifest_path.read_bytes()
    seal_rows(
        staging, _week(["99"] * 7),
        response="2026-11-08T15:10:00+00:00", archive="2026-11-08T15:20:00+00:00",
    )
    second = run_bundle(staging, output, requests=request, label="replay")
    assert second["action"] == "unchanged"
    assert second["consulted_staging"] is False
    assert manifest_path.read_bytes() == before
    assert series(second["manifest"], "00060", "00003")["value"] == 40
    third = run_bundle(staging, output, requests=request, label="replay")
    assert third["action"] == "unchanged"
    assert third["manifest_sha256"] == first["manifest_sha256"]

    interrupted = tmp_path / "interrupted-out"
    from chrome_ai.environment_input_bundle import bundle_directory

    dest = bundle_directory(
        interrupted,
        cutoff=parse_cutoff(CUTOFF),
        target=TARGET,
        requests=request,
        label="interrupted",
        max_observation_age_days=None,
        synthetic=True,
    )
    dest.mkdir(parents=True)
    (dest / "manifest.json").write_text("{")
    result = run_bundle(tmp_path / "empty", interrupted, requests=request, label="interrupted")
    assert result["action"] == "incomplete_existing_run"
    assert result["reason"] == "interrupted_run_not_promoted"
    assert not (dest / "seal.json").is_file()


def test_source_replaced_during_processing_is_not_the_input(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    seal_rows(staging, _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    body_path = next((staging / "captures").glob("*/body.bin"))
    original = body_path.read_bytes()
    from chrome_ai.environment_vintage_snapshot import index_sources

    def wrapped(*args, **kwargs):
        indexed = index_sources(*args, **kwargs)
        body_path.write_bytes(b"replaced-during-processing")
        return indexed

    monkeypatch.setattr("chrome_ai.environment_input_bundle.index_sources", wrapped)
    result = run_bundle(staging, tmp_path / "out", requests=(request_for("00060", "00003"),), label="replaced")
    row = series(result["manifest"], "00060", "00003")
    assert row["value"] is None
    assert row["usable_for_forecast_input"] is False
    assert row["unavailable_reason"] in {"hash_mismatch", "source_hash_not_reverified"}
    assert body_path.read_bytes() != original
    assert b"replaced-during-processing" not in json.dumps(result["manifest"]).encode()


def test_concurrent_processes_leave_one_complete_manifest(tmp_path):
    staging = tmp_path / "staging"
    output = tmp_path / "out"
    seal_rows(staging, _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    ready = tmp_path / "ready"
    script = textwrap.dedent(
        """
        import json, sys, time
        from datetime import date
        from pathlib import Path
        from chrome_ai.environment_input_bundle import run_input_bundle
        from chrome_ai.environment_vintage_snapshot import DEFAULT_REQUESTS, parse_cutoff
        ready, staging, output, result = sys.argv[1:]
        deadline = time.time() + 30
        while not Path(ready).exists():
            if time.time() > deadline:
                raise SystemExit(2)
            time.sleep(0.005)
        start = float(Path(ready).read_text())
        while time.time() < start:
            time.sleep(0.001)
        published = run_input_bundle(
            cutoff=parse_cutoff("2026-11-08T16:00:00+00:00"),
            target=date(2026, 11, 15),
            output_dir=Path(output),
            staging=Path(staging),
            requests=DEFAULT_REQUESTS[:1],
            label="concurrent",
            synthetic=True,
        )
        Path(result).write_text(json.dumps({
            "action": published["action"],
            "value": published["manifest"]["series"][0]["value"],
        }))
        """
    )
    left_result = tmp_path / "left.json"
    right_result = tmp_path / "right.json"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    left = subprocess.Popen(
        [sys.executable, "-c", script, str(ready), str(staging), str(output), str(left_result)],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    right = subprocess.Popen(
        [sys.executable, "-c", script, str(ready), str(staging), str(output), str(right_result)],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    time.sleep(0.2)
    ready.write_text(str(time.time() + 0.3))
    left_code = left.wait(timeout=60)
    right_code = right.wait(timeout=60)
    assert left_code == 0, left.stderr.read()
    assert right_code == 0, right.stderr.read()
    actions = sorted(json.loads(path.read_text())["action"] for path in (left_result, right_result))
    assert actions == ["created", "unchanged"]
    values = {json.loads(path.read_text())["value"] for path in (left_result, right_result)}
    assert values == {40.0}
    directories = [path for path in output.iterdir() if path.is_dir() and not path.name.startswith(".")]
    assert len(directories) == 1
    manifest = json.loads((directories[0] / "manifest.json").read_text())
    seal = json.loads((directories[0] / "seal.json").read_text())
    body = (directories[0] / "manifest.json").read_bytes()
    assert seal["manifest_sha256"] == _sha256(body)
    assert series(manifest, "00060", "00003")["value"] == 40
    assert manifest["catch_outcomes_attached"] is False


def test_real_discharge_week_remains_unavailable_at_the_recorded_cutoff(tmp_path):
    provenance = json.loads((FIXTURE / "provenance.json").read_text())
    body = (FIXTURE / "body.bin").read_bytes()
    seal_bytes = (FIXTURE / "seal.json").read_bytes()
    assert _sha256(body) == provenance["body_sha256"]
    assert _sha256(seal_bytes) == provenance["seal_sha256"]
    seal = json.loads(seal_bytes)
    cutoff = parse_instant(CUTOFF)
    assert parse_instant(seal["response_completed_utc"]) > cutoff
    assert parse_instant(seal["local_archive_available_utc"]) > cutoff
    values, unit = usgs_window_values(body, target=TARGET, parameter_code="00060", statistic_id="00003")
    assert unit == "cubic_feet_per_second"
    assert values == (109000, 117000, 115000, 123000, 140000, 145000, 140000)
    assert seven_day_mean(values) == 127000
    staging = tmp_path / "staging"
    stage_real_fixture(staging)
    result = run_input_bundle(
        cutoff=cutoff,
        target=TARGET,
        output_dir=tmp_path / "out",
        staging=staging,
        requests=DEFAULT_REQUESTS,
        label="real-captured-input",
        synthetic=False,
        capture=False,
    )
    manifest = result["manifest"]
    row = series(manifest, "00060", "00003")
    assert row["value"] is None
    assert row["value"] != 127000
    assert row["usable_for_forecast_input"] is False
    assert row["selector_reason"] == "response_completed_after_cutoff"
    assert row["unavailable_class"] == "unavailable_at_cutoff"
    assert row["source_sha256"] == provenance["body_sha256"]
    evidence = row["measurement_evidence_not_used_as_input"]
    assert [item["date"] for item in evidence] == [day.isoformat() for day in window_days(TARGET)]
    assert [float(item["value"]) for item in evidence] == list(values)
    assert all(item["used_as_input"] is False for item in evidence)
    assert manifest["counts"]["usable"] == 0
    assert manifest["counts"]["unavailable"] == 13
    assert manifest["readiness"] == "inputs_not_ready"
    assert manifest["window_start"] == "2026-11-01"
    assert manifest["window_end"] == "2026-11-07"
    estuary = series(manifest, "water_temperature", "hourly", station="9439040")
    assert estuary["value"] is None
    assert estuary["unavailable_reason"] == ESTUARY_REASON
    saved = json.loads(REAL_REPORT.read_text())
    assert saved["source_sha256"] == provenance["body_sha256"]
    assert saved["source_seal_sha256"] == provenance["seal_sha256"]
    assert saved["cutoff"] == CUTOFF
    assert saved["usgs_discharge"]["value"] is None
    assert saved["usgs_discharge"]["usable_for_forecast_input"] is False
    assert saved["counts"]["usable"] == 0
    assert saved["counts"]["unavailable"] == 13
    assert [item["value"] for item in saved["usgs_discharge"]["measurement_evidence_not_used_as_input"]] == [
        "109000", "117000", "115000", "123000", "140000", "145000", "140000",
    ]
    assert saved["protected_hashes_before"]["environment_feature_table.csv"] == (
        "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
    )
    replay = run_input_bundle(
        cutoff=cutoff,
        target=TARGET,
        output_dir=tmp_path / "out",
        staging=tmp_path / "newer-staging",
        requests=DEFAULT_REQUESTS,
        label="real-captured-input",
        synthetic=False,
    )
    assert replay["action"] == "unchanged"
    assert replay["consulted_staging"] is False
    assert replay["manifest"]["series"][0]["value"] is None


def test_checker_accepts_a_measured_zero_and_rejects_five_defects(tmp_path):
    request = (request_for("00060", "00003"),)
    zero = tmp_path / "zero"
    seal_rows(zero / "staging", _week(["0"] * 7), response=RESPONSE, archive=ARCHIVE)
    body, seal = body_and_seal(zero / "staging")
    zero_result = run_bundle(zero / "staging", zero / "out", requests=request, label="zero")
    zero_claim = _discharge_claim(body, seal, clocks_allow=True)
    check_bundle(zero_result["manifest"], _bundle_claim((zero_claim,), readiness="research_inputs_ready_for_inspection"))
    assert series(zero_result["manifest"], "00060", "00003")["value"] == 0

    approved = tmp_path / "approved"
    seal_rows(approved / "staging", _week(["10", "20", "30", "40", "50", "60", "70"]), response=RESPONSE, archive=ARCHIVE)
    body, seal = body_and_seal(approved / "staging")
    approved_result = run_bundle(approved / "staging", approved / "out", requests=request, label="approved")
    approved_claim = _discharge_claim(body, seal, clocks_allow=True)
    approved_bundle = _bundle_claim((approved_claim,), readiness="research_inputs_ready_for_inspection")
    check_bundle(approved_result["manifest"], approved_bundle)

    shifted = json.loads(json.dumps(approved_result["manifest"]))
    shifted["window_start"] = "2026-11-02"
    with pytest.raises(AcceptanceDefect, match="window_shift"):
        check_bundle(shifted, approved_bundle)

    substituted = json.loads(json.dumps(approved_result["manifest"]))
    substituted["series"][0]["units"] = "degrees_celsius"
    with pytest.raises(AcceptanceDefect, match="unit_substitution"):
        check_bundle(substituted, approved_bundle)

    stale_hash = json.loads(json.dumps(approved_result["manifest"]))
    stale_hash["series"][0]["source_sha256"] = "0" * 64
    with pytest.raises(AcceptanceDefect, match="stale_source_hash"):
        check_bundle(stale_hash, approved_bundle)

    gap = tmp_path / "gap"
    gap_rows = [row for row in _week(["10", "20", "30", "40", "50", "60", "70"]) if row[0] != "2026-11-04"]
    seal_rows(gap / "staging", gap_rows, response=RESPONSE, archive=ARCHIVE)
    gap_body, gap_seal = body_and_seal(gap / "staging")
    gap_result = run_bundle(gap / "staging", gap / "out", requests=request, label="gap")
    gap_claim = _discharge_claim(gap_body, gap_seal, clocks_allow=True, unavailable_reason="internal_gap")
    gap_bundle = _bundle_claim((gap_claim,), readiness="inputs_not_ready")
    check_bundle(gap_result["manifest"], gap_bundle)
    zeroed = json.loads(json.dumps(gap_result["manifest"]))
    zeroed["series"][0]["value"] = 0
    zeroed["series"][0]["usable_for_forecast_input"] = True
    with pytest.raises(AcceptanceDefect, match="missing_converted_to_zero"):
        check_bundle(zeroed, gap_bundle)

    late = tmp_path / "late"
    seal_rows(
        late / "staging", _week(["10", "20", "30", "40", "50", "60", "70"]),
        response="2026-11-15T20:00:00+00:00", archive="2026-11-15T20:01:00+00:00",
    )
    late_body, late_seal = body_and_seal(late / "staging")
    late_result = run_bundle(late / "staging", late / "out", requests=request, label="late")
    late_claim = _discharge_claim(
        late_body, late_seal, clocks_allow=False, unavailable_reason="response_completed_after_cutoff",
    )
    late_bundle = _bundle_claim((late_claim,), readiness="inputs_not_ready")
    check_bundle(late_result["manifest"], late_bundle)
    admitted = json.loads(json.dumps(late_result["manifest"]))
    admitted["series"][0]["value"] = 40
    admitted["series"][0]["usable_for_forecast_input"] = True
    with pytest.raises(AcceptanceDefect, match="after_cutoff_admitted"):
        check_bundle(admitted, late_bundle)
