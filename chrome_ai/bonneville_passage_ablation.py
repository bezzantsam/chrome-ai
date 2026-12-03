"""Research-only Chinook Ridge ablation: earlier Bonneville adult passage.

One predeclared feature: log1p(sum of seven DAILY counts from D-9 through
D-3 inclusive). Any absent, negative, or unreported day invalidates the window.
Historical FPC counts may have been published/revised later than D-3.
Not deployable. Do not modify the frozen prospective 2027 experiment.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error

from .benchmark import FEATURE_SETS, expanding_year_folds, make_models
from .passage import SITES
from .passage_backfill import archived_manifest
from .provisional_eval import load_audited_views, select_audited_august
from .seasonal_climatology import previous_year_seasonal_mean

FIRST_YEAR, LAST_YEAR = 2014, 2026
SITE, SPECIES = "bonneville", "chinook"
TARGET = "chinook_cpue"
FEATURE = "bonneville_chinook_log1p_prior7d_ending_d3"
WINDOW_DAYS = 7
LAST_OBSERVATION_LAG = 3
BASE_FEATURES = tuple(FEATURE_SETS["season_tides"])


def load_bonneville_counts(directory: Path) -> tuple[pd.DataFrame, dict]:
    """Use only SHA-verified files; neither negative source values nor gaps are zero."""
    directory = Path(directory)
    frames, provenance = [], {}
    for year in range(FIRST_YEAR, LAST_YEAR + 1):
        manifest = archived_manifest(
            directory, site=SITE, species=SPECIES, year=year
        )
        if manifest is None:
            raise ValueError(f"Missing or checksum-invalid FPC series: {year}")
        stem = f"fpc_{SITES[SITE]['fpc_code'].lower()}_{SPECIES}_{year}"
        data = pd.read_csv(directory / f"{stem}_staged.csv")
        necessary = {
            "date", "site", "species", "observation_status", "adult_count",
        }
        if not necessary.issubset(data):
            raise ValueError(f"Missing FPC fields: {year}")
        if (data.empty or not data.site.eq(SITE).all()
                or not data.species.eq(SPECIES).all()):
            raise ValueError(f"Invalid FPC series identity: {year}")
        data["date"] = pd.to_datetime(data.date, errors="coerce")
        if (data.date.isna().any() or not data.date.dt.year.eq(year).all()
                or data.date.duplicated().any()):
            raise ValueError(f"Invalid FPC dates: {year}")
        raw = pd.to_numeric(data.adult_count, errors="coerce")
        valid = data.observation_status.eq("reported")
        if (valid & (raw.isna() | ~np.isfinite(raw) | raw.lt(0)
                     | raw.mod(1).ne(0))).any():
            raise ValueError(f"Invalid reported adult count: {year}")
        if (data.observation_status.ne("reported") & raw.notna()).any():
            raise ValueError(f"Unapproved count substitution: {year}")
        data["passage_count"] = raw.where(valid)
        frames.append(data[["date", "passage_count"]].copy())
        provenance[str(year)] = {
            "source_sha256": manifest["csv_sha256"],
            "staged_sha256": manifest["staged_sha256"],
            "reported_days": int(valid.sum()),
            "unavailable_count_days": int((~valid).sum()),
        }
    counts = pd.concat(frames, ignore_index=True)
    if counts.date.duplicated().any():
        raise ValueError("Duplicate FPC count dates across annual archives")
    return counts, provenance


def attach_prior_passage(fishing: pd.DataFrame, passage: pd.DataFrame) -> pd.DataFrame:
    """Require all seven calendar-day observations D-9...D-3, never zero-fill."""
    result = fishing.copy()
    result["date"] = pd.to_datetime(result.date, errors="raise")
    if result.date.isna().any() or result.date.duplicated().any():
        raise ValueError("Invalid or duplicate fishing dates")
    counts = passage.copy()
    counts["date"] = pd.to_datetime(counts.date, errors="raise")
    if counts.date.isna().any() or counts.date.duplicated().any():
        raise ValueError("Invalid or duplicate FPC dates")
    if "passage_count" not in counts:
        raise ValueError("Missing FPC adult counts")
    values = pd.to_numeric(counts.passage_count, errors="coerce")
    if (values.notna() & (
            ~np.isfinite(values) | values.lt(0) | values.mod(1).ne(0))).any():
        raise ValueError("Invalid FPC adult count")
    dated = pd.Series(values.to_numpy(), index=counts.date)
    candidate = []
    for day in result.date:
        end = day - pd.Timedelta(days=LAST_OBSERVATION_LAG)
        days = pd.date_range(end=end, periods=WINDOW_DAYS, freq="D")
        window = dated.reindex(days)
        if window.notna().all():
            candidate.append(float(np.log1p(window.sum())))
        else:
            candidate.append(np.nan)
    result[FEATURE] = candidate
    result["latest_count_date"] = result.date - pd.Timedelta(
        days=LAST_OBSERVATION_LAG
    )
    result["earliest_count_date"] = result["latest_count_date"] - pd.Timedelta(
        days=WINDOW_DAYS - 1
    )
    return result


def compare_matched_ridge(data: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Same matched train/test days; unchanged fixed Ridge for both candidates."""
    eligible = data.dropna(subset=[FEATURE]).sort_values("date").reset_index(drop=True)
    if eligible.empty or eligible.year.min() < FIRST_YEAR or eligible.year.max() > LAST_YEAR:
        raise ValueError("Outside approved historical research period 2014–2026")
    base = list(BASE_FEATURES)
    for key in [TARGET, *base, FEATURE]:
        if key not in eligible:
            raise ValueError(f"Missing model field: {key}")
        numeric = pd.to_numeric(eligible[key], errors="coerce")
        if numeric.isna().any() or not np.isfinite(numeric).all():
            raise ValueError(f"Nonfinite research model field: {key}")
    yearly, daily = [], []
    for year, tr, te in expanding_year_folds(eligible.year, min_train_years=2):
        train, test = eligible.iloc[tr], eligible.iloc[te]
        if len(train) < 15 or len(test) < 3:
            continue
        if train.year.max() >= year:
            raise ValueError("Future-year leakage")
        actual = test[TARGET].to_numpy(dtype=float)
        predictions = {}
        for label, features in (
            ("ridge_original", base),
            ("ridge_plus_prior_bonneville", base + [FEATURE]),
        ):
            model = make_models()["ridge"]
            model.fit(train[features], train[TARGET])
            predictions[label] = np.maximum(0, model.predict(test[features]))
        seasonal = previous_year_seasonal_mean(train, test, target=TARGET)
        yearly.append({
            "holdout_year": int(year), "test_days": len(test),
            "ridge_original_mae": float(mean_absolute_error(
                actual, predictions["ridge_original"])),
            "ridge_plus_prior_bonneville_mae": float(mean_absolute_error(
                actual, predictions["ridge_plus_prior_bonneville"])),
            "seasonal_mae": float(mean_absolute_error(actual, seasonal)),
        })
        for i, entry in enumerate(test.itertuples(index=False)):
            daily.append({
                "date": pd.Timestamp(entry.date).date().isoformat(),
                "holdout_year": int(year),
                "actual_cpue": float(actual[i]),
                "ridge_original_pred": float(predictions["ridge_original"][i]),
                "ridge_plus_prior_bonneville_pred": float(
                    predictions["ridge_plus_prior_bonneville"][i]),
                "seasonal_pred": float(seasonal[i]),
                "last_observed_passage_date": pd.Timestamp(
                    entry.latest_count_date).date().isoformat(),
                FEATURE: float(getattr(entry, FEATURE)),
            })
    if len(yearly) < 8:
        raise ValueError("Insufficient historical held-out years")
    return pd.DataFrame(yearly), pd.DataFrame(daily)


