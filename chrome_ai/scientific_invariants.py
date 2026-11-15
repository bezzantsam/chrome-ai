"""Deterministic guards for official Chrome AI scores.

Library functions do not read parent artifacts or fit models. A True result
from ``decision_supported`` is only a retrospective numeric screen. It is not
prospective skill and does not approve a model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

OFFICIAL_SPLIT = "expanding_calendar_year"
PROSPECTIVE_YEAR = 2027
CHINOOK_RIDGE_SEASON_TIDES = ("chinook", "season_tides", "ridge")
SEASONAL_BASELINE_NAME = "seasonal_climatology_pm5_august_day"

# Distinct source definitions. WDFW retained CPUE is not an ODFW encounter rate,
# and the two ODFW denominators are not interchangeable either.
_TARGET_FAMILY = {
    "wdfw": "wdfw_retained",
    "retained_catch_per_sampled_angler": "wdfw_retained",
    "chinook_cpue": "wdfw_retained",
    "coho_cpue": "wdfw_retained",
    "odfw": "odfw_encounter_legacy",
    "kept_plus_released_per_angler_trip": "odfw_encounter_legacy",
    "chinook_encounter_cpue": "odfw_encounter_legacy",
    "coho_encounter_cpue": "odfw_encounter_legacy",
    "odfw_estimated": "odfw_encounter_estimated",
    "estimated_kept_plus_released_per_estimated_angler_trip": "odfw_encounter_estimated",
    "odfw_sampled": "odfw_encounter_sampled",
    "sampled_kept_plus_reported_releases_per_sampled_angler": "odfw_encounter_sampled",
    "chinook_sample_encounter_cpue": "odfw_encounter_sampled",
    "coho_sample_encounter_cpue": "odfw_encounter_sampled",
}
_BLOCKED_FEATURES = {
    "actual_cpue",
    "same_day_catch",
    "same_day_cpue",
    "chinook_kept",
    "chinook_released",
    "coho_kept",
    "coho_released",
    "chinook_cpue",
    "coho_cpue",
    "chinook_encounter_cpue",
    "coho_encounter_cpue",
    "chinook_sample_encounter_cpue",
    "coho_sample_encounter_cpue",
}
_TRAIN_YEAR_COLUMNS = (
    "train_years",
    "train_year_min",
    "train_year_max",
    "min_train_year",
    "max_train_year",
)


class InvariantViolation(ValueError):
    """Raised when a split, target, or label would not be an official score."""


def _years(values) -> list[int]:
    years = [int(year) for year in values]
    if any(isinstance(year, bool) for year in values):
        raise InvariantViolation("year values must be calendar years, not booleans")
    return years


def _family(label: str) -> str:
    key = str(label).strip().lower()
    try:
        return _TARGET_FAMILY[key]
    except KeyError as exc:
        raise InvariantViolation(f"unknown target or source label: {label}") from exc


def _finite_nonnegative(values, name: str) -> np.ndarray:
    array = np.asarray(list(values), dtype=float)
    if array.size == 0 or not np.isfinite(array).all() or (array < 0).any():
        raise InvariantViolation(f"{name} must be nonempty, finite, and nonnegative")
    return array


def assert_expanding_year_split(train_years, test_years) -> None:
    """Reject empty splits, shared years, or any train year that is not earlier."""
    train = _years(train_years)
    test = _years(test_years)
    if not train or not test:
        raise InvariantViolation("expanding split needs nonempty train and test years")
    if set(train) & set(test):
        raise InvariantViolation("train and test calendar years overlap")
    if max(train) >= min(test):
        raise InvariantViolation("every train year must be strictly earlier than every test year")


def assert_no_prospective_year(years, prospective_year: int = PROSPECTIVE_YEAR) -> None:
    """Reject the frozen prospective season and anything after it."""
    parsed = _years(years)
    if not parsed:
        raise InvariantViolation("year list is empty")
    if any(year >= int(prospective_year) for year in parsed):
        raise InvariantViolation(
            f"year {prospective_year} and later are prospective and cannot be scored"
        )


def assert_targets_not_pooled(source_a: str, source_b: str) -> None:
    """Reject two labels that do not share one CPUE definition."""
    if _family(source_a) != _family(source_b):
        raise InvariantViolation(
            "refusing to pool distinct CPUE definitions "
            "(WDFW retained vs ODFW encounter, or different ODFW denominators)"
        )


def reject_pooled_target_frame(frame: pd.DataFrame) -> None:
    """Reject one table that mixes retained and encounter labels."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        raise InvariantViolation("target frame is empty")
    families: list[str] = []
    for column in ("source", "source_dataset", "cpue_definition", "target", "target_name"):
        if column not in frame.columns:
            continue
        for value in frame[column].dropna().astype(str).unique():
            try:
                families.append(_family(value))
            except InvariantViolation:
                continue
    if not families:
        raise InvariantViolation("frame has no auditable target labels")
    if len(set(families)) > 1:
        raise InvariantViolation("frame mixes CPUE definitions in one target table")


