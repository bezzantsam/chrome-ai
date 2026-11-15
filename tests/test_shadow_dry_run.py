from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from chrome_ai.forecast_attestation import verify_issuance
from chrome_ai.shadow_dry_run import (
    COMMAND, DEFAULT_AS_OF, PINNED_RESEARCH_CANDIDATE_SHA256, REHEARSAL_COMMAND,
    DryRunError, _run_frozen_replay, _write_json, canonical_bytes, evaluate_later,
    main, require_source_provenance, run_local_dry_run, sha, synthetic_tides,
)
from chrome_ai.shadow_forecast import sha as forecast_sha


AS_OF = datetime.fromisoformat(DEFAULT_AS_OF)


def _run(tmp_path, **kwargs):
    raw = kwargs.pop("source_raw", synthetic_tides())
    as_of = kwargs.pop("as_of", AS_OF)
    if "reference_clock" in kwargs:
        reference_clock = kwargs.pop("reference_clock")
    else:
        reference_clock = as_of
    output_root = kwargs.pop("output_root", None)
    if output_root is None:
        output_root = tmp_path / f"case-{len(list(tmp_path.iterdir()))}"
    mode = kwargs.pop("mode", "synthetic")
    source_provenance = kwargs.pop("source_provenance", None)
    model_path = kwargs.pop("model_path", None)
    claimed_sha256 = kwargs.pop("claimed_sha256", sha(raw))
    retrieved_at = kwargs.pop(
        "retrieved_at", as_of - timedelta(hours=1) if as_of.tzinfo else AS_OF,
    )
    attached_rows = kwargs.pop("attached_rows", None)
    source_kind = kwargs.pop("source_kind", "astronomical_prediction")
    max_observation_age = kwargs.pop("max_observation_age", timedelta(hours=48))
    if kwargs:
        raise AssertionError(f"unused arguments: {sorted(kwargs)}")
    return run_local_dry_run(
        source_raw=raw,
        claimed_sha256=claimed_sha256,
        retrieved_at=retrieved_at,
        as_of=as_of,
        output_root=output_root,
        reference_clock=reference_clock,
        attached_rows=attached_rows,
        source_kind=source_kind,
        max_observation_age=max_observation_age,
        model_path=model_path,
        mode=mode,
        source_provenance=source_provenance,
    )


def _attachment(**overrides):
    row = {
        "source": "usgs",
        "target": "discharge",
        "date": "2026-08-01",
        "available_at": AS_OF - timedelta(hours=2),
        "value": 12000,
        "marker": "SENTINEL_CREEL_NOT_A_FEATURE",
    }
    row.update(overrides)
    return row


def test_dry_run_freezes_a_seven_day_synthetic_issuance(tmp_path):
    result = _run(tmp_path, attached_rows=[_attachment(
        observed_cpue=0.25, actual_cpue=0.25,
    )])
    seal = result["seal"]
    folder = Path(result["saved_to"])
    assert seal["as_of_utc"] == "2027-07-25T20:00:00+00:00"
    assert seal["primary_scoring_target_date"] == "2027-08-01"
    assert seal["primary_horizon_calendar_days"] == 7
    assert seal["prediction_rows"] == 31
    assert seal["feature_columns"] == [
        "august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft",
    ]
    assert seal["observation_rows_supplied"] == 1
    assert seal["observation_rows_used_as_features"] == 0
    assert seal["mode"] == "synthetic"
    assert seal["synthetic_acceptance"] is True
    assert seal["designated_scoring_records"] == 1
    assert seal["simulated_clock"] is True
    assert seal["historical_forecast_issuance"] is False
    assert seal["source_capture_is_the_simulated_as_of"] is False
    assert seal["source_capture_mode"] == "synthetic_fixture_not_a_live_capture"
    assert seal["real_fisheries_performance"] is False
    assert seal["prospective_skill_claim"] is False
    assert seal["cpue_is_catch_probability"] is False
    assert seal["odfw_encounter_cpue_used"] is False
    assert seal["approved_for_paid_forecasts"] is False
    assert seal["remote_immutable_storage_verified"] is False
    assert seal["synthetic_model_matches_pinned_research_candidate"] is False
    assert seal["model_artifact_sha256"] != PINNED_RESEARCH_CANDIDATE_SHA256
    assert result["primary_row"]["forecast_date_local"] == "2027-08-01"
    assert result["primary_row"]["predicted_retained_chinook_cpue"] >= 0
    ledger = (folder / "issued_shadow_predictions.jsonl").read_text()
    assert "SENTINEL_CREEL_NOT_A_FEATURE" not in ledger
    assert "actual_cpue" not in ledger
    assert "observed_cpue" not in ledger
    assert "odfw" not in ledger
    manifest = json.loads((folder / "issuance_manifest.json").read_text())
    assert manifest["primary_scoring_horizon_calendar_days"] == 7
    assert manifest["primary_scoring_target_date"] == "2027-08-01"
    assert manifest["non_primary_rows_are_not_the_scoring_vintage"] is True
    assert manifest["source_capture_mode"] == "synthetic_fixture_not_a_live_capture"
    scoring = [
        json.loads(line)["forecast_date_local"]
        for line in ledger.splitlines()
        if json.loads(line)["forecast_date_local"] == "2027-08-01"
    ]
    assert scoring == ["2027-08-01"]
    evidence = verify_issuance(folder, Path(result["model_path"]))
    assert evidence["forecast_dates"][0].isoformat() == "2027-08-01"
    assert evidence["forecast_dates"][-1].isoformat() == "2027-08-31"
    manifest_bytes = (folder / "issuance_manifest.json").read_bytes()
    evaluate_later(folder, [], evaluated_at=AS_OF + timedelta(days=1))
    assert (folder / "issuance_manifest.json").read_bytes() == manifest_bytes