def run_local(model_dir: Path, quality_dir: Path, historical_dir: Path,
              passage_dir: Path, output_dir: Path) -> dict:
    view, qa, lineage = load_audited_views(
        model_dir, quality_dir, historical_dir
    )
    fish, selection = select_audited_august(view, qa, "chinook")
    counts, passage_lineage = load_bonneville_counts(passage_dir)
    joined = attach_prior_passage(fish, counts)
    missing = joined.loc[joined[FEATURE].isna(), "date"]
    yearly, daily = compare_matched_ridge(joined)
    original = float(np.mean(abs(
        daily.actual_cpue - daily.ridge_original_pred
    )))
    candidate = float(np.mean(abs(
        daily.actual_cpue - daily.ridge_plus_prior_bonneville_pred
    )))
    seasonal = float(np.mean(abs(daily.actual_cpue - daily.seasonal_pred)))
    output = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_unapproved",
        "source": "FPC Bonneville adult Chinook, WDFW Buoy 10 Chinook retained CPUE",
        "model_view_hashes": lineage,
        "selection": selection,
        "FPC_provenance": passage_lineage,
        "feature": FEATURE,
        "observation_window_days": WINDOW_DAYS,
        "latest_observation_lag_days": LAST_OBSERVATION_LAG,
        "held_out_years": yearly.holdout_year.astype(int).tolist(),
        "evaluated_days": len(daily),
        "unavailable_feature_dates": [
            pd.Timestamp(x).date().isoformat() for x in missing
        ],
        "ridge_mae": original,
        "ridge_plus_passage_mae": candidate,
        "seasonal_matched_mae": seasonal,
        "skill_vs_matched_ridge_pct": 100 * (1 - candidate / original),
        "years_beating_ridge": int((
            yearly.ridge_plus_prior_bonneville_mae
            < yearly.ridge_original_mae
        ).sum()),
        "historical_publication_and_revision_times_verified": False,
        "approved_for_modeling": False,
        "production_model_modified": False,
        "prospective_2027_modified": False,
        "limitations": (
            "FPC observed daily counts are from a station upstream of Buoy 10. "
            "D-9..D-3 rolling sum is a research proxy for run abundance and "
            "not a measurement of fish currently available at Buoy 10. "
            "Historical issue-time availability and revisions are unverified. "
            "Year-heldout comparisons are retrospectively post-selected."
        ),
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    yearly.to_csv(out / "yearly_matched_bonneville.csv", index=False)
    daily.to_csv(out / "daily_matched_bonneville.csv", index=False)
    (out / "manifest.json").write_text(json.dumps(output, indent=2) + "\n")
    return output


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--passage-dir", type=Path, default=Path("artifacts/passage"))
    p.add_argument("--output-dir", type=Path,
                   default=Path("outputs/bonneville_passage_ablation"))
    args = p.parse_args(argv)
    report = run_local(args.model_dir, args.quality_dir, args.historical_dir,
                       args.passage_dir, args.output_dir)
    print("CHROME AI — PRIOR BONNEVILLE CHINOOK PASSAGE / RIDGE")
    print("Held-out years:", report["held_out_years"])
    print("Matched days:", report["evaluated_days"])
    print("Ridge MAE:", round(report["ridge_mae"], 5))
    print("Ridge + prior Bonneville passage MAE:", round(
        report["ridge_plus_passage_mae"], 5))
    print("Matched seasonal MAE:", round(report["seasonal_matched_mae"], 5))
    print("Skill vs matched Ridge (%):", round(
        report["skill_vs_matched_ridge_pct"], 3))
    print("Years beating Ridge:", report["years_beating_ridge"])
    print("Missing seven-day source windows:", len(
        report["unavailable_feature_dates"]))
    print("Research only. Historical publication timing unverified; 2027 untouched.")
    print("Saved:", args.output_dir)


if __name__ == "__main__":
    main()
