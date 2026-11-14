"""Full disaster-recovery rehearsal, entirely local: real PostgreSQL rebuilt from the pinned migrations, S3 emulated by moto
(and by the fake aws CLI), the PR #17 encrypted offsite backup, and the PR #18 audit / anchor / revision components.

Story: a synthetic 2027 season is seeded in two stages (an early backup + anchor, then the full season with same-day revised
vintages, revised / retracted / recovered / invalid observations and two stored evaluations). Everything is fingerprinted.
The whole database and every local file are destroyed. Only the encrypted bucket, the anchor git repository and the key survive.
The ledger is rebuilt from an empty PostgreSQL and must match the pre-disaster state exactly. Then hostile variants must fail.
No real credential, no network, no paid cloud, no frozen-model bytes and no real 2027 data is involved.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from integration_gate import require_module

psycopg = require_module("psycopg")
require_module("cryptography")

from chrome_ai import ledger_anchor as la
from chrome_ai import ledger_restore as lr
from chrome_ai import ledger_schema as ls
from chrome_ai import offsite_backup as ob
from chrome_ai import private_cloud_backup as backup
from chrome_ai import revision_report as rr
from chrome_ai import shadow_ledger_audit as audit
from chrome_ai import cloud_automation
from ledger_pg import allow_login, connect_as, drop_database, insert_snapshot, new_database, rebuilt_database
from shadow_ledger_world import World, tides_variant
from test_ledger_anchor import git, new_repo
from test_offsite_integration import free_port, make_fake_store, make_moto_store, moto_server, unavailable  # noqa: F401  (fixture import)

UTC = timezone.utc
AS_OF = date(2027, 9, 5)
STAGE1_ISSUANCES = 10
BACKUP_A_AT = datetime(2027, 8, 12, 9, 0, tzinfo=UTC)
BACKUP_B_AT = datetime(2027, 9, 6, 9, 0, tzinfo=UTC)
RESTORE_AT = datetime(2027, 9, 8, 9, 0, tzinfo=UTC)
WRITER = ls.WRITER


def at(day, hour=14):
    return datetime(2027, 8, day, hour, tzinfo=UTC)


def build_world(tmp: Path) -> World:
    tmp.mkdir(parents=True, exist_ok=True)
    w = World(tmp, skip=(date(2027, 8, 10),))
    w.issue_on(date(2027, 8, 10), hour=14)
    w.issue_on(date(2027, 8, 10), hour=20, tides=tides_variant(0.5))        # revised NOAA predictions later the same day
    w.issue_on(date(2027, 8, 10), hour=22)
    w.capture(at(6), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 1), 5: (12, 3)})
    w.capture(at(8), {1: (10, 2), 2: (12, 6), 3: (10, 1), 5: (12, 3)})       # day 2 revised, day 4 absent once
    w.store_evaluation()                                                      # an interim stored evaluation
    w.capture(at(9), {1: (10, 2), 2: (12, 6), 3: (10, 1), 5: (12, 3)})
    w.capture_raw(at(9, 20), b"<html><body>Buoy 10 maintenance</body></html>", stage=False)   # outage page, not an observation
    w.capture(at(10), {1: (10, 2), 2: (12, 6), 3: (10, 1), 5: (12, 3), 6: (9, 2)})              # day 4 absent three times: retracted
    w.capture(at(14), {d: (10, 1 + d % 3) for d in range(1, 14) if d != 4})
    w.store_evaluation()
    return w


def stage_one(world: World) -> audit.LedgerSnapshot:
    snap = world.copy_snapshot()
    order = sorted(snap.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))[:STAGE1_ISSUANCES]
    keep = {r["run_id"] for r in order}
    snap.issuances = [r for r in snap.issuances if r["run_id"] in keep]
    snap.predictions = [r for r in snap.predictions if r["run_id"] in keep]
    snap.captures, snap.candidates, snap.snapshots, snap.blobs = [], [], [], {}
    needed = {world.model_sha} | {i[f] for i in snap.issuances for f in ("noaa_sha256", "prediction_ledger_sha256", "local_manifest_sha256")}
    snap.artifacts = {k: v for k, v in snap.artifacts.items() if k in needed}
    return snap


def canonical_sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


@dataclass
class S3:
    store: object
    key: str
    cfg: ob.S3Config
    env: dict

    def runner(self, args, env=None):
        return ob.subprocess_runner(args, env={**self.env, **(env or {})})

    def fetch(self, work: Path, **kw) -> dict:
        return ob.fetch_verify(self.cfg, self.runner, ob.parse_key(self.key), work, now=RESTORE_AT, **kw)

    def object_key(self, name: str) -> str:
        return f"{ob.OBJECT_PREFIX}{name}"


@dataclass
class Scenario:
    pg: object
    s3: S3
    world: World
    repo: Path
    public_key: str
    sealed: dict = field(default_factory=dict)          # name -> ciphertext bytes (to restore the bucket after tampering)
    names: list = field(default_factory=list)           # [copy A, copy B]
    before: dict = field(default_factory=dict)
    anchor_commits: list = field(default_factory=list)
    recovered_db: str = ""
    recovered_check: dict = field(default_factory=dict)
    recovered_fetch: dict = field(default_factory=dict)
    tmp: Path = None


# --------------------------------------------------------------------------------------------- helpers ----

def writer_backup(pg, db: str, destination: Path, now: datetime) -> dict:
    """What the production exporter does: the least-privilege application role, one read-only repeatable-read transaction, UTC."""
    with connect_as(pg, db, WRITER) as conn:
        with conn.transaction():
            conn.execute("set transaction isolation level repeatable read read only")
            conn.execute("set local time zone 'UTC'")
            return backup.write_backup(conn, destination, now=now)


def fingerprint(pg, db: str, world: World, tmp: Path) -> dict:
    """Everything that must survive: row-level digests computed independently of the exporter, the audit, the revision report,
    the scoring replay, and the stored evaluation rows."""
    with psycopg.connect(pg.dsn(db)) as owner:
        owner.execute("set time zone 'UTC'")
        tables = {t: owner.execute(f"select count(*), coalesce(md5(string_agg(t::text, '|' order by t::text)), '') from chrome_ai.{t} t").fetchone()
                  for t in ls.TABLES}
    bundle = tmp / f"fingerprint-{hashlib.sha256(os.urandom(8)).hexdigest()[:8]}"
    writer_backup(pg, db, bundle, BACKUP_B_AT)
    snapshot = audit.load_backup(bundle)
    report = audit.audit(snapshot, as_of=AS_OF, model_sha=world.model_sha)
    chain = audit.build_chain(snapshot)
    revision = rr.build_report(snapshot)
    outcome = audit.replay_evaluation(snapshot, model_sha=world.model_sha)
    return {
        "tables": {t: list(v) for t, v in tables.items()},
        "issuances": sorted((i["run_id"], str(i["accepted_at_utc"]), i["prediction_ledger_sha256"]) for i in snapshot.issuances),
        "accepted_observations": sorted((c["candidate_id"], str(c["forecast_date_local"]), c["sample_status"], c["observed_retained_cpue"])
                                        for c in snapshot.candidates),
        "captures": sorted((c["capture_id"], str(c["accepted_at_utc"]), c["data_status"]) for c in snapshot.captures),
        "audit_status": report["status"], "audit_sha": canonical_sha(report),
        "chain_entries": len(chain), "chain_head": chain[-1]["entry_hash"],
        "revision_report_sha": revision["report_sha256"], "revision_counts": revision["counts"],
        "lifecycle": [(i["date"], i["state"]) for i in revision["observation_lifecycle"]],
        "observation_revision_days": [r["date"] for r in revision["observation_revisions"]],
        "invalid_captures": len(revision["invalid_captures"]),
        "scoring_outcome_sha": canonical_sha(outcome), "scoring_status": outcome["scoring_status"],
        "paired_days": outcome["paired_diagnostic_days"], "model_mae": outcome["provisional_model_mae"],
        "baseline_mae": outcome["provisional_baseline_mae"],
        "stored_evaluations": sorted((s["snapshot_id"], s["scoring_status"], s["paired_diagnostic_days"]) for s in snapshot.snapshots),
        "stored_evaluation_rows_sha": canonical_sha(sorted(snapshot.snapshots, key=lambda s: s["snapshot_id"])),
    }


def recover_into(pg, bundle: Path) -> str:
    db = rebuilt_database(pg, "chrome_ai_dr")
    with psycopg.connect(pg.dsn(db)) as conn:
        lr.restore_bundle(conn, bundle)
    return db


def verify(pg, db: str, bundle: Path, sc: Scenario, *, repo=None, **kw) -> dict:
    with psycopg.connect(pg.dsn(db)) as conn:
        return lr.verify_recovery(conn, bundle, anchors_repo=sc.repo if repo is None else repo, public_key_b64=sc.public_key,
                                  as_of=AS_OF, model_sha=sc.world.model_sha, **kw)


def codes(report: dict) -> set:
    return {p["code"] for p in report["problems"]} | {p.get("anchor_code") for p in report["problems"] if p.get("anchor_code")}


# ------------------------------------------------------------------------------------------------ fixtures ----

@pytest.fixture(scope="module")
def synthetic_identity():
    """The exporter checks the frozen model's hash; for the synthetic season the pins point at the synthetic model."""
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


