"""Private, read-only Chrome-AI MLOps health dashboard from verified Supabase data.

The report contains operational counts, source freshness, model hash validation,
and exact-seven-day forecast coverage. It is NOT a fishing forecast, does not
publish user-specific predictions, does not evaluate 2027 outcomes, and never
claims prospective skill. Database transaction is expressly READ ONLY.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
from html import escape
import json
import os
from pathlib import Path

from .cloud_automation import (
    ENV_NAME, MODEL_SHA, validate_writer_connection, read_frozen_model,
)
from .cloud_source_archive import verify_connection
from .wdfw_prospective_eval import choose_seven_day_forecasts

ORIGINAL_RUN = "20261111T083414941082Z-7450d011-fecdac1d"
EXPECTED_SOURCES = {
    "wdfw_buoy10_index": "WDFW Buoy 10",
    "odfw_columbia_weekly_report": "ODFW weekly Columbia",
    "astoria_tide_predictions": "NOAA Astoria tides",
    "noaa_ndbc_46029_realtime": "NOAA/NDBC 46029",
}


def utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Expected timezone-aware cloud timestamp")
    return value.astimezone(timezone.utc)


def capture_freshness(last: datetime | None, *, now: datetime) -> tuple[str, int]:
    """Assess archive capture recency, not the freshness or eligibility of observations.

    The existing archive runs daily in August/September and weekly otherwise.
    Allow three days in season and sixteen days outside it for missed runs.
    A future capture is a clock/provenance anomaly, not a fresh capture.
    """
    now = utc(now)
    # The first daily run may not yet have happened on August 1. Give the
    # weekly archive a three-day transition before requiring daily recency.
    in_daily_cadence = now.month == 9 or (now.month == 8 and now.day >= 4)
    max_age = 3 if in_daily_cadence else 16
    if last is None:
        return "missing", max_age
    last = utc(last)
    if last > now:
        return "future_timestamp", max_age
    if last < now - timedelta(days=max_age):
        return "stale", max_age
    return "current", max_age


def build_report(conn, *, now: datetime) -> dict:
    """Only SELECTs, with independent frozen-model checksum verification."""
    now = utc(now)
    verify_connection(conn)
    model = read_frozen_model(conn)
    if not model:
        raise ValueError("Attested frozen model is absent")

    original = conn.execute(
        "select count(*) from chrome_ai.forecast_predictions where run_id=%s",
        (ORIGINAL_RUN,),
    ).fetchone()[0]
    if original != 31:
        raise ValueError("Original November 2026 forecast archive is incomplete")

    total_forecasts, issuances = conn.execute(
        "select (select count(*) from chrome_ai.forecast_predictions), "
        "(select count(*) from chrome_ai.forecast_issuances)"
    ).fetchone()
    blobs, captures = conn.execute(
        "select (select count(*) from chrome_ai.source_blobs), "
        "(select count(*) from chrome_ai.source_captures)"
    ).fetchone()
    source_rows = conn.execute(
        """
        select source_key, count(*), count(distinct sha256),
               max(accepted_at_utc)
        from chrome_ai.source_captures
        group by source_key
        """
    ).fetchall()
    source_by_key = {
        key: (count, versions, utc(latest))
        for key, count, versions, latest in source_rows
    }
    providers = []
    alerts = []
    for key, label in EXPECTED_SOURCES.items():
        value = source_by_key.get(key)
        freshness, max_age = capture_freshness(None if value is None else value[2], now=now)
        if freshness == "missing":
            alerts.append(f"No archived source captures: {label}")
        elif freshness == "stale":
            alerts.append(f"Archived source feed may be stale: {label}")
        elif freshness == "future_timestamp":
            alerts.append(f"Archived source capture has a future timestamp: {label}")
        providers.append({
            "key": key, "label": label,
            "capture_count": 0 if value is None else value[0],
            "unique_versions": 0 if value is None else value[1],
            "last_accepted_utc": None if value is None else value[2].isoformat(),
            "capture_freshness": freshness, "stale_after_days": max_age,
        })

    rows = conn.execute(
        """
        select p.forecast_date_local, p.predicted_retained_chinook_cpue,
               p.fixed_seasonal_baseline_cpue, i.run_id, i.accepted_at_utc,
               i.model_sha256, i.shadow_only, i.no_actual_outcomes_used
        from chrome_ai.forecast_predictions p
        join chrome_ai.forecast_issuances i on i.run_id=p.run_id
        where p.forecast_date_local between date '2027-08-01' and date '2027-08-31'
        """,
    ).fetchall()
    exact_seven_day = choose_seven_day_forecasts(rows)
    candidates, diagnostic_snapshots = conn.execute(
        "select (select count(*) from chrome_ai.wdfw_2027_daily_candidates), "
        "(select count(*) from chrome_ai.provisional_2027_evaluation_snapshots)"
    ).fetchone()
    latest = conn.execute(
        """
        select paired_diagnostic_days, provisional_model_mae,
               provisional_baseline_mae, scoring_approved
        from chrome_ai.provisional_2027_evaluation_snapshots
        order by evaluated_at_utc desc, snapshot_id desc limit 1
        """,
    ).fetchone()
    if latest is not None and latest[3]:
        raise ValueError("Unexpected approved prospective evaluation")
    if (now.year < 2027 or now.month < 8 and now.year == 2027) and (candidates or diagnostic_snapshots):
        alerts.append("Unexpected pre-season observed outcomes: review immediately")

    return {
        "generated_at_utc": now.isoformat(),
        "research_model_sha256": MODEL_SHA,
        "frozen_model_verified": True,
        "forecast": {
            "original_november_2026_rows": original,
            "total_prediction_rows": total_forecasts,
            "total_issuances": issuances,
            "exact_seven_day_2027_coverage": len(exact_seven_day),
            "expected_august_days": 31,
        },
        "sources": {
            "raw_sha_objects": blobs, "capture_events": captures,
            "providers": providers,
            "freshness_scope": "archive capture time only; not observation freshness or model eligibility",
        },
        "evaluation": {
            "unapproved_candidate_rows": candidates,
            "unapproved_diagnostic_snapshots": diagnostic_snapshots,
            "latest_diagnostic_pairs": None if latest is None else latest[0],
            "latest_provisional_model_mae": None if latest is None else latest[1],
            "latest_provisional_baseline_mae": None if latest is None else latest[2],
            "independent_prospective_skill_approved": False,
        },
        "warnings": alerts,
        "data_classification": "PRIVATE RESEARCH | NO PUBLIC PREDICTIONS OR APPROVED 2027 SKILL",
        "note": (
            "Retained Chinook CPUE is not a probability of catching a fish. "
            "Prospective error metrics, if shown, remain unapproved until WDFW "
            "regulations, sampling, source revisions and publication timing are reviewed."
        ),
    }


def markdown(report: dict) -> str:
    fc, sc, ev = report["forecast"], report["sources"], report["evaluation"]
    lines = [
        "## Chrome-AI · Private ML operations status",
        f"Checked UTC: {report['generated_at_utc']}",
        "",
        "| Check | Observed |",
        "|:--|--:|",
        f"| Frozen Ridge model SHA verified | {'Yes' if report['frozen_model_verified'] else 'No'} |",
        f"| Immutable original November 2026 predictions | {fc['original_november_2026_rows']} / 31 |",
        f"| Total prediction records / issuances | {fc['total_prediction_rows']} / {fc['total_issuances']} |",
        f"| 7-day-ahead August 2027 forecast coverage | {fc['exact_seven_day_2027_coverage']} / 31 |",
        f"| Archived raw source files / retrievals | {sc['raw_sha_objects']} / {sc['capture_events']} |",
        f"| WDFW 2027 unapproved observation candidates | {ev['unapproved_candidate_rows']} |",
        f"| 2027 diagnostic evaluation snapshots | {ev['unapproved_diagnostic_snapshots']} |",
        "",
        "**Original forecasts and training model stay frozen.** "
        "No 2027 skill claim until independent outcome verification.",
        "",
        "### Official source freshness",
        "| Feed | Captures | Latest verified cloud acceptance (UTC) |",
        "|:--|--:|:--|",
    ]
    for row in sc["providers"]:
        lines.append(
            f"| {row['label']} | {row['capture_count']} | "
            f"{row['last_accepted_utc'] or 'Not captured'} |"
        )
    if report["warnings"]:
        lines += ["", "### Requires attention"]
        lines += [f"- {w}" for w in report["warnings"]]
    return "\n".join(lines) + "\n"


def html(report: dict) -> str:
    """Self-contained artifact for the PRIVATE repository Actions report only."""
    fc, sc, ev = report["forecast"], report["sources"], report["evaluation"]
    def val(x):
        return escape(str(x), quote=True)
    def tile(value, label, detail):
        return (
            "<div class='tile'><strong>" + val(value) + "</strong><span>" +
            val(label) + "</span><small>" + val(detail) + "</small></div>"
        )
    cards = "".join([
        tile(f"{fc['original_november_2026_rows']}/31", "Original predictions", "Immutable archive validated"),
        tile(str(sc["capture_events"]), "Official retrievals", f"{sc['raw_sha_objects']} distinct raw SHA-256 files"),
        tile(f"{fc['exact_seven_day_2027_coverage']}/31", "7-day forecast coverage", "August 2027, server-accepted"),
        tile(str(ev["unapproved_candidate_rows"]), "Outcome candidates", "All unapproved"),
    ])
    rows = "".join(
        "<tr><td>" + val(x["label"]) + "</td><td>" +
        val(x["capture_count"]) + "</td><td>" +
        val(x["last_accepted_utc"] or "Not captured") + "</td></tr>"
        for x in sc["providers"]
    )
    notices = "".join("<li>" + val(w) + "</li>" for w in report["warnings"])
    notices = (
        "<h2>Attention</h2><ul>" + notices + "</ul>"
        if notices else "<p class='good'>All expected source families have recorded captures.</p>"
    )
    return """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chrome-AI | Private Model Operations</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#0b1420;color:#e6eff7;
