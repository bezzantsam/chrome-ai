"""Build one environmental-input bundle for a seven-day forecast target.

The command selects captures with the repaired vintage reader, then applies the
existing T-14 through T-8 window. It writes inputs and readiness evidence.
Every series in the request is required. A partial result stays inspectable
and is not a ready bundle. The command does not call a model, attach catch
outcomes, or issue a public forecast.

Offline replay is the default. An existing sealed run is returned without
reading newer captures. ``--capture`` is a separate manual command with capped
retries, a timeout, a response-size cap, and a pause between requests.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import time
from pathlib import Path

import pandas as pd

from .environment_archive import USGS_SITE
from .environment_source_binding import (
    BINDING_REASONS,
    COOPS_PARSER_VERSION,
    recognize_format,
    project_supported_body,
    with_derived_hash,
)
from .environment_feature_table import (
    HORIZON_DAYS,
    PUBLICATION_VINTAGE,
    WINDOW_DAYS,
    EnvironmentFeatureError,
    build_feature_table,
    feature_schema,
    issue_cutoff,
    meta_from_daily,
    ndbc_daily_from_tidy,
    ndbc_spec,
    observation_window,
    pacific_calendar_date,
    usgs_daily_from_rows,
    usgs_spec,
)
from .environment_recovery import (
    DEFAULT_MIN_INTERVAL_SECONDS,
    PARSER_VERSION,
    EnvironmentRecoveryError,
    FetchResult,
    SourceRequestError,
    parse_ndbc_payload,
    parse_usgs_daily_response,
    public_fetch,
    sha256_bytes,
    sha256_file,
    usgs_daily_url,
)
from .environment_vintage_snapshot import (
    DEFAULT_REQUESTS,
    FROZEN_RIDGE_SHA256,
    ISSUANCE_SHA256,
    PRESERVED_FEATURE_TABLE_SHA256,
    InputRequest,
    SnapshotError,
    _UtcClock,
    _binding_digest,
    _quality_from_usgs,
    _verified_body,
    canonical,
    dumps,
    index_sources,
    parse_cutoff,
    publish_tree,
    seal_version,
    select_inputs,
)
from .estuary_temperature import (
    FEATURE_ID,
    SENSOR_ID,
    STATISTIC_ID,
    EstuaryTemperatureError,
    api_no_data_message,
    daily_from_samples,
    pacific_window_data_url,
    samples_from_payload,
)
from .ndbc_history import SENSOR_NAMES, NdbcFormatError

BUNDLE_SCHEMA = "environment-input-bundle/1"
SEAL_SCHEMA = "environment-input-bundle-seal/1"
SYNTHETIC_ACCEPTANCE_SCHEMA = "environment-input-synthetic-acceptance/1"
REAL_DEMONSTRATION_SCHEMA = "environment-input-real-demonstration/1"
CAPTURE_MAX_ATTEMPTS = 3
CAPTURE_TIMEOUT_SECONDS = 45.0
CAPTURE_MAX_BYTES = 2_000_000

# Accepted estuary revision. The daily table is not a vintage seal, so it is
# recorded here and is not a selected forecast input.
ESTUARY_REPAIR_COMMIT = "c82358ac6bc36de5f2c9f7d685f45121eca71fd2"
ESTUARY_ACCEPTANCE_COMMIT = "fa6745dfb1cb5efc9374ca97144be460cf5f0d5f"
ESTUARY_PIN_REASON = "corrected_daily_table_has_no_capture_seal"
ESTUARY_ARTIFACT_SHA256 = {
    "before_after.json": "e8d64069f93dbbd047583c8fdbdf18aa3a573c9374bfb6f3b28a85e6f8e31335",
    "estuary_temperature_daily.csv": "ab6a96a50308108aeaef3ae20078d19f39e619ca9651783a197c6cc50240810d",
    "estuary_temperature_eligibility.json": "0214d40c0ec01be9465ecaa79fe80cecea65fd44bde11a37ab4c0fd7bb764b1a",
    "estuary_temperature_feature_table.csv": "2b4d2e676a9d23d622557e75535de6536e43ad98efc8440f69080e58af77e285",
    "estuary_temperature_schema.json": "1ef5dbce3d6f4a54c9aa9347019ec41b3a14dbe61d9a65d2dd86f29d669534a1",
    "estuary_temperature_source_selection.json": "79c5bc3c7652fe8763c695285935ffd41f1f9c0acaf5dcec890a8efde2a8816e",
}

_SELECTOR_CLASS = {
    "missing_capture": "missing_data",
    "local_archive_availability_unproven": "unproven_availability",
    "missing_response_timestamp": "unproven_availability",
    "response_completed_after_cutoff": "unavailable_at_cutoff",
    "local_archive_available_after_cutoff": "unavailable_at_cutoff",
    "agency_publication_after_cutoff": "unavailable_at_cutoff",
    "agency_revision_after_cutoff": "unavailable_at_cutoff",
    "stale_observation": "stale_observation",
    "hash_mismatch": "integrity_failure",
    "source_hash_not_reverified": "integrity_failure",
    "contradictory_timestamps": "integrity_failure",
    "ambiguous_timestamp": "integrity_failure",
    "ambiguous_agency_timestamp": "integrity_failure",
    "incomplete_capture": "integrity_failure",
    "capture_identity_conflict": "integrity_failure",
    "conflicted_duplicate": "integrity_failure",
    "older_version_selected_newer_ineligible": "integrity_failure",
    "missing_observation_time": "integrity_failure",
    "unit_mismatch": "unsupported_series",
    "unit_not_sealed": "unsupported_series",
    "timezone_mismatch": "unsupported_series",
    "timezone_not_sealed": "unsupported_series",
    "parameter_name_mismatch": "unsupported_series",
    "parameter_name_not_sealed": "unsupported_series",
    "sensor_mismatch": "unsupported_series",
    "sensor_not_sealed": "unsupported_series",
    "statistic_not_sealed_separately": "unsupported_series",
    "mixed_sensor_generation": "unsupported_series",
    "opaque_body_is_not_a_verified_source": "unsupported_series",
    "api_reported_no_data": "missing_data",
    "source_body_has_no_observations": "missing_data",
}
for _binding_code in BINDING_REASONS:
    _SELECTOR_CLASS.setdefault(_binding_code, "integrity_failure")
_SELECTOR_CLASS["api_reported_no_data"] = "missing_data"
_SELECTOR_CLASS["source_body_has_no_observations"] = "missing_data"
_WINDOW_CLASS = {
    "sentinel_not_a_measurement": "rejected_qc",
    "incomplete_day": "incomplete_window",
    "internal_gap": "incomplete_window",
    "beyond_capture": "incomplete_window",
    "mixed_sensor_generation": "incomplete_window",
    "absent_series": "missing_data",
    "unavailable_file": "unproven_availability",
}


class InputBundleError(ValueError):
    """The input run cannot be sealed without hiding a gap or a clock."""


_KNOWN_REQUEST_FAMILIES = frozenset({"coops", "ndbc", "usgs"})


def _request_identity_key(request: InputRequest) -> tuple:
    return tuple(sorted(request.identity().items()))


def _series_declaration_key(request: InputRequest) -> tuple:
    return (request.family, request.station, request.parameter_code, request.statistic_id)


def _require_request_contract(
    requests: tuple[InputRequest, ...] | list[InputRequest],
) -> tuple[InputRequest, ...]:
    """Require a nonempty request in which every series is required.

    This contract has no optional-series setting. An empty request, a repeated
    identity, two declarations of one series that disagree, or a family other
    than usgs, ndbc, or coops is refused before a bundle is published.
    """
    if not isinstance(requests, (tuple, list)):
        raise InputBundleError("unknown_request_requirement")
    if len(requests) == 0:
        raise InputBundleError("empty_request")
    seen_identities: set[tuple] = set()
    seen_series: set[tuple] = set()
    for request in requests:
        if not isinstance(request, InputRequest) or request.family not in _KNOWN_REQUEST_FAMILIES:
            raise InputBundleError("unknown_request_requirement")
        identity = _request_identity_key(request)
        if identity in seen_identities:
            raise InputBundleError("duplicate_request_identity")
        series_key = _series_declaration_key(request)
        if series_key in seen_series:
            raise InputBundleError("conflicting_request_declaration")
        seen_identities.add(identity)
        seen_series.add(series_key)
    return tuple(requests)


def _bundle_readiness(counts: dict) -> str:
    """Ready only when every requested series satisfies the usability rules."""
    series_count = counts["series"]
    if series_count > 0 and counts["usable"] == series_count:
        return "research_inputs_ready_for_inspection"
    return "inputs_not_ready"


def estuary_dependency_pin() -> dict:
    return {
        "acceptance_commit": ESTUARY_ACCEPTANCE_COMMIT,
        "acceptance_pr": 38,
        "acceptance_report": "docs/qa/estuary-repair-acceptance.md",
        "artifact_prefix": (
            f"{ESTUARY_REPAIR_COMMIT}:research_results/estuary_temperature_quality_revision/2/"
        ),
        "artifact_sha256": dict(ESTUARY_ARTIFACT_SHA256),
        "copied_into_this_branch": False,
        "reason": ESTUARY_PIN_REASON,
        "repair_commit": ESTUARY_REPAIR_COMMIT,
        "repair_pr": 36,
        "usable_for_forecast_input": False,
    }


def parse_target(value: str) -> date:
    if "T" in value or " " in value or len(value) != 10:
        raise InputBundleError("target_must_be_a_calendar_date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise InputBundleError("target_must_be_a_calendar_date") from exc
    return parsed


def _require_window(target: date, cutoff: datetime) -> tuple[date, date, date]:
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise InputBundleError("cutoff_timestamp_missing_or_ambiguous")
    cutoff = cutoff.astimezone(timezone.utc)
    cutoff_day = issue_cutoff(target)
    start, end = observation_window(target)
    if pacific_calendar_date(cutoff) != cutoff_day:
        raise InputBundleError("cutoff_pacific_date_is_not_the_issue_cutoff")
    if cutoff_day != target - timedelta(days=HORIZON_DAYS):
        raise InputBundleError("window_contract_changed")
    if start != target - timedelta(days=HORIZON_DAYS + WINDOW_DAYS):
        raise InputBundleError("window_contract_changed")
    if end != target - timedelta(days=HORIZON_DAYS + 1):
        raise InputBundleError("window_contract_changed")
    if not start <= end < cutoff_day < target:
        raise InputBundleError("window_contract_changed")
    return cutoff, cutoff_day, start


def bundle_directory(
    output_root: Path,
    *,
    cutoff: datetime,
    target: date,
    requests: tuple[InputRequest, ...] | list[InputRequest],
    label: str,
    max_observation_age_days: int | None,
    synthetic: bool,
) -> Path:
    identity = {
        "cutoff": cutoff.astimezone(timezone.utc).isoformat(),
        "label": label,
        "max_observation_age_days": max_observation_age_days,
        "requests": [item.identity() for item in requests],
        "schema": BUNDLE_SCHEMA,
        "synthetic": bool(synthetic),
        "target_date": target.isoformat(),
    }
    return Path(output_root) / sha256_bytes(canonical(identity))


def _load_sealed_bundle(dest: Path) -> dict | None:
    manifest_path = dest / "manifest.json"
    seal_path = dest / "seal.json"
    if not manifest_path.is_file() or not seal_path.is_file():
        return None
    manifest_bytes = manifest_path.read_bytes()
    seal = json.loads(seal_path.read_text())
    if seal.get("schema") != SEAL_SCHEMA:
        raise InputBundleError("bundle_seal_schema_mismatch")
    if seal.get("manifest_sha256") != sha256_bytes(manifest_bytes):
        raise InputBundleError("bundle_seal_does_not_match_manifest")
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema") != BUNDLE_SCHEMA:
        raise InputBundleError("bundle_schema_mismatch")
    return manifest


def _bundle_files(manifest: dict) -> dict[str, bytes]:
    body = dumps(manifest)
    seal = dumps({
        "approved_for_modeling": False,
        "approved_for_training": False,
        "local_hashes_are_remote_tamper_proof_storage": False,
        "manifest_sha256": sha256_bytes(body),
        "model_inference_called": False,
        "public_forecast_issued": False,
        "schema": SEAL_SCHEMA,
    })
    return {"manifest.json": body, "seal.json": seal}


def _calendar_text(value) -> date | None:
    if not isinstance(value, str) or len(value) < 10 or value[4] != "-":
        return None
    if "T" in value[:10] or " " in value[:10]:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _number(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except TypeError:
        return None
    return float(value)


def _class_for_selector(reason: str) -> str:
    return _SELECTOR_CLASS.get(reason, "unclassified_unavailable")


def _candidate_brief(candidate: dict) -> dict:
    return {
        "local_archive_availability_recorded": bool(candidate.get("local_archive_availability_recorded")),
        "local_archive_available_utc": candidate.get("local_archive_available_utc"),
        "origin": candidate.get("origin"),
        "reasons": list(candidate.get("reasons") or []),
        "response_completed_utc": candidate.get("response_completed_utc") or "",
        "source_sha256": candidate.get("source_sha256") or "",
        "synthetic": bool(candidate.get("synthetic")),
    }


def _measurement_evidence(version: dict, start: date, end: date) -> list[dict]:
    quality = version.get("quality_state") if isinstance(version.get("quality_state"), dict) else {}
    rows = []
    for row in quality.get("rows") or []:
        if not isinstance(row, dict):
            continue
        day = _calendar_text(str(row.get("date") or ""))
        if day is None or day < start or day > end:
            continue
        rows.append({
            "approval_status": row.get("approval_status") or "",
            "date": day.isoformat(),
            "record_status": row.get("record_status") or "",
            "used_as_input": False,
            "value": row.get("value") if row.get("value") is not None else "",
        })
    return rows


def _feature_from_usgs(body: bytes, request: InputRequest, selected: dict, target: date) -> dict:
    if request.station != USGS_SITE:
        raise InputBundleError("unsupported_series")
    if (selected.get("parser_version") or "") != PARSER_VERSION:
        raise InputBundleError("parser_version_mismatch")
    start, end = observation_window(target)
    frame = parse_usgs_daily_response(
        body,
        site=request.station,
        year_min=start.year,
        year_max=end.year,
        expected=((request.parameter_code, request.statistic_id),),
        source_url=selected.get("source_url") or "",
        retrieved_utc=selected.get("response_completed_utc") or "",
    )
    # A retained response can cover many years. The parser validates each
    # row's identity and explicitly rejects dates outside the requested years;
    # those rows cannot contribute to this window or invalidate its QC.
    outside_year = frame["exclusion_reason"].eq("outside_requested_year")
    frame = frame.loc[~outside_year].copy()
    daily = usgs_daily_from_rows(frame)
    captured = _calendar_text(str(selected.get("observation_end") or "")) or end
    meta = meta_from_daily(
        daily,
        usgs_spec(request.parameter_code, request.statistic_id),
        captured_through=captured,
    )
    table = build_feature_table([meta], [target])
    return table.iloc[0].to_dict()


def _feature_from_ndbc(body: bytes, request: InputRequest, selected: dict, target: date) -> dict:
    if (selected.get("parser_version") or "") != PARSER_VERSION:
        raise InputBundleError("parser_version_mismatch")
    start, end = observation_window(target)
    years = sorted({start.year, end.year})
    if len(years) != 1:
        raise InputBundleError("ndbc_window_crosses_parser_year")
    frame, _audit = parse_ndbc_payload(body, station=request.station, year=years[0])
    if request.parameter_code not in frame.columns:
        raise InputBundleError("unsupported_series")
    tidy_rows = []
    for record in frame.to_dict(orient="records"):
        stamp = record.get("timestamp_utc")
        if isinstance(stamp, datetime):
            text = stamp.astimezone(timezone.utc).isoformat()
        else:
            text = str(stamp)
        tidy_rows.append({
            "last_modified": "",
            "retrieved_utc": selected.get("response_completed_utc") or "",
            "sensor": request.parameter_code,
            "source_class": "ndbc_stdmet",
            "source_sha256": selected.get("source_sha256") or "",
            "source_url": selected.get("source_url") or "",
            "station": request.station,
            "timestamp_utc": text,
            "value": record.get(request.parameter_code),
        })
    daily = ndbc_daily_from_tidy(pd.DataFrame(tidy_rows))
    captured = end
    if not daily.empty:
        captured = max(daily["observation_date"])
    meta = meta_from_daily(
        daily,
        ndbc_spec(request.station, request.parameter_code),
        captured_through=captured,
    )
    table = build_feature_table([meta], [target])
    return table.iloc[0].to_dict()


def _feature_from_coops(body: bytes, request: InputRequest, selected: dict, target: date) -> dict:
    """Seven-day mean of CO-OPS daily means. This does not call features_from_daily."""
    if (selected.get("parser_version") or "") != COOPS_PARSER_VERSION:
        raise InputBundleError("parser_version_mismatch")
    if request.sensor != SENSOR_ID:
        raise InputBundleError("sensor_not_supported_by_body")
    payload = json.loads(body)
    if api_no_data_message(payload):
        raise InputBundleError("api_reported_no_data")
    samples = samples_from_payload(
        payload,
        requested_units="metric",
        provenance={
            "retrieved_utc": selected.get("response_completed_utc") or "",
            "source_sha256": selected.get("source_sha256") or "",
            "source_url": selected.get("source_url") or "",
        },
    )
    daily = daily_from_samples(samples)
    start, end = observation_window(target)
    days = [start + timedelta(days=offset) for offset in range(WINDOW_DAYS)]
    indexed = {}
    if not daily.empty:
        for record in daily.to_dict(orient="records"):
            indexed[str(record["observation_date"])[:10]] = record
    reasons = []
    usable = []
    generations = set()
    for day in days:
        record = indexed.get(day.isoformat())
        if record is None:
            reasons.append("internal_gap")
            continue
        reason = str(record.get("reason_code") or "")
        reasons.append(reason)
        generation = str(record.get("sensor_generation") or "")
        if generation:
            generations.add(generation)
        if reason == "observed" and record.get("value") is not None and not pd.isna(record.get("value")):
            usable.append(float(record["value"]))
    counts = {}
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
    reason_counts = ";".join(f"{key}={counts[key]}" for key in sorted(counts))
    value = None
    quality = "not_applicable"
    detail = ""
    reason = next((item for item in reasons if item != "observed"), "internal_gap")
    if len(usable) == WINDOW_DAYS and set(reasons) == {"observed"}:
        if len(generations) > 1:
            reason = "mixed_sensor_generation"
            detail = "mixed_sensor_generation"
        else:
            value = float(sum(usable) / WINDOW_DAYS)
            reason = "observed"
            quality = "publication_unproven"
            detail = "qc_accepted_hourly_mean"
    return {
        "complete_day_count": len(usable) if reason != "mixed_sensor_generation" else 0,
        "day_reason_counts": reason_counts,
        "eligible_as_approved_observations": False,
        "feature_id": FEATURE_ID,
        "quality_flag": quality,
        "reason_code": reason,
        "reason_detail": detail,
        "sensor_generation": ",".join(sorted(generations)),
        "statistic_id": STATISTIC_ID,
        "value": value,
    }


def _is_feature_collection(body: bytes) -> bool:
    stripped = body.lstrip()
    if not stripped.startswith(b"{") and not stripped.startswith(b"["):
        return False
    try:
        payload = json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and payload.get("type") == "FeatureCollection"


def _unavailable_series(
    request: InputRequest,
    decision: dict,
    *,
    reason: str,
    unavailable_class: str,
    cutoff: datetime,
    target: date,
    evidence: list[dict],
    feature: dict | None = None,
) -> dict:
    start, end = observation_window(target)
    selected = decision.get("selected") if isinstance(decision.get("selected"), dict) else {}
    candidates = [_candidate_brief(item) for item in decision.get("candidates") or []]
    sealed = [item for item in candidates if str(item.get("origin") or "").startswith("sealed")]
    primary = [item for item in candidates if reason in (item.get("reasons") or [])]
    record = {
        "agency_publication_time_used": False,
        "agency_timestamp_outcome": decision.get("agency_timestamp_outcome") or "unproven",
        "approved_for_modeling": False,
        "approved_for_training": False,
        "archive_available_utc": selected.get("local_archive_available_utc"),
        "candidate_count": len(candidates),
        "candidate_reason_counts": dict(Counter(
            code for item in candidates for code in (item.get("reasons") or [])
        )),
        "complete_day_count": int(feature["complete_day_count"]) if feature else 0,
        "cutoff": cutoff.astimezone(timezone.utc).isoformat(),
        "day_reason_counts": feature.get("day_reason_counts") if feature else "",
        "domain": request.domain,
        "eligible_as_approved_observations": False,
        "family": request.family,
        "feature_id": feature.get("feature_id") if feature else "",
        "forecast_time_availability_verified": False,
        "issue_cutoff_date": issue_cutoff(target).isoformat(),
        "local_archive_availability_verified": False,
        "measurement_evidence_not_used_as_input": evidence,
        "parameter_code": request.parameter_code,
        "parameter_name": request.parameter_name,
        "parser_version": selected.get("parser_version") or "",
        "primary_candidates": primary[:5],
        "provisional": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "quality_flag": feature.get("quality_flag") if feature else "not_applicable",
        "reason_detail": feature.get("reason_detail") if feature else "",
        "response_completed_utc": selected.get("response_completed_utc") or "",
        "sealed_candidates": sealed,
        "selector_reason": decision.get("reason") or "",
        "selector_status": decision.get("status") or "",
        "sensor": request.sensor,
        "sensor_generation": feature.get("sensor_generation") if feature else "",
        "source_sha256": selected.get("source_sha256") or (sealed[0]["source_sha256"] if sealed else ""),
        "stale": decision.get("status") == "stale" or reason == "stale_observation",
        "station": request.station,
        "statistic_id": request.statistic_id,
        "statistic_name": request.statistic_name,
        "target_date": target.isoformat(),
        "timezone": request.timezone,
        "unavailable_class": unavailable_class,
        "unavailable_reason": reason,
        "units": request.unit_name,
        "usable_for_forecast_input": False,
        "value": None,
        "window_day_count": WINDOW_DAYS,
        "window_end": end.isoformat(),
        "window_start": start.isoformat(),
        "window_statistic_id": feature.get("statistic_id") if feature else "",
    }
    # The corrected daily table has no seal. A sealed CO-OPS capture keeps the
    # selector reason, including a response that completed after the cutoff.
    if request.family == "coops" and decision.get("status") != "selected" and not sealed:
        record["estuary_dependency"] = estuary_dependency_pin()
        record["selector_reason"] = decision.get("reason") or ""
        record["unavailable_class"] = "estuary_dependency"
        record["unavailable_reason"] = ESTUARY_PIN_REASON
        record["usable_for_forecast_input"] = False
        record["value"] = None
    return record


def _usable_series(request: InputRequest, decision: dict, feature: dict, cutoff: datetime, target: date) -> dict:
    value = _number(feature.get("value"))
    if value is None:
        raise InputBundleError("usable_feature_missing_value")
    start, end = observation_window(target)
    selected = decision["selected"]
    quality = str(feature.get("quality_flag") or "")
    record = _unavailable_series(
        request,
        decision,
        reason="selected",
        unavailable_class="",
        cutoff=cutoff,
        target=target,
        evidence=[],
        feature=feature,
    )
    record.update({
        "complete_day_count": int(feature["complete_day_count"]),
        "eligible_as_approved_observations": bool(feature["eligible_as_approved_observations"]),
        "local_archive_availability_verified": True,
        "measurement_evidence_not_used_as_input": [],
        "parser_version": selected.get("parser_version") or "",
        "provisional": quality == "provisional",
        "quality_flag": quality,
        "reason_detail": feature.get("reason_detail") or "",
        "response_completed_utc": selected.get("response_completed_utc") or "",
        "source_sha256": selected.get("source_sha256") or "",
        "stale": False,
        "unavailable_class": "",
        "unavailable_reason": "",
        "usable_for_forecast_input": True,
        "value": value,
        "window_end": end.isoformat(),
        "window_start": start.isoformat(),
    })
    if request.family in {"ndbc", "coops"}:
        record["historical_archive_time_observed"] = False
        record["local_body_hash_proves_historical_availability"] = False
        record["local_body_hash_proves_remote_authenticity"] = False
        record["observations_are_not_the_window_value"] = True
        record["value_kind"] = "complete_7d_mean_of_daily_means"
    return record


def _series_record(
    request: InputRequest,
    decision: dict,
    versions: list[dict],
    *,
    cutoff: datetime,
    target: date,
) -> dict:
    start, end = observation_window(target)
    evidence = []
    if not decision.get("usable_for_forecast_input"):
        for version in versions:
            origin = str(version.get("origin") or "")
            if not origin.startswith("sealed"):
                continue
            if version.get("station") != request.station:
                continue
            if version.get("parameter_code") != request.parameter_code:
                continue
            if version.get("statistic_id") != request.statistic_id:
                continue
            evidence.extend(_measurement_evidence(version, start, end))
    if decision.get("status") != "selected":
        reason = decision.get("reason") or "missing_capture"
        return _unavailable_series(
            request,
            decision,
            reason=reason,
            unavailable_class=_class_for_selector(reason),
            cutoff=cutoff,
            target=target,
            evidence=evidence,
        )
    path_text = decision.get("_body_path")
    if not path_text:
        return _unavailable_series(
            request, decision, reason="source_hash_not_reverified",
            unavailable_class="integrity_failure", cutoff=cutoff, target=target, evidence=evidence,
        )
    payload, digest, consistent = _verified_body(Path(path_text))
    selected = decision.get("selected") or {}
    recorded = selected.get("source_sha256") or ""
    if not consistent or payload is None or not recorded or digest != recorded:
        return _unavailable_series(
            request, decision, reason="hash_mismatch",
            unavailable_class="integrity_failure", cutoff=cutoff, target=target, evidence=evidence,
        )
    try:
        if request.family in {"ndbc", "coops"} and recognize_format(payload) is None:
            raise InputBundleError("opaque_body_is_not_a_verified_source")
        if request.family == "usgs":
            if not _is_feature_collection(payload):
                raise InputBundleError("selected_body_is_not_a_usgs_feature_collection")
            feature = _feature_from_usgs(payload, request, selected, target)
        elif request.family == "ndbc":
            feature = _feature_from_ndbc(payload, request, selected, target)
        elif request.family == "coops":
            feature = _feature_from_coops(payload, request, selected, target)
        else:
            raise InputBundleError("unsupported_series")
    except InputBundleError as exc:
        code = str(exc)
        unavailable_class = "unsupported_series" if code in {
            "unsupported_series",
            "selected_body_is_not_a_usgs_feature_collection",
            "ndbc_window_crosses_parser_year",
            "opaque_body_is_not_a_verified_source",
            "sensor_not_in_forecast_contract",
            "unit_not_supported_by_body",
        } else "missing_data" if code in {
            "api_reported_no_data",
            "source_body_has_no_observations",
        } else "integrity_failure"
        return _unavailable_series(
            request, decision, reason=code, unavailable_class=unavailable_class,
            cutoff=cutoff, target=target, evidence=evidence,
        )
    except (
        EnvironmentFeatureError,
        EnvironmentRecoveryError,
        EstuaryTemperatureError,
        NdbcFormatError,
        SnapshotError,
        json.JSONDecodeError,
    ) as exc:
        text = str(exc)
        unavailable_class = "rejected_qc" if ("rejected" in text or "sentinel" in text) else "integrity_failure"
        return _unavailable_series(
            request, decision, reason=text, unavailable_class=unavailable_class,
            cutoff=cutoff, target=target, evidence=evidence,
        )
    value = _number(feature.get("value"))
    reason = str(feature.get("reason_code") or "")
    if value is None or reason not in {"observed", "provisional_value"}:
        return _unavailable_series(
            request, decision, reason=reason or "incomplete_window",
            unavailable_class=_WINDOW_CLASS.get(reason, "incomplete_window"),
            cutoff=cutoff, target=target, evidence=evidence, feature=feature,
        )
    if request.family in {"ndbc", "coops"} and feature.get("quality_flag") != "publication_unproven":
        return _unavailable_series(
            request, decision, reason="ndbc_quality_was_relabeled" if request.family == "ndbc" else "coops_quality_was_relabeled",
            unavailable_class="integrity_failure", cutoff=cutoff, target=target, evidence=evidence,
        )
    return _usable_series(request, decision, feature, cutoff, target)


def _capture_urls(
    requests: tuple[InputRequest, ...] | list[InputRequest],
    start: date,
    end: date,
    *,
    now_utc: datetime,
) -> list[dict]:
    planned = []
    seen_ndbc: set[str] = set()
    for request in requests:
        if request.family == "usgs":
            planned.append({
                "request": request,
                "url": usgs_daily_url(
                    parameter_code=request.parameter_code,
                    statistic_id=request.statistic_id,
                    start=start.isoformat(),
                    end=end.isoformat(),
                    site=request.station,
                ),
            })
        elif request.family == "ndbc":
            if request.station in seen_ndbc:
                continue
            seen_ndbc.add(request.station)
            planned.append({
                "request": request,
                "url": f"https://www.ndbc.noaa.gov/data/realtime2/{request.station}.txt",
                "station_body": True,
            })
        elif request.family == "coops":
            try:
                url = pacific_window_data_url(start, end, now_utc=now_utc)
            except EstuaryTemperatureError as exc:
                planned.append({
                    "request": request,
                    "skipped": str(exc),
                    "url": "",
                })
            else:
                planned.append({"request": request, "url": url})
        else:
            planned.append({
                "request": request,
                "url": "",
                "skipped": "no_bounded_official_adapter",
            })
    return planned


def _seal_fetched_usgs(staging: Path, request: InputRequest, result: FetchResult, clock: _UtcClock, *, synthetic: bool) -> dict:
    payload = json.loads(result.body)
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection" or not isinstance(payload.get("features"), list):
        raise InputBundleError("usgs_malformed_feature_collection")
    years = []
    for feature in payload.get("features") or []:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if isinstance(properties, dict):
            day = str(properties.get("time") or "")[:4]
            if day.isdigit():
                years.append(int(day))
    if not years:
        raise InputBundleError("usgs_capture_has_no_dated_rows")
    frame = parse_usgs_daily_response(
        result.body,
        site=request.station,
        year_min=min(years),
        year_max=max(years),
        expected=((request.parameter_code, request.statistic_id),),
        source_url=result.url,
        retrieved_utc=result.retrieved_utc,
    )
    parsed = _quality_from_usgs(result.body, frame)
    measured = parsed["measured_dates"]
    if not measured:
        raise InputBundleError("usgs_capture_has_no_measurements")
    return seal_version(
        staging,
        body=result.body,
        family=request.family,
        domain=request.domain,
        station=request.station,
        parameter_code=request.parameter_code,
        parameter_name=request.parameter_name,
        statistic_id=request.statistic_id,
        statistic_name=request.statistic_name,
        unit_name=request.unit_name,
        timezone_name=request.timezone,
        sensors=parsed["sensors"],
        quality_state=parsed["quality_state"],
        response_completed_utc=result.retrieved_utc,
        source_url=result.url,
        observation_start=measured[0],
        observation_end=measured[-1],
        measured_dates=measured,
        observation_time_basis="usgs_daily_calendar_date",
        parser_version=PARSER_VERSION,
        clock=clock,
        synthetic=synthetic,
        header_date=result.header_date,
        header_last_modified=result.header_last_modified,
    )


def _claim_from_request(request: InputRequest, url: str) -> dict:
    return {
        "family": request.family,
        "parameter_code": request.parameter_code,
        "parameter_name": request.parameter_name,
        "sensors": [request.sensor] if request.sensor else [],
        "source_url": url,
        "station": request.station,
        "statistic_id": request.statistic_id,
        "statistic_name": request.statistic_name,
        "timezone": request.timezone,
        "unit_name": request.unit_name,
    }


def _seal_projected_body(
    staging: Path,
    request: InputRequest,
    result: FetchResult,
    clock: _UtcClock,
    *,
    synthetic: bool,
) -> dict:
    projected, failure = project_supported_body(result.body, _claim_from_request(request, result.url))
    if failure:
        raise InputBundleError(failure)
    if projected is None:
        raise InputBundleError("opaque_body_is_not_a_verified_source")
    if projected["station"] != request.station:
        raise InputBundleError("station_request_disagrees_with_url")
    if projected["parameter_code"] != request.parameter_code:
        raise InputBundleError("sensor_not_in_forecast_contract")
    if projected["parameter_name"] != request.parameter_name:
        raise InputBundleError("parameter_name_not_in_source_contract")
    if projected["unit_name"] != request.unit_name:
        raise InputBundleError("unit_not_supported_by_body")
    if projected["timezone"] != request.timezone:
        raise InputBundleError("parameter_name_not_in_source_contract")
    if request.sensor and projected["sensors"] != [request.sensor]:
        raise InputBundleError("sensor_not_supported_by_body")
    projected = with_derived_hash(projected, _binding_digest)
    return seal_version(
        staging,
        body=result.body,
        family=request.family,
        domain=request.domain,
        station=request.station,
        parameter_code=request.parameter_code,
        parameter_name=request.parameter_name,
        statistic_id=request.statistic_id,
        statistic_name=request.statistic_name,
        unit_name=projected["unit_name"],
        timezone_name=projected["timezone"],
        sensors=list(projected["sensors"]),
        quality_state=projected["quality_state"],
        response_completed_utc=result.retrieved_utc,
        source_url=result.url,
        observation_start=projected["observation_start"],
        observation_end=projected["observation_end"],
        measured_dates=list(projected["measured_dates"]),
        observation_time_basis=projected["observation_time_basis"],
        parser_version=projected["parser_version"],
        clock=clock,
        synthetic=synthetic,
        header_date=result.header_date,
        header_last_modified=result.header_last_modified,
        source_binding=projected["source_binding"],
    )


def _seal_fetched_ndbc(
    staging: Path,
    requests: list[InputRequest],
    result: FetchResult,
    clock: _UtcClock,
    *,
    synthetic: bool,
    year: int,
) -> list[dict]:
    del year
    return [
        _seal_projected_body(staging, request, result, clock, synthetic=synthetic)
        for request in requests
    ]


def _seal_fetched_coops(
    staging: Path,
    request: InputRequest,
    result: FetchResult,
    clock: _UtcClock,
    *,
    synthetic: bool,
) -> dict:
    return _seal_projected_body(staging, request, result, clock, synthetic=synthetic)


def bounded_capture(
    staging: Path,
    requests: tuple[InputRequest, ...] | list[InputRequest],
    *,
    window_start: date,
    window_end: date,
    clock: _UtcClock | None = None,
    read_once=None,
    pause=None,
    attempts: int = CAPTURE_MAX_ATTEMPTS,
    timeout: float = CAPTURE_TIMEOUT_SECONDS,
    max_bytes: int = CAPTURE_MAX_BYTES,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
) -> dict:
    """Fetch configured official series once. Clocks are the retrieval clock.

    A fixed clock or an injected reader marks the seal synthetic. The archive
    clock is that same clock. An archive time before response completion is
    refused by the sealer and is not rewritten.
    """
    if attempts < 1 or attempts > CAPTURE_MAX_ATTEMPTS:
        raise InputBundleError("retries_must_stay_within_the_cap")
    if timeout <= 0 or timeout > CAPTURE_TIMEOUT_SECONDS:
        raise InputBundleError("timeout_must_stay_within_the_cap")
    if max_bytes < 1 or max_bytes > CAPTURE_MAX_BYTES:
        raise InputBundleError("response_size_must_stay_within_the_cap")
    if min_interval < 0:
        raise InputBundleError("rate_limit_must_not_be_negative")
    synthetic = clock is not None or read_once is not None
    clock = clock or _UtcClock()
    pause = pause or time.sleep
    outcomes = []
    last_network = 0.0
    fetched: dict[str, FetchResult] = {}
    ndbc_requests: dict[str, list[InputRequest]] = {}
    for request in requests:
        if request.family == "ndbc":
            ndbc_requests.setdefault(request.station, []).append(request)
    for item in _capture_urls(requests, window_start, window_end, now_utc=clock.instant()):
        request = item["request"]
        if item.get("skipped"):
            outcomes.append({
                "family": request.family,
                "parameter_code": request.parameter_code,
                "reason": item["skipped"],
                "sealed": False,
                "station": request.station,
                "statistic_id": request.statistic_id,
            })
            continue
        url = item["url"]
        try:
            if url not in fetched:
                if last_network and min_interval > 0:
                    remaining = min_interval - (time.monotonic() - last_network)
                    if remaining > 0:
                        pause(remaining)
                fetched[url] = public_fetch(
                    url,
                    read_once=read_once,
                    pause=pause,
                    clock=clock,
                    attempts=attempts,
                    timeout=timeout,
                    max_bytes=max_bytes,
                )
                last_network = time.monotonic()
            result = fetched[url]
            if result.http_status != 200 or result.error or not result.body:
                outcomes.append({
                    "family": request.family,
                    "http_status": result.http_status,
                    "parameter_code": request.parameter_code,
                    "reason": result.error or f"http_{result.http_status}",
                    "sealed": False,
                    "station": request.station,
                    "statistic_id": request.statistic_id,
                    "url": url,
                })
                continue
            if request.family == "usgs":
                sealed = _seal_fetched_usgs(staging, request, result, clock, synthetic=synthetic)
                outcomes.append({
                    "archive_utc": sealed.get("local_archive_available_utc"),
                    "capture_id": sealed.get("capture_id"),
                    "family": request.family,
                    "parameter_code": request.parameter_code,
                    "reason": "sealed",
                    "response_completed_utc": sealed.get("response_completed_utc"),
                    "sealed": True,
                    "station": request.station,
                    "statistic_id": request.statistic_id,
                    "synthetic": sealed.get("synthetic"),
                })
            elif request.family == "ndbc" and item.get("station_body"):
                sealed_rows = _seal_fetched_ndbc(
                    staging,
                    ndbc_requests[request.station],
                    result,
                    clock,
                    synthetic=synthetic,
                    year=window_start.year,
                )
                for sealed in sealed_rows:
                    outcomes.append({
                        "archive_utc": sealed.get("local_archive_available_utc"),
                        "capture_id": sealed.get("capture_id"),
                        "family": "ndbc",
                        "parameter_code": sealed.get("parameter_code"),
                        "reason": "sealed",
                        "response_completed_utc": sealed.get("response_completed_utc"),
                        "sealed": True,
                        "station": sealed.get("station"),
                        "statistic_id": sealed.get("statistic_id"),
                        "synthetic": sealed.get("synthetic"),
                    })
            elif request.family == "coops":
                sealed = _seal_fetched_coops(staging, request, result, clock, synthetic=synthetic)
                outcomes.append({
                    "archive_utc": sealed.get("local_archive_available_utc"),
                    "capture_id": sealed.get("capture_id"),
                    "family": request.family,
                    "parameter_code": request.parameter_code,
                    "reason": "sealed",
                    "response_completed_utc": sealed.get("response_completed_utc"),
                    "sealed": True,
                    "station": request.station,
                    "statistic_id": request.statistic_id,
                    "synthetic": sealed.get("synthetic"),
                })
        except (
            InputBundleError,
            EnvironmentRecoveryError,
            EstuaryTemperatureError,
            SnapshotError,
            SourceRequestError,
            NdbcFormatError,
            ValueError,
        ) as exc:
            outcomes.append({
                "family": request.family,
                "parameter_code": request.parameter_code,
                "reason": str(exc),
                "sealed": False,
                "station": request.station,
                "statistic_id": request.statistic_id,
                "url": url,
            })
    return {
        "attempts_cap": attempts,
        "max_bytes": max_bytes,
        "min_interval_seconds": min_interval,
        "network_used": read_once is None,
        "outcomes": outcomes,
        "timeout_seconds": timeout,
    }


def _counts(series: list[dict]) -> dict:
    usable = [item for item in series if item["usable_for_forecast_input"]]
    unavailable = [item for item in series if not item["usable_for_forecast_input"]]
    return {
        "by_class": dict(Counter(item["unavailable_class"] or "usable" for item in series)),
        "series": len(series),
        "unavailable": len(unavailable),
        "usable": len(usable),
    }


def run_input_bundle(
    *,
    cutoff: datetime,
    target: date,
    output_dir: Path,
    staging: Path,
    requests: tuple[InputRequest, ...] | list[InputRequest] = DEFAULT_REQUESTS,
    recovery_dir: Path | None = None,
    estuary_dir: Path | None = None,
    pinned_dir: Path | None = None,
    label: str = "environment-input",
    max_observation_age_days: int | None = None,
    synthetic: bool = False,
    capture: bool = False,
    clock: _UtcClock | None = None,
    read_once=None,
    pause=None,
    attempts: int = CAPTURE_MAX_ATTEMPTS,
    timeout: float = CAPTURE_TIMEOUT_SECONDS,
    max_bytes: int = CAPTURE_MAX_BYTES,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
) -> dict:
    """Select eligible captures and publish one run-owned input bundle.

    A sealed directory is replayed as-is. Newer files in ``staging`` are not
    read on that path, and the earlier manifest is not replaced. Readiness is
    ``research_inputs_ready_for_inspection`` only when the request is nonempty
    and every requested series is usable. Partial series stay in the manifest.
    """
    cutoff, cutoff_day, start = _require_window(target, cutoff)
    requests = _require_request_contract(requests)
    end = observation_window(target)[1]
    dest = bundle_directory(
        output_dir,
        cutoff=cutoff,
        target=target,
        requests=requests,
        label=label,
        max_observation_age_days=max_observation_age_days,
        synthetic=synthetic,
    )
    if dest.exists():
        existing = _load_sealed_bundle(dest)
        if existing is None:
            return {
                "action": "incomplete_existing_run",
                "consulted_staging": False,
                "consulted_network": False,
                "path": str(dest),
                "reason": "interrupted_run_not_promoted",
                "run_id": dest.name,
            }
        seal = json.loads((dest / "seal.json").read_text())
        return {
            "action": "unchanged",
            "consulted_network": False,
            "consulted_staging": False,
            "manifest": existing,
            "manifest_sha256": seal.get("manifest_sha256"),
            "path": str(dest),
            "reason": "replay_matched_sealed_bytes",
            "run_id": dest.name,
        }
    capture_report = {
        "attempted": False,
        "network_used": False,
        "outcomes": [],
    }
    if capture:
        capture_report = bounded_capture(
            staging,
            requests,
            window_start=start,
            window_end=end,
            clock=clock,
            read_once=read_once,
            pause=pause,
            attempts=attempts,
            timeout=timeout,
            max_bytes=max_bytes,
            min_interval=min_interval,
        )
        capture_report["attempted"] = True
    indexed = index_sources(
        staging=staging,
        recovery_dir=recovery_dir,
        estuary_dir=estuary_dir,
        pinned_dir=pinned_dir,
    )
    versions = indexed["versions"]
    decisions = select_inputs(
        versions,
        requests,
        cutoff,
        max_observation_age_days=max_observation_age_days,
    )
    series = [
        _series_record(request, decision, versions, cutoff=cutoff, target=target)
        for request, decision in zip(requests, decisions)
    ]
    counts = _counts(series)
    manifest = {
        "absence_marker_count": len(indexed["absence_markers"]),
        "absence_marker_note": "http_404_is_not_proof_the_observation_never_existed",
        "approved_for_modeling": False,
        "approved_for_public_forecast": False,
        "approved_for_training": False,
        "capture": {
            "attempted": bool(capture_report.get("attempted") or capture_report.get("outcomes")),
            "attempts_cap": capture_report.get("attempts_cap"),
            "max_bytes": capture_report.get("max_bytes"),
            "min_interval_seconds": capture_report.get("min_interval_seconds"),
            "network_used": bool(capture_report.get("network_used")),
            "outcomes": capture_report.get("outcomes") or [],
            "timeout_seconds": capture_report.get("timeout_seconds"),
        },
        "catch_outcomes_attached": False,
        "counts": counts,
        "cutoff": cutoff.isoformat(),
        "estuary_dependency": estuary_dependency_pin(),
        "forecast_time_availability_verified": False,
        "horizon_days": HORIZON_DAYS,
        "imputation": "none",
        "interrupted_capture_count": sum(
            1 for version in versions if version.get("origin") == "interrupted_partial"
        ),
        "issue_cutoff_date": cutoff_day.isoformat(),
        "label": label,
        "local_hashes_are_remote_tamper_proof_storage": False,
        "max_observation_age_days": max_observation_age_days,
        "model_inference_called": False,
        "publication_vintage": PUBLICATION_VINTAGE,
        "public_forecast_issued": False,
        "readiness": _bundle_readiness(counts),
        "requests": [item.identity() for item in requests],
        "schema": BUNDLE_SCHEMA,
        "series": series,
        "stations_spliced": False,
        "success_declared": False,
        "synthetic": bool(synthetic),
        "target_date": target.isoformat(),
        "temperature_domains_are_not_substitutes": ["river", "estuary", "offshore"],
        "turbidity_statistics_are_separate": ["00001", "00002", "00003", "00008"],
        "values_filled": False,
        "window_days": WINDOW_DAYS,
        "window_end": end.isoformat(),
        "window_rule": feature_schema()["window_rule"],
        "window_start": start.isoformat(),
        "zero_fill": "none",
    }
    published = publish_tree(dest, _bundle_files(manifest))
    published["consulted_network"] = bool(capture_report.get("network_used"))
    published["consulted_staging"] = True
    published["manifest"] = manifest
    published["run_id"] = dest.name
    return published


def usgs_feature_collection(rows: list[tuple[str, str, str]], *, parameter: str, statistic: str, unit: str, series: str) -> bytes:
    """Synthetic FeatureCollection. Production capture uses retrieved bytes."""
    features = []
    for day, value, approval in rows:
        features.append({
            "properties": {
                "approval_status": approval,
                "last_modified": "2026-11-08T00:00:00+00:00",
                "monitoring_location_id": USGS_SITE,
                "parameter_code": parameter,
                "qualifier": None,
                "statistic_id": statistic,
                "time": day,
                "time_series_id": series,
                "unit_of_measure": unit,
                "value": value,
            },
            "type": "Feature",
        })
    payload = {
        "features": features,
        "links": [],
        "numberReturned": len(features),
        "timeStamp": "2026-11-08T00:00:00Z",
        "type": "FeatureCollection",
    }
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def _week(values: list[str], approval: str = "Approved") -> list[tuple[str, str, str]]:
    days = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-07"]
    return [(day, value, approval) for day, value in zip(days, values)]


def _seal_usgs_rows(
    staging: Path,
    rows: list[tuple[str, str, str]],
    *,
    response_completed_utc: str,
    archive_utc: str,
    parameter: str = "00060",
    statistic: str = "00003",
    unit: str = "ft^3/s",
) -> dict:
    request = next(
        item for item in DEFAULT_REQUESTS
        if item.parameter_code == parameter and item.statistic_id == statistic and item.family == "usgs"
    )
    body = usgs_feature_collection(rows, parameter=parameter, statistic=statistic, unit=unit, series="series-1")
    result = FetchResult(
        url=usgs_daily_url(
            parameter_code=parameter,
            statistic_id=statistic,
            start=rows[0][0],
            end=rows[-1][0],
        ),
        http_status=200,
        body=body,
        retrieved_utc=response_completed_utc,
    )
    return _seal_fetched_usgs(
        staging,
        request,
        result,
        _UtcClock(now=lambda archive_utc=archive_utc: parse_cutoff(archive_utc)),
        synthetic=True,
    )


def _series_value(manifest: dict, parameter: str, statistic: str):
    found = next(
        item for item in manifest["series"]
        if item["parameter_code"] == parameter and item["statistic_id"] == statistic
    )
    return found


def synthetic_acceptance() -> dict:
    """Labeled synthetic cases, including positive controls with real means.

    Clocks are injected. This function does not read live captures and does
    not download.
    """
    import tempfile

    target = date(2026, 11, 15)
    cutoff = parse_cutoff("2026-11-08T16:00:00+00:00")
    discharge = ("00060", "00003")
    scenarios = {}
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)

        approved_dir = root / "approved"
        _seal_usgs_rows(
            approved_dir,
            _week(["10", "20", "30", "40", "50", "60", "70"]),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        approved = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "approved-runs", staging=approved_dir,
            requests=DEFAULT_REQUESTS[:1], label="approved-control", synthetic=True,
        )
        approved_row = _series_value(approved["manifest"], *discharge)
        replay = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "approved-runs", staging=approved_dir,
            requests=DEFAULT_REQUESTS[:1], label="approved-control", synthetic=True,
        )
        _seal_usgs_rows(
            approved_dir,
            _week(["20", "20", "20", "20", "20", "20", "20"]),
            response_completed_utc="2026-11-08T15:30:00+00:00",
            archive_utc="2026-11-08T15:45:00+00:00",
        )
        replay_after_newer = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "approved-runs", staging=approved_dir,
            requests=DEFAULT_REQUESTS[:1], label="approved-control", synthetic=True,
        )
        newer_label = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "approved-runs", staging=approved_dir,
            requests=DEFAULT_REQUESTS[:1], label="after-revision", synthetic=True,
        )
        scenarios["positive_approved_window"] = {
            "eligible_as_approved_observations": approved_row["eligible_as_approved_observations"],
            "quality_flag": approved_row["quality_flag"],
            "usable": approved_row["usable_for_forecast_input"],
            "value": approved_row["value"],
        }
        scenarios["replay_ignores_newer_capture"] = {
            "first_action": approved["action"],
            "newer_label_value": _series_value(newer_label["manifest"], *discharge)["value"],
            "replay_action": replay["action"],
            "replay_after_newer_action": replay_after_newer["action"],
            "replay_consulted_staging": replay_after_newer["consulted_staging"],
            "replay_value": _series_value(replay_after_newer["manifest"], *discharge)["value"],
            "same_manifest_sha256": approved["manifest_sha256"] == replay_after_newer["manifest_sha256"],
        }

        provisional_dir = root / "provisional"
        _seal_usgs_rows(
            provisional_dir,
            _week(["1", "2", "3", "4", "5", "6", "7"], "Provisional"),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        provisional = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "provisional-runs", staging=provisional_dir,
            requests=DEFAULT_REQUESTS[:1], label="provisional-control", synthetic=True,
        )
        provisional_row = _series_value(provisional["manifest"], *discharge)
        scenarios["positive_provisional_window"] = {
            "eligible_as_approved_observations": provisional_row["eligible_as_approved_observations"],
            "provisional": provisional_row["provisional"],
            "quality_flag": provisional_row["quality_flag"],
            "usable": provisional_row["usable_for_forecast_input"],
            "value": provisional_row["value"],
        }

        zero_dir = root / "zero"
        _seal_usgs_rows(
            zero_dir,
            _week(["0", "0", "0", "0", "0", "0", "0"]),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        zero = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "zero-runs", staging=zero_dir,
            requests=DEFAULT_REQUESTS[:1], label="measured-zero", synthetic=True,
        )
        scenarios["measured_zero"] = {
            "usable": _series_value(zero["manifest"], *discharge)["usable_for_forecast_input"],
            "value": _series_value(zero["manifest"], *discharge)["value"],
        }

        gap_rows = _week(["10", "20", "30", "40", "50", "60", "70"])
        gap_rows = [row for row in gap_rows if row[0] != "2026-11-04"]
        gap_dir = root / "gap"
        _seal_usgs_rows(
            gap_dir, gap_rows,
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        gap = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "gap-runs", staging=gap_dir,
            requests=DEFAULT_REQUESTS[:1], label="missing-day", synthetic=True,
        )
        gap_row = _series_value(gap["manifest"], *discharge)
        scenarios["missing_day"] = {
            "unavailable_class": gap_row["unavailable_class"],
            "unavailable_reason": gap_row["unavailable_reason"],
            "value": gap_row["value"],
        }

        sentinel_values = ["10", "20", "30", "-999999", "50", "60", "70"]
        sentinel_dir = root / "sentinel"
        _seal_usgs_rows(
            sentinel_dir, _week(sentinel_values),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        sentinel = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "sentinel-runs", staging=sentinel_dir,
            requests=DEFAULT_REQUESTS[:1], label="rejected-qc", synthetic=True,
        )
        sentinel_row = _series_value(sentinel["manifest"], *discharge)
        scenarios["rejected_qc"] = {
            "unavailable_class": sentinel_row["unavailable_class"],
            "unavailable_reason": sentinel_row["unavailable_reason"],
            "value": sentinel_row["value"],
        }

        revision_dir = root / "revision"
        _seal_usgs_rows(
            revision_dir, _week(["10"] * 7),
            response_completed_utc="2026-11-07T00:00:00+00:00",
            archive_utc="2026-11-07T01:00:00+00:00",
        )
        _seal_usgs_rows(
            revision_dir, _week(["20"] * 7),
            response_completed_utc="2026-11-08T12:00:00+00:00",
            archive_utc="2026-11-08T13:00:00+00:00",
        )
        revision = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "revision-runs", staging=revision_dir,
            requests=DEFAULT_REQUESTS[:1], label="revision", synthetic=True,
        )
        scenarios["revision_selects_newer_eligible"] = {
            "value": _series_value(revision["manifest"], *discharge)["value"],
        }

        tampered = root / "tampered"
        _seal_usgs_rows(
            tampered, _week(["10"] * 7),
            response_completed_utc="2026-11-07T00:00:00+00:00",
            archive_utc="2026-11-07T01:00:00+00:00",
        )
        _seal_usgs_rows(
            tampered, _week(["9"] * 7),
            response_completed_utc="2026-11-08T12:00:00+00:00",
            archive_utc="2026-11-08T13:00:00+00:00",
        )
        newer_body = next(
            path for path in (tampered / "captures").glob("*/body.bin")
            if b'"9"' in path.read_bytes() or b'"value": "9"' in path.read_bytes()
        )
        newer_body.write_bytes(b"tampered-body")
        closed = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "tampered-runs", staging=tampered,
            requests=DEFAULT_REQUESTS[:1], label="tampered-revision", synthetic=True,
        )
        closed_row = _series_value(closed["manifest"], *discharge)
        scenarios["revision_fail_closed"] = {
            "unavailable_class": closed_row["unavailable_class"],
            "unavailable_reason": closed_row["unavailable_reason"],
            "value": closed_row["value"],
        }

        stale_dir = root / "stale"
        _seal_usgs_rows(
            stale_dir, _week(["10", "20", "30", "40", "50", "60", "70"]),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        stale = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "stale-runs", staging=stale_dir,
            requests=DEFAULT_REQUESTS[:1], label="stale", synthetic=True, max_observation_age_days=0,
        )
        stale_row = _series_value(stale["manifest"], *discharge)
        scenarios["stale_observation"] = {
            "stale": stale_row["stale"],
            "unavailable_reason": stale_row["unavailable_reason"],
            "value": stale_row["value"],
        }

        corrupt_dir = root / "corrupt"
        _seal_usgs_rows(
            corrupt_dir, _week(["10", "20", "30", "40", "50", "60", "70"]),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
        )
        next((corrupt_dir / "captures").glob("*/body.bin")).write_bytes(b"corrupted")
        corrupt = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "corrupt-runs", staging=corrupt_dir,
            requests=DEFAULT_REQUESTS[:1], label="corrupt", synthetic=True,
        )
        corrupt_row = _series_value(corrupt["manifest"], *discharge)
        scenarios["corrupted_capture"] = {
            "unavailable_class": corrupt_row["unavailable_class"],
            "unavailable_reason": corrupt_row["unavailable_reason"],
            "value": corrupt_row["value"],
        }

        boundary_errors = {}
        for name, stamp in (
            ("still_cutoff_day", "2026-11-09T07:30:00+00:00"),
            ("next_pacific_day", "2026-11-09T08:30:00+00:00"),
        ):
            try:
                run_input_bundle(
                    cutoff=parse_cutoff(stamp), target=target, output_dir=root / name, staging=root / f"{name}-staging",
                    requests=DEFAULT_REQUESTS[:1], label=name, synthetic=True,
                )
                boundary_errors[name] = ""
            except InputBundleError as exc:
                boundary_errors[name] = str(exc)
        early = run_input_bundle(
            cutoff=parse_cutoff("2026-11-09T07:30:00+00:00"),
            target=target,
            output_dir=root / "boundary-runs",
            staging=approved_dir,
            requests=DEFAULT_REQUESTS[:1],
            label="timezone-boundary",
            synthetic=True,
        )
        scenarios["timezone_boundary"] = {
            "early_instant_pacific_date": "2026-11-08",
            "early_run_action": early["action"],
            "late_instant_error": boundary_errors["next_pacific_day"],
            "still_cutoff_error": boundary_errors["still_cutoff_day"],
        }

        interrupted_output = bundle_directory(
            root / "interrupted-runs",
            cutoff=cutoff,
            target=target,
            requests=DEFAULT_REQUESTS[:1],
            label="interrupted",
            max_observation_age_days=None,
            synthetic=True,
        )
        interrupted_output.mkdir(parents=True)
        (interrupted_output / "manifest.json").write_text("{")
        interrupted = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "interrupted-runs", staging=root / "interrupted-staging",
            requests=DEFAULT_REQUESTS[:1], label="interrupted", synthetic=True,
        )
        partial = root / "partial" / "captures" / ".partial-demo"
        partial.mkdir(parents=True)
        (partial / "body.bin").write_bytes(b"torn")
        partial_run = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "partial-runs", staging=root / "partial",
            requests=DEFAULT_REQUESTS[:1], label="partial-capture", synthetic=True,
        )
        scenarios["interrupted_run"] = {
            "interrupted_capture_count": partial_run["manifest"]["interrupted_capture_count"],
            "output_action": interrupted["action"],
            "output_reason": interrupted["reason"],
            "partial_was_not_selected": _series_value(partial_run["manifest"], *discharge)["selector_reason"] == "missing_capture",
            "seal_was_not_written": not (interrupted_output / "seal.json").is_file(),
        }

        opaque = root / "opaque"
        from .environment_vintage_snapshot import _synthetic_seal
        _synthetic_seal(opaque, body=b"discharge-only")
        opaque_run = run_input_bundle(
            cutoff=parse_cutoff("2026-12-01T16:00:00+00:00"),
            target=date(2026, 12, 8),
            output_dir=root / "opaque-runs",
            staging=opaque,
            requests=DEFAULT_REQUESTS[:1],
            label="opaque",
            synthetic=True,
        )
        opaque_row = _series_value(opaque_run["manifest"], *discharge)
        scenarios["opaque_body_is_not_a_window"] = {
            "unavailable_class": opaque_row["unavailable_class"],
            "unavailable_reason": opaque_row["unavailable_reason"],
            "value": opaque_row["value"],
        }

        separated = root / "separated"
        _seal_usgs_rows(
            separated, _week(["11", "12", "13", "14", "15", "16", "17"]),
            response_completed_utc="2026-11-08T14:00:00+00:00",
            archive_utc="2026-11-08T15:00:00+00:00",
            parameter="63680",
            statistic="00003",
            unit="FNU",
        )
        separated_run = run_input_bundle(
            cutoff=cutoff, target=target, output_dir=root / "separated-runs", staging=separated,
            requests=DEFAULT_REQUESTS, label="no-substitution", synthetic=True,
        )
        by_key = {
            (item["domain"], item["parameter_code"], item["statistic_id"]): item
            for item in separated_run["manifest"]["series"]
        }
        scenarios["no_substitution"] = {
            "estuary_reason": by_key[("estuary", "water_temperature", "hourly")]["unavailable_reason"],
            "estuary_usable": by_key[("estuary", "water_temperature", "hourly")]["usable_for_forecast_input"],
            "offshore_temperature_usable": by_key[("offshore", "WTMP", "hourly")]["usable_for_forecast_input"],
            "river_temperature_usable": by_key[("river", "00010", "00003")]["usable_for_forecast_input"],
            "turbidity_max_usable": by_key[("river", "63680", "00001")]["usable_for_forecast_input"],
            "turbidity_mean_value": by_key[("river", "63680", "00003")]["value"],
            "turbidity_median_usable": by_key[("river", "63680", "00008")]["usable_for_forecast_input"],
            "turbidity_min_usable": by_key[("river", "63680", "00002")]["usable_for_forecast_input"],
        }

    positive_values = [
        scenarios["positive_approved_window"]["value"],
        scenarios["positive_provisional_window"]["value"],
        scenarios["measured_zero"]["value"],
        scenarios["revision_selects_newer_eligible"]["value"],
    ]
    return {
        "model_inference_called": False,
        "positive_control_values": positive_values,
        "positive_controls_usable": all(item is not None for item in positive_values),
        "public_forecast_issued": False,
        "rejection_only_is_not_success": True,
        "scenarios": scenarios,
        "schema": SYNTHETIC_ACCEPTANCE_SCHEMA,
        "synthetic": True,
    }


def _protected_record(paths: list[Path]) -> dict:
    record = {}
    for path in paths:
        if path.name in record:
            raise InputBundleError(f"protected_name_collision: {path.name}")
        record[path.name] = sha256_file(path) if path.is_file() else None
    return record


def demonstrate_real(
    *,
    seal_dir: Path,
    staging: Path,
    output_dir: Path,
    recovery_dir: Path | None,
    estuary_dir: Path | None,
    pinned_dir: Path | None,
    preserved_table: Path,
    ridge: Path,
    issuance_paths: list[Path],
    extra_protected: list[Path] | None = None,
) -> dict:
    """Replay the sealed discharge week through the T-14 through T-8 window.

    The seal is copied into this task's staging. Its archive clock is left as
    recorded. Sidecar directories are read only.
    """
    import shutil

    target = date(2026, 11, 15)
    cutoff = parse_cutoff("2026-11-08T16:00:00+00:00")
    protected = [preserved_table, ridge, *issuance_paths, *(extra_protected or [])]
    before = _protected_record(protected)
    if before.get(preserved_table.name) != PRESERVED_FEATURE_TABLE_SHA256:
        raise InputBundleError("preserved_feature_table_hash_changed")
    if before.get(ridge.name) != FROZEN_RIDGE_SHA256:
        raise InputBundleError("frozen_ridge_hash_changed")
    for name, digest in ISSUANCE_SHA256.items():
        if before.get(name) != digest:
            raise InputBundleError(f"issuance_hash_changed: {name}")
    source_body = sha256_file(seal_dir / "body.bin")
    source_seal = sha256_file(seal_dir / "seal.json")
    dest = staging / "captures" / seal_dir.name
    if not dest.exists():
        partial = staging / "captures" / f".partial-copy-{seal_dir.name}"
        if partial.exists():
            shutil.rmtree(partial)
        partial.mkdir(parents=True)
        shutil.copyfile(seal_dir / "body.bin", partial / "body.bin")
        shutil.copyfile(seal_dir / "seal.json", partial / "seal.json")
        partial.rename(dest)
    if sha256_file(seal_dir / "body.bin") != source_body or sha256_file(seal_dir / "seal.json") != source_seal:
        raise InputBundleError("source_seal_changed_while_copying")
    published = run_input_bundle(
        cutoff=cutoff,
        target=target,
        output_dir=output_dir,
        staging=staging,
        requests=DEFAULT_REQUESTS,
        recovery_dir=recovery_dir,
        estuary_dir=estuary_dir,
        pinned_dir=pinned_dir,
        label="real-captured-input",
        synthetic=False,
        capture=False,
    )
    after = _protected_record(protected)
    if before != after:
        raise InputBundleError("protected_bytes_changed")
    if sha256_file(seal_dir / "body.bin") != source_body or sha256_file(seal_dir / "seal.json") != source_seal:
        raise InputBundleError("source_seal_changed")
    manifest = published["manifest"]
    discharge = _series_value(manifest, "00060", "00003")
    return {
        "approved_for_modeling": False,
        "approved_for_training": False,
        "bundle_action": published["action"],
        "bundle_manifest_sha256": published.get("manifest_sha256"),
        "bundle_run_id": published["run_id"],
        "catch_outcomes_attached": False,
        "counts": manifest["counts"],
        "cutoff": manifest["cutoff"],
        "estuary_dependency": manifest["estuary_dependency"],
        "issue_cutoff_date": manifest["issue_cutoff_date"],
        "model_inference_called": False,
        "protected_hashes_after": after,
        "protected_hashes_before": before,
        "protected_hashes_unchanged": True,
        "public_forecast_issued": False,
        "schema": REAL_DEMONSTRATION_SCHEMA,
        "series": manifest["series"],
        "source_seal_sha256": source_seal,
        "source_sha256": source_body,
        "success_declared": False,
        "synthetic": False,
        "target_date": manifest["target_date"],
        "usgs_discharge": {
            "measurement_evidence_not_used_as_input": discharge["measurement_evidence_not_used_as_input"],
            "sealed_candidates": discharge["sealed_candidates"],
            "selector_reason": discharge["selector_reason"],
            "unavailable_class": discharge["unavailable_class"],
            "unavailable_reason": discharge["unavailable_reason"],
            "usable_for_forecast_input": discharge["usable_for_forecast_input"],
            "value": discharge["value"],
        },
        "window_end": manifest["window_end"],
        "window_start": manifest["window_start"],
    }


def _parser(argv: list[str] | None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--cutoff", required=True)
    common.add_argument("--target", required=True)
    common.add_argument("--staging", type=Path, required=True)
    common.add_argument("--output", type=Path, required=True)
    common.add_argument("--recovery-dir", type=Path)
    common.add_argument("--estuary-dir", type=Path)
    common.add_argument("--pinned-dir", type=Path)
    common.add_argument("--label", default="environment-input")
    common.add_argument("--max-observation-age-days", type=int)
    replay = sub.add_parser("replay", parents=[common], help="Select sealed local captures and publish one bundle")
    del replay
    capture = sub.add_parser("capture", parents=[common], help="Bounded manual capture, then one bundle")
    capture.add_argument("--attempts", type=int, default=CAPTURE_MAX_ATTEMPTS)
    capture.add_argument("--timeout", type=float, default=CAPTURE_TIMEOUT_SECONDS)
    capture.add_argument("--max-bytes", type=int, default=CAPTURE_MAX_BYTES)
    capture.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_SECONDS)
    synthetic = sub.add_parser("synthetic-acceptance", help="Write the labeled synthetic acceptance report")
    synthetic.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def _print_result(result: dict) -> int:
    manifest = result.get("manifest") or {}
    counts = manifest.get("counts") or {}
    print(
        f"action={result.get('action')} run={result.get('run_id')} "
        f"usable={counts.get('usable', 0)} unavailable={counts.get('unavailable', 0)} "
        f"research_only=true public_forecast_issued=false success_declared=false"
    )
    return 0 if result.get("action") in {"created", "unchanged"} else 2


def main(argv: list[str] | None = None) -> int:
    args = _parser(argv)
    try:
        if args.command == "synthetic-acceptance":
            payload = dumps(synthetic_acceptance())
            args.output.parent.mkdir(parents=True, exist_ok=True)
            if args.output.exists() and args.output.read_bytes() != payload:
                raise InputBundleError("report_bytes_differ")
            if not args.output.exists():
                args.output.write_bytes(payload)
            print(f"report={args.output} sha256={sha256_bytes(payload)}")
            return 0
        result = run_input_bundle(
            cutoff=parse_cutoff(args.cutoff),
            target=parse_target(args.target),
            output_dir=args.output,
            staging=args.staging,
            recovery_dir=args.recovery_dir,
            estuary_dir=args.estuary_dir,
            pinned_dir=args.pinned_dir,
            label=args.label,
            max_observation_age_days=args.max_observation_age_days,
            synthetic=False,
            capture=args.command == "capture",
            attempts=getattr(args, "attempts", CAPTURE_MAX_ATTEMPTS),
            timeout=getattr(args, "timeout", CAPTURE_TIMEOUT_SECONDS),
            max_bytes=getattr(args, "max_bytes", CAPTURE_MAX_BYTES),
            min_interval=getattr(args, "min_interval", DEFAULT_MIN_INTERVAL_SECONDS),
        )
        return _print_result(result)
    except (InputBundleError, SnapshotError, EnvironmentRecoveryError) as exc:
        print(f"input_bundle_error={exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
