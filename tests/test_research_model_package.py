import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from chrome_ai.benchmark import FEATURE_SETS, make_models
from chrome_ai.research_model_package import (
    MODEL_SCHEMA,
    COHO_SCHEMA,
    EvaluationReportError,
    build_chinook_json,
    build_coho_baseline_json,
    check_robustness,
    run_local,
    score_ridge_json,
)


def _selected():
    rows = []
    for year in range(2014, 2027):
        for day in range(1, 32):
            high = 7 + (year % 3) * 0.2 + (day % 4) * .1
            low = -1 + day % 3 * .12
            chinook_rate = .1 + day * .003 + .006 * (high - low)
            coho_rate = .1 + .002 * day + .01 * (year % 3)
            rows.append({
                "date": f"{year}-08-{day:02d}", "year": year,
                "august_day": day,
                "tide_high_ft": high, "tide_low_ft": low,
                "tide_range_ft": high - low,
                "chinook_cpue": chinook_rate,
                "coho_cpue": coho_rate,
            })
    return pd.DataFrame(rows)


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_versioned_json_coefficients_reproduce_original_ridge():
    data = _selected()
    meta = {
        "pooled_skill_pct": 9.34,
        "years_model_beats_seasonal": 9,
    }
    spec, numerical_difference = build_chinook_json(
        data, {"view_sha256": "synthetic-research-only"}, meta
    )
    assert spec["schema"] == MODEL_SCHEMA
    assert spec["approved_for_modeling"] is False
    assert spec["live_forecast_enabled"] is False
    assert spec["training_years"] == list(range(2014, 2027))
    assert spec["sample_count"] == 13 * 31
    assert spec["historical_scores"]["full_year_selection_was_posthoc"]
    assert spec["features_in_order"] == FEATURE_SETS["season_tides"]
    x = data[FEATURE_SETS["season_tides"]].to_numpy()
    trained = make_models()["ridge"].fit(x, data.chinook_cpue)
    spec_pred = score_ridge_json(spec, x, year=2026, allow_historical_matrix=True)
    np.testing.assert_allclose(
        spec_pred, np.maximum(0, trained.predict(x)), rtol=0, atol=1e-10
    )
    assert numerical_difference < 1e-10


def test_research_ridge_cannot_score_future_or_arbitrary_features():
    spec, _ = build_chinook_json(
        _selected(), {}, {"pooled_skill_pct": 9, "years_model_beats_seasonal": 9}
    )
    x = np.array([[10, 7, -1, 8]], dtype=float)
    with pytest.raises(EvaluationReportError, match="archived"):
        score_ridge_json(spec, x, year=2027, allow_historical_matrix=True)
    with pytest.raises(EvaluationReportError, match="Arbitrary"):
        score_ridge_json(spec, x, year=2026)
    with pytest.raises(EvaluationReportError, match="archived"):
        score_ridge_json(
            dict(spec, live_forecast_enabled=True), x,
            year=2026, allow_historical_matrix=True
        )
    with pytest.raises(EvaluationReportError, match="4-column"):
        score_ridge_json(spec, x[:, :3], year=2026, allow_historical_matrix=True)
    with pytest.raises(EvaluationReportError, match="4-column"):
        score_ridge_json(
            spec, np.full((2, 4), np.nan),
            year=2026, allow_historical_matrix=True
        )


def test_coho_research_baseline_is_explicitly_non_deployable():
    spec = build_coho_baseline_json(_selected(), {"view_sha256": "mock"})
    assert spec["schema"] == COHO_SCHEMA
    assert spec["approved_for_modeling"] is False
    assert spec["live_forecast_enabled"] is False
    assert spec["2027_prospective_outcomes_used"] is False
    assert spec["historical_years"] == list(range(2014, 2027))
    assert len(spec["historical_august_day_means"]) == 31
    assert np.isfinite(spec["historical_august_day_means"]).all()


