"""Offsite copies of the anchors, through PR #17's hardened aws wrapper (a local directory plays the bucket).

Skipped automatically in a checkout that does not contain the offsite backup module (pull request #17).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import subprocess

import pytest

from chrome_ai import ledger_anchor as la
from chrome_ai import ledger_anchor_offsite as lo
from test_ledger_anchor import WEEK0, anchor, git, new_repo, prefix, world  # noqa: F401  (fixtures)

from integration_gate import require_module  # noqa: E402

require_module("cryptography")
ob = require_module("chrome_ai.offsite_backup", "PR #17 (offsite backups) is not in this checkout")

NOW = datetime(2027, 8, 10, tzinfo=timezone.utc)


class FakeAws:
    def __init__(self, root: Path, *, corrupt_on_upload=False):
        self.root, self.calls, self.corrupt = root, [], corrupt_on_upload

    def location(self, uri: str) -> Path:
        assert uri.startswith("s3://bucket-for-tests/")
        return self.root / uri.removeprefix("s3://bucket-for-tests/")

    def __call__(self, command, env=None):
        self.calls.append(list(command))
        assert command[0] == "aws"
        if command[1:3] == ["s3", "cp"]:
            src, dst = command[3], command[4]
            if dst.startswith("s3://"):
                target = self.location(dst)
                target.parent.mkdir(parents=True, exist_ok=True)
                data = Path(src).read_bytes()
                target.write_bytes(data[:-1] + b"?" if self.corrupt else data)
            else:
                source = self.location(src)
                if not source.is_file():
                    return subprocess.CompletedProcess(command, 1, "", "An error occurred (NoSuchKey)")
                Path(dst).write_bytes(source.read_bytes())
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:3] == ["s3api", "list-objects-v2"]:
            wanted = command[command.index("--prefix") + 1]
            contents = [{"Key": str(p.relative_to(self.root)), "LastModified": NOW.isoformat().replace("+00:00", "Z"), "Size": p.stat().st_size}
                        for p in sorted(self.root.rglob("*")) if p.is_file() and str(p.relative_to(self.root)).startswith(wanted)]
            return subprocess.CompletedProcess(command, 0, json.dumps({"Contents": contents}), "")
        raise AssertionError(f"unexpected aws command {command[:4]}")


@pytest.fixture()
def cfg():
    return ob.S3Config("bucket-for-tests", prefix=lo.OBJECT_PREFIX)


@pytest.fixture()
def repo(world, tmp_path):  # noqa: F811
    repo = new_repo(tmp_path)
    anchor(world, repo, 10, 0)
    anchor(world, repo, 20, 1)
    return repo


def files(repo):
    return sorted((repo / "ledger-anchors").iterdir())


def test_anchors_upload_once_under_their_own_prefix_and_read_back(repo, cfg, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    assert [lo.put_anchor(f, cfg, aws) for f in files(repo)] == ["uploaded", "uploaded"]
    assert sorted(p.name for p in (tmp_path / "bucket" / "chrome-ai" / "ledger-anchors").iterdir()) == ["anchor-000001.json", "anchor-000002.json"]
    assert not (tmp_path / "bucket" / "chrome-ai" / "appdata-backups").exists()
    assert [lo.put_anchor(f, cfg, aws) for f in files(repo)] == ["already_present", "already_present"]


def test_only_allow_listed_put_get_list_commands_are_ever_issued(repo, cfg, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    lo.put_anchor(files(repo)[0], cfg, aws)
    verbs = {tuple(c[1:3]) for c in aws.calls}
    assert verbs <= {("s3", "cp"), ("s3api", "list-objects-v2")}
    assert not any(part in ("rm", "delete-object", "put-object-lock-configuration") for c in aws.calls for part in c)


def test_an_existing_object_with_different_bytes_is_never_overwritten(repo, cfg, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    target = tmp_path / "bucket" / "chrome-ai" / "ledger-anchors" / "anchor-000001.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"forged anchor")
    with pytest.raises(lo.AnchorOffsiteError, match="DIFFERENT bytes"):
        lo.put_anchor(files(repo)[0], cfg, aws)
    assert target.read_bytes() == b"forged anchor"
    assert not any(c[1:3] == ["s3", "cp"] and c[4].startswith("s3://") for c in aws.calls)


def test_a_corrupted_upload_is_detected_by_the_read_back(repo, cfg, tmp_path):
    with pytest.raises(lo.AnchorOffsiteError, match="read back|not fully present"):
        lo.put_anchor(files(repo)[0], cfg, FakeAws(tmp_path / "bucket", corrupt_on_upload=True))


def test_only_valid_anchor_records_are_uploaded(cfg, tmp_path):
    bogus = tmp_path / "anchor-000001.json"
    bogus.write_text('{"format":"x"}')
    with pytest.raises(lo.AnchorOffsiteError, match="not a valid anchor"):
        lo.put_anchor(bogus, cfg, FakeAws(tmp_path / "bucket"))
    wrong = tmp_path / "notes.json"
    wrong.write_text("{}")
    with pytest.raises(lo.AnchorOffsiteError, match="not an anchor file name"):
        lo.put_anchor(wrong, cfg, FakeAws(tmp_path / "bucket"))


def test_verify_reports_missing_conflicting_and_unexpected_offsite_objects(repo, cfg, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    assert lo.verify_offsite(repo, cfg, aws)["violations"] == [{"code": "offsite_anchor_missing", "file": "anchor-000001.json"},
                                                              {"code": "offsite_anchor_missing", "file": "anchor-000002.json"}]
    for f in files(repo):
        lo.put_anchor(f, cfg, aws)
    assert lo.verify_offsite(repo, cfg, aws)["status"] == "pass"
    folder = tmp_path / "bucket" / "chrome-ai" / "ledger-anchors"
    (folder / "anchor-000002.json").write_bytes(b"changed")
    (folder / "anchor-000009.json").write_bytes(b"{}")
    codes = {(v["code"], v["file"]) for v in lo.verify_offsite(repo, cfg, aws)["violations"]}
    assert codes == {("offsite_anchor_differs_from_git", "anchor-000002.json"), ("offsite_anchor_not_in_git", "anchor-000009.json")}


def test_configuration_is_explicit_and_endpoint_stays_off_the_command_line(repo, tmp_path, monkeypatch):
    with pytest.raises(lo.AnchorOffsiteError, match="not configured"):
        lo.config_from_env({})
    cfg = lo.config_from_env({ob.BUCKET_ENV: "bucket-for-tests", ob.ENDPOINT_ENV: "https://s3.example.invalid"})
    assert cfg.prefix == lo.OBJECT_PREFIX != ob.OBJECT_PREFIX
    with pytest.raises(lo.AnchorOffsiteError):
        lo.config_from_env({ob.BUCKET_ENV: "bucket-for-tests", ob.ENDPOINT_ENV: "http://169.254.169.254"})
    aws = FakeAws(tmp_path / "bucket")
    lo.put_anchor(files(repo)[0], cfg, aws)
    assert not any("example.invalid" in part for c in aws.calls for part in c)


def test_without_the_offsite_module_every_operation_fails_with_a_clear_message(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(lo.importlib, "import_module", lambda name: (_ for _ in ()).throw(ImportError(name)))
    with pytest.raises(lo.AnchorOffsiteError, match="pull request #17"):
        lo.config_from_env({"CHROME_AI_OFFSITE_S3_BUCKET": "bucket-for-tests"})
    assert lo.main(["put", str(tmp_path / "anchor-000001.json")]) == 2
    assert "pull request #17" in capsys.readouterr().err
