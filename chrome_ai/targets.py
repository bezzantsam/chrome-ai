"""Source-specific fishery outcomes, never silently mixing catch definitions."""
from __future__ import annotations

import pandas as pd

TARGETS = {
    "odfw": {"chinook": "chinook_encounter_cpue", "coho": "coho_encounter_cpue"},
    "wdfw": {"chinook": "chinook_cpue", "coho": "coho_cpue"},
}
DEFINITIONS = {"odfw": "kept_plus_released_per_angler_trip", "wdfw": "retained_catch_per_sampled_angler"}


def source_target(source: str, species: str) -> str:
    try:
        return TARGETS[source][species]
    except KeyError as exc:
        raise ValueError("source must be odfw/wdfw and species must be chinook/coho") from exc


def standardize_observations(df: pd.DataFrame, source: str, species: str) -> pd.DataFrame:
    """Audit and standardize source-specific daily CPUE.

    WDFW requires pre-aggregated daily data from process_wdfw.py. In particular,
    do not average CPUE of multiple WDFW sampling strata, or impute releases.
    """
    target = source_target(source, species)
    if "date" not in df:
        raise ValueError("Missing required date column")
    data = df.copy()
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    if data["date"].isna().any():
        raise ValueError("Invalid dates present; fix source parsing before modeling")
    if data["date"].dt.normalize().duplicated().any():
        raise ValueError("Duplicate fishing dates; aggregate sampling strata first")
    if source == "odfw":
        denom, kept, released = "angler_trips", f"{species}_kept", f"{species}_released"
        required = [denom, kept, released]
        for c in required:
            if c not in data:
                raise ValueError(f"ODFW requires {c}; do not manufacture released catch")
            data[c] = pd.to_numeric(data[c], errors="coerce")
        if (data[required] < 0).any().any():
            raise ValueError("Negative catch/effort in ODFW input")
        calc = (data[kept] + data[released]) / data[denom].where(data[denom] > 0)
    else:
        denom, kept = f"{species}_anglers", f"{species}_kept"
        required = [denom, kept]
        for c in required:
            if c not in data:
                raise ValueError(f"WDFW requires {c}; use pre-aggregated daily strata")
            data[c] = pd.to_numeric(data[c], errors="coerce")
        if (data[required] < 0).any().any():
            raise ValueError("Negative catch/effort in WDFW input")
        calc = data[kept] / data[denom].where(data[denom] > 0)
    # A raw per-source table may lack the precomputed target; compute the
    # exact source-specific definition. When provided, audit it against counts.
    if target in data:
        supplied = pd.to_numeric(data[target], errors="coerce")
        comparable = supplied.notna() & calc.notna()
        if comparable.any() and ((supplied[comparable] - calc[comparable]).abs() > 1e-5).any():
            raise ValueError(f"Existing {target} disagrees with source catches and effort")
    data[target] = calc
    data["year"] = data["date"].dt.year
    data["source_dataset"] = source
    data["cpue_definition"] = DEFINITIONS[source]
    return data.sort_values("date").reset_index(drop=True)
