"""Retraction vs outage: when does a vanished WDFW day become a scoring conflict? (synthetic future data only)

Criteria under test (docs/SHADOW_FORECAST_INTEGRITY.md): a day is retracted only after N=3 consecutive VALID captures
that no longer list it, spanning >= 24h. Outages, error/maintenance pages, truncated, malformed or structurally changed
pages and implausible coverage are invalid captures and never count. A reappearing day clears the conflict; history stays.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import random

import pytest

from chrome_ai import wdfw_capture_history as history
from chrome_ai import wdfw_prospective_eval as prospective
from shadow_ledger_world import World, wdfw_page

UTC = timezone.utc
FULL = {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 4), 5: (10, 2)}


def at(day: int, hour: int = 14) -> datetime:
    return datetime(2027, 8, day, hour, tzinfo=UTC)


def without(rows: dict, *days: int) -> dict:
    return {d: v for d, v in rows.items() if d not in days}


def day_of(summary: dict, n: int) -> dict:
    return next(d for d in summary["evidence"]["days"] if d["forecast_date"] == f"2027-08-{n:02d}")


def finding_codes(world) -> list[str]:
    return [f["code"] for f in world.audit()["review_findings"]]


@pytest.fixture()
def w(tmp_path):
    world = World(tmp_path)
    world.capture(at(6), FULL)  # all five days published
    return world


def test_the_documented_parameters_are_pinned():
    assert history.RETRACTION_CONFIRMATIONS == 3 and history.RETRACTION_MIN_SPAN == timedelta(hours=24)
    assert history.MIN_REFERENCE_DAYS == 4 and history.MIN_COVERAGE_FRACTION == 0.5


# ---------------------------------------------------------------- genuine retraction ----

def test_three_consecutive_valid_absences_over_a_day_retract_and_exclude_the_day(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    summary = w.evaluate()
    day2 = day_of(summary, 2)
    assert day2["retraction_state"] == "retracted_pending_review" and day2["retraction_conflict"] is True
    assert not day2["diagnostic_pair_only"] and "reported_retained_cpue" not in day2
    assert [e["event"] for e in day2["source_history"]] == ["published", "retracted"]
    assert len(day2["source_history"][1]["confirming_capture_ids"]) == 3
    assert summary["revision_conflict_days"] == 1 and summary["evidence"]["retracted_days"] == 1
    assert summary["paired_diagnostic_days"] == 4 and summary["observed_candidate_days"] == 4
    assert "retraction_confirmed" in finding_codes(w)
    assert w.audit()["status"] == "pass"


def test_the_original_capture_and_candidate_are_preserved_after_a_retraction(w):
    before = [dict(c) for c in w.snapshot.candidates]
    blobs = dict(w.snapshot.blobs)
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    assert all(c in w.snapshot.candidates for c in before)       # nothing deleted or rewritten
    assert all(w.snapshot.blobs[k] == v for k, v in blobs.items())
    assert any(c["forecast_date_local"] == date(2027, 8, 2) and c["observed_retained_cpue"] == 0.3 for c in w.snapshot.candidates)


def test_two_absences_are_only_pending_and_the_day_is_still_scored(w):
    for n in (7, 8):
        w.capture(at(n), without(FULL, 2))
    day2 = day_of(w.evaluate(), 2)
    assert day2["retraction_state"] == "absence_pending" and day2["absent_valid_captures"] == 2
    assert day2["diagnostic_pair_only"] and not day2["retraction_conflict"]
    assert "absence_pending" in finding_codes(w)


def test_a_burst_of_recaptures_inside_24_hours_cannot_confirm_a_retraction(w):
    for hour in (15, 17, 19, 21):
        w.capture(at(7, hour), without(FULL, 2))
    day2 = day_of(w.evaluate(), 2)
    assert day2["absent_valid_captures"] == 4 and day2["retraction_state"] == "absence_pending"
    w.capture(at(8, 21), without(FULL, 2))                       # >24h after the first absence: now confirmed
    assert day_of(w.evaluate(), 2)["retraction_state"] == "retracted_pending_review"


def test_a_retraction_leaves_the_other_days_scored_and_unflagged(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    others = [day_of(w.evaluate(), n) for n in (1, 3, 4, 5)]
    assert all(d["diagnostic_pair_only"] and d["retraction_state"] == "published" for d in others)


def test_a_sole_published_day_is_not_retracted_by_empty_pages_and_never_becomes_zero(tmp_path):
    only = World(tmp_path)
    only.capture(at(3), {1: (10, 2)})
    for n in (4, 5, 6):
        only.capture_raw(at(n), BAD_PAGES["empty table"], stage=False)   # V5: a table with no days is an outage-like page
    summary = only.evaluate()
    day1 = day_of(summary, 1)
    assert day1["retraction_state"] == "published" and day1["diagnostic_pair_only"]
    assert summary["evidence"]["retracted_days"] == 0 and len(summary["evidence"]["capture_history"]["invalid_captures"]) == 3


def test_a_mass_disappearance_is_flagged_for_review_and_never_treated_as_retraction_or_zero(tmp_path):
    only = World(tmp_path)
    rows = {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 1), 5: (10, 1), 6: (10, 1)}
    only.capture(at(8), rows)
    for n in (9, 10, 11):
        only.capture(at(n), {k: v for k, v in rows.items() if k >= 5})     # days 1-4 vanish: 2 of 6 remain (< 50%)
    summary = only.evaluate()
    assert summary["evidence"]["retracted_days"] == 0
    assert summary["evidence"]["capture_history"]["source_structure_changed_needs_review"] is True
    assert summary["paired_diagnostic_days"] == 6        # nothing silently dropped or zeroed: a human reviews the page change
    assert "source_structure_changed_needs_review" in finding_codes(only)


# ---------------------------------------------------------------- outages and bad pages are NOT retractions ----

BAD_PAGES = {
    "maintenance page": b"<html><body><h1>Buoy 10 report unavailable: maintenance</h1></body></html>",
    "error page": b"<html><head><title>503</title></head><body>Service Unavailable Buoy</body></html>",
    "empty table": b"<html><body><h2>2027</h2><table><tr><th>Date</th></tr></table></body></html>",
}


@pytest.mark.parametrize("name", sorted(BAD_PAGES))
def test_outage_style_pages_never_retract_anything(w, name):
    for n in (7, 8, 9, 10):
        w.capture_raw(at(n), BAD_PAGES[name], stage=False)
    summary = w.evaluate()
    assert all(day_of(summary, d)["retraction_state"] == "published" for d in FULL)
    assert summary["paired_diagnostic_days"] == 5 and summary["evidence"]["retracted_days"] == 0
    assert len(summary["evidence"]["capture_history"]["invalid_captures"]) == 4
    assert summary["evidence"]["capture_history"]["source_structure_changed_needs_review"] is True
    assert "invalid_capture" in finding_codes(w) and "source_structure_changed_needs_review" in finding_codes(w)


def test_truncated_pages_are_invalid_not_retractions(w):
    good = wdfw_page(without(FULL, 2, 3))
    cut_end = good[:-20]                               # connection dropped before </html>
    cut_mid = good[: good.index(b"<tr><td>Aug 4")]      # dropped inside the table
    for n, page in zip((7, 8, 9, 10), (cut_end, cut_mid, cut_end, cut_mid)):
        w.capture_raw(at(n), page, stage=False)
    summary = w.evaluate()
    assert all(day_of(summary, d)["retraction_state"] == "published" for d in FULL)
    reasons = " ".join(r for c in summary["evidence"]["capture_history"]["invalid_captures"] for r in c["reasons"])
    assert "V2" in reasons


def test_malformed_pages_are_invalid_not_retractions(w):
    bad = wdfw_page(FULL).replace(b"Aug 4", b"someday")
    for n in (7, 8, 9):
        w.capture_raw(at(n), bad, stage=False)
    summary = w.evaluate()
    assert all(day_of(summary, d)["retraction_state"] == "published" for d in FULL)
    assert "V3 unparseable" in summary["evidence"]["capture_history"]["invalid_captures"][0]["reasons"][0]


def test_implausible_coverage_is_invalid_not_a_mass_retraction(w):
    for n in (7, 8, 9):
        w.capture(at(n), {1: (10, 2)})                  # 1 of 5 previously published days: collapse
    summary = w.evaluate()
    assert summary["evidence"]["retracted_days"] == 0 and summary["paired_diagnostic_days"] == 5
    assert "V6" in summary["evidence"]["capture_history"]["invalid_captures"][0]["reasons"][0]


def test_a_page_that_lost_an_older_year_section_is_invalid(tmp_path):
    world = World(tmp_path)
    world.capture(at(6), FULL, other_years=(2026, 2025))
    for n in (7, 8, 9):
        world.capture(at(n), without(FULL, 2), other_years=(2026,))      # 2025 heading vanished: structure changed
    summary = world.evaluate()
    assert all(day_of(summary, d)["retraction_state"] == "published" for d in FULL)
    assert "V4" in summary["evidence"]["capture_history"]["invalid_captures"][0]["reasons"][0]


def test_wrong_status_or_altered_bytes_make_a_capture_invalid(w):
    w.capture_raw(at(7), wdfw_page(without(FULL, 2)), stage=False, status="approved")
    w.capture_raw(at(8), wdfw_page(without(FULL, 2)), stage=False, digest="a" * 64)
    reasons = [c["reasons"][0] for c in w.evaluate()["evidence"]["capture_history"]["invalid_captures"]]
    assert reasons[0].startswith("V1 data_status") and reasons[1].startswith("V1 stored bytes")


def test_invalid_captures_neither_break_nor_extend_a_streak(w):
    w.capture(at(7), without(FULL, 2))
    w.capture_raw(at(8), BAD_PAGES["maintenance page"], stage=False)
    w.capture(at(9), without(FULL, 2))
    assert day_of(w.evaluate(), 2)["retraction_state"] == "absence_pending"        # 2 valid absences, 3 captures
    w.capture_raw(at(9, 20), BAD_PAGES["error page"], stage=False)
    w.capture(at(10), without(FULL, 2))
    assert day_of(w.evaluate(), 2)["retraction_state"] == "retracted_pending_review"


def test_a_missing_capture_in_time_is_just_a_gap_not_evidence(w):
    # an outage means NO capture exists (the archiver refuses non-Buoy-10 / non-HTML responses): nothing to count
    assert day_of(w.evaluate(), 2)["retraction_state"] == "published"
    w.capture(at(20), without(FULL, 2))
    assert day_of(w.evaluate(), 2)["retraction_state"] == "absence_pending"          # a long gap does not confirm anything


# ---------------------------------------------------------------- recovery ----

def test_a_reappearing_day_clears_the_conflict_and_keeps_the_history(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    assert day_of(w.evaluate(), 2)["retraction_conflict"]
    w.capture(at(10), FULL)                                         # recovered, same value
    summary = w.evaluate()
    day2 = day_of(summary, 2)
    assert day2["retraction_state"] == "recovered" and not day2["retraction_conflict"]
    assert [e["event"] for e in day2["source_history"]] == ["published", "retracted", "recovered"]
    assert day2["source_history"][2]["value_matches_original"] is True
    assert day2["diagnostic_pair_only"] and summary["evidence"]["retracted_days"] == 0
    assert "retraction_recovered" in finding_codes(w)


def test_a_day_that_reappears_with_a_different_value_is_a_revision_conflict_not_a_clean_recovery(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    w.capture(at(10), {**FULL, 2: (10, 7)})
    day2 = day_of(w.evaluate(), 2)
    assert day2["retraction_state"] == "recovered" and day2["source_history"][-1]["value_matches_original"] is False
    assert day2["source_revision_conflict"] and not day2["diagnostic_pair_only"]


def test_a_transient_absence_that_clears_is_recorded_but_harmless(w):
    w.capture(at(7), without(FULL, 2))
    w.capture(at(8), FULL)
    day2 = day_of(w.evaluate(), 2)
    assert [e["event"] for e in day2["source_history"]] == ["published", "transient_absence_cleared"]
    assert day2["diagnostic_pair_only"] and day2["retraction_state"] == "published"


def test_a_second_retraction_after_recovery_is_detected_again(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    w.capture(at(10), FULL)
    for n in (11, 12, 13):
        w.capture(at(n), without(FULL, 2))
    day2 = day_of(w.evaluate(), 2)
    assert day2["retraction_state"] == "retracted_pending_review"
    assert [e["event"] for e in day2["source_history"]] == ["published", "retracted", "recovered", "retracted"]


# ---------------------------------------------------------------- scoring integrity ----

def test_the_snapshot_audit_rejects_a_retracted_day_that_was_paired(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    row = w.store_evaluation()
    assert w.audit()["status"] == "pass"
    next(d for d in row["evidence"]["days"] if d["forecast_date"] == "2027-08-02")["diagnostic_pair_only"] = True
    assert "unscorable_day_paired" in {v["code"] for v in w.audit()["violations"]}


def test_without_capture_history_the_evaluator_behaves_exactly_as_before(w):
    forecasts, observations = __import__("chrome_ai.shadow_ledger_audit", fromlist=["x"]).evaluation_inputs(w.snapshot, model_sha=w.model_sha)
    original = prospective.MODEL_SHA
    prospective.MODEL_SHA = w.model_sha
    try:
        plain = prospective.evaluate(forecasts, observations)
    finally:
        prospective.MODEL_SHA = original
    assert "capture_history" not in plain["evidence"] and "retraction_state" not in plain["evidence"]["days"][0]
    assert plain["paired_diagnostic_days"] == 5


def test_lifecycle_is_pure_and_deterministic(w):
    for n in (7, 8, 9):
        w.capture(at(n), without(FULL, 2))
    from chrome_ai import shadow_ledger_audit as audit
    first, second = audit.capture_history_of(w.snapshot), audit.capture_history_of(w.snapshot)
    assert first == second


def test_the_original_strict_xfail_scenario_now_passes_with_the_n3_rule(tmp_path):
    world = World(tmp_path)
    world.capture(datetime(2027, 8, 5, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
    for day in (7, 8, 9):
        world.capture(datetime(2027, 8, day, 14, tzinfo=UTC), {1: (10, 2), 3: (10, 1)})
    assert not day_of(world.evaluate(), 2)["diagnostic_pair_only"]


# ---------------------------------------------------------------- property: independent oracle ----

def _oracle(seq, n=3, span=timedelta(hours=24)):
    """Re-implemented from the written rule, not from the production code."""
    state, streak, retracted = "never", [], False
    for kind, when in seq:                       # kind: 'present' | 'absent' | 'invalid'
        if kind == "invalid":
            continue
        if kind == "present":
            retracted, streak, state = False, [], "seen"
        elif state == "seen":
            streak.append(when)
            if len(streak) >= n and streak[-1] - streak[0] >= span:
                retracted = True
    return retracted


@pytest.mark.parametrize("seed", range(40))
def test_random_capture_sequences_match_the_independent_oracle(tmp_path, seed):
    rng = random.Random(seed)
    world = World(tmp_path, first=date(2027, 7, 25), last=date(2027, 7, 26))
    world.capture(at(6), FULL)
    seq, clock = [("present", at(6))], at(6)
    for _ in range(rng.randrange(3, 12)):
        clock += timedelta(hours=rng.choice([3, 12, 25, 30]))
        kind = rng.choice(["present", "absent", "absent", "invalid"])
        when = clock
        if kind == "present":
            world.capture(when, FULL)
        elif kind == "absent":
            world.capture(when, without(FULL, 2))
        else:
            world.capture_raw(when, rng.choice(list(BAD_PAGES.values())), stage=False)
        seq.append((kind, when))
    # day 2 only; the other days stay present in 'present' pages and absent-pages keep them listed
    state = day_of(world.evaluate(), 2)["retraction_state"]
    assert (state == "retracted_pending_review") == _oracle(seq), (seed, seq, state)
    assert world.audit()["violations"] == []


def test_the_24_hour_span_boundary_is_inclusive_to_the_second(tmp_path):
    """N=3 and 24h are both required: exactly 24h confirms, one second less does not (the protocol pins >= 24h)."""
    states = {}
    for label, last in (("exact", datetime(2027, 8, 8, 14, 0, 0, tzinfo=UTC)), ("one_second_short", datetime(2027, 8, 8, 13, 59, 59, tzinfo=UTC))):
        (tmp_path / label).mkdir()
        world = World(tmp_path / label)
        world.capture(at(6), FULL)
        for when in (datetime(2027, 8, 7, 14, tzinfo=UTC), datetime(2027, 8, 7, 20, tzinfo=UTC), last):
            world.capture(when, without(FULL, 2))
        states[label] = day_of(world.evaluate(), 2)["retraction_state"]
    assert states == {"exact": "retracted_pending_review", "one_second_short": "absence_pending"}


def test_retraction_outcome_does_not_depend_on_the_offset_the_capture_times_are_expressed_in(tmp_path):
    outcomes = []
    for offset in (0, -8, 5.5):
        zone = timezone(timedelta(hours=offset))
        (tmp_path / f"zone{offset}").mkdir()
        world = World(tmp_path / f"zone{offset}")
        world.capture(at(6).astimezone(zone), FULL)
        for n in (7, 8, 9):
            world.capture(at(n).astimezone(zone), without(FULL, 2))
        summary = world.evaluate()
        outcomes.append((day_of(summary, 2)["retraction_state"], [e["event"] for e in day_of(summary, 2)["source_history"]],
                         [e["confirmed_at_utc"] for e in day_of(summary, 2)["source_history"] if e["event"] == "retracted"]))
    assert outcomes[0] == outcomes[1] == outcomes[2] and outcomes[0][0] == "retracted_pending_review"
