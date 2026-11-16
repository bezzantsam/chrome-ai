"""Acceptance checker for one environmental-input manifest.

The checker compares a manifest with an expectation built by the independent
oracle. Disposable copies of a manifest are mutated in tests to prove the
checker rejects a shifted window, an after-cutoff value, a unit substitution,
a missing day stored as zero, and a stale source hash.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from tests.independent_environment_input_acceptance.oracle import (
    HORIZON_DAYS,
    WINDOW_DAYS,
    cutoff_is_issue_day,
    instant_after_cutoff,
    issue_day,
    observation_bounds,
    seven_day_mean,
)

FORBIDDEN_SERIES_KEYS = ("cpue", "wdfw", "chinook", "prediction", "model_output", "ridge")
TEMPERATURE_DOMAINS = ["river", "estuary", "offshore"]
TURBIDITY_STATISTICS = ["00001", "00002", "00003", "00008"]


class AcceptanceDefect(AssertionError):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class SeriesClaim:
    domain: str
    station: str
    parameter_code: str
    statistic_id: str
    unit: str
    daily_values: tuple[float | None, ...]
    source_sha256: str
    archive_utc: datetime | None
    response_completed_utc: datetime | None
    quality_flag: str
    eligible_as_approved: bool
    parser_version: str
    clocks_allow_selection: bool
    unavailable_reason: str = ""


@dataclass(frozen=True)
class BundleClaim:
    target: date
    cutoff: datetime
    series: tuple[SeriesClaim, ...]
    expected_readiness: str


def _series(manifest: dict, claim: SeriesClaim) -> dict:
    matches = [
        item for item in manifest["series"]
        if item["domain"] == claim.domain
        and item["station"] == claim.station
        and item["parameter_code"] == claim.parameter_code
        and item["statistic_id"] == claim.statistic_id
    ]
    if len(matches) != 1:
        raise AcceptanceDefect(
            "series_identity",
            f"{claim.station} {claim.parameter_code}/{claim.statistic_id} matched {len(matches)}",
        )
    return matches[0]


def _close(actual, expected: float) -> bool:
    if isinstance(actual, bool) or not isinstance(actual, (int, float)):
        return False
    return abs(float(actual) - expected) <= 1e-9


def check_bundle(manifest: dict, claim: BundleClaim) -> None:
    if not cutoff_is_issue_day(claim.target, claim.cutoff):
        raise AcceptanceDefect("cutoff_not_issue_day", claim.cutoff.isoformat())
    start, end = observation_bounds(claim.target)
    if manifest.get("horizon_days") != HORIZON_DAYS or manifest.get("window_days") != WINDOW_DAYS:
        raise AcceptanceDefect("horizon", f"{manifest.get('horizon_days')} {manifest.get('window_days')}")
    if manifest.get("window_start") != start.isoformat() or manifest.get("window_end") != end.isoformat():
        raise AcceptanceDefect(
            "window_shift",
            f"{manifest.get('window_start')}..{manifest.get('window_end')} != {start.isoformat()}..{end.isoformat()}",
        )
    if manifest.get("issue_cutoff_date") != issue_day(claim.target).isoformat():
        raise AcceptanceDefect("issue_day", str(manifest.get("issue_cutoff_date")))
    if manifest.get("target_date") != claim.target.isoformat():
        raise AcceptanceDefect("target", str(manifest.get("target_date")))
    for flag in (
        "approved_for_modeling",
        "approved_for_public_forecast",
        "approved_for_training",
        "forecast_time_availability_verified",
        "local_hashes_are_remote_tamper_proof_storage",
        "catch_outcomes_attached",
        "model_inference_called",
        "public_forecast_issued",
        "stations_spliced",
        "success_declared",
        "values_filled",
    ):
        if manifest.get(flag) is not False:
            raise AcceptanceDefect("approval_flag", flag)
    if manifest.get("zero_fill") != "none" or manifest.get("imputation") != "none":
        raise AcceptanceDefect("zero_fill", f"{manifest.get('zero_fill')} {manifest.get('imputation')}")
    if manifest.get("temperature_domains_are_not_substitutes") != TEMPERATURE_DOMAINS:
        raise AcceptanceDefect("temperature_domains", str(manifest.get("temperature_domains_are_not_substitutes")))
    if manifest.get("turbidity_statistics_are_separate") != TURBIDITY_STATISTICS:
        raise AcceptanceDefect("turbidity_statistics", str(manifest.get("turbidity_statistics_are_separate")))
    if manifest.get("readiness") != claim.expected_readiness:
        raise AcceptanceDefect(
            "readiness_overclaim",
            f"{manifest.get('readiness')} != {claim.expected_readiness}",
        )

    usable = 0
    for series_claim in claim.series:
        row = _series(manifest, series_claim)
        for key in row:
            lowered = key.lower()
            if any(fragment in lowered for fragment in FORBIDDEN_SERIES_KEYS):
                raise AcceptanceDefect("catch_or_model_field", key)
        if row.get("units") != series_claim.unit:
            raise AcceptanceDefect("unit_substitution", f"{row.get('units')} != {series_claim.unit}")
        if row.get("approved_for_modeling") is not False or row.get("approved_for_training") is not False:
            raise AcceptanceDefect("approval_flag", series_claim.parameter_code)
        if row.get("forecast_time_availability_verified") is not False:
            raise AcceptanceDefect("approval_flag", "series_forecast_time")
        emitted_hash = row.get("source_sha256") or ""
        if emitted_hash != series_claim.source_sha256:
            raise AcceptanceDefect(
                "stale_source_hash",
                f"{emitted_hash} != {series_claim.source_sha256}",
            )
        late_archive = instant_after_cutoff(series_claim.archive_utc, claim.cutoff)
        late_response = instant_after_cutoff(series_claim.response_completed_utc, claim.cutoff)
        blocked = (
            not series_claim.clocks_allow_selection
            or late_archive
            or late_response
            or any(item is None for item in series_claim.daily_values)
        )
        expected = None if blocked else seven_day_mean(series_claim.daily_values)
        actual = row.get("value")
        if blocked:
            if actual == 0 or actual == 0.0:
                raise AcceptanceDefect("missing_converted_to_zero", series_claim.parameter_code)
            if actual is not None:
                if late_archive or late_response or not series_claim.clocks_allow_selection:
                    raise AcceptanceDefect("after_cutoff_admitted", f"{series_claim.parameter_code}={actual}")
                raise AcceptanceDefect("missing_became_a_number", f"{series_claim.parameter_code}={actual}")
            if row.get("usable_for_forecast_input") is not False:
                raise AcceptanceDefect("after_cutoff_admitted", series_claim.parameter_code)
        else:
            if not _close(actual, float(expected)):
                raise AcceptanceDefect("mean", f"{actual} != {expected}")
            if row.get("usable_for_forecast_input") is not True:
                raise AcceptanceDefect("mean", "usable flag is false for a complete window")
            if int(row.get("complete_day_count") or 0) != WINDOW_DAYS:
                raise AcceptanceDefect("completeness", str(row.get("complete_day_count")))
            if row.get("quality_flag") != series_claim.quality_flag:
                raise AcceptanceDefect("quality_flag", f"{row.get('quality_flag')} != {series_claim.quality_flag}")
            if bool(row.get("eligible_as_approved_observations")) is not series_claim.eligible_as_approved:
                raise AcceptanceDefect("approved_eligibility", series_claim.parameter_code)
            if row.get("parser_version") != series_claim.parser_version:
                raise AcceptanceDefect("parser_version", str(row.get("parser_version")))
            if row.get("unavailable_reason"):
                raise AcceptanceDefect("unavailable_reason", str(row.get("unavailable_reason")))
            usable += 1
        if series_claim.unavailable_reason and row.get("unavailable_reason") != series_claim.unavailable_reason:
            raise AcceptanceDefect(
                "unavailable_reason",
                f"{row.get('unavailable_reason')} != {series_claim.unavailable_reason}",
            )
        if row.get("value") not in (None,) and any(
            other.parameter_code == series_claim.parameter_code
            and other.statistic_id != series_claim.statistic_id
            and other.daily_values != series_claim.daily_values
            for other in claim.series
        ):
            for other in claim.series:
                if other.parameter_code != series_claim.parameter_code or other.statistic_id == series_claim.statistic_id:
                    continue
                other_row = _series(manifest, other)
                if other_row.get("value") is not None and _close(other_row.get("value"), float(row["value"])):
                    if seven_day_mean(other.daily_values) != seven_day_mean(series_claim.daily_values):
                        raise AcceptanceDefect("turbidity_statistics_combined", other.statistic_id)
    counts = manifest.get("counts") or {}
    if counts.get("usable") != usable or counts.get("series") != len(claim.series):
        raise AcceptanceDefect("counts", str(counts))
    if usable != len(claim.series) and claim.expected_readiness != "inputs_not_ready":
        raise AcceptanceDefect("readiness_overclaim", claim.expected_readiness)
