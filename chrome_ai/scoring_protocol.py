"""Machine-readable pinned 2027 scoring protocol: validation, drift detection and sealing.

The JSON (infra/protocol/preregistered_2027_scoring_protocol.json) separates what is ALREADY FROZEN (each item cites file:line
and a quoted fragment that must still be on that line, and a value that must equal the code constant) from what is NOT frozen
(each marked OWNER DECISION REQUIRED with neutral options and no recommendation). This module never reads outcomes, scores
anything or changes any evaluator: it only checks that the document, the code and the frozen record still agree, and it refuses to
seal a protocol that still has an unresolved decision. Sealing writes the SHA-256 of the exact bytes next to the file (exclusive create).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "infra/protocol/preregistered_2027_scoring_protocol.json"
SEAL = CONFIG.with_suffix(".json.sha256")
DOC = ROOT / "docs/PREREGISTERED_2027_SCORING_PROTOCOL.md"
FORMAT = "chrome-ai-preregistered-2027-scoring-protocol-v1"
UNRESOLVED = "OWNER DECISION REQUIRED"
FORBIDDEN_OPTION_KEYS = {"recommended", "preferred", "default", "suggested", "best", "chosen"}
CITATION = re.compile(r"`((?:docs|chrome_ai|attestations|infra|tests)/[A-Za-z0-9_./\-]+):(\d+)(?:-(\d+))?`")


class ProtocolError(ValueError):
    pass


def load(path: Path = CONFIG) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if cfg.get("format") != FORMAT:
        raise ProtocolError("unknown protocol format")
    return cfg


def file_sha256(path: Path = CONFIG) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def check_source(source: dict, root: Path = ROOT) -> str | None:
    """None when the cited line still contains the quoted fragment; otherwise why not."""
    path = root / source["file"]
    if not path.is_file():
        return f"{source['file']}: no such file"
    lines = path.read_text(encoding="utf-8").splitlines()
    if not 1 <= source["line"] <= len(lines):
        return f"{source['file']}:{source['line']}: line does not exist ({len(lines)} lines)"
    if _normal(source["contains"]) not in _normal(lines[source["line"] - 1]):
        return f"{source['file']}:{source['line']}: no longer contains {source['contains']!r}"
    return None


def source_problems(cfg: dict, root: Path = ROOT) -> list[str]:
    problems = []
    for name, item in cfg["frozen"].items():
        if not item.get("sources"):
            problems.append(f"frozen.{name}: no file:line source")
        for source in item.get("sources", []):
            why = check_source(source, root)
            if why:
                problems.append(f"frozen.{name}: {why}")
    for decision in cfg["owner_decisions"]:
        for source in decision.get("frozen_context", []):
            why = check_source(source, root)
            if why:
                problems.append(f"{decision['id']}: {why}")
    return problems


def code_problems(cfg: dict) -> list[str]:
    """The frozen record must equal the constants the running code uses (drift in either direction is a failure)."""
    from . import cloud_automation as ca
    from . import wdfw_capture_history as ch
    from . import wdfw_prospective_eval as wp
    f = {k: v["value"] for k, v in cfg["frozen"].items()}
    attestation = json.loads((ROOT / "attestations/2027/20261111T083414941082Z-7450d011-fecdac1d.json").read_text())
    checks = {
        "model sha": (f["model"]["model_sha256"], ca.MODEL_SHA),
        "model sha vs attestation": (f["model"]["model_sha256"], attestation["model_sha256"]),
        "model id vs attestation": (f["model"]["model_id"], attestation["model_id"]),
        "original run vs attestation": (f["model"]["original_run_id"], attestation["run_id"]),
        "original rows vs attestation": (f["model"]["original_forecast_rows"], attestation["record_count"]),
        "horizon (runner)": (f["primary_vintage_rule"]["horizon_local_calendar_days"], ca.HORIZON_DAYS),
        "horizon (evaluator)": (f["primary_vintage_rule"]["horizon_local_calendar_days"], wp.HORIZON),
        "first run day": (f["issuance_window"]["first_run_day"], ca.FIRST_RUN_DAY.isoformat()),
        "last run day": (f["issuance_window"]["last_run_day"], ca.LAST_RUN_DAY.isoformat()),
        "first target day": (cfg["frozen"]["target"]["target_days"]["first"], wp.FIRST_DATE.isoformat()),
        "last target day": (cfg["frozen"]["target"]["target_days"]["last"], wp.LAST_DATE.isoformat()),
        "process until": (f["analysis_window"]["process_until"], wp.LAST_PROCESS_DAY.isoformat()),
        "parser": (f["outcome_source"]["parser_version"], wp.PARSER),
        "evaluation version": (f["outcome_source"]["evaluation_version"], wp.EVALUATION_VERSION),
        "source key": (f["outcome_source"]["source_key"], wp.SOURCE),
        "statuses": (f["observation_statuses"], sorted(wp.STATUSES)),
        "retraction confirmations": (f["retraction_rule"]["consecutive_valid_captures_required"], ch.RETRACTION_CONFIRMATIONS),
        "retraction span hours": (f["retraction_rule"]["minimum_span_hours"], ch.RETRACTION_MIN_SPAN.total_seconds() / 3600),
        "min reference days": (f["retraction_rule"]["min_reference_days"], ch.MIN_REFERENCE_DAYS),
        "min coverage fraction": (f["retraction_rule"]["min_coverage_fraction"], ch.MIN_COVERAGE_FRACTION),
        "target definition": (f["target"], __import__("chrome_ai.shadow_model", fromlist=["TARGET"]).TARGET),
    }
    return [f"{name}: protocol {a!r} != code/attestation {b!r}" for name, (a, b) in checks.items() if a != b]


def decision_problems(cfg: dict) -> list[str]:
    problems, seen = [], set()
    for decision in cfg["owner_decisions"]:
        did = decision["id"]
        if did in seen:
            problems.append(f"{did}: duplicate id")
        seen.add(did)
        options = decision.get("options", [])
        if len(options) < 2:
            problems.append(f"{did}: fewer than two options")
        ids = [o["id"] for o in options]
        if len(set(ids)) != len(ids):
            problems.append(f"{did}: duplicate option ids")
        for o in options:
            bad = FORBIDDEN_OPTION_KEYS & set(o)
            if bad:
                problems.append(f"{did}/{o['id']}: option carries a recommendation field {sorted(bad)}")
            if not o.get("tradeoffs"):
                problems.append(f"{did}/{o['id']}: no stated trade-off (options must be presented neutrally)")
        if decision["status"] == UNRESOLVED:
            if decision["value"] is not None or decision["decided_by"] or decision["decided_at_utc"]:
                problems.append(f"{did}: marked unresolved but carries a value or a decider")
        else:
            if decision["value"] is None or not decision["decided_by"] or not decision["decided_at_utc"] or not decision["decision_commit"]:
                problems.append(f"{did}: resolved without value, decider, time and commit")
            elif not any(decision["value"] == o["id"] or str(decision["value"]).startswith(o["id"] + ":") for o in options):
                problems.append(f"{did}: value is not one of the option ids")
    return problems


def unresolved(cfg: dict) -> list[str]:
    return [d["id"] for d in cfg["owner_decisions"] if d["status"] == UNRESOLVED]


def document_problems(cfg: dict, doc: Path = DOC, root: Path = ROOT) -> list[str]:
    text = doc.read_text(encoding="utf-8")
    problems = []
    for decision in cfg["owner_decisions"]:
        if decision["id"] not in text:
            problems.append(f"document does not mention {decision['id']}")
    for name in cfg["frozen"]:
        if f"`{name}`" not in text:
            problems.append(f"document does not mention frozen item `{name}`")
    for match in CITATION.finditer(text):
        file, start, end = match.group(1), int(match.group(2)), match.group(3)
        path = root / file
        if not path.is_file():
            problems.append(f"document cites missing file {file}")
            continue
        count = len(path.read_text(encoding="utf-8").splitlines())
        if start < 1 or int(end or start) > count or (end and int(end) < start):
            problems.append(f"document cites {file}:{start}{'-' + end if end else ''} outside the file ({count} lines)")
    return problems


def all_problems(cfg: dict | None = None) -> list[str]:
    cfg = cfg or load()
    return source_problems(cfg) + code_problems(cfg) + decision_problems(cfg) + document_problems(cfg)


def seal(cfg: dict | None = None, *, path: Path = CONFIG, seal_path: Path = SEAL) -> dict:
    cfg = cfg or load(path)
    problems = all_problems(cfg)
    if problems:
        raise ProtocolError(f"refusing to seal: {len(problems)} problem(s): {problems[:3]}")
    if unresolved(cfg):
        raise ProtocolError(f"refusing to seal: unresolved owner decisions {unresolved(cfg)}")
    if not cfg.get("preregistered") or cfg.get("status") != "PREREGISTERED":
        raise ProtocolError("refusing to seal: set status to PREREGISTERED and preregistered to true in the same reviewed commit")
    digest = file_sha256(path)
    with Path(seal_path).open("x", encoding="utf-8") as handle:       # never overwrites an existing seal
        handle.write(f"{digest}  {path.name}\n")
    return {"sealed_sha256": digest}


def seal_problems(cfg: dict, path: Path = CONFIG, seal_path: Path = SEAL) -> list[str]:
    """A sealed protocol must still match its seal byte for byte; an unsealed one must not claim to be preregistered."""
    if not Path(seal_path).exists():
        return ["claims to be preregistered but has no seal"] if cfg.get("preregistered") or cfg.get("status") == "PREREGISTERED" else []
    recorded = Path(seal_path).read_text().split()[0]
    return [] if recorded == file_sha256(path) else ["the protocol file changed after it was sealed"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["check", "status", "seal"])
    args = parser.parse_args(argv)
    cfg = load()
    if args.command == "seal":
        try:
            print(json.dumps(seal(cfg), sort_keys=True))
            return 0
        except ProtocolError as exc:
            print(f"scoring protocol: {exc}", file=sys.stderr)
            return 2
    problems = all_problems(cfg) + seal_problems(cfg)
    print(json.dumps({"status": cfg["status"], "preregistered": cfg["preregistered"], "unresolved_decisions": unresolved(cfg),
                      "problems": problems, "sha256": file_sha256()}, indent=1, sort_keys=True))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
