"""Compare a scientific claim with fixture facts.

A recomputed sidecar hash is not enough. The claim still has to agree with the
body for fields the body carries, and with the request for fields it does not.
An unsigned local capture stays unauthenticated even when the claim is accepted.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from json import dumps

from tests.independent_environment_source_binding_acceptance.oracle import (
    NDBC_PARAMETER_NAMES,
    NDBC_UNITS,
    PARSER_VERSION,
    coops_week_mean,
    ndbc_week_mean,
)

LIMITATION = "unsigned_local_capture_is_not_remotely_authenticated_history"
ROW_KEYS = (
    "exclusion_reason",
    "pacific_date",
    "record_status",
    "timestamp_utc",
    "token",
    "value",
)


@dataclass(frozen=True)
class Decision:
    projection_accepted: bool
    admissible_at_cutoff: bool
    body_agreement: bool
    declaration_agreement: bool
    hash_self_consistent: bool
    remote_authentication: bool
    limitation: str
    defects: tuple[str, ...]
    chronology_defects: tuple[str, ...]


def canonical(value: dict) -> bytes:
    return dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def digest(value: dict) -> str:
    return sha256(canonical(value)).hexdigest()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _instant(value: str) -> datetime | None:
    if not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _projection(claim: dict) -> dict:
    """Fields a rewritten sidecar can hash. Capture clocks stay outside it."""
    return {
        "derived_days": claim["derived_days"],
        "derived_quality_flag": claim["derived_quality_flag"],
        "derived_statistic_id": claim["derived_statistic_id"],
        "derived_timezone": claim["derived_timezone"],
        "derived_value": claim["derived_value"],
        "excluded_boundary": claim["excluded_boundary"],
        "hard_error": claim["hard_error"],
        "parameter_code": claim["parameter_code"],
        "parameter_name": claim["parameter_name"],
        "parser_version": claim["parser_version"],
        "product_in_body": claim["product_in_body"],
        "rows": claim["rows"],
        "sensor": claim["sensor"],
        "sensor_in_body": claim["sensor_in_body"],
        "station": claim["station"],
        "station_in_body": claim["station_in_body"],
        "statistic_id": claim["statistic_id"],
        "timezone": claim["timezone"],
        "unit_in_body": claim["unit_in_body"],
        "unit_name": claim["unit_name"],
        "unit_source": claim["unit_source"],
    }


def _quality_state(claim: dict) -> dict:
    return {
        "days": claim["derived_days"],
        "rows": claim["rows"],
    }


def seal_hashes(claim: dict) -> dict:
    sealed = deepcopy(claim)
    sealed["acceptance_sha256"] = digest(_projection(sealed))
    sealed["derived_input_sha256"] = digest(_quality_state(sealed))
    sealed["remote_authentication"] = False
    sealed["limitation"] = LIMITATION
    return sealed


def _day_record(day: str, item: dict) -> dict:
    return {
        "date": day,
        "partial_mean_not_emitted": _text(item.get("partial_mean_not_emitted")),
        "quality_flag": item["quality_flag"],
        "status": item["status"],
        "value": _text(item["value"]),
    }


def _ndbc_rows(facts: dict, parameter: str) -> list[dict]:
    rows = []
    for sample in facts["samples"]:
        item = sample["fields"][parameter]
        rows.append({
            "exclusion_reason": "" if item["value"] is not None else "sentinel_not_a_measurement",
            "pacific_date": sample["pacific_date"].isoformat(),
            "record_status": "valid" if item["value"] is not None else "rejected",
            "timestamp_utc": sample["timestamp_utc"].isoformat(),
            "token": item["token"],
            "value": "" if item["value"] is None else _text(item["value"]),
        })
    return rows


def _coops_rows(facts: dict) -> list[dict]:
    rows = []
    for sample in facts["samples"]:
        observed = sample["reason"] == "observed"
        rows.append({
            "exclusion_reason": "" if observed else sample["reason"],
            "pacific_date": sample["pacific_date"].isoformat(),
            "record_status": "valid" if observed else "rejected",
            "timestamp_utc": sample["timestamp_utc"].isoformat(),
            "token": sample["source_token"],
            "value": "" if sample["celsius"] is None else _text(sample["celsius"]),
        })
    return rows


def _ndbc_days(facts: dict, parameter: str) -> list[dict]:
    records = []
    for (field, day), item in sorted(facts["days"].items(), key=lambda pair: (pair[0][1], pair[0][0])):
        if field != parameter:
            continue
        records.append(_day_record(day, item))
    return records


def _coops_days(facts: dict) -> list[dict]:
    return [
        _day_record(day, item)
        for day, item in sorted(facts["days"].items())
    ]


def _derived_value(records: list[dict], week: dict | None, *, day_statistic: str) -> tuple[str, str, str]:
    if week is not None:
        return _text(week["value"]), week["quality_flag"], "unweighted_mean_of_complete_pacific_days"
    if len(records) == 1:
        return records[0]["value"], records[0]["quality_flag"], day_statistic
    return "", "not_applicable", day_statistic


def honest_ndbc_claim(facts: dict, *, parameter: str, request: dict, clocks: dict, week_days: list[str] | None = None) -> dict:
    week = ndbc_week_mean(facts, parameter, week_days) if week_days is not None else None
    records = _ndbc_days(facts, parameter)
    value, quality, statistic = _derived_value(records, week, day_statistic="pacific_day_mean")
    claim = {
        "cutoff": clocks["cutoff"],
        "derived_days": records,
        "derived_quality_flag": quality,
        "derived_statistic_id": statistic,
        "derived_timezone": "America/Los_Angeles",
        "derived_value": value,
        "excluded_boundary": [
            {
                "kept_as_measurement": False,
                "reason": item["reason"],
                "timestamp_utc": item["timestamp_utc"],
            }
            for item in facts["excluded_boundary"]
        ],
        "family": "ndbc",
        "hard_error": facts["hard_error"],
        "local_archive_available_utc": clocks["local_archive_available_utc"],
        "parameter_code": parameter,
        "parameter_name": NDBC_PARAMETER_NAMES[parameter],
        "parser_version": PARSER_VERSION,
        "product_in_body": False,
        "response_completed_utc": clocks["response_completed_utc"],
        "rows": [] if facts["hard_error"] else _ndbc_rows(facts, parameter),
        "sensor": request.get("sensor", ""),
        "sensor_in_body": False,
        "station": request["station"],
        "station_in_body": False,
        "statistic_id": "hourly",
        "timezone": "UTC",
        "unit_in_body": False,
        "unit_name": NDBC_UNITS[parameter],
        "unit_source": "contract_for_header_field",
    }
    if facts["hard_error"]:
        claim["derived_days"] = []
        claim["derived_value"] = ""
        claim["derived_quality_flag"] = "not_applicable"
    return seal_hashes(claim)


def honest_coops_claim(facts: dict, *, request: dict, clocks: dict, week_days: list[str] | None = None) -> dict:
    week = coops_week_mean(facts, week_days) if week_days is not None else None
    records = [] if facts["hard_error"] else _coops_days(facts)
    value, quality, statistic = _derived_value(
        records, week, day_statistic="pacific_complete_hourly_mean",
    )
    if facts["reason"] == "api_reported_no_data" or facts["hard_error"]:
        value, quality, statistic = "", "not_applicable", "pacific_complete_hourly_mean"
        records = []
    claim = {
        "cutoff": clocks["cutoff"],
        "derived_days": records,
        "derived_quality_flag": quality,
        "derived_statistic_id": statistic,
        "derived_timezone": "America/Los_Angeles",
        "derived_value": value,
        "excluded_boundary": [],
        "family": "coops",
        "hard_error": facts["hard_error"],
        "local_archive_available_utc": clocks["local_archive_available_utc"],
        "parameter_code": request["product"],
        "parameter_name": request["parameter_name"],
        "parser_version": PARSER_VERSION,
        "product_in_body": False,
        "response_completed_utc": clocks["response_completed_utc"],
        "rows": [] if facts["hard_error"] or facts["reason"] == "api_reported_no_data" else _coops_rows(facts),
        "sensor": request["sensor"],
        "sensor_in_body": False,
        "station": request["station"],
        "station_in_body": bool(facts["station_in_body"] and facts["body_station"] == request["station"]),
        "statistic_id": "hourly",
        "timezone": request["timezone"],
        "unit_in_body": False,
        "unit_name": "degrees_celsius",
        "unit_source": "request_units",
    }
    return seal_hashes(claim)


def rewrite(claim: dict, mutate) -> dict:
    """Apply a scientific edit and recompute the editable sidecar hashes."""
    updated = deepcopy(claim)
    mutate(updated)
    return seal_hashes(updated)


def _append(codes: list[str], code: str) -> None:
    if code not in codes:
        codes.append(code)


def _chronology(claim: dict) -> list[str]:
    codes = []
    cutoff = _instant(claim["cutoff"])
    response = _instant(claim["response_completed_utc"])
    archive = _instant(claim["local_archive_available_utc"])
    if cutoff is None or response is None or archive is None:
        _append(codes, "ambiguous_capture_clock")
        return codes
    if archive < response:
        _append(codes, "contradictory_timestamps")
    if response > cutoff:
        _append(codes, "response_completed_after_cutoff")
    if archive > cutoff:
        _append(codes, "local_archive_available_after_cutoff")
    return codes


def _expected_ndbc(facts: dict, claim: dict, week_days: list[str] | None) -> dict:
    parameter = claim["parameter_code"]
    if parameter not in NDBC_UNITS:
        return {"rows": [], "days": [], "value": "", "quality": "not_applicable", "statistic": claim["derived_statistic_id"]}
    week = ndbc_week_mean(facts, parameter, week_days) if week_days is not None else None
    records = [] if facts["hard_error"] else _ndbc_days(facts, parameter)
    value, quality, statistic = _derived_value(records, week, day_statistic="pacific_day_mean")
    if facts["hard_error"]:
        records, value, quality, statistic = [], "", "not_applicable", "pacific_day_mean"
    return {
        "rows": [] if facts["hard_error"] else _ndbc_rows(facts, parameter),
        "days": records,
        "value": value,
        "quality": quality,
        "statistic": statistic,
    }


def _expected_coops(facts: dict, claim: dict, week_days: list[str] | None) -> dict:
    blank = facts["hard_error"] or facts["reason"] == "api_reported_no_data"
    week = None if blank or week_days is None else coops_week_mean(facts, week_days)
    records = [] if blank else _coops_days(facts)
    value, quality, statistic = _derived_value(
        records, week, day_statistic="pacific_complete_hourly_mean",
    )
    if blank:
        records, value, quality, statistic = [], "", "not_applicable", "pacific_complete_hourly_mean"
    return {
        "rows": [] if blank else _coops_rows(facts),
        "days": records,
        "value": value,
        "quality": quality,
        "statistic": statistic,
    }


def check(claim: dict, facts: dict, request: dict, *, week_days: list[str] | None = None) -> Decision:
    body: list[str] = []
    declaration: list[str] = []
    if facts["family"] == "ndbc":
        expected = _expected_ndbc(facts, claim, week_days)
        if claim["parameter_code"] not in NDBC_UNITS:
            _append(declaration, "parameter_identity")
        elif claim["parameter_name"] != NDBC_PARAMETER_NAMES[claim["parameter_code"]]:
            _append(declaration, "parameter_identity")
        elif claim["unit_name"] != NDBC_UNITS[claim["parameter_code"]]:
            _append(declaration, "unit_declaration")
        if claim["unit_source"] != "contract_for_header_field" or claim["unit_in_body"] is not False:
            _append(declaration, "unit_claimed_as_body_field")
        if claim["station_in_body"] is not False:
            _append(declaration, "station_claimed_as_body_field")
        if claim["timezone"] != "UTC" or claim["derived_timezone"] != "America/Los_Angeles":
            _append(declaration, "timezone_declaration")
    else:
        expected = _expected_coops(facts, claim, week_days)
        if claim["parameter_code"] != request["product"] or claim["parameter_name"] != request["parameter_name"]:
            _append(declaration, "parameter_identity")
        if claim["unit_name"] != "degrees_celsius":
            _append(declaration, "unit_declaration")
        if claim["unit_source"] != "request_units" or claim["unit_in_body"] is not False:
            _append(declaration, "unit_claimed_as_body_field")
        if claim["product_in_body"] is not False:
            _append(declaration, "product_claimed_as_body_field")
        if claim["sensor"] != request["sensor"]:
            _append(declaration, "sensor_request_identity")
        if claim["sensor_in_body"] is not False:
            _append(declaration, "sensor_claimed_as_body_field")
        station_in_body = bool(facts["station_in_body"] and facts["body_station"] == request["station"])
        if claim["station_in_body"] is not station_in_body:
            _append(declaration, "station_claimed_as_body_field")
        if claim["timezone"] != request["timezone"] or claim["derived_timezone"] != "America/Los_Angeles":
            _append(declaration, "timezone_declaration")
    if claim["station"] != request["station"]:
        _append(declaration, "station_request_identity")
    if claim["parser_version"] != PARSER_VERSION:
        _append(declaration, "parser_version_declaration")
    if claim["statistic_id"] != "hourly":
        _append(declaration, "statistic_declaration")
    if claim["derived_statistic_id"] != expected["statistic"]:
        _append(declaration, "statistic_declaration")
    if claim["rows"] != expected["rows"] or claim["derived_days"] != expected["days"] or claim["derived_value"] != expected["value"]:
        _append(body, "projection_disagrees_with_body")
    if claim["derived_quality_flag"] != expected["quality"]:
        _append(declaration, "quality_reclassified")
    if _sentinel_became_zero(claim, expected):
        _append(body, "sentinel_emitted_as_zero")
    if _partial_was_emitted(claim, expected):
        _append(body, "incomplete_partial_mean_emitted")
    if facts["hard_error"] and (claim["rows"] or claim["derived_value"]):
        _append(body, "hard_error_emitted_a_value")
    excluded = {item["timestamp_utc"] for item in facts.get("excluded_boundary") or []}
    if any(row["timestamp_utc"] in excluded and row["record_status"] == "valid" for row in claim["rows"]):
        _append(body, "excluded_boundary_kept")
    if facts["family"] == "ndbc" and claim["excluded_boundary"] != [
        {
            "kept_as_measurement": False,
            "reason": item["reason"],
            "timestamp_utc": item["timestamp_utc"],
        }
        for item in facts["excluded_boundary"]
    ]:
        _append(body, "excluded_boundary_not_audited")
    hash_ok = (
        claim.get("acceptance_sha256") == digest(_projection(claim))
        and claim.get("derived_input_sha256") == digest(_quality_state(claim))
    )
    if not hash_ok:
        _append(body, "acceptance_hash_not_recomputed")
    chronology = _chronology(claim)
    body_ok = not body
    declaration_ok = not declaration
    accepted = body_ok and declaration_ok
    return Decision(
        projection_accepted=accepted,
        admissible_at_cutoff=accepted and not chronology,
        body_agreement=body_ok,
        declaration_agreement=declaration_ok,
        hash_self_consistent=hash_ok,
        remote_authentication=False,
        limitation=LIMITATION,
        defects=tuple(body + declaration),
        chronology_defects=tuple(chronology),
    )


def _sentinel_became_zero(claim: dict, expected: dict) -> bool:
    expected_rows = {row["timestamp_utc"]: row for row in expected["rows"]}
    for row in claim["rows"]:
        original = expected_rows.get(row["timestamp_utc"])
        if original is None:
            continue
        if original["record_status"] == "rejected" and row["value"] in {"0", "0.0"}:
            return True
    return False


def _partial_was_emitted(claim: dict, expected: dict) -> bool:
    expected_days = {item["date"]: item for item in expected["days"]}
    for item in claim["derived_days"]:
        original = expected_days.get(item["date"])
        if original is None:
            continue
        if original["value"] == "" and original["partial_mean_not_emitted"] and item["value"] == original["partial_mean_not_emitted"]:
            return True
    if expected["value"] == "" and claim["derived_value"] and any(
        item["partial_mean_not_emitted"] == claim["derived_value"] for item in expected["days"]
    ):
        return True
    return False
