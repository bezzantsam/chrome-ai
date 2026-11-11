"""Read-only historical Chinook Ridge ablation: three-day-lagged USGS river flow.

Same matched fishing days and training history for both models.
Only 2014–2025: environmental archive does not yet include 2026.
Daily USGS observations' actual forecast-issue availability is NOT verified.
Thus results are retrospective research, not deployable predictive evidence.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models
from .environment_archive import USGS_SITE
from .environment_backfill import verified_cached_year
from .provisional_eval import load_audited_views, select_audited_august
from .seasonal_climatology import previous_year_seasonal_mean

FIRST_YEAR = 2014
LAST_YEAR = 2025
FLOW_PARAMETER = "00060"
FLOW_LAG_DAYS = 3
RESEARCH_FEATURE = "river_flow_lag3d"
CONTROL_FEATURES = tuple(FEATURE_SETS["season_tides"])


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_flow_history(directory: Path) -> tuple[pd.DataFrame, dict]:
    """Verify hashes and load only USGS daily mean flow, retaining source dates."""
    folder = Path(directory)
    all_rows = []
    evidence = {}
    for year in range(FIRST_YEAR, LAST_YEAR + 1):
        if verified_cached_year(folder, year) is None:
            raise ValueError(f"{year}: unverified environment source hashes or missing archive")
        path = folder / f"usgs_lower_columbia_daily_{year}_staged.csv"
        frame = pd.read_csv(path, dtype={"parameter_code": str})
        required = {"date", "station", "parameter_code", "value", "unit_of_measure"}
        if not required.issubset(frame.columns):
            raise ValueError(f"USGS {year}: missing fields {sorted(required-set(frame.columns))}")
        if frame["station"].isna().any() or not frame.station.eq(USGS_SITE).all():
            raise ValueError(f"USGS {year}: wrong station")
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        if frame["date"].isna().any() or not frame["date"].dt.year.eq(year).all():
            raise ValueError(f"USGS {year}: invalid or out-of-year dates")
        if frame.duplicated(["date", "parameter_code"]).any():
            raise ValueError(f"USGS {year}: duplicate parameter-day records")
        river = frame.loc[frame.parameter_code.eq(FLOW_PARAMETER)].copy()
        if river.empty:
            raise ValueError(f"USGS {year}: no daily flow measurements")
        river[RESEARCH_FEATURE] = pd.to_numeric(river["value"], errors="coerce")
        if (river[RESEARCH_FEATURE].notna()
                & ~np.isfinite(river[RESEARCH_FEATURE])).any():
            raise ValueError(f"USGS {year}: nonfinite daily flow")
        units = set(river["unit_of_measure"].dropna().astype(str))
        if len(units) != 1 or "" in units:
            raise ValueError(f"USGS {year}: missing or mixed flow units: {units}")
        evidence[year] = {
            "staged_csv_sha256": digest(path),
            "audit_sha256": digest(folder / f"environment_{year}_audit.json"),
            "observed_flow_days": int(river[RESEARCH_FEATURE].notna().sum()),
            "units": sorted(units)[0],
        }
        all_rows.append(river[["date", RESEARCH_FEATURE]].copy())
    if len({d["units"] for d in evidence.values()}) != 1:
        raise ValueError("Flow measurement units vary across years")
    history = pd.concat(all_rows, ignore_index=True)
    if history.date.duplicated().any():
        raise ValueError("Duplicate flow dates across annual USGS archives")
    return history, evidence


def attach_lagged_flow(fishing: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    """Strict calendar lag: fishery date D may use observed USGS date D-3 only."""
    result = fishing.copy()
    result["date"] = pd.to_datetime(result["date"], errors="raise")
    if result.date.duplicated().any():
        raise ValueError("Duplicate fishing dates")
    result["flow_observation_date"] = (
        result["date"] - pd.Timedelta(days=FLOW_LAG_DAYS)
    )
    source = history.copy()
    source["date"] = pd.to_datetime(source["date"], errors="raise")
    if source.date.duplicated().any():
        raise ValueError("Duplicate source observation dates")
    source = source.rename(columns={"date": "flow_observation_date"})
    result = result.merge(source, how="left", on="flow_observation_date",
                          validate="one_to_one")
    if not result["date"].sub(result["flow_observation_date"]).dt.days.eq(
        FLOW_LAG_DAYS
    ).all():
        raise ValueError("Incorrect flow feature temporal alignment")
    return result


def compare_matched_years(fishing: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fit fixed Ridge baseline and flow candidate on identical year-heldout rows."""
    target = "chinook_cpue"
    prepared = fishing.dropna(subset=[RESEARCH_FEATURE]).copy()
    prepared = prepared.sort_values("date").reset_index(drop=True)
    cols = list(CONTROL_FEATURES)
    for field in [target, *cols, RESEARCH_FEATURE]:
        if field not in prepared:
            raise ValueError(f"Missing evaluation field {field}")
        values = pd.to_numeric(prepared[field], errors="coerce")
        if values.isna().any() or not np.isfinite(values).all():
            raise ValueError(f"Nonfinite selected evaluation values: {field}")
    if prepared.year.max() > LAST_YEAR or prepared.year.min() < FIRST_YEAR:
        raise ValueError("Outside historical study years 2014–2025")
    rows, forecasts = [], []
    for year, tr_idx, te_idx in expanding_year_folds(
        prepared.year, min_train_years=2
    ):
        train, test = prepared.iloc[tr_idx], prepared.iloc[te_idx]
        if len(train) < 15 or len(test) < 3:
            continue
        if train.year.max() >= year:
            raise ValueError("Future-year label leakage")
        predictions = {}
        for name, features in (
            ("ridge_original", cols),
            ("ridge_plus_flow_lag3d", cols + [RESEARCH_FEATURE]),
        ):
            estimator = make_models()["ridge"]
            estimator.fit(train[features], train[target])
            predictions[name] = np.maximum(0, estimator.predict(test[features]))
        seasonal = previous_year_seasonal_mean(train, test, target=target)
        actual = test[target].to_numpy(dtype=float)
        rows.append({
            "holdout_year": int(year),
            "test_days": len(test),
            "ridge_original_mae": float(mean_absolute_error(
                actual, predictions["ridge_original"]
            )),
            "ridge_plus_flow_lag3d_mae": float(mean_absolute_error(
                actual, predictions["ridge_plus_flow_lag3d"]
            )),
            "seasonal_mae": float(mean_absolute_error(actual, seasonal)),
        })
        for j, day in enumerate(test.itertuples(index=False)):
            forecasts.append({
                "date": pd.Timestamp(day.date).date().isoformat(),
                "holdout_year": int(year),
                "actual_cpue": float(actual[j]),
                "ridge_original_pred": float(predictions["ridge_original"][j]),
                "ridge_plus_flow_lag3d_pred": float(
                    predictions["ridge_plus_flow_lag3d"][j]
                ),
                "seasonal_pred": float(seasonal[j]),
                "flow_observation_date": pd.Timestamp(
                    day.flow_observation_date
                ).date().isoformat(),
                RESEARCH_FEATURE: float(getattr(day, RESEARCH_FEATURE)),
            })
    if len(rows) < 8:
        raise ValueError("Too few independent held-out years with lagged river flow")
    return pd.DataFrame(rows), pd.DataFrame(forecasts)