def missing_not_zero(series, missing_mask) -> None:
    """Where the mask is true the value must stay missing, never a filled zero."""
    values = pd.to_numeric(pd.Series(series), errors="coerce")
    mask = np.asarray(missing_mask, dtype=bool)
    if len(values) != len(mask):
        raise InvariantViolation("missing mask length does not match the series")
    if mask.any() and values.iloc[np.flatnonzero(mask)].notna().any():
        raise InvariantViolation("missing observations must stay NA and must not be zero-filled")


def closed_or_zero_effort_not_a_label(rows: pd.DataFrame) -> None:
    """Closed days and zero-effort days cannot be supervised catch labels."""
    required = {"closed", "effort", "in_supervised_target"}
    if not isinstance(rows, pd.DataFrame) or not required.issubset(rows.columns):
        raise InvariantViolation("rows need closed, effort, and in_supervised_target")
    closed = rows["closed"].fillna(False).astype(bool)
    effort = pd.to_numeric(rows["effort"], errors="coerce")
    labeled = rows["in_supervised_target"].fillna(False).astype(bool)
    blocked = labeled & (closed | effort.isna() | (effort <= 0))
    if blocked.any():
        raise InvariantViolation("closed or zero-effort rows cannot enter a supervised target")


def reject_random_split_claim(split_kind: str) -> None:
    """Official scores accept only an expanding calendar-year split."""
    if split_kind != OFFICIAL_SPLIT:
        raise InvariantViolation(
            f"official scores require split {OFFICIAL_SPLIT!r}, not {split_kind!r}"
        )


def _leaky_feature(name: str) -> bool:
    key = str(name).strip().lower()
    if key in _BLOCKED_FEATURES or "same_day" in key or "future_year" in key:
        return True
    return key.startswith("lead_")


def official_score_allowed(
    *,
    split_kind: str,
    feature_names,
    years,
    sources,
    feature_available_year: int | None = None,
    label_year: int | None = None,
) -> bool:
    """Return whether this claim could be an official score. Leakage returns False."""
    try:
        reject_random_split_claim(split_kind)
        assert_no_prospective_year(years)
        source_list = list(sources)
        if not source_list:
            return False
        families = {_family(source) for source in source_list}
        if len(families) != 1:
            return False
        if any(_leaky_feature(name) for name in feature_names):
            return False
        if (feature_available_year is not None and label_year is not None
                and int(feature_available_year) > int(label_year)):
            return False
    except InvariantViolation:
        return False
    return True


def score_skill(model_mae: float, baseline_mae: float, baseline_name: str) -> float:
    """Percent MAE skill against an explicitly named baseline. Not a deployment claim."""
    if not isinstance(baseline_name, str) or not baseline_name.strip():
        raise InvariantViolation("skill requires an explicit baseline name")
    model = float(model_mae)
    baseline = float(baseline_mae)
    if not np.isfinite(model) or not np.isfinite(baseline) or model < 0 or baseline <= 0:
        raise InvariantViolation("MAE skill needs a nonnegative model MAE and a positive baseline MAE")
    return float(100.0 * (1.0 - model / baseline))


