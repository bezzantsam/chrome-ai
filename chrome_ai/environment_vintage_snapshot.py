"""Select the environmental capture that was in the local archive at a cutoff.

This is the environmental-input boundary. It does not attach catch outcomes,
call model inference, fill missing days, substitute stations, or splice sensor
generations. A value retrieved later is not treated as something the archive
possessed at an earlier cutoff.

Existing recovery sidecars record response completion (`retrieved_utc`) and HTTP
header times. They do not record when a complete capture became available in
the local archive. Those captures stay unavailable under strict selection.
`write_versioned` stores a new sibling instead of reporting a conflict at a
stable run path, so snapshot publication uses an exclusive rename and leaves
the existing directory untouched when the bytes differ. Capture bodies still
go through `write_versioned`.

Local content hashes and no-overwrite checks are not remote tamper-proof storage.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import shutil
import uuid
from urllib.parse import parse_qs, urlparse

from .environment_archive import USGS_SITE
from .environment_recovery import (
    PARAMETER_SPECS,
    PARSER_VERSION,
    STATISTIC_NAMES,
    EnvironmentRecoveryError,
    FetchResult,
    assert_safe_output,
    parse_usgs_daily_response,
    public_fetch,
    sha256_bytes,
    sha256_file,
    usgs_daily_url,
    write_versioned,
)
from .environment_source_binding import (
    BINDING_REASONS,
    project_supported_body,
    projection_disagreement,
    with_derived_hash,
)

SNAPSHOT_VERSION = "environment-vintage-snapshot/1"
SEAL_SCHEMA = "environment-vintage-capture/1"
# Scientific fields are bound to the captured bytes. Historical seals keep
# schema environment-vintage-capture/1 and are not rewritten into this contract.
BINDING_CONTRACT = "environment-vintage-capture-binding/2"
MANIFEST_SCHEMA = "environment-vintage-snapshot-manifest/1"
RUN_SEAL_SCHEMA = "environment-vintage-snapshot-seal/1"
DEMONSTRATION_SCHEMA = "environment-vintage-snapshot-demonstration/1"
SYNTHETIC_SCHEMA = "environment-vintage-snapshot-synthetic-report/1"

WEEK_START = "2026-11-01"
WEEK_END = "2026-11-07"
EARLY_CUTOFF = "2026-01-01T00:00:00+00:00"
MID_CUTOFF = "2026-11-10T00:00:00+00:00"
PRESERVED_FEATURE_TABLE_SHA256 = (
    "0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821"
)
FROZEN_RIDGE_SHA256 = (
    "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
)
ISSUANCE_SHA256 = {
    "issuance_manifest.json": "8497f4a697267a2c53ea5fcb5c9c6dab10ef32774f92b4265e0cce0839398d2d",
    "issued_shadow_predictions.jsonl": "09e3c30765f0a14942957c3744b33069569061babdeecb70359ded9ffb83568d",
    "noaa_issued_predicted_tides.csv": "fecdac1d4602eca1f3ac2105e336d6435fe26292961668b5f5bcbabff410b73c",
}

_MISSING = "missing"
_AMBIGUOUS = "ambiguous"
_PARSED = "parsed"
_KEPT = {"valid", "provisional"}
_NDBC_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


class SnapshotError(ValueError):
    """A snapshot cannot be sealed or selected safely."""


@dataclass(frozen=True)
class InputRequest:
    domain: str
    family: str
    station: str
    parameter_code: str
    parameter_name: str
    statistic_id: str
    statistic_name: str
    unit_name: str
    timezone: str
    sensor: str = ""

    def identity(self) -> dict:
        return {
            "domain": self.domain,
            "family": self.family,
            "parameter_code": self.parameter_code,
            "parameter_name": self.parameter_name,
            "sensor": self.sensor,
            "station": self.station,
            "statistic_id": self.statistic_id,
            "statistic_name": self.statistic_name,
            "timezone": self.timezone,
            "unit_name": self.unit_name,
        }


class _UtcClock:
    """Aware UTC clock. Tests pass `now`; the CLI uses the real clock."""

    def __init__(self, now=None):
        self._now = now or (lambda: datetime.now(timezone.utc))

    def instant(self) -> datetime:
        value = self._now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise SnapshotError("clock_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    def iso(self) -> str:
        return self.instant().isoformat()


def canonical(value: dict) -> bytes:
    """Same encoding as ``cloud_source_archive.canonical``."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def dumps(payload) -> bytes:
    return (
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
    ).encode("utf-8")


def classify_timestamp(value) -> tuple[str, datetime | None]:
    """Separate missing, naive or unreadable, and timezone-aware instants.

    Aware instants are converted to UTC. A trailing ``Z`` is UTC. A calendar
    date or a clock time without an offset is ambiguous and is not assumed to
    be UTC.
    """
    if value is None or value == "":
        return _MISSING, None
    if not isinstance(value, str):
        return _AMBIGUOUS, None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return _AMBIGUOUS, None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return _AMBIGUOUS, None
    return _PARSED, parsed.astimezone(timezone.utc)


def parse_cutoff(value: str) -> datetime:
    kind, instant = classify_timestamp(value)
    if kind != _PARSED or instant is None:
        raise SnapshotError("cutoff_timestamp_missing_or_ambiguous")
    return instant


def _canonical_unit(parameter_code: str) -> str:
    names = set(PARAMETER_SPECS[parameter_code]["units"].values())
    if len(names) != 1:
        raise SnapshotError(f"parameter_unit_map_is_not_unique: {parameter_code}")
    return next(iter(names))


def _usgs_request(parameter_code: str, statistic_id: str) -> InputRequest:
    spec = PARAMETER_SPECS[parameter_code]
    return InputRequest(
        domain="river",
        family="usgs",
        station=USGS_SITE,
        parameter_code=parameter_code,
        parameter_name=spec["name"],
        statistic_id=statistic_id,
        statistic_name=STATISTIC_NAMES[statistic_id],
        unit_name=_canonical_unit(parameter_code),
        timezone="none_daily_calendar_date",
    )


def _offshore_request(station: str, parameter_code: str, unit_name: str, statistic_name: str) -> InputRequest:
    return InputRequest(
        domain="offshore",
        family="ndbc",
        station=station,
        parameter_code=parameter_code,
        parameter_name=f"offshore_{statistic_name}",
        statistic_id="hourly",
        statistic_name=statistic_name,
        unit_name=unit_name,
        timezone="UTC",
    )


DEFAULT_REQUESTS: tuple[InputRequest, ...] = (
    _usgs_request("00060", "00003"),
    _usgs_request("00010", "00003"),
    _usgs_request("63680", "00001"),
    _usgs_request("63680", "00002"),
    _usgs_request("63680", "00003"),
    _usgs_request("63680", "00008"),
    InputRequest(
        domain="estuary",
        family="coops",
        station="9439040",
        parameter_code="water_temperature",
        parameter_name="estuary_water_temperature",
        statistic_id="hourly",
        statistic_name="hourly",
        unit_name="degrees_celsius",
        timezone="gmt",
        sensor="E1",
    ),
    _offshore_request("46029", "WTMP", "degrees_C", "water_temperature"),
    _offshore_request("46029", "WSPD", "m_per_s", "wind_speed"),
    _offshore_request("46029", "WVHT", "meters", "wave_height"),
    _offshore_request("46243", "WTMP", "degrees_C", "water_temperature"),
    _offshore_request("46243", "WSPD", "m_per_s", "wind_speed"),
    _offshore_request("46243", "WVHT", "meters", "wave_height"),
)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_exclusive(path: Path, payload: bytes) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        view = payload
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _compare_existing(dest: Path, files: dict[str, bytes]) -> dict:
    seal = dest / "seal.json"
    if not seal.is_file():
        return {
            "action": "incomplete_existing_run",
            "path": str(dest),
            "reason": "incomplete_capture",
        }
    existing = {item.name: item.read_bytes() for item in dest.iterdir() if item.is_file()}
    if set(existing) != set(files) or any(existing[name] != payload for name, payload in files.items()):
        return {
            "action": "conflict",
            "path": str(dest),
            "reason": "sealed_output_bytes_differ",
            "manifest_sha256": sha256_bytes(existing.get("manifest.json", existing.get("seal.json", b""))),
        }
    return {
        "action": "unchanged",
        "path": str(dest),
        "reason": "replay_matched_sealed_bytes",
        "manifest_sha256": sha256_bytes(files.get("manifest.json", files["seal.json"])),
    }


def publish_tree(dest: Path, files: dict[str, bytes]) -> dict:
    """Publish a directory by renaming a complete temporary directory onto ``dest``.

    An existing directory is left byte-for-byte as it was. Matching bytes are a
    replay. Different bytes are a conflict. This is not remote tamper-proof
    storage.
    """
    if "seal.json" not in files:
        raise SnapshotError("seal_required")
    dest = Path(dest)
    if dest.exists():
        return _compare_existing(dest, files)
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    partial = parent / f".partial-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        partial.mkdir()
        for name in sorted(files):
            if name == "seal.json":
                continue
            _write_exclusive(partial / name, files[name])
        _write_exclusive(partial / "seal.json", files["seal.json"])
        _fsync_dir(partial)
        try:
            os.rename(partial, dest)
        except FileExistsError:
            shutil.rmtree(partial, ignore_errors=True)
            return _compare_existing(dest, files)
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY:
                raise
            shutil.rmtree(partial, ignore_errors=True)
            return _compare_existing(dest, files)
    except Exception:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        raise
    return {
        "action": "created",
        "path": str(dest),
        "reason": "published",
        "manifest_sha256": sha256_bytes(files.get("manifest.json", files["seal.json"])),
    }


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


def _quality_from_usgs(body: bytes, frame) -> dict:
    payload = json.loads(body)
    features = payload.get("features")
    if not isinstance(features, list):
        raise SnapshotError("usgs_features_missing")
    raw_by_key: dict[tuple[str, str, str], dict] = {}
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            raise SnapshotError("usgs_feature_missing_properties")
        key = (
            _cell(properties.get("time")),
            str(properties.get("parameter_code", "")),
            str(properties.get("statistic_id", "")),
        )
        if key in raw_by_key:
            raise SnapshotError("duplicate_daily_key")
        raw_by_key[key] = properties
    rows = []
    sensors: list[str] = []
    for record in frame.to_dict(orient="records"):
        raw_day = record.get("date")
        if hasattr(raw_day, "isoformat"):
            day = raw_day.isoformat()[:10]
        elif raw_day is None or raw_day == "":
            day = ""
        else:
            day = str(raw_day)[:10]
        code = str(record.get("parameter_code", ""))
        statistic = str(record.get("statistic_id", ""))
        status = str(record.get("record_status", ""))
        if day:
            properties = raw_by_key.get((day, code, statistic))
            if properties is None:
                raise SnapshotError("parsed_row_missing_from_source_bytes")
            value = _cell(properties.get("value"))
            approval = _cell(properties.get("approval_status", properties.get("approvals_status")))
            qualifier = _cell(properties.get("qualifier"))
            modified = _cell(properties.get("last_modified"))
            series = _cell(properties.get("time_series_id"))
        else:
            value = ""
            approval = "" if record.get("approval_status") is None else str(record.get("approval_status"))
            qualifier = "" if record.get("qualifier") is None else str(record.get("qualifier"))
            modified = "" if record.get("last_modified") is None else str(record.get("last_modified"))
            series = "" if record.get("time_series_id") is None else str(record.get("time_series_id"))
        if status in _KEPT and series and series not in sensors:
            sensors.append(series)
        rows.append({
            "approval_status": approval,
            "date": day,
            "exclusion_reason": "" if record.get("exclusion_reason") is None else str(record.get("exclusion_reason")),
            "qualifier": qualifier,
            "record_status": status,
            "time_series_id": series,
            "unit_name": "" if record.get("unit_name") is None else str(record.get("unit_name")),
            "usgs_last_modified": modified,
            "value": value,
        })
    measured = sorted(row["date"] for row in rows if row["date"] and row["record_status"] in _KEPT)
    return {
        "quality_state": {
            "agency_publication_time": None,
            "note": "usgs_last_modified_is_not_an_agency_publication_time",
            "parser_version": PARSER_VERSION,
            "rows": rows,
        },
        "sensors": sensors,
        "measured_dates": measured,
    }


