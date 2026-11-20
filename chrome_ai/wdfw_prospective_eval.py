"""2027 WDFW Buoy 10 observations and seven-day forecast evaluation.

Automated, append-only, **provisional** research processing. Source capture must
exist in the private SHA-checked cloud archive. Never train/retrain a model;
never equate a missing day, closed Chinook retention, or invalid sample to zero.
No statistics produced here are approved prospective performance claims.
The first **server-accepted** model issuance on the calendar date precisely
seven Pacific-local days before the target date is the fixed scoring vintage.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import os

from .cloud_automation import (
    ENV_NAME, MODEL_SHA, YEAR, validate_writer_connection,
)
from .cloud_source_archive import canonical, verify_connection
from .history import published_years
from .shadow_forecast import LOCAL_TZ
from .staging import VERSION as WDFW_PARSER_VERSION, aggregate_wdfw, parse_wdfw

PARSER = "staging/0.6|prospective/1"
EVALUATION_VERSION = "seven-day-retained-chinook-v2"
FIRST_DATE = date(YEAR, 8, 1)
LAST_DATE = date(YEAR, 8, 31)
# WDFW may not publish all August outcomes until after the fishing season.
LAST_PROCESS_DAY = date(2028, 3, 31)
SOURCE = "wdfw_buoy10_index"
HORIZON = 7
STATUSES = {
    "observed_unverified_regulations",
    "retention_note_conflict",
    "illegal_retention_flagged",
    "retention_closed_or_release_only",
    "not_sampled",
    "incomplete_strata",
    "implausible_cpue_review",
}


def _hex(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _finite(value) -> float | None:
    """Convert NaN/inf to missing, never to an artificial zero."""
    try:
        parsed = float(value)
    except (ValueError, TypeError):
        return None
    return parsed if math.isfinite(parsed) else None


def _day(value) -> date:
    return value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value))


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Database timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


def retrieve_wdfw_captures(conn) -> Iterator[dict]:
    """Read each archived capture that could contain a completed target day."""
    earliest = datetime.combine(FIRST_DATE + timedelta(days=1), time.min, LOCAL_TZ)
    rows = conn.execute(
        """
        select c.capture_id, c.sha256, c.accepted_at_utc, c.data_status,
               b.content
        from chrome_ai.source_captures c
        join chrome_ai.source_blobs b on b.sha256=c.sha256
        where c.source_key=%s and c.accepted_at_utc >= %s
        order by c.accepted_at_utc, c.capture_id
        """, (SOURCE, earliest),
    )
    for capture_id, digest, accepted, status, content in rows:
        raw = bytes(content)
        if status != "raw_needs_review" or digest != _hex(raw):
            raise ValueError("Stored official WDFW source hash/status mismatch")
        yield {
            "capture_id": capture_id, "sha256": digest,
            "accepted_at_utc": _utc(accepted), "original_bytes": raw,
        }


def candidates_from_source(raw: bytes, capture_id: str,
                           accepted_at_utc: datetime) -> list[dict]:
    """Stage only *explicitly listed*, completed August 2027 report dates.

    When WDFW has no 2027 section, return an empty list. If it has a 2027
    section but an unfamiliar table, fail instead of silently dropping rows.
    """
    accepted = _utc(accepted_at_utc)
    if YEAR not in published_years(raw):
        return []
    if WDFW_PARSER_VERSION != "staging/0.6":
        raise ValueError("WDFW parser changed: review this pipeline before running")

    strata, rejected = parse_wdfw(raw, year=YEAR)
    if len(rejected):
        raise ValueError("WDFW 2027 source contains rejected rows; review before staging")
    if len(strata) == 0:
        raise ValueError("No usable 2027 WDFW source strata")
    daily = aggregate_wdfw(strata)
    observed_date_limit = accepted.astimezone(LOCAL_TZ).date()
    results = []
    for _, row in daily.iterrows():
        sample_date = date.fromisoformat(str(row["date"]))
        if sample_date.year != YEAR or sample_date.month != 8:
            continue
        # Never stage same-day, incomplete, or future-dated agency samples.
        if sample_date >= observed_date_limit:
            continue
        block = strata.loc[strata.date == sample_date.isoformat()]
        total_strata = len(block)
        sampled_strata = int(block.sample_valid.sum())
        kept = _finite(row["chinook_kept"])
        anglers = _finite(row["chinook_anglers"])
        cpue = _finite(row["chinook_cpue"])
        if bool(block["chinook_retention_note_conflict"].any()):
            status = "retention_note_conflict"
        elif bool(block["chinook_illegal_retention_asterisk"].any()):
            status = "illegal_retention_flagged"
        elif bool(block["chinook_closed"].any()):
            status = "retention_closed_or_release_only"
        elif not sampled_strata:
            status = "not_sampled"
        elif not bool(row["chinook_complete"]) or sampled_strata != total_strata:
            status = "incomplete_strata"
        elif (cpue is None or kept is None or anglers is None
              or anglers <= 0):
            status = "incomplete_strata"
        elif cpue > 2.0 or kept < 0 or cpue < 0 or kept > 100000 or anglers > 100000:
            status = "implausible_cpue_review"
        elif not math.isclose(cpue, kept / anglers, rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError("Daily WDFW fish-per-angler arithmetic mismatch")
        else:
            # No independently reviewed 2027 regulation calendar yet.
            status = "observed_unverified_regulations"

        candidate = {
            "capture_id": capture_id,
            "forecast_date_local": sample_date.isoformat(),
            "parser_version": PARSER,
            "source_strata": total_strata,
            "sampled_strata": sampled_strata,
            "sample_status": status,
            "chinook_kept": kept,
            "sampled_anglers": anglers,
            "observed_retained_cpue": (
                cpue if status == "observed_unverified_regulations" else None
            ),
            "scoring_approved": False,
        }
        candidate["candidate_id"] = _hex(canonical(candidate))
        results.append(candidate)
    if len({r["forecast_date_local"] for r in results}) != len(results):
        raise ValueError("Duplicate staged WDFW observation dates")
    return sorted(results, key=lambda r: r["forecast_date_local"])


def stage_candidates(conn, capture: dict, candidates: list[dict]) -> int:
    """Insert only reviewed-for-format candidates; preserve every raw revision."""
    if not candidates:
        return 0
    # Foreign-key and other consistency checks are enforced by PostgreSQL too.
    with conn.transaction():
        verify_connection(conn)
        for row in candidates:
            conn.execute(
                """
                insert into chrome_ai.wdfw_2027_daily_candidates (
                  candidate_id, capture_id, forecast_date_local,
                  parser_version, source_strata, sampled_strata,
                  sample_status, chinook_kept, sampled_anglers,
                  observed_retained_cpue
                ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                on conflict (candidate_id) do nothing
                """,
                (row["candidate_id"], row["capture_id"], row["forecast_date_local"],
                 row["parser_version"], row["source_strata"], row["sampled_strata"],
                 row["sample_status"], row["chinook_kept"],
                 row["sampled_anglers"], row["observed_retained_cpue"]),
            )
            stored = conn.execute(
                """
                select capture_id, forecast_date_local, parser_version,
                       source_strata, sampled_strata, sample_status,
                       chinook_kept, sampled_anglers, observed_retained_cpue,
                       scoring_approved
                from chrome_ai.wdfw_2027_daily_candidates where candidate_id=%s
                """, (row["candidate_id"],),
            ).fetchone()
            if stored is None or (
                stored[0] != row["capture_id"]
                or _day(stored[1]).isoformat() != row["forecast_date_local"]
                or stored[2:] != (
                    row["parser_version"], row["source_strata"],
                    row["sampled_strata"], row["sample_status"],
                    row["chinook_kept"], row["sampled_anglers"],
                    row["observed_retained_cpue"], False
                )
            ):
                raise ValueError("Archived WDFW candidate did not verify")
    return len(candidates)


def choose_seven_day_forecasts(rows: list[tuple]) -> dict[date, dict]:
    """Never use the old Nov-2026 archive or a later/backfilled vintage."""
    choices: dict[date, dict] = {}
    for (target, model, baseline, run_id, server_accepted,
         model_sha, shadow_only, no_outcomes) in rows:
        day = _day(target)
        if not FIRST_DATE <= day <= LAST_DATE:
            continue
        accepted = _utc(server_accepted)
        if (model_sha != MODEL_SHA or not shadow_only or not no_outcomes
                or accepted.astimezone(LOCAL_TZ).date() != day - timedelta(days=HORIZON)):
            continue
        model_value = _finite(model)
        baseline_value = _finite(baseline)
        if model_value is None or baseline_value is None:
            raise ValueError("Non-finite forecast reached the frozen ledger")
        candidate = {
            "forecast_date": day.isoformat(),
            "model": model_value, "baseline": baseline_value,
            "run_id": run_id, "accepted_at_utc": accepted.isoformat(),
        }
        previous = choices.get(day)
        if previous is None or (candidate["accepted_at_utc"], run_id) < (
            previous["accepted_at_utc"], previous["run_id"]
        ):
            choices[day] = candidate
    return choices


def evaluate(forecast_rows: list[tuple], observation_rows: list[tuple]) -> dict:
    """Version-aware exploratory evaluation; no promotion to verified metrics."""
    forecast = choose_seven_day_forecasts(forecast_rows)
    revisions = defaultdict(list)
    for (candidate_id, capture_id, target, status, kept, anglers, observed, accepted) in observation_rows:
        day = _day(target)
        if not FIRST_DATE <= day <= LAST_DATE:
            raise ValueError("Staged WDFW row outside the declared scoring season")
        dt = _utc(accepted)
        if dt.astimezone(LOCAL_TZ).date() <= day:
            raise ValueError("WDFW capture claims outcome before its sample day ended")
        if status not in STATUSES:
            raise ValueError("Unknown WDFW observation status")
        value = _finite(observed)
        if (status == "observed_unverified_regulations" and value is None
                or status != "observed_unverified_regulations" and value is not None):
            raise ValueError("Invalid observation missingness or status")
        kept, anglers = _finite(kept), _finite(anglers)
        if value is not None and (
            kept is None or kept < 0 or anglers is None or anglers <= 0
            or not math.isclose(value, kept / anglers, rel_tol=1e-12, abs_tol=1e-12)
        ):
            raise ValueError("Invalid observation counts or retained rate")
        revisions[day].append({
            "candidate_id": candidate_id, "capture_id": capture_id,
            "status": status, "observed": value,
            "chinook_kept": kept, "sampled_anglers": anglers,
            "accepted_at_utc": dt.isoformat(),
        })

    day_evidence = []
    model_errors, baseline_errors = [], []
    paired_days, observed_days, changed_days = 0, 0, 0
    for offset in range(31):
        day = FIRST_DATE + timedelta(days=offset)
        source_rows = sorted(revisions.get(day, []),
                             key=lambda r: (r["accepted_at_utc"], r["candidate_id"]))
        source_versions = {
            (r["status"], r["chinook_kept"], r["sampled_anglers"], r["observed"])
            for r in source_rows
        }
        revised = len(source_versions) > 1
        if revised:
            changed_days += 1
        obs = source_rows[-1] if source_rows else None
        if obs and obs["status"] == "observed_unverified_regulations":
            observed_days += 1
        pred = forecast.get(day)
        pair = bool(pred and obs
                    and obs["status"] == "observed_unverified_regulations"
                    and not revised)
        evidence = {
            "forecast_date": day.isoformat(),
            "forecast_run_id": pred["run_id"] if pred else None,
            "forecast_server_accepted_at_utc": pred["accepted_at_utc"] if pred else None,
            "source_capture_id": obs["capture_id"] if obs else None,
            "candidate_id": obs["candidate_id"] if obs else None,
            "source_versions_seen": len(source_rows),
            "source_observations": source_rows,
            "source_revision_conflict": revised,
            "observation_status": obs["status"] if obs else "not_yet_published",
            "diagnostic_pair_only": pair,
        }
        if pair:
            model_error = abs(pred["model"] - obs["observed"])
            baseline_error = abs(pred["baseline"] - obs["observed"])
            model_errors.append(model_error)
            baseline_errors.append(baseline_error)
            paired_days += 1
            evidence.update({
                "reported_retained_cpue": obs["observed"],
                "frozen_model_prediction": pred["model"],
                "seasonal_baseline_prediction": pred["baseline"],
            })
        day_evidence.append(evidence)

    evaluation = {
        "evaluation_version": EVALUATION_VERSION,
        "model_sha256": MODEL_SHA,
        "scoring_status": "unapproved_provisional_only",
        "scoring_approved": False,
        "coverage_days": 31,
        "eligible_forecast_days": len(forecast),
        "observed_candidate_days": observed_days,
        "paired_diagnostic_days": paired_days,
        "revision_conflict_days": changed_days,
        "provisional_model_mae": sum(model_errors) / paired_days if paired_days else None,
        "provisional_baseline_mae": sum(baseline_errors) / paired_days if paired_days else None,
        "evidence": {
            "predeclared_horizon_local_calendar_days": HORIZON,
            "prospective_reporting_approved": False,
            "source_quality_and_regulations_review_required": True,
            "days": day_evidence,
        },
    }
    evaluation["snapshot_id"] = _hex(canonical(evaluation))
    return evaluation


def read_inputs(conn) -> tuple[list[tuple], list[tuple]]:
    forecasts = conn.execute(
        """
        select p.forecast_date_local, p.predicted_retained_chinook_cpue,
          p.fixed_seasonal_baseline_cpue, i.run_id, i.accepted_at_utc,
          i.model_sha256, i.shadow_only, i.no_actual_outcomes_used
        from chrome_ai.forecast_predictions p
        join chrome_ai.forecast_issuances i on i.run_id=p.run_id
        where p.forecast_date_local between %s and %s and i.model_sha256=%s
        """, (FIRST_DATE, LAST_DATE, MODEL_SHA),
    ).fetchall()
    observations = conn.execute(
        """
        select d.candidate_id, d.capture_id, d.forecast_date_local,
               d.sample_status, d.chinook_kept, d.sampled_anglers,
               d.observed_retained_cpue, c.accepted_at_utc
        from chrome_ai.wdfw_2027_daily_candidates d
        join chrome_ai.source_captures c on c.capture_id=d.capture_id
        where c.source_key=%s and d.parser_version=%s
          and d.forecast_date_local between %s and %s
        """, (SOURCE, PARSER, FIRST_DATE, LAST_DATE),
    ).fetchall()
    return forecasts, observations


def archive_evaluation(conn, summary: dict) -> str:
    from psycopg.types.json import Jsonb
    with conn.transaction():
        verify_connection(conn)
        conn.execute(
            """
            insert into chrome_ai.provisional_2027_evaluation_snapshots (
              snapshot_id, evaluation_version, model_sha256, scoring_status,
              scoring_approved, coverage_days, eligible_forecast_days,
              observed_candidate_days, paired_diagnostic_days,
              revision_conflict_days, provisional_model_mae,
              provisional_baseline_mae, evidence
            ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            on conflict (snapshot_id) do nothing
            """,
            (
                summary["snapshot_id"], summary["evaluation_version"],
                summary["model_sha256"], summary["scoring_status"],
                False, summary["coverage_days"], summary["eligible_forecast_days"],
                summary["observed_candidate_days"], summary["paired_diagnostic_days"],
                summary["revision_conflict_days"], summary["provisional_model_mae"],
                summary["provisional_baseline_mae"], Jsonb(summary["evidence"]),
            ),
        )
        stored = conn.execute(
            """
            select coverage_days, eligible_forecast_days, observed_candidate_days,
                paired_diagnostic_days, revision_conflict_days, evidence,
                scoring_approved
            from chrome_ai.provisional_2027_evaluation_snapshots
            where snapshot_id=%s
            """, (summary["snapshot_id"],),
        ).fetchone()
        if stored is None or stored != (
            summary["coverage_days"], summary["eligible_forecast_days"],
            summary["observed_candidate_days"], summary["paired_diagnostic_days"],
            summary["revision_conflict_days"], summary["evidence"], False
        ):
            raise ValueError("Prospective diagnostic snapshot failed cloud verification")
    return summary["snapshot_id"]


def verify_snapshot_versions(conn) -> None:
    """Recognize the reviewed snapshot version constraint without attempting a write."""
    checks = conn.execute(
        """
        select c.convalidated, pg_catalog.pg_get_constraintdef(c.oid)
        from pg_catalog.pg_constraint c
        join pg_catalog.pg_attribute a
          on a.attrelid = c.conrelid and a.attnum = any(c.conkey)
        where c.contype = 'c'
          and c.conrelid = 'chrome_ai.provisional_2027_evaluation_snapshots'::regclass
          and a.attname = 'evaluation_version'
        """
    ).fetchall()
    # Match PostgreSQL's rendering of the reviewed IN list. A second check on
    # this column could still disallow v2, even if the first one permits it.
    expected = (
        "CHECK ((evaluation_version = ANY (ARRAY['seven-day-retained-chinook-v1'::text, "
        f"'{EVALUATION_VERSION}'::text])))"
    )
    if checks != [(True, expected)]:
        raise ValueError("Snapshot table needs the reviewed v1/v2 evaluation version constraint")


def run(*, preflight: bool = False, now: datetime | None = None) -> dict:
    clock = _utc(now or datetime.now(timezone.utc))
    local_day = clock.astimezone(LOCAL_TZ).date()
    if not preflight and not FIRST_DATE <= local_day <= LAST_PROCESS_DAY:
        return {"status": "outside_2027_outcome_window_no_write"}
    conninfo = os.environ.get(ENV_NAME, "")
    validate_writer_connection(conninfo)
    import psycopg
    with psycopg.connect(conninfo, connect_timeout=15,
                         application_name="chrome_ai_wdfw_prospective_eval") as conn:
        verify_connection(conn)
        verify_snapshot_versions(conn)
        if preflight:
            conn.execute("select count(*) from chrome_ai.wdfw_2027_daily_candidates").fetchone()
            conn.execute("select count(*) from chrome_ai.provisional_2027_evaluation_snapshots").fetchone()
            forecasts, observations = read_inputs(conn)
            summary = evaluate(forecasts, observations)
            if summary["paired_diagnostic_days"] != 0 and local_day < FIRST_DATE:
                raise ValueError("Preseason source has unexpected observed outcomes")
            return {
                "status": "preflight_no_writes",
                "predeclared_horizon_days": HORIZON,
                "eligible_seven_day_forecast_vintages": summary["eligible_forecast_days"],
                "approved_scoring_rows": 0,
            }

        staged_rows = 0
        for capture in retrieve_wdfw_captures(conn):
            if capture["accepted_at_utc"] > clock + timedelta(minutes=1):
                raise ValueError("Cloud WDFW capture timestamp is in the future")
            staged = candidates_from_source(
                capture["original_bytes"], capture["capture_id"],
                capture["accepted_at_utc"],
            )
            staged_rows += stage_candidates(conn, capture, staged)
        if not staged_rows:
            return {"status": "no_published_2027_observations_yet",
                    "approved_scoring_rows": 0}
        forecasts, observations = read_inputs(conn)
        summary = evaluate(forecasts, observations)
        archive_evaluation(conn, summary)
        return {
            "status": "provisional_only",
            "staged_candidate_rows_checked": staged_rows,
            "eligible_seven_day_forecast_vintages": summary["eligible_forecast_days"],
            "paired_unapproved_diagnostic_days": summary["paired_diagnostic_days"],
            "observation_revision_conflicts": summary["revision_conflict_days"],
            "snapshot_id": summary["snapshot_id"],
            "approved_scoring_rows": 0,
            "frozen_forecasts_modified": 0,
        }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="Read-only role, schema and vintage audit")
    mode.add_argument("--process", action="store_true", help="2027+ only, stage and provisionally evaluate")
    args = parser.parse_args(argv)
    print(json.dumps(run(preflight=args.preflight), sort_keys=True))


if __name__ == "__main__":
    main()
