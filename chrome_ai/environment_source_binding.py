"""Bind NOAA CO-OPS and NDBC forecast inputs to the captured response body.

Scientific values, observation times, units, and quality flags come from the
bytes that were sealed. Editable seal fields do not replace that parse.
A local content hash shows that those bytes still match the seal. It does not
show that a remote service sent them, and it does not show that they were in
the archive at an earlier cutoff.

Station 46029/46243 is not inside an NDBC stdmet file. CO-OPS sensor E1 and
the metric unit are not inside the datagetter JSON. Those stay request
provenance. The payload is not described as proving them.
"""
from __future__ import annotations

import gzip
import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pandas as pd

from .environment_recovery import (
    PARSER_VERSION,
    EnvironmentRecoveryError,
    parse_ndbc_payload,
    sha256_bytes,
)
from .estuary_temperature import (
    PARAMETER_NAME,
    PRODUCT,
    SENSOR_ID,
    STATION_ID,
    EstuaryTemperatureError,
    api_no_data_message,
    samples_from_payload,
)
from .ndbc_history import SENSOR_NAMES, SENSOR_UNITS, NdbcFormatError

SOURCE_BINDING_SCHEMA = "environment-source-binding/1"
COOPS_PARSER_VERSION = SOURCE_BINDING_SCHEMA
NDBC_FORMATS = frozenset({"ndbc_stdmet_text", "ndbc_stdmet_gzip"})
SUPPORTED_FORMATS = frozenset({"ndbc_stdmet_text", "ndbc_stdmet_gzip", "coops_datagetter_json"})

BINDING_REASONS = frozenset({
    "api_reported_no_data",
    "local_hash_does_not_prove_remote_or_historical_availability",
    "ndbc_header_unit_mismatch",
    "observation_not_supported_by_body",
    "parameter_name_not_in_source_contract",
    "quality_flag_not_supported_by_body",
    "refusing_to_splice_another_station",
    "request_url_does_not_match_family",
    "sensor_not_in_forecast_contract",
    "sensor_not_supported_by_body",
    "source_binding_does_not_match_body",
    "source_body_has_no_observations",
    "source_body_unparseable",
    "source_family_not_supported_by_body",
    "station_name_does_not_match_9439040",
    "station_request_disagrees_with_url",
    "unit_not_supported_by_body",
    "unsupported_interval",
    "unsupported_product",
    "value_not_supported_by_body",
})

_PROOF_FLAGS = frozenset({
    "historical_archive_time_observed",
    "local_body_hash_proves_historical_availability",
    "local_body_hash_proves_remote_authenticity",
})
_ROW_KEYS = (
    "approval_status",
    "date",
    "exclusion_reason",
    "qualifier",
    "record_status",
    "time_series_id",
    "unit_name",
    "usgs_last_modified",
    "value",
)
_NDBC_FILE = re.compile(r"^(46029|46243)(?:h\d{4}|[1-9a-c]\d{4})?\.txt(?:\.gz)?$")
_NDBC_HEADER_UNITS = {
    "WDIR": "degT",
    "WSPD": "m/s",
    "GST": "m/s",
    "WVHT": "m",
    "DPD": "sec",
    "APD": "sec",
    "MWD": "degT",
    "PRES": "hPa",
    "ATMP": "degC",
    "WTMP": "degC",
    "DEWP": "degC",
}
# Request names used by the environmental-input contract. The feature table's
# sea_surface_temperature label is a different field and is not written here.
_NDBC_FORECAST = {
    "WTMP": ("water_temperature", "degrees_C"),
    "WSPD": ("wind_speed", "m_per_s"),
    "WVHT": ("wave_height", "meters"),
}