def decision_supported(
    year_maes_model,
    year_maes_baseline,
    min_years_better: int,
    ci_low: float,
) -> bool:
    """Retrospective screen only. An interval that includes 0 is not support.

    ``ci_low`` is the lower end of a whole-year resample interval on skill.
    Ties are not counted as years better. A True result still is not
    prospective skill; call ``prospective_skill_claim_allowed``.
    """
    model = _finite_nonnegative(year_maes_model, "model year MAE")
    baseline = _finite_nonnegative(year_maes_baseline, "baseline year MAE")
    if model.shape != baseline.shape:
        raise InvariantViolation("year MAE vectors must have the same length")
    if isinstance(min_years_better, bool) or int(min_years_better) < 1:
        raise InvariantViolation("min_years_better must be a positive integer")
    low = float(ci_low)
    if not np.isfinite(low) or low <= 0:
        return False
    years_better = int(np.sum(model < baseline))
    return years_better >= int(min_years_better)


def prospective_skill_claim_allowed() -> bool:
    """Historical resamples cannot authorize a prospective skill claim."""
    return False


def _sha_flags(matches: bool | None, prefix: str) -> dict:
    if matches is None:
        return {
            f"{prefix}_sha256_checked": False,
            f"{prefix}_sha256_matches_manifest": False,
        }
    return {
        f"{prefix}_sha256_checked": True,
        f"{prefix}_sha256_matches_manifest": bool(matches),
    }


def _train_years_verified(predictions: pd.DataFrame) -> tuple[bool, bool]:
    """Return (column present, every recorded train year strictly before the holdout)."""
    columns = set(predictions.columns)
    present = [name for name in _TRAIN_YEAR_COLUMNS if name in columns]
    if not present:
        return False, False
    holdout = pd.to_numeric(predictions["holdout_year"], errors="coerce")
    ok = pd.Series(True, index=predictions.index)
    if "max_train_year" in predictions.columns:
        ok &= pd.to_numeric(predictions["max_train_year"], errors="coerce") < holdout
    if "train_year_max" in predictions.columns:
        ok &= pd.to_numeric(predictions["train_year_max"], errors="coerce") < holdout
    if "train_years" in predictions.columns:
        for index, raw in predictions["train_years"].items():
            text = str(raw).replace(";", ",").replace("|", ",")
            pieces = [piece.strip() for piece in text.strip("[]").split(",") if piece.strip()]
            try:
                years = _years(pieces)
            except (InvariantViolation, ValueError):
                ok.loc[index] = False
                continue
            if not years or max(years) >= int(holdout.loc[index]):
                ok.loc[index] = False
    if "min_train_year" in predictions.columns or "train_year_min" in predictions.columns:
        # A minimum alone cannot prove the maximum is earlier.
        if not {"max_train_year", "train_year_max", "train_years"} & columns:
            return True, False
    return True, bool(ok.all())


def _expanding_counts(metrics: pd.DataFrame) -> bool:
    subset = metrics.loc[
        metrics["species"].eq("chinook")
        & metrics["feature_set"].eq("season_tides")
        & metrics["model"].eq("ridge")
    ].sort_values("holdout_year")
    if subset.empty or subset["holdout_year"].duplicated().any():
        return False
    train = pd.to_numeric(subset["train_rows"], errors="coerce").to_numpy()
    test = pd.to_numeric(subset["test_rows"], errors="coerce").to_numpy()
    if not np.isfinite(train).all() or not np.isfinite(test).all():
        return False
    if len(train) == 1:
        return bool(train[0] > 0 and test[0] > 0)
    return all(train[i] == train[i - 1] + test[i - 1] for i in range(1, len(train)))