font:16px/1.5 ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:48px 22px 80px}.eyebrow{color:#73d1b7;
letter-spacing:.15em;text-transform:uppercase;font-size:.72rem;font-weight:800}
h1{font-size:clamp(2.2rem,5vw,3.6rem);letter-spacing:-.05em;margin:10px 0 3px}
.subtitle{color:#a7bccd;margin:0 0 33px}.tiles{display:grid;
grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:13px}
.tile{background:#132435;border:1px solid #294458;border-radius:13px;padding:23px}
.tile strong{display:block;font-size:2.15rem;letter-spacing:-.04em;color:#c7ffdc}
.tile span{display:block;font-weight:700}.tile small{display:block;color:#93adbe;margin-top:4px}
section{margin:40px 0;padding:27px;background:#0f1e2d;border:1px solid #294052;border-radius:13px}
h2{font-size:1.25rem;margin:0 0 18px}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:12px;border-bottom:1px solid #253e4e;font-size:.9rem}
th{color:#8faec3}td:nth-child(2){font-variant-numeric:tabular-nums}
.good{color:#85d5ae}.caution{color:#e7c780}footer{color:#88a7b9;font-size:.83rem}
</style></head><body><main><div class="eyebrow">Chrome-AI · Private research infrastructure</div>
<h1>ML operations dashboard</h1><p class="subtitle">Immutable model · automated source ingestion · predeclared 7-day validation</p>
<div class="tiles">""" + cards + """</div><section><h2>Source archive</h2>
<table><thead><tr><th>Provider</th><th>Captures</th><th>Last accepted UTC</th></tr></thead>
<tbody>""" + rows + """</tbody></table></section>
<section><h2>Evaluation integrity</h2>
<p>Frozen Ridge SHA-256 model: <b>verified</b>. Completed provisional outcome snapshots:
<b>""" + val(ev["unapproved_diagnostic_snapshots"]) + """</b>.</p>
<p class="caution">Metrics are provisional research diagnostics, not verified prospective
forecast skill or fishing advice. Missing, closed, and unsampled days must not be converted
into zero-catch outcomes.</p></section><section>""" + notices + """</section>
<footer>Generated UTC """ + val(report["generated_at_utc"]) + """ · Stored only as a private GitHub Actions artifact.
No secrets, raw source bytes, or forecast predictions are published.</footer></main></body></html>"""


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=Path("artifacts/portfolio_health"))
    args = p.parse_args(argv)
    info = os.environ.get(ENV_NAME, "")
    validate_writer_connection(info)
    import psycopg
    with psycopg.connect(info, connect_timeout=15,
                         application_name="chrome_ai_private_health_report") as conn:
        with conn.transaction():
            conn.execute("set transaction read only")
            result = build_report(conn, now=datetime.now(timezone.utc))
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "health.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    (args.output / "index.html").write_text(html(result))
    note = markdown(result)
    (args.output / "summary.md").write_text(note)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as out:
            out.write(note)
    print(json.dumps({
        "status": "read_only_portfolio_health_generated",
        "frozen_model_verified": result["frozen_model_verified"],
        "original_forecasts": result["forecast"]["original_november_2026_rows"],
        "source_capture_events": result["sources"]["capture_events"],
        "seven_day_vintages": result["forecast"]["exact_seven_day_2027_coverage"],
        "approved_prospective_skill": False,
        "warnings": result["warnings"],
    }, sort_keys=True))


if __name__ == "__main__":
    main()
