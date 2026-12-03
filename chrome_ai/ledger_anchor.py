"""Weekly hash-only anchors of the 2027 forecast ledger, tamper-evident to someone who controls the forecast database.

The ledger's own hash chain (``shadow_ledger_audit.build_chain``) proves nothing on its own: whoever can rewrite the
database can recompute a consistent chain. An anchor copies the chain head OUTSIDE the database, where the database
administrator has no write access. Each anchor is one small JSON file (hashes, counts, run id and time of the head: no
forecast values, no credentials) committed to a dedicated git branch:

* ``seq`` is contiguous; ``prev_anchor_hash`` chains each anchor to the previous one; ``parent_commit`` records the git
  commit it was written on top of, so a verifier can tell the anchor was committed exactly there;
* verification reads **git objects only** (never the working tree) and requires: linear first-parent history, every
  anchor file added exactly once and never modified, renamed or deleted, in ``seq`` order, with a consistent anchor hash;
* every anchor must still be a prefix of the live ledger chain, so a deleted, re-ordered, back-dated, inserted or edited
  issuance is detected against ALL earlier anchors, not only the latest;
* an optional Ed25519 signature (private key held in a CI secret, never in the database; public key pinned elsewhere) stops
  an attacker with git write access from forging a new anchor, and ``--expect-commit`` lets any witness pin a known
  commit that must remain an ancestor of the branch (detecting a force-pushed rewrite of anchor history).

Limits (also in docs/SHADOW_FORECAST_INTEGRITY.md): git history is only as immutable as the branch protection and the
people with push access; the anchor proves the ledger had that prefix by that time, not that the data was true; the
check is only as fresh as the last anchor; without a pinned public key or witness commit, an attacker who can rewrite
the anchor branch can replace anchors.
"""
from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import shadow_ledger_audit as audit

FORMAT = "chrome-ai-ledger-anchor-record-v1"
DOMAIN = b"chrome-ai-ledger-anchor-record-v1\n"
SIGNATURE_DOMAIN = b"chrome-ai-ledger-anchor-signature-v1\n"
GENESIS = "0" * 64
DEFAULT_PATH = "ledger-anchors"
FILE_RE = re.compile(r"^anchor-(\d{6})\.json$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
SIGNING_KEY_ENV = "CHROME_AI_LEDGER_ANCHOR_SIGNING_KEY"
ENABLED_ENV = "CHROME_AI_LEDGER_ANCHOR_ENABLED"
BODY_KEYS = frozenset({"format", "seq", "created_at_utc", "ledger", "prev_anchor_hash", "parent_commit",
                       "contains_forecast_values", "contains_credentials"})
LEDGER_KEYS = frozenset({"entries", "head_run_id", "head_accepted_at_utc", "head_hash"})
RECORD_KEYS = BODY_KEYS | {"anchor_hash", "signature"}
MAX_ANCHOR_BYTES = 8192


class AnchorError(ValueError):
    pass


def _violation(code: str, detail: str, **extra) -> dict:
    return {"code": code, "detail": detail, **extra}


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def anchor_hash(body: dict) -> str:
    return hashlib.sha256(DOMAIN + canonical(body)).hexdigest()


def anchor_filename(seq: int) -> str:
    return f"anchor-{seq:06d}.json"


# ------------------------------------------------------------------------------------------------ signatures ----

def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.hazmat.primitives import serialization
    except ImportError:                                       # pragma: no cover - cryptography is in requirements-cloud.txt
        raise AnchorError("Signing needs the 'cryptography' package (requirements-cloud.txt).") from None
    return ed25519, serialization


def generate_signing_key() -> tuple[str, str]:
    """Return (private seed b64, public key b64). The seed belongs in a CI secret, the public key in a pinned variable."""
    ed25519, serialization = _ed25519()
    private = ed25519.Ed25519PrivateKey.generate()
    seed = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(seed).decode(), base64.b64encode(public).decode()


def _load_private(seed_b64: str):
    ed25519, _ = _ed25519()
    try:
        seed = base64.b64decode(seed_b64.strip(), validate=True)
        if len(seed) != 32:
            raise ValueError
        return ed25519.Ed25519PrivateKey.from_private_bytes(seed)
    except (ValueError, TypeError):
        raise AnchorError(f"{SIGNING_KEY_ENV} is not a base64 32-byte Ed25519 seed.") from None


def _load_public(public_b64: str):
    ed25519, _ = _ed25519()
    try:
        raw = base64.b64decode(public_b64.strip(), validate=True)
        if len(raw) != 32:
            raise ValueError
        return ed25519.Ed25519PublicKey.from_public_bytes(raw), raw
    except (ValueError, TypeError):
        raise AnchorError("The pinned public key is not a base64 32-byte Ed25519 public key.") from None


def key_id(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:16]


def sign_record(body_hash: str, private_key) -> dict:
    ed25519, serialization = _ed25519()
    public = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    signature = private_key.sign(SIGNATURE_DOMAIN + body_hash.encode())
    return {"alg": "ed25519", "key_id": key_id(public), "signature_b64": base64.b64encode(signature).decode()}


def verify_signature(record: dict, public_b64: str) -> bool:
    public, raw = _load_public(public_b64)
    sig = record.get("signature")
    if not isinstance(sig, dict) or set(sig) != {"alg", "key_id", "signature_b64"} or sig["alg"] != "ed25519":
        return False
    if sig["key_id"] != key_id(raw):
        return False
    try:
        public.verify(base64.b64decode(sig["signature_b64"], validate=True), SIGNATURE_DOMAIN + record["anchor_hash"].encode())
    except Exception:
        return False
    return True


# -------------------------------------------------------------------------------------------------- git access ----

def _git(repo: Path, *args: str, check: bool = True) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in {"GIT_SSL_CAINFO"}}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, timeout=120, check=False)
    if check and done.returncode != 0:
        raise AnchorError(f"git {args[0]} failed: {done.stderr.strip().splitlines()[-1] if done.stderr.strip() else done.returncode}")
    return done.stdout if done.returncode == 0 else ""


