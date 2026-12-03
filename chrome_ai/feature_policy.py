"""Conservative candidate-feature registry and forward-year ablation screening.

Gather data widely, but promote only a few nonredundant, verified-as-of
features. This module does not collect or train and cannot authorize a source
for modeling; it is a reproducible guardrail and research-screening policy.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Iterable

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class FeatureFamily:
    """Candidate columns expected from later, independently audited ETL."""

    columns: tuple[str, ...]
    kind: str
    availability: str
    note: str


# These are planned feature interfaces, NOT a declaration that every column
# exists, has been downloaded, or is usable in a live forecast.
FEATURE_FAMILIES: dict[str, FeatureFamily] = {
    "season": FeatureFamily(
        ("august_day",), "calendar", "known_ahead",
        "Always derive day of month from forecast date; simple benchmark baseline.",
    ),
    "predicted_tides": FeatureFamily(
        ("tide_high_ft", "tide_low_ft", "tide_range_ft"),
        "astronomical_prediction", "known_ahead",
        "Use NOAA predicted astronomical tides from a source archived/available before issue time.",
    ),
    "regulations": FeatureFamily(
        ("chinook_retention_open", "coho_retention_open"),
        "legal_fishing_opportunity", "publication_required",
        "Use rules effective by fishing date and publicly announced before issuance.",
    ),
    "river": FeatureFamily(
        ("river_flow_lag3d", "river_temp_lag3d", "river_turbidity_lag3d"),
        "hydrology", "publication_required",
        "Require verified historical report timestamps; lagged day alone is research-only.",
    ),
    "marine": FeatureFamily(
        ("wave_height_lag3d", "wind_speed_lag3d", "sea_temp_anomaly_lag7d"),
        "marine", "publication_required",
        "Use prior-published marine conditions, not completed forecast-date observations.",
    ),
    "passage": FeatureFamily(
        ("bonneville_chinook_lag7d", "bonneville_coho_lag7d"),
        "fish_passage", "publication_required",
        "Passage is upstream of Buoy 10; only dated, pre-issued counts can qualify.",
    ),
    "preseason_run_strength": FeatureFamily(
        ("preseason_chinook_forecast", "preseason_coho_forecast"),
        "preseason_forecast", "publication_required",
        "Original forecast issue date required, never revised final-season returns.",
    ),
    "prior_year_context": FeatureFamily(
        ("prior_season_chinook_cpue", "prior_season_coho_cpue"),
        "historical_fishery", "publication_required",
        "One or more *completed prior seasons* only, source and definition matched.",
    ),
    "enso_cohort_lag": FeatureFamily(
        ("roni_peak_warm_lag2y", "roni_peak_warm_lag3y",
         "roni_peak_warm_lag4y", "roni_peak_warm_lag5y"),
        "climate_cohort_exposure", "publication_required",
        "Official NOAA RONI ERSSTv6. Test 2-5-year salmon age/cohort "
        "lags one at a time with forward-year ablations; do not assume "
        "causal effects, historical vintages or extra independent days.",
    ),
    "long_climate": FeatureFamily(
        ("pdo_last_published",),
        "low_frequency_climate", "publication_required",
        "Lower priority: test separately after core environmental features; beware revisions.",
    ),
}

# Important: current trainable benchmark remains explicitly limited to season
# and predicted tides in chrome_ai.benchmark.FEATURE_SETS. Registry does not
# add any new features to that benchmark without audited ETL changes.
MAX_FEATURES_PER_EXPERIMENT = 10


def resolve_experimental_features(
    families: Iterable[str],
    *,
    approved_families: Iterable[str] = (),
    availability_verified: Iterable[str] = (),
    max_features: int = MAX_FEATURES_PER_EXPERIMENT,
) -> list[str]:
    """Validate an explicitly approved experimental combination.

    Both data-quality approval and forecast-time source availability are
    required, *independently*. The approvals are parameters from documented
    manual review and are NEVER inferred from column presence or file count.
    """
    names = tuple(families)
    if not names or len(set(names)) != len(names):
        raise ValueError("Request unique, nonempty feature-family names")
    unknown = set(names) - FEATURE_FAMILIES.keys()
    if unknown:
        raise ValueError(f"Unknown feature families: {sorted(unknown)}")
    approved = set(approved_families)
    unavailable = set(names) - approved
    if unavailable:
        raise ValueError(f"Feature-family data quality not approved: {sorted(unavailable)}")
    verified = set(availability_verified)
    unverified = {name for name in names
                  if FEATURE_FAMILIES[name].availability == "publication_required"
                  and name not in verified}
    if unverified:
        raise ValueError(f"Forecast-time publication not verified: {sorted(unverified)}")
    columns = [field for name in names for field in FEATURE_FAMILIES[name].columns]
    if len(columns) != len(set(columns)):
        raise ValueError("Duplicate feature names between groups")
    if max_features < 1 or len(columns) > max_features:
        raise ValueError(f"Too many features for a compact experiment: {len(columns)}")
    return columns


def screen_forward_year_ablation(
    baseline: pd.DataFrame,
    candidate: pd.DataFrame,
    *,
    model: str = "ridge",
    min_holdout_years: int = 4,
    min_median_gain: float = 0.02,
    min_fraction_better: float = 0.60,
) -> dict:
    """Compare identical forward-year holdouts; only an *exploratory* screen.

    The function never approves data, models or future deployment. A positive
    result can be due to repeated historical model selection. 2027+ excluded.
    Unmatched years/effort and inconsistent source/species are hard failures.
    """
    required = {"source", "species", "model", "holdout_year", "mae", "test_rows"}
    for label, table in (("baseline", baseline), ("candidate", candidate)):
        missing = required - set(table.columns)
        if missing:
            raise ValueError(f"{label} missing metric fields: {sorted(missing)}")
    a = baseline.loc[baseline.model == model].copy()
    b = candidate.loc[candidate.model == model].copy()
    if a.empty or b.empty:
        raise ValueError(f"No rows for fixed model {model!r}")
    keys = ["source", "species", "holdout_year"]
    for label, frame in (("baseline", a), ("candidate", b)):
        if frame[keys].isna().any().any() or frame.duplicated(keys).any():
            raise ValueError(f"{label} has missing or duplicate holdout keys")
        if frame["source"].nunique() != 1 or frame["species"].nunique() != 1:
            raise ValueError("Compare one source and species at a time")
        if not pd.to_numeric(frame["holdout_year"], errors="coerce").between(2014, 2026).all():
            raise ValueError("Only historical holdouts through 2026 are eligible")
        if pd.to_numeric(frame["mae"], errors="coerce").isna().any():
            raise ValueError(f"{label} has invalid MAE")
        if (pd.to_numeric(frame["mae"]) < 0).any():
            raise ValueError(f"{label} has negative MAE")
    if set(map(tuple, a[keys].to_numpy())) != set(map(tuple, b[keys].to_numpy())):
        raise ValueError("Candidate and baseline must cover exactly the same holdout years")
    if len(a) < min_holdout_years:
        raise ValueError("Too few independent held-out years for comparison")
    both = a.merge(b, on=keys, suffixes=("_baseline", "_candidate"), validate="one_to_one")
    if (both.test_rows_baseline != both.test_rows_candidate).any():
        raise ValueError("Different test samples; compare on identical evaluation dates")
    if (both.mae_baseline <= 0).any():
        raise ValueError("Baseline MAE must be positive for relative comparisons")
    gain = (both.mae_baseline - both.mae_candidate) / both.mae_baseline
    median = float(gain.median())
    fraction = float((gain > 0).mean())
    worst = float(gain.min())
    passes = median >= min_median_gain and fraction >= min_fraction_better
    return {
        "source": str(both.source.iloc[0]),
        "species": str(both.species.iloc[0]),
        "model": model,
        "holdout_years": len(both),
        "median_relative_mae_gain": median,
        "fraction_of_years_better": fraction,
        "worst_relative_gain": worst,
        "passes_exploratory_screen": bool(passes),
        "ready_for_training_or_forecasts": False,
        "warning": (
            "This is retrospective ablation screening, not proven generalization "
            "or approval. Past years have been examined repeatedly; keep 2027 "
            "prospective outcomes out of model selection."
        ),
    }
