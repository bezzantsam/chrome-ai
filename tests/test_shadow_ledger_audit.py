"""Deterministic offline tests of the 2027 shadow-ledger audit, using synthetic FUTURE data only.

Each tamper test asserts that a specific rewrite of history, back-dating, missing-as-zero or after-the-fact vintage
is caught; the clean and property tests assert nothing legitimate is flagged. No network, database, secret, real 2027
observation or frozen-model byte is used.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import random
import re
from pathlib import Path

import pytest

from chrome_ai import cloud_automation as automation
from chrome_ai import private_cloud_backup as backup
from chrome_ai import shadow_ledger_audit as audit
from chrome_ai import wdfw_prospective_eval as prospective
from chrome_ai.shadow_forecast import canonical_bytes, sha
from shadow_ledger_world import UTC, World, tides_variant

AS_OF = date(2027, 9, 5)


def codes(report: dict) -> set[str]:
    return {v["code"] for v in report["violations"]}


@pytest.fixture()
def world(tmp_path):
    w = World(tmp_path)
    # Captures made the morning after each sample day; days 1-9 sampled, one closed, one unsampled.
    rows = {d: (10 + d, d % 4) for d in range(1, 10)}
    rows[4], rows[6] = "closed", "nosample"
    w.capture(datetime(2027, 8, 10, 14, tzinfo=UTC), rows)
    return w


# ------------------------------------------------------------------ the clean ledger ----

def test_a_clean_synthetic_season_passes_every_check(world):
    report = world.audit()
    assert report["status"] == "pass", report["violations"]
    assert report["violations"] == [] and report["review_findings"] == []
    assert report["chain"]["entries"] == 31
    assert report["coverage"]["primary_vintage_present"] == 31 and report["coverage"]["missing"] == 0
    assert report["scoring_approved_rows"] == 0 and report["forecast_values_printed"] is False


def test_the_chain_is_deterministic_and_order_independent(world):
    first = audit.build_chain(world.snapshot)
    shuffled = world.copy_snapshot()
    random.Random(7).shuffle(shuffled.issuances)
    random.Random(8).shuffle(shuffled.predictions)
    assert audit.build_chain(shuffled) == first
    assert len({e["entry_hash"] for e in first}) == len(first) == 31
    assert first[0]["prev_hash"] == audit.GENESIS
    assert all(first[i]["entry_hash"] == first[i + 1]["prev_hash"] for i in range(30))


def test_every_chain_field_changes_the_head(world):
    base = audit.build_chain(world.snapshot)[-1]["entry_hash"]
    for mutate in (
        lambda s: s.predictions[100].__setitem__("predicted_retained_chinook_cpue", s.predictions[100]["predicted_retained_chinook_cpue"] + 1e-9),
        lambda s: s.issuances[3].__setitem__("accepted_at_utc", s.issuances[3]["accepted_at_utc"] + timedelta(seconds=1)),
        lambda s: s.issuances[3].__setitem__("claimed_issued_at_utc", s.issuances[3]["claimed_issued_at_utc"] + timedelta(seconds=1)),
        lambda s: s.issuances[3].__setitem__("noaa_sha256", "e" * 64),
        lambda s: s.issuances[3].__setitem__("local_manifest_sha256", "e" * 64),
        lambda s: s.issuances[3].__setitem__("forecast_count", 30),
    ):
        tampered = world.copy_snapshot()
        mutate(tampered)
        assert audit.build_chain(tampered)[-1]["entry_hash"] != base


def test_an_anchor_stays_valid_while_history_only_grows(tmp_path):
    full = World(tmp_path)
    early = full.copy_snapshot()
    keep = {i["run_id"] for i in sorted(early.issuances, key=lambda r: r["accepted_at_utc"])[:12]}
    early.issuances = [i for i in early.issuances if i["run_id"] in keep]
    early.predictions = [p for p in early.predictions if p["run_id"] in keep]
    anchor = audit.anchor_document(audit.build_chain(early))
    assert anchor["entries"] == 12 and anchor["contains_forecast_values"] is False
    assert audit.check_anchor(audit.build_chain(full.snapshot), anchor) == []
    assert audit.check_anchor(audit.build_chain(early), anchor) == []
    assert audit.check_anchor([], audit.anchor_document([])) == []


# ------------------------------------------------------------------ append-only: rewrites are caught ----

def _anchored(world):
    return audit.anchor_document(audit.build_chain(world.snapshot))


def test_deleting_a_vintage_is_detected_against_the_anchor(world):
    anchor = _anchored(world)
    victim = world.snapshot.issuances[10]["run_id"]
    world.snapshot.issuances = [i for i in world.snapshot.issuances if i["run_id"] != victim]
    world.snapshot.predictions = [p for p in world.snapshot.predictions if p["run_id"] != victim]
    report = world.audit(anchor=anchor)
    assert report["status"] == "fail" and "history_deleted_since_anchor" in codes(report)
    assert report["coverage"]["missing"] == 1  # and the target is left missing, never reconstructed


def test_rewriting_a_stored_prediction_is_detected_even_when_the_database_is_the_only_thing_changed(world):
    anchor = _anchored(world)
    world.snapshot.predictions[50]["predicted_retained_chinook_cpue"] += 0.25
    report = world.audit(anchor=anchor)
    assert {"stored_rows_differ_from_ledger", "history_rewritten_since_anchor"} <= codes(report)


def test_a_consistent_rewrite_of_ledger_bytes_and_digests_is_still_caught(world):
    """The attacker edits the archived ledger, re-hashes every row id, the artifact key, the issuance digest and the stored
    rows. Per-row checks all pass; the chain anchor and the model replay do not."""
    anchor = _anchored(world)
    issuance = world.snapshot.issuances[5]
    run = issuance["run_id"]
    old = issuance["prediction_ledger_sha256"]
    rows = [json.loads(line) for line in world.snapshot.artifacts[old].decode().splitlines()]
    for r in rows:
        r["predicted_retained_chinook_cpue"] += 0.5
        r.pop("prediction_id")
        r["prediction_id"] = sha(canonical_bytes(r))
    blob = b"".join(canonical_bytes(r) + b"\n" for r in rows)
    new = hashlib.sha256(blob).hexdigest()
    world.snapshot.artifacts[new] = blob
    issuance["prediction_ledger_sha256"] = new
    stored = [p for p in world.snapshot.predictions if p["run_id"] == run]
    for p, r in zip(sorted(stored, key=lambda p: p["forecast_date_local"]), rows):
        p["prediction_id"], p["predicted_retained_chinook_cpue"] = r["prediction_id"], r["predicted_retained_chinook_cpue"]
    report = world.audit(anchor=anchor)
    assert "replay_disagrees" in codes(report)
    assert "history_rewritten_since_anchor" in codes(report)
    assert "stored_rows_differ_from_ledger" not in codes(report)  # the per-row layer alone was fooled


def test_backdating_an_issuance_breaks_the_anchor_and_the_declared_horizon(world):
    anchor = _anchored(world)
    victim = world.snapshot.issuances[20]
    victim["accepted_at_utc"] -= timedelta(days=9)
    victim["claimed_issued_at_utc"] -= timedelta(days=9)
    report = world.audit(anchor=anchor)
    assert {"history_rewritten_since_anchor", "primary_horizon_not_declared"} <= codes(report)


def test_inserting_a_late_vintage_with_an_early_timestamp_is_detected(world):
    anchor = _anchored(world)
    extra = world.issue_on(date(2027, 8, 24), hour=20)          # genuinely later
    world.snapshot.issuances[-1]["accepted_at_utc"] = datetime(2027, 7, 26, 3, tzinfo=UTC)  # forged early acceptance
    world.snapshot.issuances[-1]["claimed_issued_at_utc"] = datetime(2027, 7, 26, 3, tzinfo=UTC) - timedelta(seconds=3)
    report = world.audit(anchor=anchor)
    assert "history_rewritten_since_anchor" in codes(report)
    assert {"primary_horizon_not_declared"} & codes(report)
    assert extra


def test_an_anchor_for_a_different_history_or_a_garbage_anchor_fails(world):
    assert "anchor_invalid" in codes(world.audit(anchor={"format": "nope"}))
    bogus = audit.anchor_document(audit.build_chain(world.snapshot))
    bogus["head_hash"] = "f" * 64
    assert "history_rewritten_since_anchor" in codes(world.audit(anchor=bogus))


def test_artifact_bytes_swapped_under_the_same_key_are_detected(world):
    key = world.snapshot.issuances[2]["prediction_ledger_sha256"]
    world.snapshot.artifacts[key] = world.snapshot.artifacts[key] + b" "
    assert "artifact_digest_mismatch" in codes(world.audit())
    del world.snapshot.artifacts[key]
    assert "artifact_missing" in codes(world.audit())


@pytest.mark.parametrize("name,mutate,expected", [
    ("wrong model", lambda w: w.snapshot.issuances[4].__setitem__("model_sha256", "d" * 64), "wrong_model"),
    ("claimed time far from server time", lambda w: w.snapshot.issuances[4].__setitem__(
        "claimed_issued_at_utc", w.snapshot.issuances[4]["claimed_issued_at_utc"] - timedelta(hours=2)), "claimed_time_untrustworthy"),
    ("issued outside the predeclared window", lambda w: w.snapshot.issuances[4].__setitem__(
        "accepted_at_utc", datetime(2027, 8, 30, 14, tzinfo=UTC)), "issuance_outside_predeclared_window"),
    ("prediction count", lambda w: w.snapshot.issuances[4].__setitem__("forecast_count", 3), "prediction_count_mismatch"),
    ("wrong year", lambda w: w.snapshot.issuances[4].__setitem__("forecast_year", 2028), "wrong_year"),
    ("duplicate run id", lambda w: w.snapshot.issuances.append(dict(w.snapshot.issuances[4])), "duplicate_run_id"),
])
def test_vintage_level_tampering_is_named(world, name, mutate, expected):
    mutate(world)
    assert expected in codes(world.audit()), name


def test_a_prediction_for_a_day_that_had_already_started_is_refused(world):
    issuance = world.snapshot.issuances[8]
    today = issuance["accepted_at_utc"].date()
    row = next(p for p in world.snapshot.predictions if p["run_id"] == issuance["run_id"])
    row["forecast_date_local"] = today
    assert "prediction_not_strictly_future" in codes(world.audit())


def test_the_original_attested_vintage_is_exempt_from_the_2027_window_only(tmp_path):
    w = World(tmp_path, first=date(2027, 7, 25), last=date(2027, 7, 26))
    old = w.snapshot.issuances[0]
    old["accepted_at_utc"] = datetime(2026, 11, 12, 20, tzinfo=UTC)  # imported later than it claims
    assert "issuance_outside_predeclared_window" in codes(w.audit())
    report = audit.audit(w.snapshot, as_of=AS_OF, model_sha=w.model_sha, original_runs=(old["run_id"],))
    assert "issuance_outside_predeclared_window" not in {v["code"] for v in report["violations"]}


# ------------------------------------------------------------------ frozen before the outcome existed ----

def test_every_primary_vintage_precedes_the_first_observation_of_its_target(world):
    assert audit.check_frozen_before_observation(world.snapshot) == []
    forecasts, observations = audit.evaluation_inputs(world.snapshot, model_sha=world.model_sha)
    accepted = {f[3]: f[4] for f in forecasts}
    first_seen = {o[2]: o[5] for o in observations}
    chosen = {}
    original = prospective.MODEL_SHA
    prospective.MODEL_SHA = world.model_sha
    try:
        chosen = prospective.choose_seven_day_forecasts(forecasts)
    finally:
        prospective.MODEL_SHA = original
    assert chosen
    for day, pick in chosen.items():
        if day in first_seen:
            assert accepted[pick["run_id"]] < first_seen[day]


def test_a_vintage_accepted_after_its_outcome_was_captured_is_a_violation(world):
    late = world.issue_on(date(2027, 8, 24), hour=20)
    world.snapshot.issuances[-1]["accepted_at_utc"] = datetime(2027, 8, 24, 20, tzinfo=UTC)
    # Forge: this vintage claims to forecast a day whose outcome (Aug 1) was already captured on Aug 10.
    for p in world.snapshot.predictions:
        if p["run_id"] == late:
            p["forecast_date_local"] = date(2027, 8, 1)
            break
    report = world.audit()
    assert "forecast_not_frozen_before_observation" in codes(report)


def test_an_observation_captured_before_its_day_ended_is_a_violation(world):
    capture = world.snapshot.captures[0]
    capture["accepted_at_utc"] = datetime(2027, 8, 3, 3, tzinfo=UTC)  # Aug 2 evening Pacific: day 3 not over
    assert "observation_captured_before_day_ended" in codes(world.audit())


def test_scoring_is_never_approved_anywhere(world):
    world.snapshot.candidates[0]["scoring_approved"] = True
    assert "scoring_approved_set" in codes(world.audit())


# ------------------------------------------------------------------ missing is never zero ----

def test_with_no_observations_nothing_is_paired_and_error_is_null_not_zero(tmp_path):
    w = World(tmp_path)
    summary = w.evaluate()
    assert summary["paired_diagnostic_days"] == 0 and summary["observed_candidate_days"] == 0
    assert summary["provisional_model_mae"] is None and summary["provisional_baseline_mae"] is None
    assert summary["eligible_forecast_days"] == 31 and summary["scoring_approved"] is False
    assert {d["observation_status"] for d in summary["evidence"]["days"]} == {"not_yet_published"}
    row = w.store_evaluation()
    assert w.audit()["status"] == "pass" and row["provisional_model_mae"] is None


def test_unsampled_closed_blank_and_absent_days_are_never_scored_as_zero(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 12, 14, tzinfo=UTC), {1: "nosample", 2: "closed", 3: "blank", 5: (10, 2)})  # Aug 4 absent
    summary = w.evaluate()
    status = {d["forecast_date"]: d["observation_status"] for d in summary["evidence"]["days"]}
    assert status["2027-08-01"] == "not_sampled" and status["2027-08-02"] == "retention_closed_or_release_only"
    assert status["2027-08-03"] == "incomplete_strata" and status["2027-08-04"] == "not_yet_published"
    assert status["2027-08-05"] == "observed_unverified_regulations"
    assert summary["paired_diagnostic_days"] == 1 and summary["observed_candidate_days"] == 1
    paired = [d for d in summary["evidence"]["days"] if d["diagnostic_pair_only"]]
    assert [d["forecast_date"] for d in paired] == ["2027-08-05"]
    assert all("reported_retained_cpue" not in d for d in summary["evidence"]["days"] if not d["diagnostic_pair_only"])
    assert w.audit()["status"] == "pass"


def test_a_genuine_zero_catch_is_scored_as_zero_but_only_with_effort_evidence(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 3, 14, tzinfo=UTC), {1: (12, 0), 2: (0, 0)})  # day 2: zero anglers, zero kept = not sampled
    summary = w.evaluate()
    days = {d["forecast_date"]: d for d in summary["evidence"]["days"]}
    assert days["2027-08-01"]["diagnostic_pair_only"] and days["2027-08-01"]["reported_retained_cpue"] == 0.0
    assert days["2027-08-02"]["observation_status"] == "not_sampled" and not days["2027-08-02"]["diagnostic_pair_only"]
    assert summary["provisional_model_mae"] == pytest.approx(days["2027-08-01"]["frozen_model_prediction"])
    assert w.audit()["status"] == "pass"


def test_a_stored_zero_without_catch_or_effort_evidence_is_flagged(world):
    row = next(c for c in world.snapshot.candidates if c["sample_status"] == "observed_unverified_regulations")
    row["chinook_kept"], row["sampled_anglers"] = None, None
    row["observed_retained_cpue"] = 0.0
    assert "missing_observation_as_number" in codes(world.audit())


def test_a_number_on_a_non_observed_day_is_flagged_even_if_rehashed(world):
    row = next(c for c in world.snapshot.candidates if c["sample_status"] == "not_sampled")
    row["observed_retained_cpue"] = 0.0
    row["candidate_id"] = audit.candidate_id_of(row)  # an attacker re-addresses the row
    report = world.audit()
    assert {"missing_observation_as_number", "staged_candidate_not_reproducible"} <= codes(report)


def test_tampering_with_an_observed_rate_is_caught_by_content_address_and_reparse(world):
    row = next(c for c in world.snapshot.candidates if c["sample_status"] == "observed_unverified_regulations")
    row["observed_retained_cpue"] += 0.1
    report = world.audit()
    assert {"candidate_id_mismatch", "missing_observation_as_number"} <= codes(report)


def test_altered_original_wdfw_bytes_are_detected(world):
    sha_key = world.snapshot.captures[0]["sha256"]
    world.snapshot.blobs[sha_key] = world.snapshot.blobs[sha_key].replace(b"Aug 1<", b"Aug 9<")
    assert "capture_bytes_missing_or_altered" in codes(world.audit())


# ------------------------------------------------------------------ revisions never rewrite silently ----

def test_a_revised_source_value_is_reported_quarantined_and_never_overwrites(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 4, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3)})
    w.capture(datetime(2027, 8, 6, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 6), 3: (10, 1)})  # Aug 2 revised
    report = w.audit()
    revisions = [f for f in report["review_findings"] if f["code"] == "source_revision"]
    assert [f["date"] for f in revisions] == ["2027-08-02"]
    summary = w.evaluate()
    days = {d["forecast_date"]: d for d in summary["evidence"]["days"]}
    assert days["2027-08-02"]["source_revision_conflict"] and not days["2027-08-02"]["diagnostic_pair_only"]
    assert days["2027-08-01"]["diagnostic_pair_only"] and days["2027-08-03"]["diagnostic_pair_only"]
    assert summary["revision_conflict_days"] == 1
    assert report["status"] == "pass"  # reviewed finding, not a ledger-integrity failure
    originals = [c for c in w.snapshot.candidates if c["forecast_date_local"] == date(2027, 8, 2)]
    assert len(originals) == 2 and {c["observed_retained_cpue"] for c in originals} == {0.3, 0.6}  # both versions kept


def test_a_published_day_that_later_disappears_is_reported(tmp_path):
    w = World(tmp_path)
    first = w.capture(datetime(2027, 8, 5, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
    second = w.capture(datetime(2027, 8, 7, 14, tzinfo=UTC), {1: (10, 2), 3: (10, 1)}, stage=True)
    report = w.audit()
    gone = [f for f in report["review_findings"] if f["code"] == "published_day_disappeared"]
    assert [f["date"] for f in gone] == ["2027-08-02"]
    assert gone[0]["after_capture"] == first and gone[0]["missing_from_capture"] == second
    assert any(c["forecast_date_local"] == date(2027, 8, 2) for c in w.snapshot.candidates)  # earlier evidence preserved


@pytest.mark.xfail(strict=True, reason="AUDIT FINDING (docs/SHADOW_FORECAST_READINESS.md, gap G4): the production evaluator "
                   "still pairs a day that WDFW later retracted from the page; only the audit reports it. Fixing it needs "
                   "capture-level inputs in wdfw_prospective_eval.read_inputs (a reviewed behaviour change). When fixed, "
                   "this XPASSes and strict mode forces removing the marker.")
def test_production_evaluator_should_quarantine_a_day_the_source_later_retracted(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 5, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
    w.capture(datetime(2027, 8, 7, 14, tzinfo=UTC), {1: (10, 2), 3: (10, 1)})
    day2 = next(d for d in w.evaluate()["evidence"]["days"] if d["forecast_date"] == "2027-08-02")
    assert not day2["diagnostic_pair_only"]


def test_identical_recaptures_are_not_revisions(tmp_path):
    w = World(tmp_path)
    for hour in (14, 18):
        w.capture(datetime(2027, 8, 5, hour, tzinfo=UTC), {1: (10, 2), 2: (10, 3)})
    report = w.audit()
    assert not [f for f in report["review_findings"] if f["code"] in {"source_revision", "published_day_disappeared"}]
    assert w.evaluate()["revision_conflict_days"] == 0


def test_a_page_that_stops_parsing_is_surfaced_for_review_not_swallowed(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 5, 14, tzinfo=UTC), {1: (10, 2)})
    bad = b"<html><body><h2>2027</h2><table><tr><th>Date</th></tr><tr><td>soon</td></tr></table></body></html>"
    sha_key = hashlib.sha256(bad).hexdigest()
    w.snapshot.blobs[sha_key] = bad
    w.snapshot.captures.append({"capture_id": "c" * 64, "source_key": audit.SOURCE_KEY, "source_url": "https://example.invalid",
                                "sha256": sha_key, "retrieved_at_utc": datetime(2027, 8, 6, 14, tzinfo=UTC),
                                "accepted_at_utc": datetime(2027, 8, 6, 14, tzinfo=UTC), "data_status": "raw_needs_review"})
    assert "capture_not_parseable" in {f["code"] for f in w.audit()["review_findings"]}


# ------------------------------------------------------------------ vintages: missed days stay missed ----

def test_a_missed_issuance_day_leaves_its_target_missing_and_unscored(tmp_path):
    w = World(tmp_path, skip=(date(2027, 8, 5),))
    w.capture(datetime(2027, 8, 14, 14, tzinfo=UTC), {d: (10, 2) for d in range(1, 14)})
    report = w.audit()
    missing = [c["target"] for c in report["coverage"]["days"] if c["status"] == "missing_vintage_stays_missing"]
    assert missing == ["2027-08-12"]
    finding = next(f for f in report["review_findings"] if f["code"] == "missing_primary_vintages")
    assert finding["targets"] == ["2027-08-12"]
    summary = w.evaluate()
    days = {d["forecast_date"]: d for d in summary["evidence"]["days"]}
    assert days["2027-08-12"]["forecast_run_id"] is None and not days["2027-08-12"]["diagnostic_pair_only"]
    assert days["2027-08-12"]["observation_status"] == "observed_unverified_regulations"  # observed, yet unscored
    assert summary["eligible_forecast_days"] == 30 and report["status"] == "pass"


def test_a_future_target_is_pending_not_missing(tmp_path):
    w = World(tmp_path, last=date(2027, 8, 10))
    coverage = {c["target"]: c["status"] for c in w.audit(as_of=date(2027, 8, 10))["coverage"]["days"]}
    assert coverage["2027-08-17"] == "primary_vintage_present"
    assert coverage["2027-08-18"] == "pending" and coverage["2027-08-31"] == "pending"


def test_the_first_accepted_same_day_vintage_is_scored_and_divergence_is_reported(tmp_path):
    w = World(tmp_path, skip=(date(2027, 8, 10),))
    first = w.issue_on(date(2027, 8, 10), hour=14)
    second = w.issue_on(date(2027, 8, 10), hour=20, tides=tides_variant(0.5))  # revised NOAA predictions later that day
    w.capture(datetime(2027, 8, 19, 14, tzinfo=UTC), {17: (10, 2)})
    report = w.audit()
    finding = next(f for f in report["review_findings"] if f["code"] == "same_day_vintage_divergence" and f["target"] == "2027-08-17")
    assert finding["scored_run_id"] == first and finding["ignored_run_ids"] == [second]
    day17 = next(d for d in w.evaluate()["evidence"]["days"] if d["forecast_date"] == "2027-08-17")
    assert day17["forecast_run_id"] == first
    assert report["status"] == "pass"


def test_an_older_or_later_horizon_vintage_is_never_the_scoring_vintage(tmp_path):
    w = World(tmp_path)
    w.capture(datetime(2027, 8, 20, 14, tzinfo=UTC), {15: (10, 2)})
    day = next(d for d in w.evaluate()["evidence"]["days"] if d["forecast_date"] == "2027-08-15")
    assert day["forecast_run_id"] == w.runs[date(2027, 8, 8)]  # exactly seven Pacific days earlier
    assert day["forecast_run_id"] not in {w.runs[date(2027, 8, 7)], w.runs[date(2027, 8, 9)]}


# ------------------------------------------------------------------ evaluation snapshots ----

def test_a_stored_evaluation_must_reproduce_its_id_and_follow_from_its_evidence(world):
    row = world.store_evaluation()
    assert row["paired_diagnostic_days"] > 0 and world.audit()["status"] == "pass"
    for field, value, expected in (
        ("provisional_model_mae", 0.0, "snapshot_id_mismatch"),
        ("scoring_status", "approved", "snapshot_marked_approved"),
        ("scoring_approved", True, "snapshot_marked_approved"),
        ("paired_diagnostic_days", 1, "snapshot_pair_count_mismatch"),
    ):
        tampered = World.__new__(World)
        tampered.__dict__.update(world.__dict__)
        tampered.snapshot = world.copy_snapshot()
        tampered.snapshot.snapshots[0][field] = value
        assert expected in codes(tampered.audit()), field


def test_a_snapshot_that_pairs_a_missing_day_or_reports_a_number_for_zero_pairs_is_flagged(tmp_path):
    w = World(tmp_path)
    row = w.store_evaluation()
    row["provisional_model_mae"] = 0.0
    assert "zero_pairs_not_null" in codes(w.audit())
    row["provisional_model_mae"] = None
    day = row["evidence"]["days"][0]
    day["diagnostic_pair_only"] = True
    assert "unscorable_day_paired" in codes(w.audit())


# ------------------------------------------------------------------ property test: random worlds ----

@pytest.mark.parametrize("seed", range(12))
def test_random_synthetic_seasons_obey_every_invariant(tmp_path, seed):
    rng = random.Random(seed)
    start = date(2027, 7, 25)
    skipped = {start + timedelta(days=rng.randrange(31)) for _ in range(rng.randrange(0, 8))}
    w = World(tmp_path, skip=skipped, hour=rng.choice([8, 14, 20, 23]))  # always the same Pacific calendar day as the UTC date
    pages: dict[int, object] = {}
    for end_day in sorted(rng.sample(range(2, 31), rng.randrange(2, 6))):
        for d in range(1, end_day):
            if rng.random() < 0.4 or d in pages and rng.random() < 0.7:
                pages[d] = rng.choice(["nosample", "closed", "blank", (rng.randrange(1, 40), rng.randrange(0, 12)), (rng.randrange(1, 40), 0)])
        when = datetime(2027, 8, end_day, rng.choice([8, 15, 21]), tzinfo=UTC)
        if pages:
            w.capture(when, dict(pages))
    summary = w.evaluate()
    report = w.audit()
    assert not [v for v in report["violations"]], (seed, report["violations"])
    days = summary["evidence"]["days"]
    paired = [d for d in days if d["diagnostic_pair_only"]]
    assert summary["paired_diagnostic_days"] == len(paired)
    assert (summary["provisional_model_mae"] is None) == (not paired)
    for d in days:
        day = date.fromisoformat(d["forecast_date"])
        has_vintage = (day - timedelta(days=7)) in w.runs
        if d["diagnostic_pair_only"]:
            assert has_vintage and d["observation_status"] == "observed_unverified_regulations"
            assert not d["source_revision_conflict"] and d["reported_retained_cpue"] >= 0
        else:
            assert "reported_retained_cpue" not in d
        if not has_vintage:
            assert d["forecast_run_id"] is None and not d["diagnostic_pair_only"]
    assert audit.check_frozen_before_observation(w.snapshot) == []
    w.store_evaluation()
    assert w.audit()["status"] == "pass"
    head_a = audit.build_chain(w.snapshot)
    head_b = audit.build_chain(w.copy_snapshot())
    assert head_a == head_b


# ------------------------------------------------------------------ backup bundle + CLI ----

def _write_bundle(world, folder: Path) -> None:
    folder.mkdir(parents=True)
    tables = {
        "forecast_issuances": world.snapshot.issuances, "forecast_predictions": world.snapshot.predictions,
        "private_artifacts": [{"sha256": k, "content": v, "artifact_type": "x"} for k, v in world.snapshot.artifacts.items()],
        "source_captures": world.snapshot.captures,
        "source_blobs": [{"sha256": k, "content": v} for k, v in world.snapshot.blobs.items()],
        "wdfw_2027_daily_candidates": world.snapshot.candidates,
        "provisional_2027_evaluation_snapshots": world.snapshot.snapshots,
    }
    for table, rows in tables.items():
        with gzip.open(folder / f"{table}.jsonl.gz", "wb") as handle:
            for row in rows:
                handle.write(json.dumps({k: backup.encode(v) for k, v in row.items()}, sort_keys=True).encode() + b"\n")


@pytest.fixture()
def bundle(world, tmp_path, monkeypatch):
    folder = tmp_path / "bundle"
    _write_bundle(world, folder)
    monkeypatch.setattr(audit, "verify_bundle", lambda f: {"tables_verified": 9})  # the bundle verifier has its own tests
    monkeypatch.setattr(audit, "MODEL_SHA", world.model_sha)
    return folder


def test_backup_bundle_round_trips_into_an_identical_chain(world, bundle):
    loaded = audit.load_backup(bundle)
    assert audit.build_chain(loaded) == audit.build_chain(world.snapshot)
    assert loaded.artifacts == world.snapshot.artifacts and len(loaded.candidates) == len(world.snapshot.candidates)


def test_cli_writes_a_hash_only_anchor_once_then_verifies_and_detects_tampering(world, bundle, tmp_path, capsys, monkeypatch):
    anchor_path = tmp_path / "anchor.json"
    args = ["--backup-dir", str(bundle), "--as-of", "2027-09-05"]
    assert _run(args + ["--write-anchor", str(anchor_path)], capsys) == 0
    text = anchor_path.read_text()
    anchor = json.loads(text)
    assert anchor["entries"] == 31 and anchor["contains_forecast_values"] is False
    assert not re.search(r"\d\.\d{6,}", text)  # no forecast values in the anchor
    with pytest.raises(FileExistsError):
        audit.main(args + ["--write-anchor", str(anchor_path)])
    assert _run(args + ["--anchor", str(anchor_path)], capsys) == 0
    # tamper with a stored prediction inside the bundle, then verify again
    world.snapshot.predictions[7]["predicted_retained_chinook_cpue"] += 0.3
    shutil_rmtree(bundle)
    _write_bundle(world, bundle)
    assert _run(args + ["--anchor", str(anchor_path)], capsys) == 1


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path)


def _run(argv, capsys) -> int:
    code = audit.main(argv)
    capsys.readouterr()
    return code


def test_cli_output_never_contains_forecast_values(world, bundle, capsys):
    assert audit.main(["--backup-dir", str(bundle), "--as-of", "2027-09-05"]) == 0
    out = capsys.readouterr().out
    json.loads(out)
    for p in world.snapshot.predictions[:50]:
        assert repr(p["predicted_retained_chinook_cpue"]) not in out
    assert "postgresql://" not in out and "password" not in out.lower()


# ------------------------------------------------------------------ the audit cannot change anything ----

def test_the_frozen_contract_constants_are_unchanged():
    assert automation.MODEL_SHA == "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
    assert (automation.HORIZON_DAYS, automation.YEAR) == (7, 2027)
    assert (automation.FIRST_RUN_DAY, automation.LAST_RUN_DAY) == (date(2027, 7, 25), date(2027, 8, 24))
    assert prospective.PARSER == "staging/0.6|prospective/1" and prospective.HORIZON == 7


def test_the_audit_module_is_read_only_by_construction():
    source = Path(audit.__file__).read_text()
    code = re.sub(r'""".*?"""', "", source, flags=re.S).lower()
    for banned in ("insert into", "update chrome_ai", "delete from", "drop table", "psycopg", "os.environ", "requests",
                   "urlopen", "subprocess", ".fit(", "shutil", "unlink", "rmtree"):
        assert banned not in code, banned
    assert code.count("write_bytes(") == 1  # a temp copy of the model digest-checked from the archive, for replay only
    assert code.count('.open("x"') == 1  # the never-overwrite anchor writer is the only file writer
    assert code.count(".open(") == 2 and code.count('gzip.open(folder / f"{table}.jsonl.gz", "rb")') == 1  # plus one read
    assert ".write_text(" not in code


def test_synthetic_runs_never_touch_the_real_frozen_model_file(world):
    assert not Path("artifacts/shadow_models/chinook_ridge_2027_v1.json").exists() or world.model_path != Path("artifacts/shadow_models/chinook_ridge_2027_v1.json")
    assert world.model_sha != automation.MODEL_SHA  # synthetic fixture model, not the frozen one
