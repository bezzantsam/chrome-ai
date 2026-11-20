"""Offline prospective-evaluation integrity regression tests."""
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from chrome_ai import wdfw_prospective_eval as p


WDFW_2027 = b"""
<html><body><h2>2027</h2><table>
<tr><th>Date</th><th>Boats</th><th>Anglers</th>
<th>Chinook Kept</th><th>Coho Kept</th><th>Comments</th></tr>
<tr><td>Aug 1</td><td>12</td><td>20</td><td>4</td><td>3</td><td></td></tr>
<tr><td>Aug 1</td><td>6</td><td>10</td><td>1</td><td>2</td><td></td></tr>
<tr><td>Aug 2</td><td>0</td><td>No Sample</td><td>No Sample</td>
<td>No Sample</td><td></td></tr>
<tr><td>Aug 3</td><td>8</td><td>12</td><td>Retention closed</td>
<td>3</td><td>Chinook retention closed</td></tr>
<tr><td>Aug 4</td><td>10</td><td>12</td><td>3</td>
<td>2</td><td></td></tr>
</table></body></html>
"""


def accepted(day: int, year=2027):
    return datetime(year, 8, day, 14, tzinfo=timezone.utc)


def _candidate(day: date, cpue, status="observed_unverified_regulations",
               capture_id="wdfw1", suffix="a", *, counts=None):
    kept, anglers = counts if counts is not None else (
        (None, None) if cpue is None else (cpue * 100, 100)
    )
    return (
        f"obs-{suffix}", capture_id, day, status, kept, anglers, cpue,
        datetime(2027, 9, 2, tzinfo=timezone.utc),
    )


def _forecast(day: date, cpue=0.2, baseline=0.1, *,
              days_ahead=7, run="run1", sha=None, accepted_hour=14):
    issue_day = day - timedelta(days=days_ahead)
    server_timestamp = datetime(
        issue_day.year, issue_day.month, issue_day.day,
        accepted_hour, tzinfo=timezone.utc,
    )
    return (
        day, cpue, baseline, run, server_timestamp,
        p.MODEL_SHA if sha is None else sha, True, True,
    )


def test_preseason_existing_2026_source_not_misidentified_as_2027_outcomes():
    assert p.candidates_from_source(
        WDFW_2027.replace(b"2027", b"2026"), "snapshot1",
        datetime(2026, 11, 13, tzinfo=timezone.utc),
    ) == []


def test_correct_statuses_multistrata_no_sample_closed_and_same_day():
    results = p.candidates_from_source(WDFW_2027, "capture1", accepted(4))
    assert [r["forecast_date_local"] for r in results] == [
        "2027-08-01", "2027-08-02", "2027-08-03",
    ]
    observed, absent, closed = results
    assert observed["sample_status"] == "observed_unverified_regulations"
    assert observed["sampled_anglers"] == 30
    assert observed["chinook_kept"] == 5
    assert observed["observed_retained_cpue"] == pytest.approx(5 / 30)
    assert observed["scoring_approved"] is False
    assert absent["sample_status"] == "not_sampled"
    assert absent["observed_retained_cpue"] is None
    assert closed["sample_status"] == "retention_closed_or_release_only"
    assert closed["observed_retained_cpue"] is None


def test_same_day_and_future_observations_never_staged():
    assert p.candidates_from_source(WDFW_2027, "capture1", accepted(1)) == []
    assert len(p.candidates_from_source(WDFW_2027, "capture1", accepted(2))) == 1


def test_source_schema_drift_causes_explicit_failure():
    with pytest.raises(ValueError, match="rejected|Unrecognized|Unknown"):
        p.candidates_from_source(
            WDFW_2027.replace(b"<td>Aug 2</td>", b"<td>not-a-day</td>"),
            "capture1", accepted(5),
        )


def test_no_2027_source_no_fabricated_zero_or_fake_history():
    assert p.candidates_from_source(
        b"<html><body><h2>2026</h2><table></table></body></html>",
        "capture1", accepted(4),
    ) == []


def test_provisional_scoring_selects_exact_seven_local_calendar_days():
    d = date(2027, 8, 1)
    good = _forecast(d, run="first")
    later_same_day = _forecast(d, run="later", accepted_hour=18)
    early_november_original = (
        d, 0.1, 0.1, "original_2026", datetime(2026, 11, 11, tzinfo=timezone.utc),
        p.MODEL_SHA, True, True,
    )
    six_days = _forecast(d, days_ahead=6, run="too_late")
    eight_days = _forecast(d, days_ahead=8, run="too_early")
    selected = p.choose_seven_day_forecasts([
        early_november_original, later_same_day, good, six_days, eight_days
    ])
    assert selected[d]["run_id"] == "first"


