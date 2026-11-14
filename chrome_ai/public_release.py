"""Offline, deterministic, review-only builder for the public Chinook history candidate.

Scope: reviewed 2026 (August) WDFW Buoy 10 sampled-effort and retained-Chinook
observations, shaped for the proposed ``chrome-public-observations-v1`` contract.

This module is a CANDIDATE builder. It
  * never touches the network, a database, credentials, models or forecasts;
  * never copies, uploads, commits or publishes anything;
  * fails closed (raises ``ReleaseError``, writes nothing) on any doubt.
A candidate becomes public only when the principal separately approves it and a
human places the verified files in the public repository. ``check-promotion``
only *verifies* a principal approval record; it performs no promotion.

Reuse: WDFW table parsing, closure/no-sample classification and stratum
aggregation come unchanged from ``chrome_ai.staging`` (``parse_wdfw`` and
``aggregate_wdfw``); year discovery from ``chrome_ai.history``; the original
snapshot SHA/manifest convention from ``chrome_ai.history.historical_backfill``;
the canonical-JSON convention from ``chrome_ai.cloud_source_archive.canonical``
(re-declared here so that this module imports nothing database-adjacent).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

VERSION = "public_release/0.1"
OFFICIAL_URL = "https://wdfw.wa.gov/fishing/reports/creel/buoy10"
RELEASE_YEAR = 2026
COVERAGE_START = date(2026, 8, 1)
COVERAGE_END = date(2026, 8, 31)
MAX_SOURCE_BYTES = 5_000_000
MAX_JSON_BYTES = 1_000_000
RATIO_TOLERANCE = 1e-6

CONTRACTS_DIR = Path(__file__).resolve().parent.parent / "docs" / "contracts"
# Chrome-AI owns these contracts. v2 has two distinct schemas: an UNPROMOTED candidate
# (never claims a release) and a PROMOTED public payload. Both are pinned; changing a
# shipped contract means a new versioned file, never an edit under an unchanged pin.
SCHEMA_PATHS = {
    "candidate": CONTRACTS_DIR / "chrome-public-observations-v2.candidate.schema.json",
    "promoted": CONTRACTS_DIR / "chrome-public-observations-v2.promoted.schema.json",
}
SCHEMA_SHA256S = {
    "candidate": "eeafd8d84f3a2cf1f59548e6d2c68bd7606366c8998b86e5ee4850b9bb3f9bb7",
    "promoted": "80f502df81fb63c388d43dc4b8404075e12c89178c304d28a5d21c6804b53255",
}
# Legacy v1 (proposed in RateMyGuidePNW, then vendored here): kept byte-for-byte and
# pinned so it can never silently change. New candidates no longer use it.
LEGACY_V1_SCHEMA_PATH = CONTRACTS_DIR / "chrome-public-observations-v1.schema.json"
LEGACY_V1_SCHEMA_SHA256 = "4264848a8dcd3ca470450a5eca667f8f8976e606939060b66a8b034a2d019f6f"
SCHEMA_VERSION = 2

PAYLOAD_NAME = "chrome-public-observations-v1.candidate.json"
DETAIL_NAME = "review-detail.json"
MANIFEST_NAME = "manifest.json"
CANDIDATE_FILES = frozenset({PAYLOAD_NAME, DETAIL_NAME, MANIFEST_NAME})

CANDIDATE_PUBLICATION_STATUS = "candidate_not_promoted"
PROMOTED_PUBLICATION_STATUS = "approved_public_historical"
REVIEW_DECISION = "approved_for_descriptive_2026_history_only"
APPROVAL_DECISION = "approved_for_public_release"
CANDIDATE_STATUS = "candidate_not_promoted"

BASELINE_LIMITATIONS = (
    "Preliminary WDFW creel sample counts: sampled anglers and retained Chinook "
    "on sampled days only. These are not harvest totals.",
    "Descriptive history only. No forecast, prediction, model output or accuracy "
    "claim is included, and nothing here is fishing or regulation advice.",
    "Days that WDFW did not sample, closed to Chinook retention, or did not list "
    "are omitted. They are never reported as zero.",
    "source_captured_on is the date this exact version of WDFW's report was captured. "
    "It is not a date WDFW modified the report.",
)


class ReleaseError(ValueError):
    """The candidate cannot be built or verified; nothing was published."""


# ---------------------------------------------------------------- primitives
def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value) -> bytes:
    """Canonical JSON (same convention as ``cloud_source_archive.canonical``)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("utf-8")


def to_file_bytes(value) -> bytes:
    return canonical(value) + b"\n"


