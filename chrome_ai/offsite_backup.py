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
    local absolute paths or backup content.
    """


# ---------------------------------------------------------------- keys ----

def generate_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode("ascii").rstrip("=")


def parse_key(text: str) -> bytes:
    text = (text or "").strip()
    if not text:
        raise OffsiteBackupError(
            f"{KEY_ENV} is not set. Create the GitHub Actions secret "
            f"{GITHUB_SECRET_FOR_ENV[KEY_ENV]} (see docs/OFFSITE_BACKUP.md)."
        )
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception as exc:  # binascii.Error and friends; never echo the value
        raise OffsiteBackupError(f"{KEY_ENV} is not valid urlsafe base64.") from exc
    if len(key) != KEY_BYTES:
        raise OffsiteBackupError(
            f"{KEY_ENV} must decode to exactly {KEY_BYTES} bytes; generate one with "
            "`python -m chrome_ai.offsite_backup generate-key`."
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
            "refusing to seal anything else."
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
            f"({type(exc).__name__}: {exc}). Run the private backup workflow again and inspect it."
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
    bundle_path.write_bytes(blob)
    sidecar_path.write_text(json.dumps(sidecar, indent=2, sort_keys=True) + "\n")
    return {"bundle": bundle_path, "sidecar": sidecar_path, "sidecar_data": sidecar}


def _load_sidecar(path: Path) -> dict:
    try:
        sidecar = json.loads(path.read_text())
    except Exception as exc:
        raise OffsiteBackupError("Offsite sidecar is missing or not valid JSON.") from exc
    required = {"format", "bundle_file", "created_at_utc", "ciphertext_sha256", "ciphertext_bytes",
                "key_id", "manifest_sha256", "table_rows", "original_forecast_rows", "model_sha256",
                "backup_created_at_utc"}
    if not isinstance(sidecar, dict) or not required <= set(sidecar):
        raise OffsiteBackupError("Offsite sidecar is missing required fields.")
    if (sidecar["format"] != FORMAT or not BUNDLE_RE.fullmatch(str(sidecar["bundle_file"]))
            or not SHA_RE.fullmatch(str(sidecar["ciphertext_sha256"]))
            or not SHA_RE.fullmatch(str(sidecar["manifest_sha256"]))):
        raise OffsiteBackupError("Offsite sidecar has an unexpected format or file name.")
    return sidecar


def _safe_extract(plain: bytes, destination: Path) -> None:
    if destination.exists():
        raise OffsiteBackupError("Restore work directory already exists; refusing to mix backups.")
    names = []
    total = 0
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as tar:
        members = tar.getmembers()
        if len(members) != len(EXPECTED_MEMBERS):
            raise OffsiteBackupError("Decrypted bundle does not contain exactly the reviewed files.")
        for member in members:
            if (not member.isreg() or member.name not in EXPECTED_MEMBERS or "/" in member.name
                    or member.name in names):
                raise OffsiteBackupError("Decrypted bundle contains an unexpected or unsafe member.")
            total += member.size
            if total > MAX_PLAINTEXT_BYTES:
                raise OffsiteBackupError("Decrypted bundle is larger than the offsite size limit.")
            names.append(member.name)
        destination.mkdir(parents=True)
        try:
            for member in members:
                data = tar.extractfile(member).read()
                (destination / member.name).write_bytes(data)
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise


def verify_offsite(bundle: Path, sidecar_path: Path, key: bytes, work_dir: Path, *,
                   now: datetime | None = None, max_age_days: float | None = None) -> dict:
    """Prove a stored copy is intact, decryptable and a verified backup.

    On success ``work_dir/restored`` holds the plaintext backup directory.
    """
    from cryptography.exceptions import InvalidTag

    sidecar = _load_sidecar(sidecar_path)
    if bundle.name != sidecar["bundle_file"]:
        raise OffsiteBackupError("Bundle file name does not match its sidecar.")
    if not bundle.is_file() or bundle.stat().st_size > MAX_CIPHERTEXT_BYTES:
        raise OffsiteBackupError("Sealed bundle is missing, empty or over the size limit.")
    blob = bundle.read_bytes()
    if len(blob) != sidecar["ciphertext_bytes"] or hashlib.sha256(blob).hexdigest() != sidecar["ciphertext_sha256"]:
        raise OffsiteBackupError(
            "Stored bundle does not match the digest recorded when it was written: it was truncated, "
            "corrupted or replaced. Do not rely on it; fetch an older copy and re-run the offsite backup."
        )
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 4 + NONCE_BYTES + 16:
        raise OffsiteBackupError("Sealed bundle has no valid header.")
    offset = len(MAGIC)
    header_len = int.from_bytes(blob[offset:offset + 4], "big")
    offset += 4
    if header_len <= 0 or header_len > 4096:
        raise OffsiteBackupError("Sealed bundle header length is invalid.")
    header_bytes = blob[offset:offset + header_len]
    offset += header_len
    try:
        header = json.loads(header_bytes)
    except Exception as exc:
        raise OffsiteBackupError("Sealed bundle header is not valid JSON.") from exc
    if (header.get("format") != FORMAT or header.get("key_id") != sidecar["key_id"]
            or header.get("manifest_sha256") != sidecar["manifest_sha256"]):
        raise OffsiteBackupError("Sealed bundle header disagrees with its sidecar.")
    if key_id(key) != header["key_id"]:
        raise OffsiteBackupError(
            f"Wrong encryption key: this bundle was sealed with key id {header['key_id']}, the configured "
            f"{KEY_ENV} has key id {key_id(key)}. Use the original key (it must also be in your offline password manager)."
        )
    nonce = blob[offset:offset + NONCE_BYTES]
    sealed = blob[offset + NONCE_BYTES:]
    try:
        plain = _aesgcm(key).decrypt(nonce, sealed, MAGIC + header_bytes)
    except InvalidTag as exc:
        raise OffsiteBackupError(
            "Decryption authentication failed: the bundle was modified after it was sealed. Treat this copy as untrusted."
        ) from exc
    restored = work_dir / "restored"
    work_dir.mkdir(parents=True, exist_ok=True)
    _safe_extract(plain, restored)
    try:
        summary = verify_bundle(restored)
        manifest_bytes = (restored / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        if hashlib.sha256(manifest_bytes).hexdigest() != sidecar["manifest_sha256"]:
            raise OffsiteBackupError("Restored manifest digest differs from the sidecar.")
        if {t: m["rows"] for t, m in manifest["tables"].items()} != sidecar["table_rows"]:
            raise OffsiteBackupError("Restored row counts differ from the sidecar.")
        if manifest["original_forecast_rows"] != sidecar["original_forecast_rows"]:
            raise OffsiteBackupError("Restored original forecast count differs from the sidecar.")
    except BaseException:
        shutil.rmtree(restored, ignore_errors=True)
        raise
    age_days = None
    if max_age_days is not None:
        clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        created = datetime.fromisoformat(sidecar["backup_created_at_utc"]).astimezone(timezone.utc)
        age_days = (clock - created).total_seconds() / 86400
        if age_days > max_age_days:
            shutil.rmtree(restored, ignore_errors=True)
            raise OffsiteBackupError(
                f"The newest offsite copy is {age_days:.1f} days old (limit {max_age_days:g}). "
                "The offsite backup job has stopped producing fresh copies; see the offsite backup runbook."
            )
    return {**summary, "restored_dir": restored, "key_id": header["key_id"],
            "backup_age_days": None if age_days is None else round(age_days, 2),
            "backup_created_at_utc": sidecar["backup_created_at_utc"]}


# -------------------------------------------------- object store (aws cli) ----

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class S3Config:
    def __init__(self, bucket: str, endpoint: str | None = None, prefix: str = OBJECT_PREFIX):
        if not BUCKET_RE.fullmatch(bucket or ""):
            raise OffsiteBackupError(f"{BUCKET_ENV} is not a valid bucket name.")
        if endpoint is not None and not re.fullmatch(r"https://[A-Za-z0-9.\-]+(:\d{2,5})?/?", endpoint):
            raise OffsiteBackupError(
                f"{ENDPOINT_ENV} must be a plain https:// host (no credentials, path or query)."
            )
        self.bucket, self.endpoint, self.prefix = bucket, endpoint, prefix

    @classmethod
    def from_env(cls, env: Mapping[str, str], *, need_key: bool = True) -> "S3Config":
        missing = missing_configuration(env, need_key=need_key)
        if missing:
            raise OffsiteBackupError(configuration_help(missing))
        return cls(env[BUCKET_ENV], (env.get(ENDPOINT_ENV) or "").strip() or None)

    def uri(self, name: str) -> str:
        return f"s3://{self.bucket}/{self.prefix}{name}"


def missing_configuration(env: Mapping[str, str], *, need_key: bool = True) -> list[str]:
    required = REQUIRED_SECRET_NAMES if need_key else tuple(n for n in REQUIRED_SECRET_NAMES if n != KEY_ENV)
    return [name for name in required if not (env.get(name) or "").strip()]


def configuration_help(missing: Sequence[str]) -> str:
    names = ", ".join(GITHUB_SECRET_FOR_ENV[m].split(" ")[0] for m in missing)
    return (
        f"Offsite backup is not configured: missing GitHub Actions secret(s) {names}. "
        "A principal decision is needed first: choose the destination bucket and create its credentials "
        "(docs/OFFSITE_BACKUP.md, section 'Principal decisions'). Nothing was uploaded."
    )


def subprocess_runner(args: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    # Credentials are inherited from the environment (never put on the command line).
    return subprocess.run(list(args), capture_output=True, text=True, timeout=600, check=False)


def _aws(cfg: S3Config, runner: Runner, *args: str) -> "subprocess.CompletedProcess[str]":
    command = ["aws", *args]
    if cfg.endpoint:
        command += ["--endpoint-url", cfg.endpoint]
    result = runner(command)
    if result.returncode != 0:
        raise OffsiteBackupError(
            f"Object storage command failed ({args[0]} {args[1] if len(args) > 1 else ''}, exit {result.returncode}). "
            "Check the bucket name, endpoint and credentials; the provider's message is intentionally not copied here."
        )
    return result


def upload(bundle: Path, sidecar: Path, cfg: S3Config, runner: Runner) -> None:
    """Bundle first, sidecar last: a sidecar's presence marks a complete copy."""
    _aws(cfg, runner, "s3", "cp", str(bundle), cfg.uri(bundle.name), "--only-show-errors", "--no-progress")
    _aws(cfg, runner, "s3", "cp", str(sidecar), cfg.uri(sidecar.name), "--only-show-errors", "--no-progress")


