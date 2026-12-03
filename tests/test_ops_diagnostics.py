"""Operator diagnostics in the private ops snapshot: per-source ingestion health, the seven-day vintage window, integrity warnings.

Everything is derived from facts the snapshot already holds; every suggested action is the existing runbook text. No model, score or new data
source is involved (the forecast numbers never appear in diagnostics).
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from chrome_ai import ops_snapshot as ops
from chrome_ai.pipeline_alerts import RUNBOOKS
from shadow_ledger_world import World
from test_ops_snapshot import AS_OF, NOW, ROOT, build, fresh_world, numbers_of, world  # noqa: F401  (world is a fixture)

UTC = timezone.utc


def by_key(diag: dict) -> dict:
    return {s["key"]: s for s in diag["ingestion"]["sources"]}


def all_runbook_steps() -> set[str]:
    return {step for book in RUNBOOKS.values() for step in book.steps}


# ---------------------------------------------------------------------------------------------- ingestion ----

def test_each_source_reports_last_success_age_threshold_and_a_reason_when_unhealthy(world):
    diag = build(world)["diagnostics"]["ingestion"]
    sources = by_key({"ingestion": diag})
    wdfw = sources["wdfw_buoy10_index"]
    assert wdfw["status"] == "healthy" and wdfw["failure_reason"] is None and wdfw["operator_action"] is None
    assert wdfw["last_success_utc"].startswith("2027-08-11T14:00") and wdfw["age_hours"] == 25.0
    assert wdfw["threshold_hours"] == 16 * 24 and wdfw["over_threshold_hours"] == 0.0
    for key in ("odfw_columbia_weekly_report", "astoria_tide_predictions", "noaa_ndbc_46029_realtime"):
        s = sources[key]
        assert s["status"] == "never_captured" and s["last_success_utc"] is None and s["age_hours"] is None
        assert "No capture of this source" in s["failure_reason"]
        assert s["operator_action"]["runbook"] == ops.RUNBOOK_DOC
    assert set(sources) == set(ops.EXPECTED_SOURCES)


def test_a_stale_source_says_how_far_past_the_threshold_it_is(world):
    late = datetime(2027, 9, 20, tzinfo=UTC)
    diag = ops._source_diagnostics(world.snapshot, late)
    wdfw = by_key({"ingestion": diag})["wdfw_buoy10_index"]
    assert wdfw["status"] == "stale" and wdfw["over_threshold_hours"] > 0
    assert f"{wdfw['over_threshold_hours']} h past the 384 h limit" in wdfw["failure_reason"]
    assert wdfw["last_success_utc"].startswith("2027-08-11T14:00")
    # exactly at the limit is not stale (the shared rule is "older than 16 days")
    edge = ops._source_diagnostics(world.snapshot, datetime(2027, 8, 11, 14, tzinfo=UTC) + ops.FEED_STALE_AFTER)
    assert by_key({"ingestion": edge})["wdfw_buoy10_index"]["status"] == "healthy"


def test_a_failing_wdfw_page_is_a_structure_change_with_the_captures_reasons_and_the_do_not_loosen_the_parser_action(tmp_path):
    w = fresh_world(tmp_path, "w")
    w.capture(datetime(2027, 8, 3, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
    for n in (4, 5, 6):
        w.capture_raw(datetime(2027, 8, n, 14, tzinfo=UTC), b"<html>maintenance</html>", stage=False)
    diag = ops._source_diagnostics(w.snapshot, datetime(2027, 8, 7, tzinfo=UTC))
    wdfw = by_key({"ingestion": diag})["wdfw_buoy10_index"]
    assert wdfw["status"] == "structure_changed"
    assert wdfw["last_success_utc"].startswith("2027-08-03T14:00")            # the last VALID capture, not the last accepted one
    assert "3 most recent captures are all invalid" in wdfw["failure_reason"]
    assert "do not loosen the parser" in wdfw["operator_action"]["note"]
    assert all(step in all_runbook_steps() for step in wdfw["operator_action"]["steps"])


def test_one_or_two_invalid_captures_are_flagged_without_claiming_a_structure_change(tmp_path):
    w = fresh_world(tmp_path, "w")
    w.capture(datetime(2027, 8, 3, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
    w.capture_raw(datetime(2027, 8, 4, 14, tzinfo=UTC), b"<html>maintenance</html>", stage=False)
    wdfw = by_key({"ingestion": ops._source_diagnostics(w.snapshot, datetime(2027, 8, 5, tzinfo=UTC))})["wdfw_buoy10_index"]
    assert wdfw["status"] == "invalid_captures" and "1 most recent capture(s) are invalid" in wdfw["failure_reason"]


def test_suggested_actions_are_quoted_from_the_runbook_not_invented(world):
    doc = build(world)
    texts = []
    for s in doc["diagnostics"]["ingestion"]["sources"]:
        if s["operator_action"]:
            assert s["operator_action"]["workflow"] in RUNBOOKS
            texts += s["operator_action"]["steps"]
    for w in doc["diagnostics"]["integrity_warnings"]:
        if w["operator_action"]:
            texts += w["operator_action"]["steps"]
    assert texts and set(texts) <= all_runbook_steps()
    assert (ROOT / ops.RUNBOOK_DOC).is_file()


def test_without_a_ledger_diagnostics_say_unavailable_and_carry_no_entries():
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=None, origin="synthetic_fixture")
    d = doc["diagnostics"]
    assert d["ingestion"] == {"state": "unavailable", "reason": "no verified ledger backup supplied", "sources": []}
    assert d["vintage_window"]["state"] == "unavailable" and d["vintage_window"]["entries"] == [] and d["vintage_window"]["missing_issue_dates"] == []
    warning = next(w for w in d["integrity_warnings"] if w["code"] == "ledger_unavailable")
    assert warning["operator_action"]["workflow"] == ops.HEALTH_RUNBOOK
    assert warning["operator_action"]["steps"] == list(RUNBOOKS[ops.HEALTH_RUNBOOK].steps[:2])
    assert set(warning["operator_action"]["steps"]) <= all_runbook_steps()
    assert ops.validate_snapshot(doc) == []


# ------------------------------------------------------------------------------------------- vintage window ----

def test_a_complete_week_has_no_missing_issue_dates(world):
    win = build(world)["diagnostics"]["vintage_window"]
    assert win["window"] == ["2027-08-06", "2027-08-12"] and win["missing_issue_dates"] == [] and win["operator_action"] is None
    assert [e["status"] for e in win["entries"]] == ["present"] * 7
    assert all(e["run_id"] for e in win["entries"])
    assert win["entries"][0]["target_date"] == "2027-08-13"                       # seven days ahead of the issue day


def test_a_skipped_issuance_is_listed_by_its_issue_date_and_never_backfilled(tmp_path):
    w = World(tmp_path, skip=(date(2027, 8, 9), date(2027, 8, 11)))
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture")
    win = doc["diagnostics"]["vintage_window"]
    assert win["missing_issue_dates"] == ["2027-08-09", "2027-08-11"]
    assert {e["issue_date"]: e["status"] for e in win["entries"] if e["status"] == "missing"} == {"2027-08-09": "missing", "2027-08-11": "missing"}
    assert "never back-date, re-issue or backfill" in win["operator_action"]["note"]
    assert doc["lineage"]["audit_status"] == "pass"                                # a gap is not an audit violation; it stays a gap
    missing_targets = {e["target_date"] for e in win["entries"] if e["status"] == "missing"}
    assert {d["date"] for d in doc["forecasts"]["days"] if d["state"] == "no_valid_forecast"} >= (missing_targets & {d["date"] for d in doc["forecasts"]["days"]})


def test_current_issue_day_is_pending_until_local_day_closes_and_then_becomes_missing(tmp_path, world):
    w = World(tmp_path, skip=(AS_OF,))
    before_scheduled_run = datetime(2027, 8, 12, 12, 59, tzinfo=UTC)  # 05:59 PDT; scheduled workflow is 06:00 local
    before = ops.build_snapshot(now=before_scheduled_run, as_of=AS_OF, ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture")
    before_window = before["diagnostics"]["vintage_window"]
    today = next(e for e in before_window["entries"] if e["issue_date"] == AS_OF.isoformat())
    assert today["status"] == "pending" and today["run_id"] is None
    assert AS_OF.isoformat() not in before_window["missing_issue_dates"]
    assert "remains pending until its local date closes" in before_window["rule"]

    after_local_midnight = datetime(2027, 8, 13, 7, 1, tzinfo=UTC)  # 00:01 PDT the following day
    after = ops.build_snapshot(now=after_local_midnight, as_of=date(2027, 8, 13), ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture")
    yesterday = next(e for e in after["diagnostics"]["vintage_window"]["entries"] if e["issue_date"] == AS_OF.isoformat())
    assert yesterday["status"] == "missing"
    assert AS_OF.isoformat() in after["diagnostics"]["vintage_window"]["missing_issue_dates"]
    assert "never back-date, re-issue or backfill" in after["diagnostics"]["vintage_window"]["operator_action"]["note"]


def test_a_present_issue_today_remains_present_and_reports_out_of_season_days_as_not_scheduled(world):
    present = build(world, now=NOW)["diagnostics"]["vintage_window"]
    today = next(e for e in present["entries"] if e["issue_date"] == AS_OF.isoformat())
    assert today["status"] == "present" and today["run_id"]

    after_season = ops.build_snapshot(now=datetime(2027, 8, 25, 15, tzinfo=UTC), as_of=date(2027, 8, 25),
                                      ledger=world.snapshot, model_sha=world.model_sha, origin="synthetic_fixture")
    outside = next(e for e in after_season["diagnostics"]["vintage_window"]["entries"] if e["issue_date"] == "2027-08-25")
    assert outside["status"] == "not_scheduled"


def test_issue_days_before_the_season_are_not_scheduled_and_never_missing(tmp_path):
    w = World(tmp_path)
    doc = ops.build_snapshot(now=datetime(2027, 7, 27, 15, tzinfo=UTC), as_of=date(2027, 7, 27), ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture")
    win = doc["diagnostics"]["vintage_window"]
    statuses = {e["issue_date"]: e["status"] for e in win["entries"]}
    assert statuses["2027-07-21"] == statuses["2027-07-24"] == "not_scheduled"
    assert statuses["2027-07-25"] in ("present", "missing", "pending")
    assert "missing" not in {statuses[d] for d in ("2027-07-21", "2027-07-22", "2027-07-23", "2027-07-24")}


# --------------------------------------------------------------------------------------- integrity warnings ----

def codes(doc: dict) -> dict[str, str]:
    return {w["code"]: w["severity"] for w in doc["diagnostics"]["integrity_warnings"]}


def test_model_hash_warnings_follow_the_identity_block(world):
    c = codes(build(world))                                    # the synthetic world's model is not the pinned model
    assert c["model_hash_mismatch"] == "critical" and c["attestation_missing"] == "warning" and c["anchors_not_checked"] == "warning"
    healthy = {"pin_matches_code": True, "integrity": "verified", "attestation": "consistent", "stored_model_bytes": "verified"}
    assert ops._integrity_warnings(healthy, {"status": "pass", "violations": [], "review_findings": []}, {"state": "verified"}) == []
    failed = {**healthy, "integrity": "failed", "stored_model_bytes": "mismatch"}
    got = {w["code"] for w in ops._integrity_warnings(failed, {"status": "pass", "violations": [], "review_findings": []}, {"state": "verified"})}
    assert got == {"model_integrity_failed", "model_bytes_mismatch"}


def test_a_failed_audit_and_failed_anchors_appear_as_critical_warnings_with_the_runbook_action(world, tmp_path):
    bad = world.copy_snapshot()
    victim = next(p for p in bad.predictions if p["forecast_date_local"] == AS_OF + timedelta(days=2))
    victim["predicted_retained_chinook_cpue"] = float(victim["predicted_retained_chinook_cpue"]) + 0.5
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=bad, model_sha=world.model_sha, origin="synthetic_fixture")
    assert codes(doc)["audit_failed"] == "critical"
    warning = next(w for w in doc["diagnostics"]["integrity_warnings"] if w["code"] == "audit_failed")
    assert warning["source"] == "audit" and set(warning["operator_action"]["steps"]) <= all_runbook_steps()
    assert repr(float(victim["predicted_retained_chinook_cpue"])) not in json.dumps(doc["diagnostics"])

    from test_ledger_anchor import anchor, new_repo
    repo = new_repo(tmp_path)
    anchor(world, repo, 31, 0)
    rewritten = world.copy_snapshot()
    rewritten.issuances[3] = {**rewritten.issuances[3], "accepted_at_utc": rewritten.issuances[3]["accepted_at_utc"] + timedelta(seconds=1)}
    anchored = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=rewritten, model_sha=world.model_sha, origin="synthetic_fixture", anchors_repo=repo)
    c = codes(anchored)
    assert c["anchors_failed"] == "critical" and "anchors_not_checked" not in c
    assert "STOP" in next(w for w in anchored["diagnostics"]["integrity_warnings"] if w["code"] == "anchors_failed")["operator_action"]["steps"][0]
    assert codes(build(world, anchors_repo=repo)).get("anchors_failed") is None and "anchors_not_checked" not in codes(build(world, anchors_repo=repo))


def test_diagnostics_never_contain_a_forecast_number_or_credential(world):
    text = json.dumps(build(world)["diagnostics"])
    assert not any(n in text for n in numbers_of(world))
    assert "postgres" not in text.lower() and "/workspace/" not in text


# ------------------------------------------------------------------------------------------------- contract ----

def edited(world, mutate) -> list[str]:
    doc = deepcopy(build(world))
    mutate(doc)
    doc["content_sha256"] = ops.content_sha256(doc)
    return ops.validate_snapshot(doc)


def test_the_validator_refuses_diagnostics_that_look_cleaner_than_their_sources(world, tmp_path):
    assert edited(world, lambda d: None) == []
    wdfw = lambda d: by_key(d["diagnostics"])["wdfw_buoy10_index"]            # noqa: E731
    assert any("healthy source has no failure" in p for p in edited(world, lambda d: wdfw(d).update(failure_reason="x")))
    assert any("needs a reason and the runbook action" in p for p in edited(world, lambda d: by_key(d["diagnostics"])["astoria_tide_predictions"].update(operator_action=None)))
    assert any("disagrees with ingestion_health" in p for p in edited(world, lambda d: by_key(d["diagnostics"])["astoria_tide_predictions"].update(status="healthy", failure_reason=None, operator_action=None)))
    assert any("unknown status" in p for p in edited(world, lambda d: wdfw(d).update(status="fine")))
    assert any("exactly the missing entries" in p for p in edited(world, lambda d: d["diagnostics"]["vintage_window"].update(missing_issue_dates=["2027-08-09"])))
    assert any("must end at the snapshot's as_of" in p for p in edited(world, lambda d: d["diagnostics"]["vintage_window"].update(window=["2027-08-05", "2027-08-11"])))
    assert any("anchors" in p and "integrity warnings" in p for p in edited(world, lambda d: d["diagnostics"].update(integrity_warnings=[w for w in d["diagnostics"]["integrity_warnings"] if w["code"] != "anchors_not_checked"])))
    assert any("model hash" in p for p in edited(world, lambda d: d["diagnostics"].update(integrity_warnings=[w for w in d["diagnostics"]["integrity_warnings"] if w["code"] != "model_hash_mismatch"])))
    assert any("exactly ingestion, vintage_window" in p for p in edited(world, lambda d: d["diagnostics"].update(extra=1)))
    assert any("top-level keys" in p for p in edited(world, lambda d: d.pop("diagnostics")))
    assert any("current scheduled issue day cannot be missing" in p for p in edited(world, lambda d: (d["diagnostics"]["vintage_window"]["entries"][-1].update(status="missing", run_id=None), d["diagnostics"]["vintage_window"]["missing_issue_dates"].append(d["as_of"]))))
    assert any("must be today's scheduled local issue day" in p for p in edited(world, lambda d: next(e for e in d["diagnostics"]["vintage_window"]["entries"] if e["issue_date"] == "2027-08-09").update(status="pending")))
    assert any("known status" in p or "7 entries" in p for p in edited(world, lambda d: d["diagnostics"]["vintage_window"]["entries"].pop()))


def test_a_failed_audit_cannot_be_hidden_from_the_integrity_warnings(world):
    bad = world.copy_snapshot()
    victim = next(p for p in bad.predictions if p["forecast_date_local"] == AS_OF + timedelta(days=2))
    victim["predicted_retained_chinook_cpue"] = float(victim["predicted_retained_chinook_cpue"]) + 0.5
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=bad, model_sha=world.model_sha, origin="synthetic_fixture")
    doc["diagnostics"]["integrity_warnings"] = [w for w in doc["diagnostics"]["integrity_warnings"] if w["code"] != "audit_failed"]
    doc["content_sha256"] = ops.content_sha256(doc)
    assert any("failed audit must appear" in p for p in ops.validate_snapshot(doc))


def test_the_degraded_example_shows_each_diagnostic_state():
    doc = json.loads((ROOT / "docs/ops/examples/synthetic_degraded_ledger.json").read_text())
    assert ops.validate_snapshot(doc) == []
    assert by_key(doc["diagnostics"])["wdfw_buoy10_index"]["status"] == "structure_changed"
    assert doc["diagnostics"]["vintage_window"]["missing_issue_dates"] == ["2027-08-09"]


def test_a_stale_feed_cannot_be_relabelled_healthy_in_the_diagnostics(world):
    doc = ops.build_snapshot(now=datetime(2027, 9, 20, tzinfo=UTC), as_of=AS_OF, ledger=world.snapshot, model_sha=world.model_sha, origin="synthetic_fixture")
    assert by_key(doc["diagnostics"])["wdfw_buoy10_index"]["status"] == "stale" and ops.validate_snapshot(doc) == []
    by_key(doc["diagnostics"])["wdfw_buoy10_index"].update(status="healthy", failure_reason=None, operator_action=None, over_threshold_hours=0.0)
    doc["content_sha256"] = ops.content_sha256(doc)
    assert any("healthy although ingestion_health says stale" in p for p in ops.validate_snapshot(doc))