def test_replay_is_byte_identical_and_pacific_date_controls_the_horizon(tmp_path):
    first = _run(tmp_path, output_root=tmp_path / "a")
    second = _run(tmp_path, output_root=tmp_path / "b")
    assert first["seal_sha256"] == second["seal_sha256"]
    assert first["seal"]["prediction_ledger_sha256"] == second["seal"]["prediction_ledger_sha256"]
    ledger_a = (Path(first["saved_to"]) / "issued_shadow_predictions.jsonl").read_bytes()
    ledger_b = (Path(second["saved_to"]) / "issued_shadow_predictions.jsonl").read_bytes()
    assert ledger_a == ledger_b
    # 2027-08-01 06:30 UTC is still 2027-07-31 23:30 Pacific.
    boundary = datetime(2027, 8, 1, 6, 30, tzinfo=timezone.utc)
    shifted = _run(
        tmp_path, output_root=tmp_path / "boundary",
        as_of=boundary, reference_clock=boundary,
        retrieved_at=boundary - timedelta(hours=1),
    )
    assert shifted["seal"]["primary_scoring_target_date"] == "2027-08-07"
    assert shifted["seal"]["prediction_rows"] == 31


def test_missing_duplicate_stale_checksum_and_timestamp_failures(tmp_path):
    raw = synthetic_tides()
    with pytest.raises(DryRunError, match="Missing source snapshot"):
        _run(tmp_path, source_raw=b"   \n")
    with pytest.raises(DryRunError, match="Checksum mismatch"):
        _run(tmp_path, claimed_sha256="0" * 64)
    duplicate = raw.decode() + raw.decode().splitlines()[1] + "\n"
    with pytest.raises(DryRunError, match="Duplicate natural key"):
        _run(tmp_path, source_raw=duplicate.encode(), claimed_sha256=forecast_sha(duplicate.encode()))
    with pytest.raises(DryRunError, match="Duplicate natural key"):
        _run(tmp_path, attached_rows=[_attachment(), _attachment()])
    with pytest.raises(DryRunError, match="Stale observation"):
        _run(
            tmp_path,
            source_kind="observation",
            retrieved_at=AS_OF - timedelta(days=10),
        )
    with pytest.raises(DryRunError, match="Stale observation"):
        _run(tmp_path, attached_rows=[_attachment(
            available_at=AS_OF - timedelta(days=3),
        )])
    with pytest.raises(DryRunError, match="Forecast as-of must be timezone-aware"):
        _run(tmp_path, as_of=AS_OF.replace(tzinfo=None), reference_clock=None)
    with pytest.raises(DryRunError, match="Forecast as-of is after the reference clock"):
        _run(tmp_path, reference_clock=AS_OF - timedelta(minutes=1))
    with pytest.raises(DryRunError, match="Snapshot retrieved after the forecast as-of"):
        _run(tmp_path, retrieved_at=AS_OF + timedelta(minutes=5))
    with pytest.raises(DryRunError, match="Future observation"):
        _run(tmp_path, attached_rows=[_attachment(
            date="2027-08-03",
            available_at=AS_OF - timedelta(hours=1),
        )])
    with pytest.raises(DryRunError, match="Future observation"):
        _run(tmp_path, attached_rows=[_attachment(
            available_at=AS_OF + timedelta(minutes=1),
        )])
    with pytest.raises(DryRunError, match="ODFW encounter CPUE is a different target"):
        _run(tmp_path, attached_rows=[_attachment(
            source="odfw", target="encounter_cpue",
        )])
    with pytest.raises(DryRunError, match="ODFW encounter CPUE is a different target"):
        _run(tmp_path, attached_rows=[_attachment(
            source="wdfw", target="encounter_cpue",
        )])
    late = datetime(2027, 8, 25, 20, tzinfo=timezone.utc)
    with pytest.raises(DryRunError, match="Missing exact primary scoring horizon"):
        _run(tmp_path, as_of=late, reference_clock=late, retrieved_at=late - timedelta(hours=1))


