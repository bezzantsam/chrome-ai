"""One switch for 'a missing integration dependency must FAIL, not skip'.

``CHROME_AI_REQUIRE_INTEGRATION=1`` (the required CI job) does three things:

1. ``unavailable()`` and ``require_module()`` fail instead of skipping (PostgreSQL binaries, moto, the aws CLI, psycopg,
   cryptography, the offsite module);
2. a pytest hook turns ANY other skipped test into a failure unless its reason is in ``LEGITIMATE_SKIPS`` below, so a new
   ``pytest.skip`` / ``importorskip`` / ``skipif`` that someone adds later cannot silently weaken the job;
3. ``tests/test_integration_gate.py`` asserts the prerequisites are present and proves the gate itself works.

Without the variable (a contributor laptop) every dependency skips cleanly with its reason, as before.
"""
from __future__ import annotations

import importlib
import os

import pytest

ENV = "CHROME_AI_REQUIRE_INTEGRATION"


def required() -> bool:
    return os.environ.get(ENV) == "1"


# reason fragment -> why skipping is legitimate even in the required job. Keep this list short and justified.
LEGITIMATE_SKIPS = {
    "command log is only recorded by the fake CLI backend":
        "the same test is parametrised over fake-cli and moto; only the fake aws CLI writes a command log, so the moto "
        "variant has nothing to inspect (the fake-cli variant runs the assertion)",
    "MAINTAIN exists from PostgreSQL 17":
        "PostgreSQL 16 has no MAINTAIN privilege; the test runs on 17 and 18, which the required job's runner provides (and "
        "which were run locally)",
}


def unavailable(reason: str):
    if required():
        pytest.fail(f"integration prerequisite missing: {reason}")
    pytest.skip(reason)


def require_module(name: str, reason: str | None = None):
    """``pytest.importorskip`` that fails (not skips) in the required job."""
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        if required():
            pytest.fail(f"integration prerequisite missing: cannot import {name} ({exc})", pytrace=False)
        pytest.skip(reason or f"could not import {name}", allow_module_level=True)


def skip_is_legitimate(reason: str) -> bool:
    return any(fragment in reason for fragment in LEGITIMATE_SKIPS)


def _reason(report) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if required() and report.skipped and not hasattr(report, "wasxfail") and not skip_is_legitimate(_reason(report)):
        report.outcome = "failed"
        report.longrepr = f"{ENV}=1: unexpected skip converted to a failure: {_reason(report)}"


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    outcome = yield
    report = outcome.get_result()
    if required() and report.skipped and not skip_is_legitimate(_reason(report)):
        report.outcome = "failed"
        report.longrepr = f"{ENV}=1: a module was skipped at collection: {_reason(report)}"
