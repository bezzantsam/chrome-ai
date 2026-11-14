"""Offline end-to-end rehearsal of the whole backup chain with REAL components and no cloud account:

    seeded PostgreSQL  ->  real exporter (private_cloud_backup.write_backup)  ->  AES-256-GCM seal
    ->  upload through the real `aws` CLI to an S3-compatible fake  ->  download  ->  decrypt + verify
    ->  restore into a SECOND disposable PostgreSQL database (restore_drill)  ->  independent verification
    (row counts, content fingerprints, schema, keys).

What it needs (it skips cleanly, with the reason, when something is missing; set CHROME_AI_REQUIRE_INTEGRATION=1 to make a
missing prerequisite a FAILURE, e.g. in activation CI):
  * PostgreSQL server binaries (initdb, pg_ctl, postgres): on PATH, in /usr/lib/postgresql/*/bin (GitHub's ubuntu
    runners have them), or in a directory named by CHROME_AI_TEST_PG_BIN. A throwaway cluster is created in a temp dir.
  * psycopg and cryptography (requirements-cloud.txt).
  * Object store, first match wins per backend, both exercised when available:
      - "moto": `moto_server` plus a real `aws` CLI (an S3-compatible HTTP server on 127.0.0.1)
      - "fake-cli": a tiny `aws` stand-in script on disk backed by a directory (always available)
    Extra tool directories can be given with CHROME_AI_TEST_TOOLS_DIRS (os.pathsep separated).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import glob
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import time

import pytest

from integration_gate import require_module, unavailable, required  # noqa: E402

psycopg = require_module("psycopg")
require_module("cryptography")

from chrome_ai import offsite_backup as ob  # noqa: E402
from chrome_ai import private_cloud_backup as backup  # noqa: E402
from chrome_ai import restore_drill  # noqa: E402

REQUIRE = required()


def tool_dirs() -> list[str]:
    return [d for d in os.environ.get("CHROME_AI_TEST_TOOLS_DIRS", "").split(os.pathsep) if d]


def find_pg_bin() -> Path | None:
    candidates = [os.environ.get("CHROME_AI_TEST_PG_BIN", "")]
    found = shutil.which("initdb")
    if found:
        candidates.append(str(Path(found).parent))
    candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True)
    for candidate in candidates:
        if candidate and all((Path(candidate) / name).is_file() for name in ("initdb", "pg_ctl", "postgres")):
            return Path(candidate)
    return None


def find_tool(name: str) -> str | None:
    return shutil.which(name, path=os.pathsep.join([*tool_dirs(), os.environ.get("PATH", "")]))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# --------------------------------------------------------------- postgres ----

SEED_SQL = """
create schema chrome_ai;
create table chrome_ai.project_identity (project_ref text primary key, note text not null);
create table chrome_ai.model_versions (model_sha256 text primary key, spec jsonb not null, created_at timestamptz not null);
create table chrome_ai.private_artifacts (sha256 text primary key, content bytea not null, label text not null);
create table chrome_ai.source_blobs (sha256 text primary key, content bytea not null);
create table chrome_ai.source_captures (capture_id text primary key,
    sha256 text not null references chrome_ai.source_blobs (sha256),
    accepted_at_utc timestamptz not null, metadata jsonb not null, byte_count bigint not null);
create table chrome_ai.forecast_issuances (run_id text primary key, issued_on date not null, accepted boolean not null);
create table chrome_ai.forecast_predictions (prediction_id text primary key,
    run_id text not null references chrome_ai.forecast_issuances (run_id),
    day date not null, value numeric(12,4) not null, score double precision, note text);
