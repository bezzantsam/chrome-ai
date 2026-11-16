"""Expected vintage selection for the independent review.

This module does not import the production selector. Callers pass the capture
facts they wrote. A result from ``select_inputs`` is never used as the
expected value.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone


@dataclass(frozen=True)
class ExpectedSelection:
    status: str
    reason: str
    reasons: tuple[str, ...]
    value: str | None
    approval: str | None
    usable: bool
    synthetic: bool | None
    agency_timestamp_outcome: str | None


def parse_instant(value):
    """Classify a timestamp without assuming that a naive clock is UTC."""
    if value is None or value == "":
        return "missing", None
    if not isinstance(value, str):
        return "ambiguous", None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return "ambiguous", None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return "ambiguous", None
    return "parsed", parsed.astimezone(timezone.utc)


def _append(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def _matches(candidate: dict, request: dict) -> bool:
    if candidate.get("family") != request["family"] or candidate.get("station") != request["station"]:
        return False
    if candidate.get("domain") not in {request["domain"], ""}:
        return False
    return (
        candidate.get("parameter_code") == request["parameter_code"]
        and candidate.get("statistic_id") == request["statistic_id"]
    )


def _archive_instant(candidate: dict):
    if not candidate.get("archive_recorded"):
        return None
    kind, instant = parse_instant(candidate.get("local_archive_available_utc"))
    if kind != "parsed":
        return None
    return instant


def _binding_holds(candidate: dict) -> bool:
    """Metadata that can change the selected value must still match the body binding."""
    return (
        candidate.get("unit_name") == candidate.get("bound_unit")
        and list(candidate.get("sensors") or []) == list(candidate.get("bound_sensors") or [])
        and (candidate.get("timezone") or "") == (candidate.get("bound_timezone") or "")
        and (candidate.get("parameter_name") or "") == (candidate.get("bound_parameter_name") or "")
        and (candidate.get("observation_end") or "") == (candidate.get("bound_observation_end") or "")
        and candidate.get("current_value") == candidate.get("bound_value")
        and candidate.get("current_approval") == candidate.get("bound_approval")
    )


def _blocking(candidate: dict, request: dict, cutoff: datetime) -> tuple[list[str], str]:
    reasons: list[str] = []
    if candidate.get("incomplete"):
        _append(reasons, "incomplete_capture")
    body_ok = candidate.get("actual_body_sha256") == candidate.get("recorded_source_sha256")
    derived_ok = candidate.get("actual_derived_sha256") == candidate.get("recorded_derived_sha256")
    if not body_ok or not derived_ok or not _binding_holds(candidate):
        _append(reasons, "hash_mismatch")
    response_kind, response_dt = parse_instant(candidate.get("response_completed_utc"))
    if response_kind == "missing":
        _append(reasons, "missing_response_timestamp")
    elif response_kind == "ambiguous":
        _append(reasons, "ambiguous_timestamp")
    if candidate.get("archive_recorded"):
        archive_kind, archive_dt = parse_instant(candidate.get("local_archive_available_utc"))
    else:
        archive_kind, archive_dt = "missing", None
    if (
        response_kind == "parsed"
        and archive_kind == "parsed"
        and response_dt is not None
        and archive_dt is not None
        and archive_dt < response_dt
    ):
        _append(reasons, "contradictory_timestamps")
    if response_kind == "parsed" and response_dt is not None and response_dt > cutoff:
        _append(reasons, "response_completed_after_cutoff")
    if not candidate.get("archive_recorded") or archive_kind == "missing":
        _append(reasons, "local_archive_availability_unproven")
    elif archive_kind == "ambiguous":
        _append(reasons, "ambiguous_timestamp")
    elif archive_dt is not None and archive_dt > cutoff:
        _append(reasons, "local_archive_available_after_cutoff")
    agency_outcome = "absent"
    for label, raw in (
        ("publication", candidate.get("agency_publication_time")),
        ("revision", candidate.get("agency_revision_time")),
    ):
        if raw in (None, ""):
            continue
        kind, instant = parse_instant(raw)
        if kind != "parsed":
            agency_outcome = "ambiguous"
            _append(reasons, "ambiguous_agency_timestamp")
        elif instant is not None and instant > cutoff:
            agency_outcome = "after_cutoff"
            code = (
                "agency_publication_after_cutoff"
                if label == "publication"
                else "agency_revision_after_cutoff"
            )
            _append(reasons, code)
        elif agency_outcome == "absent":
            agency_outcome = "at_or_before_cutoff"
    unit = candidate.get("unit_name") or ""
    if not unit:
        _append(reasons, "unit_not_sealed")
    elif unit != request["unit_name"]:
        _append(reasons, "unit_mismatch")
    zone = candidate.get("timezone") or ""
    if not zone:
        _append(reasons, "timezone_not_sealed")
    elif zone != request["timezone"]:
        _append(reasons, "timezone_mismatch")
    name = candidate.get("parameter_name") or ""
    if not name:
        _append(reasons, "parameter_name_not_sealed")
    elif name != request["parameter_name"]:
        _append(reasons, "parameter_name_mismatch")
    sensors = list(candidate.get("sensors") or [])
    if len(sensors) > 1:
        _append(reasons, "mixed_sensor_generation")
    elif request.get("sensor"):
        if not sensors:
            _append(reasons, "sensor_not_sealed")
        elif sensors != [request["sensor"]]:
            _append(reasons, "sensor_mismatch")
    if not candidate.get("observation_end"):
        _append(reasons, "missing_observation_time")
    return reasons, agency_outcome


def _stale(candidate: dict, cutoff: datetime, max_age: int | None) -> bool:
    if max_age is None:
        return False
    # Staleness follows the observation end that was bound to the body.
    end = candidate.get("bound_observation_end") or ""
    if candidate.get("observation_time_basis") == "usgs_daily_calendar_date":
        age = (cutoff.astimezone(timezone.utc).date() - date.fromisoformat(end)).days
        return age > max_age
    kind, instant = parse_instant(end)
    if kind != "parsed" or instant is None:
        return True
    return (cutoff - instant).total_seconds() > max_age * 86400


def _missing() -> ExpectedSelection:
    return ExpectedSelection(
        status="missing",
        reason="missing_capture",
        reasons=("missing_capture",),
        value=None,
        approval=None,
        usable=False,
        synthetic=None,
        agency_timestamp_outcome=None,
    )


def select_expected(
    candidates: list[dict],
    request: dict,
    cutoff: datetime,
    *,
    max_age_days: int | None = None,
) -> ExpectedSelection:
    """Choose the latest hash-bound seal at or before ``cutoff``.

    A newer candidate that is already in the archive and fails a hash, identity,
    or timestamp check does not fall back to an older value. The decision names
    ``older_version_selected_newer_ineligible`` and selects nothing.
    """
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("cutoff needs a timezone")
    cutoff = cutoff.astimezone(timezone.utc)
    matched = [item for item in candidates if _matches(item, request)]
    if not matched:
        return _missing()
    evaluated = []
    for item in matched:
        reasons, agency_outcome = _blocking(item, request, cutoff)
        evaluated.append((item, reasons, agency_outcome))
    eligible = [row for row in evaluated if not row[1]]
    if not eligible:
        _item, reasons, outcome = evaluated[0]
        if len(evaluated) > 1:
            _item, reasons, outcome = max(evaluated, key=lambda row: row[1][0] if row[1] else "")
        return ExpectedSelection(
            status="unavailable",
            reason=reasons[0],
            reasons=tuple(reasons),
            value=None,
            approval=None,
            usable=False,
            synthetic=bool(_item.get("synthetic")),
            agency_timestamp_outcome=None if outcome == "absent" else outcome,
        )

    def _when(item: dict) -> datetime:
        return _archive_instant(item) or datetime.min.replace(tzinfo=timezone.utc)

    latest = max(_when(item) for item, _reasons, _outcome in eligible)
    winners = [row for row in eligible if _when(row[0]) == latest]
    identities = {
        (row[0].get("recorded_source_sha256"), row[0].get("bound_value"), row[0].get("bound_approval"))
        for row in winners
    }
    if len(identities) > 1:
        return ExpectedSelection(
            status="conflicted",
            reason="conflicted_duplicate",
            reasons=("conflicted_duplicate",),
            value=None,
            approval=None,
            usable=False,
            synthetic=None,
            agency_timestamp_outcome=None,
        )
    newer_reasons: list[str] = []
    for item, reasons, _outcome in evaluated:
        if not reasons:
            continue
        instant = _archive_instant(item)
        if instant is not None and latest < instant <= cutoff:
            for code in reasons:
                _append(newer_reasons, code)
    if newer_reasons:
        _append(newer_reasons, "older_version_selected_newer_ineligible")
        return ExpectedSelection(
            status="unavailable",
            reason="older_version_selected_newer_ineligible",
            reasons=tuple(newer_reasons),
            value=None,
            approval=None,
            usable=False,
            synthetic=None,
            agency_timestamp_outcome=None,
        )
    chosen, _reasons, outcome = winners[0]
    stale = _stale(chosen, cutoff, max_age_days)
    return ExpectedSelection(
        status="stale" if stale else "selected",
        reason="stale_observation" if stale else "selected",
        reasons=("stale_observation",) if stale else ("selected",),
        value=chosen.get("bound_value"),
        approval=chosen.get("bound_approval"),
        usable=not stale,
        synthetic=bool(chosen.get("synthetic")),
        agency_timestamp_outcome=None if outcome == "absent" else outcome,
    )