def head_commit(repo: Path, ref: str = "HEAD") -> str | None:
    out = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).strip()
    return out if HEX40.fullmatch(out) else None


def read_git_anchors(repo: Path, ref: str, path: str = DEFAULT_PATH) -> tuple[list[dict], list[dict]]:
    """(records in commit order with their commit, violations). Reads git objects only."""
    commit = head_commit(repo, ref)
    if commit is None:
        raise AnchorError(f"The ref {ref!r} does not exist in the anchor repository.")
    violations: list[dict] = []
    records: list[dict] = []
    listing = _git(repo, "rev-list", "--first-parent", "--reverse", "--parents", commit).splitlines()
    seen_files: set[str] = set()
    for line in listing:
        parts = line.split()
        sha, parents = parts[0], parts[1:]
        if len(parents) > 1:
            violations.append(_violation("merge_commit_in_anchor_history", "Anchor history must be linear.", commit=sha))
        changes = _git(repo, "diff-tree", "-r", "--no-commit-id", "--name-status", "--no-renames", "--root", sha, "--", path)
        for change in filter(None, changes.splitlines()):
            status, _, name = change.partition("\t")
            base = name[len(path) + 1:] if name.startswith(path + "/") else name
            if status != "A" or not FILE_RE.fullmatch(base) or "/" in base:
                violations.append(_violation(
                    "anchor_file_modified_or_deleted" if status != "A" else "unexpected_file_in_anchor_directory",
                    f"{status} {name} in commit {sha[:12]}: anchor files may only be added, once, with a canonical name.",
                    commit=sha, file=name))
                continue
            if name in seen_files:
                violations.append(_violation("anchor_file_added_twice", f"{name} was added again in {sha[:12]}.", commit=sha, file=name))
                continue
            seen_files.add(name)
            blob = _git(repo, "cat-file", "blob", f"{sha}:{name}", check=False)
            records.append({"commit": sha, "parent": parents[0] if parents else None, "file": base, "raw": blob})
    final = set(_git(repo, "ls-tree", "-r", "--name-only", commit, "--", path).splitlines())
    for missing in sorted(seen_files - final):
        violations.append(_violation("anchor_file_missing_at_head", f"{missing} was committed but is absent at {ref}.", file=missing))
    for extra in sorted(final - seen_files):
        violations.append(_violation("anchor_file_not_in_history", f"{extra} exists at {ref} without an adding commit.", file=extra))
    return records, violations