@pytest.fixture(scope="module", params=["fake-cli", "moto"])
def s3(request, tmp_path_factory, moto_server):
    tmp = tmp_path_factory.mktemp(f"dr-s3-{request.param}")
    bucket = f"dr-{request.param}-{tmp.name[-10:]}".lower().replace("_", "-")
    if request.param == "fake-cli":
        store = make_fake_store(tmp, bucket)
    else:
        if moto_server is None:
            unavailable("moto_server and the aws CLI are not installed (pip install 'moto[server]' awscli)")
        store = make_moto_store(moto_server, bucket)
    key = ob.generate_key()
    env = {**store.process_env(), "AWS_ACCESS_KEY_ID": "dr-rehearsal-not-a-real-id", "AWS_SECRET_ACCESS_KEY": "dr-rehearsal-not-a-real-secret",
           "AWS_DEFAULT_REGION": "us-east-1", **({"AWS_EC2_METADATA_DISABLED": "true"})}
    cfg = ob.S3Config.from_env({**env, ob.KEY_ENV: key, ob.BUCKET_ENV: bucket})
    return S3(store, key, cfg, env)


@pytest.fixture(scope="module")
def scenario(pg_cluster, s3, synthetic_identity, tmp_path_factory):
    tmp = tmp_path_factory.mktemp(f"dr-{s3.store.name}")
    world = build_world(tmp / "world")
    first_run = min(world.snapshot.issuances, key=lambda r: (r["accepted_at_utc"], r["run_id"]))["run_id"]
    synthetic_identity.setattr(backup, "MODEL_SHA", world.model_sha)
    synthetic_identity.setattr(cloud_automation, "MODEL_SHA", world.model_sha)
    synthetic_identity.setattr(backup, "ORIGINAL_RUN", first_run)
    seed, public = la.generate_signing_key()
    repo = new_repo(tmp, "anchors")
    sc = Scenario(pg=pg_cluster, s3=s3, world=world, repo=repo, public_key=public, tmp=tmp)
    primary = new_database(pg_cluster, "chrome_ai_dr")
    with psycopg.connect(pg_cluster.dsn(primary)) as conn:
        ls.apply_migrations(conn)
    allow_login(pg_cluster)

    def seal_and_anchor(snapshot, backup_at: datetime, label: str):
        with psycopg.connect(pg_cluster.dsn(primary)) as owner:
            insert_snapshot(owner, snapshot, world.model_sha)
        bundle = tmp / f"bundle-{label}"
        writer_backup(pg_cluster, primary, bundle, backup_at)
        published = ob.publish(bundle, tmp / f"work-{label}", ob.parse_key(s3.key), s3.cfg, s3.runner, now=backup_at)
        assert published["status"] == "offsite_copy_stored_and_read_back_verified"
        sc.names.append(published["bundle"])
        sc.sealed[published["bundle"]] = (tmp / f"work-{label}" / "sealed" / published["bundle"]).read_bytes()
        result = la.create_anchor(audit.load_backup(bundle), as_of=AS_OF, repo=repo, now=backup_at, model_sha=world.model_sha,
                                  signing_seed_b64=seed, public_key_b64=public)
        git(repo, "add", result["file"])
        git(repo, "commit", "-q", "-m", f"anchor {result['seq']}")
        sc.anchor_commits.append(git(repo, "rev-parse", "HEAD"))
        return result

    seal_and_anchor(stage_one(world), BACKUP_A_AT, "a")
    seal_and_anchor(world.snapshot, BACKUP_B_AT, "b")
    sc.before = fingerprint(pg_cluster, primary, world, tmp)

    # ------------------------------------------------------------------ THE DISASTER ----
    drop_database(pg_cluster, primary)
    for leftover in tmp.glob("bundle-*"):
        shutil.rmtree(leftover)
    for leftover in tmp.glob("work-*"):
        shutil.rmtree(leftover)
    shutil.rmtree(tmp / "world")
    with psycopg.connect(pg_cluster.dsn("postgres")) as admin:
        assert admin.execute("select count(*) from pg_database where datname=%s", (primary,)).fetchone()[0] == 0

    # ------------------------------------------------------------------ RECOVERY ----
    sc.recovered_fetch = s3.fetch(tmp / "recovery-machine")
    bundle = Path(sc.recovered_fetch["restored_dir"])
    sc.recovered_db = recover_into(pg_cluster, bundle)
    sc.recovered_check = verify(pg_cluster, sc.recovered_db, bundle, sc)
    yield sc