def recognize_format(body: bytes) -> str | None:
    """Return a supported NOAA body format, or None when the bytes stay opaque."""
    if body.startswith(b"\x1f\x8b"):
        text = _gunzip_text(body)
        if text is not None and text.lstrip().startswith("#"):
            return "ndbc_stdmet_gzip"
        return None
    stripped = body.lstrip()
    if stripped.startswith(b"#"):
        return "ndbc_stdmet_text"
    if not stripped.startswith(b"{") and not stripped.startswith(b"["):
        return None
    try:
        payload = json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        return None
    if _is_coops_document(payload):
        return "coops_datagetter_json"
    return None


def project_supported_body(body: bytes, claim: dict) -> tuple[dict | None, str | None]:
    """Project one recognized body. ``(None, None)`` means the bytes are opaque.

    The projection is the parser output. It is not a copy of the claim's rows.
    """
    fmt = recognize_format(body)
    if fmt is None:
        return None, None
    family = str(claim.get("family") or "")
    if fmt in NDBC_FORMATS:
        if family != "ndbc":
            return None, "source_family_not_supported_by_body"
        return _project_ndbc(body, claim, fmt)
    if family != "coops":
        return None, "source_family_not_supported_by_body"
    return _project_coops(body, claim, fmt)


def stdmet_column_rows(body: bytes, *, station: str, column: str) -> tuple[list[dict], str | None]:
    """Return raw stdmet tokens for one column.

    ``station`` is request provenance. The file does not contain it. DEWP is
    parsed here so a sentinel can be shown, and it is not a forecast series.
    """
    if column not in SENSOR_NAMES:
        return [], "sensor_not_supported_by_body"
    rows, _facts, failure = _ndbc_measurement_rows(body, station=station, column=column)
    return rows, failure


def projection_disagreement(projected: dict, seal: dict) -> str | None:
    """Return the first claim that the body projection does not support."""
    if str(seal.get("station") or "") != str(projected.get("station") or ""):
        if str(projected.get("source_binding", {}).get("format") or "").startswith("ndbc"):
            return "station_request_disagrees_with_url"
        return "refusing_to_splice_another_station"
    if str(seal.get("parameter_code") or "") != str(projected.get("parameter_code") or ""):
        return "sensor_not_in_forecast_contract"
    if _text_list(seal.get("sensors")) != _text_list(projected.get("sensors")):
        return "sensor_not_supported_by_body"
    seal_rows = _norm_rows(seal)
    projected_rows = _norm_rows(projected)
    width = min(len(seal_rows), len(projected_rows))
    for index in range(width):
        if seal_rows[index]["time_series_id"] != projected_rows[index]["time_series_id"]:
            return "sensor_not_supported_by_body"
    if str(seal.get("unit_name") or "") != str(projected.get("unit_name") or ""):
        return "unit_not_supported_by_body"
    for index in range(width):
        if seal_rows[index]["unit_name"] != projected_rows[index]["unit_name"]:
            return "unit_not_supported_by_body"
    for index in range(width):
        left, right = seal_rows[index], projected_rows[index]
        if any(left[key] != right[key] for key in ("record_status", "exclusion_reason", "qualifier", "approval_status", "usgs_last_modified")):
            return "quality_flag_not_supported_by_body"
    for index in range(width):
        if seal_rows[index]["value"] != projected_rows[index]["value"]:
            return "value_not_supported_by_body"
    if len(seal_rows) != len(projected_rows):
        return "observation_not_supported_by_body"
    for index in range(width):
        if seal_rows[index]["date"] != projected_rows[index]["date"]:
            return "observation_not_supported_by_body"
    if str(seal.get("observation_start") or "") != str(projected.get("observation_start") or ""):
        return "observation_not_supported_by_body"
    if str(seal.get("observation_end") or "") != str(projected.get("observation_end") or ""):
        return "observation_not_supported_by_body"
    if str(seal.get("observation_time_basis") or "") != str(projected.get("observation_time_basis") or ""):
        return "observation_not_supported_by_body"
    if _text_list(seal.get("measured_dates")) != _text_list(projected.get("measured_dates")):
        return "observation_not_supported_by_body"
    contract_keys = ("parameter_name", "statistic_id", "statistic_name", "timezone", "parser_version")
    if any(str(seal.get(key) or "") != str(projected.get(key) or "") for key in contract_keys):
        return "parameter_name_not_in_source_contract"
    return _binding_disagreement(projected.get("source_binding"), seal.get("source_binding"))


