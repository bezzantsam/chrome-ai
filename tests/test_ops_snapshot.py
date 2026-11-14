"""The private research-operations snapshot: contract, honesty states and non-leakage (synthetic ledger only, no database)."""
from __future__ import annotations

from copy import deepcopy
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

import pytest

from chrome_ai import model_registry as registry
from chrome_ai import ops_snapshot as ops
from chrome_ai import shadow_ledger_audit as audit
from chrome_ai.cloud_automation import MODEL_SHA
from shadow_ledger_world import World

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2027, 8, 12, 15, 0, tzinfo=UTC)
AS_OF = date(2027, 8, 12)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World(tmp_path_factory.mktemp("ops-world"))
    w.capture(datetime(2027, 8, 10, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
    w.capture(datetime(2027, 8, 11, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
    return w


def build(world, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("as_of", AS_OF)
    kw.setdefault("repo_root", ROOT)
    return ops.build_snapshot(ledger=kw.pop("ledger", world.snapshot), model_sha=world.model_sha, origin="synthetic_fixture", **kw)


def fresh_world(tmp_path: Path, name: str) -> World:
    (tmp_path / name).mkdir()
    return World(tmp_path / name)


def numbers_of(world) -> set[str]:
    return {repr(float(p["predicted_retained_chinook_cpue"])) for p in world.snapshot.predictions}


# ------------------------------------------------------------------------------------------------ forecasts ----

def test_a_valid_forecast_exists_only_for_days_whose_primary_vintage_passed_the_audit(world):
    doc = build(world)
    fc = doc["forecasts"]
    assert doc["lineage"]["audit_status"] == "pass" and fc["state"] == "valid"
    assert [d["date"] for d in fc["days"]] == [(AS_OF + timedelta(days=n)).isoformat() for n in range(8)]
    valid = [d for d in fc["days"] if d["state"] == "valid"]
    assert valid
    by_key = {(p["run_id"], p["forecast_date_local"].isoformat()): p for p in world.snapshot.predictions}
    for day in valid:
        row = by_key[(day["run_id"], day["date"])]
        assert day["predicted_retained_chinook_cpue"] == float(row["predicted_retained_chinook_cpue"])
        assert day["fixed_seasonal_baseline_cpue"] == float(row["fixed_seasonal_baseline_cpue"])
        # the scored vintage is the one issued exactly seven days before the target (existing audit rule)
        assert world.runs[date.fromisoformat(day["date"]) - timedelta(days=7)] == day["run_id"]
    assert fc["approved_for_public"] is False and fc["shadow_prospective_unvalidated"] is True


def test_without_a_ledger_there_is_an_explicit_no_valid_forecast_and_no_number(world):
    doc = build(world, ledger=None)
    fc = doc["forecasts"]
    assert fc["state"] == "no_valid_forecast" and fc["reasons"][0]["code"] == "no_ledger"
    assert all(d["state"] == "no_valid_forecast" and "predicted_retained_chinook_cpue" not in d for d in fc["days"])
    for section in ("ingestion_health", "lineage", "provisional_2027"):
        assert doc[section]["state"] == "unavailable"


def test_a_failed_audit_withholds_every_forecast_and_provisional_error_value(world, tmp_path):
    bad = world.copy_snapshot()
    victim = next(p for p in bad.predictions if p["forecast_date_local"] == AS_OF + timedelta(days=2))
    victim["predicted_retained_chinook_cpue"] = float(victim["predicted_retained_chinook_cpue"]) + 0.5   # an edited stored forecast
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=bad, model_sha=world.model_sha, origin="synthetic_fixture")
    assert doc["lineage"]["audit_status"] == "fail" and doc["lineage"]["violation_count"] > 0
    assert doc["forecasts"]["state"] == "no_valid_forecast" and doc["forecasts"]["reasons"][0]["code"] == "audit_failed"
    text = json.dumps(doc)
    assert repr(float(victim["predicted_retained_chinook_cpue"])) not in text            # no number leaks while withheld
    assert not any(n in json.dumps(doc["forecasts"]) for n in numbers_of(world))


def test_failed_anchor_verification_withholds_forecasts(world, tmp_path):
    from test_ledger_anchor import anchor, new_repo
    repo = new_repo(tmp_path)
    anchor(world, repo, 31, 0)
    assert build(world, anchors_repo=repo)["lineage"]["anchors"]["state"] == "verified"
    rewritten = world.copy_snapshot()
    rewritten.issuances[3] = {**rewritten.issuances[3], "accepted_at_utc": rewritten.issuances[3]["accepted_at_utc"] + timedelta(seconds=1)}
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=rewritten, model_sha=world.model_sha, origin="synthetic_fixture", anchors_repo=repo)
    assert doc["lineage"]["anchors"]["state"] == "failed"
    assert doc["forecasts"]["state"] == "no_valid_forecast"


def test_days_outside_the_season_or_without_a_primary_vintage_say_why_and_carry_no_number(world):
    doc = ops.build_snapshot(now=datetime(2027, 9, 6, tzinfo=UTC), as_of=date(2027, 9, 3), ledger=world.snapshot, model_sha=world.model_sha,
                             origin="synthetic_fixture")
    assert doc["forecasts"]["state"] == "no_valid_forecast"
    assert {d["reason"] for d in doc["forecasts"]["days"]} == {"outside_the_2027_forecast_season"}
    before = ops.build_snapshot(now=datetime(2026, 11, 14, tzinfo=UTC), ledger=world.snapshot, model_sha=world.model_sha, origin="synthetic_fixture")
    assert before["forecasts"]["state"] == "no_valid_forecast"


# --------------------------------------------------------------------------------------- model identity ----

def test_model_identity_states(world, tmp_path):
    real = ops.model_identity(ROOT, MODEL_SHA, None)
    assert real["integrity"] == "partially_verified" and real["attestation"] == "consistent" and real["pin_matches_code"] is True
    assert real["model_id"] == "chinook-wdfw-ridge-2014-2026-shadow-v1" and real["contains_forecast_values"] is False
    assert real["public_forecast_approval"] is False
    # synthetic model: no attestation exists for it
    assert ops.model_identity(ROOT, world.model_sha, world.snapshot)["integrity"] == "unverified"
    # attestation + matching stored bytes
    repo = tmp_path / "repo"
    (repo / "attestations/2027").mkdir(parents=True)
    (repo / "attestations/2027/x.json").write_text(json.dumps({"model_sha256": world.model_sha, "model_id": "synthetic", "contains_forecast_values": False}))
    assert ops.model_identity(repo, world.model_sha, world.snapshot)["integrity"] == "verified"
    corrupted = deepcopy(world.snapshot)
    corrupted.artifacts[world.model_sha] = corrupted.artifacts[world.model_sha] + b" "
    assert ops.model_identity(repo, world.model_sha, corrupted)["integrity"] == "failed"
    assert ops.model_identity(ROOT, MODEL_SHA, None)["model_sha256"] == "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"


# ------------------------------------------------------------------------------------ historical skill ----

def write_outputs(folder: Path, *, flags=None, tamper=False) -> Path:
    comparison = folder / ops.COMPARISON_DIR
    comparison.mkdir(parents=True)
    summary = [["species", "feature_set", "model", "holdout_years", "test_days", "seasonal_climatology_pooled_mae", "model_pooled_mae",
                "model_skill_vs_seasonal_pct", "years_beating_seasonal", "posthoc_selected_model", "approved_for_modeling"],
               ["chinook", "season_tides", "ridge", "2", "58", "0.2", "0.18", "10.0", "1", "True", "False"],
               ["chinook", "season", "ridge", "2", "58", "0.2", "0.21", "-5.0", "1", "False", "False"]]
    yearly = [["species", "holdout_year", "test_days", "model", "feature_set", "seasonal_climatology_mae", "model_mae", "model_skill_vs_seasonal_pct", "research_only"],
              ["chinook", "2017", "29", "ridge", "season_tides", "0.21", "0.19", "9.5", "True"],
              ["chinook", "2016", "29", "ridge", "season_tides", "0.19", "0.17", "10.5", "True"],
              ["chinook", "2016", "29", "ridge", "season", "0.19", "0.2", "-5.0", "True"]]
    daily = [["species", "date"], ["chinook", "2016-08-01"]]
    digests = {}
    for key, name, rows in (("summary", ops.COMPARISON_FILES["summary"], summary), ("yearly", ops.COMPARISON_FILES["yearly"], yearly),
                            ("daily", ops.COMPARISON_FILES["daily"], daily)):
        with (comparison / name).open("w", newline="") as handle:
            csv.writer(handle).writerows(rows)
        digests[key] = hashlib.sha256((comparison / name).read_bytes()).hexdigest()
    manifest = {"status": "retrospective_unapproved", "output_sha256": digests, "approved_for_modeling": False, "trained_model_artifacts_saved": False,
                "production_predictions_published": False, "2027_data_used": False, "warning": "exploratory", "seasonal_baseline": {"window_days": 5},
                "inputs_sha256": {"source_warnings": ["2018: example warning"]}, **(flags or {})}
    (comparison / "seasonal_comparison_manifest.json").write_text(json.dumps(manifest))
    if tamper:
        with (comparison / ops.COMPARISON_FILES["summary"]).open("a") as handle:
            handle.write("chinook,season_tides,ridge,2,58,0.2,0.001,99.0,2,True,False\n")
    return folder


def test_historical_performance_reports_the_test_split_only_and_sorts_years(tmp_path):
    perf = ops.historical_performance(write_outputs(tmp_path / "o"))
    assert perf["state"] == "available" and perf["status"] == "retrospective_unapproved"
    assert perf["splits"]["training"]["metrics_reported"] is False and perf["splits"]["test"]["years"] == [2016, 2017]
    (model,) = perf["models"]
    assert model["split"] == "test" and model["in_sample_metrics"] is None and model["selected_post_hoc"] is True
    assert [y["year"] for y in model["yearly"]] == [2016, 2017] and model["yearly"][0]["model_mae"] == 0.17
    assert len(perf["candidates"]) == 2 and perf["evidence_level"].endswith("not_prospective")
    assert "exploratory" in perf["warnings"] and "2018: example warning" in perf["warnings"]


def test_historical_performance_refuses_altered_or_unapproved_inputs_and_shows_no_numbers(tmp_path):
    tampered = ops.historical_performance(write_outputs(tmp_path / "t", tamper=True))
    assert tampered["state"] == "integrity_failed" and "models" not in tampered and "manifest digest" in tampered["reason"]
    flagged = ops.historical_performance(write_outputs(tmp_path / "f", flags={"2027_data_used": True}))
    assert flagged["state"] == "integrity_failed" and "2027_data_used" in flagged["reason"]
    assert ops.historical_performance(None)["state"] == "unavailable"
    assert ops.historical_performance(tmp_path / "empty")["state"] == "unavailable"


# ---------------------------------------------------------------------------------------------- ingestion ----

def test_ingestion_health_reports_missing_and_stale_sources_and_capture_history(world):
    fresh = build(world)["ingestion_health"]
    by_key = {s["key"]: s for s in fresh["sources"]}
    assert by_key["wdfw_buoy10_index"]["status"] == "ok" and by_key["wdfw_buoy10_index"]["capture_count"] == 2
    assert by_key["astoria_tide_predictions"]["status"] == "no_captures" and by_key["astoria_tide_predictions"]["age_hours"] is None
    assert {w["code"] for w in fresh["warnings"]} >= {"no_captures"}
    assert fresh["wdfw_capture_history"]["valid_captures"] == 2 and fresh["wdfw_capture_history"]["retraction_rule"]["consecutive_valid_captures"] == 3
    stale = ops.ingestion_health(world.snapshot, datetime(2027, 9, 20, tzinfo=UTC))
    assert {s["key"]: s["status"] for s in stale["sources"]}["wdfw_buoy10_index"] == "stale"
    assert "stale_feed" in {w["code"] for w in stale["warnings"]} and stale["stale_after_days"] == 16


def test_a_failing_wdfw_page_is_flagged_for_review(tmp_path):
    w = fresh_world(tmp_path, "w")
    w.capture(datetime(2027, 8, 3, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
    for n in (4, 5, 6):
        w.capture_raw(datetime(2027, 8, n, 14, tzinfo=UTC), b"<html>maintenance</html>", stage=False)
    health = ops.ingestion_health(w.snapshot, datetime(2027, 8, 7, tzinfo=UTC))
    assert health["wdfw_capture_history"]["source_structure_changed_needs_review"] is True
    assert "source_structure_changed" in {x["code"] for x in health["warnings"]}


# ------------------------------------------------------------------------------------------ provisional ----

def test_provisional_2027_is_always_unapproved_and_shows_the_protocol_is_not_sealed(world, tmp_path):
    w = fresh_world(tmp_path, "p")
    w.capture(datetime(2027, 8, 10, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3)})
    w.store_evaluation()
    protocol = tmp_path / "protocol.json"
    protocol.write_text(json.dumps({"status": "DRAFT_AWAITING_OWNER_DECISIONS", "preregistered": False,
                                    "owner_decisions": [{"id": "OD-1", "topic": "primary_metric", "status": ops.PROTOCOL_UNRESOLVED, "options": ["A"]},
                                                        {"id": "OD-2", "topic": "x", "status": "RESOLVED"}]}))
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture", protocol_path=protocol)
    prov = doc["provisional_2027"]
    assert prov["approved"] is False and prov["label"].startswith("UNAPPROVED") and prov["scoring_approved_rows"] == 0
    assert prov["protocol"]["sealed"] is False and prov["protocol"]["unresolved_decisions"] == ["OD-1"]
    assert "options" not in json.dumps(prov["protocol"])                      # decisions are shown, never their options or any choice
    assert prov["latest_snapshot"]["scoring_status"] and prov["evaluation_snapshots_stored"] == 1
    # even a seal file next to an unresolved protocol does not make it sealed
    protocol.with_suffix(".json.sha256").write_text("0" * 64)
    assert ops.protocol_state(protocol)["sealed"] is False and ops.protocol_state(protocol)["preregistered"] is False
    assert ops.protocol_state(tmp_path / "absent.json")["state"] == "protocol_file_absent"


def test_a_scoring_approved_row_is_refused_by_the_contract(world, tmp_path):
    bad = world.copy_snapshot()
    bad.candidates.append({**bad.candidates[0], "scoring_approved": True})
    with pytest.raises(ops.SnapshotError, match="scoring-approved"):
        ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=bad, model_sha=world.model_sha, origin="synthetic_fixture")


# --------------------------------------------------------------------------------------------- contract ----

def test_the_snapshot_validates_is_deterministic_and_is_offset_independent(world):
    a = build(world)
    assert ops.validate_snapshot(a) == []
    assert build(world) == a
    shifted = build(world, now=NOW.astimezone(timezone(timedelta(hours=-8))))
    assert shifted == a                                                       # same instant, another offset: identical bytes


def test_validator_catches_each_unsafe_edit(world):
    base = build(world)

    def edited(mutate) -> list[str]:
        doc = deepcopy(base)
        mutate(doc)
        doc["content_sha256"] = ops.content_sha256(doc)                     # re-hash so only the targeted rule can fire
        return ops.validate_snapshot(doc)

    assert any("content_sha256" in p for p in ops.validate_snapshot({**base, "as_of": "2027-01-01"}))
    assert any("MOCK" in p or "origin" in p for p in edited(lambda d: d.update(origin="mock")))
    assert any("unapproved" in p or "classification" in p for p in edited(lambda d: d.update(classification="PUBLIC")))
    assert any("UNAPPROVED" in p for p in edited(lambda d: d["provisional_2027"].update(approved=True)))
    assert any("exactly when" in p for p in edited(lambda d: d["forecasts"].update(state="no_valid_forecast", reasons=[{"code": "x", "detail": "y"}])))
    assert any("credential" in p for p in edited(lambda d: d["lineage"].update(note="postgresql://user:pw@host/db")))
    assert any("approved_for_public" in p or "shadow" in p for p in edited(lambda d: d["forecasts"].update(approved_for_public=True)))
    assert any("registry" in p for p in edited(lambda d: d["registry"]["entries"][0].update(status="planned")))
    assert any("top-level keys" in p for p in ops.validate_snapshot({"format": ops.FORMAT}))


def test_a_valid_state_without_numbers_and_a_no_valid_state_with_numbers_are_both_rejected(world):
    doc = deepcopy(build(world))
    day = next(d for d in doc["forecasts"]["days"] if d["state"] == "valid")
    day["predicted_retained_chinook_cpue"] = None
    doc["content_sha256"] = ops.content_sha256(doc)
    assert any("valid forecast day needs" in p for p in ops.validate_snapshot(doc))
    doc = deepcopy(build(world, ledger=None))
    doc["forecasts"]["days"][0]["predicted_retained_chinook_cpue"] = 0.3
    doc["content_sha256"] = ops.content_sha256(doc)
    assert any("no-valid-forecast day" in p for p in ops.validate_snapshot(doc))


def test_the_real_frozen_model_and_the_snapshot_code_leave_the_model_untouched():
    text = (ROOT / "chrome_ai/ops_snapshot.py").read_text()
    assert "MODEL_SHA" in text and not re.search(r"write_bytes|write_text\(.*model|\.fit\(|joblib|pickle", text)
    assert MODEL_SHA == "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"


def test_cli_writes_one_new_private_file_and_never_overwrites(tmp_path, capsys, monkeypatch):
    out = tmp_path / ".private/ops/snapshot.json"
    assert ops.main(["--out", str(out), "--outputs-dir", str(write_outputs(tmp_path / "o"))]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["forecast_state"] == "no_valid_forecast" and summary["ledger"] == "absent" and summary["historical"] == "available"
    doc = json.loads(out.read_text())
    assert ops.validate_snapshot(doc) == [] and doc["origin"] == "private_ledger" and doc["content_sha256"] == summary["content_sha256"]
    with pytest.raises(FileExistsError):
        ops.main(["--out", str(out)])
    text = out.read_text()
    assert not re.search(r"postgres(?:ql)?://|AKIA|eyJ", text)


# ---------------------------------------------------------------------------------------------- registry ----

def test_the_shipped_registry_has_exactly_the_one_existing_model_and_matches_the_frozen_hash():
    reg = registry.load()
    (entry,) = reg["entries"]
    assert entry["registry_id"] == "wa-or-columbia-buoy10-chinook" and entry["status"] == "frozen_shadow"
    assert entry["model"]["model_sha256"] == MODEL_SHA and entry["species"] == "chinook"
    assert not any(e["status"] == "planned" for e in reg["entries"])           # no invented future models


def test_registry_rules_for_future_oregon_and_washington_models():
    base = json.loads((ROOT / "infra/registry/model_registry.json").read_text())["entries"][0]
    planned = {**base, "registry_id": "or-coast-steelhead", "species": "steelhead", "jurisdictions": ["OR"], "status": "planned", "model": None,
               "evidence_level": "none"}
    assert registry.validate_entries([base, planned])
    cases = [({**planned, "model": base["model"]}, "planned entry cannot reference"),
             ({**base, "registry_id": "x-y", "model": None}, "needs a model"),
             ({**planned, "species": "dragon"}, "unknown species"),
             ({**planned, "jurisdictions": ["CA"]}, "jurisdictions"),
             ({**planned, "status": "approved"}, "unknown status"),
             ({**planned, "registry_id": base["registry_id"]}, "duplicated"),
             ({**base, "model": {**base["model"], "model_sha256": "f" * 64}}, "frozen 2027 model"),
             ({k: v for k, v in planned.items() if k != "water"}, "keys")]
    for bad, why in cases:
        entries = [base, bad] if why != "frozen 2027 model" else [bad]
        with pytest.raises(registry.RegistryError, match=why):
            registry.validate_entries(entries)


def test_provisional_error_values_are_withheld_when_the_audit_fails_and_shown_when_it_passes(tmp_path):
    w = fresh_world(tmp_path, "withheld")
    for n in (5, 6, 7):
        w.capture(datetime(2027, 8, n, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2), 5: (10, 2)})
    w.store_evaluation()
    good = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=w.snapshot, model_sha=w.model_sha, origin="synthetic_fixture")
    shown = good["provisional_2027"]["latest_snapshot"]
    assert good["lineage"]["audit_status"] == "pass" and shown["values_withheld_because_audit_failed"] is False
    assert shown["paired_diagnostic_days"] > 0 and isinstance(shown["provisional_model_mae"], float)
    bad = w.copy_snapshot()
    bad.predictions[0] = {**bad.predictions[0], "predicted_retained_chinook_cpue": 9.0}
    doc = ops.build_snapshot(now=NOW, as_of=AS_OF, ledger=bad, model_sha=w.model_sha, origin="synthetic_fixture")
    withheld = doc["provisional_2027"]["latest_snapshot"]
    assert doc["lineage"]["audit_status"] == "fail"
    assert withheld["values_withheld_because_audit_failed"] is True and withheld["provisional_model_mae"] is None and withheld["provisional_baseline_mae"] is None


def test_committed_synthetic_examples_satisfy_the_contract_and_are_labelled_synthetic():
    files = sorted((ROOT / "docs/ops/examples").glob("*.json"))
    assert [f.name for f in files] == ["synthetic_full_ledger.json", "synthetic_no_ledger.json"]
    for file in files:
        doc = json.loads(file.read_text())
        assert ops.validate_snapshot(doc) == [] and doc["origin"] == "synthetic_fixture"
    assert json.loads(files[1].read_text())["forecasts"]["state"] == "no_valid_forecast"