def reproduce_control_record(
    summary: pd.DataFrame,
    *,
    predictions: pd.DataFrame | None = None,
    seasonal_daily: pd.DataFrame | None = None,
    metrics: pd.DataFrame | None = None,
    summary_sha_matches: bool | None = None,
    seasonal_daily_sha_matches: bool | None = None,
    yearly_sha_matches: bool | None = None,
) -> dict:
    """Recompute the published Chinook ridge season-tides skill. Metrics and booleans only."""
    species, feature_set, model = CHINOOK_RIDGE_SEASON_TIDES
    rows = summary.loc[
        summary["species"].eq(species)
        & summary["feature_set"].eq(feature_set)
        & summary["model"].eq(model)
    ]
    if len(rows) != 1:
        raise InvariantViolation("expected exactly one chinook season_tides ridge summary row")
    row = rows.iloc[0]
    seasonal_mae = float(row["seasonal_climatology_pooled_mae"])
    model_mae = float(row["model_pooled_mae"])
    published_skill = float(row["model_skill_vs_seasonal_pct"])
    recomputed = score_skill(model_mae, seasonal_mae, baseline_name=SEASONAL_BASELINE_NAME)
    record = {
        "published_seasonal_mae": seasonal_mae,
        "published_model_mae": model_mae,
        "published_skill_pct": published_skill,
        "recomputed_skill_pct": recomputed,
        "skill_abs_diff": abs(recomputed - published_skill),
        "skill_matches_published": abs(recomputed - published_skill) <= 1e-9,
        "holdout_years": int(row["holdout_years"]),
        "test_days": int(row["test_days"]),
        "years_beating_seasonal_published": int(row["years_beating_seasonal"]),
        "approved_for_modeling": bool(row["approved_for_modeling"]),
        "posthoc_selected_model": bool(row["posthoc_selected_model"]),
        "prospective_skill": prospective_skill_claim_allowed(),
        "predictions_checked": predictions is not None,
        "seasonal_daily_checked": seasonal_daily is not None,
        "metrics_checked": metrics is not None,
        "train_year_column_present": False,
        "train_years_strictly_before_test_verified": False,
        "no_2027_in_predictions_verified": False,
        "no_2027_in_seasonal_daily_verified": False,
        "prediction_source_wdfw_only": False,
        "odfw_rows_present": True,
        "species_pooled_in_one_target": True,
        "holdout_year_equals_calendar_year": False,
        "expanding_train_row_arithmetic_consistent": False,
        "daily_model_mae_matches_published": False,
        "daily_seasonal_mae_matches_published": False,
        "years_beating_matches_published": False,
        "test_days_match_scored_rows": False,
        "recomputed_model_mae": None,
        "recomputed_seasonal_mae": None,
        "model_mae_abs_diff": None,
        "seasonal_mae_abs_diff": None,
        "matched_daily_rows": 0,
        "years_beating_seasonal_recomputed": 0,
    }
    record.update(_sha_flags(summary_sha_matches, "summary"))
    record.update(_sha_flags(seasonal_daily_sha_matches, "seasonal_daily"))
    record.update(_sha_flags(yearly_sha_matches, "yearly"))
    if metrics is not None:
        record["expanding_train_row_arithmetic_consistent"] = _expanding_counts(metrics)
        if (pd.to_numeric(metrics["holdout_year"], errors="coerce") >= PROSPECTIVE_YEAR).any():
            record["expanding_train_row_arithmetic_consistent"] = False
    if predictions is None or seasonal_daily is None:
        return _jsonable(record)

    scored = predictions.loc[
        predictions["species"].eq(species)
        & predictions["feature_set"].eq(feature_set)
        & predictions["model"].eq(model)
    ].copy()
    daily = seasonal_daily.loc[seasonal_daily["species"].eq(species)].copy()
    if scored.empty or daily.empty:
        raise InvariantViolation("missing chinook daily rows for the control recompute")
    present, verified = _train_years_verified(predictions)
    record["train_year_column_present"] = present
    record["train_years_strictly_before_test_verified"] = verified
    pred_dates = pd.to_datetime(predictions["date"], errors="coerce")
    daily_dates = pd.to_datetime(seasonal_daily["date"], errors="coerce")
    record["no_2027_in_predictions_verified"] = bool(
        pred_dates.notna().all()
        and not (pred_dates.dt.year >= PROSPECTIVE_YEAR).any()
        and not (pd.to_numeric(predictions["holdout_year"], errors="coerce") >= PROSPECTIVE_YEAR).any()
    )
    record["no_2027_in_seasonal_daily_verified"] = bool(
        daily_dates.notna().all()
        and not (daily_dates.dt.year >= PROSPECTIVE_YEAR).any()
        and not (pd.to_numeric(seasonal_daily["holdout_year"], errors="coerce") >= PROSPECTIVE_YEAR).any()
    )
    sources = set(predictions["source"].astype(str))
    record["prediction_source_wdfw_only"] = sources == {"wdfw"}
    record["odfw_rows_present"] = any(source.startswith("odfw") for source in sources)
    species_per_target = predictions.groupby("target")["species"].nunique()
    record["species_pooled_in_one_target"] = bool((species_per_target > 1).any())
    scored_dates = pd.to_datetime(scored["date"], errors="coerce")
    record["holdout_year_equals_calendar_year"] = bool(
        scored_dates.notna().all()
        and scored_dates.dt.year.eq(pd.to_numeric(scored["holdout_year"], errors="coerce")).all()
    )
    record["prediction_target_chinook_cpue_only_on_scored_rows"] = bool(
        set(scored["target"].astype(str)) == {"chinook_cpue"}
        and set(scored["species"].astype(str)) == {"chinook"}
    )
    keys = ["date", "species", "holdout_year", "actual_cpue"]
    merged = scored.merge(daily, on=keys, how="outer", indicator=True, validate="one_to_one")
    if not merged["_merge"].eq("both").all():
        raise InvariantViolation("chinook model days and seasonal-baseline days do not match")
    actual = merged["actual_cpue"].to_numpy(dtype=float)
    model_error = np.abs(actual - merged["predicted_cpue"].to_numpy(dtype=float))
    seasonal_error = np.abs(actual - merged["seasonal_climatology_predicted_cpue"].to_numpy(dtype=float))
    recomputed_model = float(model_error.mean())
    recomputed_seasonal = float(seasonal_error.mean())
    by_year = merged.assign(_model=model_error, _seasonal=seasonal_error).groupby("holdout_year")
    year_model = by_year["_model"].mean()
    year_seasonal = by_year["_seasonal"].mean()
    years_better = int((year_model < year_seasonal).sum())
    record.update({
        "recomputed_model_mae": recomputed_model,
        "recomputed_seasonal_mae": recomputed_seasonal,
        "model_mae_abs_diff": abs(recomputed_model - model_mae),
        "seasonal_mae_abs_diff": abs(recomputed_seasonal - seasonal_mae),
        "daily_model_mae_matches_published": abs(recomputed_model - model_mae) <= 1e-9,
        "daily_seasonal_mae_matches_published": abs(recomputed_seasonal - seasonal_mae) <= 1e-9,
        "matched_daily_rows": int(len(merged)),
        "years_beating_seasonal_recomputed": years_better,
        "years_beating_matches_published": years_better == int(row["years_beating_seasonal"]),
        "test_days_match_scored_rows": int(row["test_days"]) == int(len(merged)),
    })
    return _jsonable(record)