def with_derived_hash(projected: dict, digest) -> dict:
    """Attach the digest of the body projection. The digest function is injected.

    Keeping the digest function outside this module avoids an import cycle with
    the vintage selector. The hash covers the scientific projection, not the
    binding record that stores the hash.
    """
    revised = dict(projected)
    binding = dict(projected.get("source_binding") or {})
    binding["derived_output_sha256"] = digest(projected)
    revised["source_binding"] = binding
    return revised


def _project_ndbc(body: bytes, claim: dict, fmt: str) -> tuple[dict | None, str | None]:
    column = str(claim.get("parameter_code") or "")
    if column not in _NDBC_FORECAST:
        return None, "sensor_not_in_forecast_contract"
    statistic_name, canonical_unit = _NDBC_FORECAST[column]
    if SENSOR_UNITS[column] != canonical_unit:
        return None, "unit_not_supported_by_body"
    source_url = str(claim.get("source_url") or "")
    station, url_failure = _ndbc_url_station(source_url)
    if url_failure:
        return None, url_failure
    filename = urlparse(source_url).path.rsplit("/", 1)[-1]
    if fmt == "ndbc_stdmet_gzip" and not filename.endswith(".txt.gz"):
        return None, "request_url_does_not_match_family"
    if fmt == "ndbc_stdmet_text" and filename.endswith(".gz"):
        return None, "request_url_does_not_match_family"
    if station != str(claim.get("station") or ""):
        return None, "station_request_disagrees_with_url"
    rows, facts, failure = _ndbc_measurement_rows(body, station=station, column=column)
    if failure:
        return None, failure
    if not rows:
        return None, "source_body_has_no_observations"
    parameter_name = f"offshore_{statistic_name}"
    projection = _projection(
        claim,
        family="ndbc",
        station=station,
        parameter_code=column,
        parameter_name=parameter_name,
        statistic_id="hourly",
        statistic_name=statistic_name,
        unit_name=canonical_unit,
        timezone_name="UTC",
        sensors=[column],
        parser_version=PARSER_VERSION,
        rows=rows,
        observation_time_basis="ndbc_observation_timestamp_utc",
        binding=_binding_record(
            fmt=fmt,
            body=body,
            parser_id=PARSER_VERSION,
            station_established_by_body=False,
            station_source="request_url",
            sensor_established_by_body=True,
            sensor_source="stdmet_column",
            units_established_by_body=bool(facts["units_established_by_body"]),
            unit_source="stdmet_header_row" if facts["units_established_by_body"] else "canonical_sensor_units_header_absent",
            timezone_established_by_body=False,
            timezone_source="parser_utc_convention",
            quality_flags_established_by_body=False,
            product_established_by_body=True,
            observation_time_basis="ndbc_observation_timestamp_utc",
        ),
    )
    return projection, None


