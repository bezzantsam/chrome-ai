from datetime import datetime, timezone
import json

import pandas as pd
import pytest

from chrome_ai.shadow_model import create_spec
from chrome_ai.shadow_forecast import issue
from chrome_ai.forecast_attestation import (
    prepare_attestation, verify_issuance,
)


def _model():
    sample = []
    for y in range(2014, 2027):
        for d in (1, 12, 20):
            sample.append({
                "date": f"{y}-08-{d:02d}", "year": y,
                "august_day": d, "tide_high_ft": 8.1+d/100,
                "tide_low_ft": -0.6+d/200,
                "tide_range_ft": 8.7+d/200,
                "chinook_cpue": 0.08+0.005*d+0.001*(y-2014),
            })
    return create_spec(pd.DataFrame(sample), {"test": "hash"},
                       created_utc="2026-11-11T08:34:00+00:00")


def _tide_csv():
    lines = ["Date Time,Prediction,Type"]
    for d in range(1, 32):
        lines += [
            f"2027-08-{d:02d} 05:00,8.0,H",
            f"2027-08-{d:02d} 12:00,-0.6,L",
        ]
    return ("\n".join(lines)+"\n").encode()


def _issue(tmp_path):
    model = tmp_path/"shadow_model.json"
    model.write_text(json.dumps(_model())+"\n")
    stamp = datetime(2026, 11, 11, 8, 34, 14, tzinfo=timezone.utc)
    result = issue(
        model, tmp_path/"shadow", year=2027,
        fetch=lambda url: _tide_csv(), clock=lambda: stamp)
    return model, tmp_path/"shadow"/"2027"/result["run_id"]


def test_public_commitment_contains_hashes_but_not_daily_values(tmp_path):
    model, folder = _issue(tmp_path)
    dest = prepare_attestation(
        folder, model, tmp_path/"attestations",
        now=datetime(2026, 11, 11, 9, tzinfo=timezone.utc))
    assert dest.is_file()
    contents = json.loads(dest.read_text())
    assert contents["record_count"] == 31
    assert contents["first_forecast_date"] == "2027-08-01"
    assert contents["last_forecast_date"] == "2027-08-31"
    assert contents["contains_forecast_values"] is False
    assert contents["2027_outcomes_included"] is False
    assert "predicted_retained_chinook_cpue" not in dest.read_text()
    assert len(contents["prediction_ledger_sha256"]) == 64
    with pytest.raises(FileExistsError):
        prepare_attestation(folder, model, tmp_path/"attestations")


def test_modified_forecast_ledger_refused(tmp_path):
    model, folder = _issue(tmp_path)
    ledger = folder/"issued_shadow_predictions.jsonl"
    rows = ledger.read_text().splitlines()
    row = json.loads(rows[0])
    row["predicted_retained_chinook_cpue"] = 99
    rows[0] = json.dumps(row)
    ledger.write_text("\n".join(rows)+"\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_issuance(folder, model)


def test_modified_model_and_tide_source_refused(tmp_path):
    model, folder = _issue(tmp_path)
    original = model.read_bytes()
    model.write_bytes(original+b" ")
    with pytest.raises(ValueError, match="metadata"):
        verify_issuance(folder, model)
    model.write_bytes(original)
    raw = folder/"noaa_issued_predicted_tides.csv"
    raw.write_bytes(raw.read_bytes()+b"\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_issuance(folder, model)
