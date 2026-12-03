"""Coverage audit for staged local fisheries archives.

The auditor reports missing, stale, duplicated, and inconsistent records.
It does not download, impute, or rewrite source files. Missing days, closed
retention, parser rejects, and zero effort are never emitted as catch CPUE 0.
ODFW encounter CPUE and WDFW retained CPUE stay in separate series.

Exit policy
-----------
0
    The audit finished. Scientific missingness, closures, preserved negative
    source values, quarantines, and files that are not on disk are listed and
    do not by themselves change the exit code.
2
    A configured integrity check failed: checksum mismatch, duplicate natural
    key, an NDBC-style sentinel or negative count stored as a real zero, or a
    zero-effort positive catch stored as CPUE 0. Findings are still written.
"""
from __future__ import annotations

import argparse
from calendar import monthrange
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys

import pandas as pd

FINDING_COLUMNS = (
    "source_family",
    "series_id",
    "year",
    "date_or_blank",
    "status",
    "n_rows",
    "n_missing",
    "n_duplicate_keys",
    "n_negative",
    "n_sentinel_as_zero",
    "checksum_ok",
    "warning",
)
STATUSES = frozenset({
    "present",
    "missing",
    "rejected",
    "negative_source_value",
    "closed",
    "duplicate",
    "checksum_mismatch",
    "unverified",
})
# Numeric NOAA sentinels. Direction 99 is a real heading and is not listed.
NDBC_SENTINELS = {
    "WDIR": {999.0, -99.0},
    "MWD": {999.0, -99.0},
    "WSPD": {99.0, 999.0},
    "GST": {99.0, 999.0},
    "WVHT": {99.0, 999.0},
    "DPD": {99.0, 999.0},
    "APD": {99.0, 999.0},
    "PRES": {9999.0},
    "ATMP": {999.0},
    "WTMP": {999.0},
    "DEWP": {999.0},
}
NDBC_DAILY_FIELDS = ("wspd", "gst", "wvht", "dpd", "apd", "pres", "atmp", "wtmp")
NDBC_FIELD_BY_DAILY = {
    "wspd": "WSPD",
    "gst": "GST",
    "wvht": "WVHT",
    "dpd": "DPD",
    "apd": "APD",
    "pres": "PRES",
    "atmp": "ATMP",
    "wtmp": "WTMP",
}
USGS_PARAMETERS = {
    "00060": "river_flow",
    "00010": "river_temp",
    "63680": "river_turbidity",
}
QUARANTINED_DATES = {
    "2025-08-27": "inconsistent_cross_species_sample_effort",
}
WDFW_SPECIES = ("chinook", "coho")
HARD_EXIT = 2

_HASHES: dict[str, str] = {}


def make_finding(
    *,
    source_family: str,
    series_id: str,
    status: str,
    year: int | str = "",
    date_or_blank: str = "",
    n_rows: int = 0,
    n_missing: int = 0,
    n_duplicate_keys: int = 0,
    n_negative: int = 0,
    n_sentinel_as_zero: int = 0,
    checksum_ok: bool | None = None,
    warning: str = "",
) -> dict:
    """Return one normalized finding. No CPUE value is attached."""
    if status not in STATUSES:
        raise ValueError(f"Unknown coverage status: {status}")
    return {
        "source_family": source_family,
        "series_id": series_id,
        "year": "" if year == "" else int(year),
        "date_or_blank": "" if date_or_blank is None else str(date_or_blank),
        "status": status,
        "n_rows": int(n_rows),
        "n_missing": int(n_missing),
        "n_duplicate_keys": int(n_duplicate_keys),
        "n_negative": int(n_negative),
        "n_sentinel_as_zero": int(n_sentinel_as_zero),
        "checksum_ok": checksum_ok,
        "warning": warning,
    }


def is_hard_integrity_failure(row: dict) -> bool:
    if row.get("status") in {"checksum_mismatch", "duplicate"}:
        return True
    if int(row.get("n_duplicate_keys") or 0) > 0:
        return True
    if int(row.get("n_sentinel_as_zero") or 0) > 0:
        return True
    if row.get("checksum_ok") is False:
        return True
    warning = row.get("warning") or ""
    if "zero_effort_positive_catch_rate_emitted" in warning:
        return True
    return False


def integrity_failures(findings: list[dict]) -> list[dict]:
    return [row for row in findings if is_hard_integrity_failure(row)]


def exit_code_for(findings: list[dict]) -> int:
    """0 when only scientific gaps remain; 2 when integrity checks fail."""
    return HARD_EXIT if integrity_failures(findings) else 0


def _blank_number(value) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except TypeError:
        return False


def audit_calendar_presence(
    observed_dates,
    expected_dates,
    *,
    source_family: str,
    series_id: str,
    year: int,
    warning: str = "missing_not_zero_catch",
) -> list[dict]:
    """Mark calendar gaps as missing. Never emit a zero CPUE for them."""
    observed = {str(day) for day in observed_dates}
    findings = []
    for day in expected_dates:
        text = str(day)
        if text in observed:
            continue
        findings.append(make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            date_or_blank=text,
            status="missing",
            n_rows=0,
            n_missing=1,
            warning=warning,
        ))
    return findings


def classify_retention_day(
    *,
    source_family: str,
    series_id: str,
    year: int,
    day: str,
    closed: bool,
    cpue,
    listed: bool = True,
) -> dict:
    """Closed retention is not a zero-catch label, even if a 0 was stored."""
    if not listed and not closed:
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            date_or_blank=day,
            status="missing",
            n_missing=1,
            warning="missing_not_zero_catch; not_listed_in_agency_report",
        )
    if closed:
        if _blank_number(cpue):
            return make_finding(
                source_family=source_family,
                series_id=series_id,
                year=year,
                date_or_blank=day,
                status="closed",
                n_rows=1 if listed else 0,
                warning="closed_retention_not_zero_catch",
            )
        stored_zero = float(cpue) == 0.0
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            date_or_blank=day,
            status="unverified",
            n_rows=1,
            n_sentinel_as_zero=1 if stored_zero else 0,
            warning="closed_retention_not_zero_catch; numeric_cpue_not_used_as_outcome",
        )
    return make_finding(
        source_family=source_family,
        series_id=series_id,
        year=year,
        date_or_blank=day,
        status="present" if listed else "missing",
        n_rows=1 if listed else 0,
        n_missing=0 if listed else 1,
        warning="observed_or_not_closed" if listed else "missing_not_zero_catch",
    )


def audit_duplicate_natural_keys(
    frame: pd.DataFrame,
    key_columns: list[str],
    *,
    source_family: str,
    series_id: str,
    year: int | str = "",
    path: str = "",
) -> dict:
    """Duplicate (source, station, species, date) or the given natural key."""
    missing_cols = [col for col in key_columns if col not in frame.columns]
    prefix = f"path={path}; " if path else ""
    if missing_cols:
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="unverified",
            n_rows=len(frame),
            warning=prefix + f"natural_key_columns_absent={','.join(missing_cols)}",
        )
    keys = frame.loc[:, key_columns]
    extra = int(keys.duplicated(keep="first").sum())
    if extra == 0:
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="present",
            n_rows=len(frame),
            warning=prefix + "natural_key_unique; keys=" + ",".join(key_columns),
        )
    duplicated = keys.loc[keys.duplicated(keep=False)]
    examples = (
        duplicated.drop_duplicates().head(5).astype(str).agg("|".join, axis=1).tolist()
    )
    return make_finding(
        source_family=source_family,
        series_id=series_id,
        year=year,
        status="duplicate",
        n_rows=len(frame),
        n_duplicate_keys=extra,
        warning=prefix + "duplicate_natural_key; keys="
        + ",".join(key_columns)
        + "; examples="
        + ",".join(examples),
    )


def audit_passage_counts(
    frame: pd.DataFrame,
    *,
    source_family: str,
    series_id: str,
    year: int,
    path: str = "",
) -> list[dict]:
    """Keep negative adult counts negative. Coercion to zero fails closed."""
    if "adult_count_source_value" not in frame.columns:
        return [make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="unverified",
            n_rows=len(frame),
            warning=f"path={path}; adult_count_source_value_absent",
        )]
    source = pd.to_numeric(frame["adult_count_source_value"], errors="coerce")
    stored = (
        pd.to_numeric(frame["adult_count"], errors="coerce")
        if "adult_count" in frame.columns
        else pd.Series(pd.NA, index=frame.index)
    )
    findings = []
    negative = source < 0
    if not bool(negative.any()):
        findings.append(make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="present",
            n_rows=len(frame),
            n_negative=0,
            warning=f"path={path}; no_negative_source_values",
        ))
        return findings
    for idx in frame.index[negative.fillna(False)]:
        value = float(source.loc[idx])
        stored_value = stored.loc[idx]
        coerced = (not _blank_number(stored_value)) and float(stored_value) == 0.0
        day = str(frame.loc[idx, "date"]) if "date" in frame.columns else ""
        findings.append(make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            date_or_blank=day,
            status="negative_source_value",
            n_rows=1,
            n_negative=1,
            n_sentinel_as_zero=1 if coerced else 0,
            warning=(
                f"path={path}; negative_source_value_preserved={value:g}; "
                + ("coerced_to_zero" if coerced else "not_coerced_to_zero")
            ),
        ))
    return findings


def summarize_ndbc_variable(values, *, sentinels: set[float]) -> dict:
    """Count real observations. Sentinel numbers are not waves or temperatures."""
    numeric = pd.to_numeric(pd.Series(list(values)), errors="coerce")
    sentinel_mask = numeric.map(
        lambda value: (not _blank_number(value)) and any(float(value) == marker for marker in sentinels)
    )
    observed = numeric.notna() & ~sentinel_mask
    return {
        "n_input": int(len(numeric)),
        "n_observed": int(observed.sum()),
        "n_sentinel": int(sentinel_mask.sum()),
        "n_missing": int((~observed).sum()),
        "observed_values": [float(value) for value in numeric.loc[observed].tolist()],
    }


def ndbc_variable_finding(
    values,
    *,
    sentinels: set[float],
    field: str,
    source_family: str,
    series_id: str,
    year: int | str = "",
    path: str = "",
) -> dict:
    summary = summarize_ndbc_variable(values, sentinels=sentinels)
    status = "present" if summary["n_observed"] else "missing"
    return make_finding(
        source_family=source_family,
        series_id=series_id,
        year=year,
        status=status,
        n_rows=summary["n_observed"],
        n_missing=summary["n_missing"],
        warning=(
            f"path={path}; field={field}; "
            f"sentinels_excluded_from_observed={summary['n_sentinel']}; "
            "not_counted_as_wave_or_temperature"
        ),
    )