def _jsonable(record: dict) -> dict:
    clean = {}
    for key, value in record.items():
        if value is None:
            clean[key] = None
        elif isinstance(value, (np.floating, float)):
            clean[key] = float(value)
        elif isinstance(value, (np.integer, int)) and not isinstance(value, bool):
            clean[key] = int(value)
        elif isinstance(value, (np.bool_, bool)):
            clean[key] = bool(value)
        else:
            raise InvariantViolation(f"control record field {key} is not a metric or boolean")
    return clean


def _read_csv(path: str) -> pd.DataFrame:
    return pd.read_csv(path)


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(argv=None) -> int:
    """Read caller-supplied CSVs and write a metrics/boolean reproduction record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary-csv", required=True)
    parser.add_argument("--predictions-csv")
    parser.add_argument("--seasonal-daily-csv")
    parser.add_argument("--metrics-csv")
    parser.add_argument("--yearly-csv")
    parser.add_argument("--manifest-json")
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    manifest = {}
    if args.manifest_json:
        manifest = json.loads(Path(args.manifest_json).read_text())
    output_sha = manifest.get("output_sha256") or {}
    summary_matches = None
    daily_matches = None
    yearly_matches = None
    if args.manifest_json:
        summary_matches = _sha256(args.summary_csv) == output_sha.get("summary")
        if args.seasonal_daily_csv:
            daily_matches = _sha256(args.seasonal_daily_csv) == output_sha.get("daily")
        if args.yearly_csv:
            yearly_matches = _sha256(args.yearly_csv) == output_sha.get("yearly")
    record = reproduce_control_record(
        _read_csv(args.summary_csv),
        predictions=_read_csv(args.predictions_csv) if args.predictions_csv else None,
        seasonal_daily=_read_csv(args.seasonal_daily_csv) if args.seasonal_daily_csv else None,
        metrics=_read_csv(args.metrics_csv) if args.metrics_csv else None,
        summary_sha_matches=summary_matches,
        seasonal_daily_sha_matches=daily_matches,
        yearly_sha_matches=yearly_matches,
    )
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
