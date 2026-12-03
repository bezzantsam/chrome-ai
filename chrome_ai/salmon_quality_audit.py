"""Audit *why* WDFW Chinook/Coho August CPUE is missing.

Use the actual original staged source strata, each day's retention notes and
the audited daily aggregate. A date omitted from an agency report is *not*
a zero-catch observation. No approval, retraining or prediction occurs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pandas as pd

from .provisional_eval import QUARANTINED_SOURCE_DATES


class SalmonQualityError(ValueError):
    """The WDFW research source or its audit lineage is inconsistent."""


BOOLEAN_COLUMNS = (
    "sample_valid", "chinook_closed", "coho_closed",
    "chinook_retention_note_conflict", "coho_retention_note_conflict",
    "chinook_illegal_retention_asterisk",
)
REQUIRED_SOURCE = {
    "date", "year", "source_row", "sample_valid", "chinook_closed",
    "coho_closed", "chinook_kept", "coho_kept", "anglers",
    "chinook_retention_note_conflict", "coho_retention_note_conflict",
    "chinook_illegal_retention_asterisk",
    "chinook_reported_kept_any_status", "coho_reported_kept_any_status",
    "retention_notes",
}
REQUIRED_DAILY = {
    "date", "year", "sample_rows",
    "chinook_complete", "coho_complete",
    "chinook_cpue", "coho_cpue",
    "chinook_retention_note_conflict", "coho_retention_note_conflict",
    "chinook_reported_kept_any_status",
    "chinook_reported_kept_any_status_cpue_candidate",
    "coho_reported_kept_any_status",
    "coho_reported_kept_any_status_cpue_candidate",
    "chinook_illegal_retention_documented",
    "chinook_documented_illegal_kept",
}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require_booleans(data: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    result = data.copy()
    for field in columns:
        if field not in result:
            raise SalmonQualityError(f"Missing required boolean flag: {field}")
        # CSV read normally yields bool dtype, but raw text inputs must not be
        # converted with bool('False') == True.
        if pd.api.types.is_bool_dtype(result[field]):
            if result[field].isna().any():
                raise SalmonQualityError(f"Null source boolean flag: {field}")
            continue
        if not result[field].dropna().astype(str).isin(["True", "False"]).all() or result[field].isna().any():
            raise SalmonQualityError(f"Invalid source boolean flag: {field}")
        result[field] = result[field].astype(str).map({"True": True, "False": False})
    return result


def audit_august(
    source: pd.DataFrame, daily: pd.DataFrame,
    *, years=range(2014, 2027),
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One row per August date/year with species-specific missing reasons."""
    if not REQUIRED_SOURCE.issubset(source.columns):
        raise SalmonQualityError(f"Missing WDFW source fields: {sorted(REQUIRED_SOURCE - set(source))}")
    if not REQUIRED_DAILY.issubset(daily.columns):
        raise SalmonQualityError(f"Missing WDFW daily fields: {sorted(REQUIRED_DAILY - set(daily))}")
    source = _require_booleans(source, BOOLEAN_COLUMNS)
    daily = _require_booleans(daily, (
        "chinook_complete", "coho_complete",
        "chinook_retention_note_conflict", "coho_retention_note_conflict",
        "chinook_illegal_retention_documented",
    ))
    for name, frame in (("source", source), ("daily", daily)):
        parsed = pd.to_datetime(frame["date"], errors="coerce")
        if (parsed.isna().any()
                or not parsed.dt.year.eq(pd.to_numeric(frame["year"], errors="coerce")).all()):
            raise SalmonQualityError(f"{name}: invalid date/year mismatch")
    if daily.date.duplicated().any():
        raise SalmonQualityError("Duplicate WDFW aggregate daily date")
    # Guard against silent inconsistency between the saved source-stratum
    # catch/effort and the aggregated daily CPUE on complete days.
    for fish in ("chinook", "coho"):
        observed = daily[daily[f"{fish}_complete"]]
        if observed[f"{fish}_cpue"].isna().any():
            raise SalmonQualityError(f"{fish}: complete day has missing CPUE")
    selected_years = sorted(set(int(y) for y in years))
    if not selected_years or any(not 2014 <= y <= 2026 for y in selected_years):
        raise SalmonQualityError("Audit years must be 2014–2026")

    daily_by_date = daily.set_index("date", drop=False)
    strata = {day: block for day, block in source.groupby("date")}
    rows = []
    for year in selected_years:
        for date in pd.date_range(f"{year}-08-01", f"{year}-08-31"):
            day = date.strftime("%Y-%m-%d")
            block = strata.get(day)
            record = daily_by_date.loc[day] if day in daily_by_date.index else None
            if (block is None) != (record is None):
                raise SalmonQualityError(f"{day}: unmatched daily/source-strata rows")
            notes = "" if block is None else " | ".join(
                sorted(set(block.retention_notes.dropna().astype(str).str.strip()) - {""})
            )
            result = {
                "date": day, "year": year,
                "listed_in_wdfw_source": block is not None,
                "source_strata_count": 0 if block is None else len(block),
                "source_notes": notes[:400],
                "sampled_strata": 0 if block is None else int(block.sample_valid.sum()),
                "chinook_documented_illegal_kept": (
                    float(record["chinook_documented_illegal_kept"])
                    if record is not None
                    and pd.notna(record["chinook_documented_illegal_kept"])
                    else None
                ),
                "approved_for_modeling": False,
                "reported_kept_rate_is_research_only": True,
            }
            for fish in ("chinook", "coho"):
                observed = record is not None and pd.notna(record[f"{fish}_cpue"])
                completed = record is not None and bool(record[f"{fish}_complete"])
                if observed and not completed:
                    raise SalmonQualityError(f"{day}: {fish} CPUE populated despite incomplete flag")
                source_conflict = bool(
                    block is not None
                    and block[f"{fish}_retention_note_conflict"].any()
                )
                if source_conflict and observed:
                    raise SalmonQualityError(
                        f"{day}: {fish} retention conflict still has a model CPUE"
                    )
                source_illegal_star = bool(
                    fish == "chinook" and block is not None
                    and block["chinook_illegal_retention_asterisk"].any()
                )
                if source_illegal_star and observed:
                    raise SalmonQualityError(
                        f"{day}: illegal starred Chinook still has a model CPUE"
                    )
                result[f"{fish}_retention_note_conflict"] = source_conflict
                result[f"{fish}_illegal_retention_star"] = source_illegal_star
                # 2015: the joint-state ODFW/WDFW August 27 action closed
                # Chinook retention at Buoy 10 August 29–September 30,
                # while hatchery Coho remained legal. Official references:
                # https://www.dfw.state.or.us/agency/commission/minutes/15/09_september/index.asp
                # https://www.dfw.state.or.us/fish/OSCRP/CRM/FS/15/15_08_27_f5.pdf
                # These closed dates must not become zero-catch labels even
                # when the 2015 WDFW table says 'missing retained catch'.
                closed_2015_chinook = (
                    year == 2015 and fish == "chinook" and day >= "2015-08-29"
                )
                if closed_2015_chinook and observed:
                    raise SalmonQualityError(
                        f"{day}: {fish} CPUE contradicts verified 2015 closure"
                    )
                # 2020 opening and Chinook-retention dates are confirmed
                # by the joint ODFW/WDFW August 27 fact sheet:
                # https://wdfw.wa.gov/sites/default/files/2020-08/08-27-20_fall_fact_sheet_no3_final.pdf
                # Aug 1–13 were *before the salmon season*, not unexplained
                # catchless days. Chinook retention ended AFTER Aug 27;
                # Coho retention stayed open. Never turn either into zero CPUE.
                preopen_2020 = year == 2020 and day < "2020-08-14"
                closed_2020_chinook = (
                    year == 2020 and fish == "chinook" and day >= "2020-08-28"
                )
                if (preopen_2020 or closed_2020_chinook) and observed:
                    raise SalmonQualityError(
                        f"{day}: {fish} CPUE contradicts verified 2020 regulation"
                    )
                if closed_2015_chinook:
                    reason = "official_2015_chinook_retention_closed"
                elif preopen_2020:
                    reason = "official_2020_preopening_no_salmon_fishery"
                elif closed_2020_chinook:
                    reason = "official_2020_chinook_retention_closed"
                elif block is None:
                    reason = "not_listed_in_agency_report"
                elif source_illegal_star:
                    reason = "illegal_retained_chinook_reported_to_enforcement"
                elif source_conflict:
                    reason = "retention_note_conflicts_with_kept_catch"
                elif day in QUARANTINED_SOURCE_DATES and observed:
                    # Reviewed sample-effort anomaly. Keep the staged rate in
                    # *_observed_cpue. Do not clear it for training and do not
                    # replace it with zero.
                    reason = QUARANTINED_SOURCE_DATES[day]
                elif observed:
                    reason = "observed_retained_cpue"
                elif block[f"{fish}_closed"].any():
                    reason = "retention_closed_or_release_only"
                elif not block.sample_valid.any():
                    reason = "not_sampled_or_zero_effort"
                elif not block.sample_valid.all():
                    reason = "partly_unsampled_strata"
                elif block[f"{fish}_kept"].isna().any():
                    reason = "missing_retained_catch_in_source"
                else:
                    reason = "incomplete_or_invalid_effort"
                result[f"{fish}_reason"] = reason
                result[f"{fish}_observed_cpue"] = (
                    float(record[f"{fish}_cpue"]) if observed else None
                )
                # Reported retained fish count is still biological evidence,
                # even if retention was prohibited or the regulation note
                # conflicts. It is NOT the full encounter count and MUST
                # NOT replace lawful harvest CPUE as a model target.
                result[f"{fish}_reported_kept_any_status"] = (
                    float(record[f"{fish}_reported_kept_any_status"])
                    if record is not None
                    and pd.notna(record[f"{fish}_reported_kept_any_status"])
                    else None
                )
                result[f"{fish}_reported_kept_rate_candidate"] = (
                    float(record[f"{fish}_reported_kept_any_status_cpue_candidate"])
                    if record is not None
                    and pd.notna(record[f"{fish}_reported_kept_any_status_cpue_candidate"])
                    else None
                )
            rows.append(result)
    detail = pd.DataFrame(rows)
    summaries = []
    for year, group in detail.groupby("year", sort=True):
        rec = {"year": int(year),
               "august_days": len(group),
               "agency_reported_dates": int(group.listed_in_wdfw_source.sum()),
               "unlisted_august_dates": int((~group.listed_in_wdfw_source).sum())}
        for fish in ("chinook", "coho"):
            col = f"{fish}_reason"
            rec[f"{fish}_observed_august_days"] = int(
                group[col].eq("observed_retained_cpue").sum()
            )
            rec[f"{fish}_closed_or_release_only_august_days"] = int(
                group[col].eq("retention_closed_or_release_only").sum()
            )
            rec[f"{fish}_retention_conflict_august_days"] = int(
                group[col].eq("retention_note_conflicts_with_kept_catch").sum()
            )
            rec[f"{fish}_illegal_retention_star_august_days"] = int(
                group[col].eq("illegal_retained_chinook_reported_to_enforcement").sum()
            )
            rec[f"{fish}_source_effort_anomaly_august_days"] = int(
                group[col].eq(group["date"].map(QUARANTINED_SOURCE_DATES)).sum()
            )
            rec[f"{fish}_kept_signal_even_if_retention_prohibited_days"] = int(
                group[f"{fish}_reported_kept_rate_candidate"].notna().sum()
                - group[col].eq("observed_retained_cpue").sum()
            )
            rec[f"{fish}_unsampled_august_days"] = int(
                group[col].isin(["not_sampled_or_zero_effort",
                                 "partly_unsampled_strata"]).sum()
            )
            rec[f"{fish}_verified_2015_closed_august_days"] = int(
                group[col].eq("official_2015_chinook_retention_closed").sum()
            )
            rec[f"{fish}_verified_2020_preopening_august_days"] = int(
                group[col].eq("official_2020_preopening_no_salmon_fishery").sum()
            )
            rec[f"{fish}_verified_2020_closed_august_days"] = int(
                group[col].eq("official_2020_chinook_retention_closed").sum()
            )
            rec[f"{fish}_unlisted_august_days"] = rec["unlisted_august_dates"]
        summaries.append(rec)
    return detail, pd.DataFrame(summaries)


