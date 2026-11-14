"""The revision report is explicit, inspectable, deterministic, read-only and consistent with scoring."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
import json

import pytest

from chrome_ai import revision_report as rr
from chrome_ai import shadow_ledger_audit as audit
from shadow_ledger_world import World, tides_variant
from test_shadow_ledger_audit import _write_bundle

UTC = timezone.utc


def at(day, hour=14):
    return datetime(2027, 8, day, hour, tzinfo=UTC)


@pytest.fixture()
def world(tmp_path):
    w = World(tmp_path, skip=(date(2027, 8, 10),))
    w.first = w.issue_on(date(2027, 8, 10), hour=14)
    w.second = w.issue_on(date(2027, 8, 10), hour=20, tides=tides_variant(0.5))     # revised NOAA predictions later that day
    w.third = w.issue_on(date(2027, 8, 10), hour=22)                                # same data as the original: identical values
    return w


def test_same_day_revisions_list_original_and_later_vintages_with_hashes_and_diffs(world):
    report = rr.build_report(world.snapshot)
    rev = next(r for r in report["forecast_revisions"] if r["target_date"] == "2027-08-17")
    assert rev["issue_day_pacific"] == "2027-08-10" and rev["has_differences"] is True
    assert [v["role"] for v in rev["vintages"]] == ["original_used_for_scoring", "later_same_day_not_scored", "later_same_day_not_scored"]
    assert [v["run_id"] for v in rev["vintages"]] == [world.first, world.second, world.third]
    for v in rev["vintages"]:
        assert len(v["prediction_id"]) == 64 and len(v["noaa_sha256"]) == 64 and len(v["prediction_ledger_sha256"]) == 64
        assert len(v["local_manifest_sha256"]) == 64 and v["accepted_at_utc"].endswith("+00:00")
    fields = {(d["field"], d["later_run_id"]) for d in rev["field_diffs"]}
    assert ("tide_high_ft", world.second) in fields and ("noaa_sha256", world.second) in fields
    assert ("predicted_retained_chinook_cpue", world.second) in fields
    assert not [d for d in rev["field_diffs"] if d["later_run_id"] == world.third]     # identical to the original
    delta = next(d for d in rev["field_diffs"] if d["field"] == "tide_high_ft")
    assert delta["delta"] == pytest.approx(0.5)


def test_the_report_names_the_first_accepted_vintage_and_agrees_with_the_scorer(world):
    world.capture(at(19), {17: (10, 2)})
    report = rr.build_report(world.snapshot)
    used = next(r for r in report["forecast_revisions"] if r["target_date"] == "2027-08-17")["used_for_scoring"]
    scored = next(d for d in world.evaluate()["evidence"]["days"] if d["forecast_date"] == "2027-08-17")
    assert used["run_id"] == world.first == scored["forecast_run_id"] and used["rule"] == "first server-accepted"


def test_every_multi_vintage_target_is_listed_even_when_identical(tmp_path):
    w = World(tmp_path, skip=(date(2027, 8, 12),))
    w.issue_on(date(2027, 8, 12), hour=14)
    w.issue_on(date(2027, 8, 12), hour=18)
    report = rr.build_report(w.snapshot)
    rev = report["forecast_revisions"][0]
    assert rev["has_differences"] is False and rev["field_diffs"] == []
    assert report["counts"]["of_which_with_differences"] == 0


def test_revised_counts_list_every_version_with_capture_hashes_and_field_diffs(world):
    first = world.capture(at(6), {1: (10, 2), 2: (10, 3)})
    later = world.capture(at(8), {1: (10, 2), 2: (12, 6)})              # both kept and anglers revised
    report = rr.build_report(world.snapshot)
    assert [r["date"] for r in report["observation_revisions"]] == ["2027-08-02"]
    rev = report["observation_revisions"][0]
    assert rev["scoring_use"] == "quarantined_pending_review_not_scored"
    assert [v["capture_id"] for v in rev["versions"]] == [first, later]
    assert all(len(v["capture_sha256"]) == 64 for v in rev["versions"])
    changed = {d["field"]: (d["original"], d["later"]) for d in rev["field_diffs"]}
    assert changed["chinook_kept"] == (3.0, 6.0) and changed["sampled_anglers"] == (10.0, 12.0)
    assert changed["observed_retained_cpue"] == (0.3, 0.5)
    day2 = next(d for d in world.evaluate()["evidence"]["days"] if d["forecast_date"] == "2027-08-02")
    assert not day2["diagnostic_pair_only"]                           # the report and the scorer agree: quarantined


def test_retractions_recoveries_and_invalid_captures_appear_in_the_report(world):
    world.capture(at(6), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 1)})
    for n in (7, 8, 9):
        world.capture(at(n), {1: (10, 2), 3: (10, 1), 4: (10, 1)})
    world.capture_raw(at(9, 20), b"<html><body>Buoy 10 maintenance</body></html>", stage=False)
    report = rr.build_report(world.snapshot)
    assert [(i["date"], i["state"]) for i in report["observation_lifecycle"]] == [("2027-08-02", "retracted_pending_review")]
    assert len(report["invalid_captures"]) == 1 and report["capture_rules"]["retraction_confirmations_required"] == 3
    text = rr.render_text(report)
    assert "retracted_pending_review" in text and "Invalid captures" in text


def test_the_text_form_is_human_readable_and_carries_the_same_facts(world):
    world.capture(at(6), {1: (10, 2), 2: (10, 3)})
    world.capture(at(8), {1: (10, 2), 2: (12, 6)})
    report = rr.build_report(world.snapshot)
    text = rr.render_text(report)
    assert report["report_sha256"] in text and "Used for scoring" in text and world.first in text
    assert "original_used_for_scoring" in text and "later_same_day_not_scored" in text
    assert "quarantined_pending_review_not_scored" in text and "PRIVATE research output" in text
    assert "no accuracy claim" in text.lower()


def test_the_report_is_deterministic_content_addressed_and_json_round_trips(world):
    a, b = rr.build_report(world.snapshot), rr.build_report(world.copy_snapshot())
    assert a == b and len(a["report_sha256"]) == 64
    assert json.loads(json.dumps(a)) == a
    tampered = deepcopy(a)
    tampered["forecast_revisions"][0]["used_for_scoring"]["run_id"] = "x"
    body = {k: v for k, v in tampered.items() if k != "report_sha256"}
    import hashlib
    assert hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest() != a["report_sha256"]


def test_building_the_report_never_mutates_the_ledger(world):
    world.capture(at(6), {1: (10, 2), 2: (10, 3)})
    world.capture(at(8), {1: (10, 2), 2: (12, 6)})
    before = world.copy_snapshot()
    rr.build_report(world.snapshot)
    assert world.snapshot.issuances == before.issuances and world.snapshot.predictions == before.predictions
    assert world.snapshot.candidates == before.candidates and world.snapshot.blobs == before.blobs
    assert audit.build_chain(world.snapshot) == audit.build_chain(before)


def test_cli_writes_json_and_text_once_and_prints_no_values(world, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "bundle"
    _write_bundle(world, folder)
    monkeypatch.setattr(audit, "verify_bundle", lambda f: {})
    monkeypatch.setattr(audit, "MODEL_SHA", world.model_sha)
    out = tmp_path / "out"
    assert rr.main(["--backup-dir", str(folder), "--out-dir", str(out)]) == 0
    stdout = capsys.readouterr().out
    summary = json.loads(stdout)
    saved = json.loads((out / "revision_report.json").read_text())
    assert saved["report_sha256"] == summary["report_sha256"] and (out / "revision_report.md").read_text().startswith("# Chrome AI")
    assert "tide_high_ft" not in stdout and summary["forecast_values_printed"] is False
    with pytest.raises(FileExistsError):
        rr.main(["--backup-dir", str(folder), "--out-dir", str(out)])