def test_server_acceptance_not_claimed_issuance_and_pacific_date_boundary():
    d = date(2027, 8, 1)
    # 2027-07-26 at 01:00 UTC is *July 25 PDT*, valid seven days ahead.
    valid = (
        d, 0.2, 0.1, "on_date",
        datetime(2027, 7, 26, 1, tzinfo=timezone.utc),
        p.MODEL_SHA, True, True,
    )
    # 2027-07-26 at 14:00 UTC is July 26 PDT, six days ahead.
    invalid = (
        d, 0.2, 0.1, "off_date",
        datetime(2027, 7, 26, 14, tzinfo=timezone.utc),
        p.MODEL_SHA, True, True,
    )
    assert p.choose_seven_day_forecasts([valid, invalid])[d]["run_id"] == "on_date"


def test_reject_wrong_model_and_outcome_contaminated_vintage():
    d = date(2027, 8, 2)
    incorrect = _forecast(d, sha="f"*64)
    used_outcomes = (*_forecast(d)[:7], False)
    assert p.choose_seven_day_forecasts([incorrect, used_outcomes]) == {}


def test_missing_actual_is_not_zero_or_model_success():
    d = date(2027, 8, 1)
    value = p.evaluate([_forecast(d)], [])
    assert value["paired_diagnostic_days"] == 0
    assert value["provisional_model_mae"] is None
    assert value["provisional_baseline_mae"] is None
    assert value["scoring_approved"] is False
    assert value["evidence"]["days"][0]["observation_status"] == "not_yet_published"
    assert value["evidence"]["days"][0]["diagnostic_pair_only"] is False


def test_closed_or_unsampled_not_scored_even_with_seven_day_prediction():
    d = date(2027, 8, 1)
    for status in ("not_sampled", "retention_closed_or_release_only",
                   "illegal_retention_flagged", "retention_note_conflict",
                   "implausible_cpue_review", "incomplete_strata"):
        obs = _candidate(d, None, status=status)
        result = p.evaluate([_forecast(d)], [obs])
        assert result["paired_diagnostic_days"] == 0
        assert result["provisional_model_mae"] is None


def test_revisions_in_observed_value_are_quarantined_from_diagnostics():
    d = date(2027, 8, 1)
    a = _candidate(d, 0.2)
    b = _candidate(d, 0.3, capture_id="wdfw2", suffix="b")
    result = p.evaluate([_forecast(d)], [a, b])
    assert result["revision_conflict_days"] == 1
    assert result["paired_diagnostic_days"] == 0
    assert result["evidence"]["days"][0]["source_revision_conflict"] is True


def test_equal_rate_revision_preserves_both_counts_and_holds_pair():
    day = date(2027, 8, 1)
    a = _candidate(day, 0.25, counts=(1, 4))
    b = _candidate(day, 0.25, capture_id="wdfw2", suffix="b", counts=(2, 8))
    result = p.evaluate([_forecast(day)], [a, b])
    evidence = result["evidence"]["days"][0]
    assert result["revision_conflict_days"] == 1
    assert result["paired_diagnostic_days"] == 0
    assert result["provisional_model_mae"] is None
    assert result["provisional_baseline_mae"] is None
    assert "reported_retained_cpue" not in evidence
    assert [(row["capture_id"], row["chinook_kept"], row["sampled_anglers"])
            for row in evidence["source_observations"]] == [("wdfw1", 1, 4), ("wdfw2", 2, 8)]


def test_sampled_zero_is_a_pair_until_it_conflicts_with_an_unsampled_revision():
    day = date(2027, 8, 1)
    sampled = _candidate(day, 0, counts=(0, 4))
    absent = _candidate(day, None, status="not_sampled", capture_id="wdfw2", suffix="b")
    first = p.evaluate([_forecast(day)], [sampled])
    assert first["paired_diagnostic_days"] == 1
    assert first["evidence"]["days"][0]["reported_retained_cpue"] == 0
    revised = p.evaluate([_forecast(day)], [sampled, absent])
    assert revised["revision_conflict_days"] == 1
    assert revised["paired_diagnostic_days"] == 0
    assert [row["observed"] for row in revised["evidence"]["days"][0]["source_observations"]] == [0, None]