def _append(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def _verified_body(path: Path) -> tuple[bytes | None, str, bool]:
    """Read one body twice and keep it only when both reads are the same bytes.

    The returned buffer is the payload that may be parsed. A hash computed
    separately from a later read is not a consistent snapshot.
    """
    try:
        first = path.read_bytes()
        second = path.read_bytes()
    except OSError:
        return None, "", False
    if first != second:
        return None, "", False
    return first, sha256_bytes(first), True


def _scientific_projection(record: dict) -> dict:
    quality = record.get("quality_state") if isinstance(record.get("quality_state"), dict) else {}
    rows = []
    for row in quality.get("rows") or []:
        if not isinstance(row, dict):
            continue
        rows.append({
            "approval_status": "" if row.get("approval_status") is None else str(row.get("approval_status")),
            "date": "" if row.get("date") is None else str(row.get("date")),
            "exclusion_reason": "" if row.get("exclusion_reason") is None else str(row.get("exclusion_reason")),
            "qualifier": "" if row.get("qualifier") is None else str(row.get("qualifier")),
            "record_status": "" if row.get("record_status") is None else str(row.get("record_status")),
            "time_series_id": "" if row.get("time_series_id") is None else str(row.get("time_series_id")),
            "unit_name": "" if row.get("unit_name") is None else str(row.get("unit_name")),
            "usgs_last_modified": "" if row.get("usgs_last_modified") is None else str(row.get("usgs_last_modified")),
            "value": "" if row.get("value") is None else str(row.get("value")),
        })
    return {
        "measured_dates": [str(item) for item in (record.get("measured_dates") or [])],
        "observation_end": record.get("observation_end") or "",
        "observation_start": record.get("observation_start") or "",
        "parameter_code": record.get("parameter_code") or "",
        "parameter_name": record.get("parameter_name") or "",
        "parser_version": record.get("parser_version") or "",
        "rows": rows,
        "sensors": [str(item) for item in (record.get("sensors") or [])],
        "station": record.get("station") or "",
        "statistic_id": record.get("statistic_id") or "",
        "timezone": record.get("timezone") or "",
        "unit_name": record.get("unit_name") or "",
    }


def _binding_digest(record: dict) -> str:
    return sha256_bytes(canonical(_scientific_projection(record)))


def _row_signature(row: dict) -> dict:
    keys = (
        "approval_status", "date", "exclusion_reason", "qualifier", "record_status",
        "time_series_id", "unit_name", "usgs_last_modified", "value",
    )
    return {key: "" if row.get(key) is None else str(row.get(key)) for key in keys}


def _usgs_body_supports_seal(body: bytes, seal: dict) -> bool:
    """True when the FeatureCollection itself carries the seal's scientific claims."""
    try:
        payload = json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        return False
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list) or not features:
        return False
    years = []
    codes = set()
    statistics = set()
    stations = set()
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            return False
        day = str(properties.get("time") or "")[:4]
        if day.isdigit():
            years.append(int(day))
        codes.add(str(properties.get("parameter_code") or ""))
        statistics.add(str(properties.get("statistic_id") or ""))
        stations.add(str(properties.get("monitoring_location_id") or ""))
    if len(codes) != 1 or len(statistics) != 1 or len(stations) != 1 or not years:
        return False
    code = next(iter(codes))
    statistic = next(iter(statistics))
    station = next(iter(stations))
    if code not in PARAMETER_SPECS or statistic not in STATISTIC_NAMES:
        return False
    try:
        frame = parse_usgs_daily_response(
            body,
            site=station,
            year_min=min(years),
            year_max=max(years),
            expected=((code, statistic),),
            source_url=str(seal.get("source_url") or ""),
            retrieved_utc=str(seal.get("response_completed_utc") or "2026-01-01T00:00:00+00:00"),
        )
        parsed = _quality_from_usgs(body, frame)
    except (EnvironmentRecoveryError, SnapshotError, ValueError, TypeError):
        return False
    measured = list(parsed["measured_dates"])
    seal_rows = [
        _row_signature(row)
        for row in ((seal.get("quality_state") or {}).get("rows") or [])
        if isinstance(row, dict)
    ]
    parsed_rows = [_row_signature(row) for row in parsed["quality_state"]["rows"]]
    if seal_rows != parsed_rows:
        return False
    if [str(item) for item in (seal.get("sensors") or [])] != [str(item) for item in parsed["sensors"]]:
        return False
    if [str(item) for item in (seal.get("measured_dates") or [])] != measured:
        return False
    if (seal.get("observation_start") or "") != (measured[0] if measured else ""):
        return False
    if (seal.get("observation_end") or "") != (measured[-1] if measured else ""):
        return False
    if seal.get("station") != station or seal.get("parameter_code") != code or seal.get("statistic_id") != statistic:
        return False
    if seal.get("unit_name") != _canonical_unit(code):
        return False
    if seal.get("parameter_name") != PARAMETER_SPECS[code]["name"]:
        return False
    if (seal.get("timezone") or "") != "none_daily_calendar_date":
        return False
    if (seal.get("parser_version") or "") != PARSER_VERSION:
        return False
    return True