def list_copies(cfg: S3Config, runner: Runner) -> list[tuple[str, datetime]]:
    """Names of complete copies (sidecar present) with the time the *backup* object was written."""
    out = _aws(cfg, runner, "s3api", "list-objects-v2", "--bucket", cfg.bucket, "--prefix", cfg.prefix,
               "--output", "json")
    data = json.loads(out.stdout or "{}") or {}
    objects = {o["Key"][len(cfg.prefix):]: o for o in (data.get("Contents") or [])
               if o["Key"].startswith(cfg.prefix)}
    copies = []
    for name, obj in objects.items():
        if BUNDLE_RE.fullmatch(name) and name.replace(".caib", ".json") in objects:
            stamp = datetime.fromisoformat(str(obj["LastModified"]).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            copies.append((name, stamp.astimezone(timezone.utc)))
    return sorted(copies, key=lambda c: c[0])


def download(name: str, destination: Path, cfg: S3Config, runner: Runner) -> tuple[Path, Path]:
    if not BUNDLE_RE.fullmatch(name):
        raise OffsiteBackupError("Refusing to download an unexpected object name.")
    destination.mkdir(parents=True, exist_ok=True)
    sidecar = name.replace(".caib", ".json")
    for obj in (name, sidecar):
        _aws(cfg, runner, "s3", "cp", cfg.uri(obj), str(destination / obj), "--only-show-errors", "--no-progress")
    return destination / name, destination / sidecar


def newest_copy(copies: Sequence[tuple[str, datetime]]) -> str:
    if not copies:
        raise OffsiteBackupError(
            "No complete offsite copy exists in the bucket (a bundle with its sidecar). "
            "Run the offsite backup workflow and check why it has not produced one."
        )
    return max(copies, key=lambda c: c[0])[0]  # names embed the UTC time, so name order is time order


def source_age_days(backup_dir: Path, now: datetime) -> float:
    manifest = json.loads((backup_dir / "manifest.json").read_text())
    created = datetime.fromisoformat(manifest["created_at_utc"]).astimezone(timezone.utc)
    return (now.astimezone(timezone.utc) - created).total_seconds() / 86400


def publish(backup_dir: Path, work_dir: Path, key: bytes, cfg: S3Config, runner: Runner, *,
            now: datetime, max_source_age_days: float | None = None) -> dict:
    """Seal, upload, then re-download and verify what is actually stored."""
    if max_source_age_days is not None:
        verify_bundle(backup_dir)  # a corrupt directory must not be mistaken for a merely old one
        age = source_age_days(backup_dir, now)
        if age > max_source_age_days:
            raise OffsiteBackupError(
                f"The newest private backup is {age:.1f} days old (limit {max_source_age_days:g}); copying a stale backup "
                "offsite would hide that the primary backup stopped. Run the private backup workflow first."
            )
    sealed = pack(backup_dir, work_dir / "sealed", key, now=now)
    upload(sealed["bundle"], sealed["sidecar"], cfg, runner)
    got_bundle, got_sidecar = download(sealed["bundle"].name, work_dir / "readback", cfg, runner)
    if got_bundle.read_bytes() != sealed["bundle"].read_bytes():
        raise OffsiteBackupError(
            "Read-back check FAILED: the object stored in the bucket is not byte-identical to what was uploaded. "
            "The offsite copy is NOT usable. Re-run; if it repeats, check the destination provider."
        )
    result = verify_offsite(got_bundle, got_sidecar, key, work_dir / "readback-verified", now=now)
    shutil.rmtree(result.pop("restored_dir"), ignore_errors=True)
    return {"status": "offsite_copy_stored_and_read_back_verified", "bundle": sealed["bundle"].name,
            "ciphertext_bytes": sealed["sidecar_data"]["ciphertext_bytes"], **result}


# ---------------------------------------------------------------- retention ----

class RetentionPolicy:
    """Grandfather-father-son plan. Nothing here deletes anything."""

    min_keep = 4
    keep_all_days = 35
    weekly_weeks = 12
    monthly_months = 24


def _stamp(name: str) -> datetime:
    return datetime.strptime(name[len("chrome-ai-appdata-"):len("chrome-ai-appdata-") + 16], "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc)


def plan_retention(names: Sequence[str], now: datetime, policy: type[RetentionPolicy] = RetentionPolicy) -> dict:
    if now.tzinfo is None or now.utcoffset() is None:
        raise OffsiteBackupError("Retention planning needs a timezone-aware clock.")
    ordered = sorted({n for n in names if BUNDLE_RE.fullmatch(n)}, reverse=True)  # newest first
    keep: dict[str, str] = {}
    for name in ordered[: policy.min_keep]:
        keep[name] = "newest copies are always kept"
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
    prune = [n for n in ordered if n not in keep]
    return {"keep": [{"name": n, "why": keep[n]} for n in ordered if n in keep],
            "prune_candidates": prune,
            "note": "Plan only. Nothing is deleted by this tool; prefer bucket lifecycle rules plus Object Lock."}


# ---------------------------------------------------------------------- CLI ----

def _emit(obj: Mapping) -> None:
    print(json.dumps(obj, sort_keys=True, default=str))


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
    p = sub.add_parser("fetch-verify", help="Download the newest copy, decrypt and verify it (restore path).")
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--max-age-days", type=float, default=None)
    p = sub.add_parser("plan-retention", help="Print which copies a retention policy would keep or prune.")
    p.add_argument("--listing-file", type=Path, help="JSON list of bundle names; default: list the bucket.")
    args = parser.parse_args(argv)
    try:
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
            if args.listing_file:
                names = json.loads(args.listing_file.read_text())
            else:
                names = [n for n, _ in list_copies(S3Config.from_env(environ, need_key=False), runner)]
            _emit(plan_retention(names, clock))
            return 0
        key = parse_key(environ.get(KEY_ENV, ""))
        cfg = S3Config.from_env(environ)
        if args.command == "publish":
            _emit(publish(args.backup_dir, args.work_dir, key, cfg, runner, now=clock,
                          max_source_age_days=args.max_source_age_days))
            return 0
        if args.command == "fetch-verify":
            name = newest_copy(list_copies(cfg, runner))
            bundle, sidecar = download(name, args.work_dir / "download", cfg, runner)
            result = verify_offsite(bundle, sidecar, key, args.work_dir, now=clock, max_age_days=args.max_age_days)
            result["restored_dir"] = "restored"
            _emit({"status": "offsite_copy_fetched_and_verified", "bundle": name, **result})
            return 0
    except OffsiteBackupError as exc:
        print(f"offsite backup FAILED: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
