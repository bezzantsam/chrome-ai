from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from chrome_ai.forecast_attestation import verify_issuance
from chrome_ai.shadow_dry_run import (
    COMMAND, DEFAULT_AS_OF, PINNED_RESEARCH_CANDIDATE_SHA256, DryRunError,
    evaluate_later, run_local_dry_run, sha, synthetic_tides,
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
    return run_local_dry_run(
        source_raw=raw,
        claimed_sha256=kwargs.pop("claimed_sha256", sha(raw)),
        retrieved_at=kwargs.pop("retrieved_at", as_of - timedelta(hours=1) if as_of.tzinfo else AS_OF),
        as_of=as_of,
        output_root=output_root,
        reference_clock=reference_clock,
        attached_rows=kwargs.pop("attached_rows", None),
        source_kind=kwargs.pop("source_kind", "astronomical_prediction"),
        max_observation_age=kwargs.pop("max_observation_age", timedelta(hours=48)),
        model_path=kwargs.pop("model_path", None),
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
    result = _run(tmp_path, attached_rows=[_attachment()])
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
    assert seal["synthetic_acceptance"] is True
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
    assert "odfw" not in ledger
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
    with pytest.raises(DryRunError, match="Closed or missing catch is not a zero"):
        evaluate_later(
            folder,
            [dict(observed, sample_status="retention_closed", observed_cpue=0)],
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
