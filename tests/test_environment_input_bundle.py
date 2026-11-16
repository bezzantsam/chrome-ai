"""The environmental-input bundle uses the repaired selector and the seven-day window."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest

from chrome_ai.environment_archive import USGS_SITE
from chrome_ai.environment_input_bundle import (
    BUNDLE_SCHEMA,
    ESTUARY_ACCEPTANCE_COMMIT,
    ESTUARY_PIN_REASON,
    ESTUARY_REPAIR_COMMIT,
    InputBundleError,
    REAL_DEMONSTRATION_SCHEMA,
    SYNTHETIC_ACCEPTANCE_SCHEMA,
    bundle_directory,
    demonstrate_real,
    estuary_dependency_pin,
    parse_target,
    run_input_bundle,
    synthetic_acceptance,
    usgs_feature_collection,
)
from chrome_ai.environment_recovery import PARSER_VERSION, FetchResult, sha256_bytes
from chrome_ai.environment_vintage_snapshot import (
    DEFAULT_REQUESTS,
    FROZEN_RIDGE_SHA256,
    ISSUANCE_SHA256,
    PRESERVED_FEATURE_TABLE_SHA256,
    _UtcClock,
    parse_cutoff,
)
from chrome_ai.environment_feature_table import pacific_calendar_date
from chrome_ai.ndbc_history import SENSOR_NAMES

ROOT = Path(__file__).resolve().parents[1]
TARGET = date(2026, 11, 15)
CUTOFF = "2026-11-08T16:00:00+00:00"
REAL_SEAL = Path(
    "/Users/sambezzant/chrome-ai-worktrees/environment-vintage-snapshots"
    "/artifacts/environment_vintage_snapshots/captures"
    "/d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb"
)
RECOVERY = Path("/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery")
ESTUARY = Path("/Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature")
PINNED = Path("/Users/sambezzant/chrome-ai/artifacts/environment")
RIDGE = Path("/Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json")
ISSUANCE = Path(
    "/Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/20261111T083414941082Z-7450d011-fecdac1d"
)
SYNTHETIC_REPORT = ROOT / "research_results" / "environment_input_rehearsal" / "1" / "synthetic_acceptance.json"
REAL_REPORT = ROOT / "research_results" / "environment_input_rehearsal" / "1" / "real_demonstration.json"


def _run(staging: Path, output: Path, **kwargs):
    return run_input_bundle(
        cutoff=parse_cutoff(kwargs.pop("cutoff", CUTOFF)),
        target=kwargs.pop("target", TARGET),
        output_dir=output,
        staging=staging,
        requests=kwargs.pop("requests", DEFAULT_REQUESTS[:1]),
        label=kwargs.pop("label", "test"),
        synthetic=kwargs.pop("synthetic", True),
        **kwargs,
    )


def test_pacific_cutoff_must_be_the_issue_day(tmp_path):
    assert pacific_calendar_date(parse_cutoff("2026-11-09T07:30:00+00:00")) == date(2026, 11, 8)
    assert pacific_calendar_date(parse_cutoff("2026-11-09T08:30:00+00:00")) == date(2026, 11, 9)
    with pytest.raises(InputBundleError, match="cutoff_pacific_date_is_not_the_issue_cutoff"):
        _run(tmp_path / "staging", tmp_path / "out", cutoff="2026-11-09T08:30:00+00:00")
    with pytest.raises(InputBundleError, match="target_must_be_a_calendar_date"):
        parse_target("2026-11-15T00:00:00+00:00")


def test_synthetic_acceptance_has_positive_controls_and_keeps_rejections_distinct():
    report = synthetic_acceptance()
    assert report["schema"] == SYNTHETIC_ACCEPTANCE_SCHEMA
    assert report["synthetic"] is True
    assert report["positive_controls_usable"] is True
    assert report["rejection_only_is_not_success"] is True
    assert report["model_inference_called"] is False
    assert report["public_forecast_issued"] is False
    scenarios = report["scenarios"]
    assert scenarios["positive_approved_window"] == {
        "eligible_as_approved_observations": True,
        "quality_flag": "approved",
        "usable": True,
        "value": 40.0,
    }
    assert scenarios["positive_provisional_window"]["value"] == 4.0
    assert scenarios["positive_provisional_window"]["quality_flag"] == "provisional"
    assert scenarios["positive_provisional_window"]["eligible_as_approved_observations"] is False
    assert scenarios["positive_provisional_window"]["usable"] is True
    assert scenarios["measured_zero"] == {"usable": True, "value": 0.0}
    assert scenarios["missing_day"]["value"] is None
    assert scenarios["missing_day"]["unavailable_class"] == "incomplete_window"
    assert scenarios["rejected_qc"]["value"] is None
    assert scenarios["rejected_qc"]["unavailable_class"] == "rejected_qc"
    assert scenarios["revision_selects_newer_eligible"]["value"] == 20.0
    assert scenarios["revision_fail_closed"]["value"] is None
    assert scenarios["revision_fail_closed"]["unavailable_reason"] == "older_version_selected_newer_ineligible"
    assert scenarios["stale_observation"]["value"] is None
    assert scenarios["stale_observation"]["stale"] is True
    assert scenarios["corrupted_capture"]["unavailable_reason"] == "hash_mismatch"
    assert scenarios["corrupted_capture"]["value"] is None
    assert scenarios["timezone_boundary"]["still_cutoff_error"] == ""
    assert scenarios["timezone_boundary"]["late_instant_error"] == "cutoff_pacific_date_is_not_the_issue_cutoff"
    assert scenarios["interrupted_run"]["output_action"] == "incomplete_existing_run"
    assert scenarios["interrupted_run"]["seal_was_not_written"] is True
    assert scenarios["interrupted_run"]["partial_was_not_selected"] is True
    assert scenarios["interrupted_run"]["interrupted_capture_count"] == 1
    replay = scenarios["replay_ignores_newer_capture"]
    assert replay["first_action"] == "created"
    assert replay["replay_action"] == "unchanged"
    assert replay["replay_after_newer_action"] == "unchanged"
    assert replay["replay_consulted_staging"] is False
    assert replay["same_manifest_sha256"] is True
    assert replay["replay_value"] == 40.0
    assert replay["newer_label_value"] == 20.0
    assert scenarios["opaque_body_is_not_a_window"]["value"] is None
    assert scenarios["opaque_body_is_not_a_window"]["unavailable_class"] == "unsupported_series"
    separated = scenarios["no_substitution"]
    assert separated["turbidity_mean_value"] == 14.0
    assert separated["turbidity_max_usable"] is False
    assert separated["turbidity_min_usable"] is False
    assert separated["turbidity_median_usable"] is False
    assert separated["river_temperature_usable"] is False
    assert separated["offshore_temperature_usable"] is False
    assert separated["estuary_usable"] is False
    assert separated["estuary_reason"] == ESTUARY_PIN_REASON
    pin = estuary_dependency_pin()
    assert pin["repair_commit"] == ESTUARY_REPAIR_COMMIT
    assert pin["acceptance_commit"] == ESTUARY_ACCEPTANCE_COMMIT
    assert pin["usable_for_forecast_input"] is False
    assert pin["copied_into_this_branch"] is False


def test_replay_does_not_replace_a_sealed_run(tmp_path):
    from chrome_ai.environment_input_bundle import _seal_usgs_rows, _week

    staging = tmp_path / "staging"
    output = tmp_path / "out"
    _seal_usgs_rows(
        staging, _week(["10", "20", "30", "40", "50", "60", "70"]),
        response_completed_utc="2026-11-08T14:00:00+00:00",
        archive_utc="2026-11-08T15:00:00+00:00",
    )
    first = _run(staging, output, label="replay")
    manifest_path = Path(first["path"]) / "manifest.json"
    before = manifest_path.read_bytes()
    _seal_usgs_rows(
        staging, _week(["99"] * 7),
        response_completed_utc="2026-11-08T15:10:00+00:00",
        archive_utc="2026-11-08T15:20:00+00:00",
    )
    second = _run(staging, output, label="replay")
    assert second["action"] == "unchanged"
    assert second["consulted_staging"] is False
    assert manifest_path.read_bytes() == before
    assert second["manifest"]["series"][0]["value"] == 40.0


def test_bounded_capture_retries_and_does_not_backdate_or_touch_legacy_files(tmp_path):
    staging = tmp_path / "staging"
    legacy = staging / "legacy_unsealed.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"old-unsealed")
    legacy_hash = sha256_bytes(legacy.read_bytes())
    rows = [
        ("2026-11-01", "10", "Approved"),
        ("2026-11-02", "20", "Approved"),
        ("2026-11-03", "30", "Approved"),
        ("2026-11-04", "40", "Approved"),
        ("2026-11-05", "50", "Approved"),
        ("2026-11-06", "60", "Approved"),
        ("2026-11-07", "70", "Approved"),
    ]
    body = usgs_feature_collection(rows, parameter="00060", statistic="00003", unit="ft^3/s", series="series-1")
    calls = {"n": 0}
    pauses = []

    def read_once(url: str) -> FetchResult:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("timed out")
        return FetchResult(url=url, http_status=200, body=body, retrieved_utc="", attempts=1)

    clock = _UtcClock(now=lambda: parse_cutoff("2026-11-08T15:00:00+00:00"))
    result = _run(
        staging,
        tmp_path / "out",
        label="capture",
        capture=True,
        clock=clock,
        read_once=read_once,
        pause=pauses.append,
        attempts=2,
        min_interval=1.0,
    )
    row = result["manifest"]["series"][0]
    assert calls["n"] == 2
    assert pauses
    assert row["value"] == 40.0
    assert row["usable_for_forecast_input"] is True
    assert row["parser_version"] == PARSER_VERSION
    assert row["forecast_time_availability_verified"] is False
    assert row["approved_for_training"] is False
    assert result["manifest"]["capture"]["network_used"] is False
    assert result["manifest"]["series"][0]["station"] == USGS_SITE
    sealed = result["manifest"]["capture"]["outcomes"][0]
    assert sealed["sealed"] is True
    assert sealed["synthetic"] is True
    assert sealed["archive_utc"] == "2026-11-08T15:00:00+00:00"
    assert sealed["response_completed_utc"] == sealed["archive_utc"]
    assert legacy.read_bytes() == b"old-unsealed"
    assert sha256_bytes(legacy.read_bytes()) == legacy_hash
    again = _run(
        staging, tmp_path / "out", label="capture", capture=True, read_once=read_once, pause=pauses.append,
    )
    assert again["action"] == "unchanged"
    assert again["consulted_network"] is False
    assert calls["n"] == 2


def test_backdated_capture_is_not_sealed(tmp_path):
    body = usgs_feature_collection(
        [("2026-11-01", "10", "Approved")],
        parameter="00060", statistic="00003", unit="ft^3/s", series="series-1",
    )

    def read_once(url: str) -> FetchResult:
        return FetchResult(
            url=url, http_status=200, body=body, retrieved_utc="2026-11-08T18:00:00+00:00", attempts=1,
        )

    result = _run(
        tmp_path / "staging",
        tmp_path / "out",
        label="backdate",
        capture=True,
        clock=_UtcClock(now=lambda: parse_cutoff("2026-11-08T15:00:00+00:00")),
        read_once=read_once,
        pause=lambda _seconds: None,
        min_interval=0,
    )
    assert result["manifest"]["capture"]["outcomes"][0]["sealed"] is False
    assert "refusing_to_backdate_archive_seal" in result["manifest"]["capture"]["outcomes"][0]["reason"]
    assert list((tmp_path / "staging").glob("captures/*")) == []
    assert result["manifest"]["series"][0]["value"] is None


def test_incomplete_ndbc_capture_is_not_zero_filled(tmp_path):
    header = "#YY MM DD hh mm " + " ".join(SENSOR_NAMES) + "\n"
    line = "2026 11 03 18 00 180 4.0 5.0 1.5 8 6.0 270 1016.0 12.0 11.0 9.0 99.0 1.0\n"
    # SENSOR_NAMES may be longer than this hand-built row. Build the row from the names.
    values = {
        "WDIR": "180", "WSPD": "4.0", "GST": "5.0", "WVHT": "1.5", "DPD": "8", "APD": "6.0",
        "MWD": "270", "PRES": "1016.0", "ATMP": "12.0", "WTMP": "11.0", "DEWP": "9.0",
    }
    measurements = " ".join(values.get(name, "99.0") for name in SENSOR_NAMES)
    body = (header + f"2026 11 03 18 00 {measurements}\n").encode()
    del line
    calls = {"n": 0}

    def read_once(url: str) -> FetchResult:
        calls["n"] += 1
        if "ndbc.noaa.gov" in url:
            return FetchResult(url=url, http_status=200, body=body, retrieved_utc="", attempts=1)
        return FetchResult(url=url, http_status=404, body=b"", retrieved_utc="", attempts=1, error="http_404")

    offshore = tuple(item for item in DEFAULT_REQUESTS if item.family == "ndbc" and item.station == "46029")
    result = _run(
        tmp_path / "staging",
        tmp_path / "out",
        requests=offshore,
        label="ndbc",
        capture=True,
        clock=_UtcClock(now=lambda: parse_cutoff("2026-11-08T15:00:00+00:00")),
        read_once=read_once,
        pause=lambda _seconds: None,
        min_interval=0,
    )
    assert calls["n"] == 1
    temperatures = [item for item in result["manifest"]["series"] if item["parameter_code"] == "WTMP"]
    assert len(temperatures) == 1
    assert temperatures[0]["value"] is None
    assert temperatures[0]["unavailable_class"] == "incomplete_window"
    assert temperatures[0]["usable_for_forecast_input"] is False
    assert all(item["value"] in {None} for item in result["manifest"]["series"])


def test_retry_cap_is_refused(tmp_path):
    with pytest.raises(InputBundleError, match="retries_must_stay_within_the_cap"):
        _run(
            tmp_path / "staging", tmp_path / "out", capture=True, attempts=4,
            read_once=lambda url: FetchResult(url=url, http_status=200, body=b"{}", retrieved_utc=""),
            pause=lambda _seconds: None,
        )


def test_committed_reports_match_the_executed_demonstrations():
    assert SYNTHETIC_REPORT.is_file()
    saved = json.loads(SYNTHETIC_REPORT.read_text())
    fresh = synthetic_acceptance()
    assert saved == fresh
    assert REAL_REPORT.is_file()
    real = json.loads(REAL_REPORT.read_text())
    assert real["schema"] == REAL_DEMONSTRATION_SCHEMA
    assert real["synthetic"] is False
    assert real["success_declared"] is False
    assert real["model_inference_called"] is False
    assert real["catch_outcomes_attached"] is False
    assert real["public_forecast_issued"] is False
    assert real["approved_for_training"] is False
    assert real["protected_hashes_unchanged"] is True
    assert real["protected_hashes_before"] == real["protected_hashes_after"]
    assert real["protected_hashes_before"]["environment_feature_table.csv"] == PRESERVED_FEATURE_TABLE_SHA256
    assert real["protected_hashes_before"]["chinook_ridge_2027_v1.json"] == FROZEN_RIDGE_SHA256
    for name, digest in ISSUANCE_SHA256.items():
        assert real["protected_hashes_before"][name] == digest
    assert real["window_start"] == "2026-11-01"
    assert real["window_end"] == "2026-11-07"
    assert real["issue_cutoff_date"] == "2026-11-08"
    discharge = real["usgs_discharge"]
    assert discharge["usable_for_forecast_input"] is False
    assert discharge["value"] is None
    assert real["counts"]["usable"] == 0
    assert real["counts"]["unavailable"] == len(DEFAULT_REQUESTS)
    evidence = discharge["measurement_evidence_not_used_as_input"]
    assert [item["value"] for item in evidence] == [
        "109000", "117000", "115000", "123000", "140000", "145000", "140000",
    ]
    assert all(item["used_as_input"] is False for item in evidence)
    estuary = next(item for item in real["series"] if item["domain"] == "estuary")
    assert estuary["usable_for_forecast_input"] is False
    assert estuary["unavailable_reason"] == ESTUARY_PIN_REASON
    assert estuary["value"] is None
    river_temperature = next(
        item for item in real["series"]
        if item["parameter_code"] == "00010" and item["statistic_id"] == "00003"
    )
    assert river_temperature["value"] is None
    assert river_temperature["usable_for_forecast_input"] is False
    turbidity = [item for item in real["series"] if item["parameter_code"] == "63680"]
    assert [item["statistic_id"] for item in turbidity] == ["00001", "00002", "00003", "00008"]
    assert all(item["value"] is None for item in turbidity)


def test_real_demonstration_replays_without_changing_protected_bytes(tmp_path):
    required = [REAL_SEAL / "body.bin", REAL_SEAL / "seal.json", RIDGE, ROOT / "research_results" / "environment_feature_table.csv"]
    if not all(path.is_file() for path in required):
        pytest.skip("real seal or protected research files are not on this machine")
    issuance = [ISSUANCE / name for name in ISSUANCE_SHA256]
    if not all(path.is_file() for path in issuance):
        pytest.skip("issuance artifacts are not on this machine")
    extra = [
        ROOT / "research_results" / "environment_vintage_snapshot_demonstration.json",
        ROOT / "research_results" / "environment_vintage_repair" / "2" / "before_after.json",
        ROOT / "docs" / "qa" / "environment-vintage-independent-review.md",
    ]
    report = demonstrate_real(
        seal_dir=REAL_SEAL,
        staging=tmp_path / "staging",
        output_dir=tmp_path / "runs",
        recovery_dir=RECOVERY if RECOVERY.is_dir() else None,
        estuary_dir=ESTUARY if ESTUARY.is_dir() else None,
        pinned_dir=PINNED if PINNED.is_dir() else None,
        preserved_table=ROOT / "research_results" / "environment_feature_table.csv",
        ridge=RIDGE,
        issuance_paths=issuance,
        extra_protected=extra,
    )
    saved = json.loads(REAL_REPORT.read_text())
    assert report["usgs_discharge"] == saved["usgs_discharge"]
    assert report["counts"] == saved["counts"]
    assert report["protected_hashes_before"] == report["protected_hashes_after"]
    replay = run_input_bundle(
        cutoff=parse_cutoff(CUTOFF),
        target=TARGET,
        output_dir=tmp_path / "runs",
        staging=tmp_path / "empty-staging",
        label="real-captured-input",
        synthetic=False,
    )
    assert replay["action"] == "unchanged"
    assert replay["consulted_staging"] is False
    assert replay["manifest"]["counts"] == saved["counts"]


def test_bundle_directory_changes_when_the_cutoff_changes():
    one = bundle_directory(
        Path("out"), cutoff=parse_cutoff(CUTOFF), target=TARGET, requests=DEFAULT_REQUESTS[:1],
        label="same", max_observation_age_days=None, synthetic=True,
    )
    other = bundle_directory(
        Path("out"), cutoff=parse_cutoff("2026-11-09T07:30:00+00:00"), target=TARGET,
        requests=DEFAULT_REQUESTS[:1], label="same", max_observation_age_days=None, synthetic=True,
    )
    assert one.name != other.name
    assert BUNDLE_SCHEMA