def fresh_copy(sc: Scenario, name: str, tmp_path: Path) -> Path:
    """Download one specific complete copy into a new directory (never fall back silently)."""
    return Path(sc.s3.fetch(tmp_path / "machine", name=name)["restored_dir"])


# ------------------------------------------------------------------------------------------ the rehearsal ----

def test_the_ledger_is_rebuilt_from_nothing_and_every_check_passes(scenario):
    check = scenario.recovered_check
    assert check["status"] == "pass", check["problems"]
    assert scenario.recovered_fetch["fallback_used"] is False and scenario.recovered_fetch["bundle"] == scenario.names[1]
    assert check["anchors_verified"] == 2 and check["latest_anchor_entries"] == len(scenario.world.snapshot.issuances)
    assert check["schema_fingerprint"] == json.loads(ls.EXPECTED_SCHEMA.read_text())["fingerprint_sha256"]


def test_the_recovered_state_is_identical_to_the_pre_disaster_state_in_every_respect(scenario, tmp_path):
    after = fingerprint(scenario.pg, scenario.recovered_db, scenario.world, tmp_path)
    before = scenario.before
    assert after["tables"] == before["tables"]                                  # every row of all 9 tables, independent digest
    assert after["issuances"] == before["issuances"] and len(before["issuances"]) == len(scenario.world.snapshot.issuances)
    assert after["accepted_observations"] == before["accepted_observations"] and before["accepted_observations"]
    assert after["captures"] == before["captures"]
    assert after["chain_head"] == before["chain_head"] and after["chain_entries"] == before["chain_entries"]
    assert after["revision_report_sha"] == before["revision_report_sha"] and before["revision_counts"]
    assert after["scoring_outcome_sha"] == before["scoring_outcome_sha"] and after["paired_days"] == before["paired_days"]
    assert (after["model_mae"], after["baseline_mae"]) == (before["model_mae"], before["baseline_mae"])
    assert after["stored_evaluations"] == before["stored_evaluations"] and len(before["stored_evaluations"]) == 2
    assert after == before


