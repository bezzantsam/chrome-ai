"""Capture-validity and retraction logic for the WDFW Buoy 10 page (2027 prospective scoring).

A day that was published and then vanishes from a *later* capture is only a **retraction** if the later captures are
trustworthy evidence of absence. An outage, an HTTP error page, a maintenance page, a malformed, truncated or
structurally changed page, or a parse whose date coverage collapses must never count: those are *invalid captures* and
are ignored for retraction purposes (and reported), exactly as if no capture had been taken.

Capture-validity criteria (all must hold; evaluated deterministically from the archived original bytes):

  V1  data_status is ``raw_needs_review`` and the stored bytes hash to the capture's SHA-256.
  V2  The page is structurally complete: it ends with ``</html>`` and its ``<table`` / ``</table>`` tags balance.
  V3  A 2027 section exists and parses with the pinned parser with no rejected rows (``candidates_fn`` raises otherwise).
  V4  Section headings never shrink: every year section listed by the previous valid capture is still listed.
  V5  The 2027 table still has published days if the previous valid capture had any (a page that lost its whole table
      is an outage-like anomaly, not a retraction of every day).
  V6  Date coverage is plausible: if the previous valid capture had at least ``MIN_REFERENCE_DAYS`` published days, at
      least ``MIN_COVERAGE_FRACTION`` of those same days are still present.

Retraction rule (``RETRACTION_CONFIRMATIONS`` = 3): a published day is *retracted* once it is absent from
``RETRACTION_CONFIRMATIONS`` consecutive **valid** captures taken after the last capture that listed it, and those
captures span at least ``RETRACTION_MIN_SPAN`` (24 h; so a burst of manual re-runs cannot confirm anything). Invalid
captures neither extend nor break the streak. Captures run daily in August-September and weekly otherwise, so three
valid absences is about three days in season. A day that later reappears in a valid capture **clears** the conflict;
the lifecycle keeps every event (published, transient absence, retracted, recovered) and never deletes history.

Retracted days are conflicts: excluded from scoring pending manual review. Nothing here edits a stored capture.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import math
import re

from .history import published_years

YEAR = 2027
RETRACTION_CONFIRMATIONS = 3
RETRACTION_MIN_SPAN = timedelta(hours=24)
MIN_REFERENCE_DAYS = 4
MIN_COVERAGE_FRACTION = 0.5
RAW_STATUS = "raw_needs_review"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Capture timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _structure_problem(raw: bytes) -> str | None:
    text = raw.decode("utf-8", errors="replace").lower()
    if "</html>" not in text[-4000:]:
        return "page does not end with </html> (truncated or not an HTML page)"
    if len(re.findall(r"<table\b", text)) != len(re.findall(r"</table>", text)):
        return "unbalanced <table> tags (truncated or malformed page)"
    return None


def assess_capture(raw, *, capture_id: str, sha256: str, accepted_at_utc: datetime, data_status: str,
                   candidates_fn, reference: dict | None) -> dict:
    """Return {valid, reasons, days, years, ...}. ``reference`` is the previous VALID assessment (or None)."""
    accepted = _utc(accepted_at_utc)
    reasons: list[str] = []
    days: dict[str, tuple] = {}
    years: list[int] = []
    raw = bytes(raw) if raw is not None else b""
    if data_status != RAW_STATUS:
        reasons.append(f"V1 data_status is {data_status!r}")
    if not raw or hashlib.sha256(raw).hexdigest() != sha256:
        reasons.append("V1 stored bytes do not match the capture digest")
    else:
        problem = _structure_problem(raw)
        if problem:
            reasons.append(f"V2 {problem}")
        else:
            try:
                years = published_years(raw)
                if YEAR not in years:
                    reasons.append(f"V3 no {YEAR} section on the page")
                else:
                    for row in candidates_fn(raw, capture_id, accepted):
                        value = row["observed_retained_cpue"]
                        days[row["forecast_date_local"]] = (row["sample_status"],
                                                            None if value is None else float(value))
            except ValueError as exc:
                days = {}
                reasons.append(f"V3 unparseable: {str(exc)[:120]}")
    if not reasons and reference is not None:
        missing_years = sorted(set(reference["years"]) - set(years))
        ref_days = set(reference["days"])
        if missing_years:
            reasons.append(f"V4 year sections disappeared: {missing_years}")
        elif ref_days and not days:
            reasons.append("V5 the 2027 table no longer lists any published day")
        elif len(ref_days) >= MIN_REFERENCE_DAYS and len(ref_days & set(days)) < math.ceil(MIN_COVERAGE_FRACTION * len(ref_days)):
            reasons.append(f"V6 date coverage collapsed: {len(ref_days & set(days))} of {len(ref_days)} previously "
                           "published days remain")
    return {"capture_id": capture_id, "accepted_at_utc": accepted.isoformat(), "valid": not reasons,
            "reasons": reasons, "days": days if not reasons else {}, "years": years if not reasons else []}


def assess_history(captures, candidates_fn) -> list[dict]:
    """``captures``: iterable of (capture_id, sha256, accepted_at_utc, data_status, bytes) in any order."""
    ordered = sorted(captures, key=lambda c: (_utc(c[2]), c[0]))
    assessments, reference = [], None
    for capture_id, sha256, accepted, status, raw in ordered:
        item = assess_capture(raw, capture_id=capture_id, sha256=sha256, accepted_at_utc=accepted, data_status=status,
                              candidates_fn=candidates_fn, reference=reference)
        assessments.append(item)
        if item["valid"]:
            reference = item
    return assessments


def day_lifecycle(assessments: list[dict]) -> dict[str, dict]:
    """Per-day state machine over the VALID captures only. Pure and deterministic."""
    valid = [a for a in assessments if a["valid"]]
    all_days = sorted({d for a in valid for d in a["days"]})
    out = {}
    for day in all_days:
        seen, retracted, last_value, last_capture = False, False, None, None
        streak: list[dict] = []
        versions: list[tuple] = []
        events: list[dict] = []
        for a in valid:
            if day in a["days"]:
                value = a["days"][day]
                if retracted:
                    events.append({"event": "recovered", "capture_id": a["capture_id"], "accepted_at_utc": a["accepted_at_utc"],
                                   "value_matches_original": value == last_value})
                    retracted = False
                elif streak:
                    events.append({"event": "transient_absence_cleared", "capture_id": a["capture_id"],
                                   "accepted_at_utc": a["accepted_at_utc"], "valid_captures_without_day": len(streak)})
                if not versions or versions[-1] != value:
                    versions.append(value)
                if not seen:
                    events.append({"event": "published", "capture_id": a["capture_id"], "accepted_at_utc": a["accepted_at_utc"]})
                seen, last_value, last_capture, streak = True, value, a["capture_id"], []
            elif seen:
                streak.append(a)
                span = datetime.fromisoformat(streak[-1]["accepted_at_utc"]) - datetime.fromisoformat(streak[0]["accepted_at_utc"])
                if not retracted and len(streak) >= RETRACTION_CONFIRMATIONS and span >= RETRACTION_MIN_SPAN:
                    retracted = True
                    events.append({"event": "retracted", "last_listed_in_capture": last_capture,
                                   "confirming_capture_ids": [s["capture_id"] for s in streak],
                                   "confirmed_at_utc": streak[-1]["accepted_at_utc"]})
        if retracted:
            state = "retracted_pending_review"
        elif streak:
            state = "absence_pending"
        elif any(e["event"] == "recovered" for e in events):
            state = "recovered"
        else:
            state = "published"
        out[day] = {"state": state, "events": events, "absent_valid_captures": len(streak),
                    "distinct_versions": len(set(versions)), "revised": len(set(versions)) > 1,
                    "last_listed_in_capture": last_capture}
    return out


def history_summary(assessments: list[dict]) -> dict:
    invalid = [{"capture_id": a["capture_id"], "accepted_at_utc": a["accepted_at_utc"], "reasons": a["reasons"]}
               for a in assessments if not a["valid"]]
    trailing = 0
    for a in reversed(assessments):
        if a["valid"]:
            break
        trailing += 1
    return {
        "captures_assessed": len(assessments), "valid_captures": len(assessments) - len(invalid),
        "invalid_captures": invalid, "trailing_invalid_captures": trailing,
        "source_structure_changed_needs_review": trailing >= RETRACTION_CONFIRMATIONS,
        "retraction_confirmations_required": RETRACTION_CONFIRMATIONS,
        "retraction_min_span_hours": RETRACTION_MIN_SPAN.total_seconds() / 3600,
    }


def build_capture_history(captures, candidates_fn) -> dict:
    """Everything evaluation needs: per-day lifecycle plus the invalid-capture ledger."""
    assessments = assess_history(captures, candidates_fn)
    return {"days": day_lifecycle(assessments), "summary": history_summary(assessments), "assessments": assessments}
