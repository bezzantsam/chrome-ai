"""Optional second, independent copy of the ledger anchors in PR #17's Object-Lock offsite bucket.

This module deliberately reuses the offsite backup module's hardened ``aws`` wrapper (allow-listed verbs: put/get/list
only, endpoint kept off the command line, provider text never echoed, bounded retries) instead of copying it, and it
uses a DIFFERENT prefix (``chrome-ai/ledger-anchors/``) so anchor objects can never be mistaken for backup bundles.
Put-only and fail-closed: an anchor object is written once, read back and compared byte for byte; an existing object
with different bytes is a tamper signal and is never overwritten. Nothing here can delete or change retention.

It needs ``chrome_ai.offsite_backup`` (pull request #17). Without it every operation fails with a clear message; the
git-based anchors in ``ledger_anchor`` work either way. Storage stays inactive until the principal provisions the
bucket and sets the offsite secrets (docs/SHADOW_FORECAST_INTEGRITY.md, 'Activation').
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile

from . import ledger_anchor as la

OBJECT_PREFIX = "chrome-ai/ledger-anchors/"


class AnchorOffsiteError(RuntimeError):
    pass


def _offsite():
    try:
        return importlib.import_module("chrome_ai.offsite_backup")
    except ImportError:
        raise AnchorOffsiteError("The offsite backup module (pull request #17) is not present in this checkout; "
                                 "offsite anchor copies are unavailable. Git-based anchors are unaffected.") from None


def config_from_env(env):
    off = _offsite()
    missing = [n for n in (off.BUCKET_ENV,) if not (env.get(n) or "").strip()]
    if missing:
        raise AnchorOffsiteError(f"Offsite anchor copies are not configured: {', '.join(missing)} is empty. "
                                 "Nothing was uploaded; the principal must provision the bucket first.")
    try:
        return off.S3Config(env[off.BUCKET_ENV].strip(), (env.get(off.ENDPOINT_ENV) or "").strip() or None,
                            prefix=OBJECT_PREFIX, allow_loopback_http=env.get(off.LOOPBACK_TEST_ENV) == "1")
    except off.OffsiteBackupError as exc:
        raise AnchorOffsiteError(str(exc)) from None


def _fetch(cfg, runner, name: str, work: Path) -> bytes:
    off = _offsite()
    target = work / name
    off._aws(cfg, runner, "s3", "cp", cfg.uri(name), str(target), "--only-show-errors", "--no-progress")
    return target.read_bytes() if target.is_file() else b""


def _check_file(path: Path) -> bytes:
    if not la.FILE_RE.fullmatch(path.name):
        raise AnchorOffsiteError(f"{path.name} is not an anchor file name.")
    data = path.read_bytes()
    record, bad = la._parse_record(data.decode("utf-8", "replace"), path.name)
    if bad or record is None or record["anchor_hash"] != la.anchor_hash({k: record[k] for k in la.BODY_KEYS}):
        raise AnchorOffsiteError(f"{path.name} is not a valid anchor record; refusing to upload it.")
    return data


def put_anchor(path: Path, cfg, runner) -> str:
    """Write one anchor object once. Returns 'uploaded' or 'already_present' (identical bytes)."""
    off = _offsite()
    data = _check_file(Path(path))
    name = Path(path).name
    with tempfile.TemporaryDirectory(prefix="anchor-offsite-") as tmp:
        work = Path(tmp)
        existing = off.list_objects(cfg, runner)
        if name in existing:
            if _fetch(cfg, runner, name, work) == data:
                return "already_present"
            raise AnchorOffsiteError(f"{name} already exists offsite with DIFFERENT bytes. It was not overwritten: "
                                     "treat this as a possible tampering or fork and investigate.")
        off._aws(cfg, runner, "s3", "cp", str(path), cfg.uri(name), "--only-show-errors", "--no-progress")
        listed = off.list_objects(cfg, runner).get(name)
        if listed is None or listed["size"] != len(data):
            raise AnchorOffsiteError(f"{name} is not fully present offsite after upload; re-run.")
        if _fetch(cfg, runner, name, work) != data:
            raise AnchorOffsiteError(f"{name} read back with different bytes after upload.")
    return "uploaded"


def verify_offsite(repo: Path, cfg, runner, *, ref: str = "HEAD", path: str = la.DEFAULT_PATH) -> dict:
    """Compare the git anchors with the offsite copies: missing, conflicting and unexpected objects are reported."""
    off = _offsite()
    entries, _ = la.read_git_anchors(repo, ref, path)
    listed = off.list_objects(cfg, runner)
    violations = []
    with tempfile.TemporaryDirectory(prefix="anchor-offsite-") as tmp:
        for entry in entries:
            name = entry["file"]
            if name not in listed:
                violations.append({"code": "offsite_anchor_missing", "file": name})
            elif _fetch(cfg, runner, name, Path(tmp)) != entry["raw"].encode():
                violations.append({"code": "offsite_anchor_differs_from_git", "file": name})
    known = {e["file"] for e in entries}
    violations += [{"code": "offsite_anchor_not_in_git", "file": n} for n in sorted(set(listed) - known)]
    return {"status": "pass" if not violations else "fail", "git_anchors": len(entries), "offsite_objects": len(listed),
            "violations": violations}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    put = sub.add_parser("put", help="upload anchor files once (read back and compared)")
    put.add_argument("files", nargs="+", type=Path)
    check = sub.add_parser("verify", help="compare git anchors with the offsite copies")
    check.add_argument("--repo", type=Path, required=True)
    check.add_argument("--ref", default="HEAD")
    args = parser.parse_args(argv)
    try:
        off = _offsite()
        cfg = config_from_env(os.environ)
        if args.command == "put":
            print(json.dumps({f.name: put_anchor(f, cfg, off.subprocess_runner) for f in args.files}, sort_keys=True))
            return 0
        report = verify_offsite(args.repo, cfg, off.subprocess_runner, ref=args.ref)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "pass" else 1
    except (AnchorOffsiteError, la.AnchorError) as exc:
        print(f"ledger anchor offsite: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if exc.__class__.__name__ == "OffsiteBackupError":
            print(f"ledger anchor offsite: {exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())
