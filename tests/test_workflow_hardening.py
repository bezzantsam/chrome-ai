"""Static hardening audit of the offsite/alert workflows: least privilege, immutable pins, safe triggers, no untrusted
input in shell, concurrency, hash-pinned dependencies and 'cannot activate by accident'. Text parsing only (no YAML
library, no network); the live upstream check is `python infra/github/verify_pins.py`."""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from test_ops_workflows import OFFSITE, PROPOSED_ALERTS, ROOT

PINS = json.loads((ROOT / "infra/github/action-pins.json").read_text())
LOCK = ROOT / "infra/github/requirements-offsite.lock"
ALL = [*OFFSITE, PROPOSED_ALERTS]
FORBIDDEN_TRIGGERS = {"pull_request", "pull_request_target", "issue_comment", "issues", "pull_request_review",
                      "pull_request_review_comment", "repository_dispatch", "fork", "watch", "release", "discussion",
                      "discussion_comment", "workflow_call", "check_run", "check_suite", "status", "registry_package"}
GUARD_CONDITION = "steps.guard.outputs.activated == 'true'"


def read(path: Path) -> str:
    return path.read_text()


def top_block(body: str, key: str) -> list[str]:
    """Indented lines under a top-level `key:`."""
    match = re.search(rf"^{key}:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)+)", body, re.M)
    return [line for line in (match.group(1).splitlines() if match else []) if line.strip()]


def triggers(body: str) -> set[str]:
    block = top_block(body, "on")
    return {m.group(1) for line in block if (m := re.match(r"^  ([a-z_]+):", line))}


def steps(body: str) -> list[str]:
    """Each step of the (single) job as its own text block."""
    section = body[body.index("    steps:\n") + len("    steps:\n"):]
    return [chunk for chunk in re.split(r"(?m)^      - ", section) if chunk.strip()][0:]


def run_commands(body: str) -> list[str]:
    commands = []
    lines = body.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", line)
        if not match:
            continue
        indent, rest = len(match.group(1)), match.group(2)
        if rest in {"|", ">", "|-", ">-"}:
            block = []
            for follow in lines[index + 1:]:
                if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                    break
                block.append(follow)
            commands.append("\n".join(block))
        else:
            commands.append(rest)
    return commands


# ----------------------------------------------------------- least privilege ----

@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_permissions_are_declared_read_only_except_the_one_documented_write(path):
    body = read(path)
    block = top_block(body, "permissions")
    assert block, "permissions must be declared at workflow level (the default token is broader)"
    grants = dict(re.findall(r"^\s+([a-z-]+):\s*(\w+)", "\n".join(block), re.M))
    writes = {k for k, v in grants.items() if v == "write"}
    expected = {"issues"} if path == PROPOSED_ALERTS else set()
    assert writes == expected, writes
    assert set(grants.values()) <= {"read", "write", "none"} and "write-all" not in body and "read-all" not in body
    assert not re.search(r"^\s{4,}permissions:", body, re.M), "job-level permissions must not widen the workflow's"
    assert "id-token" not in body and "contents: write" not in body and "packages:" not in body


def test_the_offsite_backup_job_can_read_actions_only_to_download_the_private_artifact():
    grants = "\n".join(top_block(read(OFFSITE[0]), "permissions"))
    assert "actions: read" in grants and "contents: read" in grants
    restore = "\n".join(top_block(read(OFFSITE[1]), "permissions"))
    assert "actions" not in restore  # the restore rehearsal reads only the bucket


# ---------------------------------------------------- immutable action pins ----

USES = re.compile(r"^\s*(?:- )?uses:\s*(\S+)(?:\s+#\s*(\S+))?\s*$", re.M)


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_full_commit_sha_that_matches_the_verified_pin_file(path):
    found = USES.findall(read(path))
    assert found, "expected at least one action"
    for target, comment in found:
        name, _, ref = target.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{target} is not pinned to a full commit SHA"
        assert name in PINS["actions"], f"{name} is not in infra/github/action-pins.json (verify it first)"
        pin = PINS["actions"][name]
        assert ref == pin["sha"] and comment == pin["tag"], f"{target} # {comment} differs from the verified pin {pin}"
    assert not re.search(r"uses:\s*\S+@(v\d|main|master|latest)\b", read(path)), "no mutable refs"
    assert not re.search(r"uses:\s*docker://", read(path)) and not re.search(r"uses:\s*\./", read(path))