def test_later_evaluation_uses_only_the_sealed_primary_wdfw_row(tmp_path):
    result = _run(tmp_path)
    folder = Path(result["saved_to"])
    pred = result["primary_row"]["predicted_retained_chinook_cpue"]
    manifest = (folder / "issuance_manifest.json").read_bytes()
    report = evaluate_later(
        folder,
        [
            {
                "source": "wdfw",
                "target": "retained_cpue",
                "forecast_date_local": "2027-08-01",
                "sample_status": "observed_retained_cpue",
                "observed_cpue": 0.25,
                "available_at": datetime(2027, 8, 2, 18, tzinfo=timezone.utc),
            },
            {
                "source": "wdfw",
                "target": "retained_cpue",
                "forecast_date_local": "2027-08-02",
                "sample_status": "observed_retained_cpue",
                "observed_cpue": 0.9,
                "available_at": datetime(2027, 8, 3, 18, tzinfo=timezone.utc),
            },
        ],
        evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        evaluation_output=tmp_path / "evaluations" / "score.json",
    )
    assert report["scored_primary_days"] == 1
    assert report["non_primary_outcomes_ignored"] == 1
    assert report["mae"] == pytest.approx(abs(pred - 0.25))
    sampled_zero = evaluate_later(
        folder,
        [{
            "source": "wdfw",
            "target": "retained_cpue",
            "forecast_date_local": "2027-08-01",
            "sample_status": "observed_retained_cpue",
            "observed_cpue": 0.0,
            "available_at": datetime(2027, 8, 2, 18, tzinfo=timezone.utc),
        }],
        evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
    )
    assert sampled_zero["scored_primary_days"] == 1
    assert sampled_zero["missing_primary_days"] == 0
    assert sampled_zero["mae"] == pytest.approx(abs(pred - 0.0))
    assert (folder / "issuance_manifest.json").read_bytes() == manifest
    assert report["real_fisheries_performance"] is False
    assert report["prospective_skill_claim"] is False
    assert report["cpue_is_catch_probability"] is False
    assert report["synthetic_acceptance"] is True
    assert (folder / "issuance_manifest.json").read_bytes() == manifest
    stored = json.loads((tmp_path / "evaluations" / "score.json").read_text())
    assert stored["mae"] == report["mae"]
    with pytest.raises(DryRunError, match="Frozen record already exists"):
        _run(tmp_path, output_root=Path(result["model_path"]).parent)


