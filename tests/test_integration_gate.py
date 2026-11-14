"""CHROME_AI_REQUIRE_INTEGRATION=1: prerequisites are present, and every kind of skip becomes a failure (except the listed ones)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest

import integration_gate as gate
from test_offsite_integration import find_pg_bin, find_tool

TESTS = Path(__file__).resolve().parent


def test_required_prerequisites_are_present_when_required():
    missing = []
    for module in ("psycopg", "cryptography", "moto", "flask"):
        try:
            __import__(module)
        except ImportError:
            missing.append(f"python module {module}")
    if find_pg_bin() is None:
        missing.append("PostgreSQL server binaries (initdb, pg_ctl, postgres)")
    for tool in ("aws", "moto_server"):
        if find_tool(tool) is None:
            missing.append(f"executable {tool}")
    if gate.required():
        assert not missing, "CHROME_AI_REQUIRE_INTEGRATION=1 but missing: " + "; ".join(missing)


def run_probe(tmp_path: Path, body: str, *, require: bool, extra_conftest: str = "") -> subprocess.CompletedProcess:
    (tmp_path / "conftest.py").write_text("from integration_gate import pytest_runtest_makereport, pytest_make_collect_report  # noqa: F401\n" + extra_conftest)
    (tmp_path / "test_probe.py").write_text(textwrap.dedent(body))
    env = {**os.environ, "PYTHONPATH": str(TESTS) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    env.pop(gate.ENV, None)
    if require:
        env[gate.ENV] = "1"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rsf", str(tmp_path)],
                          capture_output=True, text=True, env=env, cwd=tmp_path)


def summary(done: subprocess.CompletedProcess) -> str:
    return done.stdout.strip().splitlines()[-1]


SKIPPERS = {
    "plain_skip": "import pytest\ndef test_a():\n    pytest.skip('anything')\n",
    "skipif_mark": "import pytest\n@pytest.mark.skipif(True, reason='nope')\ndef test_a():\n    pass\n",
    "skip_mark": "import pytest\n@pytest.mark.skip(reason='nope')\ndef test_a():\n    pass\n",
    "fixture_skip": "import pytest\n@pytest.fixture\ndef f():\n    pytest.skip('fixture says no')\ndef test_a(f):\n    pass\n",
    "importorskip": "import pytest\npytest.importorskip('a_module_that_does_not_exist_xyz')\ndef test_a():\n    pass\n",
    "module_level_skip": "import pytest\npytest.skip('whole module', allow_module_level=True)\ndef test_a():\n    pass\n",
    "unavailable_helper": "import integration_gate\ndef test_a():\n    integration_gate.unavailable('no moto')\n",
    "require_module_helper": "import integration_gate\nintegration_gate.require_module('a_module_that_does_not_exist_xyz')\ndef test_a():\n    pass\n",
}


def probe(tmp_path: Path, name: str, body: str, *, require: bool) -> subprocess.CompletedProcess:
    folder = tmp_path / name
    folder.mkdir()
    return run_probe(folder, body, require=require)


@pytest.mark.parametrize("name", sorted(SKIPPERS))
def test_every_kind_of_skip_is_a_failure_when_required_and_a_skip_otherwise(tmp_path, name):
    required = probe(tmp_path, "required", SKIPPERS[name], require=True)
    assert required.returncode != 0, required.stdout
    assert "failed" in summary(required) or "error" in summary(required), required.stdout
    relaxed = probe(tmp_path, "relaxed", SKIPPERS[name], require=False)
    assert relaxed.returncode in (0, 5), relaxed.stdout           # 5 = module skipped before any test was collected
    assert "skipped" in summary(relaxed) or "no tests ran" in summary(relaxed), relaxed.stdout


def test_a_listed_legitimate_skip_still_skips_when_required_and_an_unlisted_one_does_not(tmp_path):
    for index, reason in enumerate(gate.LEGITIMATE_SKIPS):
        ok = probe(tmp_path, f"listed{index}", f"import pytest\ndef test_a():\n    pytest.skip({reason!r})\n", require=True)
        assert ok.returncode == 0 and "1 skipped" in summary(ok), ok.stdout
    unlisted = probe(tmp_path, "unlisted", "import pytest\ndef test_a():\n    pytest.skip('PostgreSQL is not installed')\n", require=True)
    assert unlisted.returncode != 0 and "unexpected skip converted to a failure" in unlisted.stdout


def test_expected_failures_and_passes_are_untouched_by_the_gate(tmp_path):
    done = probe(tmp_path, "x", "import pytest\n@pytest.mark.xfail(reason='known')\ndef test_a():\n    assert False\ndef test_b():\n    pass\n", require=True)
    assert done.returncode == 0 and "1 passed" in summary(done) and "1 xfailed" in summary(done)


def test_the_legitimate_skip_list_is_exactly_the_documented_one_and_each_has_a_reason():
    assert set(gate.LEGITIMATE_SKIPS) == {"command log is only recorded by the fake CLI backend", "MAINTAIN exists from PostgreSQL 17"}
    assert all(len(why) > 40 for why in gate.LEGITIMATE_SKIPS.values())


def test_no_test_file_uses_importorskip_or_reads_the_switch_except_the_gate_and_the_offsite_module():
    offenders = []
    for path in TESTS.glob("*.py"):
        if path.name in ("test_integration_gate.py", "integration_gate.py"):
            continue
        text = path.read_text()
        if "importorskip" in text:
            offenders.append(f"{path.name}: importorskip (use integration_gate.require_module)")
        if 'environ.get("CHROME_AI_REQUIRE_INTEGRATION")' in text:
            offenders.append(f"{path.name}: reads the switch itself")
    assert offenders == []


def test_the_inventory_of_skip_constructs_in_the_suite_is_complete_and_small():
    """Every ``pytest.skip(`` / skipif / mark.skip in tests/ is listed here, so a new one has to be reviewed and justified."""
    found = {}
    for path in sorted(TESTS.glob("*.py")):
        if path.name in ("test_integration_gate.py", "integration_gate.py"):
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if "pytest.skip(" in line or "skipif" in line or "mark.skip" in line:
                found[path.name] = found.get(path.name, []) + [line.strip()]
    assert found == {
        "test_ledger_schema_rebuild.py": ['pytest.skip("MAINTAIN exists from PostgreSQL 17")'],
        "test_offsite_integration.py": ['pytest.skip("command log is only recorded by the fake CLI backend")'],
    }, found