def test_the_rehearsal_world_actually_exercises_revisions_retractions_and_scores(scenario):
    before = scenario.before
    assert before["audit_status"] == "pass" and before["paired_days"] > 0 and before["model_mae"] is not None
    assert before["revision_counts"]["of_which_with_differences"] >= 1             # same-day revised NOAA vintage
    assert "2027-08-02" in before["observation_revision_days"]                     # revised observation counts
    assert ("2027-08-04", "retracted_pending_review") in before["lifecycle"]       # absent from three later valid captures
    assert before["invalid_captures"] == 1                                        # the outage page is archived, never an observation
    assert len(before["stored_evaluations"]) == 2 and len(before["captures"]) == 6
    rows = conn_rows(scenario, "select scoring_approved from chrome_ai.provisional_2027_evaluation_snapshots")
    assert rows and all(not r[0] for r in rows)


def conn_rows(sc, query):
    with psycopg.connect(sc.pg.dsn(sc.recovered_db)) as conn:
        return conn.execute(query).fetchall()


def test_the_recovered_database_is_append_only_and_least_privilege_again(scenario):
    with connect_as(scenario.pg, scenario.recovered_db, WRITER) as w:
        for statement in ("update chrome_ai.forecast_issuances set forecast_count = forecast_count",
                          "delete from chrome_ai.forecast_predictions", "truncate chrome_ai.forecast_issuances",
                          "alter table chrome_ai.forecast_issuances disable trigger all"):
            with pytest.raises(psycopg.Error):
                w.execute(statement)
            w.rollback()
    with psycopg.connect(scenario.pg.dsn(scenario.recovered_db)) as conn:
        assert ls.security_violations(conn) == []


def test_the_recovered_ledger_keeps_accepting_new_vintages_that_extend_the_anchored_chain(scenario, tmp_path):
    """After recovery the application credential can append, and the next anchor still extends the verified chain."""
    world = scenario.world
    # the world directory was destroyed in the disaster; a new vintage is built from a fresh identical synthetic world
    w2 = build_world(tmp_path / "again")
    assert [i["run_id"] for i in w2.snapshot.issuances] == [i["run_id"] for i in world.snapshot.issuances]
    extra_day = date(2027, 8, 24)
    w2.issue_on(extra_day, hour=23)
    new = w2.snapshot.issuances[-1]
    db = recover_into(scenario.pg, Path(scenario.s3.fetch(tmp_path / "m", name=scenario.names[1])["restored_dir"]))
    with psycopg.connect(scenario.pg.dsn(db)) as owner:
        insert_snapshot(owner, w2.snapshot, world.model_sha)
        assert owner.execute("select count(*) from chrome_ai.forecast_issuances where run_id=%s", (new["run_id"],)).fetchone()[0] == 1
    bundle = tmp_path / "next"
    writer_backup(scenario.pg, db, bundle, BACKUP_B_AT + timedelta(days=1))
    snapshot = audit.load_backup(bundle)
    chain = audit.build_chain(snapshot)
    report = la.verify_anchors(scenario.repo, chain=chain, public_key_b64=scenario.public_key)
    assert report["status"] == "pass" and report["anchors"] == 2 and len(chain) == scenario.before["chain_entries"] + 1


