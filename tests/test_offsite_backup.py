"""Offline tests for the encrypted off-primary backup copy (no network, no cloud account).

The object store is a local fake that speaks the tiny subset of the `aws` CLI the module uses, so the real upload,
read-back and restore logic runs end to end against it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

import pytest

from chrome_ai import offsite_backup as ob
from chrome_ai import private_cloud_backup as backup
from test_private_cloud_backup import FakeConn

NOW = datetime(2026, 11, 14, 3, 15, tzinfo=timezone.utc)
KEY_TEXT = "A" * 43  # 32 bytes of 0x00 once decoded: a fixed TEST key, never used for anything real
KEY = ob.parse_key(KEY_TEXT)
OTHER_KEY = ob.parse_key("B" * 43)


@pytest.fixture()
def source(monkeypatch, tmp_path) -> Path:
    conn = FakeConn()
    monkeypatch.setattr(backup, "MODEL_SHA", hashlib.sha256(conn.blob).hexdigest())
    monkeypatch.setattr(backup, "verify_connection", lambda c: None)
    monkeypatch.setattr(backup, "read_frozen_model", lambda c: conn.blob)
    monkeypatch.setattr(backup, "schema_metadata", lambda c: {"tables": list(backup.TABLE_PK)})
    folder = tmp_path / "primary-backup"
    backup.write_backup(conn, folder, now=datetime(2026, 11, 13, 16, 47, tzinfo=timezone.utc))
    return folder


def files_of(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


# ------------------------------------------------------------------ keys ----

def test_generated_keys_parse_and_are_distinct():
    a, b = ob.generate_key(), ob.generate_key()
    assert a != b
    assert len(ob.parse_key(a)) == 32
    assert ob.key_id(ob.parse_key(a)) != ob.key_id(ob.parse_key(b))


@pytest.mark.parametrize("bad", ["", "   ", "not base64 !!", "QUJD", "A" * 10, "A" * 100])
def test_bad_keys_are_rejected_without_echoing_them(bad):
    with pytest.raises(ob.OffsiteBackupError) as err:
        ob.parse_key(bad)
    if bad.strip():
        assert bad not in str(err.value)
    assert "CHROME_AI_OFFSITE_BACKUP_KEY" in str(err.value)


# ------------------------------------------------------- seal and verify ----

def test_round_trip_restores_every_file_byte_for_byte(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    assert ob.BUNDLE_RE.fullmatch(sealed["bundle"].name)
    result = ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "work", now=NOW)
    assert result["tables_verified"] == 9 and result["original_forecasts"] == 31
    assert files_of(result["restored_dir"]) == files_of(source)
    assert backup.verify_bundle(result["restored_dir"])["tables_verified"] == 9


def test_sealed_file_and_sidecar_contain_no_plaintext_secret_or_data(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    blob = sealed["bundle"].read_bytes()
    sidecar_text = sealed["sidecar"].read_text()
    for needle in (b"Original WDFW report bytes", b"forecast_predictions", b"prediction-0", b"source_blobs"):
        assert needle not in blob
    for needle in ("Original WDFW report bytes", KEY_TEXT, "prediction-0", "$pg_bytea_base64"):
        assert needle not in sidecar_text
    data = json.loads(sidecar_text)
    assert data["key_id"] == ob.key_id(KEY) and data["original_forecast_rows"] == 31
    assert set(data["table_rows"]) == set(backup.TABLE_PK)


def test_sealing_is_reproducible_only_with_a_fixed_nonce(source, tmp_path):
    a = ob.pack(source, tmp_path / "a", KEY, now=NOW, nonce=b"\x01" * 12)
    b = ob.pack(source, tmp_path / "b", KEY, now=NOW, nonce=b"\x01" * 12)
    c = ob.pack(source, tmp_path / "c", KEY, now=NOW)
    assert a["bundle"].read_bytes() == b["bundle"].read_bytes()
    assert a["bundle"].read_bytes() != c["bundle"].read_bytes()  # a fresh random nonce every time


def test_wrong_key_names_the_key_ids_but_never_the_key(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    with pytest.raises(ob.OffsiteBackupError) as err:
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], OTHER_KEY, tmp_path / "work", now=NOW)
    message = str(err.value)
    assert "Wrong encryption key" in message and ob.key_id(KEY) in message and ob.key_id(OTHER_KEY) in message
    assert "B" * 43 not in message and KEY_TEXT not in message


def rewrite_sidecar(sealed, **changes):
    data = json.loads(sealed["sidecar"].read_text())
    data.update(changes)
    sealed["sidecar"].write_text(json.dumps(data))


def test_any_changed_byte_is_detected_by_digest(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    blob = bytearray(sealed["bundle"].read_bytes())
    blob[-5] ^= 0x01
    sealed["bundle"].write_bytes(bytes(blob))
    with pytest.raises(ob.OffsiteBackupError, match="does not match the digest"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "work", now=NOW)


def test_tampering_with_the_ciphertext_and_the_digest_is_still_detected_by_authenticated_encryption(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    blob = bytearray(sealed["bundle"].read_bytes())
    blob[-5] ^= 0x01
    sealed["bundle"].write_bytes(bytes(blob))
    rewrite_sidecar(sealed, ciphertext_sha256=hashlib.sha256(bytes(blob)).hexdigest())
    with pytest.raises(ob.OffsiteBackupError, match="authentication failed"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "work", now=NOW)
    assert not (tmp_path / "work" / "restored").exists()


def test_truncated_bundle_and_swapped_sidecar_fields_are_refused(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    original = sealed["bundle"].read_bytes()
    sealed["bundle"].write_bytes(original[:-100])
    with pytest.raises(ob.OffsiteBackupError, match="digest"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "w1", now=NOW)
    sealed["bundle"].write_bytes(original)
    for field, value in (("manifest_sha256", "0" * 64), ("key_id", "0" * 16)):
        good = json.loads(sealed["sidecar"].read_text())
        rewrite_sidecar(sealed, **{field: value})
        with pytest.raises(ob.OffsiteBackupError):
            ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / f"w-{field}", now=NOW)
        sealed["sidecar"].write_text(json.dumps(good))
    rewrite_sidecar(sealed, table_rows={t: 99 for t in backup.TABLE_PK})
    with pytest.raises(ob.OffsiteBackupError, match="row counts"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "w3", now=NOW)


def test_a_source_backup_that_fails_its_own_verification_is_never_sealed(source, tmp_path):
    table = source / "source_blobs.jsonl.gz"
    table.write_bytes(table.read_bytes()[:-9])
    with pytest.raises(ob.OffsiteBackupError, match="NOT be copied offsite"):
        ob.pack(source, tmp_path / "out", KEY, now=NOW)
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_unexpected_files_in_the_backup_directory_are_refused(source, tmp_path):
    (source / "notes.txt").write_text("not part of the reviewed backup")
    with pytest.raises(ob.OffsiteBackupError, match="reviewed eleven files"):
        ob.pack(source, tmp_path / "out", KEY, now=NOW)


def test_existing_sealed_bundles_are_never_overwritten(source, tmp_path):
    ob.pack(source, tmp_path / "out", KEY, now=NOW)
    with pytest.raises(ob.OffsiteBackupError, match="overwrite"):
        ob.pack(source, tmp_path / "out", KEY, now=NOW)


def test_naive_time_is_refused(source, tmp_path):
    with pytest.raises(ob.OffsiteBackupError, match="timezone-aware"):
        ob.pack(source, tmp_path / "out", KEY, now=datetime(2026, 11, 14))


def seal_raw_tar(source, tmp_path, tar_bytes: bytes):
    """Seal an arbitrary plaintext with the real key and header so only the extractor can stop it."""
    sealed = ob.pack(source, tmp_path / "good", KEY, now=NOW)
    header = {"format": ob.FORMAT, "key_id": ob.key_id(KEY), "created_at_utc": NOW.isoformat(),
              "manifest_sha256": json.loads(sealed["sidecar"].read_text())["manifest_sha256"], "cipher": "AES-256-GCM"}
    header_bytes = ob._canonical(header)
    nonce = b"\x07" * 12
    blob = (ob.MAGIC + len(header_bytes).to_bytes(4, "big") + header_bytes + nonce
            + ob._aesgcm(KEY).encrypt(nonce, tar_bytes, ob.MAGIC + header_bytes))
    bundle = sealed["bundle"]
    bundle.write_bytes(blob)
    rewrite_sidecar(sealed, ciphertext_sha256=hashlib.sha256(blob).hexdigest(), ciphertext_bytes=len(blob))
    return sealed


def make_tar(members: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return buffer.getvalue()


def test_malicious_archives_cannot_escape_or_add_files(source, tmp_path):
    good = {name: (source / name).read_bytes() for name in ob.EXPECTED_MEMBERS}
    cases = {
        "path traversal": {**{k: v for k, v in good.items() if k != "schema.json"}, "../escape.txt": b"x"},
        "extra member": {**good, "extra.txt": b"x"},
        "missing member": {k: v for k, v in good.items() if k != "schema.json"},
        "absolute path": {**{k: v for k, v in good.items() if k != "schema.json"}, "/etc/cron.d/x": b"x"},
    }
    for label, members in cases.items():
        sealed = seal_raw_tar(source, tmp_path / label.replace(" ", "-"), make_tar(members))
        with pytest.raises(ob.OffsiteBackupError, match="reviewed files|unexpected or unsafe"):
            ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / ("w-" + label.replace(" ", "-")), now=NOW)
    link_members = {k: v for k, v in good.items() if k != "schema.json"}
    sealed = seal_raw_tar(source, tmp_path / "link", make_tar(link_members, {"schema.json": "/etc/passwd"}))
    with pytest.raises(ob.OffsiteBackupError, match="unexpected or unsafe"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "w-link", now=NOW)
    assert not (tmp_path / "escape.txt").exists()


def test_freshness_limit_fails_with_an_actionable_message(source, tmp_path):
    sealed = ob.pack(source, tmp_path / "out", KEY, now=NOW)
    later = NOW + timedelta(days=30)
    with pytest.raises(ob.OffsiteBackupError, match="stopped producing fresh copies"):
        ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "w", now=later, max_age_days=10)
    ok = ob.verify_offsite(sealed["bundle"], sealed["sidecar"], KEY, tmp_path / "w2", now=NOW + timedelta(days=2), max_age_days=10)
    assert ok["backup_age_days"] == pytest.approx(2.45, abs=0.1)


# --------------------------------------------------------- fake aws / S3 ----

class FakeAws:
    """A local directory pretending to be a bucket; records every command it was given."""

    def __init__(self, root: Path, *, corrupt_on_upload: bool = False, fail_with: int = 0, hook=None,
                 versioning="Enabled", lock_days: int | None = 90):
        self.root, self.calls, self.envs = root, [], []
        self.corrupt, self.fail_with = corrupt_on_upload, fail_with
        self.hook = hook  # hook(command) -> CompletedProcess to override, or None
        self.versioning, self.lock_days = versioning, lock_days
        self.clock = NOW

    def location(self, uri: str) -> Path:
        assert uri.startswith("s3://bucket-for-tests/")
        return self.root / uri.removeprefix("s3://bucket-for-tests/")

    def __call__(self, command, env=None):
        self.calls.append(list(command))
        self.envs.append(dict(env or {}))
        assert command[0] == "aws"
        if self.hook:
            override = self.hook(command)
            if override is not None:
                return override
        if command[1:3] == ["s3api", "get-bucket-versioning"]:
            return subprocess.CompletedProcess(command, 0, json.dumps({"Status": self.versioning} if self.versioning else {}), "")
        if command[1:3] == ["s3api", "get-object-lock-configuration"]:
            if self.lock_days is None:
                return subprocess.CompletedProcess(command, 254, "", "An error occurred (ObjectLockConfigurationNotFoundError)")
            conf = {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                    "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": self.lock_days}}}}
            return subprocess.CompletedProcess(command, 0, json.dumps(conf), "")
        if self.fail_with:
            return subprocess.CompletedProcess(command, self.fail_with, "", "SECRET provider detail AccessDenied")
        if command[1:3] == ["s3", "cp"]:
            src, dst = command[3], command[4]
            if dst.startswith("s3://"):
                target = self.location(dst)
                target.parent.mkdir(parents=True, exist_ok=True)
                data = Path(src).read_bytes()
                if self.corrupt and dst.endswith(".caib"):
                    data = data[:-1] + bytes([data[-1] ^ 1])
                target.write_bytes(data)
            else:
                Path(dst).parent.mkdir(parents=True, exist_ok=True)
                Path(dst).write_bytes(self.location(src).read_bytes())
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:3] == ["s3api", "list-objects-v2"]:
            prefix = command[command.index("--prefix") + 1]
            contents = [{"Key": str(p.relative_to(self.root)), "LastModified": self.clock.isoformat().replace("+00:00", "Z"),
                         "Size": p.stat().st_size}
                        for p in sorted(self.root.rglob("*")) if p.is_file() and str(p.relative_to(self.root)).startswith(prefix)]
            return subprocess.CompletedProcess(command, 0, json.dumps({"Contents": contents}), "")
        raise AssertionError(f"unexpected aws command {command[:4]}")


CFG = ob.S3Config("bucket-for-tests")


def test_publish_uploads_then_reads_back_and_verifies_the_stored_copy(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    result = ob.publish(source, tmp_path / "work", KEY, CFG, aws, now=NOW)
    assert result["status"] == "offsite_copy_stored_and_read_back_verified"
    stored = sorted(p.name for p in (tmp_path / "bucket" / ob.OBJECT_PREFIX).iterdir())
    assert [n.endswith(".caib") for n in stored] == [True, False] and stored[0].replace(".caib", ".json") == stored[1]
    # the order matters: bundle, sidecar, then the read-back download of both
    verbs = [(c[1], c[3].startswith("s3://")) for c in aws.calls if c[1:3] == ["s3", "cp"]]
    assert verbs[:2] == [("s3", False), ("s3", False)] and verbs[2:] == [("s3", True), ("s3", True)]


def test_a_stale_primary_backup_is_not_copied_offsite_and_says_so(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    later = NOW + timedelta(days=20)  # the fixture backup was written on 2026-11-13
    with pytest.raises(ob.OffsiteBackupError, match="primary backup stopped"):
        ob.publish(source, tmp_path / "work", KEY, CFG, aws, now=later, max_source_age_days=9)
    assert aws.calls == []  # nothing was uploaded
    ok = ob.publish(source, tmp_path / "work2", KEY, CFG, aws, now=NOW, max_source_age_days=9)
    assert ok["status"] == "offsite_copy_stored_and_read_back_verified"


def test_a_corrupted_upload_is_caught_by_the_read_back(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket", corrupt_on_upload=True)
    with pytest.raises(ob.OffsiteBackupError, match="Read-back check FAILED"):
        ob.publish(source, tmp_path / "work", KEY, CFG, aws, now=NOW)


def test_provider_errors_are_summarised_without_copying_provider_text_or_secrets(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket", fail_with=255)
    with pytest.raises(ob.OffsiteBackupError) as err:
        ob.publish(source, tmp_path / "work", KEY, CFG, aws, now=NOW)
    assert "Object storage command failed" in str(err.value)
    # only an allowlisted provider error CODE is shown; the provider's free text never is
    assert "SECRET" not in str(err.value) and "provider detail" not in str(err.value) and "AccessDenied" in str(err.value)
    assert err.value.kind == "storage" and err.value.code == "AccessDenied"


def test_commands_never_carry_the_key_or_credentials_on_the_command_line(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    cfg = ob.S3Config("bucket-for-tests", "https://objects.example.net")
    ob.publish(source, tmp_path / "work", KEY, cfg, aws, now=NOW)
    flat = " ".join(" ".join(c) for c in aws.calls)
    assert KEY_TEXT not in flat and "AWS_SECRET" not in flat and "--secret" not in flat
    # the endpoint is an account-identifying URL: it travels in the child environment, never in argv
    assert not any("--endpoint-url" in c or "objects.example.net" in " ".join(c) for c in aws.calls)
    assert all(e == {"AWS_ENDPOINT_URL": "https://objects.example.net"} for e in aws.envs)


def test_fetch_picks_the_newest_complete_copy_and_ignores_unfinished_uploads(source, tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    ob.publish(source, tmp_path / "w1", KEY, CFG, aws, now=NOW)
    ob.publish(source, tmp_path / "w2", KEY, CFG, aws, now=NOW + timedelta(days=7))
    orphan = tmp_path / "bucket" / ob.OBJECT_PREFIX / "chrome-ai-appdata-20301231T000000Z-aaaaaaaaaaaa.caib"
    orphan.write_bytes(b"upload that never got its sidecar")
    copies = ob.list_copies(CFG, aws)
    assert len(copies) == 2
    name = ob.newest_copy(copies)
    assert "20261121" in name  # the later of the two, not the orphan dated 2030
    bundle, sidecar = ob.download(name, tmp_path / "dl", CFG, aws)
    assert ob.verify_offsite(bundle, sidecar, KEY, tmp_path / "w3", now=NOW + timedelta(days=8))["tables_verified"] == 9


def test_an_empty_bucket_says_what_is_wrong(tmp_path):
    aws = FakeAws(tmp_path / "bucket")
    (tmp_path / "bucket").mkdir()
    with pytest.raises(ob.OffsiteBackupError, match="No complete offsite copy"):
        ob.newest_copy(ob.list_copies(CFG, aws))


def test_download_refuses_unexpected_object_names(tmp_path):
    for name in ("../../etc/passwd", "chrome-ai-appdata-x.caib", "other.caib"):
        with pytest.raises(ob.OffsiteBackupError, match="unexpected object name"):
            ob.download(name, tmp_path, CFG, FakeAws(tmp_path))


@pytest.mark.parametrize("bucket", ["", "UPPER", "a", "has space", "x/y", "-lead", "trail-"])
def test_bucket_names_are_validated(bucket):
    with pytest.raises(ob.OffsiteBackupError, match="bucket"):
        ob.S3Config(bucket)


@pytest.mark.parametrize("endpoint", ["http://insecure.example", "https://user:pw@host.example", "https://host.example/path?x=1",
                                       "ftp://host", "https://", "file:///tmp"])
def test_endpoints_must_be_plain_https_hosts(endpoint):
    with pytest.raises(ob.OffsiteBackupError, match="https"):
        ob.S3Config("bucket-for-tests", endpoint)


# -------------------------------------------------------- configuration ----

def test_missing_configuration_lists_github_secret_names_not_values(capsys):
    env = {"AWS_ACCESS_KEY_ID": "fake-access-key-id-for-tests", ob.KEY_ENV: KEY_TEXT}
    assert ob.main(["check-configured"], env=env) == 1
    err = capsys.readouterr().err
    assert "CHROME_AI_OFFSITE_S3_BUCKET" in err and "CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY" in err
    assert "principal decision" in err and "fake-access-key-id-for-tests" not in err and KEY_TEXT not in err


def test_complete_configuration_passes_and_prints_only_names(capsys):
    env = {ob.KEY_ENV: KEY_TEXT, ob.BUCKET_ENV: "bucket-for-tests", "AWS_ACCESS_KEY_ID": "fake-access-key-id-for-tests",
           "AWS_SECRET_ACCESS_KEY": "not-a-real-secret-0123456789"}
    assert ob.main(["check-configured"], env=env) == 0
    out = capsys.readouterr().out
    assert "offsite_backup_configured" in out and "not-a-real-secret" not in out and KEY_TEXT not in out


def test_cli_publish_and_fetch_verify_round_trip_with_json_output(source, tmp_path, capsys):
    env = {ob.KEY_ENV: KEY_TEXT, ob.BUCKET_ENV: "bucket-for-tests", "AWS_ACCESS_KEY_ID": "fake-access-key-id-for-tests",
           "AWS_SECRET_ACCESS_KEY": "not-a-real-secret-0123456789"}
    aws = FakeAws(tmp_path / "bucket")
    assert ob.main(["publish", "--backup-dir", str(source), "--work-dir", str(tmp_path / "w1")], env=env, runner=aws, now=NOW) == 0
    published = json.loads(capsys.readouterr().out)
    assert published["status"] == "offsite_copy_stored_and_read_back_verified"
    assert ob.main(["fetch-verify", "--work-dir", str(tmp_path / "w2"), "--max-age-days", "10"], env=env, runner=aws,
                   now=NOW + timedelta(days=1)) == 0
    fetched = json.loads(capsys.readouterr().out)
    assert fetched["status"] == "offsite_copy_fetched_and_verified" and fetched["original_forecasts"] == 31
    assert (tmp_path / "w2" / "restored" / "manifest.json").is_file()
    assert KEY_TEXT not in json.dumps(fetched) and "not-a-real-secret" not in json.dumps(fetched)


def test_cli_failure_exits_nonzero_with_a_readable_reason(source, tmp_path, capsys):
    env = {ob.KEY_ENV: KEY_TEXT, ob.BUCKET_ENV: "bucket-for-tests", "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "y"}
    aws = FakeAws(tmp_path / "bucket")
    (tmp_path / "bucket").mkdir()
    assert ob.main(["fetch-verify", "--work-dir", str(tmp_path / "w")], env=env, runner=aws, now=NOW) == 1
    assert "offsite backup FAILED [storage]: No complete offsite copy" in capsys.readouterr().err


# ------------------------------------------------------------ retention ----

def names(days_ago: list[int], now=NOW) -> list[str]:
    return [f"chrome-ai-appdata-{(now - timedelta(days=d)):%Y%m%dT%H%M%SZ}-{i:012x}.caib" for i, d in enumerate(days_ago)]


def test_retention_always_keeps_the_newest_copies_and_never_prunes_a_short_history():
    few = names([1, 8, 15])
    plan = ob.plan_retention(few, NOW)
    assert plan["prune_candidates"] == [] and len(plan["keep"]) == 3
    one = ob.plan_retention(names([900]), NOW)
    assert one["prune_candidates"] == [] and one["keep"][0]["why"]


def test_retention_thins_old_copies_but_keeps_one_per_week_month_and_year():
    weekly = list(range(1, 400, 7))
    plan = ob.plan_retention(names(weekly), NOW, verified=names(weekly)[0])
    kept = {k["name"] for k in plan["keep"]}
    all_names = names(weekly)
    assert set(all_names[:5]) <= kept  # everything in the last 35 days
    assert plan["prune_candidates"] and set(plan["prune_candidates"]).isdisjoint(kept)
    assert len(kept) + len(plan["prune_candidates"]) == len(set(all_names))
    # at least one copy from every calendar year in range survives
    years = {n[len("chrome-ai-appdata-"):][:4] for n in kept}
    assert {"2026", "2025"} <= years
    assert "never deletes" in plan["note"] and plan["deletes_anything"] is False and plan["mode"] == "plan_only"


def test_retention_ignores_foreign_names_and_needs_a_clock_with_timezone():
    plan = ob.plan_retention(["notes.txt", "../x.caib", *names([1])], NOW)
    assert len(plan["keep"]) == 1
    with pytest.raises(ob.OffsiteBackupError):
        ob.plan_retention([], datetime(2026, 11, 14))


def test_retention_cli_from_listing_file(tmp_path, capsys):
    listing = tmp_path / "list.json"
    listing.write_text(json.dumps(names(list(range(1, 300, 7)))))
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"bundle": names([1])[0]}))
    assert ob.main(["plan-retention", "--listing-file", str(listing), "--verified-from-result", str(result)], env={},
                   now=NOW) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["prune_candidates"] and out["keep"]