def audit_sentinel_as_zero(
    *,
    raw_values,
    stored_values,
    sentinels: set[float],
    field: str,
    source_family: str,
    series_id: str,
    year: int | str = "",
    path: str = "",
) -> dict:
    """A sentinel replaced by 0 is corruption, not a calm sea or 0 C."""
    raw = pd.to_numeric(pd.Series(list(raw_values)), errors="coerce")
    stored = pd.to_numeric(pd.Series(list(stored_values)), errors="coerce")
    raw_sentinel = raw.map(
        lambda value: (not _blank_number(value)) and any(float(value) == marker for marker in sentinels)
    )
    substituted = raw_sentinel & stored.eq(0)
    observed = stored.notna() & ~raw_sentinel
    return make_finding(
        source_family=source_family,
        series_id=series_id,
        year=year,
        status="unverified" if bool(substituted.any()) else ("present" if int(observed.sum()) else "missing"),
        n_rows=int(observed.sum()),
        n_missing=int(raw_sentinel.sum()),
        n_sentinel_as_zero=int(substituted.sum()),
        warning=(
            f"path={path}; field={field}; sentinel_not_observed; "
            f"substitutions_to_zero={int(substituted.sum())}"
        ),
    )


def audit_effort_and_catch(
    frame: pd.DataFrame,
    *,
    catch_col: str,
    effort_col: str,
    source_family: str,
    series_id: str,
    year: int | str = "",
    rate_col: str | None = None,
    date_col: str = "date",
    path: str = "",
) -> list[dict]:
    """Zero or missing effort with positive catch is not a rate."""
    effort = pd.to_numeric(frame[effort_col], errors="coerce")
    catch = pd.to_numeric(frame[catch_col], errors="coerce")
    rate = (
        pd.to_numeric(frame[rate_col], errors="coerce")
        if rate_col and rate_col in frame.columns
        else None
    )
    findings = []
    for idx in frame.index:
        effort_value = effort.loc[idx]
        catch_value = catch.loc[idx]
        zero_effort = _blank_number(effort_value) or float(effort_value) == 0.0
        positive_catch = (not _blank_number(catch_value)) and float(catch_value) > 0
        if not (zero_effort and positive_catch):
            continue
        emitted = rate is not None and not _blank_number(rate.loc[idx])
        stored_zero = emitted and float(rate.loc[idx]) == 0.0
        day = str(frame.loc[idx, date_col]) if date_col in frame.columns else ""
        row_year = year
        if row_year == "" and "year" in frame.columns and not _blank_number(frame.loc[idx, "year"]):
            row_year = int(frame.loc[idx, "year"])
        findings.append(make_finding(
            source_family=source_family,
            series_id=series_id,
            year=row_year,
            date_or_blank=day,
            status="unverified",
            n_rows=1,
            n_sentinel_as_zero=1 if stored_zero else 0,
            warning=(
                f"path={path}; "
                + (
                    "zero_effort_positive_catch_rate_emitted_not_a_rate"
                    if emitted
                    else "zero_effort_positive_catch_rate_withheld_not_a_rate"
                )
            ),
        ))
    if not findings:
        findings.append(make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="present",
            n_rows=len(frame),
            warning=f"path={path}; no_zero_effort_positive_catch",
        ))
    return findings


def audit_agency_targets(frame: pd.DataFrame) -> list[dict]:
    """Split agency targets. Never build one pooled CPUE series."""
    if "agency" not in frame.columns or "target" not in frame.columns or "species" not in frame.columns:
        raise ValueError("Refusing to pool ODFW encounter CPUE with WDFW retained CPUE")
    if frame["agency"].isna().any() or frame["target"].isna().any() or frame["species"].isna().any():
        raise ValueError("Refusing to pool ODFW encounter CPUE with WDFW retained CPUE")
    findings = []
    grouped = frame.groupby(["agency", "species"], sort=True)
    for (agency, species), block in grouped:
        targets = set(block["target"].astype(str))
        if agency == "wdfw" and targets != {"retained_cpue"}:
            raise ValueError("Refusing to pool ODFW encounter CPUE with WDFW retained CPUE")
        if agency == "odfw" and targets != {"encounter_cpue"}:
            raise ValueError("Refusing to pool ODFW encounter CPUE with WDFW retained CPUE")
        if agency not in {"wdfw", "odfw"}:
            raise ValueError("Refusing to pool ODFW encounter CPUE with WDFW retained CPUE")
        kind = "retained" if agency == "wdfw" else "encounter"
        findings.append(make_finding(
            source_family=f"{agency}_{kind}",
            series_id=f"{agency}_{kind}_{species}",
            status="present",
            n_rows=int(len(block)),
            warning="source_specific_target_not_pooled",
        ))
    return findings


def audit_checksum(
    path: Path,
    claimed: str,
    *,
    source_family: str,
    series_id: str,
    year: int | str = "",
    artifacts_root: Path | None = None,
) -> dict:
    rel = _display_path(path, artifacts_root)
    if not claimed:
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="unverified",
            warning=f"path={rel}; checksum_claim_absent",
        )
    if not path.is_file():
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="missing",
            n_missing=1,
            warning=f"path={rel}; not_on_disk; claimed_sha256={claimed}",
        )
    actual = file_sha256(path)
    if actual != claimed.lower():
        return make_finding(
            source_family=source_family,
            series_id=series_id,
            year=year,
            status="checksum_mismatch",
            n_rows=1,
            checksum_ok=False,
            warning=f"path={rel}; claimed_sha256={claimed}; actual_sha256={actual}",
        )
    return make_finding(
        source_family=source_family,
        series_id=series_id,
        year=year,
        status="present",
        n_rows=1,
        checksum_ok=True,
        warning=f"path={rel}; sha256_ok",
    )


def file_sha256(path: Path) -> str:
    key = str(Path(path).resolve())
    cached = _HASHES.get(key)
    if cached:
        return cached
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    _HASHES[key] = digest.hexdigest()
    return _HASHES[key]


def _display_path(path: Path, root: Path | None) -> str:
    if root is None:
        return str(path)
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except ValueError:
        return str(path)


def _load_json(path: Path):
    return json.loads(path.read_text())


