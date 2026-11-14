"""Explicit, inspectable revision report for the 2027 prospective ledger (JSON + human-readable text).

It never changes anything. It lists, for every target date, the original forecast vintage and every later same-day
vintage (run ids, timestamps, prediction ids, source/ledger/manifest hashes, field-by-field diffs) and states which
vintage is used for scoring (the FIRST server-accepted one; later ones are reported, never scored). For observations it
lists every distinct version seen across valid WDFW captures (capture ids and SHA-256 of the original bytes, status,
kept, anglers, rate, field diffs), states that revised days are quarantined (not scored) pending review, and includes the
retraction/recovery lifecycle and the invalid-capture ledger. The report is private research output (it contains
forecast values) and is content-addressed (``report_sha256``) so a later copy can be compared byte for byte.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from . import shadow_ledger_audit as audit
from .shadow_forecast import LOCAL_TZ
from . import wdfw_prospective_eval as prospective

FORMAT = "chrome-ai-revision-report-v1"
FORECAST_FIELDS = ("predicted_retained_chinook_cpue", "fixed_seasonal_baseline_cpue", "tide_high_ft", "tide_low_ft",
                   "tide_range_ft", "regulation_status")
OBSERVATION_FIELDS = ("sample_status", "chinook_kept", "sampled_anglers", "observed_retained_cpue")


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def _num(v):
    return None if v is None else float(v) if isinstance(v, (int, float)) or hasattr(v, "__float__") and not isinstance(v, str) else v


def _forecast_revisions(snapshot: audit.LedgerSnapshot) -> list[dict]:
    issuances = {i["run_id"]: i for i in snapshot.issuances}
    groups: dict[tuple, list] = defaultdict(list)
    for row in snapshot.predictions:
        issuance = issuances.get(row["run_id"])
        if issuance is None:
            continue
        accepted = audit._utc(issuance["accepted_at_utc"])
        groups[(audit._day(row["forecast_date_local"]), accepted.astimezone(LOCAL_TZ).date())].append((accepted, row["run_id"], row, issuance))
    out = []
    for (target, issue_day), versions in sorted(groups.items()):
        if len(versions) < 2:
            continue
        versions.sort(key=lambda v: (v[0], v[1]))
        listed, diffs = [], []
        first_values = None
        for index, (accepted, run_id, row, issuance) in enumerate(versions):
            values = {f: (row.get(f) if isinstance(row.get(f), str) else _num(row.get(f))) for f in FORECAST_FIELDS}
            values["noaa_sha256"] = issuance["noaa_sha256"]
            listed.append({
                "role": "original_used_for_scoring" if index == 0 else "later_same_day_not_scored",
                "run_id": run_id, "accepted_at_utc": accepted.isoformat(),
                "claimed_issued_at_utc": audit._utc(issuance["claimed_issued_at_utc"]).isoformat(),
                "prediction_id": row["prediction_id"], "noaa_sha256": issuance["noaa_sha256"],
                "prediction_ledger_sha256": issuance["prediction_ledger_sha256"],
                "local_manifest_sha256": issuance["local_manifest_sha256"], "values": values})
            if index == 0:
                first_values = values
                continue
            for field, original in first_values.items():
                if values[field] != original:
                    delta = (values[field] - original) if isinstance(original, float) and isinstance(values[field], float) else None
                    diffs.append({"field": field, "original": original, "later": values[field], "delta": delta,
                                  "later_run_id": run_id})
        out.append({"target_date": target.isoformat(), "issue_day_pacific": issue_day.isoformat(),
                    "used_for_scoring": {"run_id": versions[0][1], "prediction_id": versions[0][2]["prediction_id"],
                                         "accepted_at_utc": versions[0][0].isoformat(), "rule": "first server-accepted"},
                    "has_differences": bool(diffs), "vintages": listed, "field_diffs": diffs})
    return out


def _observation_revisions(snapshot: audit.LedgerSnapshot, history: dict) -> list[dict]:
    captures = {c["capture_id"]: c for c in snapshot.captures}
    versions: dict[str, list[dict]] = defaultdict(list)
    for a in history["assessments"]:
        if not a["valid"]:
            continue
        capture = captures[a["capture_id"]]
        parsed = prospective.candidates_from_source(snapshot.blobs[capture["sha256"]], a["capture_id"], audit._utc(capture["accepted_at_utc"]))
        for row in parsed:
            versions[row["forecast_date_local"]].append({
                "capture_id": a["capture_id"], "capture_sha256": capture["sha256"],
                "accepted_at_utc": audit._utc(capture["accepted_at_utc"]).isoformat(),
                **{f: _num(row[f]) if f != "sample_status" else row[f] for f in OBSERVATION_FIELDS}})
    out = []
    for day, seen in sorted(versions.items()):
        distinct = []
        for item in seen:
            key = tuple(item[f] for f in OBSERVATION_FIELDS)
            if not distinct or distinct[-1][0] != key:
                distinct.append((key, item))
        if len(distinct) < 2:
            continue
        first = distinct[0][1]
        diffs = [{"field": f, "original": first[f], "later": item[f], "later_capture_id": item["capture_id"]}
                 for _, item in distinct[1:] for f in OBSERVATION_FIELDS if item[f] != first[f]]
        out.append({"date": day, "scoring_use": "quarantined_pending_review_not_scored",
                    "versions": [item for _, item in distinct], "field_diffs": diffs})
    return out


def build_report(snapshot: audit.LedgerSnapshot) -> dict:
    history = audit.capture_history_of(snapshot)
    retractions = [{"date": d, "state": info["state"], "events": info["events"],
                    "absent_valid_captures": info["absent_valid_captures"]}
                   for d, info in history["days"].items() if info["state"] != "published" or info["events"][1:]]
    body = {
        "format": FORMAT, "private_not_for_publication": True, "contains_forecast_values": True,
        "scoring_rule": ("A forecast is scored from the FIRST server-accepted vintage issued exactly seven Pacific "
                         "calendar days before its target; later same-day vintages are listed here and never scored. "
                         "A revised or retracted observation day is excluded from scoring pending review."),
        "forecast_revisions": _forecast_revisions(snapshot),
        "observation_revisions": _observation_revisions(snapshot, history),
        "observation_lifecycle": retractions,
        "invalid_captures": history["summary"]["invalid_captures"],
        "capture_rules": {"retraction_confirmations_required": history["summary"]["retraction_confirmations_required"],
                          "retraction_min_span_hours": history["summary"]["retraction_min_span_hours"]},
    }
    body["counts"] = {"forecast_targets_with_multiple_same_day_vintages": len(body["forecast_revisions"]),
                      "of_which_with_differences": sum(r["has_differences"] for r in body["forecast_revisions"]),
                      "observation_days_revised": len(body["observation_revisions"]),
                      "observation_days_with_lifecycle_events": len(retractions),
                      "invalid_captures": len(body["invalid_captures"])}
    body["report_sha256"] = hashlib.sha256(_canonical(body)).hexdigest()
    return body


def render_text(report: dict) -> str:
    lines = [f"# Chrome AI 2027 revision report ({report['format']})", "",
             "PRIVATE research output: contains forecast values; not for publication; no accuracy claim.", "",
             f"Report SHA-256: `{report['report_sha256']}`", "", f"Rule: {report['scoring_rule']}", ""]
    counts = report["counts"]
    lines += ["## Counts", ""] + [f"- {k.replace('_', ' ')}: {v}" for k, v in counts.items()] + [""]
    lines += ["## Same-day forecast vintages", ""]
    if not report["forecast_revisions"]:
        lines += ["None.", ""]
    for rev in report["forecast_revisions"]:
        used = rev["used_for_scoring"]
        lines += [f"### Target {rev['target_date']} (issued {rev['issue_day_pacific']} Pacific): "
                  f"{'DIFFERENCES' if rev['has_differences'] else 'identical values'}",
                  f"Used for scoring: run `{used['run_id']}` accepted {used['accepted_at_utc']} ({used['rule']})", ""]
        for v in rev["vintages"]:
            lines.append(f"- **{v['role']}**: run `{v['run_id']}`, accepted {v['accepted_at_utc']}, prediction `{v['prediction_id'][:16]}...`, "
                         f"NOAA `{v['noaa_sha256'][:16]}...`, ledger `{v['prediction_ledger_sha256'][:16]}...`, manifest `{v['local_manifest_sha256'][:16]}...`")
        for d in rev["field_diffs"]:
            lines.append(f"  - diff `{d['field']}`: {d['original']} -> {d['later']}" + (f" (delta {d['delta']:+.6g})" if d["delta"] is not None else "")
                         + f" in run `{d['later_run_id']}`")
        lines.append("")
    lines += ["## Revised observation days (quarantined, not scored)", ""]
    if not report["observation_revisions"]:
        lines += ["None.", ""]
    for rev in report["observation_revisions"]:
        lines += [f"### {rev['date']}: {rev['scoring_use']}", ""]
        for v in rev["versions"]:
            lines.append(f"- capture `{v['capture_id'][:16]}...` (bytes SHA-256 `{v['capture_sha256'][:16]}...`) accepted {v['accepted_at_utc']}: "
                         f"{v['sample_status']}, kept {v['chinook_kept']}, anglers {v['sampled_anglers']}, rate {v['observed_retained_cpue']}")
        for d in rev["field_diffs"]:
            lines.append(f"  - diff `{d['field']}`: {d['original']} -> {d['later']} (capture `{d['later_capture_id'][:16]}...`)")
        lines.append("")
    lines += ["## Retraction / recovery lifecycle", ""]
    if not report["observation_lifecycle"]:
        lines += ["None.", ""]
    for item in report["observation_lifecycle"]:
        lines.append(f"- {item['date']}: **{item['state']}** ({' > '.join(e['event'] for e in item['events'])})")
    lines += ["", "## Invalid captures (ignored for retraction purposes)", ""]
    if not report["invalid_captures"]:
        lines += ["None.", ""]
    for c in report["invalid_captures"]:
        lines.append(f"- `{c['capture_id'][:16]}...` {c['accepted_at_utc']}: {'; '.join(c['reasons'])}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, help="write revision_report.json and revision_report.md here (never overwrites)")
    args = parser.parse_args(argv)
    report = build_report(audit.load_backup(args.backup_dir))
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        with (args.out_dir / "revision_report.json").open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write("\n")
        with (args.out_dir / "revision_report.md").open("x", encoding="utf-8") as handle:
            handle.write(render_text(report))
    print(json.dumps({"report_sha256": report["report_sha256"], "counts": report["counts"], "forecast_values_printed": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
