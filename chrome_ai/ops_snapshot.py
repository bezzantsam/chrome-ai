"""Versioned, read-only, PRIVATE research-operations snapshot for the private dashboard.

One JSON document assembled only from contracts that already exist and are already verified elsewhere:

* model identity    - the attestation, the pinned frozen-model hash, and (when a ledger is supplied) the stored model bytes;
* historical skill  - ``outputs/seasonal_baseline_comparison`` re-verified against its own manifest digests, test split only;
* ingestion health  - archived source captures (``portfolio_health`` sources and freshness threshold) and the WDFW capture history
                      (``wdfw_capture_history``: validity, retraction state);
* lineage           - ``shadow_ledger_audit`` (vintages, hash chain, coverage) and, optionally, ``ledger_anchor`` verification;
* forecasts         - values only for target days whose PRIMARY seven-day vintage passed that audit; every other state says so and
                      carries no number;
* provisional 2027  - stored diagnostic snapshots, always UNAPPROVED; the scoring protocol's seal state (read, never decided);
* registry          - ``model_registry`` (species / water / model).

It computes no new science, trains nothing, reads no database (a ledger arrives as an already-verified backup bundle), writes one
new file, contains no credential, and is not for publication. The browser never sees the database: the private frontend reads this
file through an adapter (chrome-ai-web ``src/lib/ops``).

    python -m chrome_ai.ops_snapshot --out .private/ops/snapshot.json [--backup-dir DIR] [--outputs-dir outputs] [--anchors-repo DIR]
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from . import model_registry
from . import shadow_ledger_audit as audit
from .cloud_automation import MODEL_SHA
from .portfolio_health import EXPECTED_SOURCES, FEED_STALE_AFTER
from . import wdfw_capture_history as history

ROOT = Path(__file__).resolve().parent.parent
FORMAT = "chrome-ai-ops-snapshot-v1"
CLASSIFICATION = "PRIVATE RESEARCH | NOT FOR PUBLICATION | UNAPPROVED"
ORIGINS = ("private_ledger", "synthetic_fixture")
PROTOCOL_UNRESOLVED = "OWNER DECISION REQUIRED"      # the exact marker scoring_protocol uses for an undecided item
COMPARISON_DIR = "seasonal_baseline_comparison"
COMPARISON_FILES = {"yearly": "yearly_seasonal_comparison.csv", "daily": "seasonal_baseline_daily_predictions.csv",
                    "summary": "seasonal_comparison_summary.csv"}
FORBIDDEN_TEXT = (re.compile(r"postgres(?:ql)?://", re.I), re.compile(r"eyJ[A-Za-z0-9_-]{20,}"), re.compile(r"sb_secret_|service_role_key", re.I))
MAX_LISTED = 50


class SnapshotError(ValueError):
    pass


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def content_sha256(doc: dict) -> str:
    return hashlib.sha256(canonical({k: v for k, v in doc.items() if k != "content_sha256"})).hexdigest()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _utc_iso(value) -> str:
    return audit._utc(value).isoformat()


def _warning(code: str, severity: str, message: str, **extra) -> dict:
    return {"code": code, "severity": severity, "message": message, **extra}


# --------------------------------------------------------------------------------------------- model identity ----

def model_identity(repo_root: Path, model_sha: str, ledger: audit.LedgerSnapshot | None) -> dict:
    record, record_sha = None, None
    for path in sorted((Path(repo_root) / "attestations/2027").glob("*.json")) if (Path(repo_root) / "attestations/2027").is_dir() else []:
        try:
            candidate = json.loads(path.read_text())
        except ValueError:
            continue
        if isinstance(candidate, dict) and candidate.get("model_sha256") == model_sha:
            record, record_sha = candidate, _sha_file(path)
            break
    attestation = "missing" if record is None else "consistent"
    source = Path(repo_root) / "chrome_ai/shadow_model.py"
    if ledger is None:
        stored = "not_checked"
    else:
        blob = ledger.artifacts.get(model_sha)
        stored = "verified" if blob is not None and hashlib.sha256(blob).hexdigest() == model_sha else "mismatch"
    integrity = ("failed" if stored == "mismatch" else "unverified" if attestation == "missing"
                 else "verified" if stored == "verified" else "partially_verified")
    return {
        "frozen": True, "model_sha256": model_sha, "pinned_sha256": MODEL_SHA,
        "pin_matches_code": model_sha == MODEL_SHA,
        "model_id": record["model_id"] if record else None,
        "integrity": integrity, "attestation": attestation, "stored_model_bytes": stored,
        "attestation_file_sha256": record_sha,
        "model_source_sha256": _sha_file(source) if source.is_file() else None,
        "issued_claimed_utc": record.get("issue_time_claimed_utc") if record else None,
        "forecast_year": record.get("forecast_year") if record else None,
        "first_forecast_date": record.get("first_forecast_date") if record else None,
        "last_forecast_date": record.get("last_forecast_date") if record else None,
        "contains_forecast_values": record.get("contains_forecast_values") if record else None,
        "public_forecast_approval": record.get("public_forecast_approval") if record else None,
        "note": "Hash identity only. Integrity 'verified' means the attestation and the stored model bytes agree with the pinned hash; "
                "it says nothing about predictive skill.",
    }


# --------------------------------------------------------------------------------- historical performance ----

def _rows(path: Path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def historical_performance(outputs_dir: Path | None) -> dict:
    if outputs_dir is None:
        return {"state": "unavailable", "reason": "no outputs directory supplied"}
    folder = Path(outputs_dir) / COMPARISON_DIR
    manifest_path = folder / "seasonal_comparison_manifest.json"
    if not manifest_path.is_file():
        return {"state": "unavailable", "reason": f"{COMPARISON_DIR}/seasonal_comparison_manifest.json not found"}
    manifest = json.loads(manifest_path.read_text())
    problems = []
    for key, name in COMPARISON_FILES.items():
        file = folder / name
        if not file.is_file():
            problems.append(f"{name} is missing")
        elif _sha_file(file) != manifest.get("output_sha256", {}).get(key):
            problems.append(f"{name} does not match its manifest digest")
    for flag in ("approved_for_modeling", "trained_model_artifacts_saved", "production_predictions_published", "2027_data_used"):
        if manifest.get(flag) is not False:
            problems.append(f"manifest flag {flag} is not false")
    if problems:
        return {"state": "integrity_failed", "reason": "; ".join(problems), "manifest_sha256": _sha_file(manifest_path)}
    summary, yearly = _rows(folder / COMPARISON_FILES["summary"]), _rows(folder / COMPARISON_FILES["yearly"])
    candidates, models, years = [], [], set()
    for row in summary:
        selected = row["posthoc_selected_model"] == "True"
        candidates.append({"species": row["species"], "model": row["model"], "feature_set": row["feature_set"], "selected_post_hoc": selected,
                           "holdout_years": int(row["holdout_years"]), "test_days": int(row["test_days"]),
                           "baseline_mae": float(row["seasonal_climatology_pooled_mae"]), "model_mae": float(row["model_pooled_mae"]),
                           "skill_vs_baseline_pct": float(row["model_skill_vs_seasonal_pct"]),
                           "years_beating_baseline": int(row["years_beating_seasonal"])})
    for cand in candidates:
        if not cand["selected_post_hoc"]:
            continue
        rows = sorted((r for r in yearly if (r["species"], r["model"], r["feature_set"]) == (cand["species"], cand["model"], cand["feature_set"])),
                      key=lambda r: int(r["holdout_year"]))
        per_year = [{"year": int(r["holdout_year"]), "test_days": int(r["test_days"]), "baseline_mae": float(r["seasonal_climatology_mae"]),
                     "model_mae": float(r["model_mae"]), "skill_vs_baseline_pct": float(r["model_skill_vs_seasonal_pct"])} for r in rows]
        years |= {r["year"] for r in per_year}
        models.append({**cand, "split": "test", "yearly": per_year, "in_sample_metrics": None})
    return {
        "state": "available", "status": manifest["status"], "manifest_sha256": _sha_file(manifest_path),
        "output_sha256": dict(manifest["output_sha256"]),
        "evidence_level": "retrospective_post_hoc_selected_not_prospective",
        "splits": {
            "training": {"rule": "for each held-out year, only earlier calendar years (expanding window); the baseline also uses earlier years only",
                         "metrics_reported": False},
            "test": {"rule": "whole held-out fishing years, never random days; no 2027 data", "years": sorted(years)},
        },
        "models": models, "candidates": candidates,
        "warnings": [manifest["warning"], *manifest.get("inputs_sha256", {}).get("source_warnings", [])],
        "baseline": dict(manifest.get("seasonal_baseline", {})),
    }


# -------------------------------------------------------------------------------------- ingestion health ----

def ingestion_health(ledger: audit.LedgerSnapshot | None, now: datetime) -> dict:
    if ledger is None:
        return {"state": "unavailable", "reason": "no verified ledger backup supplied", "sources": [], "warnings": []}
    warnings, sources = [], []
    for key, label in EXPECTED_SOURCES.items():
        rows = [c for c in ledger.captures if c["source_key"] == key]
        if not rows:
            sources.append({"key": key, "label": label, "status": "no_captures", "capture_count": 0, "unique_versions": 0,
                            "last_accepted_utc": None, "age_hours": None})
            warnings.append(_warning("no_captures", "warning", f"No archived source captures: {label}", source=key))
            continue
        last = max(audit._utc(c["accepted_at_utc"]) for c in rows)
        stale = last < now - FEED_STALE_AFTER
        sources.append({"key": key, "label": label, "status": "stale" if stale else "ok", "capture_count": len(rows),
                        "unique_versions": len({c["sha256"] for c in rows}), "last_accepted_utc": last.isoformat(),
                        "age_hours": round((now - last).total_seconds() / 3600, 1)})
        if stale:
            warnings.append(_warning("stale_feed", "warning", f"Archived source feed may be stale: {label}", source=key))
    capture_history = audit.capture_history_of(ledger)
    summary = capture_history["summary"]
    states: dict[str, int] = {}
    for info in capture_history["days"].values():
        states[info["state"]] = states.get(info["state"], 0) + 1
    if summary["source_structure_changed_needs_review"]:
        warnings.append(_warning("source_structure_changed", "critical", "The most recent WDFW captures are all invalid: the page changed shape or is failing."))
    if states.get("retracted_pending_review"):
        warnings.append(_warning("retraction_pending_review", "warning", f"{states['retracted_pending_review']} published day(s) retracted, excluded from scoring pending review."))
    if states.get("absence_pending"):
        warnings.append(_warning("absence_pending", "info", f"{states['absence_pending']} day(s) absent from the latest valid capture; not yet confirmed."))
    return {
        "state": "available", "stale_after_days": FEED_STALE_AFTER.days, "sources": sources,
        "wdfw_capture_history": {
            "captures_assessed": summary["captures_assessed"], "valid_captures": summary["valid_captures"],
            "invalid_captures": summary["invalid_captures"][:MAX_LISTED], "trailing_invalid_captures": summary["trailing_invalid_captures"],
            "source_structure_changed_needs_review": summary["source_structure_changed_needs_review"],
            "retraction_rule": {"consecutive_valid_captures": summary["retraction_confirmations_required"],
                                "minimum_span_hours": summary["retraction_min_span_hours"]},
            "day_states": dict(sorted(states.items())),
        },
        "warnings": warnings,
    }


# ------------------------------------------------------------------------------------------------ lineage ----

def lineage(ledger: audit.LedgerSnapshot | None, report: dict | None, anchors: dict | None) -> dict:
    if ledger is None or report is None:
        return {"state": "unavailable", "reason": "no verified ledger backup supplied"}
    chain = audit.build_chain(ledger)
    by_run = {i["run_id"]: i for i in ledger.issuances}
    vintages = []
    for entry in chain:
        issuance = by_run[entry["run_id"]]
        vintages.append({"seq": entry["seq"], "run_id": entry["run_id"], "accepted_at_utc": entry["accepted_at_utc"],
                         "claimed_issued_at_utc": _utc_iso(issuance["claimed_issued_at_utc"]),
                         "forecast_count": int(issuance["forecast_count"]),
                         "first_forecast_date": audit._day(issuance["first_forecast_date"]).isoformat(),
                         "last_forecast_date": audit._day(issuance["last_forecast_date"]).isoformat(),
                         "entry_hash": entry["entry_hash"]})
    review: dict[str, int] = {}
    for finding in report["review_findings"]:
        review[finding["code"]] = review.get(finding["code"], 0) + 1
    return {
        "state": "available", "audit_status": report["status"],
        "chain": dict(report["chain"]), "counts": dict(report["counts"]),
        "violations": [{"code": v["code"], "detail": v["detail"]} for v in report["violations"][:MAX_LISTED]],
        "violation_count": len(report["violations"]), "review_finding_counts": dict(sorted(review.items())),
        "vintages": vintages[-MAX_LISTED:], "anchors": anchors or {"state": "not_checked"},
        "coverage": {k: report["coverage"][k] for k in ("primary_vintage_present", "missing")},
    }


def anchor_state(chain: list[dict], anchors_repo: Path | None, public_key_b64: str | None) -> dict:
    if anchors_repo is None:
        return {"state": "not_checked"}
    from . import ledger_anchor
    result = ledger_anchor.verify_anchors(Path(anchors_repo), chain=chain, public_key_b64=public_key_b64)
    return {"state": "verified" if result["status"] == "pass" else "failed", "anchors": result.get("anchors", 0),
            "violation_codes": sorted({v["code"] for v in result["violations"]})[:MAX_LISTED]}


# ---------------------------------------------------------------------------------------------- forecasts ----

def forecasts(ledger: audit.LedgerSnapshot | None, report: dict | None, anchors: dict | None, as_of: date, model_sha: str) -> dict:
    """Daily Buoy 10 Chinook values, only for target days whose primary seven-day vintage passed the audit."""
    horizon = [as_of + timedelta(days=n) for n in range(audit.HORIZON_DAYS + 1)]
    base = {"shadow_prospective_unvalidated": True, "approved_for_public": False, "window": [horizon[0].isoformat(), horizon[-1].isoformat()]}

    def none(reason: str, detail: str) -> dict:
        return {**base, "state": "no_valid_forecast", "reasons": [{"code": reason, "detail": detail}],
                "days": [{"date": d.isoformat(), "state": "no_valid_forecast", "reason": reason} for d in horizon]}

    if ledger is None or report is None:
        return none("no_ledger", "No verified ledger backup was supplied, so no forecast can be shown.")
    if report["status"] != "pass":
        return none("audit_failed", f"The ledger audit reports {len(report['violations'])} violation(s); forecast values are withheld.")
    if anchors and anchors.get("state") == "failed":
        return none("anchors_failed", "Anchor verification failed; forecast values are withheld.")
    coverage = {c["target"]: c for c in audit.primary_vintage_coverage(ledger, as_of, model_sha=model_sha)}
    predictions = {(r["run_id"], audit._day(r["forecast_date_local"]).isoformat()): r for r in ledger.predictions}
    accepted = {i["run_id"]: _utc_iso(i["accepted_at_utc"]) for i in ledger.issuances}
    days = []
    for day in horizon:
        entry = coverage.get(day.isoformat())
        if entry is None:
            days.append({"date": day.isoformat(), "state": "no_valid_forecast", "reason": "outside_the_2027_forecast_season"})
        elif entry["status"] != "primary_vintage_present":
            days.append({"date": day.isoformat(), "state": "no_valid_forecast", "reason": entry["status"]})
        else:
            row = predictions[(entry["run_id"], day.isoformat())]
            days.append({"date": day.isoformat(), "state": "valid", "run_id": entry["run_id"], "accepted_at_utc": accepted[entry["run_id"]],
                         "predicted_retained_chinook_cpue": float(row["predicted_retained_chinook_cpue"]),
                         "fixed_seasonal_baseline_cpue": float(row["fixed_seasonal_baseline_cpue"]),
                         "unit": "retained Chinook per sampled angler (WDFW index)"})
    valid = [d for d in days if d["state"] == "valid"]
    reasons = [] if valid else [{"code": "no_primary_vintage_in_window", "detail": "No audited seven-day-ahead vintage covers any day in the window."}]
    return {**base, "state": "valid" if valid else "no_valid_forecast", "reasons": reasons, "days": days}


# ------------------------------------------------------------------------------------------ provisional 2027 ----

SEAL_LINE = re.compile(r"([0-9a-f]{64})  ([^\s/\\]+)\n?")     # exactly what scoring_protocol.seal() writes: "<sha256>  <file name>\n"
MAX_SEAL_BYTES = 1024


def _no_protocol(state: str, problems: list[str]) -> dict:
    return {"state": state, "sealed": False, "preregistered": False, "seal_state": "unchecked", "unresolved_decisions": [], "decisions": [],
            "problems": problems}


def seal_state(path: Path) -> tuple[str, list[str]]:
    """Checks the seal file against the protocol bytes. ('absent' | 'valid' | 'invalid_format' | 'mismatch', problems).

    Compatible with ``scoring_protocol.seal`` / ``seal_problems`` (PR #21): the recorded digest must equal the SHA-256 of the exact
    protocol bytes. Stricter on malformed input: anything that is not the exact two-field line #21 writes, a symlink, an oversized or
    unreadable seal, or a seal naming a different file is "invalid_format", never "absent" and never "valid"."""
    path = Path(path)
    seal = path.with_suffix(".json.sha256")
    if not seal.is_symlink() and not seal.exists():
        return "absent", []
    try:
        if seal.is_symlink() or not seal.is_file() or seal.stat().st_size > MAX_SEAL_BYTES:
            return "invalid_format", ["the seal is not a small regular file"]
        match = SEAL_LINE.fullmatch(seal.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return "invalid_format", ["the seal could not be read"]
    if match is None or match.group(2) != path.name:
        return "invalid_format", ["the seal is not '<sha256>  <protocol file name>'"]
    if match.group(1) != _sha_file(path):
        return "mismatch", ["the protocol file changed after it was sealed"]
    return "valid", []


def protocol_state(path: Path) -> dict:
    """Seal and preregistration state of the 2027 scoring protocol. Fails closed: ``sealed`` / ``preregistered`` are True only when the
    seal file records the SHA-256 of the exact protocol bytes, no owner decision is unresolved, the protocol claims PREREGISTERED, and
    (when ``chrome_ai.scoring_protocol`` from PR #21 is importable and this is its own protocol file) it reports no drift. Any
    inconsistency is the explicit state ``invalid_seal``; an unreadable protocol is ``invalid_protocol``. Never decides an owner decision."""
    path = Path(path)
    if not path.is_file():
        return {**_no_protocol("protocol_file_absent", []), "problems": []}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        raw = cfg["owner_decisions"]
        decisions = [{"id": str(d["id"]), "topic": str(d["topic"]), "status": str(d["status"])} for d in raw]
        if not isinstance(cfg, dict) or not isinstance(raw, list):
            raise TypeError("owner_decisions must be a list")
    except (OSError, ValueError, KeyError, TypeError):
        return _no_protocol("invalid_protocol", ["the protocol file could not be read as a protocol"])
    unresolved = [d["id"] for d in decisions if d["status"] == PROTOCOL_UNRESOLVED]
    claims = bool(cfg.get("preregistered")) or cfg.get("status") == "PREREGISTERED"
    state, problems = seal_state(path)
    if state == "absent" and claims:
        problems = ["claims to be preregistered but has no seal"]
    if state == "valid":
        if unresolved:
            problems.append("sealed while owner decisions are unresolved")
        if not (cfg.get("preregistered") is True and cfg.get("status") == "PREREGISTERED"):
            problems.append("sealed but does not state status PREREGISTERED with preregistered true")
        try:
            from . import scoring_protocol as sp           # PR #21; optional until it is in this stack
        except ImportError:
            sp = None
        if sp is not None and path.resolve() == Path(sp.CONFIG).resolve():
            problems.extend(f"drift: {p}" for p in sp.all_problems(cfg))
    out = {"state": "read", "status": cfg.get("status"), "file_sha256": _sha_file(path), "seal_state": state,
           "sealed": state == "valid" and not problems, "preregistered": state == "valid" and not problems and claims,
           "unresolved_decisions": unresolved, "decisions": decisions, "problems": problems}
    if problems:
        out["state"] = "invalid_seal"
    return out


def provisional_2027(ledger: audit.LedgerSnapshot | None, report: dict | None, protocol: dict) -> dict:
    out = {"approved": False, "label": "UNAPPROVED - provisional diagnostic only", "protocol": protocol}
    if ledger is None or report is None:
        return {**out, "state": "unavailable", "reason": "no verified ledger backup supplied"}
    approved_rows = sum(1 for r in [*ledger.candidates, *ledger.snapshots] if r.get("scoring_approved"))
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    latest = max(ledger.snapshots, key=lambda r: (audit._utc(r["accepted_at_utc"]) if r.get("accepted_at_utc") else earliest, r["snapshot_id"]), default=None)
    trusted = report["status"] == "pass"
    coverage = report["coverage"]["days"]
    counts: dict[str, int] = {}
    for c in coverage:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    snapshot = None
    if latest is not None:
        snapshot = {"snapshot_id": latest["snapshot_id"], "evaluation_version": latest["evaluation_version"],
                    "scoring_status": latest["scoring_status"], "accepted_at_utc": _utc_iso(latest["accepted_at_utc"]) if latest.get("accepted_at_utc") else None,
                    "eligible_forecast_days": latest["eligible_forecast_days"], "observed_candidate_days": latest["observed_candidate_days"],
                    "paired_diagnostic_days": latest["paired_diagnostic_days"], "revision_conflict_days": latest["revision_conflict_days"],
                    "provisional_model_mae": float(latest["provisional_model_mae"]) if trusted and latest["provisional_model_mae"] is not None else None,
                    "provisional_baseline_mae": float(latest["provisional_baseline_mae"]) if trusted and latest["provisional_baseline_mae"] is not None else None,
                    "values_withheld_because_audit_failed": not trusted}
    return {**out, "state": "available", "scoring_approved_rows": approved_rows, "candidate_days_stored": len(ledger.candidates),
            "evaluation_snapshots_stored": len(ledger.snapshots), "latest_snapshot": snapshot,
            "eligibility": {"target_days": len(coverage), "by_status": dict(sorted(counts.items()))}}


# --------------------------------------------------------------------------------------------- assembly ----

def build_snapshot(*, repo_root: Path = ROOT, now: datetime, as_of: date | None = None, ledger: audit.LedgerSnapshot | None = None,
                   outputs_dir: Path | None = None, anchors_repo: Path | None = None, public_key_b64: str | None = None,
                   model_sha: str | None = None, origin: str = "private_ledger", protocol_path: Path | None = None,
                   registry_path: Path | None = None) -> dict:
    if origin not in ORIGINS:
        raise SnapshotError(f"origin must be one of {ORIGINS}")
    now = audit._utc(now)
    as_of = as_of or now.astimezone(audit.LOCAL_TZ).date()
    model_sha = model_sha or MODEL_SHA
    repo_root = Path(repo_root)
    if origin == "private_ledger" and model_sha != MODEL_SHA:
        raise SnapshotError("a private-ledger snapshot must use the pinned frozen model hash; a different model is only allowed for synthetic fixtures")
    if origin == "synthetic_fixture" and ledger is not None and ledger_holds_frozen_model(ledger):
        raise SnapshotError("this ledger holds the pinned frozen model, so it is not synthetic and cannot be labelled synthetic_fixture")
    report = audit.audit(ledger, as_of=as_of, model_sha=model_sha) if ledger is not None else None
    anchors = anchor_state(audit.build_chain(ledger), anchors_repo, public_key_b64) if ledger is not None else None
    registry = model_registry.load(registry_path) if registry_path else model_registry.load()
    doc = {
        "format": FORMAT, "origin": origin, "classification": CLASSIFICATION,
        "generated_at_utc": now.isoformat(), "as_of": as_of.isoformat(),
        "model_identity": model_identity(repo_root, model_sha, ledger),
        "historical_performance": historical_performance(outputs_dir),
        "ingestion_health": ingestion_health(ledger, now),
        "forecasts": forecasts(ledger, report, anchors, as_of, model_sha),
        "lineage": lineage(ledger, report, anchors),
        "provisional_2027": provisional_2027(ledger, report, protocol_state(protocol_path or repo_root / "infra/protocol/preregistered_2027_scoring_protocol.json")),
        "registry": registry,
    }
    if origin == "synthetic_fixture":
        doc["synthetic_notice"] = SYNTHETIC_NOTICE
    doc["content_sha256"] = content_sha256(doc)
    problems = validate_snapshot(doc)
    if problems:
        raise SnapshotError("the assembled snapshot violates its own contract: " + "; ".join(problems))
    return doc


# ------------------------------------------------------------------------------------------------ contract ----

SYNTHETIC_NOTICE = "SYNTHETIC FIXTURE: artificial data for tests and layout work; never produced from the real ledger or the frozen model."


def ledger_holds_frozen_model(ledger: audit.LedgerSnapshot) -> bool:
    """True when the ledger stores the pinned frozen model or any issuance made with it: such a ledger is real, whatever its caller says."""
    return MODEL_SHA in ledger.artifacts or any(i.get("model_sha256") == MODEL_SHA for i in ledger.issuances)


TOP_KEYS = {"format", "origin", "classification", "generated_at_utc", "as_of", "model_identity", "historical_performance",
            "ingestion_health", "forecasts", "lineage", "provisional_2027", "registry", "content_sha256"}


def validate_snapshot(doc: dict) -> list[str]:
    """Structural and safety invariants a consumer may rely on. Returns the problems (empty list = valid)."""
    problems: list[str] = []
    expected = TOP_KEYS | ({"synthetic_notice"} if isinstance(doc, dict) and doc.get("origin") == "synthetic_fixture" else set())
    if not isinstance(doc, dict) or set(doc) != expected:
        return [f"top-level keys must be exactly {sorted(expected)}"]
    if doc["format"] != FORMAT:
        problems.append("unknown format")
    if doc["origin"] not in ORIGINS:
        problems.append(f"origin must be one of {ORIGINS} (a snapshot is never MOCK)")
    if doc["classification"] != CLASSIFICATION:
        problems.append("classification must mark the snapshot private and unapproved")
    if doc["content_sha256"] != content_sha256(doc):
        problems.append("content_sha256 does not match the content")
    text = json.dumps(doc)
    for pattern in FORBIDDEN_TEXT:
        if pattern.search(text):
            problems.append(f"credential-like text present ({pattern.pattern})")
    model = doc["model_identity"]
    if doc["origin"] == "synthetic_fixture" and doc.get("synthetic_notice") != SYNTHETIC_NOTICE:
        problems.append("a synthetic fixture must carry the exact synthetic notice")
    if doc["origin"] == "private_ledger":     # defence in depth: the compared constant is the code's pin, never a value the document supplies
        if model.get("model_sha256") != MODEL_SHA or model.get("pinned_sha256") != MODEL_SHA or model.get("pin_matches_code") is not True:
            problems.append("a private-ledger snapshot must describe the pinned frozen model (model_sha256 == MODEL_SHA)")
    if model.get("frozen") is not True or model.get("integrity") not in ("verified", "partially_verified", "unverified", "failed"):
        problems.append("model_identity must be frozen with a known integrity state")
    perf = doc["historical_performance"]
    if perf.get("state") not in ("available", "unavailable", "integrity_failed"):
        problems.append("historical_performance.state is invalid")
    if perf.get("state") == "available":
        for m in perf["models"]:
            if m.get("split") != "test" or m.get("in_sample_metrics") is not None:
                problems.append("historical models must report the test split only (no in-sample metric)")
        if perf["splits"]["training"].get("metrics_reported") is not False:
            problems.append("training metrics must not be reported as performance")
    elif any(k in perf for k in ("models", "candidates")):
        problems.append("an unavailable or failed historical section must carry no numbers")
    fc = doc["forecasts"]
    if fc.get("state") not in ("valid", "no_valid_forecast") or fc.get("approved_for_public") is not False or fc.get("shadow_prospective_unvalidated") is not True:
        problems.append("forecasts must be shadow, unvalidated and not approved for public use")
    valid_days = [d for d in fc.get("days", []) if d.get("state") == "valid"]
    for d in fc.get("days", []):
        has_number = any(k in d for k in ("predicted_retained_chinook_cpue", "fixed_seasonal_baseline_cpue"))
        if d.get("state") == "valid":
            if not (isinstance(d.get("predicted_retained_chinook_cpue"), float) and isinstance(d.get("fixed_seasonal_baseline_cpue"), float) and d.get("run_id")):
                problems.append("a valid forecast day needs finite numbers and its vintage run_id")
        elif d.get("state") == "no_valid_forecast":
            if has_number or not d.get("reason"):
                problems.append("a no-valid-forecast day must carry a reason and no number")
        else:
            problems.append("forecast day state is invalid")
    if (fc.get("state") == "valid") != bool(valid_days):
        problems.append("forecasts.state must be 'valid' exactly when a valid day exists")
    if fc.get("state") == "no_valid_forecast" and not fc.get("reasons"):
        problems.append("no_valid_forecast needs at least one reason")
    prov = doc["provisional_2027"]
    if prov.get("approved") is not False or not str(prov.get("label", "")).startswith("UNAPPROVED"):
        problems.append("provisional 2027 must be marked UNAPPROVED")
    if prov.get("scoring_approved_rows", 0) != 0:
        problems.append("a scoring-approved row exists in the ledger (never allowed)")
    proto = prov["protocol"]
    if proto.get("sealed") is True and proto.get("unresolved_decisions"):
        problems.append("the protocol cannot be sealed with unresolved decisions")
    if proto.get("sealed") is True and (proto.get("seal_state") != "valid" or proto.get("state") != "read" or proto.get("problems")):
        problems.append("the protocol can be sealed only when its seal verifies against the protocol bytes and nothing is inconsistent")
    if proto.get("preregistered") is True and proto.get("sealed") is not True:
        problems.append("the protocol cannot be preregistered without a verified seal")
    if proto.get("state") in ("invalid_seal", "invalid_protocol") and (proto.get("sealed") or proto.get("preregistered") or not proto.get("problems")):
        problems.append("an invalid protocol or seal must fail closed (not sealed, not preregistered) and say why")
    if doc["lineage"].get("state") == "available" and doc["lineage"].get("audit_status") != "pass" and fc.get("state") == "valid":
        problems.append("a failed audit must not coexist with a valid forecast")
    try:
        model_registry.validate_entries(doc["registry"]["entries"])
    except model_registry.RegistryError as exc:
        problems.append(f"registry: {exc}")
    return problems


# ------------------------------------------------------------------------------------------ output safety ----

PRIVATE_DIR = ".private"
DENIED_PARTS = frozenset({"public", "docs", "static", "dist", "build", "out", ".next", "node_modules", "fixtures", "screens", ".github", "tests"})


def _enclosing_git_root(directory: Path) -> Path | None:
    for candidate in (directory, *directory.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _git(root: Path, *args: str) -> int:
    import subprocess
    try:
        return subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return 128


def check_output_path(out: Path, *, repo_root: Path = ROOT) -> Path:
    """The only place a snapshot may be written. Returns the symlink-resolved destination, or raises SnapshotError.

    The snapshot can hold forecast values and ledger identifiers, so it must never land where git, a build or a web server could
    publish it. Rules (all evaluated on the RESOLVED path, so a symlinked parent or final file cannot redirect the write):
    a ``*.json`` file under a ``.private`` directory; no ``public``/``docs``/``static``/``dist``/``build``/``out``/``.next``/``node_modules``/
    ``fixtures``/``screens``/``.github``/``tests`` directory anywhere on the path; not inside this repository's working tree; not a symlink;
    and when inside any other git working tree (the consuming frontend), the file must be git-ignored and not tracked."""
    out = Path(out)
    if not out.name.endswith(".json") or out.name in (".json",):
        raise SnapshotError("the output file must be named *.json")
    lexical = Path(os.path.abspath(out))
    if os.path.lexists(lexical) and (lexical.is_symlink() or lexical.is_dir()):
        raise SnapshotError("the output path is a symlink or a directory; refusing to write through it")
    target = Path(os.path.realpath(lexical.parent)) / lexical.name        # resolves every existing symlink in the parent chain
    parts = target.parts[:-1]
    if PRIVATE_DIR not in parts:
        raise SnapshotError(f"unsafe destination: the snapshot must be written under a '{PRIVATE_DIR}' directory (e.g. <chrome-ai-web>/{PRIVATE_DIR}/ops/snapshot.json)")
    for part in parts:
        if part in DENIED_PARTS:
            raise SnapshotError(f"unsafe destination: the path passes through a '{part}' directory")
    repo = Path(os.path.realpath(repo_root))
    if target == repo or repo in target.parents:
        raise SnapshotError("unsafe destination: inside the chrome-ai working tree, where it could be committed")
    work = _enclosing_git_root(target.parent)
    if work is not None:
        rel = str(target.relative_to(work))
        if _git(work, "ls-files", "--error-unmatch", "--", rel) == 0:
            raise SnapshotError("unsafe destination: the path is tracked by git")
        if _git(work, "check-ignore", "-q", "--", rel) != 0:
            raise SnapshotError("unsafe destination: inside a git working tree that does not ignore this path (add .private/ to its .gitignore)")
    return target


def write_new_private_file(target: Path, text: str) -> None:
    """Exclusive create (never overwrites), owner-only permissions, no symlink followed; re-checks the parent after creating it."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if Path(os.path.realpath(target.parent)) != target.parent:
        raise SnapshotError("unsafe destination: the parent directory changed while it was being created")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True,
                        help="NEW *.json file to write, under a gitignored .private/ directory outside this repository (never overwrites)")
    parser.add_argument("--backup-dir", type=Path, help="a verified chrome-ai-appdata-backup-v1 folder (never a database)")
    parser.add_argument("--outputs-dir", type=Path, help="directory holding seasonal_baseline_comparison/ (default: ./outputs if present)")
    parser.add_argument("--anchors-repo", type=Path)
    parser.add_argument("--public-key", default=None)
    parser.add_argument("--as-of", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)
    try:
        target = check_output_path(args.out)                          # before anything is read or built
        outputs = args.outputs_dir or (ROOT / "outputs" if (ROOT / "outputs").is_dir() else None)
        ledger = audit.load_backup(args.backup_dir) if args.backup_dir else None
        doc = build_snapshot(now=datetime.now(timezone.utc), as_of=args.as_of, ledger=ledger, outputs_dir=outputs,        # always origin=private_ledger
                             anchors_repo=args.anchors_repo, public_key_b64=args.public_key)
        write_new_private_file(target, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    except SnapshotError as exc:
        print(f"ops_snapshot: refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"written": str(target), "content_sha256": doc["content_sha256"], "forecast_state": doc["forecasts"]["state"],
                      "historical": doc["historical_performance"]["state"], "ledger": "supplied" if ledger else "absent"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
