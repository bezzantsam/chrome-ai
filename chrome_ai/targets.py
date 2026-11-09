"""Source-specific fishery outcomes, never silently mixing catch definitions."""
from __future__ import annotations

import pandas as pd

TARGETS = {
    # Legacy already-prepared Oregon estimated trip dataset.
    "odfw": {"chinook": "chinook_encounter_cpue", "coho": "coho_encounter_cpue"},
    # Raw ODFW PDF types MUST be kept distinct. Their denominators are not interchangeable.
    "odfw_estimated": {"chinook": "chinook_encounter_cpue", "coho": "coho_encounter_cpue"},
    "odfw_sampled": {"chinook": "chinook_sample_encounter_cpue", "coho": "coho_sample_encounter_cpue"},
    "wdfw": {"chinook": "chinook_cpue", "coho": "coho_cpue"},
}
DEFINITIONS = {
    "odfw": "kept_plus_released_per_angler_trip",
    "odfw_estimated": "estimated_kept_plus_released_per_estimated_angler_trip",
    "odfw_sampled": "sampled_kept_plus_reported_releases_per_sampled_angler",
    "wdfw": "retained_catch_per_sampled_angler",
}


def source_target(source: str, species: str) -> str:
    try:
        return TARGETS[source][species]
    except KeyError as exc:
        raise ValueError("source must be odfw, odfw_estimated, odfw_sampled or wdfw; species chinook/coho") from exc


def standardize_observations(df: pd.DataFrame, source: str, species: str) -> pd.DataFrame:
    """Audit and standardize source-specific daily CPUE.

    WDFW requires pre-aggregated daily data from process_wdfw.py. In particular,
    do not average CPUE of multiple WDFW sampling strata, or impute releases.
    """
    target = source_target(source, species)
    if "date" not in df:
        raise ValueError("Missing required date column")
    data = df.copy()
    if "source_dataset" in data:
        reported = set(data["source_dataset"].dropna().astype(str).unique())
        if reported and reported != {source}:
            raise ValueError(f"Input source_dataset {sorted(reported)} does not match requested {source}; no target mixing")
    if source.startswith("odfw") and "approved_for_modeling" in data:
        if not data["approved_for_modeling"].eq(True).all():
            raise ValueError("Unapproved ODFW PDF rows cannot be fed into a model")
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    if data["date"].isna().any():
        raise ValueError("Invalid dates present; fix source parsing before modeling")
    if data["date"].dt.normalize().duplicated().any():
        raise ValueError("Duplicate fishing dates; aggregate sampling strata first")
    if source in {"odfw", "odfw_estimated", "odfw_sampled"}:
        denom = "sampled_anglers" if source == "odfw_sampled" else "angler_trips"
        kept, released = f"{species}_kept", f"{species}_released"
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