def run_local(
    model_dir: Path, quality_dir: Path, historical_dir: Path,
    environment_dir: Path, output_dir: Path
) -> dict:
    view, qa, source = load_audited_views(model_dir, quality_dir, historical_dir)
    fishing, selection = select_audited_august(view, qa, "chinook")
    fishing = fishing.loc[fishing.year.le(LAST_YEAR)].copy()
    river, source_details = load_flow_history(environment_dir)
    joined = attach_lagged_flow(fishing, river)
    missing = joined.loc[joined[RESEARCH_FEATURE].isna(), "date"]
    yearly, predicted = compare_matched_years(joined)
    base = float(np.mean(np.abs(
        predicted.actual_cpue - predicted.ridge_original_pred
    )))
    candidate = float(np.mean(np.abs(
        predicted.actual_cpue - predicted.ridge_plus_flow_lag3d_pred
    )))
    seasonal = float(np.mean(np.abs(predicted.actual_cpue - predicted.seasonal_pred)))
    annual_gain = 100 * (
        1 - yearly.ridge_plus_flow_lag3d_mae / yearly.ridge_original_mae
    )
    report = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_unapproved",
        "source": "WDFW retained Chinook CPUE and USGS lower Columbia daily mean flow",
        "target": "chinook_cpue",
        "source_view_hashes": source,
        "environment": source_details,
        "selection": selection,
        "period": "2014–2025",
        "holdout_years": yearly.holdout_year.astype(int).tolist(),
        "evaluation_days": len(predicted),
        "missing_flow_lag_dates": [
            pd.Timestamp(day).date().isoformat() for day in missing
        ],
        "feature": RESEARCH_FEATURE,
        "flow_lag_days": FLOW_LAG_DAYS,
        "control_features": list(CONTROL_FEATURES),
        "model": "Ridge(alpha=10), fixed existing pipeline",
        "baseline_mae": base,
        "flow_candidate_mae": candidate,
        "seasonal_mae_on_matched_days": seasonal,
        "candidate_improvement_vs_ridge_pct": 100 * (1 - candidate / base),
        "candidate_years_better": int((
            yearly.ridge_plus_flow_lag3d_mae < yearly.ridge_original_mae
        ).sum()),
        "median_year_gain_pct": float(annual_gain.median()),
        "historical_observation_availability_at_forecast_issue_verified": False,
        "future_outcomes_used": False,
        "approved_for_modeling": False,
        "production_model_modified": False,
        "limitations": (
            "USGS daily mean flow at D-3 is an exploratory lag, not verified "
            "against vintage publication timestamps. Data returned today "
            "may include later revisions; no same-day observations or 2026 "
            "environment were used. Historical feature selection was repeated."
        ),
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    yearly.to_csv(out / "yearly_matched_ridge_flow.csv", index=False)
    predicted.to_csv(out / "daily_matched_ridge_flow.csv", index=False)
    (out / "flow_ablation_manifest.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    return report


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path,
                        default=Path("artifacts/model_views"))
    parser.add_argument("--quality-dir", type=Path,
                        default=Path("artifacts/quality_audit"))
    parser.add_argument("--historical-dir", type=Path,
                        default=Path("artifacts/historical"))
    parser.add_argument("--environment-dir", type=Path,
                        default=Path("artifacts/environment"))
    parser.add_argument("--output-dir", type=Path,
                        default=Path("outputs/river_flow_lag3d_ablation"))
    args = parser.parse_args(argv)
    report = run_local(
        args.model_dir, args.quality_dir, args.historical_dir,
        args.environment_dir, args.output_dir
    )
    print("CHROME AI — THREE-DAY-LAGGED COLUMBIA FLOW / CHINOOK RIDGE")
    print("Matched retrospective holdout years:", report["holdout_years"])
    print("Matched evaluation days:", report["evaluation_days"])
    print("Original Ridge MAE:", round(report["baseline_mae"], 5))
    print("Ridge plus lagged flow MAE:", round(report["flow_candidate_mae"], 5))
    print("Flow candidate gain vs matched Ridge (%):", round(
        report["candidate_improvement_vs_ridge_pct"], 3
    ))
    print("Years beating Ridge:", report["candidate_years_better"])
    print("Missing flow feature dates:", len(report["missing_flow_lag_dates"]))
    print("Historical as-of publication NOT verified; research only; 2027 untouched.")
    print("Saved:", args.output_dir)


if __name__ == "__main__":
    main()