def _robustness(tmp_path, input_hashes):
    summary = pd.DataFrame({
        "species": ["chinook", "coho"],
        "model": ["ridge", "tree_depth_2"],
        "feature_set": ["season_tides", "season"],
        "holdout_years": [11, 11],
        "years_model_beats_seasonal": [9, 6],
        "pooled_skill_pct": [9.34, .1],
        "selection_after_observing_historical_scores": [True, True],
    })
    sources = {
        "summary": ("year_block_robustness_summary.csv", summary),
        "year_errors": ("selected_year_errors.csv", summary),
        "leave_one_year_out": ("leave_one_year_out.csv", summary),
        "year_resampling": ("year_resampling_10000.csv", summary),
    }
    files = {}
    for name, (filename, df) in sources.items():
        f = tmp_path / filename
        df.to_csv(f, index=False)
        files[name] = _hash(f)
    manifest = {
        "status": "historical_post_selection_sensitivity_only",
        "approved_for_modeling": False,
        "models_trained_or_saved": False,
        "predictions_published": False,
        "2027_data_used": False,
        "resampling_cluster": "whole_heldout_fishing_year",
        "bootstrap_replicates": 10000,
        "original_source_sha256": input_hashes,
        "output_sha256": files,
    }
    (tmp_path / "robustness_manifest.json").write_text(json.dumps(manifest))
    return manifest


def test_package_requires_verified_real_research_lineage(tmp_path):
    hashes = {"historical_sha256": "synthetic-source"}
    _robustness(tmp_path, hashes)
    _, row = check_robustness(tmp_path, hashes)
    assert row["pooled_skill_pct"] == pytest.approx(9.34)
    with pytest.raises(EvaluationReportError, match="lineage"):
        check_robustness(tmp_path, {"historical_sha256": "other"})
    f = tmp_path / "selected_year_errors.csv"
    f.write_bytes(f.read_bytes() + b"changed")
    with pytest.raises(EvaluationReportError, match="SHA mismatch"):
        check_robustness(tmp_path, hashes)


def test_end_to_end_package_writes_hashes_and_no_executable_pickle(tmp_path, monkeypatch):
    import chrome_ai.research_model_package as package

    original = _selected()
    view = original.copy()
    qa = pd.DataFrame()
    hashes = {"view_sha256": "fixture"}
    checks = {
        "chinook": {"research_rows": len(original), "years": list(range(2014, 2027))},
        "coho": {"research_rows": len(original), "years": list(range(2014, 2027))},
    }
    _robustness(tmp_path / "robust", hashes) if (tmp_path / "robust").exists() else (
        (tmp_path / "robust").mkdir(), _robustness(tmp_path / "robust", hashes)
    )
    monkeypatch.setattr(
        package, "load_audited_views", lambda *_args: (view, qa, hashes)
    )
    monkeypatch.setattr(
        package, "select_audited_august",
        lambda _view, _qa, species: (original, checks[species]),
    )
    out = tmp_path / "model_package"
    meta = run_local(
        tmp_path / "unused", tmp_path / "unused",
        tmp_path / "unused", tmp_path / "robust", out,
    )
    assert meta["status"] == "portfolio_demonstration_only"
    assert meta["source_data_approved_for_modeling"] is False
    assert meta["production_deployment_allowed"] is False
    assert meta["future_inference_allowed"] is False
    assert meta["2027_outcomes_used"] is False
    assert set(meta["package_sha256"]) == {"chinook", "coho"}
    for key, name in (
        ("chinook", "experimental_chinook_ridge.json"),
        ("coho", "experimental_coho_seasonal.json"),
    ):
        assert _hash(out / name) == meta["package_sha256"][key]
    assert sorted(x.name for x in out.iterdir()) == [
        "experimental_chinook_ridge.json",
        "experimental_coho_seasonal.json",
        "research_package_manifest.json",
    ]