# ------------------------------------------------------------------------------------------------ verification ----

def _parse_record(raw: str, filename: str) -> tuple[dict | None, list[dict]]:
    bad = lambda detail: (None, [_violation("anchor_record_invalid", f"{filename}: {detail}", file=filename)])
    if len(raw.encode()) > MAX_ANCHOR_BYTES:
        return bad("record is too large")
    try:
        record = json.loads(raw)
    except ValueError:
        return bad("not JSON")
    if not isinstance(record, dict) or not (BODY_KEYS | {"anchor_hash"}) <= set(record) <= RECORD_KEYS:
        return bad("unexpected fields")
    ledger = record["ledger"]
    ok = (record["format"] == FORMAT and isinstance(record["seq"], int) and not isinstance(record["seq"], bool) and record["seq"] >= 1
          and isinstance(ledger, dict) and set(ledger) == LEDGER_KEYS
          and isinstance(ledger["entries"], int) and not isinstance(ledger["entries"], bool) and ledger["entries"] >= 0
          and isinstance(ledger["head_hash"], str) and HEX64.fullmatch(ledger["head_hash"])
          and isinstance(record["prev_anchor_hash"], str) and HEX64.fullmatch(record["prev_anchor_hash"])
          and (record["parent_commit"] is None or (isinstance(record["parent_commit"], str) and HEX40.fullmatch(record["parent_commit"])))
          and isinstance(record["anchor_hash"], str) and HEX64.fullmatch(record["anchor_hash"])
          and record["contains_forecast_values"] is False and record["contains_credentials"] is False)
    if not ok:
        return bad("malformed field")
    try:
        datetime.fromisoformat(record["created_at_utc"])
    except (TypeError, ValueError):
        return bad("bad created_at_utc")
    return record, []


def verify_anchors(repo: Path, *, ref: str = "HEAD", path: str = DEFAULT_PATH, chain: list[dict] | None = None,
                   public_key_b64: str | None = None, expect_commit: str | None = None) -> dict:
    """Full verification. ``chain`` (the live ledger chain) is optional; the anchor-only checks need no database."""
    entries, violations = read_git_anchors(repo, ref, path)
    records, previous, previous_parent_commit = [], None, None
    for index, entry in enumerate(entries):
        record, bad = _parse_record(entry["raw"], entry["file"])
        violations += bad
        if record is None:
            continue
        name_seq = int(FILE_RE.fullmatch(entry["file"]).group(1))
        body = {k: record[k] for k in BODY_KEYS}
        if record["anchor_hash"] != anchor_hash(body):
            violations.append(_violation("anchor_hash_mismatch", f"{entry['file']}: contents do not match their anchor hash.", file=entry["file"]))
        if record["seq"] != name_seq:
            violations.append(_violation("anchor_seq_filename_mismatch", f"{entry['file']}: seq {record['seq']} does not match the file name.", file=entry["file"]))
        expected_seq = (previous["seq"] + 1) if previous else 1
        if record["seq"] != expected_seq:
            violations.append(_violation("anchor_sequence_gap_or_reorder", f"{entry['file']}: expected seq {expected_seq}, found {record['seq']} (deleted, reordered or inserted anchor).", file=entry["file"]))
        expected_prev = previous["anchor_hash"] if previous else GENESIS
        if record["prev_anchor_hash"] != expected_prev:
            violations.append(_violation("anchor_chain_broken", f"{entry['file']}: prev_anchor_hash does not match the previous anchor.", file=entry["file"]))
        if record["parent_commit"] != entry["parent"]:
            violations.append(_violation("anchor_parent_commit_mismatch", f"{entry['file']}: records parent {record['parent_commit']} but was committed on {entry['parent']}.", file=entry["file"]))
        if previous:
            if record["ledger"]["entries"] < previous["ledger"]["entries"]:
                violations.append(_violation("anchored_history_shrank", f"{entry['file']}: fewer ledger entries than the previous anchor.", file=entry["file"]))
            elif record["ledger"]["entries"] == previous["ledger"]["entries"] and record["ledger"]["head_hash"] != previous["ledger"]["head_hash"]:
                violations.append(_violation("anchored_head_changed_without_growth", f"{entry['file']}: same entry count, different head.", file=entry["file"]))
            if datetime.fromisoformat(record["created_at_utc"]) < datetime.fromisoformat(previous["created_at_utc"]):
                violations.append(_violation("anchor_time_went_backwards", f"{entry['file']}: created before the previous anchor.", file=entry["file"]))
        if public_key_b64 is not None and not verify_signature(record, public_key_b64):
            violations.append(_violation("anchor_signature_invalid_or_missing", f"{entry['file']}: no valid signature from the pinned key.", file=entry["file"]))
        if chain is not None:
            n = record["ledger"]["entries"]
            if len(chain) < n:
                violations.append(_violation("history_deleted_since_anchor", f"{entry['file']} anchored {n} issuances; the ledger has {len(chain)}.", file=entry["file"]))
            elif (chain[n - 1]["entry_hash"] if n else audit.GENESIS) != record["ledger"]["head_hash"]:
                violations.append(_violation("history_rewritten_since_anchor", f"{entry['file']}: the first {n} issuances no longer hash to the anchored head (altered, inserted, removed, re-ordered or back-dated).", file=entry["file"]))
        records.append(record)
        previous = record
    head = head_commit(repo, ref)
    if expect_commit is not None:
        if not HEX40.fullmatch(expect_commit):
            raise AnchorError("--expect-commit must be a full 40-character commit hash.")
        witness = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", expect_commit, head or ""],
                                 capture_output=True, text=True, check=False)
        if witness.returncode != 0:
            violations.append(_violation("witness_commit_not_in_history", f"The pinned witness commit {expect_commit[:12]} is not an ancestor of {ref}: anchor history was rewritten or replaced."))
    return {"status": "pass" if not violations else "fail", "anchors": len(records), "head_commit": head,
            "latest": ({"seq": records[-1]["seq"], "entries": records[-1]["ledger"]["entries"], "created_at_utc": records[-1]["created_at_utc"]} if records else None),
            "signature_checked": public_key_b64 is not None, "ledger_checked": chain is not None,
            "witness_checked": expect_commit is not None, "violations": violations, "forecast_values_printed": False}


