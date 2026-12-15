"""Local, network-free validation of the first attested Chrome-AI cloud importer."""
from datetime import datetime, timezone
import json

import pandas as pd
import pytest

from chrome_ai.shadow_model import create_spec
from chrome_ai.shadow_forecast import issue
from chrome_ai.forecast_attestation import prepare_attestation
from chrome_ai.cloud_import import prepare_import


def _make_package(tmp_path):
    history = []
    for year in range(2014, 2027):
        for day in (1, 10, 20, 30):
            history.append({
                "date": f"{year}-08-{day:02d}", "year": year,
                "august_day": day,
                "tide_high_ft": 8.0 + day / 100,
                "tide_low_ft": -0.8,
                "tide_range_ft": 8.8 + day / 100,
                "chinook_cpue": 0.08 + day / 200 + (year - 2014) / 1000,
            })
    model = create_spec(
        pd.DataFrame(history), {"verified_source": "fixture-sha"},
        created_utc="2026-11-11T08:00:00+00:00",
    )
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(model, indent=2) + "\n")
    source = ["Date Time,Prediction,Type"]
    for day in range(1, 32):
        source.extend([
            f"2027-08-{day:02d} 05:00,{8+day/100:.2f},H",
            f"2027-08-{day:02d} 12:00,-0.80,L",
        ])
    source_raw = ("\n".join(source) + "\n").encode()
    at = datetime(2026, 11, 11, 8, 34, 14, tzinfo=timezone.utc)
    result = issue(
        model_path, tmp_path / "shadow", year=2027,
        fetch=lambda url: source_raw, clock=lambda: at,
    )
    folder = tmp_path / "shadow" / "2027" / result["run_id"]
    attestation = prepare_attestation(
        folder, model_path, tmp_path / "attestations",
        now=datetime(2026, 11, 11, 8, 41, tzinfo=timezone.utc),
    )
    return model_path, folder, attestation


def test_dry_run_verifies_all_raw_bytes_model_and_predictions(tmp_path):
    model_path, folder, attestation = _make_package(tmp_path)
    payload = prepare_import(model_path, folder, attestation)
    assert len(payload["rows"]) == 31
    assert len(payload["blobs"]) == 4
    assert len(payload["expected_hashes"]) == 4
    assert payload["manifest"]["target_outcomes_ingested"] is False
    assert payload["model"]["approved_for_paid_forecasts"] is False
    assert payload["rows"][0]["forecast_date_local"] == "2027-08-01"
    assert payload["rows"][-1]["forecast_date_local"] == "2027-08-31"


def test_reject_tampered_attestation(tmp_path):
    model_path, folder, attestation = _make_package(tmp_path)
    proof = json.loads(attestation.read_text())
    proof["model_sha256"] = "0" * 64
    attestation.write_text(json.dumps(proof))
    with pytest.raises(ValueError, match="Attestation mismatch"):
        prepare_import(model_path, folder, attestation)


def test_reject_tampered_original_source(tmp_path):
    model_path, folder, attestation = _make_package(tmp_path)
    tide = folder / "noaa_issued_predicted_tides.csv"
    tide.write_bytes(tide.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        prepare_import(model_path, folder, attestation)


def test_reject_altered_model_even_if_separate_ledger_unmodified(tmp_path):
    model_path, folder, attestation = _make_package(tmp_path)
    model = json.loads(model_path.read_text())
    model["intercept"] += 0.05
    model_path.write_text(json.dumps(model))
    with pytest.raises(ValueError, match="metadata"):
        prepare_import(model_path, folder, attestation)


def test_reject_unattested_prediction_values(tmp_path):
    model_path, folder, attestation = _make_package(tmp_path)
    ledger = folder / "issued_shadow_predictions.jsonl"
    rows = ledger.read_text().splitlines()
    row = json.loads(rows[0])
    row["predicted_retained_chinook_cpue"] += 0.10
    rows[0] = json.dumps(row)
    ledger.write_text("\n".join(rows) + "\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        prepare_import(model_path, folder, attestation)
