"""The frozen 2027 shadow model is untouched by the integrity work (anchors, capture history, revision report).

These pins are deliberate tripwires: changing any of them is a model change and needs the principal's decision, a new
model id and a new attestation, never an edit to this file.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from chrome_ai import cloud_automation as automation
from chrome_ai import shadow_ledger_audit as audit
from chrome_ai import wdfw_prospective_eval as prospective
from shadow_ledger_world import World, wdfw_page  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
FROZEN_MODEL_SHA = "7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd"
ATTESTATION = ROOT / "attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json"
ATTESTATION_FILE_SHA = "2c25a50f8c3cca40cd13c92d2814f5270bb91e4a9fbe26744ac02d0240460f7f"
SHADOW_MODEL_SOURCE_SHA = "990c556d260092691f92b7b260f44e38697631a578b6c2a43f0468392cf4f90b"


def test_the_frozen_model_hash_and_contract_constants_are_unchanged():
    assert automation.MODEL_SHA == FROZEN_MODEL_SHA == audit.MODEL_SHA == prospective.MODEL_SHA
    assert automation.YEAR == 2027 and automation.HORIZON_DAYS == 7
    assert (automation.FIRST_RUN_DAY, automation.LAST_RUN_DAY) == (date(2027, 7, 25), date(2027, 8, 24))
    assert prospective.PARSER == "staging/0.6|prospective/1"


def test_the_published_attestation_and_the_model_source_are_byte_identical():
    assert hashlib.sha256(ATTESTATION.read_bytes()).hexdigest() == ATTESTATION_FILE_SHA
    record = json.loads(ATTESTATION.read_text())
    assert record["model_sha256"] == FROZEN_MODEL_SHA and record["contains_forecast_values"] is False
    assert record["model_id"] == "chinook-wdfw-ridge-2014-2026-shadow-v1"
    assert hashlib.sha256((ROOT / "chrome_ai/shadow_model.py").read_bytes()).hexdigest() == SHADOW_MODEL_SOURCE_SHA


def test_the_integrity_modules_never_write_the_database_the_model_or_the_ledger():
    for name in ("ledger_anchor", "ledger_anchor_offsite", "revision_report", "wdfw_capture_history", "shadow_ledger_audit"):
        source = (ROOT / "chrome_ai" / f"{name}.py").read_text()
        assert not re.search(r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|TRUNCATE|DROP\s+TABLE)\b", source, re.I), name
        assert "psycopg" not in source and "connect(" not in source, name


def test_replaying_the_evaluation_uses_the_frozen_hash_and_leaves_every_ledger_row_unchanged(tmp_path):
    world = World(tmp_path)
    world.capture(datetime(2027, 8, 6, 12, tzinfo=timezone.utc), {1: (10, 2)})
    before = json.dumps([world.snapshot.issuances, world.snapshot.predictions, sorted(world.snapshot.artifacts.items()),
                         world.snapshot.captures, world.snapshot.candidates], default=str, sort_keys=True)
    summary = world.evaluate()
    audit.audit(world.snapshot, as_of=date(2027, 9, 5), model_sha=world.model_sha)
    from chrome_ai import revision_report
    revision_report.build_report(world.snapshot)
    after = json.dumps([world.snapshot.issuances, world.snapshot.predictions, sorted(world.snapshot.artifacts.items()),
                        world.snapshot.captures, world.snapshot.candidates], default=str, sort_keys=True)
    assert before == after and summary["model_sha256"] == world.model_sha and summary["scoring_approved"] is False
    assert hashlib.sha256(world.snapshot.artifacts[world.model_sha]).hexdigest() == world.model_sha
