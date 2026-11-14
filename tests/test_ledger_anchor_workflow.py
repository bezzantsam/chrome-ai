"""Static safety audit of the (inactive, proposed) weekly ledger-anchor workflow. Text parsing only: no YAML library, no network.

The pins were verified against upstream with `gh api repos/<action>/git/ref/tags/<tag>` when this was written; re-verify
before activation (infra/github/verify_pins.py ships with the offsite backup work).
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "infra/github/workflows-proposed/chrome-ai-ledger-anchor.yml"
BODY = WORKFLOW.read_text()
VERIFIED_PINS = {
    "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
    "actions/setup-python": ("6d4fd22b20465ccc0f7354476588e8df7c9ca0e0", "v7.1.0"),
}
GUARD = "steps.guard.outputs.activated == 'true'"


def top_block(key: str) -> list[str]:
    match = re.search(rf"^{key}:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)+)", BODY, re.M)
    return [line for line in (match.group(1).splitlines() if match else []) if line.strip()]


def steps() -> list[str]:
    section = BODY[BODY.index("    steps:\n") + len("    steps:\n"):]
    return [chunk for chunk in re.split(r"(?m)^      - ", section) if chunk.strip()]


def run_blocks() -> list[str]:
    out, lines = [], BODY.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)run:\s*(.*)$", line)
        if not match:
            continue
        indent, rest = len(match.group(1)), match.group(2)
        if rest in {"|", ">", "|-", ">-"}:
            block = []
            for follow in lines[index + 1:]:
                if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                    break
                block.append(follow)
            out.append("\n".join(block))
        else:
            out.append(rest)
    return out


def test_it_is_proposed_not_active():
    assert WORKFLOW.exists() and not (ROOT / ".github/workflows/chrome-ai-ledger-anchor.yml").exists()
    assert BODY.startswith("# NOT ACTIVE")


def test_only_schedule_and_manual_dispatch_can_start_it():
    triggers = {m.group(1) for line in top_block("on") if (m := re.match(r"^  ([a-z_]+):", line))}
    assert triggers == {"workflow_dispatch", "schedule"}
    assert len(re.findall(r"- cron:", BODY)) == 1


def test_permissions_are_the_two_documented_ones_and_never_widened():
    grants = dict(re.findall(r"^\s+([a-z-]+):\s*(\w+)", "\n".join(top_block("permissions")), re.M))
    assert grants == {"contents": "write", "actions": "read"}
    assert not re.search(r"^\s{4,}permissions:", BODY, re.M) and "id-token" not in BODY and "write-all" not in BODY


def test_every_action_is_pinned_to_the_verified_full_commit_sha():
    found = re.findall(r"^\s*(?:- )?uses:\s*(\S+)(?:\s+#\s*(\S+))?\s*$", BODY, re.M)
    assert found
    for target, comment in found:
        name, _, ref = target.partition("@")
        assert VERIFIED_PINS[name] == (ref, comment), target
    pins_file = ROOT / "infra/github/action-pins.json"
    if pins_file.exists():      # present once the offsite backup work is merged
        recorded = json.loads(pins_file.read_text())["actions"]
        assert all(recorded[n]["sha"] == s and recorded[n]["tag"] == t for n, (s, t) in VERIFIED_PINS.items())


def test_the_job_is_off_unless_the_private_repo_variable_is_exactly_true():
    job_if = re.search(r"^    if: (.+)$", BODY, re.M).group(1)
    assert "github.repository == 'bezzantsam/chrome-ai'" in job_if and "github.event.repository.private == true" in job_if
    assert "vars.CHROME_AI_LEDGER_ANCHOR_ENABLED == 'true'" in job_if


def test_every_step_that_touches_data_secrets_or_the_anchor_branch_is_gated_by_the_guard():
    ungated = []
    for step in steps():
        name = re.search(r"name:\s*(.+)", step)
        if GUARD in step:
            continue
        ungated.append(name.group(1) if name else step.splitlines()[0])
    # the code checkout, python setup and the guard itself are the only steps that may run before activation
    assert len(ungated) == 3
    assert "actions/checkout" in ungated[0] and "setup-python" in ungated[1] and ungated[2].startswith("Activation guard")
    always = [s for s in steps() if "always()" in s]
    assert always and all(GUARD in s for s in always)


def test_secrets_exist_only_in_step_level_env_never_workflow_or_job_env():
    for block in (top_block("env"),):
        assert not any("secrets." in line for line in block)
    job_env = re.search(r"^    env:\n((?:      .+\n)+)", BODY, re.M).group(1)
    assert "secrets." not in job_env
    for step in steps():
        if "secrets." in step:
            assert re.search(r"^        env:\n", step, re.M), step
    assert "secrets.CHROME_AI_LEDGER_ANCHOR_SIGNING_KEY" in BODY and "secrets.SUPABASE" not in BODY and "DATABASE_URL" not in BODY


def test_no_expression_is_ever_interpolated_into_a_shell_command():
    for block in run_blocks():
        assert "${{" not in block, block


def test_the_push_is_a_plain_fast_forward_to_the_anchor_branch_only():
    pushes = [line.strip() for block in run_blocks() for line in block.splitlines() if "git" in line and "push" in line]
    assert pushes == ["git -C anchors push origin HEAD:ledger-anchors"]
    for forbidden in ("--force", "--force-with-lease", " -f ", "+HEAD", ":main", "git reset", "git rebase", "--amend", "git tag", "gh pr ", "gh release", "curl ", "wget "):
        assert forbidden not in BODY.replace("# ", ""), forbidden


def test_only_the_anchor_checkout_keeps_credentials_and_the_code_checkout_does_not():
    checkouts = [s for s in steps() if "actions/checkout" in s]
    assert len(checkouts) == 2
    code, anchors = checkouts
    assert "persist-credentials: false" in code and "path: code" in code
    assert "persist-credentials: true" in anchors and "ref: ledger-anchors" in anchors and "fetch-depth: 0" in anchors


def test_runs_are_serialised_and_never_cancelled_midway():
    block = "\n".join(top_block("concurrency"))
    assert "group: chrome-ai-ledger-anchor" in block and "cancel-in-progress: false" in block


def test_the_existing_chain_is_verified_before_anything_is_added_and_again_before_the_push():
    text = "\n".join(run_blocks())
    first_verify = text.index("ledger_anchor verify --repo ../anchors --ref HEAD")
    create = text.index("ledger_anchor create")
    second_verify = text.index("ledger_anchor verify --repo ../anchors --ref HEAD --backup-dir ../primary")
    push = text.index("push origin")
    assert first_verify < create < second_verify < push


def test_the_commands_the_workflow_calls_exist_with_the_flags_used():
    from chrome_ai import ledger_anchor as la, ledger_anchor_offsite as lo
    calls = re.findall(r"python -m chrome_ai\.(ledger_anchor_offsite|ledger_anchor) (\w[\w-]*)", "\n".join(run_blocks()))
    assert {("ledger_anchor", "guard"), ("ledger_anchor", "verify"), ("ledger_anchor", "create"),
            ("ledger_anchor_offsite", "put"), ("ledger_anchor_offsite", "verify")} == set(calls)
    for module, sub in set(calls):
        mod = la if module == "ledger_anchor" else lo
        with pytest.raises(SystemExit) as stop:
            mod.main([sub, "--help"])
        assert stop.value.code == 0
    assert (ROOT / "chrome_ai/private_cloud_backup.py").exists()
    for test in re.findall(r"tests/(test_\w+\.py)", BODY):
        assert (ROOT / "tests" / test).exists(), test


def test_the_offsite_copy_is_a_separate_opt_in_with_its_own_variable():
    step = next(s for s in steps() if "Optional offsite copy" in s)
    assert GUARD in step and "vars.CHROME_AI_LEDGER_ANCHOR_OFFSITE == 'true'" in step
    assert "ledger_anchor_offsite put" in step and "rm " not in step and "delete" not in step


def test_the_signing_key_is_a_secret_and_the_public_key_and_witness_are_plain_variables():
    assert "secrets.CHROME_AI_LEDGER_ANCHOR_SIGNING_KEY" in BODY
    assert "vars.CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY" in BODY and "vars.CHROME_AI_LEDGER_ANCHOR_WITNESS_COMMIT" in BODY
    assert "secrets.CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY" not in BODY