def test_pin_file_is_well_formed_and_only_lists_what_is_used():
    used = {t.partition("@")[0] for p in ALL for t, _ in USES.findall(read(p))}
    assert used == set(PINS["actions"])
    for pin in PINS["actions"].values():
        assert re.fullmatch(r"[0-9a-f]{40}", pin["sha"]) and re.fullmatch(r"v\d+\.\d+\.\d+", pin["tag"])
    for name, pin in PINS["images"].items():
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", pin["digest"])
        assert f"image: {name}@{pin['digest']}" in read(OFFSITE[1])


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_container_images_are_pinned_by_digest(path):
    for image in re.findall(r"^\s*image:\s*(\S+)", read(path), re.M):
        assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image), image


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_checkouts_never_keep_credentials_and_the_alert_checkout_is_a_reviewed_sha(path):
    body = read(path)
    checkouts = [m.start() for m in re.finditer(r"actions/checkout@", body)]
    assert checkouts
    for start in checkouts:
        following = body[start:start + 400].split("\n      - ")[0]
        assert "persist-credentials: false" in following
    if path == PROPOSED_ALERTS:
        for ref in re.findall(r"^\s+ref:\s*(\S+)", body, re.M):
            assert ref == "<REVIEWED_COMMIT_SHA>" or re.fullmatch(r"[0-9a-f]{40}", ref), ref


# --------------------------------------------------------------- dependencies ----

def test_the_lock_file_pins_every_package_exactly_and_with_hashes():
    text = LOCK.read_text()
    entries = re.findall(r"^([A-Za-z0-9_.\-\[\]]+)==([^\s\\]+)\s*\\\n((?:\s+--hash=sha256:[0-9a-f]{64}\s*\\?\n)+)", text, re.M)
    names = {e[0].lower() for e in entries}
    assert {"cryptography", "psycopg", "psycopg-binary", "pytest", "numpy", "pandas", "scikit-learn"} <= names
    header_free = [line for line in text.splitlines() if line and not line.startswith(("#", " "))]
    assert len(header_free) == len(entries)  # every top-level requirement line is a pinned entry with hashes
    assert not re.search(r"^(-e|git\+|https?://|\.|/)", text, re.M) and "--index-url" not in text and "--find-links" not in text
    assert "--hash=sha256:" in text and text.count("--hash=sha256:") >= 2 * len(entries)


def test_the_lock_is_derived_from_the_repository_cloud_requirements():
    source = (ROOT / "infra/github/requirements-offsite.in").read_text()
    assert "-r ../../requirements-cloud.txt" in source
    assert "psycopg[binary]==3.3.8" in (ROOT / "requirements-cloud.txt").read_text()
    assert "psycopg==3.3.8" in LOCK.read_text()


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_every_pip_install_in_the_workflows_requires_hashes_from_the_lock(path):
    installs = [c for command in run_commands(read(path)) for c in command.splitlines() if "pip install" in c]
    assert installs, "the workflow should install its dependencies"
    for command in installs:
        assert "--require-hashes" in command and "infra/github/requirements-offsite.lock" in command and "--only-binary=:all:" in command


# ------------------------------------------------------------- safe triggers ----

@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_offsite_workflows_trigger_only_on_schedule_and_manual_dispatch(path):
    assert triggers(read(path)) == {"schedule", "workflow_dispatch"}


