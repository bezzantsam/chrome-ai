"""The preregistered 2027 scoring protocol: frozen items are derived from existing frozen files (cited file:line), everything else
is an unresolved, neutrally presented owner decision, and nothing here can contain or imply a performance result."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

from chrome_ai import scoring_protocol as sp

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_TOPICS = {"primary_metric", "secondary_comparators", "minimum_eligible_observations", "retention_rule_evidence",
                   "conflict_resolution_and_review", "uncertainty_method", "negative_and_null_result_reporting",
                   "analysis_freeze_date", "exploratory_analysis_policy", "scoring_approval_mechanism"}


@pytest.fixture()
def cfg():
    return sp.load()


def test_every_frozen_item_cites_file_and_line_with_a_quoted_fragment_that_is_still_there(cfg):
    assert sp.source_problems(cfg) == []
    for name, item in cfg["frozen"].items():
        assert item["sources"] and item["meaning"], name
        for source in item["sources"]:
            assert set(source) == {"file", "line", "contains"} and source["line"] >= 1


def test_frozen_values_equal_the_constants_the_code_and_attestation_use(cfg):
    assert sp.code_problems(cfg) == []


def test_a_moved_or_edited_cited_line_or_a_drifted_constant_is_detected(cfg):
    broken = deepcopy(cfg)
    broken["frozen"]["model"]["sources"][0]["line"] += 1
    assert any("no longer contains" in p for p in sp.source_problems(broken))
    broken = deepcopy(cfg)
    broken["frozen"]["primary_vintage_rule"]["value"]["horizon_local_calendar_days"] = 6
    assert any("horizon" in p for p in sp.code_problems(broken))
    broken = deepcopy(cfg)
    broken["frozen"]["retraction_rule"]["value"]["consecutive_valid_captures_required"] = 2
    assert any("retraction confirmations" in p for p in sp.code_problems(broken))
    broken = deepcopy(cfg)
    broken["frozen"]["observation_statuses"]["value"].pop()
    assert any("statuses" in p for p in sp.code_problems(broken))


def test_all_seven_required_topics_are_covered_by_unresolved_owner_decisions_with_neutral_options(cfg):
    topics = {d["topic"] for d in cfg["owner_decisions"]}
    assert REQUIRED_TOPICS <= topics
    assert sp.decision_problems(cfg) == []
    for d in cfg["owner_decisions"]:
        assert d["status"] == "OWNER DECISION REQUIRED" and d["value"] is None and d["decided_by"] is None
        assert len(d["options"]) >= 2
        for o in d["options"]:
            assert not (sp.FORBIDDEN_OPTION_KEYS & set(o)) and o["tradeoffs"]
    assert sp.unresolved(cfg) == [d["id"] for d in cfg["owner_decisions"]]


def test_a_recommendation_in_an_option_or_a_decision_made_without_a_record_is_rejected(cfg):
    broken = deepcopy(cfg)
    broken["owner_decisions"][0]["options"][1]["recommended"] = True
    assert any("recommendation" in p for p in sp.decision_problems(broken))
    broken = deepcopy(cfg)
    broken["owner_decisions"][2]["status"] = "RESOLVED"
    broken["owner_decisions"][2]["value"] = "A"
    assert any("without value, decider" in p for p in sp.decision_problems(broken))
    broken = deepcopy(cfg)
    broken["owner_decisions"][0]["value"] = "A"
    assert any("unresolved but carries" in p for p in sp.decision_problems(broken))


def test_the_document_mentions_every_decision_and_frozen_item_and_every_citation_resolves(cfg):
    assert sp.document_problems(cfg) == []
    text = sp.DOC.read_text()
    assert text.count("OWNER DECISION REQUIRED") >= len(cfg["owner_decisions"])
    assert len(sp.CITATION.findall(text)) >= 40
    for section in ("Primary metric and baseline", "Minimum eligible observations", "Seven-day issuance deadlines",
                    "Missing observations, retractions, revisions and incomplete captures", "Independent evidence for WDFW retention rules",
                    "Conflict resolution and documented human review", "Uncertainty and negative-result reporting"):
        assert section in text
    broken = text.replace("docs/PROSPECTIVE_2027_EVALUATION.md:7", "docs/PROSPECTIVE_2027_EVALUATION.md:7000", 1)
    assert any("outside the file" in p for p in sp.document_problems(cfg, doc=_write(broken)))


def _write(text: str) -> Path:
    import tempfile
    handle = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)
    handle.write(text)
    handle.close()
    return Path(handle.name)


def test_the_draft_is_not_sealed_and_does_not_claim_to_be_preregistered(cfg):
    assert cfg["status"] == "DRAFT_AWAITING_OWNER_DECISIONS" and cfg["preregistered"] is False and cfg["contains_performance_results"] is False
    assert not sp.SEAL.exists() and sp.seal_problems(cfg) == []


def test_sealing_is_refused_while_anything_is_unresolved_and_never_overwrites(cfg, tmp_path):
    with pytest.raises(sp.ProtocolError, match="unresolved owner decisions|status to PREREGISTERED"):
        sp.seal(cfg, path=sp.CONFIG, seal_path=tmp_path / "seal")
    assert not (tmp_path / "seal").exists()
    resolved = deepcopy(cfg)
    resolved["status"], resolved["preregistered"] = "PREREGISTERED", True
    for d in resolved["owner_decisions"]:
        d.update(status="RESOLVED", value=d["options"][0]["id"], decided_by="owner", decided_at_utc="2027-06-01T00:00:00+00:00", decision_commit="a" * 40)
    assert sp.decision_problems(resolved) == [] and sp.unresolved(resolved) == []
    path = tmp_path / "protocol.json"
    path.write_text(json.dumps(resolved, indent=2, sort_keys=True) + "\n")
    sealed = sp.seal(resolved, path=path, seal_path=tmp_path / "protocol.json.sha256")
    assert sealed["sealed_sha256"] == sp.file_sha256(path)
    with pytest.raises(FileExistsError):
        sp.seal(resolved, path=path, seal_path=tmp_path / "protocol.json.sha256")
    assert sp.seal_problems(resolved, path, tmp_path / "protocol.json.sha256") == []
    path.write_text(path.read_text().replace("owner", "someone", 1))
    assert sp.seal_problems(resolved, path, tmp_path / "protocol.json.sha256") == ["the protocol file changed after it was sealed"]


def test_a_protocol_that_claims_to_be_preregistered_without_a_seal_is_flagged(cfg, tmp_path):
    claim = deepcopy(cfg)
    claim["preregistered"] = True
    assert sp.seal_problems(claim, sp.CONFIG, tmp_path / "missing") == ["claims to be preregistered but has no seal"]


def test_no_performance_number_or_result_appears_anywhere_in_the_protocol_files(cfg):
    text = sp.DOC.read_text() + sp.CONFIG.read_text()
    for historical in ("0.1014", "0.1116", "9.18", "9.34", "10/11", "9/11"):
        assert historical not in text, historical
    assert not re.search(r"\b(?:MAE|skill)\s*(?:=|of|was|is)\s*-?\d+\.\d", text, re.I)
    assert "provisional_model_mae\": 0" not in text
    for key in ("result", "results", "observed_value", "mae_value", "skill_value"):
        assert key not in cfg


def test_the_protocol_module_reads_no_database_runs_no_evaluator_and_changes_no_other_file():
    source = (ROOT / "chrome_ai/scoring_protocol.py").read_text()
    for forbidden in ("psycopg", "subprocess", "requests", "urllib", "evaluate(", "write_text(", "os.remove", "unlink"):
        assert forbidden not in source, forbidden


def test_the_cli_reports_a_clean_draft_and_exits_zero():
    done = subprocess.run([sys.executable, "-m", "chrome_ai.scoring_protocol", "check"], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    report = json.loads(done.stdout)
    assert report["problems"] == [] and len(report["unresolved_decisions"]) == 10 and report["preregistered"] is False
    sealed = subprocess.run([sys.executable, "-m", "chrome_ai.scoring_protocol", "seal"], cwd=ROOT, capture_output=True, text=True)
    assert sealed.returncode == 2 and "refusing to seal" in sealed.stderr and not sp.SEAL.exists()


def test_the_frozen_model_and_attestation_are_untouched_by_this_branch():
    attestation = ROOT / "attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json"
    changed = subprocess.run(["git", "diff", "--name-only", "agent/grok-2027-base", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    if changed.returncode == 0:
        names = changed.stdout.split()
        assert str(attestation.relative_to(ROOT)) not in names
        assert not [n for n in names if n.startswith(("models/", "outputs/")) or n.endswith("frozen_model.json")]