def test_evaluation_rejects_leaks_rewrites_and_false_zeros(tmp_path):
    result = _run(tmp_path)
    folder = Path(result["saved_to"])
    observed = {
        "source": "wdfw",
        "target": "retained_cpue",
        "forecast_date_local": "2027-08-01",
        "sample_status": "observed_retained_cpue",
        "observed_cpue": 0.2,
        "available_at": datetime(2027, 8, 2, 18, tzinfo=timezone.utc),
    }
    with pytest.raises(DryRunError, match="Outcome available before the frozen forecast"):
        early = dict(observed, available_at=AS_OF - timedelta(hours=2))
        evaluate_later(folder, [early], evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc))
    with pytest.raises(DryRunError, match="Same-day observation is not a completed outcome"):
        same_day = dict(observed, available_at=datetime(2027, 8, 1, 20, tzinfo=timezone.utc))
        evaluate_later(folder, [same_day], evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc))
    with pytest.raises(DryRunError, match="Evaluation before the observation was available"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 2, 17, tzinfo=timezone.utc),
        )
    with pytest.raises(DryRunError, match="ODFW encounter CPUE is a different target"):
        evaluate_later(
            folder,
            [dict(observed, source="odfw", target="encounter_cpue")],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    for status in ("retention_closed", "not_sampled", "unsampled", "zero_effort", "missing"):
        with pytest.raises(DryRunError, match="Closed or missing catch is not a zero"):
            evaluate_later(
                folder,
                [dict(observed, sample_status=status, observed_cpue=0)],
                evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
            )
    missing = evaluate_later(
        folder,
        [dict(observed, sample_status="not_sampled", observed_cpue=None)],
        evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
    )
    assert missing["scored_primary_days"] == 0
    assert missing["missing_primary_days"] == 1
    assert missing["mae"] is None
    manifest = folder / "issuance_manifest.json"
    original = manifest.read_bytes()
    payload = json.loads(original)
    payload["issued_at_utc"] = "2027-08-02T00:00:00+00:00"
    manifest.write_text(json.dumps(payload))
    with pytest.raises(DryRunError, match="Frozen record changed"):
        evaluate_later(folder, [observed], evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc))
    manifest.write_bytes(original)
    seal = json.loads((folder / "dry_run_seal.json").read_text())
    seal["body"]["issued_at_utc"] = "2027-08-02T00:00:00+00:00"
    (folder / "dry_run_seal.json").write_text(json.dumps(seal))
    with pytest.raises(DryRunError, match="Frozen record changed"):
        evaluate_later(folder, [observed], evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc))


def test_refuses_artifact_and_main_checkout_writes(tmp_path):
    with pytest.raises(DryRunError, match="artifacts"):
        _run(tmp_path, output_root=tmp_path / "artifacts" / "dry")
    main = Path("/Users/sambezzant/chrome-ai")
    if main.is_dir():
        target = main / "outputs" / "shadow_dry_run_should_not_exist"
        with pytest.raises(DryRunError, match="main Chrome.ai checkout"):
            _run(tmp_path, output_root=target)
        assert not target.exists()


def test_command_constant_is_the_local_acceptance_entry():
    assert COMMAND.startswith("python -m chrome_ai.shadow_dry_run ")
    assert "research_results/shadow_dry_run_acceptance.json" in COMMAND
    assert "--mode rehearsal" in REHEARSAL_COMMAND
    assert "research_results/shadow_release_rehearsal.json" in REHEARSAL_COMMAND


def _provenance(raw, **overrides):
    body = {
        "source_url": (
            "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
            "?product=predictions&station=9439040&datum=MLLW&units=english"
            "&time_zone=lst_ldt"
        ),
        "captured_at": datetime(2026, 11, 11, 8, 34, 14, tzinfo=timezone.utc),
        "source_sha256": sha(raw),
        "station": "9439040",
        "datum": "MLLW",
        "units": "feet",
        "timezone": "America/Los_Angeles",
    }
    body.update(overrides)
    return body


def test_bad_inputs_fail_before_any_issuance_directory(tmp_path):
    root = tmp_path / "checksum"
    with pytest.raises(DryRunError, match="Checksum mismatch"):
        _run(tmp_path, output_root=root, claimed_sha256="0" * 64)
    assert not root.exists()

    fixture = synthetic_tides()
    synthetic_root = tmp_path / "synthetic-as-frozen"
    with pytest.raises(DryRunError, match="Synthetic tide fixture cannot satisfy a frozen-candidate replay"):
        _run(
            tmp_path, output_root=synthetic_root, source_raw=fixture,
            mode="frozen_candidate", model_path=tmp_path / "missing-model.json",
        )
    assert not synthetic_root.exists()

    raw = b"not-the-synthetic-fixture\n"
    missing_prov = tmp_path / "missing-provenance"
    with pytest.raises(DryRunError, match="Missing source-attributed tide snapshot"):
        _run(
            tmp_path, output_root=missing_prov, source_raw=raw, mode="frozen_candidate",
            model_path=tmp_path / "missing-model.json",
        )
    assert not missing_prov.exists()

    late = tmp_path / "late-capture"
    with pytest.raises(DryRunError, match="Tide snapshot was captured after the forecast as-of"):
        _run(
            tmp_path, output_root=late, source_raw=raw, mode="frozen_candidate",
            model_path=tmp_path / "missing-model.json",
            source_provenance=_provenance(raw, captured_at=AS_OF + timedelta(minutes=1)),
        )
    assert not late.exists()

    absent = tmp_path / "absent-model"
    with pytest.raises(DryRunError, match="Missing frozen Ridge candidate"):
        _run(
            tmp_path, output_root=absent, source_raw=raw, mode="frozen_candidate",
            model_path=tmp_path / "does-not-exist.json",
            source_provenance=_provenance(raw),
        )
    assert not absent.exists()

    bogus = tmp_path / "bogus-model.json"
    bogus.write_text('{"not":"the pinned candidate"}\n')
    before = bogus.read_bytes()
    mismatch = tmp_path / "hash-mismatch"
    with pytest.raises(DryRunError, match="Frozen Ridge candidate SHA-256 mismatch"):
        _run(
            tmp_path, output_root=mismatch, source_raw=raw, mode="frozen_candidate",
            model_path=bogus, source_provenance=_provenance(raw),
        )
    assert not mismatch.exists()
    assert bogus.read_bytes() == before

    naive = _provenance(raw, captured_at=datetime(2026, 11, 11, 8, 34, 14))
    with pytest.raises(DryRunError, match="timezone-aware"):
        require_source_provenance(naive, raw, AS_OF)
    with pytest.raises(DryRunError, match="Missing source-attributed tide snapshot"):
        require_source_provenance(_provenance(raw, station="0000000"), raw, AS_OF)
    with pytest.raises(DryRunError, match="Checksum mismatch"):
        require_source_provenance(_provenance(raw, source_sha256="ab" * 32), raw, AS_OF)


