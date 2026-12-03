"""Read-only integrity audit of the 2027 prospective shadow-forecast ledger.

What it proves, offline, from a verified private backup bundle (or any in-memory snapshot of the same tables):

* **Append-only history.** Every forecast issuance is linked into a SHA-256 hash chain (ordered by the database's own
  acceptance time). A previously recorded *anchor* (chain length plus head hash, no forecast values) must still be a
  prefix of today's chain, so deleting, inserting, re-ordering, back-dating or rewriting any earlier issuance is detected.
* **Frozen before the outcome existed.** Every stored prediction is replayed from the stored ledger bytes (digest,
  per-row ``prediction_id``, optional model replay) and must have been accepted by the server *before* any captured
  WDFW observation of its target date existed, and strictly before its target day started.
* **Revisions never rewrite silently.** Successive captures of the WDFW page are re-parsed from their original bytes;
  changed values and published days that later disappear are reported (never overwritten, never scored).
* **Missing is not zero.** A numeric observation requires a sampled, observed status with kept/anglers evidence and an
  exactly matching rate; every other status must carry no number; zero-sample evaluations have *null* error.

It never writes to a database, never trains, never touches the frozen model bytes and prints no forecast values.
It is a verifier, not a promotion path: nothing here approves scoring or publishes anything.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import tempfile

from .cloud_automation import FIRST_RUN_DAY, HORIZON_DAYS, LAST_RUN_DAY, MODEL_SHA, YEAR
from .private_cloud_backup import ORIGINAL_RUN, decode, verify_bundle
from .shadow_forecast import LOCAL_TZ, SCHEMA, build_shadow_predictions, canonical_bytes, sha
from .shadow_model import load_spec
from . import wdfw_prospective_eval as prospective
from .wdfw_capture_history import build_capture_history

CHAIN_DOMAIN = "chrome-ai-shadow-ledger-chain-v1"
ANCHOR_FORMAT = "chrome-ai-shadow-ledger-anchor-v1"
GENESIS = "0" * 64
SOURCE_KEY = "wdfw_buoy10_index"
MIN_ACCEPT_SKEW_SECONDS, MAX_ACCEPT_SKEW_SECONDS = -30.0, 600.0  # same bounds the runner enforces at insert time
NUMERIC_TOLERANCE = 1e-9
OBSERVED = "observed_unverified_regulations"


def _utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Ledger timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _day(value) -> date:
    return value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value))


def _local_day(value) -> date:
    return _utc(value).astimezone(LOCAL_TZ).date()


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


@dataclass
class LedgerSnapshot:
    """Decoded rows of the nine private tables this audit needs (all plain dicts)."""
    issuances: list[dict] = field(default_factory=list)
    predictions: list[dict] = field(default_factory=list)
    artifacts: dict[str, bytes] = field(default_factory=dict)       # private_artifacts: sha256 -> bytes
    captures: list[dict] = field(default_factory=list)              # source_captures
    blobs: dict[str, bytes] = field(default_factory=dict)           # source_blobs: sha256 -> bytes
    candidates: list[dict] = field(default_factory=list)            # wdfw_2027_daily_candidates
    snapshots: list[dict] = field(default_factory=list)             # provisional_2027_evaluation_snapshots


def load_backup(folder: Path) -> LedgerSnapshot:
    """Load a backup bundle only after the existing offline verifier has accepted every digest."""
    folder = Path(folder)
    verify_bundle(folder)

    def rows(table: str) -> list[dict]:
        out = []
        with gzip.open(folder / f"{table}.jsonl.gz", "rb") as handle:
            for line in handle:
                out.append({k: decode(v) for k, v in json.loads(line).items()})
        return out

    return LedgerSnapshot(
        issuances=rows("forecast_issuances"), predictions=rows("forecast_predictions"),
        artifacts={r["sha256"]: bytes(r["content"]) for r in rows("private_artifacts")},
        captures=rows("source_captures"), blobs={r["sha256"]: bytes(r["content"]) for r in rows("source_blobs")},
        candidates=rows("wdfw_2027_daily_candidates"), snapshots=rows("provisional_2027_evaluation_snapshots"),
    )


# ------------------------------------------------------------------ hash chain ----

def _predictions_by_run(snapshot: LedgerSnapshot) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in snapshot.predictions:
        grouped[row["run_id"]].append(row)
    for rows in grouped.values():
        rows.sort(key=lambda r: _day(r["forecast_date_local"]))
    return grouped


def _predictions_digest(rows: list[dict]) -> str:
    return sha(_canonical([
        [r["prediction_id"], _day(r["forecast_date_local"]).isoformat(),
         repr(float(r["predicted_retained_chinook_cpue"])), repr(float(r["fixed_seasonal_baseline_cpue"]))]
        for r in rows
    ]))


def chain_payload(issuance: dict, predictions: list[dict]) -> dict:
    return {
        "run_id": issuance["run_id"], "forecast_year": int(issuance["forecast_year"]),
        "claimed_issued_at_utc": _utc(issuance["claimed_issued_at_utc"]).isoformat(),
        "accepted_at_utc": _utc(issuance["accepted_at_utc"]).isoformat(),
        "model_sha256": issuance["model_sha256"], "noaa_sha256": issuance["noaa_sha256"],
        "prediction_ledger_sha256": issuance["prediction_ledger_sha256"],
        "local_manifest_sha256": issuance["local_manifest_sha256"],
        "forecast_count": int(issuance["forecast_count"]),
        "first_forecast_date": _day(issuance["first_forecast_date"]).isoformat(),
        "last_forecast_date": _day(issuance["last_forecast_date"]).isoformat(),
        "predictions_sha256": _predictions_digest(predictions),
    }


def entry_hash(previous: str, payload: dict) -> str:
    return hashlib.sha256(CHAIN_DOMAIN.encode() + b"\n" + previous.encode() + b"\n" + _canonical(payload)).hexdigest()


def build_chain(snapshot: LedgerSnapshot) -> list[dict]:
    """Chain ordered by (server acceptance time, run id): the order the ledger actually grew."""
    by_run = _predictions_by_run(snapshot)
    ordered = sorted(snapshot.issuances, key=lambda r: (_utc(r["accepted_at_utc"]), r["run_id"]))
    chain, previous = [], GENESIS
    for seq, issuance in enumerate(ordered):
        payload = chain_payload(issuance, by_run.get(issuance["run_id"], []))
        digest = entry_hash(previous, payload)
        chain.append({"seq": seq, "run_id": issuance["run_id"], "accepted_at_utc": payload["accepted_at_utc"],
                      "prev_hash": previous, "entry_hash": digest})
        previous = digest
    return chain


def anchor_document(chain: list[dict]) -> dict:
    """Hash-only commitment to publish somewhere the database owner cannot edit (like the existing attestations)."""
    head = chain[-1] if chain else None
    return {
        "format": ANCHOR_FORMAT, "entries": len(chain),
        "head_run_id": head["run_id"] if head else None,
        "head_accepted_at_utc": head["accepted_at_utc"] if head else None,
        "head_hash": head["entry_hash"] if head else GENESIS,
        "contains_forecast_values": False, "contains_credentials": False,
    }


def check_anchor(chain: list[dict], anchor: dict) -> list[dict]:
    if anchor.get("format") != ANCHOR_FORMAT or not isinstance(anchor.get("entries"), int) or anchor["entries"] < 0:
        return [_violation("anchor_invalid", "The anchor file is not a recognised chrome-ai ledger anchor.")]
    n = anchor["entries"]
    if len(chain) < n:
        return [_violation("history_deleted_since_anchor",
                           f"The anchor recorded {n} issuances but the ledger now has {len(chain)}.")]
    expected = chain[n - 1]["entry_hash"] if n else GENESIS
    if expected != anchor.get("head_hash"):
        return [_violation("history_rewritten_since_anchor",
                           f"The first {n} issuances no longer hash to the anchored head: an earlier issuance was "
                           "altered, inserted, removed, re-ordered or re-timed.")]
    return []


# ------------------------------------------------------------------ findings ----

def _violation(code: str, detail: str, **extra) -> dict:
    return {"code": code, "detail": detail, **extra}


def _model_from_artifacts(snapshot: LedgerSnapshot, model_sha: str):
    blob = snapshot.artifacts.get(model_sha)
    if blob is None or hashlib.sha256(blob).hexdigest() != model_sha:
        return None
    with tempfile.TemporaryDirectory(prefix="chrome_ai_audit_model_") as tmp:
        path = Path(tmp) / "model.json"
        path.write_bytes(blob)
        return load_spec(path)[0]


def _check_artifact(snapshot: LedgerSnapshot, digest: str, what: str, run_id: str, out: list) -> bytes | None:
    blob = snapshot.artifacts.get(digest)
    if blob is None:
        out.append(_violation("artifact_missing", f"{what} bytes are not archived", run_id=run_id))
        return None
    if hashlib.sha256(blob).hexdigest() != digest:
        out.append(_violation("artifact_digest_mismatch", f"archived {what} bytes do not hash to their key", run_id=run_id))
        return None
    return blob


def check_vintages(snapshot: LedgerSnapshot, *, model_sha: str | None = None, original_runs=(ORIGINAL_RUN,),
                   replay: bool = True) -> list[dict]:
    """Per-issuance proofs: timing, ledger bytes, row digests, stored rows, window and (optionally) model replay."""
    model_sha = model_sha or MODEL_SHA
    out: list[dict] = []
    by_run = _predictions_by_run(snapshot)
    model = _model_from_artifacts(snapshot, model_sha) if replay else None
    seen_runs = set()
    for issuance in snapshot.issuances:
        run = issuance["run_id"]
        if run in seen_runs:
            out.append(_violation("duplicate_run_id", "A run id appears twice", run_id=run))
        seen_runs.add(run)
        original = run in original_runs
        accepted, claimed = _utc(issuance["accepted_at_utc"]), _utc(issuance["claimed_issued_at_utc"])
        accepted_local = accepted.astimezone(LOCAL_TZ).date()
        if issuance["model_sha256"] != model_sha:
            out.append(_violation("wrong_model", "Issuance does not use the frozen model digest", run_id=run))
        if int(issuance["forecast_year"]) != YEAR:
            out.append(_violation("wrong_year", "Issuance is not for the 2027 season", run_id=run))
        if not original:
            skew = (accepted - claimed).total_seconds()
            if not MIN_ACCEPT_SKEW_SECONDS <= skew <= MAX_ACCEPT_SKEW_SECONDS:
                out.append(_violation("claimed_time_untrustworthy",
                                      f"claimed and server-accepted times differ by {skew:.0f}s", run_id=run))
            if not FIRST_RUN_DAY <= accepted_local <= LAST_RUN_DAY:
                out.append(_violation("issuance_outside_predeclared_window",
                                      f"accepted on {accepted_local}, outside {FIRST_RUN_DAY}..{LAST_RUN_DAY}", run_id=run))
        rows = by_run.get(run, [])
        if len(rows) != int(issuance["forecast_count"]) or not rows:
            out.append(_violation("prediction_count_mismatch", "Stored predictions do not match the issuance count", run_id=run))
        for row in rows:
            target = _day(row["forecast_date_local"])
            if target <= accepted_local or target <= claimed.astimezone(LOCAL_TZ).date():
                out.append(_violation("prediction_not_strictly_future",
                                      f"{target} is not after the issue day {accepted_local}", run_id=run))
        if rows and (_day(issuance["first_forecast_date"]) != _day(rows[0]["forecast_date_local"])
                     or _day(issuance["last_forecast_date"]) != _day(rows[-1]["forecast_date_local"])):
            out.append(_violation("prediction_range_mismatch", "First/last forecast dates disagree with stored rows", run_id=run))
        noaa = _check_artifact(snapshot, issuance["noaa_sha256"], "NOAA source", run, out)
        ledger = _check_artifact(snapshot, issuance["prediction_ledger_sha256"], "prediction ledger", run, out)
        manifest_bytes = _check_artifact(snapshot, issuance["local_manifest_sha256"], "issuance manifest", run, out)
        manifest = None
        if manifest_bytes is not None:
            try:
                manifest = json.loads(manifest_bytes)
            except ValueError:
                out.append(_violation("manifest_unreadable", "Archived manifest is not JSON", run_id=run))
        if manifest is not None:
            if (manifest.get("run_id") != run or _utc(manifest.get("issued_at_utc", "1970-01-01T00:00:00+00:00")) != claimed
                    or manifest.get("model_artifact_sha256") != model_sha
                    or manifest.get("target_outcomes_ingested") is not False
                    or manifest.get("allow_automatic_retraining") is not False
                    or manifest.get("public_advice_enabled") is not False
                    or manifest.get("allow_model_promotion") is not False):
                out.append(_violation("manifest_disagrees", "Manifest identity, time or safety flags disagree with the ledger", run_id=run))
            if not original:
                expected_target = (accepted_local + timedelta(days=HORIZON_DAYS)).isoformat()
                if (manifest.get("primary_scoring_horizon_calendar_days") != HORIZON_DAYS
                        or manifest.get("primary_scoring_target_date") != expected_target):
                    out.append(_violation("primary_horizon_not_declared",
                                          "Manifest does not declare the seven-day target for its own issue day", run_id=run))
        if ledger is not None:
            before = len(out)
            ledger_rows = _check_ledger(ledger, issuance, rows, model_sha, claimed, run, out)
            if ledger_rows is not None and model is not None and noaa is not None and len(out) == before:
                try:
                    replayed = build_shadow_predictions(
                        model, noaa, forecast_year=YEAR, issued_at_utc=claimed, model_sha256=model_sha,
                        source_sha256=issuance["noaa_sha256"])
                    if not _rows_equal(ledger_rows, replayed):
                        out.append(_violation("replay_disagrees", "Replaying the frozen model on the archived NOAA bytes "
                                              "does not reproduce the archived ledger", run_id=run))
                except ValueError as exc:
                    out.append(_violation("replay_failed", f"Replay refused the archived inputs: {exc}", run_id=run))
    return out


def _rows_equal(actual: list[dict], rebuilt: list[dict]) -> bool:
    if len(actual) != len(rebuilt):
        return False
    for a, b in zip(actual, rebuilt):
        if set(a) != set(b):
            return False
        for key, value in b.items():
            if key == "prediction_id":
                continue
            if isinstance(value, float):
                if not math.isclose(float(a[key]), value, rel_tol=0, abs_tol=NUMERIC_TOLERANCE):
                    return False
            elif a[key] != value:
                return False
    return True


def _check_ledger(ledger: bytes, issuance: dict, stored: list[dict], model_sha: str, claimed: datetime,
                  run: str, out: list) -> list[dict] | None:
    lines = ledger.decode("utf-8").splitlines()
    parsed = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            out.append(_violation("ledger_unreadable", "A ledger line is not JSON", run_id=run))
            return None
        parsed.append(row)
    ok = True
    for row in parsed:
        copy = dict(row)
        if copy.pop("prediction_id", None) != sha(canonical_bytes(copy)):
            out.append(_violation("prediction_id_mismatch", "A ledger row does not hash to its prediction_id", run_id=run))
            ok = False
        if (row.get("schema") != SCHEMA or _utc(row.get("issued_at_utc", "1970-01-01T00:00:00+00:00")) != claimed
                or row.get("model_artifact_sha256") != model_sha or row.get("mode") != "shadow_not_public"
                or row.get("observations_used_from_forecast_year") is not False or "actual_cpue" in row):
            out.append(_violation("ledger_row_provenance", "A ledger row's provenance or safety flags are wrong", run_id=run))
            ok = False
    ledger_by_id = {r["prediction_id"]: r for r in parsed}
    if len(parsed) != len(stored) or {s["prediction_id"] for s in stored} != set(ledger_by_id):
        out.append(_violation("stored_rows_differ_from_ledger", "Stored prediction ids differ from the archived ledger", run_id=run))
        return None
    for s in stored:
        r = ledger_by_id[s["prediction_id"]]
        if (r["forecast_date_local"] != _day(s["forecast_date_local"]).isoformat()
                or not math.isclose(float(s["predicted_retained_chinook_cpue"]), float(r["predicted_retained_chinook_cpue"]), rel_tol=0, abs_tol=1e-12)
                or not math.isclose(float(s["fixed_seasonal_baseline_cpue"]), float(r["fixed_seasonal_baseline_cpue"]), rel_tol=0, abs_tol=1e-12)):
            out.append(_violation("stored_rows_differ_from_ledger",
                                  "A stored prediction value or date differs from the immutable ledger bytes", run_id=run))
            return None
    return parsed if ok else None


def divergent_same_day_vintages(snapshot: LedgerSnapshot) -> list[dict]:
    """Review finding: several issuances on one Pacific day gave different values for one target. The scoring rule keeps
    the FIRST accepted one and ignores the rest; this makes any difference visible instead of silent."""
    seen: dict[tuple, list] = defaultdict(list)
    accepted = {i["run_id"]: _utc(i["accepted_at_utc"]) for i in snapshot.issuances}
    for row in snapshot.predictions:
        if row["run_id"] in accepted:
            key = (_day(row["forecast_date_local"]), accepted[row["run_id"]].astimezone(LOCAL_TZ).date())
            seen[key].append((accepted[row["run_id"]], row["run_id"], float(row["predicted_retained_chinook_cpue"])))
    findings = []
    for (target, issue_day), versions in sorted(seen.items()):
        versions.sort()
        if len(versions) > 1 and any(abs(v[2] - versions[0][2]) > 1e-12 for v in versions[1:]):
            findings.append({"code": "same_day_vintage_divergence", "target": target.isoformat(),
                             "issue_day": issue_day.isoformat(), "scored_run_id": versions[0][1],
                             "ignored_run_ids": [v[1] for v in versions[1:]]})
    return findings


def primary_vintage_coverage(snapshot: LedgerSnapshot, as_of: date, *, model_sha: str | None = None) -> list[dict]:
    """For every August target: which seven-day vintage is scored, or an explicit, permanent 'missing' (never rebuilt)."""
    model_sha = model_sha or MODEL_SHA
    rows = [(r["forecast_date_local"], r["predicted_retained_chinook_cpue"], r["fixed_seasonal_baseline_cpue"],
             r["run_id"], next(i["accepted_at_utc"] for i in snapshot.issuances if i["run_id"] == r["run_id"]),
             model_sha, True, True)
            for r in snapshot.predictions if any(i["run_id"] == r["run_id"] for i in snapshot.issuances)]
    chosen = _with_model(model_sha, lambda: prospective.choose_seven_day_forecasts(rows))
    coverage = []
    for offset in range(31):
        target = date(YEAR, 8, 1) + timedelta(days=offset)
        issue_day = target - timedelta(days=HORIZON_DAYS)
        if not FIRST_RUN_DAY <= issue_day <= LAST_RUN_DAY:
            status = "not_scheduled"
        elif target in chosen:
            status = "primary_vintage_present"
        elif issue_day > as_of:
            status = "pending"
        else:
            status = "missing_vintage_stays_missing"
        coverage.append({"target": target.isoformat(), "status": status,
                         "run_id": chosen[target]["run_id"] if target in chosen else None})
    return coverage


def _with_model(model_sha: str, function):
    """Run production selection/evaluation code, temporarily pointing its pinned model digest at a synthetic one."""
    if model_sha == prospective.MODEL_SHA:
        return function()
    original = prospective.MODEL_SHA
    prospective.MODEL_SHA = model_sha
    try:
        return function()
    finally:
        prospective.MODEL_SHA = original


# ------------------------------------------------------------------ observations ----

def candidate_id_of(row: dict) -> str:
    """Recompute the content address the stager assigned (see wdfw_prospective_eval.candidates_from_source)."""
    body = {
        "capture_id": row["capture_id"], "forecast_date_local": _day(row["forecast_date_local"]).isoformat(),
        "parser_version": row["parser_version"], "source_strata": row["source_strata"],
        "sampled_strata": row["sampled_strata"], "sample_status": row["sample_status"],
        "chinook_kept": _num(row["chinook_kept"]), "sampled_anglers": _num(row["sampled_anglers"]),
        "observed_retained_cpue": _num(row["observed_retained_cpue"]), "scoring_approved": False,
    }
    return hashlib.sha256(prospective.canonical(body)).hexdigest()


def _num(value):
    return None if value is None else float(value)


def check_observations(snapshot: LedgerSnapshot) -> tuple[list[dict], list[dict]]:
    """Return (violations, review_findings) for the stored WDFW candidates and the capture history behind them."""
    violations, review = [], []
    captures = {c["capture_id"]: c for c in snapshot.captures}
    for row in snapshot.candidates:
        day = _day(row["forecast_date_local"])
        capture = captures.get(row["capture_id"])
        if capture is None:
            violations.append(_violation("candidate_capture_missing", "Candidate has no archived source capture", date=day.isoformat()))
        elif _local_day(capture["accepted_at_utc"]) <= day:
            violations.append(_violation("observation_captured_before_day_ended",
                                         "Outcome claimed before its sample day ended", date=day.isoformat()))
        if row.get("scoring_approved") is not False:
            violations.append(_violation("scoring_approved_set", "A candidate is marked scoring-approved", date=day.isoformat()))
        if candidate_id_of(row) != row["candidate_id"]:
            violations.append(_violation("candidate_id_mismatch", "Stored candidate does not hash to its content address",
                                         date=day.isoformat()))
        violations.extend(_missingness_violations(row, day))
    ordered = sorted((c for c in snapshot.captures if c["source_key"] == SOURCE_KEY),
                     key=lambda c: (_utc(c["accepted_at_utc"]), c["capture_id"]))
    previous: dict[str, tuple] | None = None
    previous_id = None
    parsed_by_capture: dict[str, dict[str, dict]] = {}
    for capture in ordered:
        raw = snapshot.blobs.get(capture["sha256"])
        if raw is None or hashlib.sha256(raw).hexdigest() != capture["sha256"]:
            violations.append(_violation("capture_bytes_missing_or_altered", "Original WDFW bytes do not match the capture digest",
                                         capture_id=capture["capture_id"]))
            continue
        try:
            reparsed = prospective.candidates_from_source(raw, capture["capture_id"], _utc(capture["accepted_at_utc"]))
        except ValueError as exc:
            review.append({"code": "capture_not_parseable", "capture_id": capture["capture_id"], "detail": str(exc)})
            continue
        by_date = {r["forecast_date_local"]: r for r in reparsed}
        parsed_by_capture[capture["capture_id"]] = by_date
        for r in reparsed:
            violations.extend(_missingness_violations(r, _day(r["forecast_date_local"])))
        current = {d: (r["sample_status"], r["observed_retained_cpue"]) for d, r in by_date.items()}
        if previous is not None:
            for d in sorted(set(previous) & set(current)):
                if previous[d] != current[d]:
                    review.append({"code": "source_revision", "date": d, "capture_id": capture["capture_id"],
                                   "detail": "Same day, different status or value than an earlier capture: "
                                             "quarantined from scoring until reviewed."})
        if current or previous is None:
            previous, previous_id = current, capture["capture_id"]
    review.extend(_retraction_findings(snapshot))
    reproducible = {cid: {r["candidate_id"] for r in by.values()} for cid, by in parsed_by_capture.items()}
    for row in snapshot.candidates:
        known = reproducible.get(row["capture_id"])
        if known is not None and row["candidate_id"] not in known:
            violations.append(_violation("staged_candidate_not_reproducible",
                                         "A stored candidate cannot be reproduced from its capture's original bytes",
                                         date=_day(row["forecast_date_local"]).isoformat()))
    return violations, review


def capture_history_of(snapshot: LedgerSnapshot) -> dict:
    """Validity assessment + per-day lifecycle of every archived WDFW capture (see wdfw_capture_history)."""
    captures = [(c["capture_id"], c["sha256"], c["accepted_at_utc"], c["data_status"], snapshot.blobs.get(c["sha256"], b""))
                for c in snapshot.captures if c["source_key"] == SOURCE_KEY]
    return build_capture_history(captures, prospective.candidates_from_source)


def _retraction_findings(snapshot: LedgerSnapshot) -> list[dict]:
    history = capture_history_of(snapshot)
    findings = []
    for a in history["assessments"]:
        if not a["valid"]:
            findings.append({"code": "invalid_capture", "capture_id": a["capture_id"], "reasons": a["reasons"],
                             "detail": "Ignored for retraction purposes (outage, malformed, truncated or structurally changed page)."})
    if history["summary"]["source_structure_changed_needs_review"]:
        findings.append({"code": "source_structure_changed_needs_review",
                         "detail": "The most recent captures are all invalid: the WDFW page changed shape or is failing."})
    for day, info in history["days"].items():
        if info["state"] == "retracted_pending_review":
            findings.append({"code": "retraction_confirmed", "date": day, "events": info["events"],
                             "detail": "Absent from enough consecutive valid captures: excluded from scoring pending review."})
        elif info["state"] == "absence_pending":
            findings.append({"code": "absence_pending", "date": day, "absent_valid_captures": info["absent_valid_captures"],
                             "detail": "Absent from the latest valid capture(s) but not yet confirmed; still scored."})
        elif info["state"] == "recovered":
            findings.append({"code": "retraction_recovered", "date": day, "events": info["events"],
                             "detail": "The day reappeared; the conflict is cleared and the history is kept."})
    return findings


def _missingness_violations(row: dict, day: date) -> list[dict]:
    status, cpue = row["sample_status"], row.get("observed_retained_cpue")
    kept, anglers = row.get("chinook_kept"), row.get("sampled_anglers")
    problems = []
    if status not in prospective.STATUSES:
        problems.append("unknown status")
    elif status == OBSERVED:
        if cpue is None or kept is None or anglers is None or float(anglers) <= 0:
            problems.append("an observed day lacks catch, effort or a rate (missing would become a number)")
        elif not math.isclose(float(cpue), float(kept) / float(anglers), rel_tol=1e-9, abs_tol=1e-12) or float(cpue) < 0:
            problems.append("rate disagrees with kept/anglers")
    elif cpue is not None:
        problems.append("a non-observed day carries a numeric rate")
    return [_violation("missing_observation_as_number", "; ".join(problems), date=day.isoformat())] if problems else []


def check_frozen_before_observation(snapshot: LedgerSnapshot) -> list[dict]:
    """No stored prediction may be accepted after an observation of its target date had already been captured."""
    first_seen: dict[date, datetime] = {}
    captures = {c["capture_id"]: c for c in snapshot.captures}
    for row in snapshot.candidates:
        capture = captures.get(row["capture_id"])
        if capture is None:
            continue
        when, day = _utc(capture["accepted_at_utc"]), _day(row["forecast_date_local"])
        if day not in first_seen or when < first_seen[day]:
            first_seen[day] = when
    accepted = {i["run_id"]: _utc(i["accepted_at_utc"]) for i in snapshot.issuances}
    out = []
    for row in snapshot.predictions:
        target = _day(row["forecast_date_local"])
        when = accepted.get(row["run_id"])
        if when is None:
            out.append(_violation("prediction_without_issuance", "Stored prediction has no issuance", run_id=row["run_id"]))
        elif target in first_seen and when >= first_seen[target]:
            out.append(_violation("forecast_not_frozen_before_observation",
                                  f"{row['run_id']} was accepted at/after the first captured observation of {target}",
                                  run_id=row["run_id"], target=target.isoformat()))
    return out


# ------------------------------------------------------------------ evaluation ----

def evaluation_inputs(snapshot: LedgerSnapshot, *, model_sha: str | None = None) -> tuple[list[tuple], list[tuple]]:
    """The exact tuples ``wdfw_prospective_eval.read_inputs`` would read, built from a snapshot (no database)."""
    model_sha = model_sha or MODEL_SHA
    issuances = {i["run_id"]: i for i in snapshot.issuances}
    captures = {c["capture_id"]: c for c in snapshot.captures if c["source_key"] == SOURCE_KEY}
    forecasts = [(p["forecast_date_local"], p["predicted_retained_chinook_cpue"], p["fixed_seasonal_baseline_cpue"],
                  p["run_id"], issuances[p["run_id"]]["accepted_at_utc"], issuances[p["run_id"]]["model_sha256"], True, True)
                 for p in snapshot.predictions if p["run_id"] in issuances and issuances[p["run_id"]]["model_sha256"] == model_sha]
    observations = [(c["candidate_id"], c["capture_id"], c["forecast_date_local"], c["sample_status"],
                     c["observed_retained_cpue"], captures[c["capture_id"]]["accepted_at_utc"])
                    for c in snapshot.candidates
                    if c["capture_id"] in captures and c["parser_version"] == prospective.PARSER]
    return forecasts, observations


def replay_evaluation(snapshot: LedgerSnapshot, *, model_sha: str | None = None) -> dict:
    model_sha = model_sha or MODEL_SHA
    forecasts, observations = evaluation_inputs(snapshot, model_sha=model_sha)
    history = capture_history_of(snapshot)
    return _with_model(model_sha, lambda: prospective.evaluate(forecasts, observations, history))


def check_evaluation_snapshots(snapshot: LedgerSnapshot) -> list[dict]:
    out = []
    for row in snapshot.snapshots:
        sid = row["snapshot_id"]
        summary = {
            "evaluation_version": row["evaluation_version"], "model_sha256": row["model_sha256"],
            "scoring_status": row["scoring_status"], "scoring_approved": False,
            "coverage_days": row["coverage_days"], "eligible_forecast_days": row["eligible_forecast_days"],
            "observed_candidate_days": row["observed_candidate_days"],
            "paired_diagnostic_days": row["paired_diagnostic_days"],
            "revision_conflict_days": row["revision_conflict_days"],
            "provisional_model_mae": _num(row["provisional_model_mae"]),
            "provisional_baseline_mae": _num(row["provisional_baseline_mae"]),
            "evidence": row["evidence"],
        }
        if row.get("scoring_approved") is not False or row["scoring_status"] != "unapproved_provisional_only":
            out.append(_violation("snapshot_marked_approved", "An evaluation snapshot claims approved scoring", snapshot_id=sid))
        if hashlib.sha256(prospective.canonical(summary)).hexdigest() != sid:
            out.append(_violation("snapshot_id_mismatch", "Stored evaluation does not hash to its snapshot id", snapshot_id=sid))
        days = row["evidence"]["days"]
        pairs = [d for d in days if d.get("diagnostic_pair_only")]
        if len(pairs) != row["paired_diagnostic_days"]:
            out.append(_violation("snapshot_pair_count_mismatch", "Paired-day count disagrees with its evidence", snapshot_id=sid))
        if row["paired_diagnostic_days"] == 0 and (row["provisional_model_mae"] is not None or row["provisional_baseline_mae"] is not None):
            out.append(_violation("zero_pairs_not_null", "A zero-pair evaluation reports a number instead of null", snapshot_id=sid))
        for d in days:
            if d.get("diagnostic_pair_only") and (d["observation_status"] != OBSERVED or d.get("source_revision_conflict")
                                                  or d.get("retraction_conflict")):
                out.append(_violation("unscorable_day_paired", "A missing, unsampled or revised day was paired", snapshot_id=sid,
                                      date=d["forecast_date"]))
            if not d.get("diagnostic_pair_only") and "reported_retained_cpue" in d:
                out.append(_violation("unscorable_day_has_value", "An unpaired day carries an observed value", snapshot_id=sid,
                                      date=d["forecast_date"]))
        incomplete = [d for d in pairs if "frozen_model_prediction" not in d or "reported_retained_cpue" not in d]
        if incomplete:
            out.append(_violation("snapshot_pair_evidence_incomplete", "A paired day lacks its prediction or observation", snapshot_id=sid))
        elif pairs and row["provisional_model_mae"] is not None:
            mae = sum(abs(d["frozen_model_prediction"] - d["reported_retained_cpue"]) for d in pairs) / len(pairs)
            if not math.isclose(mae, float(row["provisional_model_mae"]), rel_tol=1e-9, abs_tol=1e-12):
                out.append(_violation("snapshot_mae_mismatch", "Stored error does not follow from its own evidence", snapshot_id=sid))
    return out


# ------------------------------------------------------------------ orchestration ----

def audit(snapshot: LedgerSnapshot, *, as_of: date, anchor: dict | None = None, model_sha: str | None = None,
          original_runs=(ORIGINAL_RUN,), replay: bool = True) -> dict:
    model_sha = model_sha or MODEL_SHA
    chain = build_chain(snapshot)
    violations = check_vintages(snapshot, model_sha=model_sha, original_runs=original_runs, replay=replay)
    if anchor is not None:
        violations += check_anchor(chain, anchor)
    obs_violations, review = check_observations(snapshot)
    violations += obs_violations + check_frozen_before_observation(snapshot) + check_evaluation_snapshots(snapshot)
    review += divergent_same_day_vintages(snapshot)
    coverage = primary_vintage_coverage(snapshot, as_of, model_sha=model_sha)
    missing = [c["target"] for c in coverage if c["status"] == "missing_vintage_stays_missing"]
    if missing:
        review.append({"code": "missing_primary_vintages", "targets": missing,
                       "detail": "No seven-day-ahead issuance exists for these targets; they are never reconstructed "
                                 "and are not scored."})
    return {
        "status": "pass" if not violations else "fail",
        "chain": {"entries": len(chain), "head_hash": chain[-1]["entry_hash"] if chain else GENESIS,
                  "head_run_id": chain[-1]["run_id"] if chain else None, "anchor_checked": anchor is not None},
        "violations": violations, "review_findings": review,
        "coverage": {"primary_vintage_present": sum(c["status"] == "primary_vintage_present" for c in coverage),
                     "missing": len(missing), "days": coverage},
        "counts": {"issuances": len(snapshot.issuances), "predictions": len(snapshot.predictions),
                   "captures": len(snapshot.captures), "candidates": len(snapshot.candidates),
                   "evaluation_snapshots": len(snapshot.snapshots)},
        "scoring_approved_rows": 0, "forecast_values_printed": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backup-dir", type=Path, required=True,
                        help="a verified chrome-ai-appdata-backup-v1 folder (the weekly private backup artifact)")
    parser.add_argument("--anchor", type=Path, help="a previously written anchor file that must remain a prefix")
    parser.add_argument("--write-anchor", type=Path, help="write a NEW hash-only anchor (never overwrites)")
    parser.add_argument("--as-of", type=date.fromisoformat, default=None, help="Pacific-local date for coverage (default today)")
    args = parser.parse_args(argv)
    snapshot = load_backup(args.backup_dir)
    anchor = json.loads(args.anchor.read_text()) if args.anchor else None
    as_of = args.as_of or datetime.now(timezone.utc).astimezone(LOCAL_TZ).date()
    report = audit(snapshot, as_of=as_of, anchor=anchor)
    if args.write_anchor and report["status"] == "pass":
        with args.write_anchor.open("x", encoding="utf-8") as handle:
            json.dump(anchor_document(build_chain(snapshot)), handle, indent=2, sort_keys=True)
            handle.write("\n")
    report["coverage"] = {k: v for k, v in report["coverage"].items() if k != "days"}
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