def test_the_cli_restores_and_verifies_a_copy_without_any_code_changes(scenario, tmp_path, monkeypatch, capsys):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = rebuilt_database(scenario.pg, "chrome_ai_dr")
    monkeypatch.setenv("CHROME_AI_RESTORE_DSN", scenario.pg.dsn(db))
    monkeypatch.setattr(audit, "MODEL_SHA", scenario.world.model_sha)
    assert lr.main(["restore", "--bundle-dir", str(bundle)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "restored_and_digest_verified"
    assert lr.main(["verify", "--bundle-dir", str(bundle), "--anchors-repo", str(scenario.repo), "--as-of", AS_OF.isoformat(),
                    "--public-key", scenario.public_key]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
    assert lr.main(["verify", "--bundle-dir", str(bundle), "--as-of", AS_OF.isoformat()]) == 1       # no anchors: not accepted
    assert "anchors_missing" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------ hostile: keys ----

def test_a_missing_key_stops_recovery_before_anything_is_downloaded_or_restored(scenario, tmp_path, capsys):
    env = {k: v for k, v in scenario.s3.env.items()}
    env[ob.BUCKET_ENV] = scenario.s3.cfg.bucket
    code = ob.main(["fetch-verify", "--work-dir", str(tmp_path / "w")], env=env, runner=scenario.s3.runner, now=RESTORE_AT)
    captured = capsys.readouterr()
    assert code != 0 and ob.KEY_ENV in captured.err and not (tmp_path / "w" / "restored").exists()
    with pytest.raises(ob.OffsiteBackupError):
        ob.parse_key("")


def test_the_wrong_key_is_refused_as_a_wrong_key_and_nothing_is_restored(scenario, tmp_path):
    with pytest.raises(ob.OffsiteBackupError) as caught:
        ob.fetch_verify(scenario.s3.cfg, scenario.s3.runner, ob.parse_key(ob.generate_key()), tmp_path / "m", now=RESTORE_AT)
    assert caught.value.kind == "wrong_key"
    assert not (tmp_path / "m" / "restored").exists()


# ----------------------------------------------------------------------------------- hostile: corruption ----

def tamper(sc: Scenario, name: str, tmp_path: Path, mutate):
    original = sc.sealed[name]
    sc.s3.store.overwrite(sc.s3.object_key(name), mutate(original), tmp_path)
    return lambda: sc.s3.store.overwrite(sc.s3.object_key(name), original, tmp_path)


def flip(data: bytes) -> bytes:
    middle = len(data) // 2
    return data[:middle] + bytes([data[middle] ^ 0xFF]) + data[middle + 1:]


def test_a_corrupted_offsite_copy_is_refused_and_never_restored(scenario, tmp_path):
    heal = tamper(scenario, scenario.names[1], tmp_path, flip)
    try:
        with pytest.raises(ob.OffsiteBackupError) as caught:
            scenario.s3.fetch(tmp_path / "m")
        assert caught.value.kind in ob.FALLBACK_KINDS
        assert not (tmp_path / "m" / "restored").exists()
        with pytest.raises(ob.OffsiteBackupError):
            scenario.s3.fetch(tmp_path / "m2", name=scenario.names[1])
    finally:
        heal()
    assert scenario.s3.fetch(tmp_path / "m3")["fallback_used"] is False          # the bucket is healed: the test left no damage


def test_a_truncated_offsite_copy_is_refused(scenario, tmp_path):
    heal = tamper(scenario, scenario.names[1], tmp_path, lambda data: data[: len(data) // 3])
    try:
        with pytest.raises(ob.OffsiteBackupError):
            scenario.s3.fetch(tmp_path / "m")
    finally:
        heal()


def test_rollback_to_an_older_offsite_copy_restores_cleanly_but_the_anchors_reject_it(scenario, tmp_path):
    """The attack that matters: the newest copy is damaged or withheld, so recovery quietly serves the OLDER (internally
    consistent, correctly encrypted) copy. Only the independently stored anchors reveal that history is missing."""
    heal = tamper(scenario, scenario.names[1], tmp_path, flip)
    try:
        fetched = scenario.s3.fetch(tmp_path / "m", fallback_older=1)
        assert fetched["fallback_used"] is True and fetched["bundle"] == scenario.names[0]
        assert [s["name"] for s in fetched["skipped_copies"]] == [scenario.names[1]]
        older = Path(fetched["restored_dir"])
    finally:
        heal()
    db = recover_into(scenario.pg, older)                                        # a perfectly valid restore of an older ledger...
    result = verify(scenario.pg, db, older, scenario)
    assert result["status"] == "fail"
    assert "history_deleted_since_anchor" in codes(result)                       # ...that the anchors prove is a rollback
    assert result["ledger"]["entries"] == STAGE1_ISSUANCES < scenario.before["chain_entries"]


def test_a_rollback_is_still_caught_when_the_anchor_repository_alone_survives(scenario, tmp_path):
    older = fresh_copy(scenario, scenario.names[0], tmp_path)
    snapshot = audit.load_backup(older)
    report = la.verify_anchors(scenario.repo, chain=audit.build_chain(snapshot), public_key_b64=scenario.public_key)
    assert report["status"] == "fail" and {v["code"] for v in report["violations"]} == {"history_deleted_since_anchor"}


def test_a_rollback_with_no_anchors_at_all_is_not_accepted(scenario, tmp_path):
    older = fresh_copy(scenario, scenario.names[0], tmp_path)
    db = recover_into(scenario.pg, older)
    assert "anchors_missing" in codes(verify(scenario.pg, db, older, scenario, repo=tmp_path / "does-not-exist"))
    empty = new_repo(tmp_path, "empty-anchors")
    assert "anchors_missing" in codes(verify(scenario.pg, db, older, scenario, repo=empty))


# ------------------------------------------------------------------------------------ hostile: anchors ----

def clone_at(sc: Scenario, tmp_path: Path, commit: str, name: str) -> Path:
    clone = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(sc.repo), str(clone)], check=True, capture_output=True)
    git(clone, "checkout", "-q", "-B", "ledger-anchors", commit)
    return clone


def test_missing_anchor_files_are_detected_in_a_full_recovery(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = recover_into(scenario.pg, bundle)
    broken = clone_at(scenario, tmp_path, scenario.anchor_commits[1], "no-first-anchor")
    first = next((broken / la.DEFAULT_PATH).glob("*0001*"))
    git(broken, "rm", "-q", str(first.relative_to(broken)))
    git(broken, "commit", "-q", "-m", "drop the first anchor")
    result = verify(scenario.pg, db, bundle, scenario, repo=broken)
    assert result["status"] == "fail" and "anchor_file_modified_or_deleted" in codes(result)
    gone = clone_at(scenario, tmp_path, scenario.anchor_commits[1], "no-anchors")
    git(gone, "rm", "-q", "-r", la.DEFAULT_PATH)
    git(gone, "commit", "-q", "-m", "drop every anchor")
    everything = verify(scenario.pg, db, bundle, scenario, repo=gone)
    assert everything["status"] == "fail" and codes(everything) & {"anchors_missing", "anchor_file_modified_or_deleted"}


def test_dropping_only_the_newest_anchor_is_caught_by_the_pinned_witness_commit_and_only_by_it(scenario, tmp_path):
    """Honest limit, stated as a test: a ledger that only ever grew still extends the OLDER anchor, so deleting the newest
    anchor weakens the proof to the previous one. The witness commit (a hash recorded somewhere an attacker cannot rewrite) closes it."""
    bundle = fresh_copy(scenario, scenario.names[0], tmp_path)
    older_repo = clone_at(scenario, tmp_path, scenario.anchor_commits[0], "anchors-before-the-second")
    db = recover_into(scenario.pg, bundle)
    without_witness = verify(scenario.pg, db, bundle, scenario, repo=older_repo)
    assert without_witness["status"] == "pass" and without_witness["anchors_verified"] == 1
    with_witness = verify(scenario.pg, db, bundle, scenario, repo=older_repo, expect_commit=scenario.anchor_commits[1])
    assert with_witness["status"] == "fail" and "witness_commit_not_in_history" in codes(with_witness)


def test_an_unsigned_or_wrongly_signed_replacement_chain_is_rejected(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = recover_into(scenario.pg, bundle)
    other_seed, other_public = la.generate_signing_key()
    forged = new_repo(tmp_path, "forged")
    result = la.create_anchor(audit.load_backup(bundle), as_of=AS_OF, repo=forged, now=BACKUP_B_AT, model_sha=scenario.world.model_sha,
                              signing_seed_b64=other_seed, public_key_b64=other_public)
    git(forged, "add", result["file"])
    git(forged, "commit", "-q", "-m", "forged anchor")
    report = verify(scenario.pg, db, bundle, scenario, repo=forged)           # verified against the PINNED key, not the forger's
    assert report["status"] == "fail" and "anchor_signature_invalid_or_missing" in codes(report)


# ------------------------------------------------------------------------------- hostile: incomplete restore ----

def test_a_restore_that_fails_part_way_leaves_the_database_empty_and_can_be_retried(scenario, tmp_path, monkeypatch):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = rebuilt_database(scenario.pg, "chrome_ai_dr")
    real_rows = lr._rows

    def dying(folder, table):
        for count, row in enumerate(real_rows(folder, table)):
            if table == "forecast_predictions" and count == 25:
                raise OSError("simulated crash: disk full / connection lost")
            yield row
    monkeypatch.setattr(lr, "_rows", dying)
    with psycopg.connect(scenario.pg.dsn(db)) as conn:
        with pytest.raises(OSError):
            lr.restore_bundle(conn, bundle)
    monkeypatch.setattr(lr, "_rows", real_rows)
    with psycopg.connect(scenario.pg.dsn(db)) as conn:
        left = {t: conn.execute(f"select count(*) from chrome_ai.{t}").fetchone()[0] for t in ls.TABLES}
        assert {t: n for t, n in left.items() if n} == {"project_identity": 1}          # all-or-nothing: only the baseline row exists
        assert lr.restore_bundle(conn, bundle)["status"] == "restored_and_digest_verified"
    assert verify(scenario.pg, db, bundle, scenario)["status"] == "pass"


def test_a_bundle_missing_a_table_or_with_a_truncated_table_is_refused_before_the_database_is_touched(scenario, tmp_path):
    for damage in ("delete", "truncate", "bitflip"):
        bundle = tmp_path / damage / "b"
        shutil.copytree(fresh_copy(scenario, scenario.names[1], tmp_path / damage), bundle)
        target = bundle / "forecast_predictions.jsonl.gz"
        if damage == "delete":
            target.unlink()
        elif damage == "truncate":
            target.write_bytes(target.read_bytes()[:200])
        else:
            target.write_bytes(flip(target.read_bytes()))
        db = rebuilt_database(scenario.pg, "chrome_ai_dr")
        with psycopg.connect(scenario.pg.dsn(db)) as conn:
            with pytest.raises(Exception):
                lr.restore_bundle(conn, bundle)
            assert conn.execute("select count(*) from chrome_ai.forecast_issuances").fetchone()[0] == 0


def test_restoring_into_a_database_that_already_holds_ledger_data_is_refused(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    with psycopg.connect(scenario.pg.dsn(scenario.recovered_db)) as conn:
        with pytest.raises(lr.RestoreError):
            lr.restore_bundle(conn, bundle)


def test_a_restore_into_a_database_with_a_different_schema_is_refused(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = rebuilt_database(scenario.pg, "chrome_ai_dr")
    with psycopg.connect(scenario.pg.dsn(db), autocommit=True) as conn:
        conn.execute("alter table chrome_ai.forecast_predictions add column sneaky text")
        with pytest.raises(Exception):
            lr.restore_bundle(conn, bundle)
        assert conn.execute("select count(*) from chrome_ai.forecast_issuances").fetchone()[0] == 0


def test_a_partially_restored_or_edited_database_fails_verification_against_the_verified_backup(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = recover_into(scenario.pg, bundle)
    with psycopg.connect(scenario.pg.dsn(db), autocommit=True) as owner:         # someone with owner rights drops rows by hand
        owner.execute("alter table chrome_ai.forecast_predictions disable trigger forecast_predictions_immutable")
        owner.execute("delete from chrome_ai.forecast_predictions where prediction_id in "
                      "(select prediction_id from chrome_ai.forecast_predictions order by prediction_id limit 3)")
    result = verify(scenario.pg, db, bundle, scenario)
    assert result["status"] == "fail" and "database_differs_from_verified_backup" in codes(result)
    assert "security_posture_violation" in codes(result)                          # the disabled trigger is itself reported


# --------------------------------------------------------------------------- hostile: silent tampering of a live DB ----

def test_an_owner_who_disables_the_trigger_and_edits_a_forecast_is_caught_by_the_anchors_and_the_audit(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = recover_into(scenario.pg, bundle)
    with psycopg.connect(scenario.pg.dsn(db), autocommit=True) as owner:
        trigger = owner.execute("select tgname from pg_trigger where tgrelid='chrome_ai.forecast_predictions'::regclass and not tgisinternal "
                                "and tgtype & 16 = 16 limit 1").fetchone()[0]
        owner.execute(f"alter table chrome_ai.forecast_predictions disable trigger {trigger}")
        owner.execute("update chrome_ai.forecast_predictions set predicted_retained_chinook_cpue = predicted_retained_chinook_cpue + 1 "
                      "where prediction_id = (select min(prediction_id) from chrome_ai.forecast_predictions)")
        owner.execute(f"alter table chrome_ai.forecast_predictions enable trigger {trigger}")                        # looks normal again
    with psycopg.connect(scenario.pg.dsn(db)) as conn:
        assert ls.security_violations(conn) == []                                  # the posture check cannot see a past edit...
    exported = tmp_path / "after-tampering"
    writer_backup(scenario.pg, db, exported, BACKUP_B_AT + timedelta(days=2))
    snapshot = audit.load_backup(exported)
    assert audit.audit(snapshot, as_of=AS_OF, model_sha=scenario.world.model_sha)["status"] == "fail"             # ...the audit can
    anchors = la.verify_anchors(scenario.repo, chain=audit.build_chain(snapshot), public_key_b64=scenario.public_key)
    assert anchors["status"] == "fail" and {v["code"] for v in anchors["violations"]} & {"history_rewritten_since_anchor"}


def test_a_backdated_extra_issuance_inserted_by_an_owner_is_caught(scenario, tmp_path):
    bundle = fresh_copy(scenario, scenario.names[1], tmp_path)
    db = recover_into(scenario.pg, bundle)
    w2 = build_world(tmp_path / "w")
    w2.issue_on(date(2027, 8, 3), hour=23, tides=tides_variant(0.9))                # a "better" late vintage claiming an early day
    forged = w2.snapshot.issuances[-1]
    forged["accepted_at_utc"] = datetime(2027, 8, 3, 2, 0, tzinfo=UTC)               # backdated acceptance
    with psycopg.connect(scenario.pg.dsn(db)) as owner:
        insert_snapshot(owner, w2.snapshot, scenario.world.model_sha)
    exported = tmp_path / "after-insert"
    writer_backup(scenario.pg, db, exported, BACKUP_B_AT + timedelta(days=2))
    snapshot = audit.load_backup(exported)
    anchors = la.verify_anchors(scenario.repo, chain=audit.build_chain(snapshot), public_key_b64=scenario.public_key)
    assert anchors["status"] == "fail" and "history_rewritten_since_anchor" in {v["code"] for v in anchors["violations"]}


# -------------------------------------------------------------------------------------- hostile: time zone ----

def test_an_export_taken_in_a_non_utc_session_is_refused_loudly_and_never_silently_altered(scenario, tmp_path):
    """Found by this rehearsal: row digests include the rendered UTC offset. The exporter now pins UTC; a bundle that was not
    exported in UTC fails the restore's digest check and the whole restore rolls back."""
    db = recover_into(scenario.pg, fresh_copy(scenario, scenario.names[1], tmp_path))
    odd = tmp_path / "pacific-export"
    with connect_as(scenario.pg, db, WRITER) as conn:
        with conn.transaction():
            conn.execute("set local time zone 'America/Los_Angeles'")
            backup.write_backup(conn, odd, now=BACKUP_B_AT)
    target = rebuilt_database(scenario.pg, "chrome_ai_dr")
    with psycopg.connect(scenario.pg.dsn(target)) as conn:
        with pytest.raises(lr.RestoreError):
            lr.restore_bundle(conn, odd)
        assert conn.execute("select count(*) from chrome_ai.forecast_issuances").fetchone()[0] == 0


def test_the_production_entry_point_pins_utc_whatever_the_role_default_time_zone_is(scenario, tmp_path, monkeypatch, capsys):
    """Review finding: the test helper above re-implements the exporter's transaction, so nothing exercised ``main()``'s own
    ``set local time zone 'UTC'``. This runs the real entry point on a connection whose DEFAULT time zone is Pacific (what a
    role- or database-level setting looks like) and requires the same table digests as a UTC export. Removing the pin from
    ``main()`` makes this fail."""
    reference = tmp_path / "utc"
    writer_backup(scenario.pg, scenario.recovered_db, reference, BACKUP_B_AT)
    real_connect, seen = psycopg.connect, {}

    def pacific(uri, **kw):
        dsn = f"postgresql://{WRITER}@127.0.0.1:{scenario.pg.port}/{scenario.recovered_db}"
        with real_connect(dsn, options="-c TimeZone=America/Los_Angeles", autocommit=True) as probe:      # separate: keep main's connection untouched
            seen["default_zone"] = probe.execute("show timezone").fetchone()[0]
        return real_connect(dsn, options="-c TimeZone=America/Los_Angeles", application_name=kw.get("application_name", ""))

    monkeypatch.setattr(backup, "validate_writer_connection", lambda uri: None)
    monkeypatch.setenv(backup.ENV_NAME, "postgresql://not-used")
    monkeypatch.setattr(psycopg, "connect", pacific)
    output = tmp_path / "entry-point"
    backup.main(["--output", str(output)])
    assert seen["default_zone"] == "America/Los_Angeles"               # the setting was really non-UTC at connection time
    digests = lambda folder: {t: m["sha256_uncompressed_jsonl"] for t, m in json.loads((folder / "manifest.json").read_text())["tables"].items()}
    assert digests(output) == digests(reference)
    text = gzip.open(output / "forecast_issuances.jsonl.gz", "rt").read()
    assert "+00:00" in text and "-07:00" not in text and "-08:00" not in text