def test_identical_retrievals_do_not_create_revision_disagreement():
    d = date(2027, 8, 1)
    a = _candidate(d, 0.2)
    b = _candidate(d, 0.2, capture_id="wdfw2", suffix="b")
    result = p.evaluate([_forecast(d, cpue=0.15, baseline=0.1)], [a, b])
    assert result["paired_diagnostic_days"] == 1
    assert result["revision_conflict_days"] == 0
    assert result["provisional_model_mae"] == pytest.approx(0.05)
    assert result["provisional_baseline_mae"] == pytest.approx(0.1)
    assert result["scoring_approved"] is False


def test_evaluation_is_deterministic_and_never_reports_verified_skill():
    d = date(2027, 8, 1)
    rows = [_forecast(d)]
    obs = [_candidate(d, 0.15)]
    first = p.evaluate(rows, obs)
    second = p.evaluate(rows, obs)
    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["evidence"]["prospective_reporting_approved"] is False
    assert first["evaluation_version"] == "seven-day-retained-chinook-v2"


def test_invalid_status_missingness_or_pre_day_source_is_rejected():
    day = date(2027, 8, 1)
    with pytest.raises(ValueError, match="Invalid observation"):
        p.evaluate([_forecast(day)], [_candidate(day, None)])
    with pytest.raises(ValueError, match="Invalid observation counts"):
        p.evaluate([_forecast(day)], [_candidate(day, 0.25, counts=(1, 8))])
    too_early = (
        "o", "capture", day, "observed_unverified_regulations", 3, 10, 0.3,
        datetime(2027, 8, 1, 14, tzinfo=timezone.utc),
    )
    with pytest.raises(ValueError, match="before its sample day ended"):
        p.evaluate([_forecast(day)], [too_early])


def test_offseason_job_exits_without_requesting_credentials(monkeypatch):
    monkeypatch.delenv(p.ENV_NAME, raising=False)
    assert p.run(now=datetime(2026, 11, 12, tzinfo=timezone.utc)) == {
        "status": "outside_2027_outcome_window_no_write"
    }


V1_CHECK = "CHECK ((evaluation_version = 'seven-day-retained-chinook-v1'::text))"
V1_V2_CHECK = (
    "CHECK ((evaluation_version = ANY (ARRAY['seven-day-retained-chinook-v1'::text, "
    "'seven-day-retained-chinook-v2'::text])))"
)


@pytest.mark.parametrize("preflight", [True, False], ids=["preflight", "process"])
@pytest.mark.parametrize("checks", [
    [], [(True, V1_CHECK)], [(False, V1_V2_CHECK)], [(True, V1_V2_CHECK), (True, V1_CHECK)],
], ids=["missing", "v1-only", "unvalidated", "additional-v1-restriction"])
def test_incompatible_snapshot_table_stops_before_reading_inputs_or_staging(monkeypatch, preflight, checks):
    psycopg = pytest.importorskip("psycopg")
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = checks
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: nullcontext(conn))
    monkeypatch.setattr(p, "validate_writer_connection", lambda _: None)
    monkeypatch.setattr(p, "verify_connection", lambda _: None)
    with pytest.raises(ValueError, match="v1/v2 evaluation version constraint"):
        p.run(preflight=preflight, now=datetime(2027, 8, 3, tzinfo=timezone.utc))
    conn.execute.assert_called_once()
    assert "pg_catalog.pg_constraint" in conn.execute.call_args.args[0]


def test_validated_snapshot_version_constraint_passes():
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [(True, V1_V2_CHECK)]
    p.verify_snapshot_versions(conn)


