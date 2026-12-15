import numpy as np
import pandas as pd
import pytest

from chrome_ai.benchmark import FEATURE_SETS, expanding_year_folds, make_models
from chrome_ai.sunrise_ridge_ablation import (
    EvaluationReportError,
    add_sunrise_alignment,
    historical_sunrise_comparison,
    load_hashed_predicted_tide_events,
    sunrise_local_astoria,
)


def _day(date: str, high: int, low: int):
    sun = sunrise_local_astoria(date)
    return [
        {"datetime_local": sun + pd.Timedelta(minutes=high),
         "type": "H", "predicted_height_ft": 7.0},
        {"datetime_local": sun + pd.Timedelta(minutes=low),
         "type": "L", "predicted_height_ft": -1.0},
    ]


def _source(date: str):
    return {
        "date": date,
        "year": int(date[:4]),
        "august_day": int(date[-2:]),
        "tide_high_ft": 7.0, "tide_low_ft": -1.0,
        "tide_range_ft": 8.0,
        "chinook_cpue": 0.16 + int(date[-2:]) * .004,
    }


def test_near_sunrise_high_low_exact_boundary_with_forecast_only():
    days = ["2024-08-04", "2024-08-05", "2024-08-06", "2024-08-07"]
    data = pd.DataFrame([_source(d) for d in days])
    events = pd.DataFrame(
        _day(days[0], 60, 300) +
        _day(days[1], 61, -55) +
        _day(days[2], 215, -60) +
        _day(days[3], 85, -89)
    )
    enhanced, meta = add_sunrise_alignment(data, events)
    assert enhanced.high_within_60m.tolist() == [1, 0, 0, 0]
    assert enhanced.low_within_60m.tolist() == [0, 1, 1, 0]
    assert enhanced.high60_x_tide_range.tolist() == [8, 0, 0, 0]
    assert enhanced.low60_x_tide_range.tolist() == [0, 8, 8, 0]
    assert meta["frozen_2027_sunrise_window_minutes"] == 150
    assert meta["new_exploratory_window_minutes"] == 60
    assert set(meta["boundary_within_5_minutes_dates"]) == set(days[:3])
    original = data.copy()
    original.chinook_cpue += 10
    again, _ = add_sunrise_alignment(original, events)
    assert again.high_within_60m.tolist() == enhanced.high_within_60m.tolist()
    assert again.low_within_60m.tolist() == enhanced.low_within_60m.tolist()


def test_sunrise_high_low_simultaneous_raises_and_future_2027_is_blocked():
    with pytest.raises(EvaluationReportError, match="2014–2026"):
        sunrise_local_astoria("2027-08-07")
    day = "2024-08-12"
    with pytest.raises(EvaluationReportError, match="simultaneous"):
        add_sunrise_alignment(
            pd.DataFrame([_source(day)]),
            pd.DataFrame(_day(day, 30, -30)),
        )


def _four_year_fixture():
    data, events = [], []
    for year in range(2014, 2019):
        for day in range(1, 16):
            date = f"{year}-08-{day:02d}"
            data.append({
                **_source(date),
                "chinook_cpue": .05 + day * .015 + year % 3 * .007,
                "tide_high_ft": 7 + (day % 4) * .2,
                "tide_low_ft": -1 + (year % 3) * .1,
                "tide_range_ft": 8 + (day % 4) * .2 - (year % 3) * .1,
            })
            # One tide in the 60-minute window or neither; no catch leakage.
            h = 40 if day % 3 == 0 else 200
            l = -40 if day % 3 == 1 else -200
            events.extend(_day(date, h, l))
    data = pd.DataFrame(data).sort_values("date").reset_index(drop=True)
    enhanced, _ = add_sunrise_alignment(data, pd.DataFrame(events))
    archived = []
    seasonal = []
    cols = FEATURE_SETS["season_tides"]
    for holdout, train_idx, test_idx in expanding_year_folds(
        data.year, min_train_years=2
    ):
        model = make_models()["ridge"].fit(
            data.iloc[train_idx][cols],
            data.iloc[train_idx].chinook_cpue,
        )
        predictions = np.maximum(
            0., model.predict(data.iloc[test_idx][cols])
        )
        for date, actual, guess in zip(
            data.iloc[test_idx].date,
            data.iloc[test_idx].chinook_cpue,
            predictions,
        ):
            archived.append({
                "date": date, "species": "chinook",
                "feature_set": "season_tides", "model": "ridge",
                "holdout_year": holdout,
                "actual_cpue": float(actual),
                "predicted_cpue": float(guess),
            })
            seasonal.append({
                "date": date, "species": "chinook",
                "holdout_year": holdout, "actual_cpue": float(actual),
                "seasonal_climatology_predicted_cpue": float(actual) + .06,
            })
    return enhanced, pd.DataFrame(archived), pd.DataFrame(seasonal)