def _project_coops(body: bytes, claim: dict, fmt: str) -> tuple[dict | None, str | None]:
    try:
        payload = json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        return None, "source_body_unparseable"
    try:
        no_data = api_no_data_message(payload)
    except EstuaryTemperatureError:
        return None, "source_body_unparseable"
    if no_data:
        return None, "api_reported_no_data"
    url_failure = _coops_url_contract(str(claim.get("source_url") or ""))
    if url_failure:
        return None, url_failure
    try:
        samples = samples_from_payload(
            payload,
            requested_units="metric",
            provenance={
                "source_sha256": sha256_bytes(body),
                "source_url": str(claim.get("source_url") or ""),
            },
        )
    except EstuaryTemperatureError as exc:
        text = str(exc)
        if text in {"refusing_to_splice_another_station", "station_name_does_not_match_9439040"}:
            return None, text
        return None, "source_body_unparseable"
    if str(claim.get("station") or "") != STATION_ID:
        return None, "refusing_to_splice_another_station"
    if not samples:
        return None, "source_body_has_no_observations"
    rows = [_coops_row(sample) for sample in samples]
    projection = _projection(
        claim,
        family="coops",
        station=STATION_ID,
        parameter_code=PRODUCT,
        parameter_name=PARAMETER_NAME,
        statistic_id="hourly",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone_name="gmt",
        sensors=[SENSOR_ID],
        parser_version=COOPS_PARSER_VERSION,
        rows=rows,
        observation_time_basis="coops_observation_timestamp_gmt",
        binding=_binding_record(
            fmt=fmt,
            body=body,
            parser_id=COOPS_PARSER_VERSION,
            station_established_by_body=True,
            station_source="payload_metadata_id",
            sensor_established_by_body=False,
            sensor_source="parser_constant_not_payload",
            units_established_by_body=False,
            unit_source="request_units_metric",
            timezone_established_by_body=False,
            timezone_source="request_time_zone_gmt",
            quality_flags_established_by_body=True,
            product_established_by_body=False,
            observation_time_basis="coops_observation_timestamp_gmt",
        ),
    )
    return projection, None


def _projection(
    claim: dict,
    *,
    family: str,
    station: str,
    parameter_code: str,
    parameter_name: str,
    statistic_id: str,
    statistic_name: str,
    unit_name: str,
    timezone_name: str,
    sensors: list[str],
    parser_version: str,
    rows: list[dict],
    observation_time_basis: str,
    binding: dict,
) -> dict:
    del claim
    ordered = sorted(rows, key=lambda row: row["date"])
    measured = [row["date"] for row in ordered if row["record_status"] == "valid"]
    start = ordered[0]["date"] if ordered else ""
    end = ordered[-1]["date"] if ordered else ""
    return {
        "family": family,
        "measured_dates": measured,
        "observation_end": end,
        "observation_start": start,
        "observation_time_basis": observation_time_basis,
        "parameter_code": parameter_code,
        "parameter_name": parameter_name,
        "parser_version": parser_version,
        "quality_state": {
            "agency_publication_time": None,
            "note": "direct_observations_parsed_from_body",
            "parser_version": parser_version,
            "rows": ordered,
        },
        "sensors": list(sensors),
        "source_binding": binding,
        "station": station,
        "statistic_id": statistic_id,
        "statistic_name": statistic_name,
        "timezone": timezone_name,
        "unit_name": unit_name,
    }


def _binding_record(
    *,
    fmt: str,
    body: bytes,
    parser_id: str,
    station_established_by_body: bool,
    station_source: str,
    sensor_established_by_body: bool,
    sensor_source: str,
    units_established_by_body: bool,
    unit_source: str,
    timezone_established_by_body: bool,
    timezone_source: str,
    quality_flags_established_by_body: bool,
    product_established_by_body: bool,
    observation_time_basis: str,
) -> dict:
    return {
        "derived_output_sha256": "",
        "format": fmt,
        "historical_archive_time_observed": False,
        "local_body_hash_proves_historical_availability": False,
        "local_body_hash_proves_remote_authenticity": False,
        "observation_time_basis": observation_time_basis,
        "parser_id": parser_id,
        "product_established_by_body": product_established_by_body,
        "quality_flags_established_by_body": quality_flags_established_by_body,
        "raw_body_sha256": sha256_bytes(body),
        "schema": SOURCE_BINDING_SCHEMA,
        "sensor_established_by_body": sensor_established_by_body,
        "sensor_source": sensor_source,
        "station_established_by_body": station_established_by_body,
        "station_source": station_source,
        "timezone_established_by_body": timezone_established_by_body,
        "timezone_source": timezone_source,
        "unit_source": unit_source,
        "units_established_by_body": units_established_by_body,
    }