def _as_bool(series: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(series):
        return series.fillna(False)
    mapped = series.astype(str).str.strip().str.lower().map({
        "true": True, "false": False, "1": True, "0": False,
    })
    return mapped.fillna(False)


def _august_dates(year: int) -> list[str]:
    return [f"{year}-08-{day:02d}" for day in range(1, 32)]


def _calendar_dates(year: int) -> list[str]:
    days = 366 if monthrange(year, 2)[1] == 29 else 365
    start = datetime(year, 1, 1).toordinal()
    return [datetime.fromordinal(start + offset).strftime("%Y-%m-%d") for offset in range(days)]


def _year_of(value) -> int:
    return int(str(value)[:4])


def build_summary(findings: list[dict], coverage: dict, *, artifacts_root: Path) -> dict:
    failures = integrity_failures(findings)
    status_counts: dict[str, int] = {}
    for row in findings:
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1
    worst = _worst_findings(findings)
    return {
        "auditor": "chrome_ai.source_coverage_matrix",
        "artifacts_root": str(artifacts_root),
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "approved_for_training": False,
        "approved_for_modeling": False,
        "network_access": False,
        "imputations": [],
        "parser_modules_modified": False,
        "exit_policy": {
            "success": 0,
            "hard_integrity": HARD_EXIT,
            "hard_conditions": [
                "checksum_mismatch",
                "duplicate_natural_key",
                "sentinel_or_negative_or_closed_day_stored_as_real_zero",
                "zero_effort_positive_catch_stored_as_cpue",
            ],
            "listed_without_failing_the_process": [
                "scientific_missingness",
                "closed_retention",
                "negative_source_value_preserved",
                "unverified_quarantine",
                "file_or_variable_not_on_disk",
                "astronomical_tide_predictions",
            ],
        },
        "integrity_ok": not failures,
        "integrity_failure_count": len(failures),
        "integrity_failures": [_compact(row) for row in failures[:40]],
        "status_counts": status_counts,
        "finding_rows": len(findings),
        "coverage": coverage,
        "worst_findings": [_compact(row) for row in worst],
        "limitations": [
            "Local staged files only. No NOAA, USGS, WDFW, or ODFW downloads.",
            "No missing catch, passage, or environmental observation was filled with zero.",
            "ODFW encounter CPUE and WDFW retained CPUE were not pooled.",
            "August 2027 catch was not read and was not used as an outcome.",
            "Astoria tides are regenerated astronomical predictions, not issuance vintages or observed water levels.",
            "Pre-2014 NDBC gzip bytes were checksummed only. They were not parsed into daily observations.",
            "ODFW PDFs were not re-parsed. Basis and row counts come from staged tables and manifests.",
            "A file that is absent is not the same thing as a sensor the source does not observe.",
        ],
    }


def _compact(row: dict) -> dict:
    compact = {key: row.get(key) for key in FINDING_COLUMNS}
    if compact["checksum_ok"] is None:
        compact["checksum_ok"] = None
    return compact


def _worst_findings(findings: list[dict]) -> list[dict]:
    """Keep the summary short: integrity failures plus a few examples of each gap."""
    priority = (
        "checksum_mismatch",
        "duplicate_natural_key",
        "coerced_to_zero",
        "substitutions_to_zero",
        "quarantine=",
        "2024_table_ends",
        "official_closure",
        "closed_retention_not_zero_catch",
        "illegal_retained",
        "retention_note_conflicts",
        "not_on_disk",
        "basis_disagreement",
        "row_count_disagreement",
        "november_date_label",
        "published_rate_cell",
        "source_does_not_observe",
        "leading_prior_year",
        "frozen_2027",
        "partial_year_dates_after",
        "copy_sha256_disagreement",
        "negative_count_disagreement",
        "staged_daily_cpue_disagrees",
        "rejected",
    )
    chosen: list[dict] = []
    seen: set[tuple] = set()

    def take(rows: list[dict], limit: int) -> None:
        for row in rows:
            if len(chosen) >= 40:
                return
            ident = (
                row.get("source_family"), row.get("series_id"), row.get("year"),
                row.get("date_or_blank"), row.get("status"), (row.get("warning") or "")[:120],
            )
            if ident in seen:
                continue
            seen.add(ident)
            chosen.append(row)
            limit -= 1
            if limit <= 0:
                return

    take([row for row in findings if is_hard_integrity_failure(row)], 20)
    for token in priority:
        take([row for row in findings if token in (row.get("warning") or "") or row.get("status") == token], 2)
    take([row for row in findings if row.get("status") == "negative_source_value"], 3)
    return chosen


def findings_frame(findings: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(findings, columns=list(FINDING_COLUMNS))
    return frame


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def scan_artifacts(artifacts_root: Path) -> tuple[list[dict], dict]:
    """Read staged archives and return findings plus aggregate coverage."""
    root = Path(artifacts_root)
    findings: list[dict] = []
    coverage: dict = {"families_expected": [
        "historical", "model_views", "passage", "environment",
        "tides_historical", "odfw_reports", "historic_raw", "quality_audit",
    ]}
    for family in coverage["families_expected"]:
        if not (root / family).is_dir():
            findings.append(make_finding(
                source_family=family,
                series_id=f"{family}_directory",
                status="missing",
                n_missing=1,
                warning=f"path={family}; not_on_disk",
            ))
    _scan_wdfw(root, findings, coverage)
    _scan_odfw(root, findings, coverage)
    _scan_passage(root, findings, coverage)
    _scan_environment(root, findings, coverage)
    _scan_tides(root, findings, coverage)
    _scan_historic_raw(root, findings, coverage)
    _scan_checksums(root, findings, coverage)
    _note_excluded_outcomes(root, findings, coverage)
    return findings, coverage


def _scan_wdfw(root: Path, findings: list[dict], coverage: dict) -> None:
    historical = root / "historical"
    daily_path = historical / "wdfw_daily_retained_cpue_2014_2026.csv"
    source_path = historical / "wdfw_all_years_source_rows.csv"
    rejected_path = historical / "wdfw_all_years_rejected_rows.csv"
    audit_path = historical / "historical_audit.json"
    quality_path = root / "quality_audit" / "wdfw_august_date_reasons.csv"
    if not daily_path.is_file() or not source_path.is_file():
        findings.append(make_finding(
            source_family="wdfw_retained",
            series_id="wdfw_daily",
            status="missing",
            n_missing=1,
            warning="path=historical; not_on_disk",
        ))
        coverage["wdfw_retained"] = {"status": "not_on_disk"}
        return
    daily = pd.read_csv(daily_path)
    source = pd.read_csv(source_path)
    rejected = pd.read_csv(rejected_path) if rejected_path.is_file() else pd.DataFrame()
    quality = pd.read_csv(quality_path) if quality_path.is_file() else pd.DataFrame()
    audit = _load_json(audit_path) if audit_path.is_file() else {}
    for column in (
        "sample_valid", "chinook_closed", "coho_closed",
        "chinook_retention_note_conflict", "coho_retention_note_conflict",
        "chinook_illegal_retention_asterisk",
    ):
        if column in source.columns:
            source[column] = _as_bool(source[column])
    for fish in WDFW_SPECIES:
        for column in (f"{fish}_complete", f"{fish}_retention_note_conflict", "chinook_illegal_retention_documented"):
            if column in daily.columns:
                daily[column] = _as_bool(daily[column])
    daily_dates = set(daily["date"].astype(str))
    source_dates = set(source["date"].astype(str))
    findings.append(audit_duplicate_natural_keys(
        daily.assign(source="wdfw", station="buoy10"),
        ["source", "station", "date"],
        source_family="wdfw_retained",
        series_id="wdfw_daily_date",
        path=_display_path(daily_path, root),
    ))
    # Species live in columns, so the species key is checked per series below.
    for fish in WDFW_SPECIES:
        species_frame = daily.assign(source="wdfw", station="buoy10", species=fish)
        findings.append(audit_duplicate_natural_keys(
            species_frame,
            ["source", "station", "species", "date"],
            source_family="wdfw_retained",
            series_id=f"wdfw_retained_{fish}",
            path=_display_path(daily_path, root),
        ))
    if {"date", "source_row"}.issubset(source.columns):
        findings.append(audit_duplicate_natural_keys(
            source.assign(source_name="wdfw", station="buoy10"),
            ["source_name", "station", "date", "source_row"],
            source_family="wdfw_retained",
            series_id="wdfw_source_stratum",
            path=_display_path(source_path, root),
        ))
    quality_by_date = {}
    if not quality.empty and "date" in quality.columns:
        quality_by_date = {str(row.date): row for row in quality.itertuples(index=False)}
    source_by_date = {day: block for day, block in source.groupby(source["date"].astype(str), sort=False)}
    daily_by_date = {str(row.date): row for row in daily.itertuples(index=False)}
    august_counts = {fish: {"present": 0, "missing": 0, "closed": 0, "unverified": 0, "rejected": 0} for fish in WDFW_SPECIES}
    true_zeros = {fish: 0 for fish in WDFW_SPECIES}
    disagreements = []
    missing_august = {fish: [] for fish in WDFW_SPECIES}
    closed_dates = {fish: [] for fish in WDFW_SPECIES}
    years = sorted(int(year) for year in daily["year"].dropna().unique())
    for year in range(2014, 2027):
        for day in _august_dates(year):
            for fish in WDFW_SPECIES:
                status, warning, sentinel = _classify_wdfw_day(
                    day, fish, source_by_date, daily_by_date, quality_by_date,
                )
                if "quality_reason_disagreement" in warning:
                    disagreements.append(f"{day}:{fish}")
                august_counts[fish][status] = august_counts[fish].get(status, 0) + 1
                if status == "missing":
                    missing_august[fish].append(day)
                if status == "closed":
                    closed_dates[fish].append(day)
                if status == "present":
                    record = daily_by_date.get(day)
                    cpue = getattr(record, f"{fish}_cpue", None) if record is not None else None
                    kept = getattr(record, f"{fish}_kept", None) if record is not None else None
                    anglers = getattr(record, f"{fish}_anglers", None) if record is not None else None
                    if (
                        not _blank_number(cpue) and float(cpue) == 0.0
                        and not _blank_number(anglers) and float(anglers) > 0
                        and not _blank_number(kept) and float(kept) == 0.0
                    ):
                        true_zeros[fish] += 1
                    continue
                findings.append(make_finding(
                    source_family="wdfw_retained",
                    series_id=f"wdfw_retained_{fish}",
                    year=year,
                    date_or_blank=day,
                    status=status,
                    n_rows=0 if status == "missing" else 1,
                    n_missing=1 if status == "missing" else 0,
                    n_sentinel_as_zero=sentinel,
                    warning=warning + f"; path={_display_path(daily_path, root)}",
                ))
    for day, record in daily_by_date.items():
        if str(day)[5:7] == "08":
            continue
        for fish in WDFW_SPECIES:
            status, warning, sentinel = _classify_wdfw_day(
                str(day), fish, source_by_date, daily_by_date, quality_by_date,
            )
            if status == "present":
                continue
            findings.append(make_finding(
                source_family="wdfw_retained",
                series_id=f"wdfw_retained_{fish}",
                year=_year_of(day),
                date_or_blank=str(day),
                status=status,
                n_rows=0 if status == "missing" else 1,
                n_missing=1 if status == "missing" else 0,
                n_sentinel_as_zero=sentinel,
                warning=warning + f"; outside_august; path={_display_path(daily_path, root)}",
            ))
    for fish in WDFW_SPECIES:
        effort_frame = daily.rename(columns={
            f"{fish}_kept": "catch",
            f"{fish}_anglers": "effort",
            f"{fish}_cpue": "cpue",
        })
        findings.extend(audit_effort_and_catch(
            effort_frame,
            catch_col="catch",
            effort_col="effort",
            rate_col="cpue",
            source_family="wdfw_retained",
            series_id=f"wdfw_retained_{fish}",
            date_col="date",
            path=_display_path(daily_path, root),
        ))
        present_rows = int(pd.to_numeric(daily[f"{fish}_cpue"], errors="coerce").notna().sum())
        findings.append(make_finding(
            source_family="wdfw_retained",
            series_id=f"wdfw_retained_{fish}",
            status="present",
            n_rows=present_rows,
            warning=(
                f"path={_display_path(daily_path, root)}; "
                f"in_table_cpue_observed_days={present_rows}; "
                f"true_zero_retained_with_positive_august_effort={true_zeros[fish]}; "
                "not_an_odfw_encounter_series"
            ),
        ))
    if not rejected.empty:
        for row in rejected.itertuples(index=False):
            findings.append(make_finding(
                source_family="wdfw_retained",
                series_id="wdfw_rejected_rows",
                year=int(getattr(row, "year")),
                status="rejected",
                n_rows=1,
                warning=(
                    f"path={_display_path(rejected_path, root)}; "
                    f"audit_reason={getattr(row, 'audit_reason', '')}; "
                    f"error={getattr(row, 'error', '')}; not_a_zero_catch_day"
                ),
            ))
    recompute_note = _compare_wdfw_aggregate(source, daily, findings, root, daily_path)
    by_year = []
    for year, block in daily.groupby(daily["year"].astype(int), sort=True):
        dates = sorted(block["date"].astype(str))
        by_year.append({
            "year": int(year),
            "daily_rows": int(len(block)),
            "date_min": dates[0],
            "date_max": dates[-1],
            "chinook_cpue_observed": int(pd.to_numeric(block["chinook_cpue"], errors="coerce").notna().sum()),
            "coho_cpue_observed": int(pd.to_numeric(block["coho_cpue"], errors="coerce").notna().sum()),
            "chinook_cpue_blank": int(pd.to_numeric(block["chinook_cpue"], errors="coerce").isna().sum()),
            "coho_cpue_blank": int(pd.to_numeric(block["coho_cpue"], errors="coerce").isna().sum()),
        })
    coverage["wdfw_retained"] = {
        "daily_rows": int(len(daily)),
        "source_rows": int(len(source)),
        "rejected_rows": int(len(rejected)),
        "years": years,
        "date_min": str(daily["date"].min()),
        "date_max": str(daily["date"].max()),
        "year_2024_date_max": str(daily.loc[daily["year"].astype(int).eq(2024), "date"].max()),
        "august_status_counts": august_counts,
        "august_missing_dates": missing_august,
        "august_closed_dates": {fish: closed_dates[fish] for fish in WDFW_SPECIES},
        "quarantine": QUARANTINED_DATES,
        "quality_reason_disagreements_excluding_expected_quarantine_note": disagreements[:30],
        "quality_reason_disagreement_count": len(disagreements),
        "true_zero_retained_with_positive_august_effort": true_zeros,
        "historical_audit_ready_for_modeling": audit.get("ready_for_modeling"),
        "historical_audit_errors": audit.get("errors", []),
        "by_year": by_year,
        "aggregate_recomputation": recompute_note,
        "target": "retained_cpue_kept_per_sampled_angler",
        "not_pooled_with": "odfw_encounter_cpue",
    }


def _classify_wdfw_day(day, fish, source_by_date, daily_by_date, quality_by_date):
    block = source_by_date.get(day)
    record = daily_by_date.get(day)
    listed = block is not None or record is not None
    cpue = getattr(record, f"{fish}_cpue", None) if record is not None else None
    official_closed = _official_closure(day, fish)
    source_closed = bool(block is not None and block[f"{fish}_closed"].any())
    conflict = bool(
        (block is not None and block[f"{fish}_retention_note_conflict"].any())
        or (record is not None and bool(getattr(record, f"{fish}_retention_note_conflict", False)))
    )
    illegal = bool(
        fish == "chinook" and (
            (block is not None and block["chinook_illegal_retention_asterisk"].any())
            or (record is not None and bool(getattr(record, "chinook_illegal_retention_documented", False)))
        )
    )
    observed = record is not None and not _blank_number(cpue)
    if official_closed:
        status, warning = "closed", f"official_closure_not_zero_catch; rule={official_closed}"
        if observed:
            status = "unverified"
            warning += "; numeric_cpue_present_on_closed_day_not_used_as_outcome"
    elif not listed:
        status, warning = "missing", "missing_not_zero_catch; not_listed_in_agency_report"
        if day.startswith("2024-08-2") or day.startswith("2024-08-3"):
            if day >= "2024-08-26":
                warning += "; 2024_table_ends_aug_25_not_fabricated"
    elif illegal:
        status, warning = "unverified", "illegal_retained_chinook_not_legal_cpue"
    elif conflict:
        status, warning = "unverified", "retention_note_conflicts_with_kept_catch"
    elif observed:
        anglers = getattr(record, f"{fish}_anglers", None)
        if (_blank_number(anglers) or float(anglers) == 0.0):
            status, warning = "unverified", "cpue_present_with_zero_or_missing_effort_not_a_rate"
        else:
            status, warning = "present", "observed_retained_cpue"
    elif source_closed:
        status, warning = "closed", "retention_closed_or_release_only_not_zero_catch"
    elif block is not None and not bool(block["sample_valid"].any()):
        status, warning = "missing", "missing_not_zero_catch; not_sampled_or_zero_effort"
    elif block is not None and not bool(block["sample_valid"].all()):
        status, warning = "missing", "missing_not_zero_catch; partly_unsampled_strata"
    else:
        status, warning = "missing", "missing_not_zero_catch; no_usable_retained_cpue"
    if day in QUARANTINED_DATES:
        status = "unverified"
        warning = (
            f"quarantine={QUARANTINED_DATES[day]}; "
            "boats_anglers_and_kept_fish_share_one_implausible_effort; "
            "not_removed_and_not_set_to_zero; " + warning
        )
    quality_row = quality_by_date.get(day)
    sentinel = 0
    if status == "unverified" and observed and not _blank_number(cpue) and float(cpue) == 0.0:
        sentinel = 1
        warning += "; stored_zero_not_used_as_outcome"
    if quality_row is not None:
        quality_reason = str(getattr(quality_row, f"{fish}_reason", ""))
        mapped = _map_quality_reason(quality_reason)
        quarantine_expected = day in QUARANTINED_DATES and mapped == "present" and status == "unverified"
        if mapped and mapped != status and not quarantine_expected:
            warning += f"; quality_reason_disagreement={quality_reason}"
            if "unverified" in {mapped, status}:
                status = "unverified"
        elif quarantine_expected:
            warning += f"; quality_table_still_marks={quality_reason}"
    return status, warning, sentinel


def _official_closure(day: str, fish: str) -> str:
    if fish == "chinook" and day >= "2015-08-29" and day <= "2015-09-30":
        return "official_2015_chinook_retention_closed"
    if day >= "2020-08-01" and day <= "2020-08-13":
        return "official_2020_preopening_no_salmon_fishery"
    if fish == "chinook" and day >= "2020-08-28" and day <= "2020-09-30":
        return "official_2020_chinook_retention_closed"
    return ""


def _map_quality_reason(reason: str) -> str:
    return {
        "observed_retained_cpue": "present",
        "not_sampled_or_zero_effort": "missing",
        "partly_unsampled_strata": "missing",
        "missing_retained_catch_in_source": "missing",
        "incomplete_or_invalid_effort": "missing",
        "not_listed_in_agency_report": "missing",
        "official_2015_chinook_retention_closed": "closed",
        "official_2020_preopening_no_salmon_fishery": "closed",
        "official_2020_chinook_retention_closed": "closed",
        "retention_closed_or_release_only": "closed",
        "illegal_retained_chinook_reported_to_enforcement": "unverified",
        "retention_note_conflicts_with_kept_catch": "unverified",
    }.get(reason, "")


def _compare_wdfw_aggregate(source, daily, findings, root, daily_path) -> dict:
    try:
        from chrome_ai.staging import aggregate_wdfw
    except Exception as exc:  # pragma: no cover - environment specific
        return {"status": "unverified", "error": f"{type(exc).__name__}: {exc}"}
    try:
        recomputed = aggregate_wdfw(source)
        merged = daily.merge(recomputed, on="date", suffixes=("_staged", "_recomputed"), how="outer")
    except Exception as exc:
        findings.append(make_finding(
            source_family="wdfw_retained",
            series_id="wdfw_aggregate_check",
            status="unverified",
            warning=f"path={_display_path(daily_path, root)}; aggregate_check_failed={type(exc).__name__}: {exc}",
        ))
        return {"status": "unverified", "error": f"{type(exc).__name__}: {exc}"}
    mismatches = []
    for fish in WDFW_SPECIES:
        staged = pd.to_numeric(merged[f"{fish}_cpue_staged"], errors="coerce")
        fresh = pd.to_numeric(merged[f"{fish}_cpue_recomputed"], errors="coerce")
        both = staged.notna() & fresh.notna()
        disagree = both & (staged - fresh).abs().gt(1e-6)
        staged_only = staged.notna() & fresh.isna()
        fresh_only = staged.isna() & fresh.notna()
        for idx in merged.index[disagree | staged_only | fresh_only]:
            mismatches.append(f"{merged.loc[idx, 'date']}:{fish}")
            if len(mismatches) <= 20:
                findings.append(make_finding(
                    source_family="wdfw_retained",
                    series_id=f"wdfw_retained_{fish}",
                    year=_year_of(merged.loc[idx, "date"]),
                    date_or_blank=str(merged.loc[idx, "date"]),
                    status="unverified",
                    n_rows=1,
                    warning=(
                        f"path={_display_path(daily_path, root)}; "
                        "staged_daily_cpue_disagrees_with_summed_counts_over_effort; "
                        "not_rebuilt_and_not_imputed"
                    ),
                ))
    return {
        "compared_days": int(merged["date"].nunique()),
        "mismatch_count": len(mismatches),
        "mismatch_examples": mismatches[:20],
        "method": "sum catches and anglers on complete strata before division; no stratum-CPUE average",
    }


def _scan_odfw(root: Path, findings: list[dict], coverage: dict) -> None:
    report_dir = root / "odfw_reports"
    view_dir = root / "model_views"
    manifest_path = view_dir / "source_model_views_manifest.json"
    manifest = _load_json(manifest_path) if manifest_path.is_file() else {}
    claimed_sources = {int(item["year"]): item for item in manifest.get("sources", [])}
    per_year = []
    frames = []
    for year in (2023, 2024, 2025, 2026):
        staged_path = report_dir / f"odfw_buoy10_{year}_staged.csv"
        year_manifest_path = report_dir / f"odfw_buoy10_{year}_manifest.json"
        if not staged_path.is_file():
            findings.append(make_finding(
                source_family="odfw_encounter",
                series_id=f"odfw_{year}",
                year=year,
                status="missing",
                n_missing=1,
                warning=f"path={_display_path(staged_path, root)}; not_on_disk",
            ))
            per_year.append({"year": year, "status": "not_on_disk"})
            continue
        staged = pd.read_csv(staged_path)
        year_manifest = _load_json(year_manifest_path) if year_manifest_path.is_file() else {}
        basis_values = sorted(set(staged["report_basis"].astype(str))) if "report_basis" in staged else []
        dataset_values = sorted(set(staged["source_dataset"].astype(str))) if "source_dataset" in staged else []
        claim = claimed_sources.get(year, {})
        basis_agreement = (
            len(basis_values) == 1
            and basis_values[0] == str(claim.get("basis", ""))
            and basis_values[0] == str(year_manifest.get("report_basis", claim.get("basis", "")))
        )
        row_agreement = int(claim.get("daily_rows", -1)) == len(staged) == int(year_manifest.get("source_daily_rows", len(staged)))
        excluded_claim = claim.get("excluded_incomplete_date_labels", [])
        excluded_year = year_manifest.get("excluded_incomplete_date_labels", [])
        exclusion_agreement = excluded_claim == excluded_year
        status = "present" if basis_agreement and row_agreement and exclusion_agreement else "unverified"
        warning = (
            f"path={_display_path(staged_path, root)}; "
            f"staged_basis={','.join(basis_values) or 'absent'}; "
            f"manifest_basis={claim.get('basis')}; "
            f"year_manifest_basis={year_manifest.get('report_basis')}; "
            f"staged_rows={len(staged)}; manifest_rows={claim.get('daily_rows')}; "
            "basis_taken_from_staged_table_not_from_the_year_number; not_relabelled"
        )
        if not basis_agreement:
            warning += "; basis_disagreement"
        if not row_agreement:
            warning += "; row_count_disagreement"
        if not exclusion_agreement:
            warning += "; excluded_label_disagreement"
        series = dataset_values[0] if len(dataset_values) == 1 else f"odfw_{year}"
        findings.append(make_finding(
            source_family="odfw_encounter",
            series_id=series,
            year=year,
            status=status,
            n_rows=len(staged),
            warning=warning,
        ))
        if "date" in staged.columns:
            findings.append(audit_duplicate_natural_keys(
                staged.assign(source=series, station="oregon_buoy10", species="chinook_coho_table"),
                ["source", "station", "date"],
                source_family="odfw_encounter",
                series_id=series,
                year=year,
                path=_display_path(staged_path, root),
            ))
        zero_effort = staged["effort_count"].fillna(0).eq(0) if "effort_count" in staged else pd.Series(False, index=staged.index)
        for fish in WDFW_SPECIES:
            catch_cols = [column for column in (f"{fish}_kept", f"{fish}_released") if column in staged.columns]
            catch = pd.Series(0.0, index=staged.index)
            for column in catch_cols:
                catch = catch + pd.to_numeric(staged[column], errors="coerce").fillna(0)
            positive = catch.gt(0) & zero_effort
            if bool(positive.any()):
                flagged = staged.loc[positive].copy()
                flagged["catch_for_audit"] = catch.loc[positive]
                findings.extend(audit_effort_and_catch(
                    flagged,
                    catch_col="catch_for_audit",
                    effort_col="effort_count",
                    rate_col=f"{fish}_reported_rate" if f"{fish}_reported_rate" in staged.columns else None,
                    source_family="odfw_encounter",
                    series_id=f"{series}_{fish}",
                    year=year,
                    path=_display_path(staged_path, root),
                ))
        published_zero_rates = 0
        if "chinook_reported_rate" in staged.columns:
            published_zero_rates = int((zero_effort & staged["chinook_reported_rate"].eq(0)).sum())
        if published_zero_rates:
            findings.append(make_finding(
                source_family="odfw_encounter",
                series_id=series,
                year=year,
                status="unverified",
                n_rows=published_zero_rates,
                warning=(
                    f"path={_display_path(staged_path, root)}; "
                    "published_rate_cell_is_zero_with_zero_effort_not_a_model_label; "
                    f"rows={published_zero_rates}; sampling_status_marks_zero_effort; "
                    "not_counted_as_zero_catch"
                ),
            ))
        for item in excluded_claim:
            findings.append(make_finding(
                source_family="odfw_encounter",
                series_id=series,
                year=year,
                date_or_blank=str(item.get("date_label", "")),
                status="missing",
                n_missing=1,
                warning=(
                    f"path={_display_path(staged_path, root)}; "
                    "november_date_label_without_numeric_cells; "
                    "not_converted_to_a_dated_catch_row; not_a_zero"
                ),
            ))
        august_rows = int(staged["date"].astype(str).str.slice(5, 7).eq("08").sum()) if "date" in staged else 0
        sampled_blank = int(staged["sampled_anglers"].isna().sum()) if "sampled_anglers" in staged else None
        trips_blank = int(staged["angler_trips"].isna().sum()) if "angler_trips" in staged else None
        per_year.append({
            "year": year,
            "staged_rows": int(len(staged)),
            "staged_basis": basis_values,
            "manifest_basis": claim.get("basis"),
            "year_manifest_basis": year_manifest.get("report_basis"),
            "basis_agreement": basis_agreement,
            "row_agreement": row_agreement,
            "exclusion_agreement": exclusion_agreement,
            "excluded_incomplete_date_labels": excluded_claim,
            "august_rows": august_rows,
            "zero_effort_rows": int(zero_effort.sum()),
            "observed_effort_rows": int((~zero_effort).sum()),
            "published_zero_rate_on_zero_effort_rows": published_zero_rates,
            "sampled_anglers_blank_rows": sampled_blank,
            "angler_trips_blank_rows": trips_blank,
            "effort_definition": sorted(set(staged["effort_definition"].astype(str))) if "effort_definition" in staged else [],
            "approved_for_modeling": sorted(set(staged["approved_for_modeling"].astype(str))) if "approved_for_modeling" in staged else [],
            "date_min": str(staged["date"].min()) if "date" in staged else "",
            "date_max": str(staged["date"].max()) if "date" in staged else "",
        })
        staged = staged.copy()
        staged["year"] = year
        frames.append(staged)
    view_notes = {}
    if frames:
        combined = pd.concat(frames, ignore_index=True)
        for fish in WDFW_SPECIES:
            # Wide ODFW tables are one row per day, not one target series with WDFW.
            species_key = combined.assign(source=combined["source_dataset"], station="oregon_buoy10", species=fish)
            findings.append(audit_duplicate_natural_keys(
                species_key,
                ["source", "station", "species", "date"],
                source_family="odfw_encounter",
                series_id=f"odfw_staged_{fish}",
                path="odfw_reports",
            ))
    for name, dataset, encounter_cols in (
        ("model_view_odfw_estimated.csv", "odfw_estimated", ("chinook_encounter_cpue", "coho_encounter_cpue")),
        ("model_view_odfw_sampled.csv", "odfw_sampled", ("chinook_sample_encounter_cpue", "coho_sample_encounter_cpue")),
    ):
        path = view_dir / name
        if not path.is_file():
            view_notes[dataset] = {"status": "not_on_disk"}
            findings.append(make_finding(
                source_family="odfw_encounter",
                series_id=dataset,
                status="missing",
                n_missing=1,
                warning=f"path={_display_path(path, root)}; not_on_disk",
            ))
            continue
        view = pd.read_csv(path)
        approved = manifest.get("approved_for_training")
        findings.append(make_finding(
            source_family="odfw_encounter",
            series_id=dataset,
            status="present" if approved is False else "unverified",
            n_rows=len(view),
            warning=(
                f"path={_display_path(path, root)}; approved_for_training={approved}; "
                "not_a_wdfw_retained_series"
            ),
        ))
        zero = view["effort_count"].fillna(0).eq(0) if "effort_count" in view else pd.Series(False, index=view.index)
        leaked = {}
        for column in encounter_cols:
            if column not in view.columns:
                leaked[column] = "column_absent"
                continue
            leaked[column] = int((zero & pd.to_numeric(view[column], errors="coerce").notna()).sum())
            if leaked[column]:
                findings.append(make_finding(
                    source_family="odfw_encounter",
                    series_id=dataset,
                    status="unverified",
                    n_rows=leaked[column],
                    n_sentinel_as_zero=int((zero & pd.to_numeric(view[column], errors="coerce").eq(0)).sum()),
                    warning=(
                        f"path={_display_path(path, root)}; {column}_populated_on_zero_effort; not_a_rate"
                    ),
                ))
        view_notes[dataset] = {
            "rows": int(len(view)),
            "manifest_rows": (manifest.get("views") or {}).get(dataset, {}).get("rows"),
            "row_agreement": (manifest.get("views") or {}).get(dataset, {}).get("rows") == len(view),
            "years": sorted(int(value) for value in view["year"].dropna().unique()) if "year" in view else [],
            "basis": sorted(set(view["report_basis"].astype(str))) if "report_basis" in view else [],
            "zero_effort_rows": int(zero.sum()),
            "encounter_cpue_non_null_on_zero_effort": leaked,
            "approved_for_training": approved,
        }
    wdfw_view = view_dir / "model_view_wdfw.csv"
    overlap = None
    if wdfw_view.is_file() and frames:
        wdfw = pd.read_csv(wdfw_view, usecols=["date"])
        odfw_dates = set(pd.concat(frames, ignore_index=True)["date"].astype(str))
        overlap = sorted(set(wdfw["date"].astype(str)) & odfw_dates)
        findings.append(make_finding(
            source_family="cross_agency",
            series_id="same_calendar_day_not_pooled",
            status="present",
            n_rows=len(overlap),
            warning=(
                "same_calendar_day_different_agency_targets_not_pooled_and_not_independent_days; "
                f"overlap_days={len(overlap)}; manifest_matched_agency_days={manifest.get('matched_agency_days')}"
            ),
        ))
        if manifest.get("matched_agency_days") not in (None, len(overlap)):
            findings.append(make_finding(
                source_family="cross_agency",
                series_id="matched_agency_day_count",
                status="unverified",
                n_rows=len(overlap),
                warning=(
                    f"matched_day_disagreement; recomputed={len(overlap)}; "
                    f"manifest={manifest.get('matched_agency_days')}; targets_not_pooled"
                ),
            ))
    coverage["odfw_encounter"] = {
        "approved_for_training": manifest.get("approved_for_training"),
        "review_required": manifest.get("review_required"),
        "manifest_warning": manifest.get("warning"),
        "by_year": per_year,
        "views": view_notes,
        "same_calendar_day_overlap_with_wdfw": None if overlap is None else len(overlap),
        "manifest_matched_agency_days": manifest.get("matched_agency_days"),
        "target": "encounter_cpue_kept_plus_released_per_angler_effort",
        "not_pooled_with": "wdfw_retained_cpue",
        "sampled_versus_estimated": (
            "2024 staged report_basis is sampled and uses sampled anglers. "
            "2023, 2025, and 2026 staged report_basis is estimated and uses angler trips. "
            "Blank sampled_anglers on estimated reports means that column is not the sampling design, "
            "not that the file is absent."
        ),
    }


def _scan_passage(root: Path, findings: list[dict], coverage: dict) -> None:
    passage = root / "passage"
    inventory_path = passage / "passage_backfill_inventory.csv"
    if not passage.is_dir():
        coverage["passage"] = {"status": "not_on_disk"}
        return
    inventory = pd.read_csv(inventory_path) if inventory_path.is_file() else pd.DataFrame()
    series_rows = []
    negative_total = 0
    series_with_negative = 0
    staged_files = sorted(passage.glob("fpc_*_staged.csv"))
    if not staged_files:
        findings.append(make_finding(
            source_family="passage",
            series_id="fpc_staged",
            status="missing",
            n_missing=1,
            warning="path=passage; staged_series_not_on_disk",
        ))
    for path in staged_files:
        frame = pd.read_csv(path)
        parts = path.name.split("_")
        # fpc_{site}_{species}_{year}_staged.csv
        site = parts[1] if len(parts) > 4 else "unknown"
        species = parts[2] if len(parts) > 4 else "unknown"
        year = int(parts[3]) if len(parts) > 4 and parts[3].isdigit() else ""
        series_id = f"fpc_{site}_{species}"
        findings.append(audit_duplicate_natural_keys(
            frame.assign(source="fpc", station=site, species=species),
            ["source", "station", "species", "date"],
            source_family="passage",
            series_id=series_id,
            year=year,
            path=_display_path(path, root),
        ))
        negative_rows = audit_passage_counts(
            frame,
            source_family="passage",
            series_id=series_id,
            year=int(year) if year != "" else 0,
            path=_display_path(path, root),
        )
        findings.extend(negative_rows)
        n_negative = sum(row["n_negative"] for row in negative_rows if row["status"] == "negative_source_value")
        negative_total += n_negative
        if n_negative:
            series_with_negative += 1
        dates = set(frame["date"].astype(str)) if "date" in frame else set()
        if year == "":
            continue
        calendar = _calendar_dates(int(year))
        if int(year) < 2026:
            missing_days = [day for day in calendar if day not in dates]
            trailing_not_imputed = 0
        else:
            last = max(dates) if dates else f"{year}-01-01"
            missing_days = [day for day in calendar if day <= last and day not in dates]
            trailing_not_imputed = sum(1 for day in calendar if day > last)
        if missing_days:
            findings.append(make_finding(
                source_family="passage",
                series_id=series_id,
                year=int(year),
                status="missing",
                n_rows=len(dates),
                n_missing=len(missing_days),
                warning=(
                    f"path={_display_path(path, root)}; internal_or_calendar_gaps_not_zero_fish; "
                    f"examples={','.join(missing_days[:8])}"
                ),
            ))
        if trailing_not_imputed:
            findings.append(make_finding(
                source_family="passage",
                series_id=series_id,
                year=int(year),
                status="missing",
                n_missing=trailing_not_imputed,
                warning=(
                    f"path={_display_path(path, root)}; partial_year_dates_after_last_observation_not_imputed; "
                    f"last_observation={max(dates) if dates else ''}; trailing_days={trailing_not_imputed}"
                ),
            ))
        not_reported = 0
        if "observation_status" in frame.columns:
            not_reported = int(frame["observation_status"].astype(str).eq("not_reported").sum())
            if not_reported:
                findings.append(make_finding(
                    source_family="passage",
                    series_id=series_id,
                    year=int(year),
                    status="missing",
                    n_missing=not_reported,
                    warning=f"path={_display_path(path, root)}; not_reported_counts_not_zero",
                ))
        series_rows.append({
            "series_id": series_id,
            "year": int(year),
            "rows": int(len(frame)),
            "n_negative": int(n_negative),
            "n_missing_inside_span_or_year": len(missing_days),
            "trailing_days_not_imputed": trailing_not_imputed,
            "not_reported": not_reported,
            "date_min": min(dates) if dates else "",
            "date_max": max(dates) if dates else "",
        })
    inventory_negative = int(inventory["negative_source_count_rows"].sum()) if "negative_source_count_rows" in inventory else None
    inventory_series = int((inventory["negative_source_count_rows"] > 0).sum()) if "negative_source_count_rows" in inventory else None
    if inventory_negative is not None and inventory_negative != negative_total:
        findings.append(make_finding(
            source_family="passage",
            series_id="passage_inventory",
            status="unverified",
            n_negative=negative_total,
            warning=(
                f"path={_display_path(inventory_path, root)}; "
                f"negative_count_disagreement; staged={negative_total}; inventory={inventory_negative}"
            ),
        ))
    coverage["passage"] = {
        "staged_series_files": len(staged_files),
        "negative_source_values": negative_total,
        "series_with_negative_source_values": series_with_negative,
        "inventory_negative_source_values": inventory_negative,
        "inventory_series_with_negatives": inventory_series,
        "inventory_agreement": inventory_negative == negative_total,
        "negatives_policy": "preserved as negative_source_value; adult_count left missing; not coerced to zero and the year is not dropped",
        "by_series_year": series_rows,
    }


def _scan_environment(root: Path, findings: list[dict], coverage: dict) -> None:
    environment = root / "environment"
    if not environment.is_dir():
        coverage["environment"] = {"status": "not_on_disk"}
        return
    valid_days = []
    usgs_years = []
    boundary = []
    for year in range(2014, 2027):
        audit_path = environment / f"environment_{year}_audit.json"
        usgs_path = environment / f"usgs_lower_columbia_daily_{year}_staged.csv"
        if not usgs_path.is_file():
            findings.append(make_finding(
                source_family="environment_usgs",
                series_id="usgs_lower_columbia",
                year=year,
                status="missing",
                n_missing=1,
                warning=(
                    f"path={_display_path(usgs_path, root)}; not_on_disk; "
                    "not_a_zero_discharge_temperature_or_turbidity"
                ),
            ))
            usgs_years.append({"year": year, "status": "not_on_disk"})
        else:
            usgs = pd.read_csv(usgs_path, dtype={"parameter_code": str, "station": str})
            usgs["parameter_code"] = (
                usgs["parameter_code"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.zfill(5)
            )
            findings.append(audit_duplicate_natural_keys(
                usgs.assign(source="usgs"),
                ["source", "station", "parameter_code", "date"],
                source_family="environment_usgs",
                series_id="usgs_lower_columbia",
                year=year,
                path=_display_path(usgs_path, root),
            ))
            present_codes = set(usgs["parameter_code"])
            year_record = {"year": year, "rows": int(len(usgs)), "parameters": {}}
            calendar_days = len(_calendar_dates(year))
            august = set(_august_dates(year))
            for code, label in USGS_PARAMETERS.items():
                block = usgs.loc[usgs["parameter_code"].eq(code)]
                values = pd.to_numeric(block["value"], errors="coerce") if len(block) else pd.Series(dtype=float)
                observed = int(values.notna().sum()) if len(block) else 0
                negative = int((values < 0).sum()) if len(block) else 0
                days = set(block.loc[values.notna(), "date"].astype(str)) if len(block) else set()
                august_days = len(days & august)
                if code not in present_codes:
                    status = "missing"
                    warning = (
                        f"path={_display_path(usgs_path, root)}; parameter={code}:{label}; "
                        "source_staged_table_has_no_observations_for_parameter; "
                        "file_is_on_disk; not_a_zero_reading"
                    )
                    n_missing = calendar_days
                else:
                    status = "present" if observed else "missing"
                    warning = (
                        f"path={_display_path(usgs_path, root)}; parameter={code}:{label}; "
                        f"valid_days={observed}; august_valid_days={august_days}"
                    )
                    n_missing = calendar_days - observed
                if negative:
                    findings.append(make_finding(
                        source_family="environment_usgs",
                        series_id=f"usgs_{label}",
                        year=year,
                        status="negative_source_value",
                        n_negative=negative,
                        warning=warning + "; negative_values_preserved",
                    ))
                findings.append(make_finding(
                    source_family="environment_usgs",
                    series_id=f"usgs_{label}",
                    year=year,
                    status=status,
                    n_rows=observed,
                    n_missing=n_missing,
                    n_negative=negative,
                    warning=warning,
                ))
                year_record["parameters"][label] = {
                    "code": code,
                    "valid_days": observed,
                    "august_valid_days": august_days,
                    "calendar_days": calendar_days,
                    "on_staged_table": code in present_codes,
                }
            usgs_years.append(year_record)
        for station in ("46029", "46243"):
            daily_path = environment / f"ndbc_{station}_historical_{year}_daily.csv"
            obs_path = environment / f"ndbc_{station}_historical_{year}_observations.csv"
            if not daily_path.is_file():
                findings.append(make_finding(
                    source_family="environment_ndbc",
                    series_id=f"ndbc_{station}",
                    year=year,
                    status="missing",
                    n_missing=1,
                    warning=(
                        f"path={_display_path(daily_path, root)}; not_on_disk; "
                        "not_a_zero_wave_wind_or_temperature"
                    ),
                ))
                continue
            daily = pd.read_csv(daily_path)
            findings.append(audit_duplicate_natural_keys(
                daily.assign(source="ndbc"),
                ["source", "station", "date_utc"],
                source_family="environment_ndbc",
                series_id=f"ndbc_{station}_daily",
                year=year,
                path=_display_path(daily_path, root),
            ))
            calendar_days = len(_calendar_dates(year))
            dates = set(daily["date_utc"].astype(str))
            missing_days = [day for day in _calendar_dates(year) if day not in dates]
            if missing_days:
                findings.append(make_finding(
                    source_family="environment_ndbc",
                    series_id=f"ndbc_{station}_daily",
                    year=year,
                    status="missing",
                    n_rows=len(daily),
                    n_missing=len(missing_days),
                    warning=(
                        f"path={_display_path(daily_path, root)}; utc_calendar_days_absent_not_zero; "
                        f"examples={','.join(missing_days[:6])}"
                    ),
                ))
            august = set(_august_dates(year))
            for daily_name in NDBC_DAILY_FIELDS:
                count_col = f"{daily_name}_valid_samples"
                mean_col = f"{daily_name}_daily_mean"
                if count_col not in daily.columns:
                    findings.append(make_finding(
                        source_family="environment_ndbc",
                        series_id=f"ndbc_{station}_{daily_name}",
                        year=year,
                        status="unverified",
                        warning=f"path={_display_path(daily_path, root)}; column_absent={count_col}",
                    ))
                    continue
                counts = pd.to_numeric(daily[count_col], errors="coerce")
                means = pd.to_numeric(daily[mean_col], errors="coerce") if mean_col in daily else pd.Series(pd.NA, index=daily.index)
                false_zero = counts.fillna(0).eq(0) & means.eq(0)
                sentinel_mean = counts.fillna(0).gt(0) & means.map(
                    lambda value: (not _blank_number(value)) and any(
                        float(value) == marker for marker in NDBC_SENTINELS[NDBC_FIELD_BY_DAILY[daily_name]]
                    )
                )
                valid = counts.fillna(0).gt(0)
                valid_dates = set(daily.loc[valid, "date_utc"].astype(str))
                record = {
                    "station": station,
                    "year": year,
                    "variable": daily_name,
                    "valid_days": int(valid.sum()),
                    "august_valid_days": len(valid_dates & august),
                    "calendar_days": calendar_days,
                    "false_zero_days": int(false_zero.sum()),
                    "sentinel_mean_days": int(sentinel_mean.sum()),
                }
                valid_days.append(record)
                status = "present" if record["valid_days"] else "missing"
                warning = (
                    f"path={_display_path(daily_path, root)}; variable={daily_name}; "
                    f"valid_days={record['valid_days']}; august_valid_days={record['august_valid_days']}; "
                    "valid_sample_count_gt_0_required; sentinel_means_are_not_observations"
                )
                if record["valid_days"] == 0:
                    warning += "; no_valid_samples_in_staged_year"
                findings.append(make_finding(
                    source_family="environment_ndbc",
                    series_id=f"ndbc_{station}_{daily_name}",
                    year=year,
                    status="unverified" if record["false_zero_days"] or record["sentinel_mean_days"] else status,
                    n_rows=record["valid_days"],
                    n_missing=calendar_days - record["valid_days"],
                    n_sentinel_as_zero=record["false_zero_days"] + record["sentinel_mean_days"],
                    warning=warning,
                ))
            if obs_path.is_file():
                observations = pd.read_csv(
                    obs_path,
                    usecols=lambda name: name in {"timestamp_utc", "date_utc", "station", *NDBC_SENTINELS},
                )
                findings.append(audit_duplicate_natural_keys(
                    observations.assign(source="ndbc"),
                    ["source", "station", "timestamp_utc"],
                    source_family="environment_ndbc",
                    series_id=f"ndbc_{station}_observations",
                    year=year,
                    path=_display_path(obs_path, root),
                ))
                for field, markers in NDBC_SENTINELS.items():
                    if field not in observations.columns:
                        continue
                    summary = summarize_ndbc_variable(observations[field], sentinels=markers)
                    if summary["n_sentinel"]:
                        findings.append(make_finding(
                            source_family="environment_ndbc",
                            series_id=f"ndbc_{station}_{field.lower()}_observations",
                            year=year,
                            status="unverified",
                            n_rows=summary["n_observed"],
                            n_missing=summary["n_sentinel"],
                            warning=(
                                f"path={_display_path(obs_path, root)}; field={field}; "
                                f"sentinel_values_retained_in_staged_observations={summary['n_sentinel']}; "
                                "not_counted_as_wave_or_temperature"
                            ),
                        ))
            if audit_path.is_file() and station == "46029":
                audit = _load_json(audit_path)
                source_audit = (audit.get("sources") or {}).get("ndbc_46029_historical", {})
                excluded = source_audit.get("excluded_boundary_observations") or []
                if excluded:
                    boundary.append({"year": year, "rows": excluded})
                    findings.append(make_finding(
                        source_family="environment_ndbc",
                        series_id="ndbc_46029_prior_year_boundary",
                        year=year,
                        status="rejected",
                        n_rows=len(excluded),
                        warning=(
                            f"path={_display_path(audit_path, root)}; "
                            "leading_prior_year_dec31_2350_utc_excluded_from_target_year; "
                            + "; ".join(item.get("timestamp_utc", "") for item in excluded)
                        ),
                    ))
    structural = []
    by_key: dict[tuple[str, str], list[dict]] = {}
    for record in valid_days:
        by_key.setdefault((record["station"], record["variable"]), []).append(record)
    for (station, variable), rows in sorted(by_key.items()):
        if rows and all(row["valid_days"] == 0 for row in rows):
            structural.append(f"{station}:{variable}")
            findings.append(make_finding(
                source_family="environment_ndbc",
                series_id=f"ndbc_{station}_{variable}",
                status="missing",
                n_rows=0,
                n_missing=sum(row["calendar_days"] for row in rows),
                warning=(
                    f"source_does_not_observe_this_variable_in_staged_years; station={station}; "
                    f"variable={variable}; staged_daily_files_exist; not_not_on_disk; not_a_zero"
                ),
            ))
    coverage["environment"] = {
        "usgs_by_year": usgs_years,
        "ndbc_valid_days": valid_days,
        "ndbc_variables_with_no_valid_samples_in_any_staged_year": structural,
        "ndbc_46029_excluded_prior_year_boundary": boundary,
        "years_expected": list(range(2014, 2027)),
        "note": (
            "USGS discharge is the parameter present on the staged table. "
            "Temperature 00010 and turbidity 63680 are absent from those tables, "
            "which is not the same as the USGS file being missing. "
            "NDBC 99/999/9999 sentinels are not valid-day observations. "
            "2026 environment files, when absent, are not on disk."
        ),
    }


def _scan_tides(root: Path, findings: list[dict], coverage: dict) -> None:
    tide_dir = root / "tides_historical"
    if not tide_dir.is_dir():
        coverage["tides_historical"] = {"status": "not_on_disk"}
        return
    per_year = []
    for year in range(2014, 2028):
        daily_path = tide_dir / f"astoria_predicted_hilo_{year}_daily.csv"
        manifest_path = tide_dir / f"astoria_predicted_hilo_{year}_manifest.json"
        if year >= 2027 and not daily_path.is_file():
            findings.append(make_finding(
                source_family="tides_prediction",
                series_id="astoria_predicted_hilo",
                year=year,
                status="missing",
                n_missing=1,
                warning=(
                    f"path={_display_path(daily_path, root)}; not_on_disk; "
                    "future_tide_predictions_not_outcomes; not_fabricated"
                ),
            ))
            per_year.append({"year": year, "status": "not_on_disk"})
            continue
        if not daily_path.is_file():
            findings.append(make_finding(
                source_family="tides_prediction",
                series_id="astoria_predicted_hilo",
                year=year,
                status="missing",
                n_missing=1,
                warning=f"path={_display_path(daily_path, root)}; not_on_disk; predictions_not_outcomes",
            ))
            per_year.append({"year": year, "status": "not_on_disk"})
            continue
        daily = pd.read_csv(daily_path)
        manifest = _load_json(manifest_path) if manifest_path.is_file() else {}
        findings.append(audit_duplicate_natural_keys(
            daily.assign(source="noaa_prediction", station="9439040", species="tide"),
            ["source", "station", "date"],
            source_family="tides_prediction",
            series_id="astoria_predicted_hilo",
            year=year,
            path=_display_path(daily_path, root),
        ))
        dates = set(daily["date"].astype(str))
        missing = [day for day in _calendar_dates(year) if day not in dates]
        high_blank = int(pd.to_numeric(daily["tide_high_ft"], errors="coerce").isna().sum()) if "tide_high_ft" in daily else len(daily)
        low_blank = int(pd.to_numeric(daily["tide_low_ft"], errors="coerce").isna().sum()) if "tide_low_ft" in daily else len(daily)
        if missing or high_blank or low_blank:
            findings.append(make_finding(
                source_family="tides_prediction",
                series_id="astoria_predicted_hilo",
                year=year,
                status="missing",
                n_rows=len(daily),
                n_missing=len(missing) + high_blank + low_blank,
                warning=(
                    f"path={_display_path(daily_path, root)}; prediction_days_absent_or_blank; "
                    f"missing_dates={','.join(missing[:6])}; high_blank={high_blank}; low_blank={low_blank}"
                ),
            ))
        verified = manifest.get("historical_publication_verified")
        findings.append(make_finding(
            source_family="tides_prediction",
            series_id="astoria_predicted_hilo",
            year=year,
            status="present",
            n_rows=len(daily),
            warning=(
                f"path={_display_path(daily_path, root)}; astronomical_prediction_not_historical_issuance_or_outcome; "
                f"data_kind={manifest.get('data_kind')}; historical_publication_verified={verified}; "
                f"approved_for_training={manifest.get('approved_for_training')}"
            ),
        ))
        per_year.append({
            "year": year,
            "daily_rows": int(len(daily)),
            "calendar_days": len(_calendar_dates(year)),
            "missing_dates": len(missing),
            "august_days": len(set(_august_dates(year)) & dates),
            "data_kind": manifest.get("data_kind"),
            "historical_publication_verified": verified,
            "approved_for_training": manifest.get("approved_for_training"),
        })
    coverage["tides_historical"] = {
        "kind": "astronomical_hilo_predictions_regenerated_later",
        "not_outcomes": True,
        "by_year": per_year,
    }


def _scan_historic_raw(root: Path, findings: list[dict], coverage: dict) -> None:
    folder = root / "historic_raw"
    inventory_path = folder / "historical_source_inventory.json"
    if not inventory_path.is_file():
        coverage["historic_raw"] = {"status": "not_on_disk"}
        findings.append(make_finding(
            source_family="historic_raw",
            series_id="historical_source_inventory",
            status="missing",
            n_missing=1,
            warning="path=historic_raw/historical_source_inventory.json; not_on_disk",
        ))
        return
    inventory = _load_json(inventory_path)
    on_disk = []
    absent = []
    for record in inventory.get("records", []):
        filename = record.get("filename")
        path = folder / filename if filename else None
        year = record.get("year", "")
        status = record.get("status", "")
        if path is None:
            continue
        if not path.is_file():
            absent.append({"year": year, "filename": filename, "inventory_status": status})
            findings.append(make_finding(
                source_family="historic_raw",
                series_id=str(record.get("key", filename)),
                year=year if isinstance(year, int) else "",
                status="missing",
                n_missing=1,
                warning=(
                    f"path={_display_path(path, root)}; not_on_disk; inventory_status={status}; "
                    "not_a_zero_observation"
                ),
            ))
            continue
        kind = record.get("kind", "")
        warning = f"path={_display_path(path, root)}; inventory_status={status}; bytes_on_disk"
        if kind == "ndbc_stdmet_gzip":
            warning += "; raw_archive_not_staged_as_daily_observations; not_parsed_by_this_audit"
        on_disk.append({
            "year": year,
            "filename": filename,
            "kind": kind,
            "inventory_status": status,
            "bytes": path.stat().st_size,
        })
        findings.append(make_finding(
            source_family="historic_raw",
            series_id=str(record.get("key", filename)),
            year=year if isinstance(year, int) else "",
            status="present",
            n_rows=1,
            warning=warning,
        ))
    coverage["historic_raw"] = {
        "inventory_records": len(inventory.get("records", [])),
        "files_on_disk": len(on_disk),
        "files_not_on_disk": len(absent),
        "absent": absent,
        "on_disk": on_disk,
        "approved_for_modeling": inventory.get("approved_for_modeling"),
    }


def _scan_checksums(root: Path, findings: list[dict], coverage: dict) -> None:
    checks: list[tuple[Path, str, str, str, int | str]] = []

    def add(path: Path, claimed: str | None, family: str, series: str, year: int | str = ""):
        if claimed:
            checks.append((path, str(claimed), family, series, year))

    historical_audit = root / "historical" / "historical_audit.json"
    if historical_audit.is_file():
        audit = _load_json(historical_audit)
        add(root / "source_refresh" / "wdfw_buoy10_index.html", audit.get("source_sha256"), "wdfw_retained", "wdfw_source_html")
        add(root / "source_refresh" / "manifest.json", audit.get("snapshot_manifest_sha256"), "wdfw_retained", "source_refresh_manifest")
    quality_manifest = root / "quality_audit" / "wdfw_august_quality_manifest.json"
    if quality_manifest.is_file():
        quality = _load_json(quality_manifest)
        add(root / "source_refresh" / "wdfw_buoy10_index.html", quality.get("source_html_sha256"), "wdfw_retained", "quality_source_html")
        add(root / "historical" / "historical_audit.json", quality.get("historical_audit_sha256"), "wdfw_retained", "historical_audit")
        add(root / "historical" / "wdfw_all_years_source_rows.csv", quality.get("source_strata_sha256"), "wdfw_retained", "wdfw_source_strata")
        add(root / "historical" / "wdfw_daily_retained_cpue_2014_2026.csv", quality.get("daily_staged_sha256"), "wdfw_retained", "wdfw_daily")
        add(root / "quality_audit" / "wdfw_august_date_reasons.csv", quality.get("date_reasons_sha256"), "wdfw_retained", "august_date_reasons")
        add(root / "quality_audit" / "wdfw_august_year_summary.csv", quality.get("year_summary_sha256"), "wdfw_retained", "august_year_summary")
    model_manifest_path = root / "model_views" / "source_model_views_manifest.json"
    if model_manifest_path.is_file():
        model = _load_json(model_manifest_path)
        add(root / "historical" / "historical_audit.json", model.get("wdfw_historical_audit_sha256"), "model_views", "historical_audit")
        add(root / "historical" / "wdfw_daily_retained_cpue_2014_2026.csv", model.get("wdfw_staged_daily_sha256"), "model_views", "wdfw_daily")
        add(root / "model_views" / "source_year_coverage_review.csv", model.get("source_year_coverage_sha256"), "model_views", "year_coverage")
        add(root / "model_views" / "matched_dates_cross_agency_audit.csv", model.get("matched_agency_audit_sha256"), "model_views", "matched_dates")
        add(root / "climate" / "enso_manifest.json", model.get("enso_manifest_sha256"), "climate_candidate", "enso_manifest")
        for key, filename in (
            ("wdfw", "model_view_wdfw.csv"),
            ("odfw_estimated", "model_view_odfw_estimated.csv"),
            ("odfw_sampled", "model_view_odfw_sampled.csv"),
        ):
            claim = (model.get("views") or {}).get(key, {}).get("staged_sha256")
            add(root / "model_views" / filename, claim, "model_views", key)
        for source in model.get("sources", []):
            year = int(source["year"])
            add(
                root / "odfw_reports" / f"odfw_buoy10_{year}_raw.pdf",
                source.get("raw_pdf_sha256"),
                "odfw_encounter",
                f"odfw_raw_pdf_{year}",
                year,
            )
    for year in range(2023, 2027):
        manifest_path = root / "odfw_reports" / f"odfw_buoy10_{year}_manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = _load_json(manifest_path)
        add(root / "odfw_reports" / f"odfw_buoy10_{year}_raw.pdf", manifest.get("raw_sha256"), "odfw_encounter", f"odfw_raw_{year}", year)
        add(root / "odfw_reports" / f"odfw_buoy10_{year}_staged.csv", manifest.get("staged_sha256"), "odfw_encounter", f"odfw_staged_{year}", year)
        historic_pdf = root / "historic_raw" / f"B10_{year}.pdf"
        if historic_pdf.is_file() and (root / "odfw_reports" / f"odfw_buoy10_{year}_raw.pdf").is_file():
            left = file_sha256(historic_pdf)
            right = file_sha256(root / "odfw_reports" / f"odfw_buoy10_{year}_raw.pdf")
            findings.append(make_finding(
                source_family="odfw_encounter",
                series_id=f"odfw_pdf_copy_{year}",
                year=year,
                status="present" if left == right else "checksum_mismatch",
                checksum_ok=left == right,
                n_rows=1,
                warning=(
                    f"path=historic_raw/B10_{year}.pdf; compared_with=odfw_reports/odfw_buoy10_{year}_raw.pdf; "
                    + ("copies_agree" if left == right else f"copy_sha256_disagreement historic={left}; odfw_reports={right}")
                ),
            ))
    passage = root / "passage"
    for manifest_path in sorted(passage.glob("fpc_*_manifest.json")) if passage.is_dir() else []:
        manifest = _load_json(manifest_path)
        stem = manifest_path.name.replace("_manifest.json", "")
        year = manifest.get("year", "")
        add(passage / f"{stem}_response.html", manifest.get("response_sha256"), "passage", f"{stem}_response", year)
        add(passage / f"{stem}_raw.csv", manifest.get("csv_sha256"), "passage", f"{stem}_raw", year)
        add(passage / f"{stem}_staged.csv", manifest.get("staged_sha256"), "passage", f"{stem}_staged", year)
        add(passage / f"{stem}_quality_flags.csv", manifest.get("quality_flags_sha256"), "passage", f"{stem}_flags", year)
    environment = root / "environment"
    for year in range(2014, 2027):
        audit_path = environment / f"environment_{year}_audit.json"
        if not audit_path.is_file():
            continue
        audit = _load_json(audit_path)
        sources = audit.get("sources") or {}
        usgs = sources.get("usgs_lower_columbia_daily") or {}
        add(environment / f"usgs_lower_columbia_daily_{year}_raw.json", usgs.get("sha256"), "environment_usgs", f"usgs_raw_{year}", year)
        add(environment / f"usgs_lower_columbia_daily_{year}_staged.csv", usgs.get("staged_sha256"), "environment_usgs", f"usgs_staged_{year}", year)
        for station in ("46029", "46243"):
            item = sources.get(f"ndbc_{station}_historical") or {}
            add(environment / f"ndbc_{station}_historical_{year}.txt.gz", item.get("sha256"), "environment_ndbc", f"ndbc_{station}_raw_{year}", year)
            add(environment / f"ndbc_{station}_historical_{year}_observations.csv", item.get("observations_sha256"), "environment_ndbc", f"ndbc_{station}_obs_{year}", year)
            add(environment / f"ndbc_{station}_historical_{year}_daily.csv", item.get("daily_sha256"), "environment_ndbc", f"ndbc_{station}_daily_{year}", year)
    tide_dir = root / "tides_historical"
    for year in range(2014, 2027):
        manifest_path = tide_dir / f"astoria_predicted_hilo_{year}_manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = _load_json(manifest_path)
        add(tide_dir / f"astoria_predicted_hilo_{year}_raw.csv", manifest.get("raw_sha256"), "tides_prediction", f"tide_raw_{year}", year)
        add(tide_dir / f"astoria_predicted_hilo_{year}_events.csv", manifest.get("events_sha256"), "tides_prediction", f"tide_events_{year}", year)
        add(tide_dir / f"astoria_predicted_hilo_{year}_daily.csv", manifest.get("daily_sha256"), "tides_prediction", f"tide_daily_{year}", year)
    inventory_path = root / "historic_raw" / "historical_source_inventory.json"
    if inventory_path.is_file():
        inventory = _load_json(inventory_path)
        for record in inventory.get("records", []):
            if record.get("sha256") and record.get("filename"):
                add(
                    root / "historic_raw" / record["filename"],
                    record["sha256"],
                    "historic_raw",
                    str(record.get("key", record["filename"])),
                    record.get("year", ""),
                )
    mismatches = []
    ok = 0
    missing_claimed = 0
    for path, claimed, family, series, year in checks:
        finding = audit_checksum(
            path, claimed,
            source_family=family,
            series_id=series,
            year=year if isinstance(year, int) else (int(year) if str(year).isdigit() else ""),
            artifacts_root=root,
        )
        if finding["status"] == "checksum_mismatch" or finding["checksum_ok"] is False:
            mismatches.append(finding["warning"])
            findings.append(finding)
        elif finding["status"] == "missing":
            missing_claimed += 1
            findings.append(finding)
        else:
            ok += 1
    if ok:
        findings.append(make_finding(
            source_family="checksums",
            series_id="manifest_sha256",
            status="present",
            n_rows=ok,
            checksum_ok=True,
            warning=f"sha256_ok; files_matched={ok}",
        ))
    coverage["checksums"] = {
        "files_checked": len(checks),
        "files_matched": ok,
        "files_missing": missing_claimed,
        "files_mismatched": len(mismatches),
        "mismatches": mismatches,
    }


def _note_excluded_outcomes(root: Path, findings: list[dict], coverage: dict) -> None:
    shadow = root / "shadow_models" / "chinook_ridge_2027_v1.json"
    if shadow.is_file():
        findings.append(make_finding(
            source_family="frozen_2027_experiment",
            series_id="august_2027_sunrise",
            year=2027,
            status="unverified",
            n_rows=0,
            warning=(
                f"path={_display_path(shadow, root)}; present_on_disk_but_not_a_catch_outcome; "
                "frozen_2027_experiment_not_audited_as_observations; not_used_for_fitting"
            ),
        ))
        coverage["august_2027"] = {
            "catch_files": "not_on_disk",
            "shadow_model_file_present": True,
            "used_as_outcome": False,
        }
    else:
        findings.append(make_finding(
            source_family="frozen_2027_experiment",
            series_id="august_2027_sunrise",
            year=2027,
            status="missing",
            n_missing=1,
            warning="path=shadow_models/chinook_ridge_2027_v1.json; not_on_disk; not_fabricated_as_catch",
        ))
        coverage["august_2027"] = {"catch_files": "not_on_disk", "shadow_model_file_present": False, "used_as_outcome": False}


def _json_ready(value):
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if hasattr(value, "item") and not isinstance(value, (bytes, str)):
        try:
            return _json_ready(value.item())
        except (ValueError, AttributeError):
            pass
    if isinstance(value, Path):
        return str(value)
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts-root",
        type=Path,
        default=Path(os.environ["CHROME_AI_ARTIFACTS"]) if os.environ.get("CHROME_AI_ARTIFACTS") else None,
        help="Staged archives directory. Defaults to CHROME_AI_ARTIFACTS.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("outputs/source_coverage_matrix"),
        help="Detailed CSV/JSON directory. Intended to stay gitignored.",
    )
    parser.add_argument(
        "--summary-json",
        type=Path,
        default=None,
        help="Optional compact summary path. Does not contain raw catch series.",
    )
    args = parser.parse_args(argv)
    if args.artifacts_root is None:
        parser.error("Pass --artifacts-root or set CHROME_AI_ARTIFACTS")
    root = Path(args.artifacts_root)
    if not root.is_dir():
        print(f"Artifacts root is not a directory: {root}", file=sys.stderr)
        return HARD_EXIT
    findings, coverage = scan_artifacts(root)
    summary = _json_ready(build_summary(findings, coverage, artifacts_root=root))
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    frame = findings_frame(findings)
    frame.to_csv(output_dir / "findings.csv", index=False)
    frame.to_json(output_dir / "findings.json", orient="records", indent=2)
    _write_json(output_dir / "summary.json", summary)
    if args.summary_json is not None:
        _write_json(Path(args.summary_json), summary)
    code = exit_code_for(findings)
    print(
        f"source coverage findings={len(findings)} "
        f"integrity_failures={summary['integrity_failure_count']} exit={code}"
    )
    print("status_counts", json.dumps(summary["status_counts"], sort_keys=True))
    print("checksums", json.dumps(summary["coverage"].get("checksums", {}), default=str)[:2000])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