# ---------------------------------------------------------------------------------------------------- creation ----

def build_record(*, seq: int, now: datetime, ledger_doc: dict, prev_anchor_hash: str, parent_commit: str | None,
                 private_key=None) -> dict:
    body = {"format": FORMAT, "seq": seq, "created_at_utc": now.astimezone(timezone.utc).isoformat(),
            "ledger": {k: ledger_doc[k] for k in LEDGER_KEYS}, "prev_anchor_hash": prev_anchor_hash,
            "parent_commit": parent_commit, "contains_forecast_values": False, "contains_credentials": False}
    record = {**body, "anchor_hash": anchor_hash(body)}
    if private_key is not None:
        record["signature"] = sign_record(record["anchor_hash"], private_key)
    return record


def create_anchor(snapshot: audit.LedgerSnapshot, *, as_of: date, repo: Path, now: datetime | None = None,
                  path: str = DEFAULT_PATH, ref: str = "HEAD", signing_seed_b64: str | None = None,
                  public_key_b64: str | None = None, model_sha: str | None = None) -> dict:
    """Write the next anchor file (never overwrites, never commits). Refuses unless the ledger audit passes and
    every existing anchor still verifies against the live ledger. The workflow commits and pushes it afterwards."""
    now = now or datetime.now(timezone.utc)
    report = audit.audit(snapshot, as_of=as_of, model_sha=model_sha)
    if report["status"] != "pass":
        raise AnchorError(f"Refusing to anchor: the ledger audit failed ({len(report['violations'])} violation(s)).")
    chain = audit.build_chain(snapshot)
    parent = head_commit(repo, ref)
    existing = []
    if parent is not None:
        existing = verify_anchors(repo, ref=ref, path=path, chain=chain, public_key_b64=public_key_b64)
        if existing["status"] != "pass":
            raise AnchorError(f"Refusing to anchor: existing anchors do not verify ({len(existing['violations'])} violation(s)).")
    entries, _ = read_git_anchors(repo, ref, path) if parent else ([], [])
    last = json.loads(entries[-1]["raw"]) if entries else None
    private = _load_private(signing_seed_b64) if signing_seed_b64 else None
    if public_key_b64 and private is None:
        raise AnchorError("A pinned public key was supplied but no signing key: anchors would be unsigned.")
    if private is not None and public_key_b64:
        _, raw = _load_public(public_key_b64)
        if sign_record("0" * 64, private)["key_id"] != key_id(raw):
            raise AnchorError("The signing key does not match the pinned public key.")
    record = build_record(seq=(last["seq"] + 1) if last else 1, now=now, ledger_doc=audit.anchor_document(chain),
                          prev_anchor_hash=last["anchor_hash"] if last else GENESIS, parent_commit=parent, private_key=private)
    directory = repo / path
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / anchor_filename(record["seq"])
    with target.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return {"file": str(target.relative_to(repo)), "seq": record["seq"], "entries": record["ledger"]["entries"],
            "anchor_hash": record["anchor_hash"], "signed": private is not None, "parent_commit": parent}


