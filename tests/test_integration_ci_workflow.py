"""The proposed REQUIRED-integration CI job, its hash-locked tool set, and a guard against invalid workflow YAML."""
from __future__ import annotations

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / "infra/github/workflows-proposed/chrome-ai-integration.yml"
LOCK = ROOT / "infra/github/requirements-integration.lock"
SOURCE = ROOT / "infra/github/requirements-integration.in"
PINS = json.loads((ROOT / "infra/github/action-pins.json").read_text())


def all_workflow_files() -> list[Path]:
    return sorted([*(ROOT / "infra/github/workflows-proposed").glob("*.yml"), *(ROOT / ".github/workflows").glob("*.yml"),
                   *(ROOT / "infra/github").glob("*.proposed.yml")])


def plain_scalar_problems(text: str) -> list[str]:
    """Plain (unquoted, non block) scalars containing ': ' are invalid YAML (they parse as a nested mapping and GitHub rejects
    the file). Found in the offsite workflows: ``run: pip install --only-binary=:all: -r ...``."""
    problems, block_indent = [], None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if stripped and indent > block_indent:
                continue
            block_indent = None
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^(\s*)(?:- )?([A-Za-z_][\w.\-]*): (.*)$", line)
        if not match:
            continue
        value = match.group(3).strip()
        if value[:1] in ('|', '>'):
            block_indent = len(match.group(1)) + (2 if line.lstrip().startswith("- ") else 0)
            continue
        if value[:1] in ('"', "'", "{", "[", "&", "*", "!") or value.startswith("#"):
            continue
        value = re.split(r"\s#", value)[0]
        if ": " in value or value.endswith(":"):
            problems.append(f"line {number}: plain scalar contains ': ' -> {value[:70]}")
    return problems


def test_no_workflow_in_the_repository_contains_an_invalid_plain_scalar():
    for path in all_workflow_files():
        assert plain_scalar_problems(path.read_text()) == [], path.name


def test_the_plain_scalar_check_catches_the_defect_that_shipped_in_the_offsite_workflows():
    bad = "steps:\n  - run: python -m pip install --require-hashes --only-binary=:all: -r infra/x.lock\n"
    assert plain_scalar_problems(bad)
    fixed = "steps:\n  - run: |\n      python -m pip install --require-hashes --only-binary=:all: -r infra/x.lock\n"
    assert plain_scalar_problems(fixed) == []
    assert plain_scalar_problems("steps:\n  - run: 'echo a: b'\n") == []
    assert plain_scalar_problems("name: Install dependencies (hash-pinned: moto)\n")


def test_the_required_integration_job_sets_the_switch_installs_hash_pinned_and_cannot_be_weakened():
    text = WORKFLOW.read_text()
    assert re.search(r"^    env:\n      CHROME_AI_REQUIRE_INTEGRATION: '1'$", text, re.M)
    assert "python -m pip install --require-hashes --only-binary=:all: -r infra/github/requirements-integration.lock" in text
    assert "python -m pytest tests -q -rs -p no:cacheprovider" in text
    for weakening in ("continue-on-error", "|| true", "--deselect", "-k ", "--ignore", "secrets.", "CHROME_AI_ALLOW_LOOPBACK", "pull_request_target", "workflow_run"):
        assert weakening not in text, weakening
    assert re.search(r"^permissions:\n  contents: read$", text, re.M)
    assert "'3.11'" in text and "'3.12'" in text
    assert re.search(r"^on:\n  pull_request:\n  workflow_dispatch:$", text, re.M)
    assert "aws --version" in text and "moto_server --help" in text and "initdb" in text      # the job names its tools before the tests


def test_every_action_in_it_is_pinned_to_the_verified_sha():
    for name, sha in re.findall(r"uses: ([\w\-/]+)@([0-9a-f]{40})", WORKFLOW.read_text()):
        assert PINS["actions"][name]["sha"] == sha
    assert not re.search(r"uses: [\w\-/]+@(?![0-9a-f]{40})", WORKFLOW.read_text())


def lock_packages() -> dict[str, list[str]]:
    packages, current = {}, None
    for line in LOCK.read_text().splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+(?:\[[\w,]+\])?)==([\w.!+\-]+)", line)
        if match:
            current = f"{match.group(1).lower()}=={match.group(2)}"
            packages[current] = []
        elif current and "--hash=sha256:" in line:
            packages[current].append(re.search(r"sha256:([0-9a-f]{64})", line).group(1))
    return packages


def test_the_lock_pins_every_package_exactly_with_hashes_and_contains_the_tools():
    packages = lock_packages()
    assert len(packages) > 40 and all(hashes for hashes in packages.values())
    names = {p.split("==")[0] for p in packages}
    for required in ("moto", "awscli", "flask", "psycopg", "cryptography", "boto3", "botocore"):
        assert required in names, required
    assert "moto==5.2.5" in packages and "awscli==1.46.3" in packages
    assert not re.search(r"^\s*(?:-e|git\+|https?://)", LOCK.read_text(), re.M)


def test_the_lock_is_derived_from_the_repository_cloud_requirements_and_the_two_tool_pins():
    source = SOURCE.read_text()
    assert "-r ../../requirements-cloud.txt" in source and "moto[server]==5.2.5" in source and "awscli==1.46.3" in source
    packages = lock_packages()
    for line in (ROOT / "requirements-cloud.txt").read_text().splitlines():
        match = re.match(r"^psycopg\[binary\]==([\d.]+)", line)
        if match:
            assert f"psycopg=={match.group(1)}" in packages