def _recognized_body_support(body: bytes, seal: dict) -> bool | None:
    """Return True/False for a USGS FeatureCollection, or None for an opaque body."""
    stripped = body.lstrip()
    if not stripped.startswith(b"{") and not stripped.startswith(b"["):
        return None
    try:
        payload = json.loads(body)
    except (UnicodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        return _usgs_body_supports_seal(body, seal)
    return None


def assessed_source_projection(body: bytes, seal: dict) -> tuple[dict | None, str | None]:
    """Project a supported NOAA body and compare it with the seal.

    ``(None, None)`` leaves an opaque body on the digest path. A failure code
    means the body does not support the seal, including when the seal's digest
    was recomputed after the edit.
    """
    projected, failure = project_supported_body(body, seal)
    if projected is None:
        return None, failure
    projected = with_derived_hash(projected, _binding_digest)
    disagreement = projection_disagreement(projected, seal)
    if disagreement:
        return projected, disagreement
    return projected, None


def _payload_mismatch(seal: dict, body: bytes) -> bool:
    """Edited metadata is not evidence. A recognized body must carry the claims."""
    projected, failure = assessed_source_projection(body, seal)
    if failure:
        return True
    if projected is not None:
        stored = seal.get("scientific_binding_sha256") or ""
        if stored and stored != _binding_digest(seal):
            return True
        return False
    support = _recognized_body_support(body, seal)
    if support is False:
        return True
    stored = seal.get("scientific_binding_sha256") or ""
    if support is True:
        if stored and stored != _binding_digest(seal):
            return True
        return False
    # Opaque bytes have no parser output. The seal-time digest is the binding.
    # Deleting it, or editing a bound field without the original digest, fails.
    # A parseable body above still rejects a digest that was recomputed to match
    # an edited value the body does not contain.
    return stored != _binding_digest(seal)


def _agency_reasons(publication, revision, cutoff: datetime) -> tuple[list[str], str]:
    """Classify supplied agency clocks. An empty clock stays unproven."""
    reasons: list[str] = []
    outcome = "unproven"
    saw_parsed = False
    for label, raw in (("publication", publication), ("revision", revision)):
        if raw in (None, ""):
            continue
        kind, instant = classify_timestamp(raw)
        if kind != _PARSED or instant is None:
            outcome = "ambiguous"
            _append(reasons, "ambiguous_agency_timestamp")
            continue
        if instant > cutoff:
            if outcome != "ambiguous":
                outcome = "after_cutoff"
            _append(
                reasons,
                "agency_publication_after_cutoff" if label == "publication" else "agency_revision_after_cutoff",
            )
            continue
        saw_parsed = True
    if outcome == "unproven" and saw_parsed:
        outcome = "at_or_before_cutoff"
    return reasons, outcome


def _chronology_reasons(version: dict, cutoff: datetime) -> tuple[list[str], datetime | None, datetime | None, str]:
    reasons: list[str] = []
    response_kind, response_dt = classify_timestamp(version.get("response_completed_utc"))
    if response_kind == _MISSING:
        _append(reasons, "missing_response_timestamp")
    elif response_kind == _AMBIGUOUS:
        _append(reasons, "ambiguous_timestamp")
    elif response_dt is not None and response_dt > cutoff:
        _append(reasons, "response_completed_after_cutoff")
    recorded = bool(version.get("local_archive_availability_recorded"))
    if recorded:
        archive_kind, archive_dt = classify_timestamp(version.get("local_archive_available_utc"))
    else:
        archive_kind, archive_dt = _MISSING, None
    if (
        response_kind == _PARSED
        and archive_kind == _PARSED
        and response_dt is not None
        and archive_dt is not None
        and archive_dt < response_dt
    ):
        _append(reasons, "contradictory_timestamps")
    if not recorded or archive_kind == _MISSING:
        if recorded and archive_kind == _MISSING:
            _append(reasons, "incomplete_capture")
        _append(reasons, "local_archive_availability_unproven")
    elif archive_kind == _AMBIGUOUS:
        _append(reasons, "ambiguous_timestamp")
    elif archive_dt is not None and archive_dt > cutoff:
        _append(reasons, "local_archive_available_after_cutoff")
    agency, outcome = _agency_reasons(
        version.get("agency_publication_time"),
        version.get("agency_revision_time"),
        cutoff,
    )
    for code in agency:
        _append(reasons, code)
    return reasons, response_dt, archive_dt, outcome


def _blocking_reasons(version: dict, request: InputRequest, cutoff: datetime) -> tuple[list[str], datetime | None, datetime | None, str]:
    reasons: list[str] = []
    if version.get("incomplete"):
        _append(reasons, "incomplete_capture")
    for item in version.get("structural_reasons") or []:
        if item in BINDING_REASONS:
            _append(reasons, item)
    if version.get("hash_mismatch"):
        _append(reasons, "hash_mismatch")
    clock_reasons, response_dt, archive_dt, agency_outcome = _chronology_reasons(version, cutoff)
    for code in clock_reasons:
        _append(reasons, code)
    if version.get("hash_reverified") is False:
        _append(reasons, "source_hash_not_reverified")
    for item in version.get("structural_reasons") or []:
        _append(reasons, item)
    if version.get("identity_conflict"):
        _append(reasons, "capture_identity_conflict")
    unit = version.get("unit_name") or ""
    if not unit:
        _append(reasons, "unit_not_sealed")
    elif unit != request.unit_name:
        _append(reasons, "unit_mismatch")
    zone = version.get("timezone") or ""
    if not zone:
        _append(reasons, "timezone_not_sealed")
    elif zone != request.timezone:
        _append(reasons, "timezone_mismatch")
    name = version.get("parameter_name") or ""
    if not name:
        _append(reasons, "parameter_name_not_sealed")
    elif name != request.parameter_name:
        _append(reasons, "parameter_name_mismatch")
    sensors = list(version.get("sensors") or [])
    if len(sensors) > 1:
        _append(reasons, "mixed_sensor_generation")
    elif request.sensor:
        if not sensors:
            _append(reasons, "sensor_not_sealed")
        elif sensors != [request.sensor]:
            _append(reasons, "sensor_mismatch")
    if not version.get("observation_end"):
        _append(reasons, "missing_observation_time")
    return reasons, response_dt, archive_dt, agency_outcome


def _is_stale(version: dict, cutoff: datetime, max_age: int | None) -> bool:
    if max_age is None:
        return False
    if version.get("observation_time_basis") == "usgs_daily_calendar_date":
        end = date.fromisoformat(version["observation_end"])
        age = (cutoff.astimezone(timezone.utc).date() - end).days
        return age > max_age
    kind, instant = classify_timestamp(version.get("observation_end"))
    if kind != _PARSED or instant is None:
        return True
    return (cutoff - instant).total_seconds() > max_age * 86400


def _legitimate_zero(quality_state: dict | None) -> bool:
    if not quality_state:
        return False
    for row in quality_state.get("rows") or []:
        if row.get("record_status") not in _KEPT:
            continue
        try:
            if float(row.get("value")) == 0.0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _candidate_public(version: dict, reasons: list[str]) -> dict:
    return {
        "hash_reverified": version.get("hash_reverified"),
        "header_date": version.get("header_date") or "",
        "header_last_modified": version.get("header_last_modified") or "",
        "header_last_modified_is_agency_publication_time": False,
        "local_archive_available_utc": version.get("local_archive_available_utc"),
        "local_archive_availability_recorded": bool(version.get("local_archive_availability_recorded")),
        "origin": version.get("origin"),
        "reasons": list(reasons),
        "response_completed_utc": version.get("response_completed_utc") or "",
        "source_label": version.get("source_label"),
        "source_sha256": version.get("source_sha256") or "",
        "synthetic": bool(version.get("synthetic")),
    }


def _matches_request(version: dict, request: InputRequest) -> bool:
    if version.get("family") != request.family or version.get("station") != request.station:
        return False
    if version.get("domain") not in {request.domain, ""}:
        return False
    if version.get("multi_parameter"):
        covered = set(version.get("parameter_codes") or [])
        statistics = set(version.get("statistic_ids") or [])
        return request.parameter_code in covered and request.statistic_id in statistics
    return (
        version.get("parameter_code") == request.parameter_code
        and version.get("statistic_id") == request.statistic_id
    )


def select_inputs(
    versions: list[dict],
    requests: tuple[InputRequest, ...] | list[InputRequest],
    cutoff: datetime,
    *,
    max_observation_age_days: int | None = None,
) -> list[dict]:
    """Choose the latest complete seal at or before ``cutoff`` for each request.

    Versions that fail the archive, hash, identity, unit, or sensor checks are
    reported and are not replaced with a current revised value.
    """
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise SnapshotError("cutoff_timestamp_missing_or_ambiguous")
    cutoff = cutoff.astimezone(timezone.utc)
    versions = [_reverify_indexed_body(version) for version in versions]
    decisions = []
    for request in requests:
        evaluated = []
        for version in versions:
            if not _matches_request(version, request):
                continue
            reasons, response_dt, archive_dt, agency_outcome = _blocking_reasons(version, request, cutoff)
            evaluated.append({
                "agency_outcome": agency_outcome,
                "archive_dt": archive_dt,
                "reasons": reasons,
                "response_dt": response_dt,
                "version": version,
            })
        evaluated.sort(key=lambda item: (
            item["version"].get("source_label") or "",
            item["version"].get("source_sha256") or "",
        ))
        eligible = [item for item in evaluated if not item["reasons"]]
        decision = {
            "agency_publication_time": None,
            "agency_publication_time_used": False,
            "agency_timestamp_outcome": "unproven",
            "approved_for_training": False,
            "candidates": [_candidate_public(item["version"], item["reasons"]) for item in evaluated],
            "cutoff": cutoff.isoformat(),
            "domain": request.domain,
            "family": request.family,
            "forecast_time_availability_verified": False,
            "legitimate_zero": False,
            "local_archive_availability_verified": False,
            "parameter_code": request.parameter_code,
            "parameter_name": request.parameter_name,
            "reason": "missing_capture",
            "reasons": ["missing_capture"],
            "selected": None,
            "sensor": request.sensor,
            "station": request.station,
            "statistic_id": request.statistic_id,
            "statistic_name": request.statistic_name,
            "status": "missing",
            "timezone": request.timezone,
            "unit_name": request.unit_name,
            "usable_for_forecast_input": False,
        }
        if not evaluated:
            decisions.append(decision)
            continue
        if eligible:
            latest = max(item["archive_dt"] for item in eligible)
            winners = [item for item in eligible if item["archive_dt"] == latest]
            distinct = {(item["version"].get("source_sha256"), item["version"].get("derived_input_sha256")) for item in winners}
            if len(distinct) > 1:
                decision["status"] = "conflicted"
                decision["reason"] = "conflicted_duplicate"
                decision["reasons"] = ["conflicted_duplicate"]
                decisions.append(decision)
                continue
            newer_blocked = [
                item for item in evaluated
                if item["reasons"] and item["archive_dt"] is not None and latest < item["archive_dt"] <= cutoff
            ]
            if newer_blocked:
                summary: list[str] = []
                for item in sorted(newer_blocked, key=lambda row: row["archive_dt"]):
                    for code in item["reasons"]:
                        _append(summary, code)
                _append(summary, "older_version_selected_newer_ineligible")
                decision["status"] = "unavailable"
                decision["reason"] = "older_version_selected_newer_ineligible"
                decision["reasons"] = summary
                decision["agency_timestamp_outcome"] = _explicit_agency_outcome(newer_blocked)
                decisions.append(decision)
                continue
            chosen_row = winners[0]
            chosen = chosen_row["version"]
            stale = _is_stale(chosen, cutoff, max_observation_age_days)
            quality = chosen.get("quality_state")
            decision["status"] = "stale" if stale else "selected"
            decision["reason"] = "stale_observation" if stale else "selected"
            decision["reasons"] = [decision["reason"]]
            decision["legitimate_zero"] = _legitimate_zero(quality)
            decision["local_archive_availability_verified"] = True
            decision["agency_publication_time"] = chosen.get("agency_publication_time")
            decision["agency_timestamp_outcome"] = chosen_row["agency_outcome"]
            decision["selected"] = _selected_public(chosen)
            decision["usable_for_forecast_input"] = not stale
            if chosen.get("_body_path"):
                decision["_body_path"] = chosen["_body_path"]
            decisions.append(decision)
            continue
        primary = min(evaluated, key=_candidate_rank)
        decision["status"] = "unavailable"
        decision["reason"] = primary["reasons"][0]
        decision["reasons"] = list(primary["reasons"])
        decision["agency_timestamp_outcome"] = primary["agency_outcome"]
        decisions.append(decision)
    return decisions


def _explicit_agency_outcome(items: list[dict]) -> str:
    outcomes = [item.get("agency_outcome") or "unproven" for item in items]
    if "ambiguous" in outcomes:
        return "ambiguous"
    if "after_cutoff" in outcomes:
        return "after_cutoff"
    if "at_or_before_cutoff" in outcomes:
        return "at_or_before_cutoff"
    return "unproven"


def _clock_view(seal: dict) -> dict:
    return {
        "agency_publication_time": seal.get("agency_publication_time"),
        "agency_revision_time": seal.get("agency_revision_time"),
        "local_archive_availability_recorded": bool(seal.get("local_archive_availability_recorded")),
        "local_archive_available_utc": seal.get("local_archive_available_utc"),
        "response_completed_utc": seal.get("response_completed_utc") or "",
    }


def _refresh_clocks(version: dict, seal: dict) -> dict:
    revised = dict(version)
    revised.update(_clock_view(seal))
    return revised


def _reverify_indexed_body(version: dict) -> dict:
    """Read the body again and drop the indexed payload if those bytes moved.

    A second hash of a different read is not accepted as the indexed payload.
    Clock fields are refreshed from the seal so a rewritten archive time is
    judged again. Scientific values are not replaced from that rewrite.
    """
    path = version.get("_body_path")
    if not path:
        return version
    body_path = Path(path)
    payload, digest, consistent = _verified_body(body_path)
    indexed = version.get("_verified_sha256") or ""
    recorded = version.get("source_sha256") or ""
    seal_path = body_path.parent / "seal.json"
    seal = _load_json(seal_path) if seal_path.is_file() else None
    revised = _refresh_clocks(version, seal) if seal is not None else dict(version)
    body_ok = consistent and payload is not None and bool(indexed) and digest == indexed and (not recorded or digest == recorded)
    binding_ok = (
        seal is not None
        and payload is not None
        and not _payload_mismatch(seal, payload)
        and _binding_digest(seal) == _binding_digest(version)
    )
    if not body_ok or not binding_ok:
        revised["hash_mismatch"] = True
        revised["hash_reverified"] = False
        revised["quality_state"] = None
        revised["_verified_sha256"] = digest or ""
        return revised
    revised["hash_reverified"] = True
    revised["_verified_sha256"] = digest
    return revised


# Earlier entries fail sooner. The reported reason is the candidate that got
# furthest, so a capture retrieved before the cutoff but lacking an archive
# time is not hidden behind a later download.
_REASON_DEPTH = {
    "incomplete_capture": 0,
    "hash_mismatch": 1,
    "missing_response_timestamp": 2,
    "ambiguous_timestamp": 3,
    "response_completed_after_cutoff": 4,
    "local_archive_availability_unproven": 5,
    "local_archive_available_after_cutoff": 6,
    "source_hash_not_reverified": 7,
    "statistic_not_sealed_separately": 8,
    "capture_identity_conflict": 9,
    "not_a_single_series_capture": 10,
    "unit_mismatch": 11,
    "unit_not_sealed": 12,
    "timezone_mismatch": 13,
    "timezone_not_sealed": 14,
    "parameter_name_mismatch": 15,
    "parameter_name_not_sealed": 16,
    "mixed_sensor_generation": 17,
    "sensor_mismatch": 18,
    "sensor_not_sealed": 19,
    "missing_observation_time": 20,
    "contradictory_timestamps": 21,
    "ambiguous_agency_timestamp": 22,
    "agency_publication_after_cutoff": 23,
    "agency_revision_after_cutoff": 24,
}
for _binding_code in BINDING_REASONS:
    _REASON_DEPTH.setdefault(_binding_code, 1)


def _candidate_rank(item: dict):
    reasons = item["reasons"]
    depth = _REASON_DEPTH.get(reasons[0], -1) if reasons else 999
    response = item["response_dt"] or datetime.min.replace(tzinfo=timezone.utc)
    return (-depth, -response.timestamp(), item["version"].get("source_label") or "")


def _selected_public(version: dict) -> dict:
    return {
        "agency_publication_time": version.get("agency_publication_time"),
        "agency_revision_time": version.get("agency_revision_time"),
        "derived_input_sha256": version.get("derived_input_sha256"),
        "header_date": version.get("header_date") or "",
        "header_last_modified": version.get("header_last_modified") or "",
        "header_last_modified_is_agency_publication_time": False,
        "local_archive_available_utc": version.get("local_archive_available_utc"),
        "measured_dates": list(version.get("measured_dates") or []),
        "observation_end": version.get("observation_end"),
        "observation_start": version.get("observation_start"),
        "observation_time_basis": version.get("observation_time_basis"),
        "origin": version.get("origin"),
        "parser_version": version.get("parser_version"),
        "quality_state": json.loads(json.dumps(version.get("quality_state"))),
        "request_started_utc": None,
        "request_start_recorded": False,
        "response_completed_utc": version.get("response_completed_utc"),
        "sensors": list(version.get("sensors") or []),
        "source_label": version.get("source_label"),
        "source_sha256": version.get("source_sha256"),
        "source_url": version.get("source_url") or "",
        "synthetic": bool(version.get("synthetic")),
        "usgs_last_modified_is_agency_publication_time": False,
    }


def _empty_version(**kwargs) -> dict:
    base = {
        "agency_publication_time": None,
        "agency_revision_time": None,
        "derived_input_sha256": "",
        "domain": "",
        "family": "",
        "hash_mismatch": False,
        "hash_reverified": True,
        "header_date": "",
        "header_last_modified": "",
        "identity_conflict": False,
        "incomplete": False,
        "local_archive_availability_recorded": False,
        "local_archive_available_utc": None,
        "measured_dates": [],
        "multi_parameter": False,
        "observation_end": "",
        "observation_start": "",
        "observation_time_basis": "",
        "origin": "",
        "parameter_code": "",
        "parameter_codes": [],
        "parameter_name": "",
        "parser_version": "",
        "quality_state": None,
        "response_completed_utc": "",
        "sensors": [],
        "source_label": "",
        "source_sha256": "",
        "source_url": "",
        "station": "",
        "statistic_id": "",
        "statistic_ids": [],
        "statistic_name": "",
        "structural_reasons": [],
        "synthetic": False,
        "timezone": "",
        "unit_name": "",
    }
    base.update(kwargs)
    return base


def _load_json(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _capture_id(identity: dict) -> str:
    return sha256_bytes(canonical(identity))


def _seal_identity(seal: dict) -> dict:
    return {
        "local_archive_available_utc": seal.get("local_archive_available_utc"),
        "parameter_code": seal.get("parameter_code"),
        "response_completed_utc": seal.get("response_completed_utc"),
        "source_sha256": seal.get("source_sha256"),
        "station": seal.get("station"),
        "statistic_id": seal.get("statistic_id"),
        "synthetic": bool(seal.get("synthetic")),
    }


def index_staging(staging: Path) -> list[dict]:
    root = Path(staging)
    versions = []
    captures = root / "captures"
    if not captures.is_dir():
        return versions
    for partial in sorted(captures.glob(".partial-*")):
        versions.append(_empty_version(
            incomplete=True,
            origin="interrupted_partial",
            source_label=f"partial:{partial.name}",
            structural_reasons=["incomplete_capture"],
        ))
    for directory in sorted(item for item in captures.iterdir() if item.is_dir() and not item.name.startswith(".")):
        versions.append(_version_from_capture_dir(directory))
    return versions


def _ingestion_clock_reasons(seal: dict) -> list[str]:
    """Reject impossible clocks before a cutoff is known.

    An empty agency time stays unproven. A supplied agency time that is naive
    or unreadable is ambiguous here. Whether an aware agency time is after the
    cutoff is decided at selection, because this function has no cutoff.
    """
    reasons: list[str] = []
    response_kind, response_dt = classify_timestamp(seal.get("response_completed_utc"))
    if response_kind == _MISSING:
        _append(reasons, "missing_response_timestamp")
    elif response_kind == _AMBIGUOUS:
        _append(reasons, "ambiguous_timestamp")
    recorded = bool(seal.get("local_archive_availability_recorded"))
    if recorded:
        archive_kind, archive_dt = classify_timestamp(seal.get("local_archive_available_utc"))
        if archive_kind == _AMBIGUOUS:
            _append(reasons, "ambiguous_timestamp")
        elif archive_kind == _MISSING:
            _append(reasons, "incomplete_capture")
        if (
            response_kind == _PARSED
            and archive_kind == _PARSED
            and response_dt is not None
            and archive_dt is not None
            and archive_dt < response_dt
        ):
            _append(reasons, "contradictory_timestamps")
    for raw in (seal.get("agency_publication_time"), seal.get("agency_revision_time")):
        if raw in (None, ""):
            continue
        kind, _instant = classify_timestamp(raw)
        if kind != _PARSED:
            _append(reasons, "ambiguous_agency_timestamp")
    return reasons


def _version_from_capture_dir(directory: Path) -> dict:
    seal_path = directory / "seal.json"
    body_path = directory / "body.bin"
    label = f"sealed:{directory.name}"
    seal = _load_json(seal_path) if seal_path.is_file() else None
    if seal is None or seal.get("schema") != SEAL_SCHEMA or not body_path.is_file():
        identified = seal if isinstance(seal, dict) else {}
        return _empty_version(
            domain=identified.get("domain") or "",
            family=identified.get("family") or "",
            incomplete=True,
            origin="sealed",
            parameter_code=identified.get("parameter_code") or "",
            parameter_name=identified.get("parameter_name") or "",
            source_label=label,
            station=identified.get("station") or "",
            statistic_id=identified.get("statistic_id") or "",
            statistic_name=identified.get("statistic_name") or "",
        )
    payload, actual, consistent = _verified_body(body_path)
    if not consistent or payload is None:
        return _empty_version(
            domain=seal.get("domain") or "",
            family=seal.get("family") or "",
            hash_mismatch=True,
            hash_reverified=False,
            origin="sealed_synthetic" if seal.get("synthetic") else "sealed",
            parameter_code=seal.get("parameter_code") or "",
            parameter_name=seal.get("parameter_name") or "",
            source_label=label,
            source_sha256=seal.get("source_sha256") or "",
            station=seal.get("station") or "",
            statistic_id=seal.get("statistic_id") or "",
            statistic_name=seal.get("statistic_name") or "",
            structural_reasons=["source_hash_not_reverified"],
            _body_path=str(body_path),
            _verified_sha256="",
        )
    quality = seal.get("quality_state")
    derived = sha256_bytes(canonical(quality)) if isinstance(quality, dict) else ""
    identity = _seal_identity(seal)
    _projected, binding_failure = assessed_source_projection(payload, seal)
    hash_mismatch = (
        actual != seal.get("source_sha256")
        or derived != seal.get("derived_input_sha256")
        or _payload_mismatch(seal, payload)
    )
    identity_broken = seal.get("capture_id") != _capture_id(identity) or directory.name != seal.get("capture_id")
    sensors = seal.get("sensors") if isinstance(seal.get("sensors"), list) else []
    measured = seal.get("measured_dates") if isinstance(seal.get("measured_dates"), list) else []
    structural: list[str] = ["statistic_not_sealed_separately"] if seal.get("multi_parameter") else []
    if binding_failure:
        _append(structural, binding_failure)
    for code in _ingestion_clock_reasons(seal):
        _append(structural, code)
    return _empty_version(
        agency_publication_time=seal.get("agency_publication_time"),
        agency_revision_time=seal.get("agency_revision_time"),
        derived_input_sha256="" if hash_mismatch else derived,
        domain=seal.get("domain") or "",
        family=seal.get("family") or "",
        hash_mismatch=hash_mismatch,
        hash_reverified=True,
        header_date=seal.get("header_date") or "",
        header_last_modified=seal.get("header_last_modified") or "",
        incomplete=identity_broken,
        local_archive_availability_recorded=bool(seal.get("local_archive_availability_recorded")),
        local_archive_available_utc=seal.get("local_archive_available_utc"),
        measured_dates=[str(item) for item in measured],
        observation_end=seal.get("observation_end") or "",
        observation_start=seal.get("observation_start") or "",
        observation_time_basis=seal.get("observation_time_basis") or "",
        origin="sealed_synthetic" if seal.get("synthetic") else "sealed",
        parameter_code=seal.get("parameter_code") or "",
        parameter_name=seal.get("parameter_name") or "",
        parser_version=seal.get("parser_version") or "",
        quality_state=None if hash_mismatch or identity_broken else quality,
        response_completed_utc=seal.get("response_completed_utc") or "",
        sensors=[str(item) for item in sensors],
        source_label=label,
        source_sha256=seal.get("source_sha256") or "",
        source_url=seal.get("source_url") or "",
        station=seal.get("station") or "",
        statistic_id=seal.get("statistic_id") or "",
        statistic_name=seal.get("statistic_name") or "",
        structural_reasons=structural,
        synthetic=bool(seal.get("synthetic")),
        timezone=seal.get("timezone") or "",
        unit_name=seal.get("unit_name") or "",
        multi_parameter=bool(seal.get("multi_parameter")),
        _body_path=str(body_path),
        _verified_sha256=actual,
    )


def seal_version(
    staging: Path,
    *,
    body: bytes,
    family: str,
    domain: str,
    station: str,
    parameter_code: str,
    parameter_name: str,
    statistic_id: str,
    statistic_name: str,
    unit_name: str,
    timezone_name: str,
    sensors: list[str],
    quality_state: dict,
    response_completed_utc: str,
    source_url: str,
    observation_start: str,
    observation_end: str,
    measured_dates: list[str],
    observation_time_basis: str,
    parser_version: str,
    clock: _UtcClock,
    synthetic: bool,
    header_date: str = "",
    header_last_modified: str = "",
    agency_publication_time: str | None = None,
    agency_revision_time: str | None = None,
    source_binding: dict | None = None,
) -> dict:
    """Seal one complete capture. A matching body is returned unchanged.

    ``clock`` is the local archive clock. The CLI does not expose it. Synthetic
    tests may pass a fixed aware clock. A clock earlier than response completion
    is refused.
    """
    response_kind, response_dt = classify_timestamp(response_completed_utc)
    if response_kind != _PARSED or response_dt is None:
        raise SnapshotError("response_timestamp_missing_or_ambiguous")
    if agency_publication_time not in {None, ""}:
        kind, _instant = classify_timestamp(agency_publication_time)
        if kind != _PARSED:
            # Keep the supplied token, but do not treat it as an instant.
            pass
    source_sha = sha256_bytes(body)
    derived = sha256_bytes(canonical(quality_state))
    existing = _find_matching_seal(
        Path(staging),
        source_sha=source_sha,
        station=station,
        parameter_code=parameter_code,
        statistic_id=statistic_id,
        derived=derived,
        synthetic=synthetic,
    )
    if existing is not None:
        existing["action"] = "unchanged"
        return existing
    archive_dt = clock.instant()
    if archive_dt < response_dt:
        raise SnapshotError("refusing_to_backdate_archive_seal")
    identity = {
        "local_archive_available_utc": archive_dt.isoformat(),
        "parameter_code": parameter_code,
        "response_completed_utc": response_dt.isoformat(),
        "source_sha256": source_sha,
        "station": station,
        "statistic_id": statistic_id,
        "synthetic": bool(synthetic),
    }
    capture_id = _capture_id(identity)
    seal = {
        "agency_publication_time": agency_publication_time or None,
        "agency_revision_time": agency_revision_time or None,
        "approved_for_training": False,
        "capture_id": capture_id,
        "derived_input_sha256": derived,
        "domain": domain,
        "family": family,
        "forecast_time_availability_verified": False,
        "header_date": header_date,
        "header_last_modified": header_last_modified,
        "header_last_modified_is_agency_publication_time": False,
        "local_archive_availability_recorded": True,
        "local_archive_available_utc": archive_dt.isoformat(),
        "measured_dates": list(measured_dates),
        "multi_parameter": False,
        "observation_end": observation_end,
        "observation_start": observation_start,
        "observation_time_basis": observation_time_basis,
        "parameter_code": parameter_code,
        "parameter_name": parameter_name,
        "parser_version": parser_version,
        "quality_state": quality_state,
        "request_start_recorded": False,
        "request_started_utc": None,
        "response_completed_utc": response_dt.isoformat(),
        "schema": SEAL_SCHEMA,
        "sensors": list(sensors),
        "snapshot_version": SNAPSHOT_VERSION,
        "source_bytes": len(body),
        "source_sha256": source_sha,
        "source_url": source_url,
        "station": station,
        "statistic_id": statistic_id,
        "statistic_name": statistic_name,
        "synthetic": bool(synthetic),
        "timezone": timezone_name,
        "unit_name": unit_name,
        "usgs_last_modified_is_agency_publication_time": False,
    }
    if source_binding is not None:
        seal["source_binding"] = source_binding
    seal["seal_contract"] = BINDING_CONTRACT
    seal["scientific_binding_sha256"] = _binding_digest(seal)
    dest = Path(staging) / "captures" / capture_id
    # Body bytes use the shared no-replace helper inside the private partial
    # directory. Publication of the directory itself is the atomic rename.
    partial_parent = dest.parent
    partial_parent.mkdir(parents=True, exist_ok=True)
    partial = partial_parent / f".partial-{os.getpid()}-{uuid.uuid4().hex}"
    partial.mkdir()
    try:
        written = write_versioned(partial / "body.bin", body)
        if written["action"] != "created" or written["sha256"] != source_sha:
            raise SnapshotError("capture_body_was_not_created")
        sealed = write_versioned(partial / "seal.json", dumps(seal))
        if sealed["action"] != "created":
            raise SnapshotError("capture_seal_was_not_created")
        _fsync_dir(partial)
        try:
            os.rename(partial, dest)
        except (FileExistsError, OSError) as exc:
            if isinstance(exc, OSError) and not isinstance(exc, FileExistsError) and exc.errno != errno.ENOTEMPTY:
                raise
            shutil.rmtree(partial, ignore_errors=True)
            raced = _find_matching_seal(
                Path(staging),
                source_sha=source_sha,
                station=station,
                parameter_code=parameter_code,
                statistic_id=statistic_id,
                derived=derived,
                synthetic=synthetic,
            )
            if raced is None:
                raise SnapshotError("concurrent_seal_conflicted") from exc
            raced["action"] = "unchanged"
            return raced
    except Exception:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        raise
    seal["action"] = "created"
    return seal


def _find_matching_seal(
    staging: Path,
    *,
    source_sha: str,
    station: str,
    parameter_code: str,
    statistic_id: str,
    derived: str,
    synthetic: bool,
) -> dict | None:
    captures = Path(staging) / "captures"
    if not captures.is_dir():
        return None
    found = None
    for directory in sorted(item for item in captures.iterdir() if item.is_dir() and not item.name.startswith(".")):
        version = _version_from_capture_dir(directory)
        if version.get("incomplete") or version.get("hash_mismatch"):
            continue
        if version.get("source_sha256") != source_sha:
            continue
        if version.get("station") != station or version.get("parameter_code") != parameter_code:
            continue
        if version.get("statistic_id") != statistic_id or bool(version.get("synthetic")) != bool(synthetic):
            continue
        if version.get("derived_input_sha256") != derived:
            raise SnapshotError("sealed_quality_conflicts_with_existing_body")
        seal = _load_json(directory / "seal.json")
        if seal is None:
            continue
        found = seal
    return found


def seal_current_usgs_discharge_week(
    staging: Path,
    *,
    clock: _UtcClock | None = None,
    read_once=None,
    pause=None,
) -> dict:
    """Seal USGS-14246900 daily-mean discharge for 2026-11-01 through 2026-11-07.

    A complete seal of this request is reused and not downloaded again. Passing
    ``clock`` or ``read_once`` marks the seal synthetic. The CLI passes neither.
    """
    import time

    synthetic = clock is not None or read_once is not None
    url = usgs_daily_url(
        parameter_code="00060",
        statistic_id="00003",
        start=WEEK_START,
        end=WEEK_END,
    )
    existing = _find_week_seal(Path(staging), url=url, synthetic=synthetic)
    if existing is not None:
        existing["action"] = "unchanged"
        return existing
    clock = clock or _UtcClock()
    result = public_fetch(
        url,
        read_once=read_once,
        pause=pause or time.sleep,
        clock=clock,
        attempts=3,
        timeout=45,
        max_bytes=2_000_000,
    )
    if result.http_status != 200 or result.error:
        raise SnapshotError(f"usgs_week_fetch_failed: {result.error or result.http_status}")
    try:
        frame = parse_usgs_daily_response(
            result.body,
            site=USGS_SITE,
            year_min=2026,
            year_max=2026,
            expected=(("00060", "00003"),),
            source_url=url,
            retrieved_utc=result.retrieved_utc,
        )
    except EnvironmentRecoveryError as exc:
        raise SnapshotError(str(exc)) from exc
    parsed = _quality_from_usgs(result.body, frame)
    rows = parsed["quality_state"]["rows"]
    for row in rows:
        if row["date"] and not (WEEK_START <= row["date"] <= WEEK_END):
            raise SnapshotError("usgs_row_outside_requested_week")
    measured = parsed["measured_dates"]
    if not measured:
        raise SnapshotError("current_usgs_week_has_no_measurements")
    if len(set(parsed["sensors"])) > 1:
        raise SnapshotError("mixed_sensor_generation")
    response_kind, response_dt = classify_timestamp(result.retrieved_utc)
    if response_kind != _PARSED or response_dt is None:
        raise SnapshotError("response_timestamp_missing_or_ambiguous")
    return seal_version(
        staging,
        body=result.body,
        family="usgs",
        domain="river",
        station=USGS_SITE,
        parameter_code="00060",
        parameter_name=PARAMETER_SPECS["00060"]["name"],
        statistic_id="00003",
        statistic_name=STATISTIC_NAMES["00003"],
        unit_name=_canonical_unit("00060"),
        timezone_name="none_daily_calendar_date",
        sensors=parsed["sensors"],
        quality_state=parsed["quality_state"],
        response_completed_utc=response_dt.isoformat(),
        source_url=url,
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


def _find_week_seal(staging: Path, *, url: str, synthetic: bool) -> dict | None:
    captures = Path(staging) / "captures"
    if not captures.is_dir():
        return None
    found = None
    for directory in sorted(item for item in captures.iterdir() if item.is_dir() and not item.name.startswith(".")):
        version = _version_from_capture_dir(directory)
        if version.get("incomplete") or version.get("hash_mismatch") or version.get("synthetic") != synthetic:
            continue
        if version.get("source_url") != url or version.get("parameter_code") != "00060":
            continue
        if version.get("statistic_id") != "00003" or version.get("station") != USGS_SITE:
            continue
        seal = _load_json(directory / "seal.json")
        if seal is not None:
            found = seal
    return found


def _query_values(url: str, name: str) -> list[str]:
    parsed = parse_qs(urlparse(url).query)
    values = []
    for item in parsed.get(name) or []:
        values.extend(part for part in str(item).split(",") if part)
    return values


def index_recovery(recovery_dir: Path) -> tuple[list[dict], list[dict], list[str]]:
    root = Path(recovery_dir)
    versions: list[dict] = []
    absences: list[dict] = []
    notes: list[str] = []
    raw_dir = root / "raw"
    if raw_dir.is_dir():
        for meta_path in sorted(raw_dir.glob("*.meta.json")):
            meta = _load_json(meta_path)
            key = meta_path.name[: -len(".bin.meta.json")] if meta_path.name.endswith(".bin.meta.json") else meta_path.stem
            if meta is None:
                versions.append(_empty_version(incomplete=True, origin="recovery_sidecar", source_label=f"recovery:{key}"))
                continue
            versions.extend(_versions_from_recovery_meta(meta_path, meta, key))
    marker_dir = root / "markers"
    if marker_dir.is_dir():
        for marker_path in sorted(marker_dir.glob("*.json")):
            marker = _load_json(marker_path) or {}
            absences.append({
                "http_status": marker.get("http_status"),
                "key": marker.get("key") or marker_path.stem,
                "note": "http_404_is_not_proof_the_observation_never_existed",
                "response_completed_utc": marker.get("retrieved_utc") or "",
                "status": marker.get("status") or "",
            })
    return versions, absences, notes


def _versions_from_recovery_meta(meta_path: Path, meta: dict, key: str) -> list[dict]:
    label = f"recovery:{key}"
    body = Path(str(meta_path)[: -len(".meta.json")]) if str(meta_path).endswith(".meta.json") else None
    incomplete = body is None or not body.is_file() or int(meta.get("http_status") or 0) != 200
    actual = ""
    hash_mismatch = False
    if body is not None and body.is_file():
        actual = sha256_file(body)
        hash_mismatch = actual != meta.get("sha256")
    usgs = _usgs_key(key)
    if usgs is not None:
        code, statistic = usgs
        identity_conflict = _usgs_url_conflict(meta.get("url") or "", code, statistic)
        return [_empty_version(
            domain="river",
            family="usgs",
            hash_mismatch=hash_mismatch,
            hash_reverified=not incomplete,
            header_date=meta.get("header_date") or "",
            header_last_modified=meta.get("header_last_modified") or "",
            identity_conflict=identity_conflict,
            incomplete=incomplete and not hash_mismatch,
            origin="recovery_sidecar",
            parameter_code=code,
            parameter_name=PARAMETER_SPECS[code]["name"],
            parser_version=meta.get("parser_version") or "",
            response_completed_utc=meta.get("retrieved_utc") or "",
            source_label=label,
            source_sha256=meta.get("sha256") or actual,
            source_url=meta.get("url") or "",
            station=USGS_SITE,
            statistic_id=statistic,
            statistic_name=STATISTIC_NAMES[statistic],
        )]
    ndbc = _ndbc_key(key)
    if ndbc is not None:
        station, _when = ndbc
        return [_empty_version(
            domain="offshore",
            family="ndbc",
            hash_mismatch=hash_mismatch,
            hash_reverified=not incomplete,
            header_date=meta.get("header_date") or "",
            header_last_modified=meta.get("header_last_modified") or "",
            incomplete=incomplete and not hash_mismatch,
            multi_parameter=True,
            origin="recovery_sidecar",
            parameter_codes=["WTMP", "WSPD", "WVHT"],
            response_completed_utc=meta.get("retrieved_utc") or "",
            source_label=label,
            source_sha256=meta.get("sha256") or actual,
            source_url=meta.get("url") or "",
            station=station,
            statistic_ids=["hourly"],
            structural_reasons=["statistic_not_sealed_separately"],
        )]
    return [_empty_version(
        incomplete=True,
        origin="recovery_sidecar",
        source_label=label,
        structural_reasons=["not_a_single_series_capture"],
        response_completed_utc=meta.get("retrieved_utc") or "",
        source_sha256=meta.get("sha256") or "",
    )]


def _usgs_key(key: str) -> tuple[str, str] | None:
    parts = key.split("_")
    if len(parts) < 5 or parts[0] != "usgs" or parts[1] != "14246900":
        return None
    code, statistic = parts[2], parts[3]
    if code not in PARAMETER_SPECS or statistic not in STATISTIC_NAMES:
        return None
    return code, statistic


def _ndbc_key(key: str) -> tuple[str, str] | None:
    parts = key.split("_")
    if len(parts) < 3 or parts[0] != "ndbc" or parts[1] not in {"46029", "46243"}:
        return None
    if parts[2] == "realtime2" and len(parts) >= 4 and parts[3].isdigit():
        return parts[1], parts[3]
    if len(parts) >= 4 and parts[2].isdigit() and parts[3] in _NDBC_MONTHS:
        return parts[1], parts[2]
    return None


def _usgs_url_conflict(url: str, code: str, statistic: str) -> bool:
    if not url:
        return False
    sites = _query_values(url, "monitoring_location_id")
    codes = _query_values(url, "parameter_code")
    statistics = _query_values(url, "statistic_id")
    if sites and sites != [USGS_SITE]:
        return True
    if codes and codes != [code]:
        return True
    if statistics and statistics != [statistic]:
        return True
    return False


def index_estuary(estuary_dir: Path) -> list[dict]:
    hourly = Path(estuary_dir) / "hourly"
    if not hourly.is_dir():
        return []
    versions = []
    for meta_path in sorted(hourly.glob("*.json.meta.json")):
        key = meta_path.name[: -len(".meta.json")]
        meta = _load_json(meta_path)
        label = f"estuary:{key}"
        if meta is None:
            versions.append(_empty_version(incomplete=True, origin="estuary_sidecar", source_label=label, family="coops"))
            continue
        body = meta_path.parent / key
        body_exists = body.is_file()
        actual = sha256_file(body) if body_exists else ""
        recorded_sha = meta.get("sha256") or ""
        hash_mismatch = body_exists and actual != recorded_sha
        http_ok = int(meta.get("http_status") or 0) == 200
        product = meta.get("product") or ""
        interval = meta.get("interval") or ""
        structural = []
        if product != "water_temperature" or interval != "h":
            structural.append("not_a_single_series_capture")
        versions.append(_empty_version(
            domain="estuary",
            family="coops",
            hash_mismatch=hash_mismatch,
            hash_reverified=body_exists,
            header_date=meta.get("date_header") or "",
            incomplete=(not body_exists or not http_ok) and not hash_mismatch,
            origin="estuary_sidecar",
            parameter_code="water_temperature" if product == "water_temperature" else "",
            parameter_name="estuary_water_temperature" if product == "water_temperature" else "",
            response_completed_utc=meta.get("retrieved_utc") or "",
            source_label=label,
            source_sha256=meta.get("sha256") or actual,
            source_url=meta.get("url") or "",
            station=str(meta.get("station") or ""),
            statistic_id="hourly" if interval == "h" else "",
            statistic_name="hourly" if interval == "h" else "",
            structural_reasons=structural,
            timezone=str(meta.get("time_zone") or ""),
            unit_name="degrees_celsius" if meta.get("requested_units") == "metric" else "",
        ))
    return versions


def index_pinned(pinned_dir: Path) -> list[dict]:
    root = Path(pinned_dir)
    if not root.is_dir():
        return []
    versions = []
    for path in sorted(root.glob("environment_*_audit.json")):
        audit = _load_json(path)
        if audit is None:
            versions.append(_empty_version(
                incomplete=True,
                origin="pinned_audit",
                source_label=f"pinned:{path.name}",
            ))
            continue
        retrieved = audit.get("retrieved_utc") or ""
        sources = audit.get("sources") if isinstance(audit.get("sources"), dict) else {}
        for name, source in sorted(sources.items()):
            if not isinstance(source, dict):
                continue
            versions.extend(_versions_from_pinned_source(
                label=f"pinned:{audit.get('year')}:{name}",
                retrieved=retrieved,
                source=source,
                name=name,
            ))
    return versions


def _versions_from_pinned_source(*, label: str, retrieved: str, source: dict, name: str) -> list[dict]:
    url = source.get("url") or ""
    recorded_sha = source.get("sha256") or ""
    common = dict(
        hash_reverified=False,
        origin="pinned_audit",
        response_completed_utc=retrieved,
        source_label=label,
        source_sha256=recorded_sha,
        source_url=url,
    )
    if name.startswith("ndbc_") or "ndbc.noaa.gov" in url:
        station = str(source.get("station") or "")
        if not station and name.startswith("ndbc_"):
            station = name.split("_")[1]
        return [_empty_version(
            domain="offshore",
            family="ndbc",
            multi_parameter=True,
            parameter_codes=["WTMP", "WSPD", "WVHT"],
            station=station,
            statistic_ids=["hourly"],
            structural_reasons=["statistic_not_sealed_separately"],
            **common,
        )]
    if "waterdata.usgs.gov" in url or name.startswith("usgs"):
        codes = _query_values(url, "parameter_code") or ["00060", "00010", "63680"]
        statistics = _query_values(url, "statistic_id") or ["00003"]
        structural = ["statistic_not_sealed_separately"] if len(codes) > 1 or len(statistics) > 1 else []
        return [_empty_version(
            domain="river",
            family="usgs",
            multi_parameter=True,
            parameter_codes=codes,
            station=USGS_SITE,
            statistic_ids=statistics,
            structural_reasons=structural,
            **common,
        )]
    return []


def index_sources(
    *,
    staging: Path,
    recovery_dir: Path | None = None,
    estuary_dir: Path | None = None,
    pinned_dir: Path | None = None,
) -> dict:
    versions = index_staging(staging)
    absences: list[dict] = []
    if recovery_dir is not None:
        recovered, absences, _notes = index_recovery(recovery_dir)
        versions.extend(recovered)
    if estuary_dir is not None:
        versions.extend(index_estuary(estuary_dir))
    if pinned_dir is not None:
        versions.extend(index_pinned(pinned_dir))
    return {
        "absence_markers": absences,
        "versions": versions,
    }


def build_manifest(
    decisions: list[dict],
    *,
    cutoff: datetime,
    requests: tuple[InputRequest, ...] | list[InputRequest],
    label: str,
    max_observation_age_days: int | None,
    absence_markers: list[dict],
) -> dict:
    return {
        "absence_marker_count": len(absence_markers),
        "absence_marker_note": "http_404_is_not_proof_the_observation_never_existed",
        "approved_for_modeling": False,
        "approved_for_training": False,
        "catch_outcomes_attached": False,
        "cutoff": cutoff.astimezone(timezone.utc).isoformat(),
        "forecast_time_availability_verified": False,
        "inputs": decisions,
        "label": label,
        "local_hashes_are_remote_tamper_proof_storage": False,
        "max_observation_age_days": max_observation_age_days,
        "model_inference_called": False,
        "requests": [item.identity() for item in requests],
        "schema": MANIFEST_SCHEMA,
        "snapshot_version": SNAPSHOT_VERSION,
        "stations_spliced": False,
        "values_filled": False,
    }


def snapshot_files(manifest: dict) -> dict[str, bytes]:
    body = dumps(manifest)
    seal = dumps({
        "local_hashes_are_remote_tamper_proof_storage": False,
        "manifest_sha256": sha256_bytes(body),
        "schema": RUN_SEAL_SCHEMA,
        "snapshot_version": SNAPSHOT_VERSION,
    })
    return {"manifest.json": body, "seal.json": seal}


def run_directory(
    output_root: Path,
    *,
    cutoff: datetime,
    requests: tuple[InputRequest, ...] | list[InputRequest],
    label: str,
    max_observation_age_days: int | None,
) -> Path:
    identity = {
        "cutoff": cutoff.astimezone(timezone.utc).isoformat(),
        "label": label,
        "max_observation_age_days": max_observation_age_days,
        "requests": [item.identity() for item in requests],
        "snapshot_version": SNAPSHOT_VERSION,
    }
    return Path(output_root) / sha256_bytes(canonical(identity))


def _without_private(decision: dict) -> dict:
    return {key: value for key, value in decision.items() if not str(key).startswith("_")}


def _selection_record(decision: dict) -> dict:
    """Scientific fields the manifest would publish for this decision."""
    selected = decision.get("selected") or {}
    quality = selected.get("quality_state")
    return {
        "measured_dates": selected.get("measured_dates") or [],
        "observation_end": selected.get("observation_end") or "",
        "observation_start": selected.get("observation_start") or "",
        "parameter_code": decision.get("parameter_code") or "",
        "parameter_name": decision.get("parameter_name") or "",
        "parser_version": selected.get("parser_version") or "",
        "quality_state": quality if isinstance(quality, dict) else {},
        "sensors": selected.get("sensors") or [],
        "station": decision.get("station") or "",
        "statistic_id": decision.get("statistic_id") or "",
        "timezone": decision.get("timezone") or "",
        "unit_name": decision.get("unit_name") or "",
    }


def _unavailable_publication(
    decision: dict,
    reason: str,
    reasons: list[str] | None = None,
    outcome: str | None = None,
) -> dict:
    public = _without_private(decision)
    public["status"] = "unavailable"
    public["reason"] = reason
    public["reasons"] = list(reasons) if reasons is not None else [reason]
    public["selected"] = None
    public["usable_for_forecast_input"] = False
    public["legitimate_zero"] = False
    public["local_archive_availability_verified"] = False
    if outcome:
        public["agency_timestamp_outcome"] = outcome
    return public


def _prepare_publication(decisions: list[dict], cutoff: datetime) -> list[dict]:
    """Publish the bytes that were just read, or publish no selected value.

    The caller's decision objects are not modified. A body that changed since
    selection is not described with the old hash or the old numeric value.
    """
    prepared = []
    for decision in decisions:
        if decision.get("selected") is None:
            prepared.append(_without_private(decision))
            continue
        path_text = decision.get("_body_path")
        if not path_text:
            prepared.append(_unavailable_publication(decision, "source_hash_not_reverified"))
            continue
        body_path = Path(path_text)
        payload, digest, consistent = _verified_body(body_path)
        recorded = (decision.get("selected") or {}).get("source_sha256") or ""
        seal = _load_json(body_path.parent / "seal.json")
        body_ok = consistent and payload is not None and bool(recorded) and digest == recorded
        seal_ok = (
            body_ok
            and seal is not None
            and seal.get("source_sha256") == recorded
            and not _payload_mismatch(seal, payload)
            and _binding_digest(seal) == _binding_digest(_selection_record(decision))
        )
        if not body_ok or not seal_ok:
            prepared.append(_unavailable_publication(decision, "hash_mismatch"))
            continue
        clock_reasons, _response_dt, _archive_dt, outcome = _chronology_reasons(_clock_view(seal), cutoff)
        if clock_reasons:
            prepared.append(_unavailable_publication(decision, clock_reasons[0], clock_reasons, outcome))
            continue
        public = _without_private(decision)
        public["agency_timestamp_outcome"] = outcome or public.get("agency_timestamp_outcome") or "unproven"
        prepared.append(public)
    return prepared


def publish_snapshot(
    output_root: Path,
    decisions: list[dict],
    *,
    cutoff: datetime,
    requests: tuple[InputRequest, ...] | list[InputRequest],
    label: str = "",
    max_observation_age_days: int | None = None,
    absence_markers: list[dict] | None = None,
) -> dict:
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise SnapshotError("cutoff_timestamp_missing_or_ambiguous")
    cutoff = cutoff.astimezone(timezone.utc)
    visible = _prepare_publication(decisions, cutoff)
    manifest = build_manifest(
        visible,
        cutoff=cutoff,
        requests=requests,
        label=label,
        max_observation_age_days=max_observation_age_days,
        absence_markers=absence_markers or [],
    )
    dest = run_directory(
        output_root,
        cutoff=cutoff,
        requests=requests,
        label=label,
        max_observation_age_days=max_observation_age_days,
    )
    result = publish_tree(dest, snapshot_files(manifest))
    result["run_id"] = dest.name
    result["selected"] = sum(1 for item in visible if item["status"] == "selected")
    result["unavailable"] = sum(1 for item in visible if item["status"] == "unavailable")
    result["missing"] = sum(1 for item in visible if item["status"] == "missing")
    result["conflicted"] = sum(1 for item in visible if item["status"] == "conflicted")
    result["stale"] = sum(1 for item in visible if item["status"] == "stale")
    return result


def _refuse_write_targets(paths: list[Path], protected: list[Path]) -> None:
    for path in paths:
        assert_safe_output(path, protected)


def _hash_if_present(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


def demonstrate(
    *,
    staging: Path,
    runs: Path,
    recovery_dir: Path,
    estuary_dir: Path,
    pinned_dir: Path,
    preserved_table: Path,
    ridge: Path,
    protected: list[Path],
) -> dict:
    """Seal one current USGS week if needed, then snapshot three real cutoffs.

    Legacy captures are read only. Their missing archive timestamps stay missing.
    """
    _refuse_write_targets([staging, runs], [recovery_dir, estuary_dir, pinned_dir, ridge, *protected])
    before = _protected_hashes(preserved_table, ridge, protected)
    seal = seal_current_usgs_discharge_week(staging)
    kind, seal_time = classify_timestamp(seal.get("local_archive_available_utc"))
    if kind != _PARSED or seal_time is None:
        raise SnapshotError("sealed_archive_time_missing")
    early = parse_cutoff(EARLY_CUTOFF)
    mid = parse_cutoff(MID_CUTOFF)
    if not (early < mid < seal_time):
        raise SnapshotError("real_clock_is_not_after_the_demonstration_cutoffs")
    indexed = index_sources(
        staging=staging,
        recovery_dir=recovery_dir,
        estuary_dir=estuary_dir,
        pinned_dir=pinned_dir,
    )
    sections = []
    for label, cutoff in (
        ("before_retrieval", early),
        ("after_legacy_retrieval_before_seal", mid),
        ("at_new_seal", seal_time),
    ):
        decisions = select_inputs(indexed["versions"], DEFAULT_REQUESTS, cutoff)
        published = publish_snapshot(
            runs,
            decisions,
            cutoff=cutoff,
            requests=DEFAULT_REQUESTS,
            label=label,
            absence_markers=indexed["absence_markers"],
        )
        if published["action"] not in {"created", "unchanged"}:
            raise SnapshotError(published["action"])
        sections.append({
            "cutoff": cutoff.isoformat(),
            "inputs": [_without_private(item) for item in decisions],
            "label": label,
            "run_id": published["run_id"],
        })
    after = _protected_hashes(preserved_table, ridge, protected)
    if before != after:
        raise SnapshotError("protected_or_preserved_bytes_changed")
    report = {
        "absence_marker_count": len(indexed["absence_markers"]),
        "absence_marker_note": "http_404_is_not_proof_the_observation_never_existed",
        "approved_for_modeling": False,
        "approved_for_training": False,
        "catch_outcomes_attached": False,
        "cutoffs": {item["label"]: item for item in sections},
        "limitations": [
            "Existing recovery, estuary, and pinned captures record response completion and do not record local_archive_available_utc.",
            "A response whose retrieval time is before the cutoff stays unavailable when local archive availability is unproven.",
            "The sealed capture is USGS-14246900 daily-mean discharge 00060/00003 for measured days inside 2026-11-01 through 2026-11-07.",
            "HTTP Last-Modified and USGS last_modified are not agency publication times.",
            "Local content hashes and no-overwrite checks are not remote tamper-proof storage.",
        ],
        "local_hashes_are_remote_tamper_proof_storage": False,
        "model_inference_called": False,
        "protected_hashes": after,
        "schema": DEMONSTRATION_SCHEMA,
        "sealed_capture": {
            "capture_id": seal.get("capture_id"),
            "derived_input_sha256": seal.get("derived_input_sha256"),
            "local_archive_available_utc": seal.get("local_archive_available_utc"),
            "measured_dates": seal.get("measured_dates"),
            "observation_end": seal.get("observation_end"),
            "observation_start": seal.get("observation_start"),
            "parameter_code": seal.get("parameter_code"),
            "parser_version": seal.get("parser_version"),
            "response_completed_utc": seal.get("response_completed_utc"),
            "source_sha256": seal.get("source_sha256"),
            "station": seal.get("station"),
            "statistic_id": seal.get("statistic_id"),
            "synthetic": seal.get("synthetic"),
            "unit_name": seal.get("unit_name"),
        },
        "snapshot_version": SNAPSHOT_VERSION,
        "stations_spliced": False,
        "synthetic": False,
        "values_filled": False,
    }
    validate_real_demonstration(report)
    return report


def _protected_hashes(preserved_table: Path, ridge: Path, protected: list[Path]) -> dict:
    hashes = {
        "preserved_feature_table": sha256_file(preserved_table),
        "ridge": sha256_file(ridge),
    }
    for path in protected:
        hashes[path.name] = sha256_file(path)
    if hashes["preserved_feature_table"] != PRESERVED_FEATURE_TABLE_SHA256:
        raise SnapshotError("preserved_feature_table_hash_changed")
    if hashes["ridge"] != FROZEN_RIDGE_SHA256:
        raise SnapshotError("frozen_ridge_hash_changed")
    for name, digest in ISSUANCE_SHA256.items():
        if hashes.get(name) != digest:
            raise SnapshotError(f"issuance_hash_changed: {name}")
    return hashes


def validate_real_demonstration(report: dict) -> None:
    if report.get("schema") != DEMONSTRATION_SCHEMA or report.get("synthetic") is not False:
        raise SnapshotError("demonstration_contract")
    if report.get("local_hashes_are_remote_tamper_proof_storage") is not False:
        raise SnapshotError("demonstration_contract")
    if report.get("model_inference_called") is not False or report.get("catch_outcomes_attached") is not False:
        raise SnapshotError("demonstration_contract")
    if report.get("approved_for_training") is not False:
        raise SnapshotError("demonstration_contract")
    cutoffs = report["cutoffs"]
    early = cutoffs["before_retrieval"]
    mid = cutoffs["after_legacy_retrieval_before_seal"]
    late = cutoffs["at_new_seal"]
    for section in (early, mid):
        if any(item["status"] == "selected" for item in section["inputs"]):
            raise SnapshotError("cutoff_selected_a_capture_that_was_not_available")
    early_discharge = next(
        item for item in early["inputs"]
        if item["parameter_code"] == "00060" and item["statistic_id"] == "00003"
    )
    if early_discharge["reason"] != "response_completed_after_cutoff":
        raise SnapshotError("early_cutoff_did_not_reject_later_retrieval")
    mid_discharge = next(
        item for item in mid["inputs"]
        if item["parameter_code"] == "00060" and item["statistic_id"] == "00003"
    )
    if mid_discharge["reason"] != "local_archive_availability_unproven":
        raise SnapshotError("retrieval_before_cutoff_was_not_kept_unproven")
    pinned_unproven = False
    for item in mid["inputs"]:
        for candidate in item["candidates"]:
            if str(candidate["origin"]).startswith("pinned") and (
                "local_archive_availability_unproven" in candidate["reasons"]
            ):
                response_kind, response_dt = classify_timestamp(candidate.get("response_completed_utc"))
                if response_kind == _PARSED and response_dt is not None and response_dt <= parse_cutoff(mid["cutoff"]):
                    pinned_unproven = True
    if not pinned_unproven:
        raise SnapshotError("pinned_retrieval_was_not_retained_as_unproven")
    selected = [item for item in late["inputs"] if item["status"] == "selected"]
    if len(selected) != 1:
        raise SnapshotError("late_cutoff_did_not_select_exactly_the_sealed_week")
    chosen = selected[0]
    if (chosen["station"], chosen["parameter_code"], chosen["statistic_id"], chosen["domain"]) != (
        USGS_SITE, "00060", "00003", "river",
    ):
        raise SnapshotError("late_cutoff_selected_the_wrong_series")
    sealed = chosen["selected"]
    if sealed["local_archive_available_utc"] != late["cutoff"]:
        raise SnapshotError("late_cutoff_is_not_the_seal_time")
    if sealed["synthetic"] is not False:
        raise SnapshotError("real_seal_marked_synthetic")
    dates = sealed["measured_dates"]
    if not dates or dates != sorted(dates):
        raise SnapshotError("measured_dates_missing")
    if any(not (WEEK_START <= day <= WEEK_END) for day in dates):
        raise SnapshotError("measured_dates_outside_week")
    if sealed["observation_start"] != dates[0] or sealed["observation_end"] != dates[-1]:
        raise SnapshotError("observation_span_does_not_match_measured_dates")
    rows = sealed["quality_state"]["rows"]
    if any(row["date"] and not (WEEK_START <= row["date"] <= WEEK_END) for row in rows):
        raise SnapshotError("quality_row_outside_week")
    if not any(row["record_status"] in _KEPT for row in rows):
        raise SnapshotError("sealed_week_has_no_kept_rows")
    if sealed["agency_publication_time"] is not None or chosen["agency_publication_time_used"] is not False:
        raise SnapshotError("agency_publication_time_was_invented")
    if chosen["approved_for_training"] is not False:
        raise SnapshotError("training_approval_was_set")
    other = [item for item in late["inputs"] if item is not chosen]
    if any(item["status"] == "selected" for item in other):
        raise SnapshotError("another_series_was_selected")
    if any(item["parameter_code"] == "00010" and item["status"] == "selected" for item in late["inputs"]):
        raise SnapshotError("river_temperature_was_filled_from_discharge")
    hashes = report["protected_hashes"]
    if hashes.get("preserved_feature_table") != PRESERVED_FEATURE_TABLE_SHA256:
        raise SnapshotError("preserved_feature_table_hash_changed")
    if hashes.get("ridge") != FROZEN_RIDGE_SHA256:
        raise SnapshotError("frozen_ridge_hash_changed")


def _synthetic_clock(stamp: str) -> _UtcClock:
    instant = parse_cutoff(stamp)
    return _UtcClock(now=lambda instant=instant: instant)


def _synthetic_quality(value: str, approval: str, day: str, *, series: str = "series-a") -> dict:
    status = "valid" if approval.lower() == "approved" else "provisional"
    return {
        "agency_publication_time": None,
        "note": "synthetic_fixture",
        "parser_version": "synthetic-fixture/1",
        "rows": [{
            "approval_status": approval,
            "date": day,
            "exclusion_reason": "",
            "qualifier": "",
            "record_status": status,
            "time_series_id": series,
            "unit_name": "cubic_feet_per_second",
            "usgs_last_modified": "",
            "value": value,
        }],
    }


def _synthetic_seal(staging: Path, **kwargs) -> dict:
    defaults = dict(
        body=b"synthetic-body",
        family="usgs",
        domain="river",
        station=USGS_SITE,
        parameter_code="00060",
        parameter_name="discharge",
        statistic_id="00003",
        statistic_name="daily_mean",
        unit_name="cubic_feet_per_second",
        timezone_name="none_daily_calendar_date",
        sensors=["series-a"],
        quality_state=_synthetic_quality("10", "Provisional", "2026-01-01"),
        response_completed_utc="2026-11-15T00:00:00+00:00",
        source_url="https://synthetic.example/observation",
        observation_start="2026-01-01",
        observation_end="2026-01-01",
        measured_dates=["2026-01-01"],
        observation_time_basis="usgs_daily_calendar_date",
        parser_version="synthetic-fixture/1",
        clock=_synthetic_clock("2026-11-15T00:00:00+00:00"),
        synthetic=True,
    )
    defaults.update(kwargs)
    return seal_version(staging, **defaults)


def _one_request() -> tuple[InputRequest, ...]:
    return (_usgs_request("00060", "00003"),)


def _rewrite_seal(staging: Path, **changes) -> None:
    """Test helper: change a sealed clock field without treating it as a new capture write.

    The capture id is recomputed so the reader reports the timestamp problem
    rather than a broken directory name. Production sealing does not call this.
    """
    directory = next(
        item for item in (Path(staging) / "captures").iterdir()
        if item.is_dir() and not item.name.startswith(".")
    )
    seal = json.loads((directory / "seal.json").read_text())
    seal.update(changes)
    seal["capture_id"] = _capture_id(_seal_identity(seal))
    dest = directory.parent / seal["capture_id"]
    if dest != directory:
        shutil.move(str(directory), str(dest))
        directory = dest
    (directory / "seal.json").write_bytes(dumps(seal))


def synthetic_failure_report() -> dict:
    """Run the labeled synthetic failure modes and return a stable summary.

    Clocks here are injected. This function does not read live captures and
    does not download.
    """
    import tempfile
    import threading

    scenarios = {}
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        staging = root / "staging"
        event = _synthetic_seal(
            staging,
            body=b"event-before-retrieval",
            quality_state=_synthetic_quality("15", "Provisional", "2026-01-15"),
            observation_start="2026-01-15",
            observation_end="2026-01-15",
            measured_dates=["2026-01-15"],
            response_completed_utc="2026-11-15T00:00:00+00:00",
            clock=_synthetic_clock("2026-11-15T00:00:00+00:00"),
        )
        early = select_inputs(index_staging(staging), _one_request(), parse_cutoff("2026-06-01T00:00:00+00:00"))[0]
        scenarios["event_before_cutoff_retrieval_after"] = {
            "observation_end": event["observation_end"],
            "reason": early["reason"],
            "selected": early["selected"],
            "status": early["status"],
            "synthetic": True,
        }

        revised = root / "revised"
        first = _synthetic_seal(
            revised,
            body=b"revision-old",
            quality_state=_synthetic_quality("10", "Provisional", "2026-01-01"),
            response_completed_utc="2026-02-01T00:00:00+00:00",
            clock=_synthetic_clock("2026-02-01T00:00:00+00:00"),
        )
        cutoff = parse_cutoff("2026-02-01T00:00:00+00:00")
        first_decision = select_inputs(index_staging(revised), _one_request(), cutoff)[0]
        published = publish_snapshot(root / "runs", [first_decision], cutoff=cutoff, requests=_one_request(), label="revision")
        manifest_path = Path(published["path"]) / "manifest.json"
        before_hash = sha256_file(manifest_path)
        immediate = publish_snapshot(root / "runs", [first_decision], cutoff=cutoff, requests=_one_request(), label="revision")
        _synthetic_seal(
            revised,
            body=b"revision-new",
            quality_state=_synthetic_quality("9", "Approved", "2026-01-01"),
            response_completed_utc="2026-03-01T00:00:00+00:00",
            clock=_synthetic_clock("2026-03-01T00:00:00+00:00"),
        )
        replay = select_inputs(index_staging(revised), _one_request(), cutoff)[0]
        republished = publish_snapshot(root / "runs", [replay], cutoff=cutoff, requests=_one_request(), label="revision")
        sealed_text = manifest_path.read_text()
        later = select_inputs(index_staging(revised), _one_request(), parse_cutoff("2026-03-01T00:00:00+00:00"))[0]
        scenarios["agency_revision"] = {
            "immediate_replay": immediate["action"],
            "later_approval": later["selected"]["quality_state"]["rows"][0]["approval_status"],
            "later_value": later["selected"]["quality_state"]["rows"][0]["value"],
            "older_approval": first_decision["selected"]["quality_state"]["rows"][0]["approval_status"],
            "older_manifest_hash_unchanged": before_hash == sha256_file(manifest_path),
            "older_manifest_keeps_provisional_value": '"value": "10"' in sealed_text and '"value": "9"' not in sealed_text,
            "older_value": first_decision["selected"]["quality_state"]["rows"][0]["value"],
            "revision_replay": republished["action"],
            "synthetic": True,
            "versions": 2,
        }
        del first

        missing = root / "missing"
        _synthetic_seal(missing)
        _rewrite_seal(missing, response_completed_utc="")
        missing_decision = select_inputs(index_staging(missing), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        ambiguous = root / "ambiguous"
        _synthetic_seal(ambiguous, clock=_synthetic_clock("2026-04-01T00:00:00+00:00"), response_completed_utc="2026-04-01T00:00:00+00:00")
        _rewrite_seal(ambiguous, local_archive_available_utc="2026-04-01 00:00:00")
        ambiguous_decision = select_inputs(index_staging(ambiguous), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        scenarios["missing_and_ambiguous_timestamps"] = {
            "ambiguous_reason": ambiguous_decision["reason"],
            "missing_reason": missing_decision["reason"],
            "synthetic": True,
        }

        hashed = root / "hashed"
        _synthetic_seal(hashed, body=b"intact-body")
        body_path = next((hashed / "captures").glob("*/body.bin"))
        body_path.write_bytes(b"tampered-body")
        mismatch = select_inputs(index_staging(hashed), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        interrupted = root / "partial"
        _synthetic_seal(interrupted, body=b"interrupted-body")
        next((interrupted / "captures").glob("*/body.bin")).unlink()
        incomplete = select_inputs(index_staging(interrupted), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        scenarios["hash_mismatch_and_incomplete"] = {
            "hash_reason": mismatch["reason"],
            "hash_selected": mismatch["selected"],
            "incomplete_reason": incomplete["reason"],
            "synthetic": True,
        }

        units = root / "units"
        _synthetic_seal(units, unit_name="degrees_fahrenheit", body=b"wrong-unit")
        unit_decision = select_inputs(index_staging(units), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        other_station = root / "station"
        _synthetic_seal(other_station, station="USGS-99999999", body=b"other-station")
        station_decision = select_inputs(index_staging(other_station), _one_request(), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        sensor = root / "sensor"
        estuary_request = DEFAULT_REQUESTS[6]
        _synthetic_seal(
            sensor,
            family="coops",
            domain="estuary",
            station="9439040",
            parameter_code="water_temperature",
            parameter_name="estuary_water_temperature",
            statistic_id="hourly",
            statistic_name="hourly",
            unit_name="degrees_celsius",
            timezone_name="gmt",
            sensors=["E2"],
            observation_time_basis="timestamp",
            observation_end="2026-11-01T00:00:00+00:00",
            body=b"sensor-e2",
        )
        sensor_decision = select_inputs(index_staging(sensor), (estuary_request,), parse_cutoff("2026-12-01T00:00:00+00:00"))[0]
        scenarios["identity_mismatches"] = {
            "sensor_reason": sensor_decision["reason"],
            "station_reason": station_decision["reason"],
            "station_selected": station_decision["selected"],
            "synthetic": True,
            "unit_reason": unit_decision["reason"],
        }

        fresh = root / "fresh"
        _synthetic_seal(
            fresh,
            body=b"zero",
            quality_state=_synthetic_quality("0", "Approved", "2026-11-14"),
            observation_start="2026-11-14",
            observation_end="2026-11-14",
            measured_dates=["2026-11-14"],
            response_completed_utc="2026-11-14T00:00:00+00:00",
            clock=_synthetic_clock("2026-11-14T00:00:00+00:00"),
        )
        zero_decision = select_inputs(
            index_staging(fresh), _one_request(), parse_cutoff("2026-11-15T00:00:00+00:00"),
            max_observation_age_days=14,
        )[0]
        old = root / "old"
        _synthetic_seal(
            old,
            body=b"old-zero",
            quality_state=_synthetic_quality("0", "Approved", "2026-01-01"),
            response_completed_utc="2026-01-02T00:00:00+00:00",
            clock=_synthetic_clock("2026-01-02T00:00:00+00:00"),
        )
        stale_decision = select_inputs(
            index_staging(old), _one_request(), parse_cutoff("2026-11-15T00:00:00+00:00"),
            max_observation_age_days=14,
        )[0]
        scenarios["stale_and_legitimate_zero"] = {
            "stale_status": stale_decision["status"],
            "stale_value": stale_decision["selected"]["quality_state"]["rows"][0]["value"],
            "stale_zero": stale_decision["legitimate_zero"],
            "synthetic": True,
            "zero_status": zero_decision["status"],
            "zero_value": zero_decision["selected"]["quality_state"]["rows"][0]["value"],
            "zero_flag": zero_decision["legitimate_zero"],
        }

        late = root / "late"
        _synthetic_seal(
            late,
            body=b"late-arrival",
            response_completed_utc="2026-05-01T00:00:00+00:00",
            clock=_synthetic_clock("2026-05-03T00:00:00+00:00"),
        )
        late_decision = select_inputs(index_staging(late), _one_request(), parse_cutoff("2026-05-02T00:00:00+00:00"))[0]
        scenarios["late_arrival"] = {
            "reason": late_decision["reason"],
            "reasons": late_decision["reasons"],
            "status": late_decision["status"],
            "synthetic": True,
        }

        conflict = root / "conflict"
        _synthetic_seal(
            conflict,
            body=b"dup-a",
            response_completed_utc="2026-06-01T00:00:00+00:00",
            clock=_synthetic_clock("2026-06-01T00:00:00+00:00"),
        )
        _synthetic_seal(
            conflict,
            body=b"dup-b",
            quality_state=_synthetic_quality("11", "Provisional", "2026-01-01"),
            response_completed_utc="2026-06-01T00:00:00+00:00",
            clock=_synthetic_clock("2026-06-01T00:00:00+00:00"),
        )
        conflict_decision = select_inputs(index_staging(conflict), _one_request(), parse_cutoff("2026-06-01T00:00:00+00:00"))[0]
        scenarios["conflicted_duplicate"] = {
            "reason": conflict_decision["reason"],
            "selected": conflict_decision["selected"],
            "status": conflict_decision["status"],
            "synthetic": True,
        }

        replay_root = root / "replay-runs"
        payload_a = snapshot_files({"schema": "synthetic", "writer": "a"})
        payload_b = snapshot_files({"schema": "synthetic", "writer": "b"})
        dest = replay_root / "same"
        first_publish = publish_tree(dest, payload_a)
        replay_publish = publish_tree(dest, payload_a)
        conflict_publish = publish_tree(dest, payload_b)
        scenarios["replay_and_conflict"] = {
            "conflict_action": conflict_publish["action"],
            "first_action": first_publish["action"],
            "replay_action": replay_publish["action"],
            "sealed_bytes_unchanged": (dest / "manifest.json").read_bytes() == payload_a["manifest.json"],
            "synthetic": True,
        }

        race_root = root / "race"
        results = []
        barrier = threading.Barrier(2)

        def _writer(payload):
            barrier.wait()
            results.append(publish_tree(race_root / "run", payload))

        left = snapshot_files({"schema": "synthetic", "writer": "left"})
        right = snapshot_files({"schema": "synthetic", "writer": "right"})
        threads = [
            threading.Thread(target=_writer, args=(left,)),
            threading.Thread(target=_writer, args=(right,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        surviving = (race_root / "run" / "manifest.json").read_bytes()
        scenarios["concurrent_writers"] = {
            "actions": sorted(item["action"] for item in results),
            "partials_left": list((race_root).glob(".partial-*")),
            "surviving_matches_one_writer": surviving in {left["manifest.json"], right["manifest.json"]},
            "synthetic": True,
            "torn": not (race_root / "run" / "seal.json").is_file(),
        }

    for name, scenario in scenarios.items():
        scenario["scenario"] = name
        if "partials_left" in scenario:
            scenario["partials_left"] = len(scenario["partials_left"])
    return {
        "clock_injection": "synthetic_only",
        "model_inference_called": False,
        "scenarios": scenarios,
        "schema": SYNTHETIC_SCHEMA,
        "synthetic": True,
    }


def _parser(argv: list[str] | None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    seal = sub.add_parser("seal-current-usgs-week", help="Seal one current USGS discharge week into staging")
    seal.add_argument("--staging", type=Path, required=True)
    seal.add_argument("--protect", type=Path, action="append", default=[])

    snap = sub.add_parser("snapshot", help="Select local captures at a cutoff and publish one run")
    snap.add_argument("--cutoff", required=True)
    snap.add_argument("--staging", type=Path, required=True)
    snap.add_argument("--output", type=Path, required=True)
    snap.add_argument("--recovery-dir", type=Path)
    snap.add_argument("--estuary-dir", type=Path)
    snap.add_argument("--pinned-dir", type=Path)
    snap.add_argument("--max-observation-age-days", type=int)
    snap.add_argument("--label", default="")
    snap.add_argument("--protect", type=Path, action="append", default=[])

    demo = sub.add_parser("demonstrate", help="Read existing captures and write the real cutoff demonstration")
    demo.add_argument("--staging", type=Path, required=True)
    demo.add_argument("--runs", type=Path, required=True)
    demo.add_argument("--report", type=Path, required=True)
    demo.add_argument("--recovery-dir", type=Path, required=True)
    demo.add_argument("--estuary-dir", type=Path, required=True)
    demo.add_argument("--pinned-dir", type=Path, required=True)
    demo.add_argument("--preserved-table", type=Path, required=True)
    demo.add_argument("--ridge", type=Path, required=True)
    demo.add_argument("--protect", type=Path, action="append", required=True)

    synthetic = sub.add_parser("synthetic-report", help="Write the labeled synthetic failure report")
    synthetic.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parser(argv)
    try:
        if args.command == "seal-current-usgs-week":
            _refuse_write_targets([args.staging], args.protect)
            seal = seal_current_usgs_discharge_week(args.staging)
            print(
                f"action={seal['action']} capture={seal['capture_id']} "
                f"archive={seal['local_archive_available_utc']} synthetic={seal['synthetic']}"
            )
            return 0
        if args.command == "snapshot":
            cutoff = parse_cutoff(args.cutoff)
            _refuse_write_targets([args.staging, args.output], args.protect)
            indexed = index_sources(
                staging=args.staging,
                recovery_dir=args.recovery_dir,
                estuary_dir=args.estuary_dir,
                pinned_dir=args.pinned_dir,
            )
            decisions = select_inputs(
                indexed["versions"],
                DEFAULT_REQUESTS,
                cutoff,
                max_observation_age_days=args.max_observation_age_days,
            )
            published = publish_snapshot(
                args.output,
                decisions,
                cutoff=cutoff,
                requests=DEFAULT_REQUESTS,
                label=args.label,
                max_observation_age_days=args.max_observation_age_days,
                absence_markers=indexed["absence_markers"],
            )
            print(
                f"action={published['action']} run={published['run_id']} "
                f"selected={published['selected']} unavailable={published['unavailable']} "
                f"missing={published['missing']} conflicted={published['conflicted']} stale={published['stale']}"
            )
            return 0 if published["action"] in {"created", "unchanged"} else 2
        if args.command == "demonstrate":
            report = demonstrate(
                staging=args.staging,
                runs=args.runs,
                recovery_dir=args.recovery_dir,
                estuary_dir=args.estuary_dir,
                pinned_dir=args.pinned_dir,
                preserved_table=args.preserved_table,
                ridge=args.ridge,
                protected=args.protect,
            )
            written = write_versioned(args.report, dumps(report))
            print(f"report={written['path']} action={written['action']} sha256={written['sha256']}")
            return 0
        if args.command == "synthetic-report":
            written = write_versioned(args.output, dumps(synthetic_failure_report()))
            print(f"report={written['path']} action={written['action']} sha256={written['sha256']}")
            return 0
    except (SnapshotError, EnvironmentRecoveryError) as exc:
        print(f"snapshot_error={exc}")
        return 2
    raise SnapshotError(f"unknown_command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
