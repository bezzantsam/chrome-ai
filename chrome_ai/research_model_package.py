"""Versioned, NONDEPLOYABLE experimental Chrome AI Chinook Ridge model package.

Produces a transparent JSON coefficient artifact rather than unsafe pickle.
Fits only SHA-audited WDFW August 2014–2026 source observations, using the
historically selected Ridge + NOAA PREDICTED tide features. This full-archive
fit is for reproducible portfolio demonstration ONLY: in-sample predictions
are NOT new validation, and no 2027 or future forecast is generated.

Operational release, source approval, or live inference are intentionally
not implemented here. Full historical coefficients are not an approved model.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import sklearn

from .benchmark import FEATURE_SETS, make_models
from .provisional_eval import load_audited_views, select_audited_august
from .seasonal_climatology import previous_year_seasonal_mean
from .yearly_diagnostics import EvaluationReportError

MODEL_SCHEMA = "chrome-ai-experimental-ridge-v1"
COHO_SCHEMA = "chrome-ai-experimental-seasonal-v1"
FEATURES = tuple(FEATURE_SETS["season_tides"])


def _sha(file: Path) -> str:
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()


def check_robustness(robustness_dir: Path, input_hashes: dict) -> tuple[dict, dict]:
    """Require the actual Mac research-result lineage before packaging."""
    folder = Path(robustness_dir)
    manifest_path = folder / "robustness_manifest.json"
    report = json.loads(manifest_path.read_text())
    if (report.get("status") != "historical_post_selection_sensitivity_only"
            or report.get("approved_for_modeling") is not False
            or report.get("models_trained_or_saved") is not False
            or report.get("predictions_published") is not False
            or report.get("2027_data_used") is not False
            or report.get("original_source_sha256") != input_hashes
            or report.get("resampling_cluster") != "whole_heldout_fishing_year"
            or report.get("bootstrap_replicates") != 10000):
        raise EvaluationReportError(
            "Missing/mismatched actual-year robustness and research source lineage"
        )
    for key, filename in (
        ("summary", "year_block_robustness_summary.csv"),
        ("year_errors", "selected_year_errors.csv"),
        ("leave_one_year_out", "leave_one_year_out.csv"),
        ("year_resampling", "year_resampling_10000.csv"),
    ):
        file = folder / filename
        expected = report.get("output_sha256", {}).get(key)
        if not file.is_file() or not expected or _sha(file) != expected:
            raise EvaluationReportError(f"Robustness result SHA mismatch: {filename}")
    rows = pd.read_csv(folder / "year_block_robustness_summary.csv")
    good = rows.loc[
        rows.species.eq("chinook") &
        rows.model.eq("ridge") &
        rows.feature_set.eq("season_tides")
    ]
    if (len(good) != 1
            or int(good.iloc[0].holdout_years) != 11
            or int(good.iloc[0].years_model_beats_seasonal) < 7
            or not np.isfinite(good.iloc[0].pooled_skill_pct)
            or not bool(good.iloc[0].selection_after_observing_historical_scores)):
        raise EvaluationReportError(
            "Expected retrospective 11-year Chinook Ridge audit absent"
        )
    return report, good.iloc[0].to_dict()


def build_chinook_json(
    audited_rows: pd.DataFrame, hashes: dict,
    historical_scores: dict,
) -> tuple[dict, float]:
    """Fit exact benchmark Ridge then serialize scaler/coefficients to plain JSON."""
    if not set(FEATURES + ("date", "year", "chinook_cpue")).issubset(
        audited_rows.columns
    ):
        raise EvaluationReportError("Chinook historical features/target are incomplete")
    years = sorted(int(y) for y in audited_rows.year.unique())
    if (years != list(range(2014, 2027))
            or audited_rows["year"].max() > 2026
            or not pd.to_datetime(audited_rows.date).dt.month.eq(8).all()
            or audited_rows.date.duplicated().any()):
        raise EvaluationReportError("Full research fit must include 2014–2026 August only")
    x = audited_rows[list(FEATURES)].astype(float)
    y = audited_rows.chinook_cpue.astype(float)
    if (not np.isfinite(x.to_numpy()).all()
            or not np.isfinite(y.to_numpy()).all()
            or (y < 0).any()):
        raise EvaluationReportError("Invalid research input for fitted Ridge")
    estimator = make_models()["ridge"]
    estimator.fit(x, y)
    imputer, scaler, ridge = (
        estimator.named_steps["impute"],
        estimator.named_steps["scale"],
        estimator.named_steps["model"],
    )
    spec = {
        "schema": MODEL_SCHEMA,
        "status": "research_only_posthoc_selected_not_production_approved",
        "source": "wdfw",
        "species": "chinook",
        "target": "sampled_legal_retained_chinook_per_sampled_angler",
        "feature_set": "season_tides",
        "features_in_order": list(FEATURES),
        "feature_availability": "calendar and NOAA predicted Astoria tide heights/range",
        "alpha": float(ridge.alpha),
        "intercept": float(np.ravel(ridge.intercept_)[0]),
        "coefficients_standardized": [float(v) for v in np.ravel(ridge.coef_)],
        "imputer_medians": [float(v) for v in imputer.statistics_],
        "scaler_means": [float(v) for v in scaler.mean_],
        "scaler_scales": [float(v) for v in scaler.scale_],
        "prediction_floor": 0.0,
        "sample_count": len(audited_rows),
        "training_years": years,
        "max_training_year": 2026,
        "sklearn_version": sklearn.__version__,
        "input_sha256": hashes,
        "historical_scores": {
            "full_year_selection_was_posthoc": True,
            "seasonal_baseline_error_reduction_pct": float(
                historical_scores["pooled_skill_pct"]
            ),
            "years_better_than_seasonal": int(
                historical_scores["years_model_beats_seasonal"]
            ),
            "year_block_resampling_is_not_prospective_ci": True,
        },
        "inference_restricted_to_historical_demonstration_dates": True,
        "approved_for_modeling": False,
        "live_forecast_enabled": False,
        "2027_prospective_outcomes_used": False,
        "warning": (
            "Fit on all reviewed 2014–2026 August observations for a software "
            "demonstration only. This full-data artifact has no independent "
            "out-of-sample accuracy estimate. Historical year-fold statistics "
            "from SEPARATE past-year training runs are NOT measurements of "
            "this packaged full-data fit. Do not use for current/future fishing."
        ),
    }
    numerical = float(np.max(np.abs(
        score_ridge_json(spec, x.to_numpy(), year=2026, allow_historical_matrix=True)
        - np.maximum(0.0, estimator.predict(x))
    )))
    if numerical > 1e-10:
        raise EvaluationReportError("Serialized coefficients disagree with sklearn")
    return spec, numerical


def score_ridge_json(
    spec: dict, features: np.ndarray, *,
    year: int, allow_historical_matrix: bool = False,
) -> np.ndarray:
    """Research-only historical score; NEVER permits 2027 or later dates."""
    if (spec.get("schema") != MODEL_SCHEMA
            or spec.get("approved_for_modeling") is not False
            or spec.get("live_forecast_enabled") is not False
            or spec.get("inference_restricted_to_historical_demonstration_dates") is not True
            or spec.get("max_training_year") != 2026
            or spec.get("features_in_order") != list(FEATURES)
            or not 2014 <= year <= 2026):
        raise EvaluationReportError("Only archived 2014–2026 research examples permitted")
    if not allow_historical_matrix:
        raise EvaluationReportError("Arbitrary dates/inputs are disabled in research scorer")
    array = np.asarray(features, dtype=float)
    if (array.ndim != 2 or array.shape[1] != len(FEATURES)
            or not np.isfinite(array).all()):
        raise EvaluationReportError("Research demonstration features must be finite 4-column data")
    means = np.asarray(spec["scaler_means"], dtype=float)
    scales = np.asarray(spec["scaler_scales"], dtype=float)
    coef = np.asarray(spec["coefficients_standardized"], dtype=float)
    if (means.shape != (4,) or scales.shape != (4,)
            or coef.shape != (4,) or not np.isfinite(
                np.concatenate([means, scales, coef])
            ).all() or (scales <= 0).any()):
        raise EvaluationReportError("Corrupt Ridge coefficient/scaler JSON")
    return np.maximum(
        0.0, ((array - means) / scales) @ coef + float(spec["intercept"])
    )


def build_coho_baseline_json(
    selected: pd.DataFrame, hashes: dict
) -> dict:
    """Package an August seasonal climatology rather than unproven Coho ML."""
    if sorted(int(y) for y in selected.year.unique()) != list(range(2014, 2027)):
        raise EvaluationReportError("Coho history is not complete for this demonstration")
    fake_dates = pd.DataFrame({
        "date": [f"2026-08-{day:02d}" for day in range(1, 32)],
        "year": [2026] * 31, "coho_cpue": [0.0] * 31,
    })
    # This fits a *retrospective* calendar baseline using all historical
    # records. The year 2026 placeholder exists only to reuse a date parsing
    # function and does NOT imply a held-out 2026 forecast.
    earlier = selected.copy()
    earlier["year"] = earlier.year.astype(int)
    # The baseline formula was validated out-of-year in previous experiments;
    # full-history table values are IN-SAMPLE summaries for a research demo.
    result = []
    days = pd.to_datetime(selected.date).dt.day.to_numpy()
    targets = selected.coho_cpue.to_numpy(dtype=float)
    for day in range(1, 32):
        nearby = targets[np.abs(days - day) <= 5]
        result.append(float(nearby.mean()) if len(nearby) >= 5
                      else float(targets.mean()))
    return {
        "schema": COHO_SCHEMA,
        "status": "research_only_historical_seasonal_reference",
        "source": "wdfw", "species": "coho",
        "target": "sampled_legal_retained_coho_per_sampled_angler",
        "historical_years": list(range(2014, 2027)),
        "sample_count": len(selected),
        "window_days": 5,
        "historical_august_day_means": result,
        "approved_for_modeling": False,
        "live_forecast_enabled": False,
        "2027_prospective_outcomes_used": False,
        "input_sha256": hashes,
        "warning": (
            "Simple Coho seasonal baseline, calculated from all archived "
            "years for reproducible demonstration only. It is not the same "
            "as earlier-year-only holdout predictions; no future forecasting."
        ),
    }


def run_local(
    model_views_dir: Path, quality_dir: Path, historical_dir: Path,
    robustness_dir: Path, output_dir: Path
) -> dict:
    view, qa, hashes = load_audited_views(
        model_views_dir, quality_dir, historical_dir
    )
    robustness_manifest, historical_scores = check_robustness(
        robustness_dir, hashes
    )
    selected_chinook, chinook_coverage = select_audited_august(
        view, qa, "chinook"
    )
    selected_coho, coho_coverage = select_audited_august(view, qa, "coho")
    ridge, numerical_error = build_chinook_json(
        selected_chinook, hashes, historical_scores
    )
    coho = build_coho_baseline_json(selected_coho, hashes)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "chinook": output_dir / "experimental_chinook_ridge.json",
        "coho": output_dir / "experimental_coho_seasonal.json",
    }
    for key, model in (("chinook", ridge), ("coho", coho)):
        files[key].write_text(
            json.dumps(model, indent=2, allow_nan=False) + "\n"
        )
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "schema": "chrome-ai-unapproved-research-package-v1",
        "status": "portfolio_demonstration_only",
        "source": "wdfw_historical_retained_cpue",
        "training_source_hashes": hashes,
        "robustness_manifest_sha256": _sha(
            Path(robustness_dir) / "robustness_manifest.json"
        ),
        "robustness_original_source_sha256": robustness_manifest[
            "original_source_sha256"
        ],
        "package_sha256": {key: _sha(path) for key, path in files.items()},
        "research_coverage": {
            "chinook": chinook_coverage, "coho": coho_coverage
        },
        "json_scorer_max_numerical_difference_from_sklearn": numerical_error,
        "source_data_approved_for_modeling": False,
        "production_deployment_allowed": False,
        "future_inference_allowed": False,
        "2027_outcomes_used": False,
        "warning": (
            "Contains full-archive fitted research demonstration parameters; "
            "never compare in-sample predictions as held-out estimates, "
            "do not publish as fishing guidance or activate a live endpoint."
        ),
    }
    (output_dir / "research_package_manifest.json").write_text(
        json.dumps(manifest, indent=2, allow_nan=False) + "\n"
    )
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-views-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--robustness-dir", type=Path, default=Path("outputs/year_block_robustness"))
    p.add_argument("--output-dir", type=Path, default=Path("outputs/research_model_package"))
    args = p.parse_args(argv)
    manifest = run_local(
        args.model_views_dir, args.quality_dir, args.historical_dir,
        args.robustness_dir, args.output_dir
    )
    print("CHROME AI — VERSIONED RESEARCH MODEL PACKAGE")
    print("Chinook: Ridge(alpha=10), calendar and NOAA predicted tides.")
    print("Coho: ±5-day-of-August seasonal climatology.")
    for species, coverage in manifest["research_coverage"].items():
        print(f"{species}: {coverage['research_rows']} audited historical samples "
              f"from {len(coverage['years'])} years.")
    print(f"Saved verifiable coefficient JSON and manifests under {args.output_dir}")
    print("RESEARCH ONLY — no future inference, no live service, no production approval.")
    print("2027 prospective experiments untouched.")


if __name__ == "__main__":
    main()
