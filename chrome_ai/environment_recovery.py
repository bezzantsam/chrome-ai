"""Recover missing environmental observations without touching pinned archives.

Pinned USGS daily files are read and parsed into a separate output directory.
New USGS and NDBC captures land in versioned files under that same output
directory. Downloaded bytes are not treated as proof that a value existed at
an earlier forecast cutoff. Nothing here is approved for training.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import gzip
import hashlib
import json
import re
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import pandas as pd

from .environment_archive import (
    MAX_YEAR,
    MIN_YEAR,
    NDBC_STATIONS,
    USGS_DAILY,
    USGS_SITE,
)
from .ndbc_history import NdbcFormatError, parse_ndbc_stdmet, summarize_ndbc_daily

PARSER_VERSION = "environment-recovery/1"
FROZEN_RIDGE_SHA256 = (
    "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
)
USER_AGENT = "ChromeAIResearch/0.2 (+https://github.com/bezzantsam/chrome-ai)"
ALLOWED_HOSTS = {
    "api.tidesandcurrents.noaa.gov",
    "api.waterdata.usgs.gov",
    "waterservices.usgs.gov",
    "www.ndbc.noaa.gov",
}
SERIES_CATALOG_URL = (
    "https://waterservices.usgs.gov/nwis/site/?format=rdb"
    "&sites=14246900&seriesCatalogOutput=true&outputDataTypeCd=all"
)
DEFAULT_MAX_BYTES = 8_000_000
DEFAULT_TIMEOUT_SECONDS = 45.0
DEFAULT_ATTEMPTS = 3
DEFAULT_MIN_INTERVAL_SECONDS = 1.0
DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SENTINEL_VALUES = {
    "-999999",
    "eqp",
    "ice",
    "ssn",
    "dis",
    "mnt",
    "rat",
    "bkw",
    "***",
}
STATISTIC_NAMES = {
    "00001": "daily_maximum",
    "00002": "daily_minimum",
    "00003": "daily_mean",
    "00008": "daily_median",
}
PARAMETER_SPECS = {
    "00060": {
        "name": "discharge",
        "method": "usgs_daily_value",
        "units": {
            "ft^3/s": "cubic_feet_per_second",
            "ft3/s": "cubic_feet_per_second",
        },
    },
    "00010": {
        "name": "water_temperature",
        "method": "usgs_daily_value_water_temperature",
        "units": {
            "deg C": "degrees_celsius",
            "degC": "degrees_celsius",
        },
    },
    "63680": {
        "name": "turbidity_fnu_monochrome_nir_90deg",
        "method": (
            "usgs_turbidity_unfiltered_monochrome_nir_led_780_900nm_detection_90deg_fnu"
        ),
        "units": {
            "_FNU": "FNU",
            "FNU": "FNU",
        },
    },
}
PINNED_PAIRS = (
    ("00060", "00003"),
    ("00010", "00003"),
    ("63680", "00003"),
)
USGS_COLUMNS = [
    "date",
    "station",
    "parameter_code",
    "parameter_name",
    "statistic_id",
    "statistic_name",
    "measurement_method",
    "value",
    "value_raw",
    "unit_of_measure",
    "unit_name",
    "approval_status",
    "qualifier",
    "last_modified",
    "time_series_id",
    "time_raw",
    "time_basis",
    "timezone",
    "record_status",
    "exclusion_reason",
    "source_url",
    "source_sha256",
    "retrieved_utc",
    "response_timestamp",
    "parser_version",
    "approved_for_training",
    "forecast_time_availability_verified",
]
NDBC_MONTHS = (
    ("Jan", "1"),
    ("Feb", "2"),
    ("Mar", "3"),
    ("Apr", "4"),
    ("May", "5"),
    ("Jun", "6"),
    ("Jul", "7"),
    ("Aug", "8"),
    ("Sep", "9"),
    ("Oct", "a"),
    ("Nov", "b"),
    ("Dec", "c"),
)
NDBC_PRIORITY = {"qc_yearly": 0, "qc_monthly": 1, "realtime2": 2}
RETRY_STATUSES = {429, 500, 502, 503, 504}
BEFORE_CODE_LABELS = {
    "00060": "river_flow",
    "00010": "river_temp",
    "63680": "river_turbidity",
}


class EnvironmentRecoveryError(ValueError):
    """A source or destination cannot be staged safely."""


class SourceRequestError(OSError):
    """A public fetch failed after the allowed attempts."""

    def __init__(self, message: str, *, url: str = "", http_status: int | None = None):
        super().__init__(message)
        self.url = url
        self.http_status = http_status


@dataclass
class FetchResult:
    url: str
    http_status: int
    body: bytes
    retrieved_utc: str
    attempts: int = 1
    header_date: str = ""
    header_last_modified: str = ""
    error: str = ""


@dataclass
class _Clock:
    now: callable = field(default=lambda: datetime.now(timezone.utc))

    def iso(self) -> str:
        value = self.now()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_directory_files(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    hashes = {}
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        hashes[str(path.relative_to(directory))] = sha256_file(path)
    return hashes


def write_versioned(path: Path, payload: bytes) -> dict:
    """Create ``path`` or a ``.vN`` sibling. Never replace existing bytes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256_bytes(payload)
    for index in range(1, 26):
        candidate = path if index == 1 else path.with_name(f"{path.name}.v{index}")
        if not candidate.exists():
            candidate.write_bytes(payload)
            return {
                "path": str(candidate),
                "action": "created",
                "sha256": digest,
                "bytes": len(payload),
            }
        if candidate.read_bytes() == payload:
            return {
                "path": str(candidate),
                "action": "unchanged",
                "sha256": digest,
                "bytes": len(payload),
            }
    raise EnvironmentRecoveryError("version_limit_exceeded")


def assert_safe_output(output_dir: Path, protected: list[Path]) -> None:
    output = output_dir.resolve()
    for place in protected:
        if place is None or not place.exists():
            continue
        resolved = place.resolve()
        if output == resolved or resolved in output.parents or output in resolved.parents:
            raise EnvironmentRecoveryError(
                f"refusing_to_write_into_protected_path: {resolved}"
            )


def usgs_daily_url(
    *,
    parameter_code: str,
    statistic_id: str,
    start: str,
    end: str,
    site: str = USGS_SITE,
    limit: int = 10000,
) -> str:
    if site != USGS_SITE:
        raise EnvironmentRecoveryError("refusing_to_change_usgs_station")
    query = {
        "monitoring_location_id": site,
        "parameter_code": parameter_code,
        "statistic_id": statistic_id,
        "datetime": f"{start}/{end}",
        "limit": str(limit),
        "f": "json",
    }
    return f"{USGS_DAILY}?{urlencode(query)}"