def activation_state(env) -> tuple[bool, str]:
    value = (env.get(ENABLED_ENV) or "").strip().lower()
    if value == "true":
        return True, "anchoring enabled"
    return False, (f"Ledger anchoring is inactive: set the repository variable {ENABLED_ENV}=true after the principal approves "
                   "(docs/SHADOW_FORECAST_INTEGRITY.md, 'Activation').")


# ------------------------------------------------------------------------------------------------------- CLI ----

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="write the next anchor file from a verified backup (does not commit)")
    create.add_argument("--backup-dir", type=Path, required=True)
    create.add_argument("--repo", type=Path, required=True, help="checkout of the anchor branch")
    create.add_argument("--path", default=DEFAULT_PATH)
    create.add_argument("--as-of", type=date.fromisoformat, default=None)
    create.add_argument("--public-key", default=os.environ.get("CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY"),
                        help="pinned base64 public key; anchors must then be signed with the matching key from " + SIGNING_KEY_ENV)
    verify = sub.add_parser("verify", help="verify the anchor branch from git objects (and, with --backup-dir, the live ledger)")
    verify.add_argument("--repo", type=Path, required=True)
    verify.add_argument("--ref", default="HEAD")
    verify.add_argument("--path", default=DEFAULT_PATH)
    verify.add_argument("--backup-dir", type=Path)
    verify.add_argument("--public-key", default=os.environ.get("CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY"))
    verify.add_argument("--expect-commit", default=os.environ.get("CHROME_AI_LEDGER_ANCHOR_WITNESS_COMMIT") or None)
    genkey = sub.add_parser("generate-signing-key", help="write a new Ed25519 seed to a 0600 file; prints only the PUBLIC key")
    genkey.add_argument("--out", type=Path, required=True)
    sub.add_parser("guard", help="print whether anchoring is enabled; for workflows (exit 0 either way)")
    args = parser.parse_args(argv)

    if args.command == "guard":
        active, message = activation_state(os.environ)
        print(message, file=sys.stderr if not active else sys.stdout)
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a", encoding="utf-8") as handle:
                handle.write(f"activated={'true' if active else 'false'}\n")
        return 0
    if args.command == "generate-signing-key":
        seed, public = generate_signing_key()
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(seed + "\n")
        print(json.dumps({"public_key_b64": public, "key_id": key_id(base64.b64decode(public)), "private_key_file": str(args.out)}))
        return 0
    try:
        if args.command == "create":
            snapshot = audit.load_backup(args.backup_dir)
            as_of = args.as_of or datetime.now(timezone.utc).astimezone(audit.LOCAL_TZ).date()
            result = create_anchor(snapshot, as_of=as_of, repo=args.repo, path=args.path,
                                   signing_seed_b64=os.environ.get(SIGNING_KEY_ENV) or None, public_key_b64=args.public_key or None)
            print(json.dumps(result, sort_keys=True))
            return 0
        chain = audit.build_chain(audit.load_backup(args.backup_dir)) if args.backup_dir else None
        report = verify_anchors(args.repo, ref=args.ref, path=args.path, chain=chain,
                                public_key_b64=args.public_key or None, expect_commit=args.expect_commit)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "pass" else 1
    except AnchorError as exc:
        print(f"ledger anchor: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