def _strict_loads(raw: bytes, what: str):
    if len(raw) > MAX_JSON_BYTES:
        raise ReleaseError(f"{what}: file too large")

    def no_duplicates(pairs):
        keys = [k for k, _ in pairs]
        if len(set(keys)) != len(keys):
            raise ReleaseError(f"{what}: duplicate JSON key")
        return dict(pairs)

    def no_constant(token):
        raise ReleaseError(f"{what}: non-finite number {token}")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates,
                          parse_constant=no_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"{what}: invalid JSON ({type(exc).__name__})") from exc


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_date(value, what: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ReleaseError(f"{what}: invalid date {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ReleaseError(f"{what}: invalid date {value!r}") from exc


def _parse_utc(value, what: str) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ReleaseError(f"{what}: must be UTC like 2026-11-13T00:00:00Z")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ReleaseError(f"{what}: invalid timestamp") from exc


# ------------------------------------------------------- privacy / authority
_FORBIDDEN_KEY_TOKENS = frozenset({
    # model / forecast data
    "forecast", "forecasts", "prediction", "predictions", "predicted", "predict",
    "model", "models", "skill", "probability", "probabilities", "prob", "mae",
    "rmse", "r2", "accuracy", "ridge", "shadow", "attestation", "attestations",
    "artifact", "artifacts",
    # personal / review data
    "email", "emails", "phone", "telephone", "name", "names", "firstname",
    "lastname", "reviewer", "reviewers", "review", "reviews", "rating", "ratings",
    "guide", "guides", "customer", "customers", "user", "users", "author",
    "address", "ssn", "ip",
    # credentials
    "password", "passwd", "secret", "secrets", "token", "tokens", "credential",
    "credentials", "dsn", "apikey",
})
_FORBIDDEN_KEY_SUBSTRINGS = ("databaseurl", "serviceroles", "servicerole",
                             "apikey", "privatekey", "connectionstring")
_VALUE_PATTERNS = (
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    ("phone number", re.compile(
        r"(?<![\w.])(?:\+\d[\d\s().-]{8,16}\d|\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4})(?![\w])")),
    ("database or credential URL", re.compile(
        r"postgres(?:ql)?://|://[^/\s:@]+:[^/\s@]+@|mysql://|mongodb(?:\+srv)?://", re.I)),
    ("credential-like token", re.compile(
        r"eyJ[A-Za-z0-9_-]{10,}\.|sb_secret_|\bsk_(?:live|test)_|\bgh[pousr]_[A-Za-z0-9]{20,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}")),
    ("private configuration name", re.compile(
        r"service_role|DATABASE_URL|CHROME_AI_FORECAST|SUPABASE_[A-Z_]+", re.I)),
    ("reviewer attribution", re.compile(
        r"\b(?:reviewed|approved|verified|submitted|written|signed)\s+by\b|\breviewer\b",
        re.I)),
    ("web address", re.compile(r"https?://|www\.", re.I)),
    ("2027 content", re.compile(r"(?<![0-9A-Za-z])2027(?![0-9A-Za-z])")),
)
_URL_OK = OFFICIAL_URL


def _key_tokens(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]


def _forbidden_key(key: str) -> bool:
    tokens = _key_tokens(key)
    if any(token in _FORBIDDEN_KEY_TOKENS for token in tokens):
        return True
    joined = "".join(tokens)
    return any(part in joined for part in _FORBIDDEN_KEY_SUBSTRINGS)


def scan_privacy(value, where: str, *, allow_official_url: bool = False,
                 check_keys: bool = True) -> None:
    """Raise if any key or string looks like model data, PII or a credential."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ReleaseError(f"{where}: non-string key")
            if check_keys and _forbidden_key(key):
                raise ReleaseError(
                    f"{where}: forbidden field {key!r} (model, personal or credential data)")
            scan_privacy(item, f"{where}.{key}", allow_official_url=allow_official_url,
                         check_keys=check_keys)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            scan_privacy(item, f"{where}[{index}]", allow_official_url=allow_official_url,
                         check_keys=check_keys)
    elif isinstance(value, str):
        text = value
        if allow_official_url:
            text = text.replace(_URL_OK, "")
        for label, pattern in _VALUE_PATTERNS:
            if pattern.search(text):
                raise ReleaseError(f"{where}: string contains {label}")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ReleaseError(f"{where}: non-finite number")


# ------------------------------------------------- minimal JSON Schema subset
_SUPPORTED = frozenset({
    "$schema", "$id", "title", "description", "type", "additionalProperties",
    "required", "properties", "const", "minLength", "maxLength", "pattern",
    "format", "minimum", "maximum", "minItems", "maxItems", "items",
    "x_validation_requirements",
})


def load_schema(kind: str = "candidate", path: Path | None = None) -> dict:
    if kind not in SCHEMA_PATHS:
        raise ReleaseError(f"unknown payload kind {kind!r}")
    raw = Path(SCHEMA_PATHS[kind] if path is None else path).read_bytes()
    if sha256_hex(raw) != SCHEMA_SHA256S[kind]:
        raise ReleaseError("Public contract schema drifted from the reviewed pin")
    return _strict_loads(raw, "schema")


def _check(instance, schema: dict, where: str) -> None:
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise ReleaseError(f"{where}: unsupported schema keyword {sorted(unknown)}")
    if "const" in schema and (instance != schema["const"]
                              or type(instance) is not type(schema["const"])):
        raise ReleaseError(f"{where}: must equal {schema['const']!r}")
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(instance, dict):
            raise ReleaseError(f"{where}: expected object")
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                raise ReleaseError(f"{where}: missing required field {key!r}")
        if schema.get("additionalProperties") is False:
            extra = set(instance) - set(props)
            if extra:
                raise ReleaseError(f"{where}: unexpected fields {sorted(extra)}")
        for key, sub in props.items():
            if key in instance:
                _check(instance[key], sub, f"{where}.{key}")
    elif kind == "array":
        if not isinstance(instance, list):
            raise ReleaseError(f"{where}: expected array")
        if len(instance) < schema.get("minItems", 0) or len(instance) > schema.get("maxItems", 10**9):
            raise ReleaseError(f"{where}: item count {len(instance)} outside allowed range")
        for index, item in enumerate(instance):
            _check(item, schema["items"], f"{where}[{index}]")
    elif kind == "string":
        if not isinstance(instance, str):
            raise ReleaseError(f"{where}: expected string")
        if not schema.get("minLength", 0) <= len(instance) <= schema.get("maxLength", 10**9):
            raise ReleaseError(f"{where}: string length outside allowed range")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            raise ReleaseError(f"{where}: does not match required pattern")
        if schema.get("format") == "date":
            _parse_date(instance, where)
        if schema.get("format") == "date-time":
            _parse_utc(instance, where)
    elif kind == "integer":
        if not _is_int(instance):
            raise ReleaseError(f"{where}: expected integer")
        _bounds(instance, schema, where)
    elif kind == "number":
        if isinstance(instance, bool) or not isinstance(instance, (int, float)) \
                or not math.isfinite(instance):
            raise ReleaseError(f"{where}: expected finite number")
        _bounds(instance, schema, where)
    elif kind is not None:
        raise ReleaseError(f"{where}: unsupported schema type {kind!r}")


def _bounds(value, schema: dict, where: str) -> None:
    if "minimum" in schema and value < schema["minimum"]:
        raise ReleaseError(f"{where}: below minimum {schema['minimum']}")
    if "maximum" in schema and value > schema["maximum"]:
        raise ReleaseError(f"{where}: above maximum {schema['maximum']}")


# ---------------------------------------------------------- payload semantics
def observation_fingerprint(observations: list[dict]) -> str:
    """Pinned fingerprint of the observed-data rows (not of formatting)."""
    return sha256_hex(canonical(observations))


def validate_payload(payload: dict, *, as_of: date, kind: str = "candidate") -> None:
    """Schema plus the rules JSON Schema cannot express."""
    scan_privacy(payload, "payload", allow_official_url=True)
    _check(payload, load_schema(kind), "payload")
    reviewed = _parse_utc(payload["reviewed_as_of_utc"], "reviewed_as_of_utc")
    captured = _parse_date(payload["source"]["source_captured_on"], "source_captured_on")
    if reviewed.date() > as_of or captured > as_of:
        raise ReleaseError("payload: review or source capture date is in the future")
    if captured > reviewed.date():
        raise ReleaseError("payload: source_captured_on is after reviewed_as_of_utc")
    if kind == "promoted":
        released = _parse_utc(payload["released_at_utc"], "released_at_utc")
        if released < reviewed or released.date() > as_of:
            raise ReleaseError("payload: released_at_utc must fall between review and the validation date")
    previous = None
    for index, row in enumerate(payload["observations"]):
        day = _parse_date(row["date"], f"observations[{index}].date")
        if not COVERAGE_START <= day <= COVERAGE_END:
            raise ReleaseError(f"observations[{index}]: date outside the 2026 August scope")
        if day > as_of:
            raise ReleaseError(f"observations[{index}]: future-dated observation")
        if previous is not None and day <= previous:
            raise ReleaseError(f"observations[{index}]: dates must be unique and strictly increasing")
        previous = day
        anglers, kept = row["sampled_anglers"], row["retained_chinook"]
        if anglers < 1:
            raise ReleaseError(f"observations[{index}]: zero sampled effort")
        expected = kept / anglers
        if abs(row["retained_chinook_per_sampled_angler"] - expected) > RATIO_TOLERANCE:
            raise ReleaseError(f"observations[{index}]: ratio does not match counts")


# ------------------------------------------------------------ review record
_REVIEW_KEYS = frozenset({
    "record_version", "release_id", "decision",
    "source_sha256", "observations_fingerprint_sha256", "expected_counts",
    "source_captured_on", "reviewed_as_of_utc", "extra_limitations",
})
_REVIEW_COUNT_KEYS = frozenset({"observed_days", "sampled_anglers", "retained_chinook"})


def load_review_record(raw: bytes) -> dict:
    """Strictly parse the principal-controlled review record (no identities)."""
    record = _strict_loads(raw, "review record")
    if not isinstance(record, dict):
        raise ReleaseError("review record: expected an object")
    scan_privacy(record, "review record")
    unknown = set(record) - _REVIEW_KEYS
    missing = (_REVIEW_KEYS - {"extra_limitations"}) - set(record)
    if unknown or missing:
        raise ReleaseError(
            f"review record: unexpected {sorted(unknown)} / missing {sorted(missing)}")
    if record["record_version"] != 2:
        raise ReleaseError("review record: unsupported version (v2 renamed source_updated_on "
                           "to source_captured_on and release_as_of_utc to reviewed_as_of_utc)")
    if record["decision"] != REVIEW_DECISION:
        raise ReleaseError("review record: not approved for descriptive 2026 history only")
    if not isinstance(record["release_id"], str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{12,120}", record["release_id"]):
        raise ReleaseError("review record: invalid release_id")
    for key in ("source_sha256", "observations_fingerprint_sha256"):
        if not isinstance(record[key], str) or not re.fullmatch(r"[0-9a-f]{64}", record[key]):
            raise ReleaseError(f"review record: {key} must be 64 lowercase hex digits")
    counts = record["expected_counts"]
    if (not isinstance(counts, dict) or set(counts) != _REVIEW_COUNT_KEYS
            or not all(_is_int(v) and v >= 0 for v in counts.values())):
        raise ReleaseError("review record: expected_counts must hold three integers")
    _parse_date(record["source_captured_on"], "review record source_captured_on")
    _parse_utc(record["reviewed_as_of_utc"], "review record reviewed_as_of_utc")
    extra = record.get("extra_limitations", [])
    if (not isinstance(extra, list) or len(extra) > 6
            or not all(isinstance(s, str) and 10 <= len(s) <= 600 for s in extra)):
        raise ReleaseError("review record: extra_limitations must be up to 6 strings (10-600 chars)")
    if record["source_captured_on"] > record["reviewed_as_of_utc"][:10]:
        raise ReleaseError("review record: source_captured_on is after reviewed_as_of_utc")
    return record


# ----------------------------------------------------------- source handling
def read_snapshot(snapshot_dir: Path) -> bytes:
    """Read original WDFW bytes using the existing snapshot-manifest convention."""
    snapshot_dir = Path(snapshot_dir)
    raw = (snapshot_dir / "wdfw_buoy10_index.html").read_bytes()
    manifest = snapshot_dir / "manifest.json"
    if not manifest.is_file():
        raise ReleaseError("snapshot manifest is missing")
    meta = _strict_loads(manifest.read_bytes(), "snapshot manifest").get(
        "sources", {}).get("wdfw_buoy10_index", {})
    if (meta.get("status") != "downloaded_needs_review"
            or meta.get("url") != OFFICIAL_URL or meta.get("sha256") != sha256_hex(raw)):
        raise ReleaseError("snapshot manifest status, URL or SHA-256 does not match the bytes")
    return raw


def _classify(row) -> str | None:
    """Reason a single source row is not a usable Chinook observation, else None."""
    if not bool(row.sample_valid):
        return "not_sampled_or_zero_effort"
    if bool(row.chinook_closed):
        return "chinook_retention_closed_or_not_allowed"
    if not math.isfinite(float(row.chinook_kept)):
        return "chinook_count_unavailable"
    return None


def _count(value: float, what: str) -> int:
    if not math.isfinite(value) or value != int(value) or value < 0:
        raise ReleaseError(f"{what}: not a non-negative integer ({value!r})")
    return int(value)


def derive_observations(raw: bytes, *, source_sha256: str, as_of: date) -> dict:
    """Verify the source and derive observed rows; every doubt raises."""
    # Imported lazily so that structural verification (no source bytes) needs only the
    # standard library; parsing needs pandas and BeautifulSoup via the existing staging code.
    from .history import published_years
    from .staging import SourceFormatError, aggregate_wdfw, parse_wdfw

    if not isinstance(raw, bytes) or not 500 <= len(raw) <= MAX_SOURCE_BYTES:
        raise ReleaseError("source: unexpected size or type")
    digest = sha256_hex(raw)
    if digest != source_sha256:
        raise ReleaseError("source: SHA-256 does not match the pinned original")
    head = raw[:20_000].lower()
    if b"<html" not in head and b"<!doctype html" not in head:
        raise ReleaseError("source: not an HTML report")
    if b"buoy" not in raw.lower():
        raise ReleaseError("source: does not identify Buoy 10")
    years = published_years(raw)
    if any(y > RELEASE_YEAR for y in years):
        raise ReleaseError(f"source: contains post-{RELEASE_YEAR} season data; refusing")
    if RELEASE_YEAR not in years:
        raise ReleaseError(f"source: no {RELEASE_YEAR} table")
    try:
        rows, rejects = parse_wdfw(raw, year=RELEASE_YEAR)
        daily = aggregate_wdfw(rows)
    except SourceFormatError as exc:
        raise ReleaseError(f"source: unrecognized WDFW table ({exc})") from exc
    if not rejects.empty:
        raise ReleaseError(f"source: {len(rejects)} rejected source rows need review")

    by_date = {day: block for day, block in rows.groupby("date", sort=True)}
    daily_by_date = {r.date: r for r in daily.itertuples()}
    observed, excluded, out_of_scope = [], [], []
    for day_text in sorted(by_date):
        day = _parse_date(day_text, "source date")
        if day > as_of:
            raise ReleaseError(f"source: future-dated row {day_text}")
        block = by_date[day_text]
        if len(block) != 1:
            raise ReleaseError(f"source: {day_text} appears in {len(block)} rows; duplicate or "
                               "multi-stratum dates are not supported by this release")
        if not COVERAGE_START <= day <= COVERAGE_END:
            out_of_scope.append(day_text)
            continue
        row = next(block.itertuples())
        reason = _classify(row)
        agg = daily_by_date[day_text]
        if reason is None and not bool(agg.chinook_complete):
            reason = "chinook_count_unavailable"
        if reason is not None:
            excluded.append({"date": day_text, "reason": reason})
            continue
        anglers = _count(float(agg.chinook_anglers), f"{day_text} sampled anglers")
        kept = _count(float(agg.chinook_kept), f"{day_text} retained Chinook")
        if anglers < 1:
            raise ReleaseError(f"{day_text}: zero sampled effort")
        boats = float(row.boats)
        observed.append({
            "date": day_text, "sampled_anglers": anglers, "retained_chinook": kept,
            "retained_chinook_per_sampled_angler": round(kept / anglers, 6),
            "_boats": _count(boats, f"{day_text} sampled boats") if math.isfinite(boats) else None,
            "_note": str(row.retention_notes)[:180],
        })
    listed = set(by_date)
    cursor = COVERAGE_START
    while cursor <= COVERAGE_END:
        if cursor.isoformat() not in listed:
            excluded.append({"date": cursor.isoformat(), "reason": "not_listed_in_source"})
        cursor = date.fromordinal(cursor.toordinal() + 1)
    excluded.sort(key=lambda item: item["date"])
    if not observed:
        raise ReleaseError("source: no usable observed days in scope")
    return {"observed": observed, "excluded": excluded, "out_of_scope": out_of_scope,
            "source_sha256": digest, "source_bytes": len(raw)}


# --------------------------------------------------------------- build / write
def build_candidate(raw: bytes, review: dict, *, as_of: date) -> dict[str, bytes]:
    """Return the three candidate files as bytes. Pure and deterministic."""
    derived = derive_observations(raw, source_sha256=review["source_sha256"], as_of=as_of)
    public_rows = [{k: v for k, v in row.items() if not k.startswith("_")}
                   for row in derived["observed"]]
    totals = {
        "observed_days": len(public_rows),
        "sampled_anglers": sum(r["sampled_anglers"] for r in public_rows),
        "retained_chinook": sum(r["retained_chinook"] for r in public_rows),
    }
    fingerprint = observation_fingerprint(public_rows)
    if totals != review["expected_counts"]:
        raise ReleaseError(f"counts {totals} differ from the reviewed pin "
                           f"{review['expected_counts']}")
    if fingerprint != review["observations_fingerprint_sha256"]:
        raise ReleaseError("observed-data fingerprint differs from the reviewed pin")

    limitations = list(BASELINE_LIMITATIONS) + [
        s for s in review.get("extra_limitations", []) if s not in BASELINE_LIMITATIONS]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "release_id": review["release_id"],
        "publication_status": CANDIDATE_PUBLICATION_STATUS,
        "species": "Chinook",
        "fishery_id": "wdfw_buoy10",
        "reviewed_as_of_utc": review["reviewed_as_of_utc"],
        "source": {
            "agency": "WDFW", "url": OFFICIAL_URL,
            "source_sha256": derived["source_sha256"],
            "source_captured_on": review["source_captured_on"], "preliminary": True,
        },
        "target_metric": "retained_chinook_per_sampled_angler",
        "observation_scope": {
            "period": "historical_august_2026_only",
            "coverage_start": COVERAGE_START.isoformat(),
            "coverage_end": COVERAGE_END.isoformat(),
            "unit": "fish_per_sampled_angler",
            "spatial_scope": "WDFW Buoy 10 creel sampling",
        },
        "observations": public_rows,
        "limitations": limitations,
    }
    validate_payload(payload, as_of=as_of, kind="candidate")

    boats = [r["_boats"] for r in derived["observed"]]
    detail = {
        "detail_version": 1,
        "release_id": review["release_id"],
        "audience": "internal_review_only_not_for_publication",
        "observed_days": [
            {"date": r["date"], "sampled_boats": r["_boats"],
             "sampled_anglers": r["sampled_anglers"],
             "retained_chinook": r["retained_chinook"],
             "source_retention_note": r["_note"]}
            for r in derived["observed"]],
        "excluded_days": derived["excluded"],
        "source_dates_outside_scope": derived["out_of_scope"],
        "missing_is_not_zero": True,
    }
    scan_privacy(detail, "detail")
    payload_bytes = to_file_bytes(payload)
    detail_bytes = to_file_bytes(detail)
    manifest = {
        "manifest_version": 1,
        "builder": VERSION,
        "release_id": review["release_id"],
        "status": CANDIDATE_STATUS,
        "authority": {
            "promoted": False, "auto_publish": False, "deployed": False,
            "network_used": False, "principal_promotion_required": True,
        },
        "contract": {
            "schema_version": SCHEMA_VERSION,
            "candidate_schema_file": SCHEMA_PATHS["candidate"].name,
            "candidate_schema_sha256": SCHEMA_SHA256S["candidate"],
            "promoted_schema_file": SCHEMA_PATHS["promoted"].name,
            "promoted_schema_sha256": SCHEMA_SHA256S["promoted"]},
        "source": {"url": OFFICIAL_URL, "original_sha256": derived["source_sha256"],
                   "original_bytes": derived["source_bytes"],
                   "source_captured_on": review["source_captured_on"]},
        "scope": {"coverage_start": COVERAGE_START.isoformat(),
                  "coverage_end": COVERAGE_END.isoformat()},
        "counts": {
            **totals,
            "sampled_boats": None if any(b is None for b in boats) else sum(boats),
            "excluded_days": len(derived["excluded"]),
            "source_dates_outside_scope": len(derived["out_of_scope"]),
        },
        "observations_fingerprint_sha256": fingerprint,
        "review_record_sha256": sha256_hex(canonical(review)),
        "payload_sha256": sha256_hex(payload_bytes),
        "files": [
            {"name": PAYLOAD_NAME, "role": "public_candidate_payload",
             "sha256": sha256_hex(payload_bytes), "bytes": len(payload_bytes)},
            {"name": DETAIL_NAME, "role": "internal_review_detail_do_not_publish",
             "sha256": sha256_hex(detail_bytes), "bytes": len(detail_bytes)},
        ],
    }
    _check_manifest_shape(manifest)
    manifest_bytes = to_file_bytes(manifest)
    return {PAYLOAD_NAME: payload_bytes, DETAIL_NAME: detail_bytes,
            MANIFEST_NAME: manifest_bytes}


_MANIFEST_KEYS = frozenset({
    "manifest_version", "builder", "release_id", "status", "authority", "contract",
    "source", "scope", "counts", "observations_fingerprint_sha256",
    "review_record_sha256", "payload_sha256", "files"})


def _check_manifest_shape(manifest: dict) -> None:
    """The manifest key set is fixed by code, so denylisted words are fine in it."""
    if set(manifest) != _MANIFEST_KEYS:
        raise ReleaseError("manifest: unexpected key set")
    if manifest.get("status") != CANDIDATE_STATUS:
        raise ReleaseError("manifest: status must remain candidate_not_promoted")
    authority = manifest.get("authority", {})
    if (authority.get("promoted") is not False or authority.get("auto_publish") is not False
            or authority.get("deployed") is not False
            or authority.get("principal_promotion_required") is not True):
        raise ReleaseError("manifest: authority controls must stay review-only")
    scan_privacy(manifest, "manifest", allow_official_url=True, check_keys=False)


def write_candidate(files: dict[str, bytes], output_dir: Path) -> list[Path]:
    """Write files; idempotent for identical bytes, refuses to overwrite differences."""
    out = Path(output_dir)
    if set(files) != CANDIDATE_FILES:
        raise ReleaseError("unexpected candidate file set")
    out.mkdir(parents=True, exist_ok=True)
    stray = {p.name for p in out.iterdir()} - CANDIDATE_FILES
    if stray:
        raise ReleaseError(f"output directory holds unexpected files: {sorted(stray)}")
    for name, content in files.items():
        target = out / name
        if target.exists() and (target.is_symlink() or target.read_bytes() != content):
            raise ReleaseError(f"{name} already exists with different content; "
                               "use a new output directory")
    written = []
    for name, content in sorted(files.items()):
        target = out / name
        if not target.exists():
            temp = target.with_name(target.name + ".tmp")
            temp.write_bytes(content)
            os.replace(temp, target)
        written.append(target)
    return written


# ------------------------------------------------------------------- verify
def verify_candidate(candidate_dir: Path, *, raw: bytes | None = None,
                     review: dict | None = None, as_of: date) -> dict:
    """Independently re-check a candidate directory.

    Without ``raw``/``review`` this checks the files against each other, the
    schema and the privacy rules (usable in a consumer's CI). With both, the
    candidate is rebuilt from the original bytes and compared byte for byte.
    """
    folder = Path(candidate_dir)
    if not folder.is_dir():
        raise ReleaseError("candidate directory not found")
    names = {p.name for p in folder.iterdir()}
    if names != CANDIDATE_FILES:
        raise ReleaseError(f"candidate files must be exactly {sorted(CANDIDATE_FILES)}; "
                           f"found {sorted(names)}")
    contents = {}
    for name in CANDIDATE_FILES:
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ReleaseError(f"{name}: must be a regular file")
        contents[name] = path.read_bytes()
    payload = _strict_loads(contents[PAYLOAD_NAME], PAYLOAD_NAME)
    detail = _strict_loads(contents[DETAIL_NAME], DETAIL_NAME)
    manifest = _strict_loads(contents[MANIFEST_NAME], MANIFEST_NAME)
    for name, parsed in ((PAYLOAD_NAME, payload), (DETAIL_NAME, detail),
                         (MANIFEST_NAME, manifest)):
        if to_file_bytes(parsed) != contents[name]:
            raise ReleaseError(f"{name}: not in canonical form")
    validate_payload(payload, as_of=as_of, kind="candidate")
    scan_privacy(detail, "detail")
    _check_manifest_shape(manifest)
    expected = {f["name"]: f for f in manifest["files"]}
    for name in (PAYLOAD_NAME, DETAIL_NAME):
        entry = expected.get(name)
        if (entry is None or entry["sha256"] != sha256_hex(contents[name])
                or entry["bytes"] != len(contents[name])):
            raise ReleaseError(f"{name}: hash or size differs from the manifest")
    if manifest["payload_sha256"] != sha256_hex(contents[PAYLOAD_NAME]):
        raise ReleaseError("manifest payload_sha256 mismatch")
    if manifest["release_id"] != payload["release_id"] or detail.get("release_id") != payload["release_id"]:
        raise ReleaseError("release_id differs between files")
    if manifest["observations_fingerprint_sha256"] != observation_fingerprint(payload["observations"]):
        raise ReleaseError("observations fingerprint mismatch")
    if manifest["source"]["original_sha256"] != payload["source"]["source_sha256"]:
        raise ReleaseError("source SHA-256 differs between manifest and payload")
    contract = manifest["contract"]
    if (contract.get("schema_version") != SCHEMA_VERSION
            or contract.get("candidate_schema_sha256") != SCHEMA_SHA256S["candidate"]
            or contract.get("promoted_schema_sha256") != SCHEMA_SHA256S["promoted"]):
        raise ReleaseError("manifest contract pin differs from the reviewed schema pins")
    rows = payload["observations"]
    counts = manifest["counts"]
    if (counts["observed_days"] != len(rows)
            or counts["sampled_anglers"] != sum(r["sampled_anglers"] for r in rows)
            or counts["retained_chinook"] != sum(r["retained_chinook"] for r in rows)):
        raise ReleaseError("manifest counts differ from the payload")
    detail_days = detail.get("observed_days", [])
    if [d["date"] for d in detail_days] != [r["date"] for r in rows]:
        raise ReleaseError("review detail dates differ from the payload")
    for d, r in zip(detail_days, rows):
        if (d["sampled_anglers"], d["retained_chinook"]) != (
                r["sampled_anglers"], r["retained_chinook"]):
            raise ReleaseError("review detail counts differ from the payload")
    excluded_dates = {e["date"] for e in detail.get("excluded_days", [])}
    if excluded_dates & {r["date"] for r in rows}:
        raise ReleaseError("a date is both observed and excluded")
    rebuilt = False
    if raw is not None or review is not None:
        if raw is None or review is None:
            raise ReleaseError("provide both original bytes and review record to rebuild")
        if build_candidate(raw, review, as_of=as_of) != contents:
            raise ReleaseError("candidate differs from a fresh rebuild of the pinned source")
        rebuilt = True
    return {"release_id": payload["release_id"], "payload_sha256": manifest["payload_sha256"],
            "manifest_sha256": sha256_hex(contents[MANIFEST_NAME]),
            "observed_days": len(rows), "rebuilt_from_source": rebuilt,
            "verification": "full_rebuild_from_source" if rebuilt else "structural_only"}


STRUCTURAL_ONLY_NOTE = (
    "WEAKER CHECK: no source bytes or review record were supplied. The candidate files are "
    "internally consistent, schema-valid, canonical and free of denylisted fields, but this "
    "does NOT prove the numbers match WDFW's report. Re-run with --source-html (or "
    "--snapshot-dir) and --review-record for a full rebuild comparison.")


_APPROVAL_KEYS = frozenset({
    "approval_version", "decision", "declared_approver_role", "release_id",
    "candidate_payload_sha256", "manifest_sha256", "approved_on", "released_at_utc"})
AUTHORITY_NOTE = (
    "Structural hash match only. This record is unauthenticated JSON: it is not an identity "
    "check, a signature, or proof that the principal approved anything. Authorization comes "
    "from authenticated review and branch protection of the pull request that adds the "
    "promoted payload to the independently managed public site.")


def check_promotion(candidate_dir: Path, approval_raw: bytes, *, as_of: date) -> dict:
    """Structurally match an approval record to a candidate.

    This is a consistency helper, NOT an authority gate: it cannot know who wrote the
    record. It performs no promotion, copying, upload or deployment.
    """
    summary = verify_candidate(candidate_dir, as_of=as_of)
    approval = _strict_loads(approval_raw, "approval record")
    if not isinstance(approval, dict) or set(approval) != _APPROVAL_KEYS:
        raise ReleaseError("approval record: unexpected key set")
    scan_privacy(approval, "approval record")
    if approval["approval_version"] != 2 or approval["decision"] != APPROVAL_DECISION:
        raise ReleaseError("approval record: not an approval for public release")
    if approval["declared_approver_role"] != "principal":
        raise ReleaseError("approval record: declared_approver_role must be 'principal'")
    for record_key, summary_key in (("release_id", "release_id"),
                                    ("candidate_payload_sha256", "payload_sha256"),
                                    ("manifest_sha256", "manifest_sha256")):
        if approval[record_key] != summary[summary_key]:
            raise ReleaseError(f"approval record: {record_key} does not match this candidate")
    approved = _parse_date(approval["approved_on"], "approval record approved_on")
    released = _parse_utc(approval["released_at_utc"], "approval record released_at_utc")
    if approved > as_of or released.date() > as_of:
        raise ReleaseError("approval record: approved_on or released_at_utc is in the future")
    if released.date() < approved:
        raise ReleaseError("approval record: released_at_utc is before approved_on")
    return {**summary, "structurally_consistent": True, "authority_verified": False,
            "actions_taken": [], "authority_note": AUTHORITY_NOTE,
            "_approval": approval}


def render_promoted_payload(candidate_dir: Path, approval_raw: bytes, *, as_of: date) -> bytes:
    """Format the distinct, versioned PROMOTED payload from a verified candidate.

    Pure formatting: returns bytes, writes nothing. Whether those bytes may be published
    is decided by authenticated human review of the public repository's pull request.
    """
    result = check_promotion(candidate_dir, approval_raw, as_of=as_of)
    approval = result["_approval"]
    candidate = json.loads((Path(candidate_dir) / PAYLOAD_NAME).read_bytes())
    promoted = dict(candidate)
    promoted.update({
        "publication_status": PROMOTED_PUBLICATION_STATUS,
        "released_at_utc": approval["released_at_utc"],
        "candidate_payload_sha256": result["payload_sha256"],
    })
    validate_payload(promoted, as_of=as_of, kind="promoted")
    if promoted["observations"] != candidate["observations"]:
        raise ReleaseError("promoted observations differ from the candidate")
    return to_file_bytes(promoted)


def write_promoted_payload(data: bytes, output: Path, candidate_dir: Path) -> Path:
    """Write ONE local file. Never inside the candidate directory; never overwrites."""
    target = Path(output).resolve()
    if target.suffix != ".json":
        raise ReleaseError("output must be a .json file path")
    if Path(candidate_dir).resolve() in (target, *target.parents):
        raise ReleaseError("output must be outside the candidate directory")
    if not target.parent.is_dir():
        raise ReleaseError("output directory does not exist")
    if target.exists():
        if target.is_symlink() or target.read_bytes() != data:
            raise ReleaseError("output already exists with different content")
        return target
    temp = target.with_name(target.name + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, target)
    return target


# ---------------------------------------------------------------------- CLI
def _source_bytes(args) -> bytes:
    if bool(args.source_html) == bool(args.snapshot_dir):
        raise ReleaseError("give exactly one of --source-html or --snapshot-dir")
    if args.snapshot_dir:
        return read_snapshot(args.snapshot_dir)
    return Path(args.source_html).read_bytes()


def _as_of(args) -> date:
    return _parse_date(args.as_of, "--as-of") if args.as_of else date.today()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline review-only builder for the public Chinook history candidate. "
                    "Never publishes, deploys or contacts the network.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "verify"):
        p = sub.add_parser(name, help=(
            "write a candidate" if name == "build" else
            "verify a candidate: full rebuild with --source-html/--snapshot-dir AND "
            "--review-record, or a weaker structural-only check with neither"))
        group = p.add_mutually_exclusive_group()
        group.add_argument("--source-html", type=Path, help="original WDFW HTML bytes")
        group.add_argument("--snapshot-dir", type=Path,
                           help="snapshot dir with wdfw_buoy10_index.html and manifest.json")
        p.add_argument("--review-record", type=Path, required=(name == "build"))
        p.add_argument("--as-of", help="validation date (YYYY-MM-DD); default today")
        p.add_argument("--output-dir" if name == "build" else "--candidate-dir",
                       type=Path, required=True, dest="folder")
    promo = sub.add_parser("check-promotion",
                           help="structurally match an approval record to a candidate; "
                                "NOT an authority check; promotes nothing")
    render = sub.add_parser("render-promoted",
                            help="format the promoted payload to a local file; publishes nothing")
    for p in (promo, render):
        p.add_argument("--candidate-dir", type=Path, required=True, dest="folder")
        p.add_argument("--approval", type=Path, required=True)
        p.add_argument("--as-of")
    render.add_argument("--output", type=Path, required=True,
                        help="a new .json file outside the candidate directory")
    args = parser.parse_args(argv)
    try:
        as_of = _as_of(args)
        if args.command == "check-promotion":
            result = check_promotion(args.folder, args.approval.read_bytes(), as_of=as_of)
            result.pop("_approval")
            print(AUTHORITY_NOTE, file=sys.stderr)
        elif args.command == "render-promoted":
            data = render_promoted_payload(args.folder, args.approval.read_bytes(), as_of=as_of)
            written = write_promoted_payload(data, args.output, args.folder)
            result = {"output": str(written), "payload_sha256": sha256_hex(data),
                      "published": False, "authority_verified": False,
                      "authority_note": AUTHORITY_NOTE}
            print(AUTHORITY_NOTE, file=sys.stderr)
        else:
            has_source = bool(args.source_html or args.snapshot_dir)
            has_review = args.review_record is not None
            if args.command == "verify" and not has_source and not has_review:
                result = verify_candidate(args.folder, as_of=as_of)
                print(STRUCTURAL_ONLY_NOTE, file=sys.stderr)
                print(json.dumps(result, sort_keys=True))
                return 0
            if args.command == "verify" and has_source != has_review:
                raise ReleaseError(
                    "full verification needs BOTH the original source (--source-html or "
                    "--snapshot-dir) and --review-record; give neither for the weaker "
                    "structural-only check")
            raw = _source_bytes(args)
            review = load_review_record(args.review_record.read_bytes())
            if args.command == "build":
                files = build_candidate(raw, review, as_of=as_of)
                write_candidate(files, args.folder)
                summary = verify_candidate(args.folder, raw=raw, review=review, as_of=as_of)
                result = {**summary, "status": CANDIDATE_STATUS, "published": False,
                          "output_dir": str(args.folder)}
            else:
                result = verify_candidate(args.folder, raw=raw, review=review, as_of=as_of)
    except (ReleaseError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
