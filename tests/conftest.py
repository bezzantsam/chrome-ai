"""Shared, lazily imported fixtures: ONE throwaway PostgreSQL cluster for the whole session (skips cleanly when no server
binaries exist; set CHROME_AI_TEST_PG_BIN to point at them and CHROME_AI_REQUIRE_INTEGRATION=1 to make absence a failure)."""
from __future__ import annotations

import subprocess

import pytest

from integration_gate import pytest_make_collect_report, pytest_runtest_makereport, require_module  # noqa: F401  (hooks)


@pytest.fixture(scope="session")
def pg_cluster(tmp_path_factory):
    require_module("psycopg")
    from test_offsite_integration import Postgres, find_pg_bin, unavailable   # lazy: that module imports optional packages
    bindir = find_pg_bin()
    if bindir is None:
        unavailable("PostgreSQL server binaries (initdb, pg_ctl, postgres) not found; set CHROME_AI_TEST_PG_BIN")
    server = Postgres(bindir, tmp_path_factory.mktemp("pg-session"))
    try:
        server.start()
    except subprocess.CalledProcessError as exc:
        server.stop()
        unavailable(f"could not start a throwaway PostgreSQL ({(exc.stderr or '')[:200]})")
    yield server
    server.stop()