def _require_official_https(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise EnvironmentRecoveryError(f"refusing_unapproved_host: {parsed.hostname}")


def _header(headers, name: str) -> str:
    if headers is None:
        return ""
    value = headers.get(name)
    return "" if value is None else str(value)


class _NoRedirects(HTTPRedirectHandler):
    """Keep a response tied to the exact allowlisted request URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_official(url: str, *, timeout: float, max_bytes: int) -> FetchResult:
    _require_official_https(url)
    request = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json,application/geo+json,text/plain,application/gzip,*/*;q=0.1",
    })
    import truststore

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    opener = build_opener(HTTPSHandler(context=context), _NoRedirects())
    with opener.open(request, timeout=timeout) as response:
        body = response.read(max_bytes + 1)
        status = int(getattr(response, "status", 200))
        headers = response.headers
    if len(body) > max_bytes:
        raise EnvironmentRecoveryError("source_response_exceeds_size_limit")
    if not body.strip():
        raise EnvironmentRecoveryError("empty_source_response")
    return FetchResult(
        url=url,
        http_status=status,
        body=body,
        retrieved_utc="",
        header_date=_header(headers, "Date"),
        header_last_modified=_header(headers, "Last-Modified"),
    )


def public_fetch(
    url: str,
    *,
    read_once=None,
    pause=time.sleep,
    clock: _Clock | None = None,
    attempts: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> FetchResult:
    """Fetch one official URL. HTTP 404 is an absence. Other failures retry."""
    _require_official_https(url)
    clock = clock or _Clock()
    if read_once is None:
        def read_once(target: str) -> FetchResult:
            return _read_official(target, timeout=timeout, max_bytes=max_bytes)
    last_error = "no_attempt"
    for attempt in range(1, attempts + 1):
        try:
            result = read_once(url)
        except HTTPError as exc:
            last_error = f"HTTPError: {exc.code}"
            if exc.code == 404:
                return FetchResult(
                    url=url,
                    http_status=404,
                    body=b"",
                    retrieved_utc=clock.iso(),
                    attempts=attempt,
                    header_date=_header(exc.headers, "Date"),
                    header_last_modified=_header(exc.headers, "Last-Modified"),
                    error="http_404",
                )
            if exc.code not in RETRY_STATUSES or attempt == attempts:
                raise SourceRequestError(last_error, url=url, http_status=exc.code) from exc
        except EnvironmentRecoveryError:
            raise
        except (TimeoutError, URLError, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt == attempts:
                raise SourceRequestError(last_error, url=url) from exc
        else:
            if result.http_status == 404:
                result.attempts = attempt
                result.retrieved_utc = result.retrieved_utc or clock.iso()
                result.error = result.error or "http_404"
                return result
            if result.http_status in RETRY_STATUSES:
                last_error = f"http_{result.http_status}"
                if attempt == attempts:
                    raise SourceRequestError(last_error, url=url, http_status=result.http_status)
            else:
                if not result.body.strip():
                    raise EnvironmentRecoveryError("empty_source_response")
                result.attempts = attempt
                result.retrieved_utc = result.retrieved_utc or clock.iso()
                return result
        pause(attempt)
    raise SourceRequestError(last_error, url=url)


def _approval_text(properties: dict) -> str:
    raw = properties.get("approval_status")
    if raw is None and "approvals_status" in properties:
        raw = properties.get("approvals_status")
    if isinstance(raw, list):
        return ",".join(str(item) for item in raw)
    if raw is None:
        return ""
    return str(raw)


def _raw_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=True)


def _self_link(payload: dict) -> dict | None:
    links = payload.get("links") or []
    if not isinstance(links, list):
        return None
    for link in links:
        if isinstance(link, dict) and link.get("rel") == "self" and link.get("href"):
            parsed = parse_qs(urlparse(str(link["href"])).query)
            def one(name: str) -> str:
                values = parsed.get(name) or [""]
                return values[0]
            return {
                "href": str(link["href"]),
                "parameter_codes": tuple(part for part in one("parameter_code").split(",") if part),
                "statistic_ids": tuple(part for part in one("statistic_id").split(",") if part),
                "datetime": one("datetime"),
                "monitoring_location_id": one("monitoring_location_id"),
            }
    return None


def assert_self_link_matches(
    payload: dict,
    *,
    site: str,
    parameter_codes: tuple[str, ...],
    statistic_ids: tuple[str, ...],
    year: int | None = None,
) -> dict:
    found = _self_link(payload)
    if found is None:
        raise EnvironmentRecoveryError("usgs_self_link_missing")
    if found["monitoring_location_id"] != site:
        raise EnvironmentRecoveryError("usgs_self_link_site_mismatch")
    if set(found["parameter_codes"]) != set(parameter_codes):
        raise EnvironmentRecoveryError("usgs_self_link_parameter_mismatch")
    if set(found["statistic_ids"]) != set(statistic_ids):
        raise EnvironmentRecoveryError("usgs_self_link_statistic_mismatch")
    if year is not None:
        window = found["datetime"]
        if f"{year}-01-01" not in window or f"{year}-12-31" not in window:
            raise EnvironmentRecoveryError("usgs_self_link_year_mismatch")
    return found


def parse_usgs_daily_response(
    raw: bytes,
    *,
    site: str,
    year_min: int,
    year_max: int,
    expected: tuple[tuple[str, str], ...],
    source_url: str,
    retrieved_utc: str,
    absence_reason: str = "absent_from_source_response",
) -> pd.DataFrame:
    """Parse one daily FeatureCollection. Missing pairs become gap rows, not zeros."""
    if year_min > year_max or year_min < MIN_YEAR or year_max > MAX_YEAR:
        raise EnvironmentRecoveryError("usgs_year_outside_recovery_window")
    try:
        payload = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise EnvironmentRecoveryError("usgs_response_not_json") from exc
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise EnvironmentRecoveryError("usgs_response_not_feature_collection")
    features = payload.get("features")
    if not isinstance(features, list):
        raise EnvironmentRecoveryError("usgs_features_missing")
    links = payload.get("links", [])
    if not isinstance(links, list):
        raise EnvironmentRecoveryError("usgs_links_not_a_list")
    if any(isinstance(link, dict) and link.get("rel") == "next" for link in links):
        raise EnvironmentRecoveryError("paginated_usgs_response")
    if "numberReturned" in payload and payload["numberReturned"] != len(features):
        raise EnvironmentRecoveryError("usgs_number_returned_mismatch")
    expected_set = set(expected)
    for pair in expected_set:
        if pair[0] not in PARAMETER_SPECS or pair[1] not in STATISTIC_NAMES:
            raise EnvironmentRecoveryError("unknown_expected_parameter_or_statistic")
    source_sha = sha256_bytes(raw)
    response_timestamp = "" if payload.get("timeStamp") is None else str(payload.get("timeStamp"))
    rows: list[dict] = []
    seen_pairs: Counter[tuple[str, str]] = Counter()
    for feature in features:
        if not isinstance(feature, dict):
            raise EnvironmentRecoveryError("usgs_feature_not_an_object")
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            raise EnvironmentRecoveryError("usgs_feature_missing_properties")
        if properties.get("monitoring_location_id") != site:
            raise EnvironmentRecoveryError("usgs_site_mismatch")
        code = str(properties.get("parameter_code", ""))
        statistic = str(properties.get("statistic_id", ""))
        if (code, statistic) not in expected_set:
            raise EnvironmentRecoveryError(
                f"unexpected_parameter_or_statistic: {code}/{statistic}"
            )
        seen_pairs[(code, statistic)] += 1
        rows.append(_usgs_row(
            properties,
            site=site,
            code=code,
            statistic=statistic,
            year_min=year_min,
            year_max=year_max,
            source_url=source_url,
            source_sha=source_sha,
            retrieved_utc=retrieved_utc,
            response_timestamp=response_timestamp,
        ))
    kept_keys = [
        (row["station"], row["parameter_code"], row["statistic_id"], row["date"])
        for row in rows
        if row["record_status"] in {"valid", "provisional"}
    ]
    if len(kept_keys) != len(set(kept_keys)):
        raise EnvironmentRecoveryError("duplicate_daily_key")
    for pair in expected:
        if seen_pairs[pair] == 0:
            rows.append(_gap_row(
                site=site,
                code=pair[0],
                statistic=pair[1],
                reason=absence_reason,
                source_url=source_url,
                source_sha=source_sha,
                retrieved_utc=retrieved_utc,
                response_timestamp=response_timestamp,
            ))
    frame = pd.DataFrame(rows, columns=USGS_COLUMNS)
    return frame.sort_values(
        ["date", "parameter_code", "statistic_id", "record_status"],
        kind="mergesort",
    ).reset_index(drop=True)


def _usgs_row(
    properties: dict,
    *,
    site: str,
    code: str,
    statistic: str,
    year_min: int,
    year_max: int,
    source_url: str,
    source_sha: str,
    retrieved_utc: str,
    response_timestamp: str,
) -> dict:
    spec = PARAMETER_SPECS[code]
    time_raw = "" if properties.get("time") is None else str(properties.get("time"))
    value_raw = _raw_text(properties.get("value"))
    qualifier = _raw_text(properties.get("qualifier"))
    approval = _approval_text(properties)
    row = _base_row(
        site=site,
        code=code,
        statistic=statistic,
        value_raw=value_raw,
        unit_raw="" if properties.get("unit_of_measure") is None else str(properties.get("unit_of_measure")),
        approval=approval,
        qualifier=qualifier,
        last_modified=_raw_text(properties.get("last_modified")),
        time_series_id=_raw_text(properties.get("time_series_id")),
        time_raw=time_raw,
        source_url=source_url,
        source_sha=source_sha,
        retrieved_utc=retrieved_utc,
        response_timestamp=response_timestamp,
    )
    parsed_day = _calendar_day(time_raw)
    if parsed_day is None:
        return _reject(row, "timestamp_not_a_daily_calendar_date", date_text="", timezone="not_assigned")
    if not year_min <= parsed_day.year <= year_max:
        return _reject(
            row,
            "outside_requested_year",
            date_text=parsed_day.isoformat(),
            timezone="none_daily_calendar_date",
        )
    row["date"] = parsed_day.isoformat()
    row["timezone"] = "none_daily_calendar_date"
    unit_name = spec["units"].get(row["unit_of_measure"])
    if unit_name is None:
        return _reject(row, "unit_not_interchangeable", date_text=row["date"], timezone=row["timezone"])
    row["unit_name"] = unit_name
    sentinel = value_raw.strip().lower()
    if value_raw.strip() == "":
        return _reject(row, "null_value", date_text=row["date"], timezone=row["timezone"], status="missing")
    if sentinel in SENTINEL_VALUES or value_raw.strip() == "-999999":
        return _reject(row, "sentinel_or_remark_not_a_measurement", date_text=row["date"], timezone=row["timezone"])
    try:
        numeric = float(value_raw.strip())
    except (TypeError, ValueError):
        return _reject(row, "unrecognized_value", date_text=row["date"], timezone=row["timezone"])
    if numeric != numeric or numeric in {float("inf"), float("-inf")}:
        return _reject(row, "unrecognized_value", date_text=row["date"], timezone=row["timezone"])
    if numeric == -999999:
        return _reject(row, "sentinel_or_remark_not_a_measurement", date_text=row["date"], timezone=row["timezone"])
    approval_token = approval.strip().lower()
    if approval_token == "approved":
        status = "valid"
    elif approval_token == "provisional":
        status = "provisional"
    else:
        return _reject(row, "unknown_approval_status", date_text=row["date"], timezone=row["timezone"])
    row["value"] = value_raw.strip()
    row["record_status"] = status
    row["exclusion_reason"] = ""
    return row


def _calendar_day(time_raw: str) -> date | None:
    if not DATE_ONLY.fullmatch(time_raw):
        return None
    try:
        return date.fromisoformat(time_raw)
    except ValueError:
        return None


def _base_row(**kwargs) -> dict:
    spec = PARAMETER_SPECS[kwargs["code"]]
    return {
        "date": "",
        "station": kwargs["site"],
        "parameter_code": kwargs["code"],
        "parameter_name": spec["name"],
        "statistic_id": kwargs["statistic"],
        "statistic_name": STATISTIC_NAMES[kwargs["statistic"]],
        "measurement_method": spec["method"],
        "value": "",
        "value_raw": kwargs["value_raw"],
        "unit_of_measure": kwargs["unit_raw"],
        "unit_name": "",
        "approval_status": kwargs["approval"],
        "qualifier": kwargs["qualifier"],
        "last_modified": kwargs["last_modified"],
        "time_series_id": kwargs["time_series_id"],
        "time_raw": kwargs["time_raw"],
        "time_basis": "usgs_daily_calendar_date",
        "timezone": "not_assigned",
        "record_status": "",
        "exclusion_reason": "",
        "source_url": kwargs["source_url"],
        "source_sha256": kwargs["source_sha"],
        "retrieved_utc": kwargs["retrieved_utc"],
        "response_timestamp": kwargs["response_timestamp"],
        "parser_version": PARSER_VERSION,
        "approved_for_training": False,
        "forecast_time_availability_verified": False,
    }


def _reject(row: dict, reason: str, *, date_text: str, timezone: str, status: str = "rejected") -> dict:
    row["date"] = date_text
    row["timezone"] = timezone
    row["value"] = ""
    row["record_status"] = status
    row["exclusion_reason"] = reason
    return row


def _gap_row(**kwargs) -> dict:
    spec = PARAMETER_SPECS[kwargs["code"]]
    return {
        "date": "",
        "station": kwargs["site"],
        "parameter_code": kwargs["code"],
        "parameter_name": spec["name"],
        "statistic_id": kwargs["statistic"],
        "statistic_name": STATISTIC_NAMES[kwargs["statistic"]],
        "measurement_method": spec["method"],
        "value": "",
        "value_raw": "",
        "unit_of_measure": "",
        "unit_name": "",
        "approval_status": "",
        "qualifier": "",
        "last_modified": "",
        "time_series_id": "",
        "time_raw": "",
        "time_basis": "usgs_daily_calendar_date",
        "timezone": "not_assigned",
        "record_status": "missing",
        "exclusion_reason": kwargs["reason"],
        "source_url": kwargs["source_url"],
        "source_sha256": kwargs["source_sha"],
        "retrieved_utc": kwargs["retrieved_utc"],
        "response_timestamp": kwargs["response_timestamp"],
        "parser_version": PARSER_VERSION,
        "approved_for_training": False,
        "forecast_time_availability_verified": False,
    }


def frame_to_csv_bytes(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False).encode("utf-8")


def summarize_usgs_frame(frame: pd.DataFrame) -> list[dict]:
    """Aggregate kept rows. Gap and rejected rows stay out of observed-day counts."""
    if frame.empty:
        return []
    summaries = []
    group_columns = ["station", "parameter_code", "statistic_id"]
    for keys, block in frame.groupby(group_columns, dropna=False, sort=True):
        station, code, statistic = keys
        kept = block[block["record_status"].isin(["valid", "provisional"])].copy()
        numeric = pd.to_numeric(kept["value"], errors="coerce") if len(kept) else pd.Series(dtype=float)
        kept = kept.loc[numeric.notna()].copy()
        dates = sorted(set(kept["date"].astype(str)))
        approved = sorted(set(kept.loc[kept["record_status"].eq("valid"), "date"].astype(str)))
        provisional = sorted(set(kept.loc[kept["record_status"].eq("provisional"), "date"].astype(str)))
        by_year = []
        years = sorted({int(day[:4]) for day in dates}) if dates else []
        for year in years:
            year_dates = [day for day in dates if day.startswith(f"{year}-")]
            year_approved = [day for day in approved if day.startswith(f"{year}-")]
            year_provisional = [day for day in provisional if day.startswith(f"{year}-")]
            first = date.fromisoformat(year_dates[0])
            last = date.fromisoformat(year_dates[-1])
            by_year.append({
                "year": year,
                "observed_days": len(year_dates),
                "approved_days": len(year_approved),
                "provisional_days": len(year_provisional),
                "august_observed_days": sum(1 for day in year_dates if day[5:7] == "08"),
                "first_date": year_dates[0],
                "last_date": year_dates[-1],
                "missing_inside_span": _missing_inside(year_dates),
                "absent_days_before_first": (first - date(year, 1, 1)).days,
                "unpublished_days_after_last": (date(year, 12, 31) - last).days,
            })
        modified = [
            item for item in block["last_modified"].astype(str)
            if item and item.lower() != "nan"
        ]
        summaries.append({
            "station": station,
            "parameter_code": code,
            "parameter_name": PARAMETER_SPECS[code]["name"],
            "statistic_id": statistic,
            "statistic_name": STATISTIC_NAMES[statistic],
            "measurement_method": PARAMETER_SPECS[code]["method"],
            "unit_name": _first_nonblank(kept["unit_name"]) if len(kept) else "",
            "raw_units": sorted({item for item in block["unit_of_measure"].astype(str) if item and item != "nan"}),
            "observed_days": len(dates),
            "approved_days": len(approved),
            "provisional_days": len(provisional),
            "rejected_rows": int(block["record_status"].eq("rejected").sum()),
            "missing_rows": int(block["record_status"].eq("missing").sum()),
            "first_date": dates[0] if dates else "",
            "last_date": dates[-1] if dates else "",
            "missing_inside_span": _missing_inside(dates),
            "by_year": by_year,
            "exclusion_counts": _counts(block.loc[block["exclusion_reason"].astype(str) != "", "exclusion_reason"]),
            "approval_counts": _counts(kept["approval_status"]) if len(kept) else {},
            "last_modified_min": min(modified) if modified else "",
            "last_modified_max": max(modified) if modified else "",
            "source_sha256": _first_nonblank(block["source_sha256"]),
            "source_url": _first_nonblank(block["source_url"]),
            "retrieved_utc": _first_nonblank(block["retrieved_utc"]),
            "response_timestamp": _first_nonblank(block["response_timestamp"]),
            "parser_version": PARSER_VERSION,
            "approved_for_training": False,
            "forecast_time_availability_verified": False,
            "origin": "usgs",
        })
    return summaries


def _missing_inside(dates: list[str]) -> int:
    if len(dates) < 2:
        return 0
    first = date.fromisoformat(dates[0])
    last = date.fromisoformat(dates[-1])
    return (last - first).days + 1 - len(set(dates))


def _counts(series: pd.Series) -> dict[str, int]:
    if series.empty:
        return {}
    return {str(key): int(value) for key, value in series.astype(str).value_counts().sort_index().items()}


def _first_nonblank(series: pd.Series) -> str:
    for value in series.astype(str):
        if value and value.lower() != "nan":
            return value
    return ""


def parse_ndbc_payload(raw: bytes, *, station: str, year: int) -> tuple[pd.DataFrame, dict]:
    """Reuse the historical stdmet parser for gzip or plain header text."""
    if station not in NDBC_STATIONS or not MIN_YEAR <= year <= MAX_YEAR:
        raise EnvironmentRecoveryError("unknown_ndbc_station_or_year")
    if raw.startswith(b"\x1f\x8b"):
        payload = raw
        encoding = "gzip"
    elif raw.lstrip().startswith(b"#"):
        payload = gzip.compress(raw)
        encoding = "stdmet_text_gzipped_for_parser"
    else:
        raise EnvironmentRecoveryError("ndbc_payload_not_gzip_or_stdmet_text")
    frame, audit = parse_ndbc_stdmet(payload, station=station, year=year)
    audit["payload_encoding"] = encoding
    audit["parser_version"] = PARSER_VERSION
    audit["approved_for_training"] = False
    return frame, audit


def reconcile_ndbc(parts: list[dict]) -> tuple[pd.DataFrame, list[dict]]:
    """Keep the earliest QC row when a timestamp is repeated. Realtime loses to QC."""
    ordered = sorted(
        parts,
        key=lambda part: (
            NDBC_PRIORITY[part["source_class"]],
            int(part.get("month_index", 0)),
            part["source_key"],
        ),
    )
    kept_rows: list[dict] = []
    rejected: list[dict] = []
    seen: set[str] = set()
    for part in ordered:
        frame = part["frame"]
        if frame is None or frame.empty:
            continue
        for record in frame.to_dict(orient="records"):
            key = _timestamp_key(record["timestamp_utc"])
            if key in seen:
                reason = (
                    "duplicate_timestamp_prefer_qc_monthly"
                    if part["source_class"] == "realtime2"
                    else "duplicate_timestamp_across_qc_files"
                )
                rejected.append({
                    "timestamp_utc": key,
                    "station": part["station"],
                    "source_key": part["source_key"],
                    "source_class": part["source_class"],
                    "source_url": part["source_url"],
                    "exclusion_reason": reason,
                    "record_status": "rejected",
                    "value": "",
                    "parser_version": PARSER_VERSION,
                    "approved_for_training": False,
                })
                continue
            seen.add(key)
            record["timestamp_utc"] = key
            record["source_key"] = part["source_key"]
            record["source_class"] = part["source_class"]
            record["source_url"] = part["source_url"]
            record["source_sha256"] = part["source_sha256"]
            record["retrieved_utc"] = part["retrieved_utc"]
            record["parser_version"] = PARSER_VERSION
            record["record_status"] = "valid"
            record["approved_for_training"] = False
            record["forecast_time_availability_verified"] = False
            record["timezone"] = "UTC"
            kept_rows.append(record)
    kept = pd.DataFrame(kept_rows)
    if not kept.empty:
        kept = kept.sort_values(["station", "timestamp_utc"], kind="mergesort").reset_index(drop=True)
    return kept, rejected


def _timestamp_key(value) -> str:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    else:
        stamp = stamp.tz_convert("UTC")
    return stamp.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def parse_series_catalog(raw: bytes) -> list[dict]:
    text = raw.decode("utf-8")
    content = [line for line in text.splitlines() if line and not line.startswith("#")]
    if len(content) < 3:
        raise EnvironmentRecoveryError("usgs_series_catalog_missing_rows")
    header = content[0].split("\t")
    if "parm_cd" not in header or "data_type_cd" not in header:
        raise EnvironmentRecoveryError("usgs_series_catalog_header_missing")
    rows = []
    for line in content[2:]:
        parts = line.split("\t")
        if len(parts) != len(header):
            continue
        rows.append(dict(zip(header, parts)))
    return rows


def catalog_gap_notes(rows: list[dict]) -> list[dict]:
    """Describe series that must not be merged into the staged daily statistics."""
    notes = []
    interesting = {"00060", "00010", "63680"}
    for row in rows:
        code = row.get("parm_cd", "")
        if code not in interesting:
            continue
        kind = row.get("data_type_cd", "")
        statistic = row.get("stat_cd", "")
        location = row.get("loc_web_ds", "")
        note = {
            "station": USGS_SITE,
            "data_type": kind,
            "parameter_code": code,
            "statistic_id": statistic,
            "begin_date": row.get("begin_date", ""),
            "end_date": row.get("end_date", ""),
            "count": row.get("count_nu", ""),
            "time_series_id": row.get("ts_id", ""),
            "location_description": location,
            "staged": False,
        }
        if kind == "dv" and code == "63680" and statistic == "00003":
            note["reason"] = "daily_mean_turbidity_not_in_series_catalog"
            notes.append(note)
        elif kind == "dv" and code == "00010" and statistic == "00003":
            note["reason"] = "daily_mean_temperature_series_ends_before_recovery_window"
            note["staged_reason"] = "not_staged_as_a_2014_2026_daily_mean"
            notes.append(note)
        elif kind == "qw":
            note["reason"] = "discrete_water_quality_sample_not_a_daily_statistic"
            notes.append(note)
        elif kind == "uv":
            note["reason"] = "instantaneous_series_not_merged_with_daily_statistics"
            notes.append(note)
        elif kind == "dv" and code == "63680" and location.strip() == "[(2)]":
            note["reason"] = "earlier_turbidity_generation_ended_before_2014"
            notes.append(note)
    if not any(item["parameter_code"] == "63680" and item["statistic_id"] == "00003" for item in notes):
        notes.append({
            "station": USGS_SITE,
            "data_type": "dv",
            "parameter_code": "63680",
            "statistic_id": "00003",
            "reason": "daily_mean_turbidity_row_absent_from_series_catalog",
            "staged": False,
        })
    return notes


def default_recovery_requests(year: int = 2026) -> list[dict]:
    """Official URLs for the configured station only. 2027 is not requested."""
    if year != 2026:
        raise EnvironmentRecoveryError("recovery_capture_year_is_2026")
    requests = [{
        "key": "usgs_14246900_series_catalog",
        "kind": "catalog",
        "url": SERIES_CATALOG_URL,
        "station": USGS_SITE,
    }]
    turbidity_windows = [
        ("2014-01-01", "2014-12-31", "2014"),
        ("2015-01-01", "2026-12-31", "2015_2026"),
    ]
    for statistic in ("00001", "00002", "00008"):
        for start, end, label in turbidity_windows:
            requests.append({
                "key": f"usgs_14246900_63680_{statistic}_{label}",
                "kind": "usgs",
                "url": usgs_daily_url(
                    parameter_code="63680", statistic_id=statistic, start=start, end=end,
                ),
                "station": USGS_SITE,
                "parameter_code": "63680",
                "statistic_id": statistic,
                "year_min": int(start[:4]),
                "year_max": int(end[:4]),
                "expected": (("63680", statistic),),
                "absence_reason": "absent_from_source_response",
                "allow_split": label == "2015_2026",
            })
    requests.append({
        "key": "usgs_14246900_00060_00003_2026",
        "kind": "usgs",
        "url": usgs_daily_url(
            parameter_code="00060", statistic_id="00003", start="2026-01-01", end="2026-12-31",
        ),
        "station": USGS_SITE,
        "parameter_code": "00060",
        "statistic_id": "00003",
        "year_min": 2026,
        "year_max": 2026,
        "expected": (("00060", "00003"),),
        "absence_reason": "absent_from_source_response",
        "allow_split": False,
    })
    for code, reason in (
        ("00010", "no_daily_mean_published_in_requested_window"),
        ("63680", "no_daily_mean_published_in_requested_window"),
    ):
        requests.append({
            "key": f"usgs_14246900_{code}_00003_2014_2026",
            "kind": "usgs",
            "url": usgs_daily_url(
                parameter_code=code, statistic_id="00003", start="2014-01-01", end="2026-12-31",
            ),
            "station": USGS_SITE,
            "parameter_code": code,
            "statistic_id": "00003",
            "year_min": 2014,
            "year_max": 2026,
            "expected": ((code, "00003"),),
            "absence_reason": reason,
            "allow_split": False,
        })
    for station in NDBC_STATIONS:
        requests.append({
            "key": f"ndbc_{station}_historical_2026",
            "kind": "ndbc",
            "url": (
                "https://www.ndbc.noaa.gov/data/historical/stdmet/"
                f"{station}h2026.txt.gz"
            ),
            "station": station,
            "year": 2026,
            "source_class": "qc_yearly",
            "month_index": 0,
        })
        for index, (name, code) in enumerate(NDBC_MONTHS, start=1):
            requests.append({
                "key": f"ndbc_{station}_2026_{name}",
                "kind": "ndbc_month",
                "urls": [
                    f"https://www.ndbc.noaa.gov/data/stdmet/{name}/{station}{code}2026.txt.gz",
                    f"https://www.ndbc.noaa.gov/data/stdmet/{name}/{station}.txt",
                ],
                "station": station,
                "year": 2026,
                "source_class": "qc_monthly",
                "month_index": index,
                "month": name,
            })
        requests.append({
            "key": f"ndbc_{station}_realtime2_2026",
            "kind": "ndbc",
            "url": f"https://www.ndbc.noaa.gov/data/realtime2/{station}.txt",
            "station": station,
            "year": 2026,
            "source_class": "realtime2",
            "month_index": 99,
        })
    return requests


def inventory_pinned_usgs(
    archive_dir: Path,
    output_dir: Path,
    *,
    retrieved_utc: str,
    protected: list[Path] | None = None,
) -> dict:
    """Read pinned yearly JSON files and write a separate parsed inventory."""
    archive_dir = Path(archive_dir)
    output_dir = Path(output_dir)
    assert_safe_output(output_dir, [archive_dir, *(protected or [])])
    years = []
    series: list[dict] = []
    failures = []
    for year in range(2014, 2026):
        raw_path = archive_dir / f"usgs_lower_columbia_daily_{year}_raw.json"
        staged_path = archive_dir / f"usgs_lower_columbia_daily_{year}_staged.csv"
        audit_path = archive_dir / f"environment_{year}_audit.json"
        entry = {"year": year, "raw_path": str(raw_path), "status": "not_on_disk"}
        if not raw_path.is_file():
            years.append(entry)
            failures.append({
                "key": f"pinned_usgs_{year}",
                "status": "not_on_disk",
                "error": "pinned_raw_json_absent",
            })
            continue
        before_hash = sha256_file(raw_path)
        before_bytes = raw_path.read_bytes()
        try:
            payload = json.loads(before_bytes)
            link = assert_self_link_matches(
                payload,
                site=USGS_SITE,
                parameter_codes=tuple(code for code, _ in PINNED_PAIRS),
                statistic_ids=("00003",),
                year=year,
            )
            frame = parse_usgs_daily_response(
                before_bytes,
                site=USGS_SITE,
                year_min=year,
                year_max=year,
                expected=PINNED_PAIRS,
                source_url=link["href"],
                retrieved_utc=retrieved_utc,
                absence_reason="absent_from_archived_daily_mean_response",
            )
        except (EnvironmentRecoveryError, json.JSONDecodeError, OSError) as exc:
            entry["status"] = "parse_failed"
            entry["error"] = f"{type(exc).__name__}: {exc}"
            years.append(entry)
            failures.append({"key": f"pinned_usgs_{year}", "status": "parse_failed", "error": entry["error"]})
            continue
        if sha256_file(raw_path) != before_hash or raw_path.read_bytes() != before_bytes:
            raise EnvironmentRecoveryError("pinned_archive_changed_during_read")
        csv_info = write_versioned(
            output_dir / "pinned_usgs" / f"usgs_14246900_{year}_observations.csv",
            frame_to_csv_bytes(frame),
        )
        summaries = summarize_usgs_frame(frame)
        for item in summaries:
            item["origin"] = "pinned_archive_reparse"
            item["year_file"] = year
            _fill_empty_years(item, year, year)
        staged_match = _staged_discharge_match(staged_path, frame)
        audit_match = _audit_hash_match(audit_path, before_hash)
        entry.update({
            "status": "parsed",
            "sha256": before_hash,
            "bytes": len(before_bytes),
            "source_url": link["href"],
            "response_timestamp": "" if payload.get("timeStamp") is None else str(payload.get("timeStamp")),
            "observations_csv": csv_info,
            "staged_discharge_match": staged_match,
            "audit_sha256_match": audit_match,
            "series": summaries,
        })
        if staged_match.get("match") is False or audit_match.get("match") is False:
            failures.append({
                "key": f"pinned_usgs_{year}",
                "status": "conflict",
                "error": "pinned_reparse_disagrees_with_existing_audit_or_staged_table",
            })
        years.append(entry)
        series.extend(summaries)
    report = {
        "parser_version": PARSER_VERSION,
        "station": USGS_SITE,
        "approved_for_training": False,
        "forecast_time_availability_verified": False,
        "retrieved_utc_for_reparse": retrieved_utc,
        "reparse_is_not_a_new_download": True,
        "years": years,
        "series": series,
        "failures": failures,
    }
    write_versioned(
        output_dir / "pinned_usgs" / "pinned_inventory.json",
        _dumps(report),
    )
    return report


def _staged_discharge_match(staged_path: Path, frame: pd.DataFrame) -> dict:
    if not staged_path.is_file():
        return {"match": False, "error": "staged_csv_absent"}
    staged = pd.read_csv(staged_path, dtype=str)
    codes = set(staged["parameter_code"].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(5))
    kept = frame[
        frame["parameter_code"].eq("00060")
        & frame["statistic_id"].eq("00003")
        & frame["record_status"].isin(["valid", "provisional"])
    ]
    return {
        "match": codes == {"00060"} and len(staged) == len(kept),
        "staged_rows": int(len(staged)),
        "reparsed_kept_discharge_rows": int(len(kept)),
        "staged_parameter_codes": sorted(codes),
    }


def _audit_hash_match(audit_path: Path, raw_sha: str) -> dict:
    if not audit_path.is_file():
        return {"match": False, "error": "audit_absent"}
    audit = json.loads(audit_path.read_text())
    recorded = (
        (audit.get("sources") or {})
        .get("usgs_lower_columbia_daily", {})
        .get("sha256")
    )
    return {
        "match": recorded == raw_sha,
        "recorded_sha256": recorded,
        "file_sha256": raw_sha,
        "original_retrieved_utc": audit.get("retrieved_utc", ""),
    }


def capture_requests(
    requests: list[dict],
    output_dir: Path,
    fetch,
    *,
    clock: _Clock | None = None,
    pause=time.sleep,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
    refresh: bool = False,
    protected: list[Path] | None = None,
) -> dict:
    """Capture each request independently. One failure does not cancel the others."""
    output_dir = Path(output_dir)
    assert_safe_output(output_dir, protected or [])
    clock = clock or _Clock()
    last_network = 0.0
    outcomes = []
    ndbc_parts: list[dict] = []
    series: list[dict] = []
    for spec in requests:
        if spec["kind"] == "usgs" and spec.get("allow_split"):
            outcome, children = _capture_usgs_with_split(
                spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network,
            )
            outcomes.append(outcome)
            outcomes.extend(children["outcomes"])
            series.extend(children["series"])
            last_network = children["last_network"]
            print(f"{outcome['key']}: {outcome['status']}", flush=True)
            for child in children["outcomes"]:
                print(f"{child['key']}: {child['status']}", flush=True)
            continue
        outcome, part, summaries, last_network = _execute_one(
            spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network,
        )
        outcomes.append(outcome)
        print(f"{outcome['key']}: {outcome['status']}", flush=True)
        if part is not None:
            ndbc_parts.append(part)
        series.extend(summaries)
    ndbc_report = _write_ndbc_reconciled(ndbc_parts, output_dir)
    failures = [
        item for item in outcomes
        if item["status"] in {"failed", "parse_failed", "rejected_truncated"}
    ]
    return {
        "parser_version": PARSER_VERSION,
        "approved_for_training": False,
        "approved_for_modeling": False,
        "forecast_time_availability_verified": False,
        "downloaded_today_is_not_historical_availability": True,
        "generated_utc": clock.iso(),
        "outcomes": outcomes,
        "series": series,
        "ndbc": ndbc_report,
        "failures": failures,
    }


def _capture_usgs_with_split(spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network):
    outcome, _part, summaries, last_network = _execute_one(
        spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network,
    )
    children = {"outcomes": [], "series": [], "last_network": last_network}
    if outcome["status"] != "rejected_truncated":
        children["series"] = summaries
        return outcome, children
    outcome["status"] = "split_not_used_as_observations"
    outcome["observations_used"] = False
    split_series = []
    split_outcomes = []
    for year in range(int(spec["year_min"]), int(spec["year_max"]) + 1):
        child = dict(spec)
        child["key"] = f"{spec['key']}_{year}"
        child["url"] = usgs_daily_url(
            parameter_code=spec["parameter_code"],
            statistic_id=spec["statistic_id"],
            start=f"{year}-01-01",
            end=f"{year}-12-31",
        )
        child["year_min"] = year
        child["year_max"] = year
        child["allow_split"] = False
        child_outcome, _part, child_summaries, last_network = _execute_one(
            child, output_dir, fetch, clock, pause, min_interval, refresh, last_network,
        )
        split_outcomes.append(child_outcome)
        split_series.extend(child_summaries)
    children["outcomes"] = split_outcomes
    children["series"] = split_series
    children["last_network"] = last_network
    return outcome, children


def _execute_one(spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network):
    kind = spec["kind"]
    if kind == "ndbc_month":
        return _execute_month(spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network)
    cached = None if refresh else _load_cache(output_dir, spec["key"])
    if cached is not None:
        result = cached
        cache_hit = True
    else:
        last_network = _pace(last_network, min_interval, pause)
        try:
            result = fetch(spec["url"])
        except (SourceRequestError, EnvironmentRecoveryError, OSError) as exc:
            outcome = _failure_outcome(spec, exc)
            return outcome, None, [], last_network
        cache_hit = False
        if result.http_status == 200 and result.body:
            _store_cache(output_dir, spec["key"], spec["url"], result)
    return _parse_cached_result(spec, result, output_dir, cache_hit, last_network)


def _execute_month(spec, output_dir, fetch, clock, pause, min_interval, refresh, last_network):
    cached = None if refresh else _load_cache(output_dir, spec["key"])
    if cached is not None:
        return _parse_cached_result(spec, cached, output_dir, True, last_network)
    attempts = []
    chosen = None
    transport_errors = []
    for url in spec["urls"]:
        last_network = _pace(last_network, min_interval, pause)
        try:
            result = fetch(url)
        except (SourceRequestError, EnvironmentRecoveryError, OSError) as exc:
            transport_errors.append(f"{type(exc).__name__}: {exc}")
            attempts.append({"url": url, "status": "failed", "error": transport_errors[-1]})
            continue
        attempts.append({"url": url, "http_status": result.http_status, "retrieved_utc": result.retrieved_utc})
        if result.http_status == 404:
            continue
        chosen = result
        break
    if chosen is None and transport_errors:
        outcome = _failure_outcome(spec, SourceRequestError(transport_errors[-1], url=spec["urls"][-1]))
        outcome["attempts_detail"] = attempts
        return outcome, None, [], last_network
    if chosen is None:
        marker = {
            "key": spec["key"],
            "status": "absent",
            "http_status": 404,
            "urls": list(spec["urls"]),
            "attempts_detail": attempts,
            "retrieved_utc": attempts[-1].get("retrieved_utc", clock.iso()) if attempts else clock.iso(),
            "parser_version": PARSER_VERSION,
        }
        write_versioned(output_dir / "markers" / f"{spec['key']}.json", _dumps(marker))
        outcome = {
            "key": spec["key"],
            "kind": spec["kind"],
            "station": spec.get("station", ""),
            "url": spec["urls"][-1],
            "urls": list(spec["urls"]),
            "status": "absent",
            "http_status": 404,
            "cache_hit": False,
            "sha256": "",
            "bytes": 0,
            "retrieved_utc": marker["retrieved_utc"],
            "error": "",
            "parser_version": PARSER_VERSION,
            "observations_used": False,
        }
        return outcome, None, [], last_network
    _store_cache(output_dir, spec["key"], chosen.url, chosen)
    outcome, part, summaries, last_network = _parse_cached_result(
        spec, chosen, output_dir, False, last_network,
    )
    outcome["attempts_detail"] = attempts
    return outcome, part, summaries, last_network


def _parse_cached_result(spec, result: FetchResult, output_dir: Path, cache_hit: bool, last_network: float):
    outcome = {
        "key": spec["key"],
        "kind": spec["kind"],
        "station": spec.get("station", ""),
        "url": result.url,
        "status": "failed",
        "http_status": result.http_status,
        "cache_hit": cache_hit,
        "sha256": sha256_bytes(result.body) if result.body else "",
        "bytes": len(result.body),
        "retrieved_utc": result.retrieved_utc,
        "header_date": result.header_date,
        "header_last_modified": result.header_last_modified,
        "attempts": result.attempts,
        "error": result.error,
        "parser_version": PARSER_VERSION,
        "observations_used": False,
        "parameter_code": spec.get("parameter_code", ""),
        "statistic_id": spec.get("statistic_id", ""),
    }
    if result.http_status == 404:
        outcome["status"] = "absent"
        if not cache_hit:
            marker = {
                "key": spec["key"],
                "url": result.url,
                "status": "absent",
                "http_status": 404,
                "retrieved_utc": result.retrieved_utc,
                "parser_version": PARSER_VERSION,
            }
            write_versioned(output_dir / "markers" / f"{spec['key']}.json", _dumps(marker))
        return outcome, None, [], last_network
    if result.http_status != 200:
        outcome["status"] = "failed"
        outcome["error"] = outcome["error"] or f"http_{result.http_status}"
        return outcome, None, [], last_network
    if spec["kind"] == "catalog":
        try:
            rows = parse_series_catalog(result.body)
        except EnvironmentRecoveryError as exc:
            outcome["status"] = "parse_failed"
            outcome["error"] = str(exc)
            return outcome, None, [], last_network
        notes = catalog_gap_notes(rows)
        outcome["status"] = "catalog_parsed"
        outcome["catalog_rows"] = len(rows)
        outcome["gap_notes"] = notes
        write_versioned(output_dir / "staged" / f"{spec['key']}_gap_notes.json", _dumps(notes))
        return outcome, None, [], last_network
    if spec["kind"] == "usgs":
        try:
            payload = json.loads(result.body)
            found = assert_self_link_matches(
                payload,
                site=spec["station"],
                parameter_codes=(spec["parameter_code"],),
                statistic_ids=(spec["statistic_id"],),
            )
            window = found["datetime"]
            if f"{spec['year_min']}-01-01" not in window or f"{spec['year_max']}-12-31" not in window:
                raise EnvironmentRecoveryError("usgs_self_link_window_mismatch")
            frame = parse_usgs_daily_response(
                result.body,
                site=spec["station"],
                year_min=spec["year_min"],
                year_max=spec["year_max"],
                expected=tuple(tuple(pair) for pair in spec["expected"]),
                source_url=result.url,
                retrieved_utc=result.retrieved_utc,
                absence_reason=spec.get("absence_reason", "absent_from_source_response"),
            )
        except (EnvironmentRecoveryError, json.JSONDecodeError) as exc:
            message = str(exc)
            outcome["status"] = "rejected_truncated" if message == "paginated_usgs_response" else "parse_failed"
            outcome["error"] = message
            return outcome, None, [], last_network
        info = write_versioned(
            output_dir / "staged" / f"{spec['key']}.csv",
            frame_to_csv_bytes(frame),
        )
        summaries = summarize_usgs_frame(frame)
        for item in summaries:
            item["origin"] = "downloaded"
            item["request_key"] = spec["key"]
            item["header_date"] = result.header_date
            item["header_last_modified"] = result.header_last_modified
            _fill_empty_years(item, spec["year_min"], spec["year_max"])
        outcome["status"] = "staged"
        outcome["observations_used"] = True
        outcome["staged"] = info
        outcome["n_rows"] = int(len(frame))
        return outcome, None, summaries, last_network
    try:
        frame, audit = parse_ndbc_payload(result.body, station=spec["station"], year=spec["year"])
    except (EnvironmentRecoveryError, NdbcFormatError, ValueError) as exc:
        outcome["status"] = "parse_failed"
        outcome["error"] = f"{type(exc).__name__}: {exc}"
        return outcome, None, [], last_network
    outcome["status"] = "staged"
    outcome["observations_used"] = True
    outcome["ndbc_audit"] = {
        "raw_observation_rows": audit.get("raw_observation_rows"),
        "excluded_prior_year_boundary_rows": audit.get("excluded_prior_year_boundary_rows"),
        "excluded_boundary_observations": audit.get("excluded_boundary_observations"),
        "field_valid_rows": audit.get("field_valid_rows"),
        "field_days_with_measurement": audit.get("field_days_with_measurement"),
        "payload_encoding": audit.get("payload_encoding"),
        "time_available_at_forecast_verified": False,
    }
    part = {
        "station": spec["station"],
        "source_class": spec["source_class"],
        "source_key": spec["key"],
        "source_url": result.url,
        "source_sha256": outcome["sha256"],
        "retrieved_utc": result.retrieved_utc,
        "month_index": spec.get("month_index", 0),
        "frame": frame,
        "audit": audit,
    }
    return outcome, part, [], last_network


def _write_ndbc_reconciled(parts: list[dict], output_dir: Path) -> dict:
    by_station: dict[str, list[dict]] = {}
    for part in parts:
        by_station.setdefault(part["station"], []).append(part)
    stations = []
    for station in sorted(by_station):
        kept, rejected = reconcile_ndbc(by_station[station])
        entry = {
            "station": station,
            "kept_rows": int(len(kept)),
            "rejected_duplicate_rows": len(rejected),
            "approved_for_training": False,
            "forecast_time_availability_verified": False,
            "timezone": "UTC",
            "variables": [],
        }
        if not kept.empty:
            observations = write_versioned(
                output_dir / "staged" / f"ndbc_{station}_2026_observations.csv",
                frame_to_csv_bytes(kept),
            )
            daily = summarize_ndbc_daily(kept)
            daily_info = write_versioned(
                output_dir / "staged" / f"ndbc_{station}_2026_daily.csv",
                frame_to_csv_bytes(daily),
            )
            entry["observations"] = observations
            entry["daily"] = daily_info
            entry["variables"] = _ndbc_variable_coverage(daily)
        if rejected:
            entry["rejected_duplicates"] = write_versioned(
                output_dir / "staged" / f"ndbc_{station}_2026_rejected_duplicates.csv",
                frame_to_csv_bytes(pd.DataFrame(rejected)),
            )
        write_versioned(
            output_dir / "staged" / f"ndbc_{station}_2026_audit.json",
            _dumps(entry),
        )
        stations.append(entry)
    return {"stations": stations}


def _fill_empty_years(item: dict, year_min: int, year_max: int) -> None:
    if item.get("by_year"):
        return
    item["observed_days"] = 0
    item["approved_days"] = 0
    item["provisional_days"] = 0
    item["by_year"] = [
        {
            "year": year,
            "observed_days": 0,
            "approved_days": 0,
            "provisional_days": 0,
            "august_observed_days": 0,
            "first_date": "",
            "last_date": "",
            "missing_inside_span": 0,
            "absent_days_before_first": None,
            "unpublished_days_after_last": None,
        }
        for year in range(year_min, year_max + 1)
    ]


def _ndbc_variable_coverage(daily: pd.DataFrame) -> list[dict]:
    variables = []
    for name in ("wspd", "gst", "wvht", "dpd", "apd", "pres", "atmp", "wtmp"):
        count_col = f"{name}_valid_samples"
        mean_col = f"{name}_daily_mean"
        counts = pd.to_numeric(daily[count_col], errors="coerce")
        means = pd.to_numeric(daily[mean_col], errors="coerce")
        valid = counts.fillna(0).gt(0)
        dates = sorted(set(daily.loc[valid, "date_utc"].astype(str)))
        false_zero = int((counts.fillna(0).eq(0) & means.eq(0)).sum())
        variables.append({
            "variable": name,
            "valid_days": int(valid.sum()),
            "first_date": dates[0] if dates else "",
            "last_date": dates[-1] if dates else "",
            "missing_inside_span": _missing_inside(dates),
            "august_valid_days": sum(1 for day in dates if day[5:7] == "08"),
            "false_zero_days": false_zero,
            "missing_is_not_zero": True,
        })
    return variables


def _pace(last_network: float, min_interval: float, pause) -> float:
    if last_network and min_interval > 0:
        remaining = min_interval - (time.monotonic() - last_network)
        if remaining > 0:
            pause(remaining)
    return time.monotonic()


def _failure_outcome(spec: dict, exc: Exception) -> dict:
    status = getattr(exc, "http_status", None)
    return {
        "key": spec["key"],
        "kind": spec["kind"],
        "station": spec.get("station", ""),
        "url": spec.get("url", ""),
        "status": "failed",
        "http_status": status,
        "cache_hit": False,
        "sha256": "",
        "bytes": 0,
        "retrieved_utc": "",
        "error": f"{type(exc).__name__}: {exc}",
        "parser_version": PARSER_VERSION,
        "observations_used": False,
    }


def _cache_paths(output_dir: Path, key: str) -> tuple[Path, Path]:
    raw_path = output_dir / "raw" / f"{key}.bin"
    return raw_path, Path(str(raw_path) + ".meta.json")


def _store_cache(output_dir: Path, key: str, url: str, result: FetchResult) -> None:
    raw_path, meta_path = _cache_paths(output_dir, key)
    written = write_versioned(raw_path, result.body)
    meta = {
        "key": key,
        "url": url,
        "http_status": result.http_status,
        "sha256": written["sha256"],
        "bytes": written["bytes"],
        "retrieved_utc": result.retrieved_utc,
        "header_date": result.header_date,
        "header_last_modified": result.header_last_modified,
        "attempts": result.attempts,
        "parser_version": PARSER_VERSION,
        "raw_path": written["path"],
    }
    write_versioned(meta_path, _dumps(meta))


def _load_cache(output_dir: Path, key: str) -> FetchResult | None:
    raw_path, meta_path = _cache_paths(output_dir, key)
    if not raw_path.is_file() or not meta_path.is_file():
        marker = output_dir / "markers" / f"{key}.json"
        if marker.is_file():
            meta = json.loads(marker.read_text())
            if meta.get("status") == "absent":
                return FetchResult(
                    url=meta.get("url") or (meta.get("urls") or [""])[-1],
                    http_status=404,
                    body=b"",
                    retrieved_utc=meta.get("retrieved_utc", ""),
                    attempts=1,
                    error="http_404",
                )
        return None
    meta = json.loads(meta_path.read_text())
    body = raw_path.read_bytes()
    if sha256_bytes(body) != meta.get("sha256"):
        return None
    return FetchResult(
        url=meta.get("url", ""),
        http_status=int(meta.get("http_status", 200)),
        body=body,
        retrieved_utc=meta.get("retrieved_utc", ""),
        attempts=int(meta.get("attempts", 1)),
        header_date=meta.get("header_date", ""),
        header_last_modified=meta.get("header_last_modified", ""),
    )


def build_coverage_comparison(
    *,
    before_environment: dict,
    pinned: dict,
    captured: dict | None,
    frozen: dict,
) -> dict:
    captured = captured or {
        "outcomes": [],
        "series": [],
        "ndbc": {"stations": []},
        "failures": [],
    }
    before_rows = _before_rows(before_environment)
    after_rows = []
    for item in pinned.get("series", []):
        after_rows.extend(_expand_series(item, origin="pinned_archive_reparse"))
    for item in captured.get("series", []):
        after_rows.extend(_expand_series(item, origin="downloaded"))
    for station in (captured.get("ndbc") or {}).get("stations", []):
        after_rows.extend(_expand_ndbc(station))
    changes = _pair_changes(before_rows, after_rows)
    gaps = _remaining_gaps(pinned, captured, after_rows)
    conflicts = _conflicts(pinned, captured)
    failures = list(pinned.get("failures", [])) + list(captured.get("failures", []))
    report = {
        "parser_version": PARSER_VERSION,
        "role": "environment_recovery_coverage_comparison",
        "approved_for_training": False,
        "approved_for_modeling": False,
        "forecast_time_availability_verified": False,
        "new_data_status": "unapproved_for_training",
        "downloaded_today_is_not_historical_availability": True,
        "stations": {"usgs": USGS_SITE, "ndbc": list(NDBC_STATIONS)},
        "stations_not_substituted": [
            "USGS Bonneville temperature",
            "NOAA Astoria 9439040",
            "NOAA Longview 9440422",
        ],
        "frozen": frozen,
        "before_note": (
            "Previous staged USGS tables contain discharge 00060 statistic 00003 only. "
            "Temperature 00010 and turbidity 63680 were requested in those responses and "
            "have no observation features. That absence is not a zero measurement. "
            "2026 USGS and NDBC files were not on disk."
        ),
        "changes": changes,
        "remaining_gaps": gaps,
        "source_failures": failures,
        "conflicts": conflicts,
        "pinned_year_checks": [
            {
                "year": item["year"],
                "status": item["status"],
                "sha256": item.get("sha256"),
                "staged_discharge_match": item.get("staged_discharge_match"),
                "audit_sha256_match": item.get("audit_hash_match") or item.get("audit_sha256_match"),
            }
            for item in pinned.get("years", [])
        ],
        "capture_outcomes": [
            {key: value for key, value in outcome.items() if key != "gap_notes"}
            for outcome in captured.get("outcomes", [])
        ],
    }
    for outcome, slim in zip(captured.get("outcomes", []), report["capture_outcomes"]):
        if outcome.get("gap_notes"):
            slim["gap_note_count"] = len(outcome["gap_notes"])
            slim["gap_notes"] = outcome["gap_notes"]
    return report


def _before_rows(environment: dict) -> list[dict]:
    rows = []
    for item in environment.get("usgs_by_year", []):
        year = int(item["year"])
        if item.get("status") == "not_on_disk":
            for code in ("00060", "00010", "63680"):
                rows.append({
                    "station": USGS_SITE,
                    "parameter_code": code,
                    "statistic_id": "00003",
                    "year": year,
                    "before_status": "not_on_disk",
                    "before_observed_days": None,
                })
            continue
        for code, label in BEFORE_CODE_LABELS.items():
            parameter = (item.get("parameters") or {}).get(label, {})
            on_table = bool(parameter.get("on_staged_table"))
            rows.append({
                "station": USGS_SITE,
                "parameter_code": code,
                "statistic_id": "00003",
                "year": year,
                "before_status": "present" if on_table else "missing_from_staged_table",
                "before_observed_days": int(parameter.get("valid_days", 0)) if on_table else 0,
                "before_reading": (
                    "numeric_days_on_staged_table"
                    if on_table
                    else "source_staged_table_has_no_observations_for_parameter"
                ),
            })
    return rows


def _expand_series(item: dict, *, origin: str) -> list[dict]:
    rows = []
    years = item.get("by_year") or []
    if not years and item.get("observed_days", 0) == 0:
        rows.append({
            "station": item["station"],
            "parameter_code": item["parameter_code"],
            "statistic_id": item["statistic_id"],
            "statistic_name": item["statistic_name"],
            "measurement_method": item["measurement_method"],
            "year": None,
            "after_observed_days": 0,
            "after_approved_days": 0,
            "after_provisional_days": 0,
            "first_date": "",
            "last_date": "",
            "missing_inside_span": 0,
            "origin": origin,
            "unit_name": item.get("unit_name", ""),
            "raw_units": item.get("raw_units", []),
            "source_sha256": item.get("source_sha256", ""),
            "retrieved_utc": item.get("retrieved_utc", ""),
        })
        return rows
    for year_row in years:
        rows.append({
            "station": item["station"],
            "parameter_code": item["parameter_code"],
            "statistic_id": item["statistic_id"],
            "statistic_name": item["statistic_name"],
            "measurement_method": item["measurement_method"],
            "year": year_row["year"],
            "after_observed_days": year_row["observed_days"],
            "after_approved_days": year_row["approved_days"],
            "after_provisional_days": year_row["provisional_days"],
            "august_observed_days": year_row["august_observed_days"],
            "first_date": year_row["first_date"],
            "last_date": year_row["last_date"],
            "missing_inside_span": year_row["missing_inside_span"],
            "origin": origin,
            "unit_name": item.get("unit_name", ""),
            "raw_units": item.get("raw_units", []),
            "source_sha256": item.get("source_sha256", ""),
            "retrieved_utc": item.get("retrieved_utc", ""),
            "exclusion_counts": item.get("exclusion_counts", {}),
        })
    return rows


def _expand_ndbc(station_report: dict) -> list[dict]:
    rows = []
    for variable in station_report.get("variables", []):
        rows.append({
            "station": station_report["station"],
            "parameter_code": variable["variable"],
            "statistic_id": "utc_daily_valid_sample",
            "year": 2026,
            "after_observed_days": variable["valid_days"],
            "after_approved_days": variable["valid_days"],
            "after_provisional_days": 0,
            "first_date": variable["first_date"],
            "last_date": variable["last_date"],
            "missing_inside_span": variable["missing_inside_span"],
            "august_observed_days": variable["august_valid_days"],
            "false_zero_days": variable["false_zero_days"],
            "origin": "downloaded",
            "measurement_method": "ndbc_stdmet",
            "timezone": "UTC",
        })
    return rows


def _pair_changes(before_rows: list[dict], after_rows: list[dict]) -> list[dict]:
    after_index: dict[tuple, dict] = {}
    for row in after_rows:
        key = (row["station"], row["parameter_code"], row["statistic_id"], row.get("year"))
        current = after_index.get(key)
        if current is None or (row.get("after_observed_days") or 0) > (current.get("after_observed_days") or 0):
            after_index[key] = row
    changes = []
    seen = set()
    for before in before_rows:
        key = (before["station"], before["parameter_code"], before["statistic_id"], before.get("year"))
        after = after_index.get(key, {})
        seen.add(key)
        before_days = before.get("before_observed_days")
        after_days = after.get("after_observed_days")
        if before["before_status"] == "not_on_disk":
            newly = after_days
        elif after_days is None:
            newly = None
        else:
            newly = after_days - int(before_days or 0)
        if not after:
            after_status = "still_absent"
        elif not after_days:
            after_status = "absent_confirmed"
        else:
            after_status = "observed"
        changes.append({
            **before,
            "after_status": after_status,
            "after_observed_days": after_days,
            "after_approved_days": after.get("after_approved_days"),
            "after_provisional_days": after.get("after_provisional_days"),
            "newly_observed_days": newly,
            "first_date": after.get("first_date", ""),
            "last_date": after.get("last_date", ""),
            "missing_inside_span": after.get("missing_inside_span"),
            "origin": after.get("origin", ""),
            "unit_name": after.get("unit_name", ""),
        })
    for key, after in after_index.items():
        if key in seen:
            continue
        changes.append({
            "station": after["station"],
            "parameter_code": after["parameter_code"],
            "statistic_id": after["statistic_id"],
            "statistic_name": after.get("statistic_name", ""),
            "measurement_method": after.get("measurement_method", ""),
            "year": after.get("year"),
            "before_status": "not_staged",
            "before_observed_days": None,
            "after_status": "observed" if after.get("after_observed_days") else "absent_confirmed",
            "after_observed_days": after.get("after_observed_days"),
            "after_approved_days": after.get("after_approved_days"),
            "after_provisional_days": after.get("after_provisional_days"),
            "newly_observed_days": after.get("after_observed_days"),
            "first_date": after.get("first_date", ""),
            "last_date": after.get("last_date", ""),
            "missing_inside_span": after.get("missing_inside_span"),
            "august_observed_days": after.get("august_observed_days"),
            "origin": after.get("origin", ""),
            "unit_name": after.get("unit_name", ""),
            "raw_units": after.get("raw_units", []),
            "false_zero_days": after.get("false_zero_days"),
        })
    return changes


def _remaining_gaps(pinned: dict, captured: dict, after_rows: list[dict]) -> list[dict]:
    gaps = []
    for row in after_rows:
        if row.get("after_observed_days") == 0:
            gaps.append({
                "station": row["station"],
                "parameter_code": row["parameter_code"],
                "statistic_id": row["statistic_id"],
                "year": row.get("year"),
                "observed_days": 0,
                "reason": "response_or_reparse_contains_no_kept_observations",
                "value_substituted": None,
            })
    for outcome in captured.get("outcomes", []):
        if outcome.get("status") == "absent":
            gaps.append({
                "key": outcome["key"],
                "station": outcome.get("station", ""),
                "url": outcome.get("url", ""),
                "reason": "source_request_returned_404",
                "observed_days": None,
                "value_substituted": None,
            })
        for note in outcome.get("gap_notes") or []:
            gaps.append(note)
    for failure in pinned.get("failures", []):
        if failure.get("status") == "not_on_disk":
            gaps.append(failure)
    return gaps


def _conflicts(pinned: dict, captured: dict) -> list[dict]:
    conflicts = []
    for item in list(pinned.get("series", [])) + list(captured.get("series", [])):
        exclusions = item.get("exclusion_counts") or {}
        for reason in (
            "unit_not_interchangeable",
            "timestamp_not_a_daily_calendar_date",
            "unknown_approval_status",
            "outside_requested_year",
        ):
            if exclusions.get(reason):
                conflicts.append({
                    "station": item["station"],
                    "parameter_code": item["parameter_code"],
                    "statistic_id": item["statistic_id"],
                    "reason": reason,
                    "rows": exclusions[reason],
                    "raw_units": item.get("raw_units", []),
                })
        units = [unit for unit in item.get("raw_units", []) if unit]
        canonical = {PARAMETER_SPECS.get(item["parameter_code"], {}).get("units", {}).get(unit) for unit in units}
        canonical.discard(None)
        if len(canonical) > 1:
            conflicts.append({
                "station": item["station"],
                "parameter_code": item["parameter_code"],
                "statistic_id": item["statistic_id"],
                "reason": "multiple_canonical_units",
                "raw_units": units,
            })
    for year in pinned.get("years", []):
        staged = year.get("staged_discharge_match") or {}
        audit = year.get("audit_sha256_match") or {}
        if staged.get("match") is False or audit.get("match") is False:
            conflicts.append({"year": year["year"], "reason": "pinned_reparse_mismatch", "staged": staged, "audit": audit})
    return conflicts


def verify_frozen_hashes(before: dict[str, str], after: dict[str, str], *, ridge_sha: str | None) -> dict:
    mismatches = sorted(key for key in before if before.get(key) != after.get(key))
    missing = sorted(key for key in before if key not in after)
    if ridge_sha is not None and ridge_sha != FROZEN_RIDGE_SHA256:
        mismatches.append("frozen_ridge_sha256")
    return {
        "frozen_ridge_expected_sha256": FROZEN_RIDGE_SHA256,
        "frozen_ridge_sha256": ridge_sha,
        "frozen_ridge_unchanged": ridge_sha == FROZEN_RIDGE_SHA256 and "frozen_ridge_sha256" not in mismatches,
        "pinned_archive_unchanged": not mismatches and not missing,
        "pinned_file_count": len(before),
        "mismatches": mismatches,
        "missing_after": missing,
    }


def run_recovery(
    archive_dir: Path,
    output_dir: Path,
    *,
    capture: bool,
    fetch=None,
    before_environment: dict | None = None,
    ridge_path: Path | None = None,
    protected: list[Path] | None = None,
    clock: _Clock | None = None,
    pause=time.sleep,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
    refresh: bool = False,
) -> dict:
    clock = clock or _Clock()
    protected = list(protected or [])
    if ridge_path is not None:
        protected.append(Path(ridge_path))
    archive_hashes_before = hash_directory_files(Path(archive_dir))
    ridge_before = sha256_file(Path(ridge_path)) if ridge_path and Path(ridge_path).is_file() else None
    if ridge_path is not None and ridge_before != FROZEN_RIDGE_SHA256:
        raise EnvironmentRecoveryError("frozen_ridge_sha256_mismatch_before_recovery")
    extra_before = {str(path): sha256_file(path) for path in protected if path.is_file() and path != ridge_path}
    pinned = inventory_pinned_usgs(
        archive_dir,
        output_dir,
        retrieved_utc=clock.iso(),
        protected=protected,
    )
    captured = None
    if capture:
        if fetch is None:
            fetch = public_fetch
        captured = capture_requests(
            default_recovery_requests(2026),
            output_dir,
            fetch,
            clock=clock,
            pause=pause,
            min_interval=min_interval,
            refresh=refresh,
            protected=[Path(archive_dir), *protected],
        )
    archive_hashes_after = hash_directory_files(Path(archive_dir))
    ridge_after = sha256_file(Path(ridge_path)) if ridge_path and Path(ridge_path).is_file() else None
    extra_after = {str(path): sha256_file(path) for path in protected if path.is_file() and path != ridge_path}
    frozen = verify_frozen_hashes(
        {"archive:" + key: value for key, value in archive_hashes_before.items()},
        {"archive:" + key: value for key, value in archive_hashes_after.items()},
        ridge_sha=ridge_after,
    )
    frozen["frozen_ridge_sha256_before"] = ridge_before
    frozen["protected_files_unchanged"] = extra_before == extra_after
    frozen["protected_file_mismatches"] = sorted(
        key for key in extra_before if extra_before.get(key) != extra_after.get(key)
    )
    if before_environment is None:
        before_environment = {"usgs_by_year": [], "ndbc_valid_days": []}
    comparison = build_coverage_comparison(
        before_environment=before_environment,
        pinned=pinned,
        captured=captured,
        frozen=frozen,
    )
    comparison["generated_utc"] = clock.iso()
    return comparison


def _dumps(payload) -> bytes:
    return (json.dumps(payload, indent=2, allow_nan=False, sort_keys=True) + "\n").encode("utf-8")


def main(argv=None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/environment_recovery"))
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--summary", type=Path)
    parser.add_argument(
        "--before-summary",
        type=Path,
        default=Path("research_results/source_coverage_summary.json"),
    )
    parser.add_argument("--ridge", type=Path)
    parser.add_argument("--protect", type=Path, action="append", default=[])
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_SECONDS)
    args = parser.parse_args(argv)
    before = {"usgs_by_year": [], "ndbc_valid_days": []}
    if args.before_summary.is_file():
        loaded = json.loads(args.before_summary.read_text())
        before = loaded.get("coverage", loaded).get("environment", loaded.get("environment", before))
    report = run_recovery(
        args.archive_dir,
        args.output_dir,
        capture=args.capture,
        before_environment=before,
        ridge_path=args.ridge,
        protected=args.protect,
        refresh=args.refresh,
        min_interval=args.min_interval,
    )
    if args.summary:
        write_versioned(args.summary, _dumps(report))
    failures = report["source_failures"]
    frozen_ok = report["frozen"]["pinned_archive_unchanged"] and (
        report["frozen"]["frozen_ridge_sha256"] in {None, FROZEN_RIDGE_SHA256}
    )
    print(
        f"parser={PARSER_VERSION} failures={len(failures)} "
        f"pinned_archive_unchanged={report['frozen']['pinned_archive_unchanged']} "
        f"ridge={report['frozen'].get('frozen_ridge_sha256')}"
    )
    if failures or not report["frozen"]["pinned_archive_unchanged"] or not report["frozen"].get("protected_files_unchanged", True):
        raise SystemExit(f"{len(failures)} environmental recovery item(s) need review")
    if not frozen_ok:
        raise SystemExit("frozen hash check failed")
    return report


if __name__ == "__main__":
    main()
