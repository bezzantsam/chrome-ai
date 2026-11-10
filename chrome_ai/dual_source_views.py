"""Build source-specific Oregon/Washington Buoy 10 modeling views and paired QA.

Oregon estimates, Oregon samples and Washington samples are *three separate
outcomes* from one fishery system, not three independent fishing-day examples.
The single-date pairing is for diagnostic agreement, NEVER a same-day forecast
feature. All produced files remain research-only and unapproved.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .odfw_reports import REPORT_YEARS
from .enso_history import CLIMATE_SOURCES, PARSER as ENSO_PARSER
from .tide_backfill import _is_resumable


class IntegrationError(ValueError):
    """Incomplete, tampered or semantically incompatible fishery input."""


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_odfw_reports(folder: Path) -> tuple[pd.DataFrame, list[dict]]:
    """Load only staged source files that match their original raw/PDF manifest."""
    folder = Path(folder)
    frames = []
    audit = []
    for year in REPORT_YEARS:
        manifest_path = folder / f"odfw_buoy10_{year}_manifest.json"
        if not manifest_path.is_file():
            audit.append({"year": year, "status": "missing_pdf_report"})
            continue
        info = json.loads(manifest_path.read_text())
        if info.get("year") != year or info.get("status") != "staged_needs_review":
            audit.append({"year": year, "status": "not_staged",
                          "error": info.get("error")})
            continue
        pdf = folder / f"odfw_buoy10_{year}_raw.pdf"
        csv = folder / f"odfw_buoy10_{year}_staged.csv"
        if (not pdf.is_file() or not csv.is_file() or
                _digest(pdf) != info.get("raw_sha256") or
                _digest(csv) != info.get("staged_sha256")):
            raise IntegrationError(f"ODFW {year}: raw/staged checksum mismatch")
        data = pd.read_csv(csv)
        basis = info.get("report_basis")
        if basis not in {"sampled", "estimated"}:
            raise IntegrationError(f"ODFW {year}: missing source basis")
        if (set(data["source_dataset"].astype(str)) != {"odfw_" + basis}
                or set(data["report_year"].astype(int)) != {year}):
            raise IntegrationError(f"ODFW {year}: source method or year mismatch")
        if not data["approved_for_modeling"].eq(False).all():
            raise IntegrationError("Unexpected change to ODFW source approval status")
        dates = pd.to_datetime(data["date"], errors="coerce")
        if (dates.isna().any() or not dates.dt.year.eq(year).all()
                or dates.dt.strftime("%Y-%m-%d").duplicated().any()
                or dates.dt.month.eq(8).sum() != 31):
            raise IntegrationError(f"ODFW {year}: invalid or incomplete daily date coverage")
        if not data["sampling_status"].isin(
            ["observed_effort", "zero_effort_not_model_label"]
        ).all():
            raise IntegrationError(f"ODFW {year}: unrecognized sampling status")
        frames.append(data)
        audit.append({
            "year": year, "status": "verified_staged",
            "basis": basis, "daily_rows": len(data),
            "raw_pdf_sha256": info["raw_sha256"],
            "source_url": info.get("source_url"),
            "excluded_incomplete_date_labels": info.get(
                "excluded_incomplete_date_labels", []
            ),
        })
    if len(frames) != len(REPORT_YEARS):
        missing = [item["year"] for item in audit
                   if item["status"] != "verified_staged"]
        raise IntegrationError(
            f"ODFW expected all {len(REPORT_YEARS)} official report years; "
            f"missing/unverified years: {missing}. No partial-source model views."
        )
    result = pd.concat(frames, ignore_index=True).sort_values("date")
    if result.date.duplicated().any():
        raise IntegrationError("ODFW dates duplicated across year reports")
    return result.reset_index(drop=True), audit


def load_verified_tides(folder: Path, years: set[int]) -> pd.DataFrame:
    frames = []
    for year in sorted(years):
        if _is_resumable(Path(folder), year) is None:
            raise IntegrationError(f"NOAA Astoria {year} tide source hashes or coverage not verified")
        path = Path(folder) / f"astoria_predicted_hilo_{year}_daily.csv"
        frame = pd.read_csv(path)
        frames.append(frame)
    out = pd.concat(frames, ignore_index=True)
    if out.date.duplicated().any():
        raise IntegrationError("Duplicate NOAA dates")
    return out


def load_enso_candidates(folder: Path, years: set[int]) -> tuple[pd.DataFrame, dict]:
    """Verify NOAA original bytes and model-embargoed annual ENSO lag features."""
    folder = Path(folder)
    manifest_path = folder / "enso_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if (manifest.get("status") != "staged_needs_review"
            or manifest.get("parser_version") != ENSO_PARSER
            or manifest.get("approved_for_modeling") is not False
            or manifest.get("feature_availability_verified") is not False):
        raise IntegrationError("ENSO source has an unexpected approval/version status")
    for index_name, url in CLIMATE_SOURCES.items():
        info = manifest["source_indices"][index_name]
        if info["source_url"] != url:
            raise IntegrationError(f"ENSO {index_name}: source URL mismatch")
        raw = folder / f"cpc_{index_name}_raw.txt"
        processed = folder / f"cpc_{index_name}_seasonal.csv"
        if (_digest(raw) != info["raw_sha256"]
                or _digest(processed) != info["seasonal_sha256"]):
            raise IntegrationError(f"ENSO {index_name}: source checksum mismatch")
    path = folder / "enso_lagged_year_candidates.csv"
    if _digest(path) != manifest["features_sha256"]:
        raise IntegrationError("ENSO annual candidate features checksum mismatch")
    data = pd.read_csv(path)
    if ("year" not in data or data["year"].duplicated().any()
            or not data["year"].between(2014, 2026).all()
            or not data["approved_for_modeling"].eq(False).all()
            or not data["feature_availability_verified"].eq(False).all()):
        raise IntegrationError("ENSO annual candidates have invalid year or review state")
    required = {f"roni_peak_warm_lag{lag}y" for lag in range(1, 6)}
    required |= {f"roni_peak_cold_lag{lag}y" for lag in range(1, 6)}
    required |= {"roni_max_warm_2to5y", "roni_strong_warm_signal_2to5y"}
    if not required.issubset(data.columns):
        raise IntegrationError("ENSO candidate features missing registered 2–5y lags")
    if not years.issubset(set(data["year"].astype(int))):
        raise IntegrationError(f"ENSO data missing outcome years: "
                               f"{sorted(years - set(data.year.astype(int)))}")
    return data, manifest


def build_review_only_views(
    odfw: pd.DataFrame,
    wdfw: pd.DataFrame,
    tides: pd.DataFrame,
) -> dict[str, pd.DataFrame]:
    """One target per source/method, no same-day catch leakage or label pooling."""
    if odfw.date.duplicated().any() or wdfw.date.duplicated().any():
        raise IntegrationError("Duplicate source dates")
    features = ["date", "tide_high_ft", "tide_low_ft", "tide_range_ft"]
    if not set(features).issubset(tides.columns):
        raise IntegrationError("Required historical predicted tide columns absent")
    base_tides = tides[features].copy()
    if base_tides.date.duplicated().any():
        raise IntegrationError("Duplicate tide feature dates")
    grouped = {}
    for name, source in [("wdfw", wdfw), *[
        (group_name, group_data) for group_name, group_data
        in odfw.groupby("source_dataset", sort=True)
    ]]:
        if name not in {"wdfw", "odfw_estimated", "odfw_sampled"}:
            raise IntegrationError(f"Unrecognized outcome type: {name}")
        frame = source.copy()
        frame["date"] = pd.to_datetime(frame["date"], errors="raise").dt.strftime("%Y-%m-%d")
        joined = frame.merge(base_tides, how="left", on="date", validate="one_to_one")
        if joined[features[1:]].isna().any().any():
            raise IntegrationError(f"{name}: missing NOAA predicted tides on fishery days")
        joined["august_day"] = pd.to_datetime(joined.date).dt.day
        joined["source_dataset"] = name
        joined["approved_for_modeling"] = False
        joined["paired_same_day_catches_are_features"] = False
        for fish in ("chinook", "coho"):
            if name.startswith("odfw"):
                denom = pd.to_numeric(joined["effort_count"], errors="raise")
                kept = pd.to_numeric(joined[f"{fish}_kept"], errors="raise")
                released = pd.to_numeric(joined[f"{fish}_released"], errors="raise")
                target_name = (f"{fish}_sample_encounter_cpue"
                               if name == "odfw_sampled" else f"{fish}_encounter_cpue")
                joined[target_name] = ((kept + released)
                                       / denom.where(denom > 0))
            else:
                # WDFW retained CPUE only; never impute unreported releases.
                denom = pd.to_numeric(joined[f"{fish}_anglers"], errors="coerce")
                kept = pd.to_numeric(joined[f"{fish}_kept"], errors="coerce")
                valid = denom.gt(0) & kept.notna()
                # WDFW aggregate marks unsampled, incomplete, or retention
                # restriction days as invalid. These must not become "zero
                # Coho" (or Chinook) training targets, even when catch is 0.
                complete_col = f"{fish}_complete"
                if complete_col in joined:
                    complete = joined[complete_col]
                    if not complete.isin([True, False]).all():
                        raise IntegrationError(
                            f"WDFW {fish} completeness flags are not boolean"
                        )
                    valid &= complete.eq(True)
                joined[f"{fish}_cpue"] = (kept / denom.where(valid))
        grouped[name] = joined.sort_values("date").reset_index(drop=True)
    return grouped


def paired_source_audit(views: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per matched date; outcomes stay separate and retrospective."""
    if "wdfw" not in views:
        raise IntegrationError("WDFW source required for paired audit")
    wdfw = views["wdfw"]
    columns = ["date", "chinook_cpue", "coho_cpue"]
    paired = wdfw[columns].rename(columns={
        "chinook_cpue": "wdfw_chinook_retained_cpue",
        "coho_cpue": "wdfw_coho_retained_cpue",
    }).copy()
    # Preserve caught-fish evidence with illegal/ambiguous retention as a
    # distinct retrospective audit signal, never combined with legal harvest.
    raw_catch_col = "chinook_reported_kept_any_status_cpue_candidate"
    if raw_catch_col in wdfw:
        paired["wdfw_chinook_reported_kept_any_status_cpue_audit_only"] = (
            wdfw[raw_catch_col]
        )
    if "chinook_illegal_retention_documented" in wdfw:
        paired["wdfw_chinook_illegal_retention_documented"] = (
            wdfw["chinook_illegal_retention_documented"]
        )
    for label in ("odfw_sampled", "odfw_estimated"):
        if label not in views:
            continue
        data = views[label]
        kept = ["date", "chinook_kept", "coho_kept", "effort_count",
                "chinook_released", "coho_released"]
        named = data[kept].copy()
        named.columns = ["date"] + [label + "_" + key for key in kept[1:]]
        paired = paired.merge(named, on="date", how="left", validate="one_to_one")
    # Keep only matched agency dates, not extra samples in the training table.
    matched_cols = [c for c in paired if c.startswith("odfw_")
                    and c.endswith("_effort_count")]
    if matched_cols:
        mask = pd.concat([paired[c].notna() for c in matched_cols], axis=1).any(axis=1)
        paired = paired.loc[mask].copy()
    else:
        paired = paired.iloc[:0].copy()
    paired["audit_only_no_prediction_feature"] = True
    paired["approved_for_modeling"] = False
    if paired.date.duplicated().any():
        raise IntegrationError("Paired view created duplicate fishing dates")
    return paired.sort_values("date").reset_index(drop=True)