def test_interrupted_run_cannot_overwrite_a_sealed_issuance(tmp_path):
    result = _run(tmp_path)
    folder = Path(result["saved_to"])
    manifest = (folder / "issuance_manifest.json").read_bytes()
    ledger = (folder / "issued_shadow_predictions.jsonl").read_bytes()
    (folder / "dry_run_seal.json").unlink()
    with pytest.raises(DryRunError, match="Frozen record already exists"):
        _run(tmp_path, output_root=Path(result["model_path"]).parent)
    assert (folder / "issuance_manifest.json").read_bytes() == manifest
    assert (folder / "issued_shadow_predictions.jsonl").read_bytes() == ledger


def test_evaluation_fails_closed_on_duplicates_timestamps_and_relabeling(tmp_path):
    result = _run(tmp_path)
    folder = Path(result["saved_to"])
    seal_bytes = (folder / "dry_run_seal.json").read_bytes()
    manifest = (folder / "issuance_manifest.json").read_bytes()
    observed = {
        "source": "wdfw",
        "target": "retained_cpue",
        "forecast_date_local": "2027-08-01",
        "sample_status": "observed_retained_cpue",
        "observed_cpue": 0.2,
        "available_at": datetime(2027, 8, 2, 18, tzinfo=timezone.utc),
    }
    with pytest.raises(DryRunError, match="Duplicate natural key"):
        evaluate_later(
            folder, [observed, dict(observed)],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    with pytest.raises(DryRunError, match="timezone-aware"):
        evaluate_later(
            folder,
            [dict(observed, available_at=datetime(2027, 8, 2, 18))],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    with pytest.raises(DryRunError, match="timezone-aware"):
        evaluate_later(
            folder,
            [dict(observed, available_at="2027-08-02T18:00:00+00:00")],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    with pytest.raises(DryRunError, match="Evaluation must not rewrite the frozen record"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
            evaluation_output=folder / "score.json",
        )
    with pytest.raises(DryRunError, match="cannot be presented as real-candidate"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
            outcome_provenance="wdfw_live_outcome",
        )
    report = evaluate_later(
        folder, [observed],
        evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        evaluation_output=tmp_path / "evaluations" / "once.json",
    )
    assert report["outcome_is_synthetic_fixture"] is True
    assert report["mae_is_synthetic_fixture"] is True
    assert report["real_fisheries_performance"] is False
    assert report["prospective_skill_claim"] is False
    assert report["frozen_record_modified"] is False
    with pytest.raises(DryRunError, match="Frozen record already exists"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
            evaluation_output=tmp_path / "evaluations" / "once.json",
        )
    assert (folder / "issuance_manifest.json").read_bytes() == manifest
    assert (folder / "dry_run_seal.json").read_bytes() == seal_bytes

    ledger = folder / "issued_shadow_predictions.jsonl"
    original_ledger = ledger.read_bytes()
    ledger.write_bytes(original_ledger + b"\n")
    with pytest.raises(DryRunError, match="Frozen record changed"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    ledger.write_bytes(original_ledger)

    payload = json.loads(seal_bytes)
    payload["body"]["real_fisheries_performance"] = True
    payload["seal_sha256"] = sha(canonical_bytes(payload["body"]))
    (folder / "dry_run_seal.json").write_text(json.dumps(payload))
    with pytest.raises(DryRunError, match="cannot be presented as real-candidate"):
        evaluate_later(
            folder, [observed],
            evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        )
    (folder / "dry_run_seal.json").write_bytes(seal_bytes)
    assert (folder / "issuance_manifest.json").read_bytes() == manifest


FROZEN_MODEL = Path(
    "/Users/sambezzant/chrome-ai/artifacts/shadow_models/chinook_ridge_2027_v1.json"
)
CAPTURE_DIR = Path(
    "/Users/sambezzant/chrome-ai/outputs/prospective_shadow/2027/"
    "20261111T083414941082Z-7450d011-fecdac1d"
)


def _canonical_frozen_artifacts_present() -> bool:
    return (
        FROZEN_MODEL.is_file()
        and (CAPTURE_DIR / "noaa_issued_predicted_tides.csv").is_file()
        and (CAPTURE_DIR / "issuance_manifest.json").is_file()
    )


def test_frozen_candidate_fails_closed_when_absent_and_replays_when_present(tmp_path, capsys):
    """Absence fails closed. The pinned replay runs only when the local files exist.

    GitHub does not have the gitignored candidate, so a pass there is only the
    closed-failure half. That pass is not a successful frozen-candidate replay.
    """
    tide = tmp_path / "noaa_issued_predicted_tides.csv"
    tide.write_bytes(b"date,high\n")
    manifest = tmp_path / "issuance_manifest.json"
    manifest.write_text("{}\n")
    model = tmp_path / "missing-ridge.json"
    root = tmp_path / "issuance"
    with pytest.raises(DryRunError, match="Missing frozen Ridge candidate"):
        _run_frozen_replay(
            model=model,
            tide_snapshot=tide,
            tide_manifest=manifest,
            output_root=root,
            as_of=AS_OF,
        )
    assert not root.exists()

    summary = tmp_path / "summary.json"
    cli_root = tmp_path / "cli-issuance"
    with pytest.raises(SystemExit) as exc:
        main([
            "--mode", "frozen-candidate",
            "--model", str(model),
            "--tide-snapshot", str(tide),
            "--tide-manifest", str(manifest),
            "--output-root", str(cli_root),
            "--summary-json", str(summary),
        ])
    assert exc.value.code == 1
    assert not cli_root.exists()
    assert not summary.exists()
    assert "FAILED: Missing frozen Ridge candidate" in capsys.readouterr().err

    rehearsal_root = tmp_path / "rehearsal-missing"
    rehearsal_summary = tmp_path / "rehearsal-summary.json"
    with pytest.raises(SystemExit) as rehearsal_exc:
        main([
            "--mode", "rehearsal",
            "--model", str(model),
            "--tide-snapshot", str(tide),
            "--tide-manifest", str(manifest),
            "--output-root", str(rehearsal_root),
            "--summary-json", str(rehearsal_summary),
        ])
    assert rehearsal_exc.value.code == 1
    assert not rehearsal_root.exists()
    assert not rehearsal_summary.exists()
    assert "FAILED: Missing frozen Ridge candidate" in capsys.readouterr().err

    bogus = tmp_path / "bogus-ridge.json"
    bogus.write_text('{"not":"the pinned candidate"}\n')
    bogus_root = tmp_path / "rehearsal-bogus"
    with pytest.raises(SystemExit) as bogus_exc:
        main([
            "--mode", "rehearsal",
            "--model", str(bogus),
            "--tide-snapshot", str(tide),
            "--tide-manifest", str(manifest),
            "--output-root", str(bogus_root),
            "--summary-json", str(tmp_path / "bogus-summary.json"),
        ])
    assert bogus_exc.value.code == 1
    assert not bogus_root.exists()
    assert "FAILED: Frozen Ridge candidate SHA-256 mismatch" in capsys.readouterr().err

    if _canonical_frozen_artifacts_present():
        _assert_local_pinned_candidate_replay(tmp_path)
        return
    canonical_root = tmp_path / "canonical"
    canonical_summary = tmp_path / "canonical-summary.json"
    with pytest.raises(SystemExit) as canonical_exc:
        main([
            "--mode", "rehearsal",
            "--model", str(FROZEN_MODEL),
            "--tide-snapshot", str(CAPTURE_DIR / "noaa_issued_predicted_tides.csv"),
            "--tide-manifest", str(CAPTURE_DIR / "issuance_manifest.json"),
            "--output-root", str(canonical_root),
            "--summary-json", str(canonical_summary),
        ])
    assert canonical_exc.value.code == 1
    assert not canonical_root.exists()
    assert not canonical_summary.exists()
    canonical_err = capsys.readouterr().err
    assert "FAILED:" in canonical_err
    assert (
        "Missing frozen Ridge candidate" in canonical_err
        or "Missing source-attributed tide snapshot" in canonical_err
    )


def _assert_local_pinned_candidate_replay(tmp_path):
    """Replay the pinned files. Callers run this only when those files exist."""
    tide = CAPTURE_DIR / "noaa_issued_predicted_tides.csv"
    manifest_path = CAPTURE_DIR / "issuance_manifest.json"
    model_before = FROZEN_MODEL.read_bytes()
    capture_before = {
        path.name: path.read_bytes() for path in CAPTURE_DIR.iterdir() if path.is_file()
    }
    assert sha(model_before) == PINNED_RESEARCH_CANDIDATE_SHA256
    copied = tmp_path / "ridge.json"
    copied.write_bytes(model_before)
    with pytest.raises(DryRunError, match="Synthetic acceptance cannot use the frozen Ridge candidate"):
        _run(tmp_path, output_root=tmp_path / "refused", model_path=copied)
    raw = tide.read_bytes()
    manifest = json.loads(manifest_path.read_text())
    provenance = _provenance(
        raw,
        source_url=manifest["source_url"],
        captured_at=datetime.fromisoformat(manifest["issued_at_utc"]),
        source_sha256=manifest["source_sha256"],
    )
    result = _run(
        tmp_path,
        output_root=tmp_path / "replay",
        source_raw=raw,
        mode="frozen_candidate",
        model_path=copied,
        retrieved_at=provenance["captured_at"],
        source_provenance=provenance,
    )
    seal = result["seal"]
    assert seal["mode"] == "frozen_candidate_replay"
    assert seal["synthetic_acceptance"] is False
    assert seal["model_artifact_sha256"] == PINNED_RESEARCH_CANDIDATE_SHA256
    assert seal["model_id"] == "chinook-wdfw-ridge-2014-2026-shadow-v1"
    assert seal["source_sha256"] == manifest["source_sha256"]
    assert seal["source_captured_at_utc"] == manifest["issued_at_utc"]
    assert seal["source_captured_at_is_agency_capture"] is True
    assert seal["as_of_utc"] == "2027-07-25T20:00:00+00:00"
    assert seal["source_captured_at_utc"] != seal["as_of_utc"]
    assert seal["historical_forecast_issuance"] is False
    assert seal["simulated_clock"] is True
    assert seal["real_fisheries_performance"] is False
    assert seal["prospective_skill_claim"] is False
    assert seal["designated_scoring_records"] == 1
    assert seal["primary_scoring_target_date"] == "2027-08-01"
    assert seal["feature_columns"] == [
        "august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft",
    ]
    assert seal["station"] == "9439040"
    assert seal["datum"] == "MLLW"
    assert seal["tide_height_units"] == "feet"
    assert seal["station_time_zone"] == "America/Los_Angeles"
    assert seal["observation_rows_used_as_features"] == 0
    folder = Path(result["saved_to"])
    issued_bytes = (folder / "issuance_manifest.json").read_bytes()
    issued = json.loads(issued_bytes)
    assert issued["source_capture_mode"] == (
        "previously_captured_bytes_replayed_under_simulated_clock"
    )
    assert issued["issued_at_utc"] == "2027-07-25T20:00:00+00:00"
    assert issued["run_id"] != manifest["run_id"]
    report = evaluate_later(
        folder,
        [{
            "source": "wdfw",
            "target": "retained_cpue",
            "forecast_date_local": "2027-08-01",
            "sample_status": "observed_retained_cpue",
            "observed_cpue": 0.25,
            "available_at": datetime(2027, 8, 2, 18, tzinfo=timezone.utc),
        }],
        evaluated_at=datetime(2027, 8, 4, tzinfo=timezone.utc),
        evaluation_output=tmp_path / "evaluations" / "frozen.json",
    )
    assert report["synthetic_acceptance"] is False
    assert report["outcome_is_synthetic_fixture"] is True
    assert report["mae_is_synthetic_fixture"] is True
    assert report["real_fisheries_performance"] is False
    assert report["prospective_skill_claim"] is False
    assert report["frozen_record_modified"] is False
    replayed = _run_frozen_replay(
        model=FROZEN_MODEL,
        tide_snapshot=tide,
        tide_manifest=manifest_path,
        output_root=tmp_path / "manifest-clock",
        as_of=AS_OF,
    )
    assert replayed["seal"]["source_captured_at_utc"] == manifest["issued_at_utc"]
    assert replayed["seal"]["as_of_utc"] != manifest["issued_at_utc"]
    assert replayed["original_capture"]["rehearsal_is_that_issuance"] is False
    assert replayed["seal"]["model_artifact_sha256"] == PINNED_RESEARCH_CANDIDATE_SHA256
    assert FROZEN_MODEL.read_bytes() == model_before
    assert copied.read_bytes() == model_before
    assert {
        path.name: path.read_bytes() for path in CAPTURE_DIR.iterdir() if path.is_file()
    } == capture_before
    assert (folder / "issuance_manifest.json").read_bytes() == issued_bytes


def test_summary_json_keeps_identical_bytes_and_refuses_a_different_record(tmp_path):
    path = tmp_path / "summary.json"
    payload = {"schema": "chrome-ai-shadow-release-rehearsal-v1", "real_fisheries_performance": False}
    _write_json(path, payload)
    original = path.read_bytes()
    _write_json(path, payload)
    assert path.read_bytes() == original
    with pytest.raises(DryRunError, match="Frozen record already exists"):
        _write_json(path, {**payload, "prospective_skill_claim": True})
    assert path.read_bytes() == original


def test_committed_rehearsal_keeps_the_two_modes_separate():
    path = Path("research_results/shadow_release_rehearsal.json")
    if not path.is_file():
        pytest.fail(
            "Committed rehearsal summary is absent. "
            "This failure is not a successful frozen-candidate replay."
        )
    payload = json.loads(path.read_text())
    synthetic = payload["synthetic_acceptance"]
    frozen = payload["frozen_candidate_replay"]
    assert payload["schema"] == "chrome-ai-shadow-release-rehearsal-v1"
    assert payload["real_fisheries_performance"] is False
    assert payload["prospective_skill_claim"] is False
    assert payload["historical_forecast_issuance"] is False
    assert payload["simulated_clock"] is True
    assert synthetic["mode"] == "synthetic"
    assert synthetic["synthetic_acceptance"] is True
    assert synthetic["model_artifact_sha256"] != PINNED_RESEARCH_CANDIDATE_SHA256
    assert synthetic["later_evaluation"]["mae_is_synthetic_fixture"] is True
    assert synthetic["later_evaluation"]["real_fisheries_performance"] is False
    assert frozen["mode"] == "frozen_candidate_replay"
    assert frozen["synthetic_acceptance"] is False
    assert frozen["model_artifact_sha256"] == PINNED_RESEARCH_CANDIDATE_SHA256
    assert frozen["model_id"] == "chinook-wdfw-ridge-2014-2026-shadow-v1"
    assert frozen["simulated_clock"] is True
    assert frozen["historical_forecast_issuance"] is False
    assert frozen["source_captured_at_is_agency_capture"] is True
    assert frozen["source_captured_at_utc"] != frozen["as_of_utc"]
    assert frozen["source_capture_is_the_simulated_as_of"] is False
    assert frozen["primary_scoring_target_date"] == "2027-08-01"
    assert frozen["designated_scoring_records"] == 1
    assert frozen["feature_columns"] == [
        "august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft",
    ]
    assert frozen["station"] == "9439040"
    assert frozen["datum"] == "MLLW"
    assert frozen["tide_height_units"] == "feet"
    assert frozen["station_time_zone"] == "America/Los_Angeles"
    assert frozen["observation_rows_used_as_features"] == 0
    assert frozen["original_capture"]["rehearsal_is_that_issuance"] is False
    assert frozen["original_capture"]["issued_at_utc"] == frozen["source_captured_at_utc"]
    assert frozen["later_evaluation"]["outcome_is_synthetic_fixture"] is True
    assert frozen["later_evaluation"]["real_fisheries_performance"] is False
    assert frozen["later_evaluation"]["prospective_skill_claim"] is False
    assert "/Users/" not in path.read_text()