def _binding_disagreement(projected, stored) -> str | None:
    if not isinstance(projected, dict) or not isinstance(stored, dict):
        return "source_binding_does_not_match_body"
    keys = set(projected) | set(stored)
    different = {key for key in keys if projected.get(key) != stored.get(key)}
    if not different:
        return None
    if different <= _PROOF_FLAGS:
        return "local_hash_does_not_prove_remote_or_historical_availability"
    return "source_binding_does_not_match_body"


def _ndbc_measurement_rows(body: bytes, *, station: str, column: str) -> tuple[list[dict], dict, str | None]:
    text = _ndbc_text(body)
    if text is None:
        return [], {}, "source_body_unparseable"
    lines = text.splitlines()
    header, header_index, unit_tokens, facts, failure = _ndbc_header(lines, column)
    if failure:
        return [], facts, failure
    tokens: dict[str, str] = {}
    years: set[int] = set()
    for line in lines[header_index + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        values = line.split()
        if len(values) <= header[column]:
            return [], facts, "source_body_unparseable"
        try:
            stamp = _ndbc_stamp(values)
        except (TypeError, ValueError):
            return [], facts, "source_body_unparseable"
        years.add(stamp.year)
        tokens[_utc_text(stamp)] = values[header[column]].strip()
    if not years:
        return [], facts, "source_body_has_no_observations"
    try:
        frame, _audit = parse_ndbc_payload(body, station=station, year=max(years))
    except (EnvironmentRecoveryError, NdbcFormatError, ValueError):
        return [], facts, "source_body_unparseable"
    rows = []
    for record in frame.to_dict(orient="records"):
        stamp = _utc_text(record.get("timestamp_utc"))
        if stamp not in tokens:
            return [], facts, "source_body_unparseable"
        raw = tokens[stamp]
        missing = pd.isna(record.get(column))
        rows.append(_blank_row(
            date=stamp,
            exclusion_reason="sentinel_not_a_measurement" if missing else "",
            record_status="missing" if missing else "valid",
            time_series_id=column,
            unit_name=SENSOR_UNITS[column],
            value=raw,
        ))
    return rows, facts, None


def _ndbc_header(lines: list[str], column: str) -> tuple[dict, int, list[str], dict, str | None]:
    header_index = next((index for index, line in enumerate(lines) if line.strip()), None)
    facts = {"units_established_by_body": False}
    if header_index is None:
        return {}, 0, [], facts, "source_body_unparseable"
    header_fields = [item.upper() for item in lines[header_index].lstrip("#").split()]
    if len(header_fields) < 5 or header_fields[:5] != ["YY", "MM", "DD", "HH", "MM"]:
        return {}, header_index, [], facts, "source_body_unparseable"
    positions = {}
    for name in SENSOR_NAMES:
        matches = [index for index, item in enumerate(header_fields) if item == name]
        if len(matches) != 1:
            return {}, header_index, [], facts, "source_body_unparseable"
        positions[name] = matches[0]
    unit_tokens: list[str] = []
    if header_index + 1 < len(lines) and lines[header_index + 1].lstrip().startswith("#"):
        unit_tokens = lines[header_index + 1].lstrip("#").split()
        facts["units_established_by_body"] = True
        position = positions[column]
        token = unit_tokens[position] if position < len(unit_tokens) else ""
        if token != _NDBC_HEADER_UNITS[column]:
            return positions, header_index, unit_tokens, facts, "ndbc_header_unit_mismatch"
    return positions, header_index, unit_tokens, facts, None


def _ndbc_stamp(values: list[str]) -> datetime:
    year = int(values[0])
    if year < 100:
        year += 2000 if year < 50 else 1900
    month, day, hour, minute = (int(item) for item in values[1:5])
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def _ndbc_url_station(url: str) -> tuple[str, str | None]:
    parsed = urlparse(url)
    name = parsed.path.rsplit("/", 1)[-1]
    match = _NDBC_FILE.match(name)
    if parsed.scheme != "https" or parsed.hostname != "www.ndbc.noaa.gov" or match is None:
        return "", "request_url_does_not_match_family"
    if not parsed.path.startswith("/data/"):
        return "", "request_url_does_not_match_family"
    return match.group(1), None


def _coops_url_contract(url: str) -> str | None:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.tidesandcurrents.noaa.gov"
        or not parsed.path.startswith("/api/prod/datagetter")
    ):
        return "request_url_does_not_match_family"
    query = parse_qs(parsed.query)

    def one(name: str) -> str:
        values = query.get(name) or []
        return values[0] if values else ""

    if one("station") != STATION_ID:
        return "station_request_disagrees_with_url"
    if one("product") != PRODUCT:
        return "unsupported_product"
    if one("interval") != "h":
        return "unsupported_interval"
    if one("units") != "metric":
        return "unit_not_supported_by_body"
    if one("time_zone") != "gmt":
        return "request_url_does_not_match_family"
    return None