create table chrome_ai.wdfw_2027_daily_candidates (candidate_id text primary key, payload jsonb not null);
create table chrome_ai.provisional_2027_evaluation_snapshots (snapshot_id text primary key, payload jsonb not null);
alter table chrome_ai.project_identity enable row level security, force row level security;
alter table chrome_ai.model_versions enable row level security, force row level security;
alter table chrome_ai.private_artifacts enable row level security, force row level security;
alter table chrome_ai.source_blobs enable row level security, force row level security;
alter table chrome_ai.source_captures enable row level security, force row level security;
alter table chrome_ai.forecast_issuances enable row level security, force row level security;
alter table chrome_ai.forecast_predictions enable row level security, force row level security;
alter table chrome_ai.wdfw_2027_daily_candidates enable row level security, force row level security;
alter table chrome_ai.provisional_2027_evaluation_snapshots enable row level security, force row level security;
"""

MODEL_BLOB = b"synthetic frozen model bytes for the integration test " * 40


def seed(conn) -> dict[str, int]:
    rng = random.Random(20261113)
    conn.execute(SEED_SQL)
    conn.execute("insert into chrome_ai.project_identity values (%s, %s)", (backup.PROJECT_REF, "synthétique ✓"))
    conn.execute("insert into chrome_ai.model_versions values (%s, %s::jsonb, %s)",
                 (hashlib.sha256(MODEL_BLOB).hexdigest(), json.dumps({"kind": "synthetic", "w": [0.5, 1.25, -3]}),
                  datetime(2026, 11, 11, 8, 34, 14, tzinfo=timezone.utc)))
    blobs = [MODEL_BLOB, rng.randbytes(180_000), b"<html>official report</html>", b""]
    for blob in blobs:
        digest = hashlib.sha256(blob).hexdigest()
        conn.execute("insert into chrome_ai.source_blobs values (%s, %s)", (digest, blob))
    conn.execute("insert into chrome_ai.private_artifacts values (%s, %s, %s)",
                 (hashlib.sha256(MODEL_BLOB).hexdigest(), MODEL_BLOB, "frozen model"))
    for index, blob in enumerate(blobs):
        conn.execute("insert into chrome_ai.source_captures values (%s, %s, %s, %s::jsonb, %s)",
                     (f"capture-{index:03d}", hashlib.sha256(blob).hexdigest(),
                      datetime(2026, 11, 12, 1, index, 7, 123456, tzinfo=timezone.utc),
                      json.dumps({"i": index, "tags": ["a", "ü"], "nested": {"ok": True, "n": None}}), len(blob)))
    conn.execute("insert into chrome_ai.forecast_issuances values (%s, %s, %s)", (backup.ORIGINAL_RUN, "2026-11-11", True))
    conn.execute("insert into chrome_ai.forecast_issuances values (%s, %s, %s)", ("20261113T000000Z-later", "2026-11-13", True))
    for i in range(31):
        conn.execute("insert into chrome_ai.forecast_predictions values (%s, %s, %s, %s, %s, %s)",
                     (f"prediction-{i:03d}", backup.ORIGINAL_RUN, datetime(2027, 1, 1) + timedelta(days=i),
                      f"{rng.uniform(0, 500):.4f}", rng.choice([None, 0.5, 1.25, -2.0]), "naïve " * (i % 3)))
    conn.execute("insert into chrome_ai.forecast_predictions values ('prediction-later-0', '20261113T000000Z-later', "
                 "'2027-02-01', 12.5, null, null)")
    conn.execute("insert into chrome_ai.wdfw_2027_daily_candidates values ('cand-1', '{\"a\": 1.5}')")
    conn.execute("insert into chrome_ai.provisional_2027_evaluation_snapshots values ('snap-1', '[1, 2, 3]')")
    conn.commit()
    return {table: conn.execute(f"select count(*) from chrome_ai.{table}").fetchone()[0] for table in backup.TABLE_PK}


class Postgres:
    def __init__(self, bindir: Path, root: Path):
        self.bin, self.root, self.port = bindir, root, free_port()
        self.data, self.sock = root / "data", Path(tempfile.mkdtemp(prefix="pgs"))

    def start(self):
        run = lambda *cmd: subprocess.run([str(c) for c in cmd], check=True, capture_output=True, text=True)  # noqa: E731
        run(self.bin / "initdb", "-D", self.data, "-U", "postgres", "--auth=trust", "-E", "UTF8", "--locale=C", "--no-sync")
        run(self.bin / "pg_ctl", "-D", self.data, "-l", self.root / "pg.log", "-w", "-t", "60", "-o",
            f"-c listen_addresses=127.0.0.1 -p {self.port} -k {self.sock} -c fsync=off -c max_connections=20", "start")

    def stop(self):
        subprocess.run([str(self.bin / "pg_ctl"), "-D", str(self.data), "-m", "immediate", "-w", "stop"],
                       capture_output=True, text=True)
        shutil.rmtree(self.sock, ignore_errors=True)

    def dsn(self, database: str) -> str:
        return f"postgresql://postgres@127.0.0.1:{self.port}/{database}"


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    bindir = find_pg_bin()
    if bindir is None:
        unavailable("PostgreSQL server binaries (initdb, pg_ctl, postgres) not found; set CHROME_AI_TEST_PG_BIN")
    server = Postgres(bindir, tmp_path_factory.mktemp("pg"))
    try:
        server.start()
    except subprocess.CalledProcessError as exc:
        server.stop()
        unavailable(f"could not start a throwaway PostgreSQL ({(exc.stderr or '')[:200]})")
    with psycopg.connect(server.dsn("postgres"), autocommit=True) as admin:
        admin.execute("create database primary_source")
        admin.execute(f"create database {restore_drill.DB_NAME}")
    yield server
    server.stop()


@pytest.fixture(scope="module")
def primary(pg):
    """The 'production' stand-in: a seeded database that the real exporter reads."""
    with psycopg.connect(pg.dsn("primary_source")) as conn:
        return seed(conn)


@pytest.fixture()
def fresh_rehearsal_db(pg):
    """restore_drill refuses to overwrite a schema, so each restore gets a clean database of the required name."""
    with psycopg.connect(pg.dsn("postgres"), autocommit=True) as admin:
        admin.execute(f"drop database if exists {restore_drill.DB_NAME} with (force)")
        admin.execute(f"create database {restore_drill.DB_NAME}")
    return pg.dsn(restore_drill.DB_NAME)


# ----------------------------------------------------------- object stores ----

FAKE_AWS = '''#!{python}
"""Stand-in for the `aws` CLI: s3 cp and a few s3api reads over a directory. Logs argv and the endpoint env var."""
import json, os, pathlib, shutil, sys, datetime
argv = sys.argv[1:]
root = pathlib.Path(os.environ["FAKE_S3_ROOT"])
with open(root.parent / "aws-calls.jsonl", "a") as log:
    log.write(json.dumps({{"argv": argv, "endpoint_env": os.environ.get("AWS_ENDPOINT_URL")}}) + "\\n")
if not os.environ.get("AWS_ACCESS_KEY_ID") or not os.environ.get("AWS_SECRET_ACCESS_KEY"):
    sys.stderr.write("Unable to locate credentials\\n"); sys.exit(253)
def path(uri):
    assert uri.startswith("s3://"), uri
    bucket, _, key = uri[5:].partition("/")
    return root / bucket / key
if argv[:2] == ["s3", "cp"]:
    src, dst = argv[2], argv[3]
    if dst.startswith("s3://"):
        target = path(dst); target.parent.mkdir(parents=True, exist_ok=True); tmp = target.with_name(target.name + ".tmp")
        shutil.copyfile(src, tmp); os.replace(tmp, target)
    else:
        source = path(src)
        if not source.is_file():
            sys.stderr.write("An error occurred (NoSuchKey) when calling the GetObject operation\\n"); sys.exit(1)
        pathlib.Path(dst).parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(source, dst)
elif argv[:2] == ["s3api", "list-objects-v2"]:
    bucket, prefix = argv[argv.index("--bucket") + 1], argv[argv.index("--prefix") + 1]
    base = root / bucket
    items = []
    for p in sorted(base.rglob("*")) if base.exists() else []:
        key = str(p.relative_to(base))
        if p.is_file() and key.startswith(prefix) and not key.endswith(".tmp"):
            when = datetime.datetime.fromtimestamp(p.stat().st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            items.append({{"Key": key, "LastModified": when, "Size": p.stat().st_size}})
    print(json.dumps({{"Contents": items}}))
elif argv[:2] == ["s3api", "get-bucket-versioning"]:
    print(json.dumps({{"Status": "Enabled"}}))
elif argv[:2] == ["s3api", "get-object-lock-configuration"]:
    sys.stderr.write("An error occurred (ObjectLockConfigurationNotFoundError)\\n"); sys.exit(254)
else:
    sys.stderr.write("unsupported: " + " ".join(argv[:2]) + "\\n"); sys.exit(2)
'''


class Store:
    """What a backend gives the tests: environment, a way to reset/inspect the bucket, and an object overwrite."""

    def __init__(self, name, env, path_dirs, bucket, root=None, calls=None, aws_cmd=None):
        self.name, self.env, self.path_dirs, self.bucket = name, env, path_dirs, bucket
        self.root, self.calls, self.aws_cmd = root, calls, aws_cmd

    def objects(self) -> list[str]:
        if self.root is not None:
            base = self.root / self.bucket
            return sorted(str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()) if base.exists() else []
        out = subprocess.run(self.aws_cmd("s3api", "list-objects-v2", "--bucket", self.bucket, "--output", "json"),
                             capture_output=True, text=True, env=self.process_env(), check=True).stdout
        return sorted(o["Key"] for o in (json.loads(out or "{}") or {}).get("Contents") or [])

    def process_env(self) -> dict[str, str]:
        return {**os.environ, **self.env, "PATH": os.pathsep.join([*self.path_dirs, os.environ["PATH"]])}

    def overwrite(self, key: str, data: bytes, tmp: Path) -> None:
        if self.root is not None:
            (self.root / self.bucket / key).write_bytes(data)
            return
        local = tmp / "overwrite.bin"
        local.write_bytes(data)
        # Moto accepts any credential, but the CLI refuses to run without one. A developer box usually has AWS_* variables in
        # the ambient environment (which hid this); a clean CI runner does not, so the helper must not depend on them.
        env = {"AWS_ACCESS_KEY_ID": "testing-moto", "AWS_SECRET_ACCESS_KEY": "testing-moto", "AWS_EC2_METADATA_DISABLED": "true",
               **self.process_env()}
        subprocess.run(self.aws_cmd("s3", "cp", str(local), f"s3://{self.bucket}/{key}", "--only-show-errors"),
                       env=env, check=True, capture_output=True)


def make_fake_store(tmp_path: Path, bucket: str) -> Store:
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    script = bindir / "aws"
    script.write_text(FAKE_AWS.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    root = tmp_path / "s3root"
    (root / bucket).mkdir(parents=True)
    env = {"FAKE_S3_ROOT": str(root), ob.ENDPOINT_ENV: "https://objects.fake-provider.example.net"}
    return Store("fake-cli", env, [str(bindir)], bucket, root=root, calls=tmp_path / "aws-calls.jsonl")


@pytest.fixture(scope="module")
def moto_server():
    aws, moto = find_tool("aws"), find_tool("moto_server")
    if not aws or not moto:
        yield None  # a generator fixture must yield even when unavailable; tests then skip cleanly
        return
    port = free_port()
    proc = subprocess.Popen([moto, "-H", "127.0.0.1", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)
    else:
        proc.kill()
        yield None
        return
    yield {"port": port, "aws": aws, "dirs": [str(Path(aws).parent), str(Path(moto).parent)]}
    proc.terminate()
    proc.wait(timeout=10)


def make_moto_store(server, bucket: str) -> Store:
    endpoint = f"http://127.0.0.1:{server['port']}"
    env = {ob.ENDPOINT_ENV: endpoint, ob.LOOPBACK_TEST_ENV: "1", "AWS_DEFAULT_REGION": "us-east-1"}

    def aws_cmd(*args):
        return [server["aws"], *args, "--endpoint-url", endpoint]
    store = Store("moto", env, server["dirs"], bucket, aws_cmd=aws_cmd)
    base = {**os.environ, "AWS_ACCESS_KEY_ID": "testing-moto", "AWS_SECRET_ACCESS_KEY": "testing-moto",
            "AWS_DEFAULT_REGION": "us-east-1"}
    for command in (["s3api", "create-bucket", "--bucket", bucket, "--object-lock-enabled-for-bucket"],
                    ["s3api", "put-object-lock-configuration", "--bucket", bucket, "--object-lock-configuration",
                     '{"ObjectLockEnabled":"Enabled","Rule":{"DefaultRetention":{"Mode":"GOVERNANCE","Days":1}}}']):
        subprocess.run(aws_cmd(*command), env=base, check=True, capture_output=True)
    return store


@pytest.fixture(params=["fake-cli", "moto"])
def store(request, tmp_path, moto_server):
    bucket = f"it-{request.param}-{tmp_path.name[-10:]}".lower().replace("_", "-")
    if request.param == "fake-cli":
        return make_fake_store(tmp_path, bucket)
    if moto_server is None:
        unavailable("moto_server and the aws CLI are not installed (pip install 'moto[server]' awscli)")
    return make_moto_store(moto_server, bucket)


# ------------------------------------------------------------------ helpers ----

SECRET_ACCESS = "integration-secret-access-key-SENTINEL-77aa"
ACCESS_ID = "integration-access-key-id-SENTINEL-55bb"


@pytest.fixture()
def wired(monkeypatch, store):
    """Environment the real CLI will see, set the way a GitHub step would set it."""
    key = ob.generate_key()
    env = {ob.KEY_ENV: key, ob.BUCKET_ENV: store.bucket, "AWS_ACCESS_KEY_ID": ACCESS_ID,
           "AWS_SECRET_ACCESS_KEY": SECRET_ACCESS, **store.env}
    if store.name == "fake-cli":
        env.pop("FAKE_S3_ROOT")
    for name, value in {**env, "FAKE_S3_ROOT": store.env.get("FAKE_S3_ROOT", "")}.items():
        if name == "FAKE_S3_ROOT" and not value:
            continue
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PATH", os.pathsep.join([*store.path_dirs, os.environ["PATH"]]))
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    return env, key


@pytest.fixture()
def exported(monkeypatch, pg, primary, tmp_path):
    """Run the REAL exporter against the seeded database; returns the verified backup directory."""
    monkeypatch.setattr(backup, "MODEL_SHA", hashlib.sha256(MODEL_BLOB).hexdigest())
    monkeypatch.setattr(backup, "verify_connection", lambda conn: None)  # project identity is a Supabase-specific guard
    monkeypatch.setattr(backup, "read_frozen_model", lambda conn: MODEL_BLOB)
    destination = tmp_path / "primary-backup"
    with psycopg.connect(pg.dsn("primary_source")) as conn:
        result = backup.write_backup(conn, destination, now=datetime.now(timezone.utc) - timedelta(hours=2))
    assert result["tables_verified"] == 9 and result["original_forecasts"] == 31
    return destination


def cli(args, env, capsys, now=None):
    code = ob.main(args, env=env, runner=ob.subprocess_runner, now=now)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def last_json(text: str) -> dict:
    return json.loads(text.strip().splitlines()[-1])


def fingerprint(conn, schema: str, table: str, key: str) -> str:
    return conn.execute(
        f"select md5(coalesce(string_agg(t::text, E'\\n' order by t.{key}), '')) from {schema}.{table} t").fetchone()[0]


def columns(conn, schema: str):
    return conn.execute(
        "select table_name, column_name, data_type, is_nullable from information_schema.columns "
        "where table_schema=%s order by table_name, ordinal_position", (schema,)).fetchall()


def run_restore(monkeypatch, capsys, dsn: str, folder: Path) -> dict:
    monkeypatch.setenv("RESTORE_DRILL_DATABASE_URL", dsn)
    restore_drill.main(["--backup-dir", str(folder)])
    return last_json(capsys.readouterr().out)


# -------------------------------------------------------------------- tests ----

def test_backup_upload_download_decrypt_restore_and_verify_end_to_end(
        store, wired, exported, primary, pg, fresh_rehearsal_db, tmp_path, monkeypatch, capsys):
    env, key = wired
    now = datetime.now(timezone.utc)

    # 1+2. seal and upload the real export through the real aws CLI, read the stored copy back, verify it
    code, out, err = cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "publish"),
                          "--max-source-age-days", "9", "--result-file", str(tmp_path / "result.json")], env, capsys, now)
    assert code == 0, err
    published = last_json(out)
    assert published["status"] == "offsite_copy_stored_and_read_back_verified" and published["tables_verified"] == 9
    assert published["complete_copies_in_bucket"] == 1 and published["stranded_objects"] == []
    stored = [k for k in store.objects() if k.startswith(ob.OBJECT_PREFIX)]
    assert [k.endswith(".caib") for k in stored] == [True, False]  # bundle then its commit marker
    if store.name == "moto":
        assert published["bucket_posture"]["object_lock"] == "enabled" and published["bucket_posture"]["default_retention_days"] == 1

    # the provider never sees plaintext: scan what is actually stored
    if store.root is not None:
        for key_name in stored:
            stored_bytes = (store.root / store.bucket / key_name).read_bytes()
            assert MODEL_BLOB[:30] not in stored_bytes and b"official report" not in stored_bytes
            assert key.encode() not in stored_bytes

    # 3. retention planning is read-only and deletes nothing
    code, out, err = cli(["plan-retention", "--verified-from-result", str(tmp_path / "result.json")],
                         {k: v for k, v in env.items() if k != ob.KEY_ENV}, capsys, now)
    plan = last_json(out)
    assert code == 0 and plan["deletes_anything"] is False and plan["prune_candidates"] == []
    assert [k for k in store.objects() if k.startswith(ob.OBJECT_PREFIX)] == stored

    # 4. a different machine: only the env secrets, an empty work dir; download, decrypt, verify freshness
    code, out, err = cli(["fetch-verify", "--work-dir", str(tmp_path / "restore-machine"), "--max-age-days", "10"], env, capsys, now)
    assert code == 0, err
    fetched = last_json(out)
    assert fetched["status"] == "offsite_copy_fetched_and_verified" and fetched["fallback_used"] is False
    restored_dir = tmp_path / "restore-machine" / "restored"
    for name in ("manifest.json", "schema.json"):  # byte-identical to what the exporter wrote
        assert (restored_dir / name).read_bytes() == (exported / name).read_bytes()
    for table in backup.TABLE_PK:
        assert (restored_dir / f"{table}.jsonl.gz").read_bytes() == (exported / f"{table}.jsonl.gz").read_bytes()

    # 5. restore into the disposable PostgreSQL (the real drill: PK/FK, row-wise SHA-256 round trip)
    report = run_restore(monkeypatch, capsys, fresh_rehearsal_db, restored_dir)
    assert report["status"] == "disposable_postgres_app_data_restored_and_sha_verified"
    assert report["restored_tables"] == 9 and report["restored_forecasts_original"] == 31
    assert report["validated_primary_keys"] == 9 and report["validated_foreign_keys"] >= 2

    # 6. independent verification, not trusting the drill: counts, content fingerprints, schema, keys
    sidecar = json.loads(next((tmp_path / "restore-machine" / "download").glob("*.json")).read_text())
    with psycopg.connect(pg.dsn("primary_source")) as source, psycopg.connect(fresh_rehearsal_db) as restored:
        for table, pk in backup.TABLE_PK.items():
            expected = primary[table]
            assert sidecar["table_rows"][table] == expected
            assert source.execute(f"select count(*) from chrome_ai.{table}").fetchone()[0] == expected
            assert restored.execute(f"select count(*) from {restore_drill.SCHEMA}.{table}").fetchone()[0] == expected
            assert fingerprint(restored, restore_drill.SCHEMA, table, pk) == fingerprint(source, "chrome_ai", table, pk), table
        assert columns(restored, restore_drill.SCHEMA) == columns(source, "chrome_ai")  # schema (names, types, nullability)
        pk_count = restored.execute(
            "select count(*) from pg_constraint c join pg_namespace n on c.connamespace=n.oid "
            "where n.nspname=%s and c.contype='p'", (restore_drill.SCHEMA,)).fetchone()[0]
        fk_count = restored.execute(
            "select count(*) from pg_constraint c join pg_namespace n on c.connamespace=n.oid "
            "where n.nspname=%s and c.contype='f'", (restore_drill.SCHEMA,)).fetchone()[0]
        assert pk_count == 9 and fk_count == source.execute(
            "select count(*) from pg_constraint c join pg_namespace n on c.connamespace=n.oid "
            "where n.nspname='chrome_ai' and c.contype='f'").fetchone()[0]
        # the original bytes survived the whole chain exactly
        blob = restored.execute(f"select content from {restore_drill.SCHEMA}.source_blobs where sha256=%s",
                                (hashlib.sha256(MODEL_BLOB).hexdigest(),)).fetchone()[0]
        assert bytes(blob) == MODEL_BLOB
    print(f"INTEGRATION[{store.name}] rows={sum(primary.values())} tables=9 ciphertext_bytes={published['ciphertext_bytes']} "
          f"restored_rows_total={report['restored_rows_total']} fingerprints=9/9 schema=equal pk=9 fk={fk_count}")


def test_no_secret_or_endpoint_is_ever_on_a_real_command_line(store, wired, exported, tmp_path, capsys):
    env, key = wired
    now = datetime.now(timezone.utc)
    assert cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "p")], env, capsys, now)[0] == 0
    assert cli(["fetch-verify", "--work-dir", str(tmp_path / "f")], env, capsys, now)[0] == 0
    if store.calls is None:
        pytest.skip("command log is only recorded by the fake CLI backend")
    entries = [json.loads(line) for line in store.calls.read_text().splitlines()]
    assert entries
    for entry in entries:
        flat = " ".join(entry["argv"])
        for secret in (key, SECRET_ACCESS, ACCESS_ID, "objects.fake-provider.example.net"):
            assert secret not in flat
        assert "--endpoint-url" not in flat
        assert entry["endpoint_env"] == "https://objects.fake-provider.example.net"  # the endpoint travels in the environment
    assert {tuple(e["argv"][:2]) for e in entries} <= ob.ALLOWED_AWS_VERBS


def test_a_tampered_stored_copy_is_refused_and_the_previous_copy_restores_when_asked(
        store, wired, exported, pg, fresh_rehearsal_db, tmp_path, monkeypatch, capsys):
    env, key = wired
    now = datetime.now(timezone.utc)
    assert cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "p1")], env, capsys, now)[0] == 0
    assert cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "p2")], env, capsys,
               now + timedelta(days=1))[0] == 0
    bundles = sorted(k for k in store.objects() if k.endswith(".caib"))
    assert len(bundles) == 2
    newest = bundles[-1]
    # corrupt the newest bundle in place (one flipped byte), as a failing disk or an attacker with write access might
    original = (tmp_path / "p2" / "sealed" / newest.removeprefix(ob.OBJECT_PREFIX)).read_bytes()
    store.overwrite(newest, original[:-1] + bytes([original[-1] ^ 1]), tmp_path)

    code, _, err = cli(["fetch-verify", "--work-dir", str(tmp_path / "r1"), "--max-age-days", "10"], env, capsys,
                       now + timedelta(days=2))
    assert code == 1 and "[corrupt]" in err and key not in err
    assert not (tmp_path / "r1" / "restored").exists()

    code, out, err = cli(["fetch-verify", "--work-dir", str(tmp_path / "r2"), "--fallback-older", "1"], env, capsys,
                         now + timedelta(days=2))
    assert code == 0, err
    result = last_json(out)
    assert result["fallback_used"] is True and result["skipped_copies"][0]["reason"] == "corrupt"
    report = run_restore(monkeypatch, capsys, fresh_rehearsal_db, tmp_path / "r2" / "restored")
    assert report["restored_rows_total"] > 0 and report["restored_forecasts_original"] == 31


def test_the_wrong_key_is_reported_as_a_wrong_key_end_to_end(store, wired, exported, tmp_path, capsys):
    env, key = wired
    now = datetime.now(timezone.utc)
    assert cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "p")], env, capsys, now)[0] == 0
    other = ob.generate_key()
    code, _, err = cli(["fetch-verify", "--work-dir", str(tmp_path / "r")], {**env, ob.KEY_ENV: other}, capsys, now)
    assert code == 1 and "[wrong_key]" in err and other not in err and key not in err


def test_missing_credentials_stop_the_run_before_the_bucket_or_the_exporter_is_touched(
        store, wired, exported, tmp_path, capsys, monkeypatch):
    env, key = wired
    for secret in (ob.KEY_ENV, "AWS_SECRET_ACCESS_KEY"):
        bad = dict(env)
        bad[secret] = "   "
        monkeypatch.setenv(secret, "   ")
        code, _, err = cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / f"p-{secret}")], bad, capsys)
        assert code == 1 and "missing or empty" in err or "is not set" in err
        monkeypatch.setenv(secret, env[secret])
        assert not (tmp_path / f"p-{secret}").exists()
    assert [k for k in store.objects() if k.startswith(ob.OBJECT_PREFIX)] == []


def test_a_stale_primary_backup_is_refused_before_anything_is_uploaded(store, wired, exported, tmp_path, capsys):
    env, key = wired
    code, _, err = cli(["publish", "--backup-dir", str(exported), "--work-dir", str(tmp_path / "p"),
                        "--max-source-age-days", "9"], env, capsys, datetime.now(timezone.utc) + timedelta(days=30))
    assert code == 1 and "[stale]" in err and "primary backup stopped" in err
    assert [k for k in store.objects() if k.startswith(ob.OBJECT_PREFIX)] == []


def test_overwriting_an_object_needs_no_ambient_aws_credentials(store, monkeypatch, tmp_path):
    """Found by the required-integration run: three disaster-recovery tests passed on a box that happened to export AWS_* variables
    and failed on a clean runner, because the overwrite helper relied on them."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-such-credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-such-config"))
    store.overwrite("probe-object.bin", b"first", tmp_path)
    store.overwrite("probe-object.bin", b"second", tmp_path)
    if store.root is not None:
        assert (store.root / store.bucket / "probe-object.bin").read_bytes() == b"second"
    else:
        done = subprocess.run(store.aws_cmd("s3", "cp", f"s3://{store.bucket}/probe-object.bin", str(tmp_path / "back.bin"), "--only-show-errors"),
                              env={**store.process_env(), "AWS_ACCESS_KEY_ID": "testing-moto", "AWS_SECRET_ACCESS_KEY": "testing-moto"},
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert (tmp_path / "back.bin").read_bytes() == b"second"