def test_same_holdout_days_original_ridge_predictions_reproduced():
    source, original, seasonal = _four_year_fixture()
    annual, daily, overall = historical_sunrise_comparison(
        source, original, seasonal
    )
    assert set(overall.candidate) == {
        "ridge_original", "ridge_plus_sunrise_60",
        "ridge_plus_sunrise_60_range",
    }
    assert set(annual.holdout_year) == {2016, 2017, 2018}
    assert len(daily) == 3 * 3 * 15
    assert overall.holdout_years.eq(3).all()
    assert overall.test_days.eq(45).all()
    assert overall.experiment_posthoc_unapproved.all()
    base = overall.loc[overall.candidate.eq("ridge_original")].iloc[0]
    assert base.relative_mae_change_vs_original_ridge_pct == pytest.approx(0)
    assert base.original_ridge_pooled_mae == pytest.approx(base.pooled_mae)


def test_refuse_mismatched_archived_predictions_or_source_dates():
    source, archived, seasonal = _four_year_fixture()
    altered = archived.copy()
    altered.loc[0, "predicted_cpue"] = 20
    with pytest.raises(EvaluationReportError, match="Original Ridge re-fit"):
        historical_sunrise_comparison(source, altered, seasonal)
    altered = seasonal.copy()
    altered.loc[0, "actual_cpue"] = 10
    with pytest.raises(EvaluationReportError, match="Seasonal baseline"):
        historical_sunrise_comparison(source, archived, altered)


def test_tide_event_loader_checks_source_year_sha(monkeypatch, tmp_path):
    import chrome_ai.sunrise_ridge_ablation as mod

    event_file = tmp_path / "astoria_predicted_hilo_2024_events.csv"
    pd.DataFrame([
        {"datetime_local": "2024-08-10 06:00", "type": "H",
         "predicted_height_ft": 7.0},
        {"datetime_local": "2024-08-10 12:00", "type": "L",
         "predicted_height_ft": -1.0},
    ]).to_csv(event_file, index=False)
    manifest_path = tmp_path / "astoria_predicted_hilo_2024_manifest.json"
    manifest_path.write_text("{}")
    monkeypatch.setattr(mod, "_is_resumable", lambda *_: {
        "year": 2024, "station": mod.STATION,
        "data_kind": "astronomical_hilo_predictions",
        "approved_for_training": False,
        "raw_sha256": "synthetic-fixture",
    })
    frame, lineage = load_hashed_predicted_tide_events(
        tmp_path, years=(2024,)
    )
    assert len(frame) == 2
    assert lineage["2024"]["station"] == mod.STATION
    with pytest.raises(EvaluationReportError, match="2014–2026"):
        load_hashed_predicted_tide_events(tmp_path, years=(2027,))
    frame.loc[0, "datetime_local"] = frame.loc[1, "datetime_local"]
    frame.to_csv(event_file, index=False)
    with pytest.raises(EvaluationReportError, match="invalid/duplicate"):
        load_hashed_predicted_tide_events(tmp_path, years=(2024,))
