"""Weekly hash-only ledger anchors: tamper evidence against someone who can rewrite the forecast database.

Real git repositories (temporary), synthetic future ledgers built by the production issuance code. No network.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import pytest

from chrome_ai import ledger_anchor as la
from chrome_ai import shadow_ledger_audit as audit
from shadow_ledger_world import World
from test_shadow_ledger_audit import _write_bundle

from integration_gate import require_module  # noqa: E402

require_module("cryptography")

UTC = timezone.utc
WEEK0 = datetime(2027, 8, 2, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return World(tmp_path_factory.mktemp("anchor-world"))


def other_world(tmp_path: Path, name: str) -> World:
    folder = tmp_path / name
    folder.mkdir()
    return World(folder, hour=15)          # same model and calendar, different server acceptance times


def prefix(world, k: int) -> audit.LedgerSnapshot:
    """The ledger as it was when only its first k issuances existed."""
    snap = world.copy_snapshot()
    order = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))[:k]
    keep = {r["run_id"] for r in order}
    snap.issuances = [r for r in snap.issuances if r["run_id"] in keep]
    snap.predictions = [r for r in snap.predictions if r["run_id"] in keep]
    return snap


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                          capture_output=True, text=True, env=env, check=True)
    return done.stdout.strip()


def new_repo(tmp_path: Path, name="anchors") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "ledger-anchors")
    (repo / "README.md").write_text("ledger anchors\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def anchor(world, repo, k, week, **kw) -> dict:
    result = la.create_anchor(prefix(world, k), as_of=date(2027, 9, 5), repo=repo, now=WEEK0 + timedelta(weeks=week),
                              model_sha=world.model_sha, **kw)
    git(repo, "add", result["file"])
    git(repo, "commit", "-q", "-m", f"anchor {result['seq']}")
    return result


@pytest.fixture()
def repo3(world, tmp_path):
    repo = new_repo(tmp_path)
    for week, k in enumerate((10, 20, 31)):
        anchor(world, repo, k, week)
    return repo


def codes(report):
    return {v["code"] for v in report["violations"]}


def verify(repo, world=None, snapshot=None, **kw):
    snap = snapshot if snapshot is not None else (world.snapshot if world is not None else None)
    chain = audit.build_chain(snap) if snap is not None else None
    return la.verify_anchors(repo, chain=chain, **kw)


# ---------------------------------------------------------------------------------------------- happy path ----

def test_weekly_anchors_chain_to_each_other_and_to_the_previous_commit(world, repo3):
    report = verify(repo3, world)
    assert report["status"] == "pass" and report["anchors"] == 3 and report["ledger_checked"] is True
    records = [json.loads((repo3 / "ledger-anchors" / f"anchor-00000{n}.json").read_text()) for n in (1, 2, 3)]
    assert [r["seq"] for r in records] == [1, 2, 3] and [r["ledger"]["entries"] for r in records] == [10, 20, 31]
    assert records[0]["prev_anchor_hash"] == la.GENESIS
    assert records[1]["prev_anchor_hash"] == records[0]["anchor_hash"] and records[2]["prev_anchor_hash"] == records[1]["anchor_hash"]
    commits = git(repo3, "rev-list", "--first-parent", "--reverse", "HEAD").splitlines()
    assert [r["parent_commit"] for r in records] == commits[:3] and len(commits) == 4
    assert records[2]["ledger"]["head_hash"] == audit.build_chain(world.snapshot)[-1]["entry_hash"]


def test_anchors_are_hash_only(world, repo3):
    text = "".join(p.read_text() for p in (repo3 / "ledger-anchors").iterdir())
    assert not re.search(r"\d\.\d{5,}", text)
    for forbidden in ("predicted", "cpue", "tide", "password", "secret", "token", "key"):
        assert forbidden not in text.lower().replace("anchor_hash", "")
    assert all(json.loads(p.read_text())["contains_forecast_values"] is False for p in (repo3 / "ledger-anchors").iterdir())


def test_an_anchor_without_new_issuances_is_allowed_and_proves_liveness(world, repo3):
    result = anchor(world, repo3, 31, 3)
    assert result["seq"] == 4 and verify(repo3, world)["status"] == "pass"


def test_anchor_only_verification_needs_no_database(repo3):
    report = la.verify_anchors(repo3)
    assert report["status"] == "pass" and report["ledger_checked"] is False and report["latest"]["entries"] == 31


def test_verification_reads_git_objects_not_the_working_tree(world, repo3):
    (repo3 / "ledger-anchors" / "anchor-000002.json").write_text("{}")          # uncommitted tampering
    (repo3 / "ledger-anchors" / "anchor-000001.json").unlink()
    assert verify(repo3, world)["status"] == "pass"


def test_the_first_anchor_can_be_the_root_commit(world, tmp_path):
    repo = tmp_path / "bare-start"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "ledger-anchors")
    result = la.create_anchor(prefix(world, 5), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha)
    git(repo, "add", result["file"])
    git(repo, "commit", "-q", "-m", "first")
    assert result["parent_commit"] is None and verify(repo, world, snapshot=prefix(world, 5))["status"] == "pass"


# ----------------------------------------------- the forecast database is tampered with after anchoring ----

def test_an_edited_stored_prediction_is_detected_against_every_anchor(world, repo3):
    snap = world.copy_snapshot()
    snap.predictions[3]["predicted_retained_chinook_cpue"] += 0.25               # inside the first anchored 10 issuances
    report = verify(repo3, snapshot=snap)
    assert report["status"] == "fail"
    assert [v["file"] for v in report["violations"] if v["code"] == "history_rewritten_since_anchor"] == [
        "anchor-000001.json", "anchor-000002.json", "anchor-000003.json"]


def test_a_deleted_issuance_is_detected(world, repo3):
    snap = world.copy_snapshot()
    gone = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))[30]
    snap.issuances = [r for r in snap.issuances if r is not gone]
    snap.predictions = [r for r in snap.predictions if r["run_id"] != gone["run_id"]]
    assert "history_deleted_since_anchor" in codes(verify(repo3, snapshot=snap))


def test_a_deleted_early_issuance_is_detected_even_after_the_ledger_grew_back_to_the_same_size(world, repo3):
    snap = world.copy_snapshot()
    ordered = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))
    gone = ordered[2]
    snap.issuances = [r for r in snap.issuances if r is not gone]
    snap.predictions = [r for r in snap.predictions if r["run_id"] != gone["run_id"]]
    clone = deepcopy(ordered[-1]); clone["run_id"] = "z-fresh"; clone["accepted_at_utc"] = ordered[-1]["accepted_at_utc"] + timedelta(hours=1)
    snap.issuances.append(clone)
    snap.predictions += [dict(p, run_id="z-fresh") for p in world.snapshot.predictions if p["run_id"] == ordered[-1]["run_id"]]
    assert len(snap.issuances) == 31 and "history_rewritten_since_anchor" in codes(verify(repo3, snapshot=snap))


def test_a_reordered_ledger_is_detected(world, repo3):
    snap = world.copy_snapshot()
    ordered = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))
    a, b = ordered[4], ordered[5]
    a["accepted_at_utc"], b["accepted_at_utc"] = b["accepted_at_utc"], a["accepted_at_utc"]
    assert "history_rewritten_since_anchor" in codes(verify(repo3, snapshot=snap))


def test_a_backdated_issuance_inserted_into_anchored_history_is_detected(world, repo3):
    snap = world.copy_snapshot()
    donor = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))[0]
    late = deepcopy(sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))[-1])
    late["run_id"] = "backdated"; late["accepted_at_utc"] = donor["accepted_at_utc"] + timedelta(minutes=1)
    snap.issuances.append(late)
    snap.predictions += [dict(p, run_id="backdated") for p in world.snapshot.predictions if p["run_id"] == sorted(world.snapshot.issuances, key=lambda r: r["accepted_at_utc"])[-1]["run_id"]]
    assert "history_rewritten_since_anchor" in codes(verify(repo3, snapshot=snap))


def test_a_ledger_that_regrew_a_consistent_fake_history_still_cannot_match_the_anchors(world, repo3, tmp_path):
    other = other_world(tmp_path, "other-world")                               # a wholesale replacement ledger
    assert "history_rewritten_since_anchor" in codes(verify(repo3, snapshot=other.snapshot))


def test_create_refuses_to_anchor_a_ledger_that_contradicts_existing_anchors(world, repo3):
    snap = world.copy_snapshot()
    snap.predictions[2]["predicted_retained_chinook_cpue"] += 0.5
    with pytest.raises(la.AnchorError, match="audit failed|do not verify"):
        la.create_anchor(snap, as_of=date(2027, 9, 5), repo=repo3, now=WEEK0 + timedelta(weeks=9), model_sha=world.model_sha)
    assert sorted(p.name for p in (repo3 / "ledger-anchors").iterdir()) == [f"anchor-00000{n}.json" for n in (1, 2, 3)]


def test_create_refuses_when_the_ledger_shrank_since_the_last_anchor(world, repo3):
    with pytest.raises(la.AnchorError, match="do not verify"):
        la.create_anchor(prefix(world, 12), as_of=date(2027, 9, 5), repo=repo3, now=WEEK0 + timedelta(weeks=9), model_sha=world.model_sha)


def test_create_never_overwrites_an_existing_anchor_file(world, repo3):
    path = repo3 / "ledger-anchors" / "anchor-000004.json"
    path.write_text("occupied")
    with pytest.raises(FileExistsError):
        la.create_anchor(world.snapshot, as_of=date(2027, 9, 5), repo=repo3, now=WEEK0 + timedelta(weeks=4), model_sha=world.model_sha)
    assert path.read_text() == "occupied"


# ------------------------------------------------------------------ the anchor files themselves are tampered ----

def test_a_modified_anchor_file_is_detected(world, repo3):
    path = repo3 / "ledger-anchors" / "anchor-000003.json"
    record = json.loads(path.read_text())
    record["ledger"]["head_hash"] = "ab" * 32
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    git(repo3, "commit", "-aq", "-m", "replace head")
    report = verify(repo3, world)
    # the ORIGINAL added blob stays authoritative (it still verifies); the modification itself is the violation
    assert codes(report) == {"anchor_file_modified_or_deleted"} and report["status"] == "fail"


def test_an_anchor_added_with_edited_contents_but_a_stale_hash_is_detected(world, tmp_path):
    repo = new_repo(tmp_path)
    result = la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha)
    path = repo / result["file"]
    record = json.loads(path.read_text())
    record["ledger"]["head_hash"] = "ab" * 32
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    git(repo, "add", result["file"]); git(repo, "commit", "-q", "-m", "anchor")
    assert {"anchor_hash_mismatch", "history_rewritten_since_anchor"} <= codes(verify(repo, snapshot=prefix(world, 10)))


def test_a_fully_recomputed_replacement_anchor_is_still_a_modification_in_git(world, repo3):
    """The attacker who can edit the DB recomputes the chain AND a consistent anchor record, but cannot hide the edit in git."""
    path = repo3 / "ledger-anchors" / "anchor-000003.json"
    old = json.loads(path.read_text())
    forged = la.build_record(seq=3, now=datetime.fromisoformat(old["created_at_utc"]), ledger_doc=old["ledger"] | {"head_hash": "cd" * 32},
                             prev_anchor_hash=old["prev_anchor_hash"], parent_commit=old["parent_commit"])
    path.write_text(json.dumps(forged, indent=2, sort_keys=True) + "\n")
    git(repo3, "commit", "-aq", "-m", "forged")
    report = verify(repo3)
    assert "anchor_file_modified_or_deleted" in codes(report) and "anchor_hash_mismatch" not in codes(report)


def test_a_deleted_anchor_file_is_detected(world, repo3):
    git(repo3, "rm", "-q", "ledger-anchors/anchor-000002.json")
    git(repo3, "commit", "-q", "-m", "drop week 2")
    report = verify(repo3, world)
    assert {"anchor_file_modified_or_deleted", "anchor_file_missing_at_head"} <= codes(report)


def test_a_renamed_or_reordered_set_of_anchor_files_is_detected(world, repo3):
    git(repo3, "mv", "ledger-anchors/anchor-000001.json", "ledger-anchors/anchor-000009.json")
    git(repo3, "commit", "-q", "-m", "rename")
    assert "anchor_file_modified_or_deleted" in codes(verify(repo3, world))


def test_anchors_added_out_of_sequence_are_detected(world, tmp_path):
    repo = new_repo(tmp_path)
    r1 = anchor(world, repo, 10, 0)
    two = la.build_record(seq=3, now=WEEK0 + timedelta(weeks=1), ledger_doc=audit.anchor_document(audit.build_chain(prefix(world, 20))),
                          prev_anchor_hash=json.loads((repo / "ledger-anchors" / "anchor-000001.json").read_text())["anchor_hash"],
                          parent_commit=git(repo, "rev-parse", "HEAD"))
    (repo / "ledger-anchors" / "anchor-000003.json").write_text(json.dumps(two, sort_keys=True) + "\n")
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "skip a week")
    assert "anchor_sequence_gap_or_reorder" in codes(verify(repo, world))


def test_swapping_the_order_in_which_two_anchors_were_committed_is_detected(world, tmp_path):
    repo = new_repo(tmp_path)
    docs = [audit.anchor_document(audit.build_chain(prefix(world, k))) for k in (10, 20)]
    first = la.build_record(seq=1, now=WEEK0, ledger_doc=docs[0], prev_anchor_hash=la.GENESIS, parent_commit=git(repo, "rev-parse", "HEAD"))
    second = la.build_record(seq=2, now=WEEK0 + timedelta(weeks=1), ledger_doc=docs[1], prev_anchor_hash=first["anchor_hash"], parent_commit=None)
    for record in (second, first):                                                # committed in the wrong order
        (repo / "ledger-anchors").mkdir(exist_ok=True)
        (repo / "ledger-anchors" / la.anchor_filename(record["seq"])).write_text(json.dumps(record, sort_keys=True) + "\n")
        git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", f"anchor {record['seq']}")
    assert {"anchor_sequence_gap_or_reorder", "anchor_chain_broken"} & codes(verify(repo, world))


def test_an_anchor_committed_on_a_different_parent_than_it_recorded_is_detected(world, tmp_path):
    repo = new_repo(tmp_path)
    result = la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha)
    (repo / "NOTES.md").write_text("unrelated commit slipped in\n")
    git(repo, "add", "NOTES.md"); git(repo, "commit", "-q", "-m", "slip")
    git(repo, "add", result["file"]); git(repo, "commit", "-q", "-m", "anchor")
    assert "anchor_parent_commit_mismatch" in codes(verify(repo, world, snapshot=prefix(world, 10)))


def test_merge_commits_files_in_the_anchor_directory_and_malformed_records_are_flagged(world, repo3):
    (repo3 / "ledger-anchors" / "notes.txt").write_text("hello")
    git(repo3, "add", "-A"); git(repo3, "commit", "-q", "-m", "extra")
    assert "unexpected_file_in_anchor_directory" in codes(verify(repo3, world))
    git(repo3, "checkout", "-q", "-b", "side", "HEAD~1")
    (repo3 / "SIDE.md").write_text("x"); git(repo3, "add", "-A"); git(repo3, "commit", "-q", "-m", "side")
    git(repo3, "checkout", "-q", "ledger-anchors")
    git(repo3, "merge", "-q", "--no-ff", "-m", "merge", "side")
    assert "merge_commit_in_anchor_history" in codes(verify(repo3, world))


def test_malformed_and_oversized_anchor_records_are_rejected(world, tmp_path):
    repo = new_repo(tmp_path)
    (repo / "ledger-anchors").mkdir()
    (repo / "ledger-anchors" / "anchor-000001.json").write_text('{"format":"x"}')
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "bad")
    (repo / "ledger-anchors" / "anchor-000002.json").write_text("x" * 20000)
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "big")
    assert codes(la.verify_anchors(repo)) == {"anchor_record_invalid"}


# ---------------------------------- an attacker who can also rewrite the anchor branch (the honest limit) ----

def forged_history(world, tmp_path, k_fake_ledger):
    """A replacement repo with a self-consistent chain of anchors for a different ledger, built from scratch."""
    repo = new_repo(tmp_path, "forged")
    for week, k in enumerate((10, 20, 31)):
        la.create_anchor(prefix(k_fake_ledger, k), as_of=date(2027, 9, 5), repo=repo, now=WEEK0 + timedelta(weeks=week),
                         model_sha=k_fake_ledger.model_sha)
        git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", f"anchor {week + 1}")
    return repo


def test_an_unpinned_rewrite_of_the_whole_anchor_branch_is_not_detectable_by_anchors_alone(world, tmp_path):
    """Documented limit: with no witness commit and no pinned signing key, a consistent forged branch verifies."""
    fake = other_world(tmp_path, "fake-world")
    repo = forged_history(world, tmp_path, fake)
    assert verify(repo, snapshot=fake.snapshot)["status"] == "pass"


def test_a_witness_commit_detects_a_rewritten_anchor_branch(world, repo3, tmp_path):
    witness = git(repo3, "rev-parse", "HEAD")
    assert verify(repo3, world, expect_commit=witness)["status"] == "pass"
    fake = other_world(tmp_path, "fake-world")
    forged = forged_history(world, tmp_path, fake)
    report = verify(forged, snapshot=fake.snapshot, expect_commit=witness)
    assert codes(report) == {"witness_commit_not_in_history"}
    with pytest.raises(la.AnchorError):
        la.verify_anchors(repo3, expect_commit="abc")


def test_a_witness_commit_from_mid_history_survives_legitimate_growth(world, repo3):
    witness = git(repo3, "rev-parse", "HEAD~1")
    anchor(world, repo3, 31, 3)
    assert verify(repo3, world, expect_commit=witness)["status"] == "pass"


# -------------------------------------------------------------------------------------------- signatures ----

@pytest.fixture(scope="module")
def keys():
    return la.generate_signing_key()


def test_signed_anchors_verify_against_the_pinned_public_key(world, tmp_path, keys):
    seed, public = keys
    repo = new_repo(tmp_path)
    for week, k in enumerate((10, 20)):
        anchor(world, repo, k, week, signing_seed_b64=seed, public_key_b64=public)
    report = la.verify_anchors(repo, public_key_b64=public)
    assert report["status"] == "pass" and report["signature_checked"] is True
    text = (repo / "ledger-anchors" / "anchor-000001.json").read_text()
    assert seed not in text and public not in text and json.loads(text)["signature"]["alg"] == "ed25519"


def test_a_forged_unsigned_or_wrongly_signed_anchor_fails_the_pinned_key_check(world, tmp_path, keys):
    seed, public = keys
    other_seed, other_public = la.generate_signing_key()
    signed = new_repo(tmp_path, "signed")
    anchor(world, signed, 10, 0, signing_seed_b64=seed, public_key_b64=public)
    unsigned = new_repo(tmp_path, "unsigned")
    anchor(world, unsigned, 10, 0)
    wrong = new_repo(tmp_path, "wrong")
    anchor(world, wrong, 10, 0, signing_seed_b64=other_seed)
    for repo in (unsigned, wrong):
        assert codes(la.verify_anchors(repo, public_key_b64=public)) == {"anchor_signature_invalid_or_missing"}
    assert la.verify_anchors(signed, public_key_b64=other_public)["status"] == "fail"


def test_a_tampered_signature_or_edited_record_fails(world, tmp_path, keys):
    seed, public = keys
    repo = new_repo(tmp_path)
    anchor(world, repo, 10, 0, signing_seed_b64=seed, public_key_b64=public)
    path = repo / "ledger-anchors" / "anchor-000001.json"
    record = json.loads(path.read_text())
    record["signature"]["signature_b64"] = record["signature"]["signature_b64"][:-6] + "AAAAAA"
    path.write_text(json.dumps(record, sort_keys=True) + "\n")
    git(repo, "commit", "-aq", "-m", "tamper")
    assert codes(la.verify_anchors(repo, public_key_b64=public)) == {"anchor_file_modified_or_deleted"}   # original signature still valid
    forged = new_repo(tmp_path, "forged-signature")
    result = la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=forged, now=WEEK0, model_sha=world.model_sha,
                              signing_seed_b64=seed, public_key_b64=public)
    target = forged / result["file"]
    record = json.loads(target.read_text())
    record["signature"]["signature_b64"] = record["signature"]["signature_b64"][:-6] + "AAAAAA"
    target.write_text(json.dumps(record, sort_keys=True) + "\n")
    git(forged, "add", "-A"); git(forged, "commit", "-q", "-m", "anchor")
    assert "anchor_signature_invalid_or_missing" in codes(la.verify_anchors(forged, public_key_b64=public))


def test_create_refuses_unsigned_anchors_when_a_key_is_pinned_and_mismatched_keys(world, tmp_path, keys):
    seed, public = keys
    repo = new_repo(tmp_path)
    with pytest.raises(la.AnchorError, match="unsigned"):
        la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha, public_key_b64=public)
    with pytest.raises(la.AnchorError, match="does not match"):
        la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha,
                         signing_seed_b64=la.generate_signing_key()[0], public_key_b64=public)
    with pytest.raises(la.AnchorError, match="seed"):
        la.create_anchor(prefix(world, 10), as_of=date(2027, 9, 5), repo=repo, now=WEEK0, model_sha=world.model_sha, signing_seed_b64="nope")
    assert not (repo / "ledger-anchors").exists()


def test_generate_signing_key_writes_the_seed_only_to_a_private_file(tmp_path, capsys):
    out = tmp_path / "anchor.key"
    assert la.main(["generate-signing-key", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    seed = out.read_text().strip()
    assert seed not in printed and json.loads(printed)["public_key_b64"]
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        la.main(["generate-signing-key", "--out", str(out)])


# ----------------------------------------------------------------------------------- CLI and activation ----

def test_cli_create_then_verify_against_a_verified_backup(world, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "bundle"
    _write_bundle(world, folder)
    monkeypatch.setattr(audit, "verify_bundle", lambda f: {})
    monkeypatch.setattr(audit, "MODEL_SHA", world.model_sha)
    repo = new_repo(tmp_path)
    monkeypatch.delenv(la.SIGNING_KEY_ENV, raising=False)
    monkeypatch.delenv("CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY", raising=False)
    assert la.main(["create", "--backup-dir", str(folder), "--repo", str(repo), "--as-of", "2027-09-05"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["entries"] == 31 and created["signed"] is False
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "anchor")
    assert la.main(["verify", "--repo", str(repo), "--backup-dir", str(folder)]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["status"] == "pass" and verdict["forecast_values_printed"] is False
    # the database is edited afterwards: the next verification and the next anchor both refuse
    world_copy = world.copy_snapshot()
    world_copy.predictions[0]["predicted_retained_chinook_cpue"] += 1
    import shutil
    shutil.rmtree(folder)
    tampered = type("W", (), {"snapshot": world_copy})
    _write_bundle(tampered, folder)
    assert la.main(["verify", "--repo", str(repo), "--backup-dir", str(folder)]) == 1
    capsys.readouterr()
    assert la.main(["create", "--backup-dir", str(folder), "--repo", str(repo), "--as-of", "2027-09-05"]) == 2


def test_the_guard_is_inactive_unless_the_repository_variable_is_exactly_true(tmp_path, monkeypatch, capsys):
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    for value, expected in ((None, "false"), ("", "false"), ("false", "false"), ("1", "false"), ("yes", "false"), ("TRUE", "true"), ("true", "true")):
        out.write_text("")
        if value is None:
            monkeypatch.delenv(la.ENABLED_ENV, raising=False)
        else:
            monkeypatch.setenv(la.ENABLED_ENV, value)
        assert la.main(["guard"]) == 0
        capsys.readouterr()
        assert out.read_text().strip() == f"activated={expected}"


# ---------------------------------------------------------------------------------- time-zone independence ----

def in_zone(snapshot: audit.LedgerSnapshot, offset_hours: float) -> audit.LedgerSnapshot:
    """The same instants, rendered with another UTC offset (what a bundle exported or loaded in another session looks like)."""
    zone = timezone(timedelta(hours=offset_hours))
    snap = deepcopy(snapshot)
    changed = 0
    for rows in (snap.issuances, snap.predictions, snap.captures, snap.candidates, snap.snapshots):
        for row in rows:
            for key, value in row.items():
                if isinstance(value, datetime):
                    row[key] = value.astimezone(zone)
                    changed += 1
    assert changed >= 20                                     # the fixture really has timestamps in every table that carries them
    return snap


@pytest.mark.parametrize("offset", [-8, -7, 5.5, 13])
def test_the_chain_the_report_and_every_anchor_are_independent_of_the_timestamp_offset_of_the_loaded_rows(world, repo3, offset):
    """Review finding (no test existed): the anchor digests normalise to UTC, so a bundle read back in any offset must reproduce the
    same chain, the same audit report and still verify against anchors that were created from UTC rows."""
    shifted = in_zone(world.snapshot, offset)
    assert audit.build_chain(shifted) == audit.build_chain(world.snapshot)
    assert audit.audit(shifted, as_of=date(2027, 9, 5), model_sha=world.model_sha) == audit.audit(
        world.snapshot, as_of=date(2027, 9, 5), model_sha=world.model_sha)
    report = verify(repo3, snapshot=shifted)
    assert report["status"] == "pass" and report["anchors"] == 3 and report["ledger_checked"] is True


def test_creating_an_anchor_gives_the_same_record_whatever_zone_the_clock_and_rows_use(world, tmp_path):
    zones = []
    for index, offset in enumerate((0, -8, 9)):
        repo = new_repo(tmp_path, f"anchors-{index}")
        now = datetime(2027, 8, 20, 9, 0, tzinfo=UTC).astimezone(timezone(timedelta(hours=offset)))
        result = la.create_anchor(in_zone(prefix(world, 20), offset), as_of=date(2027, 9, 5), repo=repo, now=now, model_sha=world.model_sha)
        record = json.loads((repo / result["file"]).read_text())
        zones.append({k: v for k, v in record.items() if k not in ("anchor_hash", "parent_commit", "signature")})   # those depend on the repo
    assert zones[0] == zones[1] == zones[2]


def test_a_timestamp_without_an_offset_is_refused_rather_than_guessed(world):
    naive = deepcopy(world.snapshot)
    naive.issuances[0]["accepted_at_utc"] = naive.issuances[0]["accepted_at_utc"].replace(tzinfo=None)
    with pytest.raises(ValueError, match="timezone-aware"):
        audit.build_chain(naive)