def test_the_alert_workflow_triggers_are_limited_and_its_workflow_run_job_is_scoped():
    body = read(PROPOSED_ALERTS)
    assert triggers(body) <= {"push", "workflow_run", "schedule", "workflow_dispatch"}
    assert "pull_request" not in body
    condition = re.search(r"failed-critical-workflow:\n\s+if: (.+)", body).group(1)
    for needed in ("github.repository == 'bezzantsam/chrome-ai'", "github.event_name == 'workflow_run'",
                   "conclusion == 'failure'", "head_branch == 'main'", "head_repository.full_name == 'bezzantsam/chrome-ai'"):
        assert needed in condition, needed


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_no_forbidden_trigger_and_no_dangerous_workflow_features(path):
    body = read(path)
    code = re.sub(r"(?m)^\s*#.*$", "", body)  # comments may *mention* what the file refuses to do
    assert not triggers(body) & FORBIDDEN_TRIGGERS
    assert "pull_request_target" not in code
    for banned in ("continue-on-error", "set -x", "--debug", "ACTIONS_STEP_DEBUG", "ACTIONS_RUNNER_DEBUG", "::add-mask::",
                   "GITHUB_ENV", "GITHUB_PATH", "curl ", "wget ", "| sh", "| bash", "eval ", "sudo ", "docker run"):
        assert banned not in "\n".join(run_commands(body)) and banned not in re.sub(r"(?m)^\s*#.*$", "", body), banned


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_no_expression_is_ever_interpolated_into_a_shell_command(path):
    for command in run_commands(read(path)):
        assert "${{" not in command, command
        assert "github.event" not in command and "github.head_ref" not in command


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_untrusted_event_fields_reach_code_only_as_data_through_env(path):
    untrusted = ("github.event.workflow_run.head_branch", "github.event.workflow_run.head_commit", "github.head_ref",
                 "github.event.pull_request", "github.event.issue", "github.event.comment", "github.event.head_commit.message")
    body = read(path)
    for field in untrusted:
        for line in body.splitlines():
            if field in line:
                assert line.lstrip().startswith(("if:", "CHROME_AI_BRANCH:")) or "if:" in line or re.match(r"^\s+[A-Z_]+: \$\{\{", line), line


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_secrets_are_step_scoped_never_job_or_workflow_scoped(path):
    body = read(path)
    for key in ("env",):
        top = top_block(body, key)
        assert not any("secrets." in line for line in top), "workflow-level env must not carry secrets"
    for match in re.finditer(r"^    env:\n((?:      .+\n)+)", body, re.M):
        assert "secrets." not in match.group(1), "job-level env must not carry secrets"
    assert "secrets: inherit" not in body and "toJSON(secrets)" not in body and "secrets[" not in body


def test_the_loopback_http_test_switch_is_never_set_by_any_workflow_or_doc_example():
    for path in [*ALL, *(ROOT / "docs").glob("*.md")]:
        text = read(path)
        for line in text.splitlines():
            if "CHROME_AI_OFFSITE_TEST_ALLOW_LOOPBACK_HTTP" in line:
                assert path.suffix == ".md" and ("never" in line.lower() or "test" in line.lower()), (path.name, line)


# ---------------------------------------------------------------- concurrency ----

@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_concurrency_is_declared_and_never_cancels_a_running_backup_or_alert(path):
    block = "\n".join(top_block(read(path), "concurrency"))
    assert "group:" in block and "cancel-in-progress: false" in block


def test_offsite_jobs_use_distinct_groups_so_a_slow_rehearsal_never_blocks_the_backup():
    groups = [re.search(r"group:\s*(\S+)", "\n".join(top_block(read(p), "concurrency"))).group(1) for p in OFFSITE]
    assert len(set(groups)) == 2


def test_alert_concurrency_is_per_workflow_so_distinct_incidents_cannot_cancel_each_other():
    group = re.search(r"group:\s*(.+)", "\n".join(top_block(read(PROPOSED_ALERTS), "concurrency"))).group(1)
    assert "github.event.workflow_run.name" in group and "github.event_name" in group


# -------------------------------------------------------- accidental activation ----

