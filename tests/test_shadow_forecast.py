from datetime import datetime, timezone
import json

import numpy as np
import pandas as pd
import pytest

from chrome_ai.shadow_model import (
    FEATURES, create_spec, validate_spec, shadow_predict,
)
from chrome_ai.shadow_forecast import (
    build_shadow_predictions, issue, tide_url, validate_noaa_august,
)


def _model():
    rows = []
    for year in range(2014, 2027):
        for day in (1, 10, 20, 30):
            rows.append({
                "date": f"{year}-08-{day:02d}", "year": year,
                "august_day": day, "tide_high_ft": 8 + year%2 + day/100,
                "tide_low_ft": -1 + day/200,
                "tide_range_ft": 9 + year%2 + day/200,
                "chinook_cpue": 0.1 + .005*day + .003*(year-2014),
            })
    return create_spec(
        pd.DataFrame(rows), {"fixture_sha256": "a"*64},
        created_utc="2026-11-11T08:00:00+00:00"
    )


def _tides(skip_day=None):
    lines = ["Date Time,Prediction,Type"]
    for d in range(1, 32):
        if d == skip_day:
            continue
        lines.append(f"2027-08-{d:02d} 06:00,{8 + d/100:.2f},H")
        lines.append(f"2027-08-{d:02d} 12:00,{-1 + d/100:.2f},L")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_model_version_has_strict_research_shadow_gates():
    spec = _model()
    validate_spec(spec)
    assert spec["max_training_year"] == 2026
    assert spec["training_rows"] == 52
    assert spec["approved_for_paid_forecasts"] is False
    assert spec["frozen_sunrise_2027_experiment_modified"] is False
    assert len(spec["seasonal_reference_by_august_day"]) == 31
    spec["approved_for_paid_forecasts"] = True
    with pytest.raises(ValueError, match="safety contract"):
        validate_spec(spec)


def test_shadow_predictions_are_2027_only_and_fixed_feature_order():
    spec = _model()
    features = pd.DataFrame({
        "august_day": [10],
        "tide_high_ft": [8.1], "tide_low_ft": [-0.9],
        "tide_range_ft": [9.0],
    })
    assert list(features) == list(FEATURES)
    pred = shadow_predict(spec, features, year=2027)
    assert len(pred) == 1 and pred[0] >= 0
    with pytest.raises(ValueError, match="future year"):
        shadow_predict(spec, features, year=2026)
    with pytest.raises(ValueError, match="fixed"):
        shadow_predict(spec, features[reversed(list(FEATURES))], year=2027)


def test_complete_noaa_tides_required_for_all_august_dates():
    daily = validate_noaa_august(_tides(), 2027)
    assert len(daily) == 31
    assert daily.date.iloc[0] == "2027-08-01"
    assert daily.date.iloc[-1] == "2027-08-31"
    with pytest.raises(ValueError, match="incomplete"):
        validate_noaa_august(_tides(skip_day=12), 2027)
    with pytest.raises(ValueError, match="2027"):
        tide_url(2026)


def test_prospective_records_cannot_use_same_day_or_prior_dates():
    spec = _model()
    records = build_shadow_predictions(
        spec, _tides(), forecast_year=2027,
        issued_at_utc=datetime(2027, 8, 11, 18, tzinfo=timezone.utc),
        model_sha256="b"*64, source_sha256="c"*64,
    )
    assert records[0]["forecast_date_local"] == "2027-08-12"
    assert records[-1]["forecast_date_local"] == "2027-08-31"
    assert all(row["observations_used_from_forecast_year"] is False
               for row in records)
    assert all(row["regulation_status"] == "not_verified_for_fishing_date"
               for row in records)
    assert all("actual_cpue" not in row for row in records)
    assert len(set(row["prediction_id"] for row in records)) == len(records)
    with pytest.raises(ValueError, match="No unobserved future"):
        build_shadow_predictions(
            spec, _tides(), forecast_year=2027,
            issued_at_utc=datetime(2027, 9, 2, tzinfo=timezone.utc),
            model_sha256="b"*64, source_sha256="c"*64,
        )


def test_shadow_issuance_is_auditable_and_never_overwrites(tmp_path):
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps(_model(), indent=2)+"\n")
    at = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    fetched = []
    def fetch(url):
        fetched.append(url)
        return _tides()
    dest = tmp_path / "issued"
    report = issue(model_path, dest, year=2027, fetch=fetch, clock=lambda: at)
    assert "product=predictions" in fetched[0]
    assert report["prediction_rows"] == 31
    assert report["model_train_through_year"] == 2026
    assert report["remote_immutable_storage_verified"] is False
    folder = dest / "2027" / report["run_id"]
    assert (folder / "issued_shadow_predictions.jsonl").is_file()
    assert (folder / "noaa_issued_predicted_tides.csv").read_bytes() == _tides()
    with pytest.raises(FileExistsError):
        issue(model_path, dest, year=2027, fetch=fetch, clock=lambda: at)