def write_views(
    odfw_dir: Path, wdfw_dir: Path, tide_dir: Path, output_dir: Path,
    *, climate_dir: Path | None = None,
) -> dict:
    odfw, odfw_sources = load_odfw_reports(odfw_dir)
    # WDFW's staged 2015/2025 exceptions and sample rules still need review.
    wdfw_file = Path(wdfw_dir) / "wdfw_daily_retained_cpue_2014_2026.csv"
    audit_path = Path(wdfw_dir) / "historical_audit.json"
    audit = json.loads(audit_path.read_text())
    if audit.get("ready_for_modeling") is not False:
        raise IntegrationError("Expected unapproved WDFW research backfill")
    wdfw = pd.read_csv(wdfw_file)
    if not set(["date", "chinook_kept", "coho_kept",
                "chinook_anglers", "coho_anglers"]).issubset(wdfw.columns):
        raise IntegrationError("WDFW historical source lacks required catch/effort columns")
    if (pd.to_datetime(wdfw["date"], errors="coerce").isna().any()
            or wdfw["date"].duplicated().any()):
        raise IntegrationError("WDFW historical source has invalid/duplicate dates")
    years = set(pd.to_datetime(pd.concat(
        [odfw.date, wdfw.date], ignore_index=True
    )).dt.year.astype(int))
    tides = load_verified_tides(tide_dir, years)
    views = build_review_only_views(odfw, wdfw, tides)
    climate_audit_sha = None
    if climate_dir is not None:
        climate, climate_manifest = load_enso_candidates(climate_dir, years)
        climate_audit_sha = _digest(Path(climate_dir) / "enso_manifest.json")
        # The NOAA climate index is regional, year-resolution context.
        # All actual catch observations remain source-specific, and the
        # index is *not* a target or a currently permitted benchmark feature.
        for name, source in list(views.items()):
            frame = source.copy()
            frame["year"] = pd.to_datetime(frame["date"]).dt.year
            feature_cols = [
                key for key in climate.columns
                if key not in {"approved_for_modeling", "feature_availability_verified",
                               "index_vintage", "target_species"}
            ]
            frame = frame.merge(
                climate[feature_cols], on="year",
                how="left", validate="many_to_one"
            )
            if frame["roni_max_warm_2to5y"].isna().any():
                raise IntegrationError(f"{name}: missing NOAA ENSO annual lag features")
            frame["climate_candidate_only_not_forecast_approved"] = True
            frame["climate_publication_vintage_verified"] = False
            frame["approved_for_modeling"] = False
            views[name] = frame
    paired = paired_source_audit(views)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    entries = {}
    for name, frame in views.items():
        path = out / f"model_view_{name}.csv"
        frame.to_csv(path, index=False)
        entries[name] = {
            "rows": len(frame), "source_specific_target": (
                "retained_cpue" if name == "wdfw" else
                ("sampled_encounter_cpue" if name == "odfw_sampled" else "estimated_encounter_cpue")
            ), "staged_sha256": _digest(path)
        }
    matched_path = out / "matched_dates_cross_agency_audit.csv"
    paired.to_csv(matched_path, index=False)
    qa_rows = []
    for source_name, frame in views.items():
        dates = pd.to_datetime(frame["date"])
        for year, block in frame.groupby(dates.dt.year, sort=True):
            qa_rows.append({
                "source": source_name,
                "year": int(year),
                "daily_rows": len(block),
                "august_rows": int(pd.to_datetime(block["date"]).dt.month.eq(8).sum()),
                "chinook_target_observed_days": int(
                    block["chinook_cpue" if source_name == "wdfw" else
                          ("chinook_sample_encounter_cpue" if source_name == "odfw_sampled"
                           else "chinook_encounter_cpue")].notna().sum()
                ),
                "coho_target_observed_days": int(
                    block["coho_cpue" if source_name == "wdfw" else
                          ("coho_sample_encounter_cpue" if source_name == "odfw_sampled"
                           else "coho_encounter_cpue")].notna().sum()
                ),
                "coho_incomplete_or_closed_wdfw_days": (
                    int(block["coho_complete"].eq(False).sum())
                    if source_name == "wdfw" and "coho_complete" in block
                    else None
                ),
                "chinook_documented_illegal_retention_days": (
                    int(block["chinook_illegal_retention_documented"].eq(True).sum())
                    if source_name == "wdfw"
                    and "chinook_illegal_retention_documented" in block
                    else None
                ),
                "chinook_research_only_raw_kept_signal_days": (
                    int(block[
                        "chinook_reported_kept_any_status_cpue_candidate"
                    ].notna().sum())
                    if source_name == "wdfw"
                    and "chinook_reported_kept_any_status_cpue_candidate" in block
                    else None
                ),
                "coho_days_with_releases_reported": (
                    int(pd.to_numeric(block["coho_released"], errors="coerce").gt(0).sum())
                    if source_name.startswith("odfw") else None
                ),
                "coho_zero_effort_odfw_days": (
                    int(pd.to_numeric(block["effort_count"], errors="coerce").eq(0).sum())
                    if source_name.startswith("odfw") else None
                ),
                "review_required": True,
            })
    qa_path = out / "source_year_coverage_review.csv"
    pd.DataFrame(qa_rows).sort_values(["source", "year"]).to_csv(
        qa_path, index=False
    )
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "approved_for_training": False,
        "review_required": True,
        "enso_manifest_sha256": climate_audit_sha,
        "enso_index_kind": "RONI_ERSSTv6_primary_ONI_ERSSTv6_comparator"
                           if climate_dir is not None else None,
        "enso_lags_are_candidate_only": True if climate_dir is not None else None,
        "sources": odfw_sources,
        "wdfw_historical_audit_sha256": _digest(audit_path),
        "wdfw_staged_daily_sha256": _digest(wdfw_file),
        "wdfw_source_audit_errors": audit.get("errors", []),
        "views": entries,
        "source_year_coverage_sha256": _digest(qa_path),
        "matched_agency_days": len(paired),
        "matched_agency_audit_sha256": _digest(matched_path),
        "warning": "The same dates must not be counted as independent fishing "
                   "days; agency catch definitions and estimation methods differ. "
                   "Neither WDFW retained nor ODFW encounter outcomes are known "
                   "before a same-day forecast. Do not train without formal audit.",
    }
    (out / "source_model_views_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--odfw-dir", type=Path, default=Path("artifacts/odfw_reports"))
    p.add_argument("--wdfw-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--tide-dir", type=Path, default=Path("artifacts/tides_historical"))
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--climate-dir", type=Path, default=None,
                   help="Optional hashed NOAA RONI/ONI archive for unapproved 1–5y lag candidates")
    a = p.parse_args(argv)
    summary = write_views(
        a.odfw_dir, a.wdfw_dir, a.tide_dir, a.output_dir,
        climate_dir=a.climate_dir
    )
    for key, entry in summary["views"].items():
        print(f"{key}: {entry['rows']} provisional model rows "
              f"({entry['source_specific_target']})")
    print(f"Matched Oregon/Washington fishing dates: "
          f"{summary['matched_agency_days']}. "
          "All views review-only; no model trained.")


if __name__ == "__main__":
    main()