JOB_GATE = ("github.repository == 'bezzantsam/chrome-ai' && github.event.repository.private == true "
            "&& vars.CHROME_AI_OFFSITE_BACKUP_ENABLED == 'true'")


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_two_independent_gates_and_nothing_sensitive_before_the_guard(path):
    body = read(path)
    assert f"if: {JOB_GATE}" in body  # gate 1: the job itself
    job_env = re.search(r"^    env:\n((?:      .+\n)+)", body, re.M).group(1)
    assert "CHROME_AI_OFFSITE_BACKUP_ENABLED: ${{ vars.CHROME_AI_OFFSITE_BACKUP_ENABLED }}" in job_env
    assert "CHROME_AI_REPO_PRIVATE: ${{ github.event.repository.private }}" in job_env
    chunks = steps(body)
    guard_index = next(i for i, c in enumerate(chunks) if "id: guard" in c)
    assert f'--activation-guard "{re.search(r"^name: (.+)$", body, re.M).group(1)}"' in chunks[guard_index]
    for chunk in chunks[:guard_index]:  # only checkout + setup-python may precede the guard, with no secrets
        assert "secrets." not in chunk and re.match(r"uses: actions/(checkout|setup-python)@", chunk.strip())
    for chunk in chunks[guard_index + 1:]:  # gate 2: EVERY later step is conditional on the guard
        assert re.search(rf"if: [^\n]*{re.escape(GUARD_CONDITION)}", chunk), chunk.splitlines()[0]


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_removing_the_job_condition_still_leaves_a_workflow_that_does_nothing_unless_enabled(path):
    stripped = re.sub(r"(?m)^    if: .*\n", "", read(path))  # simulate a careless edit of gate 1
    assert "vars.CHROME_AI_OFFSITE_BACKUP_ENABLED == 'true'" not in stripped
    chunks = steps(stripped)
    guard_index = next(i for i, c in enumerate(chunks) if "id: guard" in c)
    assert all(GUARD_CONDITION in c for c in chunks[guard_index + 1:])
    assert not any("secrets." in c for c in chunks[:guard_index + 1])  # no secret can be read before the guard decides


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_failure_and_cleanup_steps_are_also_guarded(path):
    body = read(path)
    for chunk in steps(body):
        if "if: failure()" in chunk or "if: always()" in chunk:
            assert GUARD_CONDITION in chunk, chunk.splitlines()[0]


@pytest.mark.parametrize("path", OFFSITE, ids=lambda p: p.name)
def test_the_guard_step_has_no_secrets_and_cannot_fail_the_job(path):
    chunk = next(c for c in steps(read(path)) if "id: guard" in c)
    assert "secrets." not in chunk and "continue-on-error" not in chunk and "env:" not in chunk


def test_the_repository_ships_the_offsite_workflows_inactive_or_properly_guarded():
    """Whether still in infra/ or already moved to .github/workflows, the shipped file must be guarded (tests above)."""
    for path in OFFSITE:
        relative = path.relative_to(ROOT).as_posix()
        assert relative.startswith(("infra/github/workflows-proposed/", ".github/workflows/")), relative


# ------------------------------------------------------------ activation docs ----

CHECKLIST = ROOT / "docs/ACTIVATION_CHECKLIST.md"


def test_the_checklist_names_every_secret_and_variable_the_workflows_read():
    text = read(CHECKLIST)
    for path in ALL:
        for name in set(re.findall(r"(?:secrets|vars)\.([A-Z0-9_]+)", read(path))):
            assert name in text, f"{name} (used by {path.name}) is missing from docs/ACTIVATION_CHECKLIST.md"


def test_the_checklist_git_mv_commands_match_the_real_files():
    text = read(CHECKLIST)
    for name in ("chrome-ai-offsite-backup.yml", "chrome-ai-offsite-restore-drill.yml"):
        assert f".github/workflows/{name}" in text
        assert (ROOT / "infra/github/workflows-proposed" / name).is_file() or (ROOT / ".github/workflows" / name).is_file()
    assert "git mv -f infra/github/chrome-ai-failure-only-alerts.proposed.yml" in text and ".github/workflows/chrome-ai-failure-only-alerts.yml" in text
    for section in ("Minimal bucket policy", "Recovery key", "Move the files", "First run", "Rollback", "Object Lock", "versioning"):
        assert section.lower() in text.lower(), section


def test_the_documented_bucket_policy_is_valid_json_and_grants_no_delete_or_admin_action():
    block = re.search(r"```json\n(.*?)```", read(CHECKLIST), re.S).group(1)
    policy = json.loads(block)
    actions = {a for st in policy["Statement"] for a in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])}
    assert {"s3:PutObject", "s3:GetObject", "s3:ListBucket"} <= actions
    assert not [a for a in actions if "Delete" in a or "Lifecycle" in a or "Retention" in a or a in {"s3:*", "*"}], actions
    assert all(st["Effect"] == "Allow" for st in policy["Statement"])
    from chrome_ai.offsite_backup import ALLOWED_AWS_VERBS
    assert not [v for v in ALLOWED_AWS_VERBS if v[1] in {"rm", "delete-object", "delete-objects", "put-bucket-lifecycle-configuration"}]
