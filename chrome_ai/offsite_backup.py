"""Encrypted, off-primary copy of the verified Chrome-AI app-data backup.

Why: the weekly backup lives in a private GitHub Actions artifact (90-day
retention, same provider as the code and the scheduler). This module adds an
independent, long-retention copy at a *different* provider (any S3-compatible
bucket) without ever trusting that provider with plaintext:

1. ``pack``    - re-verify the backup directory, then seal it with AES-256-GCM
                 into one ``.caib`` file plus a small JSON sidecar (no data,
                 no secrets: row counts, digests, key id).
2. ``publish`` - upload bundle then sidecar, then DOWNLOAD IT AGAIN, decrypt and
                 re-verify the copy that is actually stored. An upload is not a
                 backup until the stored bytes verify.
3. ``fetch-verify`` - the restore path: download the newest copy, check digest,
                 decrypt, run the same offline verifier; the output directory can
                 be fed to ``restore_drill`` (disposable Postgres only).

Secrets are only ever read from environment variables by name; they are never
printed, logged, written to the sidecar or put in exceptions. Losing
``CHROME_AI_OFFSITE_BACKUP_KEY`` makes every offsite copy unrecoverable, which
is why ``generate-key`` is explicit about where the key must also be kept.

Scope: application data only (same as ``private_cloud_backup``). Not PITR, not
roles/DDL, not a full database image.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time
from typing import Callable, Mapping, Sequence

from .private_cloud_backup import TABLE_PK, verify_bundle

FORMAT = "chrome-ai-offsite-backup-v1"
MAGIC = b"CAIB1\n"
KEY_ENV = "CHROME_AI_OFFSITE_BACKUP_KEY"
BUCKET_ENV = "CHROME_AI_OFFSITE_S3_BUCKET"
ENDPOINT_ENV = "CHROME_AI_OFFSITE_S3_ENDPOINT"
REQUIRED_SECRET_NAMES = (
    KEY_ENV,
    BUCKET_ENV,
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)
# GitHub secret names (what the principal creates) mapped to the env names above.
GITHUB_SECRET_FOR_ENV = {
    KEY_ENV: "CHROME_AI_OFFSITE_BACKUP_KEY",
    BUCKET_ENV: "CHROME_AI_OFFSITE_S3_BUCKET",
    ENDPOINT_ENV: "CHROME_AI_OFFSITE_S3_ENDPOINT (optional; needed for R2/B2/MinIO)",
    "AWS_ACCESS_KEY_ID": "CHROME_AI_OFFSITE_S3_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY": "CHROME_AI_OFFSITE_S3_SECRET_ACCESS_KEY",
}
OBJECT_PREFIX = "chrome-ai/appdata-backups/"
MAX_CIPHERTEXT_BYTES = 256 * 1024 * 1024
MAX_PLAINTEXT_BYTES = 512 * 1024 * 1024
KEY_BYTES = 32
NONCE_BYTES = 12
EXPECTED_MEMBERS = frozenset(
    {"manifest.json", "schema.json", *(f"{table}.jsonl.gz" for table in TABLE_PK)}
)
BUNDLE_RE = re.compile(r"^chrome-ai-appdata-\d{8}T\d{6}Z-[0-9a-f]{12}\.caib$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class OffsiteBackupError(ValueError):
    """A failure with a message that says what happened and what to do.

    Messages never contain keys, credentials, endpoints with credentials,
    local absolute paths or backup content. ``kind`` is a stable machine-readable
    class: config, storage, partial, corrupt, wrong_key, stale, source, error.
    """

    def __init__(self, message: str, kind: str = "error", *, code: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.code = code


# ---------------------------------------------------------------- keys ----

def generate_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode("ascii").rstrip("=")


def parse_key(text: str) -> bytes:
    text = (text or "").strip()
    if not text:
        raise OffsiteBackupError(
            f"{KEY_ENV} is not set. Create the GitHub Actions secret "
            f"{GITHUB_SECRET_FOR_ENV[KEY_ENV]} (see docs/OFFSITE_BACKUP.md).", "config"
        )
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception as exc:  # binascii.Error and friends; never echo the value
        raise OffsiteBackupError(f"{KEY_ENV} is not valid urlsafe base64.", "config") from None
    if len(key) != KEY_BYTES:
        raise OffsiteBackupError(
            f"{KEY_ENV} must decode to exactly {KEY_BYTES} bytes; generate one with "
            "`python -m chrome_ai.offsite_backup generate-key`.", "config"
        )
    return key


def key_id(key: bytes) -> str:
    """Short public fingerprint so a wrong key is diagnosable without revealing it."""
    return hashlib.sha256(b"chrome-ai-offsite-key-id-v1" + key).hexdigest()[:16]


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


# ----------------------------------------------------------- tar / seal ----

def _tar_backup_directory(folder: Path) -> bytes:
    present = {p.name for p in folder.iterdir()}
    if present != set(EXPECTED_MEMBERS):
        extra, missing = sorted(present - EXPECTED_MEMBERS), sorted(EXPECTED_MEMBERS - present)
        raise OffsiteBackupError(
            f"Backup directory contents are not the reviewed eleven files (unexpected={extra}, missing={missing}); "
            "refusing to seal anything else.", "source"
        )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(EXPECTED_MEMBERS):
            path = folder / name
            if path.is_symlink() or not path.is_file():
                raise OffsiteBackupError("Backup member is not a regular file.")
            data = path.read_bytes()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o600
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    blob = buffer.getvalue()
    if len(blob) > MAX_PLAINTEXT_BYTES:
        raise OffsiteBackupError("Backup is larger than the offsite size limit; nothing was sealed.")
    return blob


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    """Write via a temp file so an interrupted run never leaves a half-written bundle or sidecar."""
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def pack(backup_dir: Path, out_dir: Path, key: bytes, *, now: datetime,
         nonce: bytes | None = None) -> dict:
    """Verify, seal and describe a backup. Returns paths and the public sidecar."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise OffsiteBackupError("Offsite backup time must be timezone-aware.")
    try:
        verify_bundle(backup_dir)
    except Exception as exc:
        raise OffsiteBackupError(
            "The source backup failed its own verification, so it will NOT be copied offsite "
            f"({type(exc).__name__}: {exc}). Run the private backup workflow again and inspect it.", "source"
        ) from exc
    manifest_bytes = (backup_dir / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    created = now.astimezone(timezone.utc)
    plain = _tar_backup_directory(backup_dir)
    header = {
        "format": FORMAT,
        "key_id": key_id(key),
        "manifest_sha256": manifest_sha,
        "created_at_utc": created.isoformat(),
        "cipher": "AES-256-GCM",
    }
    header_bytes = _canonical(header)
    nonce = nonce if nonce is not None else os.urandom(NONCE_BYTES)
    if len(nonce) != NONCE_BYTES:
        raise OffsiteBackupError("Bad nonce length.")
    aad = MAGIC + header_bytes
    sealed = _aesgcm(key).encrypt(nonce, plain, aad)
    blob = MAGIC + len(header_bytes).to_bytes(4, "big") + header_bytes + nonce + sealed
    if len(blob) > MAX_CIPHERTEXT_BYTES:
        raise OffsiteBackupError("Sealed bundle exceeds the offsite size limit.")
    name = f"chrome-ai-appdata-{created:%Y%m%dT%H%M%SZ}-{manifest_sha[:12]}.caib"
    sidecar = {
        "format": FORMAT,
        "bundle_file": name,
        "created_at_utc": created.isoformat(),
        "backup_created_at_utc": manifest["created_at_utc"],
        "ciphertext_sha256": hashlib.sha256(blob).hexdigest(),
        "ciphertext_bytes": len(blob),
        "key_id": key_id(key),
        "manifest_sha256": manifest_sha,
        "model_sha256": manifest["model_sha256"],
        "original_forecast_rows": manifest["original_forecast_rows"],
        "table_rows": {t: m["rows"] for t, m in sorted(manifest["tables"].items())},
        "cipher": "AES-256-GCM",
        "scope": "private_application_data_not_full_postgres_or_PITR",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_path, sidecar_path = out_dir / name, out_dir / name.replace(".caib", ".json")
    if bundle_path.exists() or sidecar_path.exists():
        raise OffsiteBackupError("Refusing to overwrite an existing sealed bundle.")
    _atomic_write(bundle_path, blob)
    _atomic_write(sidecar_path, (json.dumps(sidecar, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return {"bundle": bundle_path, "sidecar": sidecar_path, "sidecar_data": sidecar}


def _load_sidecar(path: Path) -> dict:
    try:
        sidecar = json.loads(path.read_text())
    except Exception:
        raise OffsiteBackupError("Offsite sidecar is missing or not valid JSON.", "corrupt") from None
    required = {"format", "bundle_file", "created_at_utc", "ciphertext_sha256", "ciphertext_bytes",
                "key_id", "manifest_sha256", "table_rows", "original_forecast_rows", "model_sha256",
                "backup_created_at_utc"}
    if not isinstance(sidecar, dict) or not required <= set(sidecar):
        raise OffsiteBackupError("Offsite sidecar is missing required fields.", "corrupt")
    if (sidecar["format"] != FORMAT or not BUNDLE_RE.fullmatch(str(sidecar["bundle_file"]))
            or not SHA_RE.fullmatch(str(sidecar["ciphertext_sha256"]))
            or not SHA_RE.fullmatch(str(sidecar["manifest_sha256"]))
            or not isinstance(sidecar["ciphertext_bytes"], int) or isinstance(sidecar["ciphertext_bytes"], bool)
            or not isinstance(sidecar["table_rows"], dict) or not isinstance(sidecar["key_id"], str)):
        raise OffsiteBackupError("Offsite sidecar has an unexpected format or file name.", "corrupt")
    return sidecar


def _safe_extract(plain: bytes, destination: Path) -> None:
    if destination.exists():
        raise OffsiteBackupError("Restore work directory already exists; refusing to mix backups.", "error")
    names = []
    total = 0
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as tar:
        members = tar.getmembers()
        if len(members) != len(EXPECTED_MEMBERS):
            raise OffsiteBackupError("Decrypted bundle does not contain exactly the reviewed files.", "corrupt")
        for member in members:
            if (not member.isreg() or member.name not in EXPECTED_MEMBERS or "/" in member.name
                    or member.name in names):
                raise OffsiteBackupError("Decrypted bundle contains an unexpected or unsafe member.", "corrupt")
            total += member.size
            if total > MAX_PLAINTEXT_BYTES:
                raise OffsiteBackupError("Decrypted bundle is larger than the offsite size limit.", "corrupt")
            names.append(member.name)
        destination.mkdir(parents=True)
        try:
            for member in members:
                data = tar.extractfile(member).read()
                (destination / member.name).write_bytes(data)
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise


def _parse_time(text) -> datetime:
    value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp without UTC offset")
    return value.astimezone(timezone.utc)


MAX_FUTURE_SKEW_DAYS = 1.0


def verify_offsite(bundle: Path, sidecar_path: Path, key: bytes, work_dir: Path, *,
                   now: datetime | None = None, max_age_days: float | None = None) -> dict:
    """Prove a stored copy is intact, decryptable and a verified backup.

    On success ``work_dir/restored`` holds the plaintext backup directory. Every failure, including
    malformed or hostile input, is an ``OffsiteBackupError``; nothing else escapes.
    """
    try:
        return _verify_offsite(bundle, sidecar_path, key, work_dir, now=now, max_age_days=max_age_days)
    except OffsiteBackupError:
        raise
    except Exception as exc:  # hostile or damaged input must never surface as a raw traceback
        shutil.rmtree(work_dir / "restored", ignore_errors=True)
        raise OffsiteBackupError(
            f"The offsite copy is malformed ({type(exc).__name__}); do not rely on it. Fetch an older copy.",
            "corrupt") from None


def _verify_offsite(bundle: Path, sidecar_path: Path, key: bytes, work_dir: Path, *,
                    now: datetime | None, max_age_days: float | None) -> dict:
    from cryptography.exceptions import InvalidTag

    sidecar = _load_sidecar(sidecar_path)
    if bundle.name != sidecar["bundle_file"]:
        raise OffsiteBackupError("Bundle file name does not match its sidecar.", "corrupt")
    if not bundle.is_file() or bundle.stat().st_size > MAX_CIPHERTEXT_BYTES:
        raise OffsiteBackupError("Sealed bundle is missing, empty or over the size limit.", "corrupt")
    blob = bundle.read_bytes()
    if len(blob) != sidecar["ciphertext_bytes"] or hashlib.sha256(blob).hexdigest() != sidecar["ciphertext_sha256"]:
        raise OffsiteBackupError(
            "Stored bundle does not match the digest recorded when it was written: it was truncated, "
            "corrupted or replaced. Do not rely on it; fetch an older copy and re-run the offsite backup.",
            "corrupt")
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 4 + NONCE_BYTES + 16:
        raise OffsiteBackupError("Sealed bundle has no valid header.", "corrupt")
    offset = len(MAGIC)
    header_len = int.from_bytes(blob[offset:offset + 4], "big")
    offset += 4
    if header_len <= 0 or header_len > 4096 or offset + header_len + NONCE_BYTES + 16 > len(blob):
        raise OffsiteBackupError("Sealed bundle header length is invalid.", "corrupt")
    header_bytes = blob[offset:offset + header_len]
    offset += header_len
    try:
        header = json.loads(header_bytes)
    except Exception:
        raise OffsiteBackupError("Sealed bundle header is not valid JSON.", "corrupt") from None
    if not isinstance(header, dict):
        raise OffsiteBackupError("Sealed bundle header is not a JSON object.", "corrupt")
    if (header.get("format") != FORMAT or header.get("key_id") != sidecar["key_id"]
            or header.get("manifest_sha256") != sidecar["manifest_sha256"]):
        raise OffsiteBackupError("Sealed bundle header disagrees with its sidecar.", "corrupt")
    if key_id(key) != header["key_id"]:
        raise OffsiteBackupError(
            f"Wrong encryption key: this bundle was sealed with key id {header['key_id']}, the configured "
            f"{KEY_ENV} has key id {key_id(key)}. Use the original key (it must also be in your offline password manager).",
            "wrong_key")
    nonce = blob[offset:offset + NONCE_BYTES]
    sealed = blob[offset + NONCE_BYTES:]
    try:
        plain = _aesgcm(key).decrypt(nonce, sealed, MAGIC + header_bytes)
    except InvalidTag:
        raise OffsiteBackupError(
            "Decryption authentication failed: the bundle was modified after it was sealed. Treat this copy as untrusted.",
            "corrupt") from None
    # The file name, which the newest-copy choice relies on, must agree with the AUTHENTICATED header time.
    sealed_at = _parse_time(header.get("created_at_utc"))
    if _stamp(bundle.name) != sealed_at.replace(microsecond=0):
        raise OffsiteBackupError("Bundle name does not match the time it was sealed: it was renamed. Treat it as untrusted.",
                                 "corrupt")
    restored = work_dir / "restored"
    work_dir.mkdir(parents=True, exist_ok=True)
    _safe_extract(plain, restored)
    try:
        try:
            summary = verify_bundle(restored)
        except Exception as exc:
            raise OffsiteBackupError(
                f"The decrypted backup failed its own verification ({type(exc).__name__}: {exc}). Do not restore from it.",
                "corrupt") from None
        manifest_bytes = (restored / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        if hashlib.sha256(manifest_bytes).hexdigest() != sidecar["manifest_sha256"]:
            raise OffsiteBackupError("Restored manifest digest differs from the sidecar.", "corrupt")
        if {t: m["rows"] for t, m in manifest["tables"].items()} != sidecar["table_rows"]:
            raise OffsiteBackupError("Restored row counts differ from the sidecar.", "corrupt")
        if manifest["original_forecast_rows"] != sidecar["original_forecast_rows"]:
            raise OffsiteBackupError("Restored original forecast count differs from the sidecar.", "corrupt")
        # Age comes from the AUTHENTICATED manifest, never from the editable sidecar.
        backup_created = _parse_time(manifest["created_at_utc"])
        if _parse_time(sidecar["backup_created_at_utc"]) != backup_created:
            raise OffsiteBackupError("The sidecar's backup time disagrees with the sealed manifest: the sidecar was edited.",
                                     "corrupt")
        clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        age_days = (clock - backup_created).total_seconds() / 86400
        if age_days < -MAX_FUTURE_SKEW_DAYS:
            raise OffsiteBackupError("The backup is dated in the future: the clock or the copy is wrong. Treat it as untrusted.",
                                     "corrupt")
        if max_age_days is not None and age_days > max_age_days:
            raise OffsiteBackupError(
                f"The newest offsite copy is {age_days:.1f} days old (limit {max_age_days:g}). "
                "The offsite backup job has stopped producing fresh copies; see the offsite backup runbook.", "stale")
    except BaseException:
        shutil.rmtree(restored, ignore_errors=True)
        raise
    return {**summary, "restored_dir": restored, "key_id": header["key_id"],
            "backup_age_days": round(age_days, 2),
            "backup_created_at_utc": manifest["created_at_utc"]}


# -------------------------------------------------- object store (aws cli) ----

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

LOOPBACK_TEST_ENV = "CHROME_AI_OFFSITE_TEST_ALLOW_LOOPBACK_HTTP"  # tests only; no workflow sets it
# The ONLY aws sub-commands this module can ever run. There is deliberately no delete, rm, lifecycle or
# object-lock write here: a CI credential that can only put, get and list cannot erase history, and neither can this code.
ALLOWED_AWS_VERBS = frozenset({
    ("s3", "cp"),
    ("s3api", "list-objects-v2"),
    ("s3api", "get-bucket-versioning"),
    ("s3api", "get-object-lock-configuration"),
})
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (2.0, 8.0)
_sleep = time.sleep

# Provider error CODES we recognise (a fixed allowlist: only the code is ever shown, never the provider's text).
PERMANENT_AWS_ERRORS = {
    "AccessDenied": "the credential is valid but lacks permission on this bucket/prefix (it needs put, get and list)",
    "AllAccessDisabled": "access to the bucket is disabled at the provider",
    "NoSuchBucket": "the bucket name is wrong or the bucket was deleted",
    "InvalidAccessKeyId": "the access key id is not known to the provider (revoked, mistyped or wrong provider/endpoint)",
    "SignatureDoesNotMatch": "the secret access key is wrong, or the endpoint/region does not match the credential",
    "InvalidToken": "the credential token is invalid",
    "ExpiredToken": "the credential has expired",
    "RequestTimeTooSkewed": "the runner clock and the provider disagree by too much",
    "AuthorizationHeaderMalformed": "the region does not match the bucket (set the CHROME_AI_OFFSITE_S3_REGION variable)",
    "ObjectLockConfigurationNotFoundError": "Object Lock is not configured on this bucket",
    "NoSuchKey": "the requested object does not exist",
    "Unable to locate credentials": "no credentials reached the aws CLI",
}
TRANSIENT_AWS_ERRORS = ("SlowDown", "RequestTimeout", "ServiceUnavailable", "InternalError", "Could not connect",
                        "Connection reset", "timed out", "Read timeout", "Max retries")


def classify_aws_failure(stderr: str) -> tuple[str | None, bool]:
    """(known error code or None, is it worth retrying). Never returns provider text."""
    text = stderr or ""
    for code in PERMANENT_AWS_ERRORS:
        if code in text:
            return code, False
    for code in TRANSIENT_AWS_ERRORS:
        if code.lower() in text.lower():
            return code, True
    return None, False


class S3Config:
    def __init__(self, bucket: str, endpoint: str | None = None, prefix: str = OBJECT_PREFIX, *,
                 allow_loopback_http: bool = False):
        if not BUCKET_RE.fullmatch(bucket or ""):
            raise OffsiteBackupError(f"{BUCKET_ENV} is not a valid bucket name.", "config")
        if endpoint is not None:
            https = re.fullmatch(r"https://[A-Za-z0-9.\-]+(:\d{2,5})?/?", endpoint)
            loopback = allow_loopback_http and re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d{2,5})?/?", endpoint)
            if not (https or loopback):
                raise OffsiteBackupError(
                    f"{ENDPOINT_ENV} must be a plain https:// host (no credentials, path or query).", "config")
            endpoint = endpoint.rstrip("/")
        self.bucket, self.endpoint, self.prefix = bucket, endpoint, prefix

    @classmethod
    def from_env(cls, env: Mapping[str, str], *, need_key: bool = True) -> "S3Config":
        missing = missing_configuration(env, need_key=need_key)
        if missing:
            raise OffsiteBackupError(configuration_help(missing), "config")
        return cls(env[BUCKET_ENV].strip(), (env.get(ENDPOINT_ENV) or "").strip() or None,
                   allow_loopback_http=env.get(LOOPBACK_TEST_ENV) == "1")

    def uri(self, name: str) -> str:
        return f"s3://{self.bucket}/{self.prefix}{name}"

    def child_env(self) -> dict[str, str]:
        """Extra environment for the aws CLI. The endpoint travels here, NOT on the command line."""
        return {"AWS_ENDPOINT_URL": self.endpoint} if self.endpoint else {}


def missing_configuration(env: Mapping[str, str], *, need_key: bool = True) -> list[str]:
    required = REQUIRED_SECRET_NAMES if need_key else tuple(n for n in REQUIRED_SECRET_NAMES if n != KEY_ENV)
    return [name for name in required if not (env.get(name) or "").strip()]


def configuration_help(missing: Sequence[str]) -> str:
    names = ", ".join(GITHUB_SECRET_FOR_ENV[m].split(" ")[0] for m in missing)
    return (
        f"Offsite backup is not configured: missing or empty GitHub Actions secret(s) {names}. "
        "A principal decision is needed first: choose the destination bucket and create its credentials "
        "(docs/ACTIVATION_CHECKLIST.md). Nothing was uploaded."
    )


def subprocess_runner(args: Sequence[str], env: Mapping[str, str] | None = None) -> "subprocess.CompletedProcess[str]":
    # Credentials are inherited from the environment (never put on the command line).
    child = {**os.environ, **env} if env else None
    return subprocess.run(list(args), capture_output=True, text=True, timeout=600, check=False, env=child)


def _aws(cfg: S3Config, runner: Runner, *args: str) -> "subprocess.CompletedProcess[str]":
    verb = tuple(args[:2])
    if verb not in ALLOWED_AWS_VERBS:
        raise OffsiteBackupError(f"Internal safeguard: aws {' '.join(verb)} is not an allowed operation.", "error")
    command = ["aws", *args]
    env = cfg.child_env()
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        code: str | None = None
        transient = False
        try:
            result = runner(command, env=env or None)
        except FileNotFoundError:
            raise OffsiteBackupError("The aws CLI is not installed on this machine (GitHub's ubuntu runners include it).",
                                     "config") from None
        except subprocess.TimeoutExpired:
            code, transient = "timed out", True
        except OSError as exc:
            raise OffsiteBackupError(f"The aws CLI could not be started ({type(exc).__name__}).", "storage") from None
        else:
            if result.returncode == 0:
                return result
            code, transient = classify_aws_failure(result.stderr)
        if transient and attempt < RETRY_ATTEMPTS:
            _sleep(RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)])
            continue
        what = f"{verb[0]} {verb[1]}"
        hint = PERMANENT_AWS_ERRORS.get(code or "", "")
        detail = f"provider error {code}: {hint}" if hint else (
            f"transient error ({code}) persisted after {attempt} attempts" if code else
            "the provider's message is intentionally not copied here")
        raise OffsiteBackupError(
            f"Object storage command failed ({what}): {detail}. Check the bucket name, endpoint and credentials.",
            "storage", code=code)
    raise AssertionError("unreachable")


def preflight(cfg: S3Config, runner: Runner) -> None:
    """Prove the bucket is reachable with the configured credentials BEFORE anything is sealed or uploaded."""
    list_objects(cfg, runner)


def list_objects(cfg: S3Config, runner: Runner) -> dict[str, dict]:
    out = _aws(cfg, runner, "s3api", "list-objects-v2", "--bucket", cfg.bucket, "--prefix", cfg.prefix,
               "--output", "json")
    try:
        data = json.loads(out.stdout or "{}") or {}
        objects = {}
        for obj in data.get("Contents") or []:
            if str(obj["Key"]).startswith(cfg.prefix):
                stamp = datetime.fromisoformat(str(obj["LastModified"]).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                objects[str(obj["Key"])[len(cfg.prefix):]] = {"size": int(obj.get("Size", -1)),
                                                              "modified": stamp.astimezone(timezone.utc)}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OffsiteBackupError("The bucket listing could not be read (unexpected response from the provider).",
                                 "storage") from None
    return objects


def audit_objects(objects: Mapping[str, dict]) -> dict:
    """Classify what is in the bucket. Only bundle+sidecar pairs are copies; the rest is reported, never trusted."""
    bundles = {n for n in objects if BUNDLE_RE.fullmatch(n)}
    sidecars = {n for n in objects if n.endswith(".json") and BUNDLE_RE.fullmatch(n[:-5] + ".caib")}
    complete = sorted(b for b in bundles if b.replace(".caib", ".json") in sidecars)
    return {
        "complete": complete,
        "orphan_bundles": sorted(b for b in bundles if b not in complete),
        "orphan_sidecars": sorted(s for s in sidecars if s.replace(".json", ".caib") not in bundles),
    }


def upload(bundle: Path, sidecar: Path, cfg: S3Config, runner: Runner) -> None:
    """Bundle first, sidecar last: the sidecar is the commit marker, so an interrupted run never looks complete."""
    _aws(cfg, runner, "s3", "cp", str(bundle), cfg.uri(bundle.name), "--only-show-errors", "--no-progress")
    try:
        _aws(cfg, runner, "s3", "cp", str(sidecar), cfg.uri(sidecar.name), "--only-show-errors", "--no-progress")
    except OffsiteBackupError as exc:
        raise OffsiteBackupError(
            f"The bundle {bundle.name} was uploaded but its commit marker (sidecar) was not, so this copy is NOT complete "
            "and restores will ignore it. It is harmless; the next run creates a fresh complete copy "
            f"(remove the stranded object with a lifecycle rule or by hand). Cause: {exc}",
            "partial", code=exc.code) from None


def confirm_committed(cfg: S3Config, runner: Runner, bundle: Path, sidecar: Path) -> None:
    """After upload, the listing must show BOTH objects at exactly the sizes written (no partial objects)."""
    objects = list_objects(cfg, runner)
    for path in (bundle, sidecar):
        got = objects.get(path.name)
        if got is None:
            raise OffsiteBackupError(f"{path.name} is not present in the bucket after upload: the copy is not committed.",
                                     "partial")
        if got["size"] != path.stat().st_size:
            raise OffsiteBackupError(
                f"{path.name} is {got['size']} bytes in the bucket but {path.stat().st_size} bytes were written: "
                "a partial object. The copy is NOT usable; re-run.", "partial")


def list_copies(cfg: S3Config, runner: Runner) -> list[tuple[str, datetime]]:
    """Names of complete copies (sidecar present) with the time the *backup* object was written."""
    objects = list_objects(cfg, runner)
    return sorted(((n, objects[n]["modified"]) for n in audit_objects(objects)["complete"]), key=lambda c: c[0])


def download(name: str, destination: Path, cfg: S3Config, runner: Runner) -> tuple[Path, Path]:
    if not BUNDLE_RE.fullmatch(name):
        raise OffsiteBackupError("Refusing to download an unexpected object name.", "error")
    destination.mkdir(parents=True, exist_ok=True)
    sidecar = name.replace(".caib", ".json")
    for obj in (name, sidecar):
        _aws(cfg, runner, "s3", "cp", cfg.uri(obj), str(destination / obj), "--only-show-errors", "--no-progress")
        if not (destination / obj).is_file():
            raise OffsiteBackupError(f"{obj} was not downloaded.", "storage")
    return destination / name, destination / sidecar


def newest_copy(copies: Sequence[tuple[str, datetime]]) -> str:
    if not copies:
        raise OffsiteBackupError(
            "No complete offsite copy exists in the bucket (a bundle with its sidecar). "
            "Run the offsite backup workflow and check why it has not produced one.", "storage")
    return max(copies, key=lambda c: c[0])[0]  # names embed the UTC time, so name order is time order


def source_age_days(backup_dir: Path, now: datetime) -> float:
    manifest = json.loads((backup_dir / "manifest.json").read_text())
    created = datetime.fromisoformat(manifest["created_at_utc"]).astimezone(timezone.utc)
    return (now.astimezone(timezone.utc) - created).total_seconds() / 86400


FALLBACK_KINDS = frozenset({"corrupt", "partial", "storage"})


def fetch_verify(cfg: S3Config, runner: Runner, key: bytes, work_dir: Path, *, now: datetime,
                 max_age_days: float | None = None, name: str | None = None, fallback_older: int = 0) -> dict:
    """Restore path. Newest complete copy by default; never silently falls back unless asked to.

    ``fallback_older=N`` lets a disaster restore walk back over up to N damaged copies and reports each skipped one.
    A wrong key or a stale newest copy never triggers fallback (older copies cannot fix either).
    """
    complete = audit_objects(list_objects(cfg, runner))["complete"]
    if name is not None:
        if name not in complete:
            raise OffsiteBackupError("The requested copy is not a complete copy in the bucket.", "storage")
        candidates = [name]
    else:
        newest_copy([(n, now) for n in complete])  # raises the "no complete copy" error
        candidates = list(reversed(complete))[: 1 + max(0, fallback_older)]
    skipped = []
    for index, candidate in enumerate(candidates):
        try:
            bundle, sidecar = download(candidate, work_dir / "download", cfg, runner)
            result = verify_offsite(bundle, sidecar, key, work_dir, now=now, max_age_days=max_age_days)
        except OffsiteBackupError as exc:
            if exc.kind not in FALLBACK_KINDS or index == len(candidates) - 1:
                if skipped:
                    raise OffsiteBackupError(f"{exc} Also skipped damaged newer copies: "
                                             f"{', '.join(s['name'] for s in skipped)}.", exc.kind) from None
                raise
            skipped.append({"name": candidate, "reason": exc.kind})
            continue
        return {**result, "bundle": candidate, "fallback_used": bool(skipped), "skipped_copies": skipped}
    raise AssertionError("unreachable")


def bucket_posture(cfg: S3Config, runner: Runner) -> dict:
    """Best-effort, read-only look at versioning and Object Lock. Never raises: the minimal put/get/list policy
    deliberately cannot read these, so 'unknown' is a normal answer."""
    posture: dict = {"versioning": "unknown", "object_lock": "unknown", "default_retention_days": None, "warnings": []}
    try:
        data = json.loads(_aws(cfg, runner, "s3api", "get-bucket-versioning", "--bucket", cfg.bucket,
                               "--output", "json").stdout or "{}") or {}
        posture["versioning"] = "enabled" if data.get("Status") == "Enabled" else "not_enabled"
    except (OffsiteBackupError, ValueError, AttributeError):
        pass
    try:
        data = json.loads(_aws(cfg, runner, "s3api", "get-object-lock-configuration", "--bucket", cfg.bucket,
                               "--output", "json").stdout or "{}") or {}
        conf = data.get("ObjectLockConfiguration") or {}
        posture["object_lock"] = "enabled" if conf.get("ObjectLockEnabled") == "Enabled" else "disabled"
        retention = ((conf.get("Rule") or {}).get("DefaultRetention") or {})
        days = retention.get("Days") or (int(retention["Years"]) * 365 if retention.get("Years") else None)
        posture["default_retention_days"] = int(days) if days else None
        posture["default_retention_mode"] = retention.get("Mode")
    except OffsiteBackupError as exc:
        if exc.code == "ObjectLockConfigurationNotFoundError":
            posture["object_lock"] = "disabled"
    except (ValueError, AttributeError, TypeError):
        pass
    unknown = "could not be read with these credentials (expected with the minimal put/get/list policy): check it in the provider console"
    if posture["versioning"] == "not_enabled":
        posture["warnings"].append("Bucket versioning is NOT enabled: an overwritten or deleted copy cannot be recovered.")
    elif posture["versioning"] == "unknown":
        posture["warnings"].append(f"Versioning {unknown}.")
    if posture["object_lock"] == "disabled":
        posture["warnings"].append("Object Lock is NOT enabled: a leaked credential with delete rights could erase every copy.")
    elif posture["object_lock"] == "unknown":
        posture["warnings"].append(f"Object Lock {unknown}.")
    elif not posture["default_retention_days"]:
        posture["warnings"].append("Object Lock is enabled but has no default retention period.")
    return posture


def publish(backup_dir: Path, work_dir: Path, key: bytes, cfg: S3Config, runner: Runner, *,
            now: datetime, max_source_age_days: float | None = None) -> dict:
    """Seal, upload, then re-download and verify what is actually stored.

    Order, so a failure leaves nothing misleading: (1) local source checks, (2) bucket reachable, (3) seal,
    (4) bundle upload, (5) sidecar upload = commit marker, (6) listing shows both at the exact sizes, (7) read-back,
    byte compare, decrypt, verify.
    """
    if max_source_age_days is not None:
        try:
            verify_bundle(backup_dir)  # a corrupt directory must not be mistaken for a merely old one
            age = source_age_days(backup_dir, now)
        except Exception as exc:
            raise OffsiteBackupError(
                f"The source backup could not be verified ({type(exc).__name__}); nothing was copied. "
                "Run the private backup workflow again.", "source") from None
        if age > max_source_age_days:
            raise OffsiteBackupError(
                f"The newest private backup is {age:.1f} days old (limit {max_source_age_days:g}); copying a stale backup "
                "offsite would hide that the primary backup stopped. Run the private backup workflow first.", "stale")
    preflight(cfg, runner)
    sealed = pack(backup_dir, work_dir / "sealed", key, now=now)
    upload(sealed["bundle"], sealed["sidecar"], cfg, runner)
    confirm_committed(cfg, runner, sealed["bundle"], sealed["sidecar"])
    got_bundle, got_sidecar = download(sealed["bundle"].name, work_dir / "readback", cfg, runner)
    if got_bundle.read_bytes() != sealed["bundle"].read_bytes():
        raise OffsiteBackupError(
            "Read-back check FAILED: the object stored in the bucket is not byte-identical to what was uploaded. "
            "The offsite copy is NOT usable. Re-run; if it repeats, check the destination provider.", "corrupt")
    result = verify_offsite(got_bundle, got_sidecar, key, work_dir / "readback-verified", now=now)
    shutil.rmtree(result.pop("restored_dir"), ignore_errors=True)
    audit = audit_objects(list_objects(cfg, runner))
    return {"status": "offsite_copy_stored_and_read_back_verified", "bundle": sealed["bundle"].name,
            "ciphertext_bytes": sealed["sidecar_data"]["ciphertext_bytes"], **result,
            "complete_copies_in_bucket": len(audit["complete"]),
            "stranded_objects": audit["orphan_bundles"] + audit["orphan_sidecars"],
            "bucket_posture": bucket_posture(cfg, runner)}


# ---------------------------------------------------------------- retention ----

class RetentionPolicy:
    """Grandfather-father-son plan. Nothing here deletes anything."""

    min_keep = 4
    keep_all_days = 35
    weekly_weeks = 12
    monthly_months = 24
    max_newest_age_days = 10  # if the newest copy is older, the pipeline is broken: keep everything


def _stamp(name: str) -> datetime:
    return datetime.strptime(name[len("chrome-ai-appdata-"):len("chrome-ai-appdata-") + 16], "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc)


def plan_retention(names: Sequence[str], now: datetime, policy: type[RetentionPolicy] = RetentionPolicy, *,
                   verified: str | None = None, object_lock_days: int | None = None) -> dict:
    """What a retention policy WOULD keep or prune. Plan only: this module cannot delete (see ALLOWED_AWS_VERBS).

    Safeguards: the newest ``min_keep`` copies and the newest VERIFIED copy are always kept; no pruning is proposed
    unless a verified copy is named, it exists in the listing, and the newest copy is fresh (a broken pipeline must
    never be allowed to thin out the last good copies). With Object Lock, each candidate shows when it becomes deletable.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise OffsiteBackupError("Retention planning needs a timezone-aware clock.", "error")
    ordered = sorted({n for n in names if BUNDLE_RE.fullmatch(n)}, reverse=True)  # newest first
    keep: dict[str, str] = {}
    for name in ordered[: policy.min_keep]:
        keep[name] = "newest copies are always kept"
    if verified in ordered:
        keep[verified] = "the newest verified copy is never pruned"
    seen_week, seen_month, seen_year = set(), set(), set()
    for name in ordered:
        when = _stamp(name)
        age = now - when
        iso = when.isocalendar()
        week_key, month_key = (iso[0], iso[1]), (when.year, when.month)
        if age <= timedelta(days=policy.keep_all_days):
            keep.setdefault(name, f"within {policy.keep_all_days} days")
        if age <= timedelta(weeks=policy.weekly_weeks) and week_key not in seen_week:
            seen_week.add(week_key)
            keep.setdefault(name, "newest of its week (recent weeks)")
        if age <= timedelta(days=31 * policy.monthly_months) and month_key not in seen_month:
            seen_month.add(month_key)
            keep.setdefault(name, "newest of its month (recent months)")
        if when.year not in seen_year:
            seen_year.add(when.year)
            keep.setdefault(name, "newest of its year (kept indefinitely)")
    withheld = None
    if verified is None:
        withheld = "no verified copy was named (use --verified-from-result with the publish result): proposing nothing"
    elif verified not in ordered:
        withheld = "the named verified copy is not in the bucket listing: proposing nothing"
    elif ordered and now - _stamp(ordered[0]) > timedelta(days=policy.max_newest_age_days):
        withheld = (f"the newest copy is older than {policy.max_newest_age_days} days, so the offsite backup is not "
                    "producing fresh copies: proposing nothing until it does")
    candidates = [n for n in ordered if n not in keep]
    prune = [] if withheld else candidates
    details = {}
    if object_lock_days:
        for n in prune:
            until = _stamp(n) + timedelta(days=object_lock_days)
            details[n] = {"locked_until_at_least": until.isoformat(), "deletable_now": until <= now}
    return {"mode": "plan_only", "deletes_anything": False,
            "keep": [{"name": n, "why": keep[n]} for n in ordered if n in keep],
            "prune_candidates": prune, "prune_details": details, "withheld_reason": withheld,
            "held_back": candidates if withheld else [],
            "object_lock_default_retention_days": object_lock_days,
            "note": "Plan only. This tool never deletes. Use bucket lifecycle rules, which Object Lock overrides, "
                    "and never give the CI credential delete rights."}


# ---------------------------------------------------------------------- CLI ----

def _emit(obj: Mapping) -> None:
    print(json.dumps(obj, sort_keys=True, default=str))


def _verified_name(path: Path | None) -> str | None:
    if not path:
        return None
    try:
        name = json.loads(path.read_text())["bundle"]
    except Exception:
        raise OffsiteBackupError("The publish result file is missing or unreadable.", "error") from None
    return name if isinstance(name, str) and BUNDLE_RE.fullmatch(name) else None


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None,
         runner: Runner = subprocess_runner, now: datetime | None = None) -> int:
    environ = os.environ if env is None else env
    clock = now or datetime.now(timezone.utc)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("generate-key", help="Print a new random key (store it in the password manager AND the GitHub secret).")
    sub.add_parser("check-configured", help="Fail with the exact missing secret names; prints no values.")
    p = sub.add_parser("pack", help="Verify and seal a backup directory locally.")
    p.add_argument("--backup-dir", type=Path, required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p = sub.add_parser("verify", help="Verify a sealed copy that is already on disk.")
    p.add_argument("--bundle", type=Path, required=True)
    p.add_argument("--sidecar", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--max-age-days", type=float)
    p = sub.add_parser("publish", help="Seal, upload, read back and verify.")
    p.add_argument("--backup-dir", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--max-source-age-days", type=float, default=None,
                   help="Refuse to copy a primary backup older than this (the workflow uses 9).")
    p.add_argument("--result-file", type=Path, help="Write the (non-secret) result JSON here for later steps.")
    p = sub.add_parser("fetch-verify", help="Download the newest copy, decrypt and verify it (restore path).")
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--max-age-days", type=float, default=None)
    p.add_argument("--name", help="Restore this specific complete copy instead of the newest.")
    p.add_argument("--fallback-older", type=int, default=0,
                   help="Disaster restore only: walk back over up to N damaged newer copies (each is reported).")
    p = sub.add_parser("plan-retention", help="Print which copies a retention policy would keep or prune (never deletes).")
    p.add_argument("--listing-file", type=Path, help="JSON list of bundle names; default: list the bucket.")
    p.add_argument("--verified-from-result", type=Path, help="The publish --result-file naming the verified copy.")
    p.add_argument("--object-lock-days", type=int, help="With --listing-file: the bucket's default retention in days.")
    sub.add_parser("bucket-posture", help="Read-only report of versioning and Object Lock (best effort).")
    args = parser.parse_args(argv)
    try:
        return _run(args, environ, runner, clock)
    except OffsiteBackupError as exc:
        print(f"offsite backup FAILED [{exc.kind}]: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # never a traceback: it could carry argument or environment values
        print(f"offsite backup FAILED [error]: unexpected {type(exc).__name__}; no details are printed because they "
              "could contain secrets. Re-run locally with the same inputs to investigate.", file=sys.stderr)
        return 1


def _run(args, environ, runner, clock) -> int:
    if args.command == "generate-key":
        print(generate_key())
        print(
            "Store this value in your offline password manager AND as the GitHub Actions secret "
            f"{GITHUB_SECRET_FOR_ENV[KEY_ENV]}. If it is lost, every offsite copy is unrecoverable.",
            file=sys.stderr,
        )
        return 0
    if args.command == "check-configured":
        missing = missing_configuration(environ)
        if missing:
            print(configuration_help(missing), file=sys.stderr)
            return 1
        parse_key(environ.get(KEY_ENV, ""))
        S3Config.from_env(environ)  # validates bucket and endpoint syntax too
        _emit({"status": "offsite_backup_configured", "secrets_present": sorted(REQUIRED_SECRET_NAMES)})
        return 0
    if args.command == "pack":
        sealed = pack(args.backup_dir, args.out_dir, parse_key(environ.get(KEY_ENV, "")), now=clock)
        _emit({"status": "sealed", "bundle": sealed["bundle"].name,
               "ciphertext_bytes": sealed["sidecar_data"]["ciphertext_bytes"]})
        return 0
    if args.command == "verify":
        result = verify_offsite(args.bundle, args.sidecar, parse_key(environ.get(KEY_ENV, "")), args.work_dir,
                                now=clock, max_age_days=args.max_age_days)
        result["restored_dir"] = "restored"
        _emit({"status": "offsite_copy_verified", **result})
        return 0
    if args.command == "plan-retention":
        object_lock_days = args.object_lock_days
        if args.listing_file:
            names = json.loads(args.listing_file.read_text())
        else:
            cfg = S3Config.from_env(environ, need_key=False)
            names = [n for n, _ in list_copies(cfg, runner)]
            object_lock_days = bucket_posture(cfg, runner).get("default_retention_days")
        _emit(plan_retention(names, clock, verified=_verified_name(args.verified_from_result),
                             object_lock_days=object_lock_days))
        return 0
    if args.command == "bucket-posture":
        _emit(bucket_posture(S3Config.from_env(environ, need_key=False), runner))
        return 0
    key = parse_key(environ.get(KEY_ENV, ""))
    cfg = S3Config.from_env(environ)
    if args.command == "publish":
        result = publish(args.backup_dir, args.work_dir, key, cfg, runner, now=clock,
                         max_source_age_days=args.max_source_age_days)
        _emit(result)
        if args.result_file:
            args.result_file.parent.mkdir(parents=True, exist_ok=True)
            args.result_file.write_text(json.dumps({"bundle": result["bundle"]}) + "\n")
        return 0
    if args.command == "fetch-verify":
        result = fetch_verify(cfg, runner, key, args.work_dir, now=clock, max_age_days=args.max_age_days,
                              name=args.name, fallback_older=args.fallback_older)
        result["restored_dir"] = "restored"
        _emit({"status": "offsite_copy_fetched_and_verified", **result})
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