@pytest.mark.parametrize(
    "second_kept,second_anglers,conflict",
    [(2, 8, True), (1, 4, False)],
    ids=["equal-rate-revision", "unchanged"],
)
def test_missed_run_replays_both_archived_captures(
    monkeypatch, second_kept, second_anglers, conflict
):
    psycopg = pytest.importorskip("psycopg")
    from psycopg.types.json import Jsonb

    # Execute the runner's SQL, including archive selection and idempotent
    # inserts, without a Postgres server. Adapt only the driver's value types.
    class OfflineConnection(sqlite3.Connection):
        def execute(self, sql, params=()):
            return super().execute(sql.replace("%s", "?"), tuple(
                value.astimezone(timezone.utc).isoformat() if isinstance(value, datetime)
                else value.isoformat() if isinstance(value, date)
                else json.dumps(value.obj) if isinstance(value, Jsonb)
                else value
                for value in params
            ))

        def transaction(self):
            return nullcontext()

    decode = {"accepted_at_utc": datetime.fromisoformat, "evidence": json.loads}
    with closing(sqlite3.connect(":memory:", factory=OfflineConnection)) as db:
        db.row_factory = lambda cursor, row: tuple(
            decode[column[0]](value) if column[0] in decode else value
            for column, value in zip(cursor.description, row)
        )
        db.executescript("""
            attach database ':memory:' as chrome_ai;
            create table chrome_ai.source_blobs (sha256 primary key, content);
            create table chrome_ai.source_captures (
                capture_id primary key, sha256, accepted_at_utc, data_status, source_key
            );
            create table chrome_ai.wdfw_2027_daily_candidates (
                candidate_id primary key, capture_id, forecast_date_local, parser_version,
                source_strata, sampled_strata, sample_status, chinook_kept, sampled_anglers,
                observed_retained_cpue, scoring_approved default false
            );
            create table chrome_ai.forecast_issuances (
                run_id primary key, accepted_at_utc, model_sha256, shadow_only,
                no_actual_outcomes_used
            );
            create table chrome_ai.forecast_predictions (
                forecast_date_local, predicted_retained_chinook_cpue,
                fixed_seasonal_baseline_cpue, run_id
            );
            create table chrome_ai.provisional_2027_evaluation_snapshots (
                snapshot_id primary key, evaluation_version, model_sha256, scoring_status,
                scoring_approved, coverage_days, eligible_forecast_days,
                observed_candidate_days, paired_diagnostic_days, revision_conflict_days,
                provisional_model_mae, provisional_baseline_mae, evidence
            );
        """)
        monkeypatch.setenv(p.ENV_NAME, "offline-fixture")
        monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: db)
        monkeypatch.setattr(p, "validate_writer_connection", lambda _: None)
        monkeypatch.setattr(p, "verify_connection", lambda _: None)
        # This fixture exercises replay on SQLite, which has no PostgreSQL catalog.
        monkeypatch.setattr(p, "verify_snapshot_versions", lambda _: None)

        forecast = _forecast(date(2027, 8, 1))
        db.execute("insert into chrome_ai.forecast_predictions values (%s,%s,%s,%s)",
                   forecast[:4])
        db.execute("insert into chrome_ai.forecast_issuances values (%s,%s,%s,%s,%s)",
                   forecast[3:])
        for capture_id, day, kept, anglers in (
            ("first", 2, 1, 4), ("second", 3, second_kept, second_anglers)
        ):
            raw = f"""
                <h2>2027</h2><table>
                <tr><th>Date</th><th>Boats</th><th>Anglers</th><th>Chinook Kept</th>
                    <th>Coho Kept</th><th>Comments</th></tr>
                <tr><td>Aug 1</td><td>1</td><td>{anglers}</td><td>{kept}</td>
                    <td>0</td><td></td></tr>
                </table>
            """.encode()
            digest = sha256(raw).hexdigest()
            db.execute("insert into chrome_ai.source_blobs values (%s,%s) on conflict do nothing",
                       (digest, raw))
            db.execute("insert into chrome_ai.source_captures values (%s,%s,%s,%s,%s)",
                       (capture_id, digest, accepted(day), "raw_needs_review", p.SOURCE))
        db.commit()

        first = p.run(now=accepted(4))
        staged_sql = """
            select capture_id, chinook_kept, sampled_anglers
            from chrome_ai.wdfw_2027_daily_candidates order by capture_id
        """
        wanted = [("first", 1, 4), ("second", second_kept, second_anglers)]
        assert db.execute(staged_sql).fetchall() == wanted
        snapshot_sql = """
            select snapshot_id, evidence from chrome_ai.provisional_2027_evaluation_snapshots
        """
        snapshot = db.execute(snapshot_sql).fetchone()
        evidence = snapshot[1]["days"][0]
        assert [(r["capture_id"], r["chinook_kept"], r["sampled_anglers"])
                for r in evidence["source_observations"]] == wanted
        assert evidence["source_revision_conflict"] is conflict
        assert evidence["diagnostic_pair_only"] is not conflict
        assert p.run(now=accepted(5))["snapshot_id"] == first["snapshot_id"] == snapshot[0]
        assert db.execute(staged_sql).fetchall() == wanted
        assert db.execute(snapshot_sql).fetchall() == [snapshot]