def _coops_row(sample: dict) -> dict:
    reason = str(sample.get("reason_code") or "")
    if reason == "observed":
        status, exclusion = "valid", ""
    elif reason == "sentinel_not_a_measurement":
        status, exclusion = "missing", reason
    else:
        status, exclusion = "rejected", reason
    return _blank_row(
        date=_utc_text(sample.get("timestamp_utc")),
        exclusion_reason=exclusion,
        qualifier="" if sample.get("qc_flags") is None else str(sample.get("qc_flags")),
        record_status=status,
        time_series_id="",
        unit_name="degrees_celsius",
        value="" if sample.get("source_value") is None else str(sample.get("source_value")),
    )


def _blank_row(**fields) -> dict:
    row = {key: "" for key in _ROW_KEYS}
    row.update(fields)
    return {key: "" if row.get(key) is None else str(row.get(key)) for key in _ROW_KEYS}


def _norm_rows(record: dict) -> list[dict]:
    quality = record.get("quality_state") if isinstance(record.get("quality_state"), dict) else {}
    rows = []
    for row in quality.get("rows") or []:
        if isinstance(row, dict):
            rows.append(_blank_row(**{key: row.get(key, "") for key in _ROW_KEYS}))
    return rows


def _text_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _is_coops_document(payload) -> bool:
    if not isinstance(payload, dict) or payload.get("type") == "FeatureCollection":
        return False
    metadata = payload.get("metadata")
    if isinstance(metadata, dict) and isinstance(payload.get("data"), list):
        return True
    error = payload.get("error")
    return isinstance(error, dict) and "message" in error


def _ndbc_text(body: bytes) -> str | None:
    if body.startswith(b"\x1f\x8b"):
        return _gunzip_text(body)
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _gunzip_text(body: bytes) -> str | None:
    try:
        return gzip.decompress(body).decode("utf-8")
    except (OSError, EOFError, UnicodeDecodeError, gzip.BadGzipFile):
        return None


def _utc_text(value) -> str:
    if isinstance(value, datetime):
        stamp = value.astimezone(timezone.utc)
        return stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    else:
        stamp = stamp.tz_convert("UTC")
    return stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _fixture_report() -> dict:
    """Summarize the portable fixtures. This does not contact a network."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "environment_source_binding"
    provenance = json.loads((root / "provenance.json").read_text())
    rows = []
    for name, spec in provenance["fixtures"].items():
        body = (root / name).read_bytes()
        rows.append({
            "bytes": len(body),
            "format": recognize_format(body),
            "name": name,
            "recorded_format": spec["format"],
            "sha256": sha256_bytes(body),
            "sha256_matches_provenance": sha256_bytes(body) == spec["sha256"],
        })
    return {
        "local_hash_proves_historical_availability": False,
        "local_hash_proves_remote_authenticity": False,
        "new_network_capture": False,
        "schema": SOURCE_BINDING_SCHEMA,
        "fixtures": rows,
    }


def main() -> int:
    print(json.dumps(_fixture_report(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
