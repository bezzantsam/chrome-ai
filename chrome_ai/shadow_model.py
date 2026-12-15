"""Create a one-time, explicitly research-only Chinook shadow-model version.

This is separate from the historical demonstration package and never alters
the frozen 2027 sunrise experiment. No future outcomes are used for training.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .benchmark import FEATURE_SETS, make_models
from .provisional_eval import load_audited_views, select_audited_august

SCHEMA = "chrome-ai-chinook-shadow-ridge-v1"
FEATURES = tuple(FEATURE_SETS["season_tides"])
MODEL_ID = "chinook-wdfw-ridge-2014-2026-shadow-v1"
TARGET = "sampled_legal_retained_chinook_per_sampled_angler"


def sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def create_spec(selected: pd.DataFrame, lineage: dict, *, created_utc: str) -> dict:
    """Fit a frozen research candidate with only pre-2027 audited WDFW labels."""
    required = set(FEATURES) | {"date", "year", "chinook_cpue"}
    if not required.issubset(selected):
        raise ValueError(f"Missing audited training columns: {sorted(required-set(selected))}")
    date = pd.to_datetime(selected.date, errors="coerce")
    years = sorted(int(y) for y in selected.year.unique())
    if (date.isna().any() or date.duplicated().any()
            or not date.dt.month.eq(8).all()
            or not date.dt.year.eq(selected.year).all()
            or years != list(range(2014, 2027))):
        raise ValueError("Shadow model requires historical August 2014–2026 only")
    x = selected[list(FEATURES)].astype(float)
    y = pd.to_numeric(selected.chinook_cpue, errors="coerce")
    if (not np.isfinite(x.to_numpy()).all() or not np.isfinite(y).all()
            or y.lt(0).any()):
        raise ValueError("Nonfinite/invalid training data")
    model = make_models()["ridge"]
    model.fit(x, y)
    scaler = model.named_steps["scale"]
    ridge = model.named_steps["model"]
    imputer = model.named_steps["impute"]
    days = date.dt.day.to_numpy()
    values = y.to_numpy(dtype=float)
    seasonal = []
    for day in range(1, 32):
        nearby = values[np.abs(days - day) <= 5]
        seasonal.append(float(nearby.mean() if len(nearby) >= 5 else values.mean()))
    return {
        "schema": SCHEMA,
        "model_id": MODEL_ID,
        "created_utc": created_utc,
        "status": "frozen_shadow_candidate_research_only",
        "source": "wdfw",
        "species": "chinook",
        "target": TARGET,
        "features_in_order": list(FEATURES),
        "tide_station": "9439040",
        "tide_datum": "MLLW",
        "tide_height_units": "feet",
        "alpha": float(ridge.alpha),
        "intercept": float(ridge.intercept_),
        "coefficients_standardized": [float(v) for v in ridge.coef_],
        "scaler_means": [float(v) for v in scaler.mean_],
        "scaler_scales": [float(v) for v in scaler.scale_],
        "imputer_medians": [float(v) for v in imputer.statistics_],
        "seasonal_reference_by_august_day": seasonal,
        "training_years": years,
        "max_training_year": 2026,
        "training_rows": len(selected),
        "training_lineage_sha256": lineage,
        "prospective_2027_outcomes_used": False,
        "frozen_sunrise_2027_experiment_modified": False,
        "shadow_inference_enabled": True,
        "approved_for_public_advice": False,
        "approved_for_paid_forecasts": False,
        "auto_retraining_enabled": False,
        "warning": (
            "Explicitly separate SHADOW research candidate. Historical year-fold "
            "improvements were post-selected and do not prove that this full-data "
            "fit predicts future fishing or catches per angler. Never publish as "
            "operational angling advice or imply legal retention on any date."
        ),
    }


def validate_spec(spec: dict) -> None:
    if (spec.get("schema") != SCHEMA or spec.get("model_id") != MODEL_ID
            or spec.get("source") != "wdfw" or spec.get("species") != "chinook"
            or spec.get("target") != TARGET
            or spec.get("tide_station") != "9439040"
            or spec.get("tide_datum") != "MLLW"
            or spec.get("tide_height_units") != "feet"
            or spec.get("status") != "frozen_shadow_candidate_research_only"
            or spec.get("features_in_order") != list(FEATURES)
            or spec.get("max_training_year") != 2026
            or spec.get("training_years") != list(range(2014, 2027))
            or not isinstance(spec.get("training_rows"), int)
            or spec.get("training_rows") < 26
            or not isinstance(spec.get("training_lineage_sha256"), dict)
            or spec.get("shadow_inference_enabled") is not True
            or spec.get("prospective_2027_outcomes_used") is not False
            or spec.get("frozen_sunrise_2027_experiment_modified") is not False
            or spec.get("approved_for_public_advice") is not False
            or spec.get("approved_for_paid_forecasts") is not False
            or spec.get("auto_retraining_enabled") is not False):
        raise ValueError("Missing or altered frozen shadow-model safety contract")
    vectors = [
        np.asarray(spec.get(field, []), dtype=float)
        for field in ("coefficients_standardized", "scaler_means",
                      "scaler_scales", "imputer_medians")
    ]
    if (any(v.shape != (len(FEATURES),) or not np.isfinite(v).all()
            for v in vectors)
            or (vectors[2] <= 0).any()
            or not np.isfinite(float(spec.get("intercept", float("nan"))))):
        raise ValueError("Invalid shadow Ridge parameters")
    seasonal = np.asarray(spec.get("seasonal_reference_by_august_day", []),
                          dtype=float)
    if seasonal.shape != (31,) or not np.isfinite(seasonal).all() or (seasonal < 0).any():
        raise ValueError("Invalid frozen seasonal baseline")


def load_spec(path: Path) -> tuple[dict, str]:
    spec = json.loads(Path(path).read_text())
    validate_spec(spec)
    return spec, sha_file(path)


def shadow_predict(spec: dict, features: pd.DataFrame, *, year: int) -> np.ndarray:
    """Forecast-ahead research inference; never delegate to the historical scorer."""
    validate_spec(spec)
    if year <= spec["max_training_year"] or year < 2027:
        raise ValueError("Shadow inference requires a genuinely future year")
    if list(features.columns) != list(FEATURES):
        raise ValueError("Only fixed calendar and predicted-tide columns are allowed")
    x = features.to_numpy(dtype=float)
    if x.ndim != 2 or not np.isfinite(x).all():
        raise ValueError("Nonfinite shadow model inputs")
    m = np.asarray(spec["scaler_means"], dtype=float)
    sd = np.asarray(spec["scaler_scales"], dtype=float)
    w = np.asarray(spec["coefficients_standardized"], dtype=float)
    return np.maximum(0, ((x - m) / sd) @ w + float(spec["intercept"]))


def register_model(path: Path, model_dir: Path, quality_dir: Path,
                   historical_dir: Path) -> tuple[dict, str]:
    path = Path(path)
    if path.exists():
        return load_spec(path)
    view, qa, lineage = load_audited_views(model_dir, quality_dir, historical_dir)
    selected, _ = select_audited_august(view, qa, "chinook")
    spec = create_spec(
        selected, lineage, created_utc=datetime.now(timezone.utc).isoformat()
    )
    validate_spec(spec)
    path.parent.mkdir(parents=True, exist_ok=True)
    # An existing version must never be silently replaced after predictions.
    with path.open("x", encoding="utf-8") as handle:
        json.dump(spec, handle, indent=2, allow_nan=False)
        handle.write("\n")
    return load_spec(path)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path,
                   default=Path("artifacts/shadow_models/chinook_ridge_2027_v1.json"))
    p.add_argument("--model-views-dir", type=Path,
                   default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path,
                   default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path,
                   default=Path("artifacts/historical"))
    args = p.parse_args(argv)
    model, sha = register_model(args.output, args.model_views_dir,
                                args.quality_dir, args.historical_dir)
    print("CHROME-AI SHADOW MODEL REGISTERED (NOT PUBLIC OR PAID)")
    print("Model:", model["model_id"])
    print("Version SHA-256:", sha)
    print("Training dates: August 2014–2026; observations:", model["training_rows"])
    print("Artifact:", args.output)
    print("Existing models/2027 sunrise hypothesis unchanged. No forecasts yet.")


if __name__ == "__main__":
    main()
