"""Hardening tests for the offsite backup: interrupted/partial uploads, corrupt copies, hostile input, wrong key,
missing configuration, staleness, retention safeguards, Object Lock awareness, and secret leakage (sentinels).

Everything is local: a fake `aws` that is a directory, no network, no account.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import random
import subprocess

import pytest

from chrome_ai import offsite_backup as ob
from test_offsite_backup import CFG, KEY, KEY_TEXT, NOW, OTHER_KEY, FakeAws, names, source  # noqa: F401  (fixture import)

GOOD_ENV = {
    ob.KEY_ENV: KEY_TEXT,
    ob.BUCKET_ENV: "bucket-for-tests",
    "AWS_ACCESS_KEY_ID": "fake-access-key-id-for-tests",
    "AWS_SECRET_ACCESS_KEY": "not-a-real-secret-0123456789",
}


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(ob, "_sleep", sleeps.append)
    return sleeps


def sealed_pair(source, tmp_path, *, when=NOW, key=KEY, label="s"):
    sealed = ob.pack(source, tmp_path / f"sealed-{label}", key, now=when)
    return sealed["bundle"], sealed["sidecar"]


def refresh_digest(bundle: Path, sidecar: Path) -> None:
    """What an attacker with write access to BOTH objects can do: fix the sidecar so the digest matches."""
    data = json.loads(sidecar.read_text())
    blob = bundle.read_bytes()
    data["ciphertext_sha256"] = hashlib.sha256(blob).hexdigest()
    data["ciphertext_bytes"] = len(blob)
    sidecar.write_text(json.dumps(data))


def only_offsite_errors(callable_):
    try:
        callable_()
    except ob.OffsiteBackupError as exc:
        return exc
    raise AssertionError("expected an OffsiteBackupError")


# ------------------------------------------------------------ failure handling ----

def test_transient_provider_errors_are_retried_then_succeed(source, tmp_path, no_real_sleep):
    failures = {"left": 2}

    def hook(command):
        if command[1:3] == ["s3", "cp"] and failures["left"]:
            failures["left"] -= 1
            return subprocess.CompletedProcess(command, 1, "", "An error occurred (SlowDown) when calling")
    aws = FakeAws(tmp_path / "bucket", hook=hook)
    assert ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW)["status"].startswith("offsite_copy_stored")
    assert len(no_real_sleep) == 2


def test_persistent_transient_errors_stop_after_three_attempts_and_say_so(source, tmp_path, no_real_sleep):
    aws = FakeAws(tmp_path / "bucket", hook=lambda c: subprocess.CompletedProcess(c, 1, "", "Connection reset by peer"))
    err = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW))
    assert err.kind == "storage" and "3 attempts" in str(err)
    assert len(aws.calls) == 3 and not (tmp_path / "w" / "sealed").exists()  # nothing sealed: preflight failed first


def test_permanent_errors_are_not_retried_and_name_the_fix(source, tmp_path, no_real_sleep):
    aws = FakeAws(tmp_path / "bucket", hook=lambda c: subprocess.CompletedProcess(c, 1, "", "InvalidAccessKeyId: SENTINEL text"))
    err = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW))
    assert "InvalidAccessKeyId" in str(err) and "revoked, mistyped" in str(err) and "SENTINEL" not in str(err)
    assert len(aws.calls) == 1 and no_real_sleep == []


def test_timeouts_and_a_missing_aws_cli_are_clear_errors(source, tmp_path):
    def timeout(command, env=None):
        raise subprocess.TimeoutExpired(command, 600)

    err = only_offsite_errors(lambda: ob.preflight(CFG, timeout))
    assert err.kind == "storage" and "timed out" in str(err)

    def missing(command, env=None):
        raise FileNotFoundError("aws")
    err = only_offsite_errors(lambda: ob.preflight(CFG, missing))
    assert err.kind == "config" and "not installed" in str(err)


def test_unexpected_exceptions_never_print_a_traceback_or_their_text(source, tmp_path, capsys):
    def explode(command, env=None):
        raise RuntimeError("SENTINEL-INTERNAL-DETAIL")
    code = ob.main(["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w")], env=GOOD_ENV,
                   runner=explode, now=NOW)
    err = capsys.readouterr().err
    assert code == 1 and "unexpected RuntimeError" in err and "SENTINEL" not in err and "Traceback" not in err


def test_no_flow_can_ever_run_a_delete_or_lifecycle_command(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    ob.fetch_verify(CFG, aws, KEY, tmp_path / "w2", now=NOW)
    ob.bucket_posture(CFG, aws)
    ob.plan_retention(names(list(range(1, 400, 3))), NOW, verified=names([1])[0])
    verbs = {tuple(c[1:3]) for c in aws.calls}
    assert verbs <= ob.ALLOWED_AWS_VERBS
    assert not any(token in " ".join(v) for v in ob.ALLOWED_AWS_VERBS for token in ("rm", "delete", "lifecycle", "retention-"))
    err = only_offsite_errors(lambda: ob._aws(CFG, aws, "s3", "rm", "s3://bucket-for-tests/x"))
    assert "not an allowed operation" in str(err)
    err = only_offsite_errors(lambda: ob._aws(CFG, aws, "s3api", "delete-object", "--bucket", "b"))
    assert "not an allowed operation" in str(err)


# ------------------------------------------------ interrupted / partial uploads ----

def test_a_bundle_without_its_commit_marker_is_never_a_copy_and_the_error_says_so(source, tmp_path):
    def hook(command):
        if command[1:3] == ["s3", "cp"] and command[4].endswith(".json") and command[3] == str(Path(command[3])) \
                and command[4].startswith("s3://"):
            return subprocess.CompletedProcess(command, 1, "", "Connection reset by peer")
    good = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w0", KEY, CFG, good, now=NOW)
    aws = FakeAws(tmp_path / "bucket", hook=hook)
    err = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW + timedelta(days=1)))
    assert err.kind == "partial" and "commit marker" in str(err) and "NOT complete" in str(err)
    audit = ob.audit_objects(ob.list_objects(CFG, good))
    assert len(audit["complete"]) == 1 and len(audit["orphan_bundles"]) == 1
    # restore ignores the stranded bundle and uses the older complete copy
    result = ob.fetch_verify(CFG, good, KEY, tmp_path / "r", now=NOW + timedelta(days=2))
    assert result["bundle"] == audit["complete"][0] and result["fallback_used"] is False


def test_a_partial_object_in_the_bucket_is_caught_by_the_size_check_before_read_back(source, tmp_path):
    def hook(command):  # the provider stored only part of the bundle
        if command[1:3] == ["s3", "cp"] and command[4].startswith("s3://") and command[4].endswith(".caib"):
            target = tmp_path / "bucket" / command[4].removeprefix("s3://bucket-for-tests/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(Path(command[3]).read_bytes()[:100])
            return subprocess.CompletedProcess(command, 0, "", "")
    aws = FakeAws(tmp_path / "bucket", hook=hook)
    err = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW))
    assert err.kind == "partial" and "partial object" in str(err)
    assert not any(c[1:3] == ["s3", "cp"] and c[3].startswith("s3://") for c in aws.calls)  # never reached read-back


def test_restore_never_falls_back_silently_but_can_be_told_to_walk_back_over_damaged_copies(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    ob.publish(source, tmp_path / "w2", KEY, CFG, aws, now=NOW + timedelta(days=1))
    newest = sorted((tmp_path / "bucket" / ob.OBJECT_PREFIX).glob("*.caib"))[-1]
    newest.write_bytes(newest.read_bytes()[:-5])  # damaged after the fact
    default = only_offsite_errors(lambda: ob.fetch_verify(CFG, aws, KEY, tmp_path / "r1", now=NOW + timedelta(days=2)))
    assert default.kind == "corrupt"
    result = ob.fetch_verify(CFG, aws, KEY, tmp_path / "r2", now=NOW + timedelta(days=2), fallback_older=1)
    assert result["fallback_used"] is True and result["skipped_copies"] == [{"name": newest.name, "reason": "corrupt"}]
    assert (tmp_path / "r2" / "restored" / "manifest.json").is_file()
    assert result["bundle"] != newest.name


def test_fallback_is_refused_for_a_wrong_key_and_for_a_stale_newest_copy(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    ob.publish(source, tmp_path / "w2", KEY, CFG, aws, now=NOW + timedelta(days=1))
    before = len(aws.calls)
    wrong = only_offsite_errors(lambda: ob.fetch_verify(CFG, aws, OTHER_KEY, tmp_path / "r1", now=NOW + timedelta(days=2), fallback_older=5))
    assert wrong.kind == "wrong_key"
    assert len([c for c in aws.calls[before:] if c[1:3] == ["s3", "cp"]]) == 2  # only the newest was fetched
    stale = only_offsite_errors(lambda: ob.fetch_verify(CFG, aws, KEY, tmp_path / "r2", now=NOW + timedelta(days=30),
                                                        max_age_days=10, fallback_older=5))
    assert stale.kind == "stale"


def test_a_specific_copy_can_be_restored_by_name_and_unknown_names_are_refused(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    name = ob.audit_objects(ob.list_objects(CFG, aws))["complete"][0]
    assert ob.fetch_verify(CFG, aws, KEY, tmp_path / "r", now=NOW + timedelta(days=1), name=name)["bundle"] == name
    assert only_offsite_errors(lambda: ob.fetch_verify(CFG, aws, KEY, tmp_path / "r2", now=NOW,
                                                       name="chrome-ai-appdata-20200101T000000Z-aaaaaaaaaaaa.caib")).kind == "storage"


def test_stranded_objects_are_reported_by_publish_and_ignored_for_restore(source, tmp_path):
    root = tmp_path / "bucket" / ob.OBJECT_PREFIX
    root.mkdir(parents=True)
    (root / "chrome-ai-appdata-20300101T000000Z-aaaaaaaaaaaa.caib").write_bytes(b"orphan bundle")
    (root / "chrome-ai-appdata-20290101T000000Z-bbbbbbbbbbbb.json").write_text("{}")
    (root / "notes.txt").write_text("unrelated")
    aws = FakeAws(tmp_path / "bucket")
    result = ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW)
    assert sorted(result["stranded_objects"]) == ["chrome-ai-appdata-20290101T000000Z-bbbbbbbbbbbb.json",
                                                  "chrome-ai-appdata-20300101T000000Z-aaaaaaaaaaaa.caib"]
    assert result["complete_copies_in_bucket"] == 1
    assert ob.fetch_verify(CFG, aws, KEY, tmp_path / "r", now=NOW)["bundle"] == result["bundle"]


def test_local_writes_are_atomic_so_an_interrupted_seal_leaves_no_half_file(source, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(ob.os, "replace", boom)
    with pytest.raises(OSError):
        ob.pack(source, tmp_path / "out", KEY, now=NOW)
    assert list((tmp_path / "out").iterdir()) == []  # neither a final file nor a .part file remains


def test_bad_credentials_fail_before_anything_is_sealed_or_uploaded(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket", hook=lambda c: subprocess.CompletedProcess(c, 255, "", "SignatureDoesNotMatch"))
    err = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW))
    assert "SignatureDoesNotMatch" in str(err) and "secret access key is wrong" in str(err)
    assert [c[1:3] for c in aws.calls] == [["s3api", "list-objects-v2"]] and not (tmp_path / "w").exists()


# ------------------------------------------------------------- corrupt copies ----

def test_every_header_byte_flip_is_rejected_even_when_the_attacker_fixes_the_digest(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    original = bundle.read_bytes()
    header_end = len(ob.MAGIC) + 4 + int.from_bytes(original[len(ob.MAGIC):len(ob.MAGIC) + 4], "big") + ob.NONCE_BYTES
    positions = list(range(0, header_end)) + [len(original) - 1, len(original) - 17, header_end + 5, len(original) // 2]
    for position in positions:
        mutated = bytearray(original)
        mutated[position] ^= 0x01
        bundle.write_bytes(bytes(mutated))
        refresh_digest(bundle, sidecar)
        exc = only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / f"w{position}", now=NOW))
        assert exc.kind in {"corrupt", "wrong_key"}, position
        assert not (tmp_path / f"w{position}" / "restored").exists()
    bundle.write_bytes(original)
    refresh_digest(bundle, sidecar)
    assert ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "ok", now=NOW)["tables_verified"] == 9


def test_truncation_at_any_length_is_rejected_with_a_digest_fixed_sidecar(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    original = bundle.read_bytes()
    for length in (0, 1, 5, 6, 9, 10, 40, 100, len(original) // 2, len(original) - 16, len(original) - 1):
        bundle.write_bytes(original[:length])
        refresh_digest(bundle, sidecar)
        assert only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / f"t{length}", now=NOW)).kind == "corrupt"


def test_a_stale_digest_or_extra_trailing_bytes_are_rejected(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    bundle.write_bytes(bundle.read_bytes() + b"\x00")
    assert only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w", now=NOW)).kind == "corrupt"
    refresh_digest(bundle, sidecar)
    assert only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w2", now=NOW)).kind == "corrupt"


@pytest.mark.parametrize("junk", [None, [], {}, "", 0, -1, 10**30, True, "x" * 5000, ["a"], {"a": 1}])
def test_hostile_sidecar_values_only_ever_produce_a_clean_error(source, tmp_path, junk):
    bundle, sidecar = sealed_pair(source, tmp_path)
    base = json.loads(sidecar.read_text())
    for field in list(base):
        data = dict(base)
        data[field] = junk
        sidecar.write_text(json.dumps(data))
        try:
            ob.verify_offsite(bundle, sidecar, KEY, tmp_path / f"w-{field}", now=NOW)
        except ob.OffsiteBackupError:
            pass  # any other exception type fails the test
    for text in ("", "not json", "[]", "null", "[1,2", '{"format":'):
        sidecar.write_text(text)
        assert only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "wj", now=NOW)).kind == "corrupt"


def test_a_header_that_is_valid_json_but_not_an_object_is_refused(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    original = bundle.read_bytes()
    offset = len(ob.MAGIC)
    hl = int.from_bytes(original[offset:offset + 4], "big")
    forged_header = b"[" + b" " * (hl - 2) + b"]"
    forged = original[:offset + 4] + forged_header + original[offset + 4 + hl:]
    bundle.write_bytes(forged)
    refresh_digest(bundle, sidecar)
    assert only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w", now=NOW)).kind == "corrupt"


def test_the_sidecar_cannot_make_an_old_backup_look_fresh(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    data = json.loads(sidecar.read_text())
    data["backup_created_at_utc"] = (NOW - timedelta(hours=1)).isoformat()  # attacker edits the editable file
    sidecar.write_text(json.dumps(data))
    exc = only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w", now=NOW + timedelta(days=60),
                                                        max_age_days=10))
    assert exc.kind == "corrupt" and "sidecar was edited" in str(exc)


def test_age_is_taken_from_the_authenticated_manifest(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    exc = only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w", now=NOW + timedelta(days=60),
                                                        max_age_days=10))
    assert exc.kind == "stale" and "days old" in str(exc)


def test_a_renamed_old_bundle_cannot_pose_as_the_newest_copy(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path, when=NOW - timedelta(days=100))
    new_name = ob.BUNDLE_RE.pattern  # silence linters; the real rename is below
    stamp_new = (NOW).strftime("%Y%m%dT%H%M%SZ")
    renamed = bundle.with_name(f"chrome-ai-appdata-{stamp_new}-{bundle.name.rsplit('-', 1)[1]}")
    bundle.rename(renamed)
    forged = renamed.with_suffix(".json")
    data = json.loads(sidecar.read_text())
    data["bundle_file"] = renamed.name
    forged.write_text(json.dumps(data))
    exc = only_offsite_errors(lambda: ob.verify_offsite(renamed, forged, KEY, tmp_path / "w", now=NOW))
    assert exc.kind == "corrupt" and "renamed" in str(exc)


def test_a_backup_dated_in_the_future_is_refused(source, tmp_path):
    bundle, sidecar = sealed_pair(source, tmp_path)
    exc = only_offsite_errors(lambda: ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w", now=NOW - timedelta(days=30)))
    assert exc.kind == "corrupt" and "future" in str(exc)


# ----------------------------------------------------------------- wrong key ----

def test_wrong_key_through_the_cli_is_a_wrong_key_error_not_corruption(source, tmp_path, capsys):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    env = {**GOOD_ENV, ob.KEY_ENV: "B" * 43}
    assert ob.main(["fetch-verify", "--work-dir", str(tmp_path / "w2")], env=env, runner=aws, now=NOW) == 1
    err = capsys.readouterr().err
    assert "[wrong_key]" in err and ob.key_id(KEY) in err and ob.key_id(OTHER_KEY) in err and "B" * 43 not in err


# ------------------------------------------------ missing / empty configuration ----

@pytest.mark.parametrize("name", list(ob.REQUIRED_SECRET_NAMES))
@pytest.mark.parametrize("value", [None, "", "   ", "\n"])
@pytest.mark.parametrize("command", ["publish", "fetch-verify", "check-configured"])
def test_missing_or_blank_configuration_fails_before_any_work(source, tmp_path, capsys, name, value, command):
    env = dict(GOOD_ENV)
    if value is None:
        env.pop(name)
    else:
        env[name] = value
    calls = []
    argv = {"publish": ["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w")],
            "fetch-verify": ["fetch-verify", "--work-dir", str(tmp_path / "w")],
            "check-configured": ["check-configured"]}[command]
    code = ob.main(argv, env=env, runner=lambda c, env=None: calls.append(c), now=NOW)
    err = capsys.readouterr().err
    assert code == 1 and calls == [] and not (tmp_path / "w").exists()  # no partial run
    assert "missing or empty" in err or "not set" in err
    assert "CHROME_AI_OFFSITE" in err and "fake-access-key-id-for-tests" not in err and "not-a-real-secret" not in err


@pytest.mark.parametrize("env_change,fragment", [
    ({ob.KEY_ENV: "not base64 !!"}, "base64"),
    ({ob.KEY_ENV: "QUJD"}, "32 bytes"),
    ({ob.BUCKET_ENV: "UPPER_case!"}, "valid bucket name"),
    ({ob.ENDPOINT_ENV: "http://plain.example"}, "https"),
    ({ob.ENDPOINT_ENV: "https://user:pw@host.example"}, "https"),
])
def test_malformed_configuration_is_caught_before_any_command_runs(source, tmp_path, capsys, env_change, fragment):
    calls = []
    for command in (["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w")], ["check-configured"]):
        code = ob.main(command, env={**GOOD_ENV, **env_change}, runner=lambda c, env=None: calls.append(c), now=NOW)
        err = capsys.readouterr().err
        assert code == 1 and fragment in err and "pw@" not in err and "plain.example" not in err
    assert calls == []


def test_the_loopback_http_test_switch_only_allows_loopback_and_only_when_set():
    with pytest.raises(ob.OffsiteBackupError):
        ob.S3Config("bucket-for-tests", "http://127.0.0.1:9000")
    assert ob.S3Config("bucket-for-tests", "http://127.0.0.1:9000", allow_loopback_http=True).endpoint == "http://127.0.0.1:9000"
    for bad in ("http://example.com", "http://127.0.0.1.evil.test", "http://10.0.0.5"):
        with pytest.raises(ob.OffsiteBackupError):
            ob.S3Config("bucket-for-tests", bad, allow_loopback_http=True)
    cfg = ob.S3Config.from_env({**GOOD_ENV, ob.ENDPOINT_ENV: "http://localhost:5599", ob.LOOPBACK_TEST_ENV: "1"})
    assert cfg.child_env() == {"AWS_ENDPOINT_URL": "http://localhost:5599"}
    with pytest.raises(ob.OffsiteBackupError):
        ob.S3Config.from_env({**GOOD_ENV, ob.ENDPOINT_ENV: "http://localhost:5599"})


# ---------------------------------------------------------------- staleness ----

def test_a_fetch_of_a_stale_newest_copy_fails_with_the_stale_class(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW)
    exc = only_offsite_errors(lambda: ob.fetch_verify(CFG, aws, KEY, tmp_path / "r", now=NOW + timedelta(days=30), max_age_days=10))
    assert exc.kind == "stale" and not (tmp_path / "r" / "restored").exists()


# ---------------------------------------------------------- retention safeguards ----

def test_the_newest_copies_are_kept_even_when_every_copy_is_ancient():
    old = names(list(range(1000, 1010)))
    plan = ob.plan_retention(old, NOW, verified=old[0])
    # newest 4 kept; the 'newest is stale' safeguard additionally withholds any prune proposal
    assert {k["name"] for k in plan["keep"]} >= set(sorted(old, reverse=True)[:4])
    assert plan["prune_candidates"] == [] and "not producing fresh copies" in plan["withheld_reason"]


def test_the_newest_verified_copy_is_never_pruned_even_if_it_is_old():
    listing = names([1, 2, 3, 4, 5, 400, 401, 402])
    verified = listing[5]
    plan = ob.plan_retention(listing, NOW, verified=verified)
    assert verified in {k["name"] for k in plan["keep"]} and verified not in plan["prune_candidates"]
    assert [k["why"] for k in plan["keep"] if k["name"] == verified]


@pytest.mark.parametrize("verified,reason", [(None, "no verified copy"), ("chrome-ai-appdata-20200101T000000Z-aaaaaaaaaaaa.caib", "not in the bucket listing")])
def test_no_pruning_is_proposed_without_a_verified_copy_in_the_listing(verified, reason):
    plan = ob.plan_retention(names(list(range(1, 400, 7))), NOW, verified=verified)
    assert plan["prune_candidates"] == [] and reason in plan["withheld_reason"]


def test_no_pruning_is_proposed_while_the_pipeline_is_broken():
    listing = names(list(range(15, 420, 7)))  # newest is 15 days old
    plan = ob.plan_retention(listing, NOW, verified=listing[0])
    assert plan["prune_candidates"] == [] and "older than 10 days" in plan["withheld_reason"]
    fresh = names([1] + list(range(15, 420, 7)))
    assert ob.plan_retention(fresh, NOW, verified=fresh[0])["prune_candidates"]


def test_retention_invariants_hold_for_random_histories():
    rng = random.Random(20261113)
    for _ in range(300):
        days = sorted({rng.randint(0, 1500) for _ in range(rng.randint(0, 80))})
        listing = names(days)
        verified = rng.choice(listing) if listing and rng.random() < 0.8 else None
        plan = ob.plan_retention(listing, NOW, verified=verified)
        kept = {k["name"] for k in plan["keep"]}
        pruned, held = set(plan["prune_candidates"]), set(plan["held_back"])
        assert kept.isdisjoint(pruned | held) and pruned.isdisjoint(held) and kept | pruned | held == set(listing)
        assert not (pruned and held)  # either a plan is proposed or everything is held back, never both
        assert set(sorted(listing, reverse=True)[:ob.RetentionPolicy.min_keep]) <= kept
        if verified:
            assert verified in kept
        if listing and days[0] > ob.RetentionPolicy.max_newest_age_days:
            assert not pruned
        assert plan["deletes_anything"] is False


def test_object_lock_annotations_show_when_a_candidate_could_ever_be_deleted():
    listing = names([1, 2, 3, 4, 5, 38, 39, 40, 41])
    plan = ob.plan_retention(listing, NOW, verified=listing[0], object_lock_days=90)
    assert plan["prune_candidates"]
    for name in plan["prune_candidates"]:
        info = plan["prune_details"][name]
        assert info["deletable_now"] is (datetime.fromisoformat(info["locked_until_at_least"]) <= NOW)
    assert plan["object_lock_default_retention_days"] == 90


def test_bucket_posture_reports_versioning_and_object_lock_and_tolerates_missing_permission(tmp_path):
    good = ob.bucket_posture(CFG, FakeAws(tmp_path / "b1"))
    assert good["versioning"] == "enabled" and good["object_lock"] == "enabled" and good["default_retention_days"] == 90
    assert good["warnings"] == []
    bare = ob.bucket_posture(CFG, FakeAws(tmp_path / "b2", versioning=None, lock_days=None))
    assert bare["versioning"] == "not_enabled" and bare["object_lock"] == "disabled"
    assert any("versioning is NOT enabled" in w for w in bare["warnings"]) and any("Object Lock is NOT enabled" in w for w in bare["warnings"])
    denied = ob.bucket_posture(CFG, FakeAws(tmp_path / "b3", hook=lambda c: subprocess.CompletedProcess(c, 255, "", "AccessDenied")
                                            if "get-" in c[2] else None))
    assert denied["versioning"] == "unknown" and denied["object_lock"] == "unknown"
    assert all("minimal put/get/list policy" in w for w in denied["warnings"])


def test_publish_reports_posture_warnings_but_does_not_fail_on_them(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket", versioning=None, lock_days=None)
    result = ob.publish(source, tmp_path / "w", KEY, CFG, aws, now=NOW)
    assert result["status"] == "offsite_copy_stored_and_read_back_verified" and result["bucket_posture"]["warnings"]


def test_plan_retention_cli_in_bucket_mode_uses_the_posture_and_the_publish_result(source, tmp_path, capsys):
    aws = FakeAws(tmp_path / "bucket")
    result = tmp_path / "result.json"
    assert ob.main(["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w"), "--result-file", str(result)],
                   env=GOOD_ENV, runner=aws, now=NOW) == 0
    capsys.readouterr()
    env = {k: v for k, v in GOOD_ENV.items() if k != ob.KEY_ENV}  # retention needs no encryption key
    assert ob.main(["plan-retention", "--verified-from-result", str(result)], env=env, runner=aws, now=NOW) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["deletes_anything"] is False and plan["object_lock_default_retention_days"] == 90
    assert plan["keep"] and plan["prune_candidates"] == []
    assert {tuple(c[1:3]) for c in aws.calls} <= ob.ALLOWED_AWS_VERBS


# ------------------------------------------------------------- secret leakage ----

SENTINELS = {
    "key": None,  # filled from a real generated key below
    "access": "SENTINEL-ACCESS-KEY-ID-7f3a91",
    "secret": "SENTINEL-SECRET-ACCESS-KEY-9c1e55",
    "endpoint_host": "sentinel-endpoint-3b8d27.example.net",
    "bucket": "sentinel-bucket-5d2f81",
}


def sentinel_env():
    key = ob.generate_key()
    env = {ob.KEY_ENV: key, ob.BUCKET_ENV: SENTINELS["bucket"], ob.ENDPOINT_ENV: f"https://{SENTINELS['endpoint_host']}",
           "AWS_ACCESS_KEY_ID": SENTINELS["access"], "AWS_SECRET_ACCESS_KEY": SENTINELS["secret"]}
    return env, key


class NoisyAws(FakeAws):
    """A provider that echoes every secret it can see in its error text, and a fake bucket otherwise."""

    def __init__(self, root, env, mode):
        super().__init__(root)
        self.env, self.mode, self.argvs = env, mode, []

    def __call__(self, command, env=None):
        self.argvs.append(list(command))
        if self.mode == "fail":
            echo = " ".join(self.env.values()) + " " + " ".join((env or {}).values())
            return subprocess.CompletedProcess(command, 255, echo, f"AccessDenied {echo}")
        # FakeAws asserts the bucket name; map the sentinel bucket onto it
        translated = [c.replace(self.env[ob.BUCKET_ENV], "bucket-for-tests") for c in command]
        return super().__call__(translated, env=env)


@pytest.mark.parametrize("mode", ["fail", "ok"])
def test_no_secret_reaches_stdout_stderr_exceptions_files_or_argv(source, tmp_path, capsys, mode):
    env, key = sentinel_env()
    aws = NoisyAws(tmp_path / "bucket", env, mode)
    secrets = [key, env["AWS_ACCESS_KEY_ID"], env["AWS_SECRET_ACCESS_KEY"], SENTINELS["endpoint_host"], base64_raw(key)]
    commands = [["check-configured"], ["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w1")],
                ["fetch-verify", "--work-dir", str(tmp_path / "w2")], ["plan-retention"], ["bucket-posture"],
                ["pack", "--backup-dir", str(source), "--out-dir", str(tmp_path / "packed")]]
    for argv in commands:
        ob.main(argv, env=env, runner=aws, now=NOW)
    logged = capsys.readouterr()
    for text in (logged.out, logged.err):
        for secret in secrets + [SENTINELS["bucket"]]:
            assert secret not in text if isinstance(secret, str) else secret not in text.encode()
    flat_argv = " ".join(" ".join(a) for a in aws.argvs)
    for secret in secrets:
        assert secret not in flat_argv if isinstance(secret, str) else secret not in flat_argv.encode()
    for path in tmp_path.rglob("*"):
        if path.is_file() and "primary-backup" not in str(path):
            blob = path.read_bytes()
            for secret in secrets:
                needle = secret if isinstance(secret, bytes) else secret.encode()
                assert needle not in blob, path.name
    # exception text as well
    if mode == "fail":
        exc = only_offsite_errors(lambda: ob.publish(source, tmp_path / "w9", ob.parse_key(key), ob.S3Config.from_env(env), aws, now=NOW))
        for secret in secrets + [SENTINELS["bucket"]]:
            assert (secret if isinstance(secret, str) else secret.decode("latin1")) not in str(exc)
            assert exc.__cause__ is None or secret not in str(exc.__cause__)


def base64_raw(key_text: str) -> bytes:
    return ob.parse_key(key_text)  # the raw 32 key bytes must not be on disk anywhere either


def test_the_only_place_the_bucket_name_appears_is_the_s3_uri_argument(source, tmp_path):
    env, key = sentinel_env()
    aws = NoisyAws(tmp_path / "bucket", env, "ok")
    ob.publish(source, tmp_path / "w", ob.parse_key(key), ob.S3Config.from_env(env), aws, now=NOW)
    for argv in aws.argvs:
        holders = [a for a in argv if SENTINELS["bucket"] in a]
        assert all(a.startswith("s3://") or a == SENTINELS["bucket"] for a in holders)
