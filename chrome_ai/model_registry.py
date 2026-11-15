"""Species / water / model registry: the typed foundation for future Oregon and Washington salmon and steelhead models.

Read-only data plus validation. It adds no model, trains nothing and approves nothing. A registry entry either describes a model
that really exists (frozen hash, target, evidence level) or is explicitly ``planned`` with ``model = null``; a planned entry can
never carry a model hash, and the single existing entry must agree with the frozen 2027 model constant.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .cloud_automation import MODEL_SHA

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "infra/registry/model_registry.json"
FORMAT = "chrome-ai-model-registry-v1"
SPECIES = ("chinook", "coho", "steelhead", "chum", "sockeye", "pink")
JURISDICTIONS = ("WA", "OR")
STATUSES = ("planned", "research_only", "frozen_shadow")
SHA = re.compile(r"^[0-9a-f]{64}$")
ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ENTRY_KEYS = {"registry_id", "species", "water", "jurisdictions", "status", "model", "evidence_level", "official_sources"}
MODEL_KEYS = {"model_id", "model_sha256", "target"}


class RegistryError(ValueError):
    pass


def validate_entries(entries: list[dict]) -> list[dict]:
    """Return the entries when valid; raise RegistryError naming the first problem."""
    if not isinstance(entries, list):
        raise RegistryError("entries must be a list")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            raise RegistryError(f"entry keys must be exactly {sorted(ENTRY_KEYS)}")
        rid = entry["registry_id"]
        if not isinstance(rid, str) or not ID.fullmatch(rid) or rid in seen:
            raise RegistryError(f"registry_id {rid!r} is invalid or duplicated")
        seen.add(rid)
        if entry["species"] not in SPECIES:
            raise RegistryError(f"{rid}: unknown species {entry['species']!r}")
        if (not isinstance(entry["jurisdictions"], list) or not entry["jurisdictions"]
                or any(j not in JURISDICTIONS for j in entry["jurisdictions"])):
            raise RegistryError(f"{rid}: jurisdictions must be a non-empty list of {JURISDICTIONS}")
        if entry["status"] not in STATUSES:
            raise RegistryError(f"{rid}: unknown status {entry['status']!r}")
        if not isinstance(entry["water"], str) or not entry["water"].strip():
            raise RegistryError(f"{rid}: water is required")
        if not isinstance(entry["official_sources"], list) or not all(isinstance(s, str) for s in entry["official_sources"]):
            raise RegistryError(f"{rid}: official_sources must be a list of source keys")
        model = entry["model"]
        if entry["status"] == "planned":
            if model is not None:
                raise RegistryError(f"{rid}: a planned entry cannot reference a model")
            continue
        if not isinstance(model, dict) or set(model) != MODEL_KEYS or not SHA.fullmatch(str(model["model_sha256"])):
            raise RegistryError(f"{rid}: a {entry['status']} entry needs a model with id, 64-hex sha256 and target")
        if not isinstance(entry["evidence_level"], str) or not entry["evidence_level"]:
            raise RegistryError(f"{rid}: evidence_level is required for an existing model")
        if rid == "wa-or-columbia-buoy10-chinook" and model["model_sha256"] != MODEL_SHA:
            raise RegistryError(f"{rid}: model hash differs from the frozen 2027 model")
    return entries


def load(path: Path = REGISTRY) -> dict:
    raw = Path(path).read_bytes()
    doc = json.loads(raw)
    if doc.get("format") != FORMAT:
        raise RegistryError("unknown registry format")
    validate_entries(doc.get("entries"))
    return {"format": FORMAT, "entries": doc["entries"], "source_sha256": hashlib.sha256(raw).hexdigest()}
