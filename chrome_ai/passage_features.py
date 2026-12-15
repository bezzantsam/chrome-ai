"""Leakage-conscious historical features from daily fish-passage/environment series.

Research-lag features use a declared MINIMUM DELAY, not verified publication
timestamps; they are intentionally NOT certified forecast-ahead predictors.
Deployable as-of features require an actual published/available timestamp.
"""
from __future__ import annotations

import re
import numpy as np
import pandas as pd


def _dates(frame: pd.DataFrame, column: str = "date") -> pd.Series:
    if column not in frame:
        raise ValueError(f"Missing {column}")
    result = pd.to_datetime(frame[column], errors="coerce")
    if result.isna().any():
        raise ValueError("Invalid observation dates")
    return result.dt.normalize()


def research_lag_features(
    fishing_days: pd.DataFrame,
    daily_observations: pd.DataFrame,
    *,
    value_columns: tuple[str, ...] = ("adult_count",),
    prefix: str = "bonneville_chinook",
    min_delay_days: int = 3,
    windows: tuple[int, ...] = (3, 7),
) -> pd.DataFrame:
    """Join calendar-day trailing signal features; no forward/back filling.

    At fishing date t, lag3 uses ONLY observation date <= t-3. A lag3
    7-day mean uses observation dates t-9..t-3. This is a retrospective
    feature candidate; publication times have not been independently proven.
    """
    if min_delay_days < 1:
        raise ValueError("Require at least one whole day of lag")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", prefix):
        raise ValueError("Unsafe feature prefix")
    if not windows or any(w < 2 for w in windows) or len(set(windows)) != len(windows):
        raise ValueError("Rolling windows must be unique and >= 2")
    fishing = fishing_days.copy()
    fishing["date"] = _dates(fishing)
    if fishing["date"].duplicated().any():
        raise ValueError("Duplicate fishing dates")
    observations = daily_observations.copy()
    observations["date"] = _dates(observations)
    if observations["date"].duplicated().any():
        raise ValueError("Duplicate environmental/passage observation dates")
    missing = [c for c in value_columns if c not in observations]
    if missing:
        raise ValueError(f"Missing feature columns: {missing}")
    if observations.empty or fishing.empty:
        raise ValueError("Need nonempty fishing dates and source observations")
    for c in value_columns:
        numeric = pd.to_numeric(observations[c], errors="coerce")
        # Reject nonempty malformed numeric values rather than silently invent NaN.
        if (observations[c].notna() & numeric.isna()).any():
            raise ValueError(f"Invalid numeric values in {c}")
        observations[c] = numeric

    start = min(fishing["date"].min(), observations["date"].min())
    stop = max(fishing["date"].max(), observations["date"].max())
    calendar = observations.set_index("date").reindex(pd.date_range(start, stop, freq="D"))
    generated = pd.DataFrame({"date": calendar.index})
    for field in value_columns:
        lagged = calendar[field].shift(min_delay_days)
        generated[f"{prefix}_{field}_lag{min_delay_days}d"] = lagged.to_numpy()
        for width in sorted(windows):
            trailing = calendar[field].rolling(width, min_periods=width).mean()
            generated[f"{prefix}_{field}_mean{width}d_lag{min_delay_days}d"] = (
                trailing.shift(min_delay_days).to_numpy()
            )
    result = fishing.merge(generated, on="date", how="left", validate="one_to_one")
    result["feature_availability_status"] = "research_only_publication_delay_unverified"
    result["assumed_minimum_lag_days"] = min_delay_days
    return result


def published_asof_features(
    forecasts: pd.DataFrame,
    observations: pd.DataFrame,
    *,
    value_column: str,
    prefix: str,
    issuance_column: str = "forecast_issued_utc",
    availability_column: str = "available_at_utc",
) -> pd.DataFrame:
    """Latest actually available observation at each UTC forecast issuance.

    This refuses a missing publication timestamp. 'Available at' must reflect
    VERIFIED source timing before this function can be treated as deployable.
    """
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", prefix):
        raise ValueError("Unsafe feature prefix")
    if issuance_column not in forecasts:
        raise ValueError("Forecast issuance timestamp is required")
    if availability_column not in observations:
        raise ValueError("Verified publication/availability timestamp is required")
    if value_column not in observations or "date" not in observations:
        raise ValueError("Missing value or observation date")
    if forecasts.empty or observations.empty:
        raise ValueError("Require forecasts and observations")
    left = forecasts.copy()
    left["_issue_utc"] = pd.to_datetime(left[issuance_column], errors="coerce", utc=True)
    if left["_issue_utc"].isna().any():
        raise ValueError("Invalid forecast timestamps")
    right = observations.copy()
    right["_available_utc"] = pd.to_datetime(
        right[availability_column], errors="coerce", utc=True)
    right["_observation_date"] = _dates(right)
    right["_count"] = pd.to_numeric(right[value_column], errors="coerce")
    if right["_available_utc"].isna().any():
        raise ValueError("Missing or invalid publication timestamps")
    if (right[value_column].notna() & right["_count"].isna()).any():
        raise ValueError("Invalid numeric feature input")
    if right["_available_utc"].duplicated().any():
        raise ValueError("Duplicate release timestamps require source audit")
    left["_row_order"] = range(len(left))
    joined = pd.merge_asof(
        left.sort_values("_issue_utc"),
        right[["_available_utc", "_observation_date", "_count"]].sort_values("_available_utc"),
        left_on="_issue_utc", right_on="_available_utc", direction="backward",
        allow_exact_matches=True,
    ).sort_values("_row_order")
    if "_observation_date" in joined and "date" in joined:
        target = _dates(joined)
        future = joined["_observation_date"].notna() & (
            joined["_observation_date"] >= target
        )
        # Passage through dams on target fishing day is never eligible.
        if future.any():
            raise ValueError("Same-day or future observation used for forecast")
    joined[f"{prefix}_{value_column}_last_published"] = joined["_count"]
    joined[f"{prefix}_last_published_observation_date"] = joined["_observation_date"]
    joined[f"{prefix}_last_published_at_utc"] = joined["_available_utc"]
    return joined.drop(columns=[
        "_issue_utc", "_available_utc", "_observation_date", "_count", "_row_order"
    ]).reset_index(drop=True)