def write_quality_audit(
    historical_dir: Path, snapshot_dir: Path, output_dir: Path,
) -> dict:
    historical_dir = Path(historical_dir)
    snapshot_dir = Path(snapshot_dir)
    output_dir = Path(output_dir)
    historical_audit_path = historical_dir / "historical_audit.json"
    upstream = json.loads(historical_audit_path.read_text())
    original = snapshot_dir / "wdfw_buoy10_index.html"
    if upstream.get("source_sha256") != _digest(original):
        raise SalmonQualityError("Original WDFW HTML differs from historical audited snapshot")
    if upstream.get("ready_for_modeling") is not False:
        raise SalmonQualityError("Expected staged-but-unapproved historical WDFW data")
    source_path = historical_dir / "wdfw_all_years_source_rows.csv"
    daily_path = historical_dir / "wdfw_daily_retained_cpue_2014_2026.csv"
    detail, summary = audit_august(
        pd.read_csv(source_path), pd.read_csv(daily_path)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    dates_path = output_dir / "wdfw_august_date_reasons.csv"
    summary_path = output_dir / "wdfw_august_year_summary.csv"
    detail.to_csv(dates_path, index=False)
    summary.to_csv(summary_path, index=False)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "review_required",
        "approved_for_modeling": False,
        "automated_training": False,
        "source_html_sha256": _digest(original),
        "historical_audit_sha256": _digest(historical_audit_path),
        "source_strata_sha256": _digest(source_path),
        "daily_staged_sha256": _digest(daily_path),
        "date_reasons_sha256": _digest(dates_path),
        "year_summary_sha256": _digest(summary_path),
        "historical_warnings": upstream.get("errors", []),
        "august_day_audit_rows": len(detail),
        "warning": "Most categories are parser-derived audit cues; 2015 "
                   "Aug 29–31 Chinook retention closure and the 2020 dates "
                   "are independently documented agency regulations. A date "
                   "missing from an agency table is not automatically closed "
                   "or fish-absent. The reviewed 2025-08-27 cross-species "
                   "effort anomaly is labeled and kept as staged evidence, "
                   "not deleted and not set to zero. Review all other "
                   "source-specific flags. This audit does not approve modeling.",
    }
    (output_dir / "wdfw_august_quality_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n"
    )
    return {"detail": detail, "summary": summary, "manifest": manifest}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    parser.add_argument("--snapshot-dir", type=Path, default=Path("artifacts/source_refresh"))
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/quality_audit"))
    parser.add_argument("--refresh-historical", action="store_true",
                        help="Reparse verified WDFW source HTML into review-only history before the audit")
    args = parser.parse_args(argv)
    if args.refresh_historical:
        from .history import historical_backfill
        history = historical_backfill(
            args.snapshot_dir, args.historical_dir
        )
        print("WDFW historical reparse complete; "
              f"{len(history['errors'])} source QA warnings retained. "
              "Unapproved data only.")
    report = write_quality_audit(
        args.historical_dir, args.snapshot_dir, args.output_dir
    )
    print("WDFW August coverage/closure/effort research audit (not training):")
    subset = report["summary"].loc[report["summary"].year.isin(
        [2015, 2017, 2020, 2024, 2025]
    )]
    print(subset.to_string(index=False))
    print(f"Reviewed {report['manifest']['august_day_audit_rows']} August date slots. "
          "Detailed flags: artifacts/quality_audit/wdfw_august_date_reasons.csv. "
          "No model trained.")


if __name__ == "__main__":
    main()
