# Required-integration CI: why it exists, what it runs, how to activate it

**Status: the workflow file is active at `.github/workflows/chrome-ai-integration.yml` on this branch.** It triggers on `pull_request` and `workflow_dispatch`. The matrix jobs are `integration (3.11)` and `integration (3.12)`, and `CHROME_AI_REQUIRE_INTEGRATION=1` fails the job on a missing dependency or an unlisted skip. An earlier head of this PR passed those jobs on GitHub; that result does not apply to later commits until they run. Making the jobs required checks is a branch-protection change and is **not** done by this PR. A green Actions run is not evidence that branch protection requires the jobs. Nothing here creates a cloud resource or spends money (moto is a local mock; credentials in the tests are dummies).

## The gap this addresses

The existing `tests` job installs `requirements-research.txt` and `requirements-cloud.txt` only. The offsite-backup and
disaster-recovery tests have two backends: a fake `aws` script (always runs) and **moto + the real `aws` CLI** (skipped when either is
missing). Before this change a skip was indistinguishable from a pass, and the real-CLI half of the disaster-recovery rehearsal had never
run on a clean machine. When it finally did (below), it exposed a test defect that the skip had been hiding.

## What is added

| File | Purpose |
|---|---|
| `infra/github/requirements-integration.in` / `.lock` | Source and **hash-locked, universal** lock (`uv pip compile --universal --generate-hashes`): `moto[server]==5.2.5`, `awscli==1.46.3`, flask, boto3/botocore, psycopg, cryptography and the research stack. Installs only with `--require-hashes --only-binary=:all:`. |
| `tests/integration_gate.py` + `tests/conftest.py` | `CHROME_AI_REQUIRE_INTEGRATION=1` makes **every** skip a failure (see below). |
| `tests/test_integration_gate.py` (14 tests) | Proves the gate: each skip construct is converted, the allow-list has exactly two entries, no test file bypasses the gate. |
| `tests/test_integration_ci_workflow.py` (6 tests) | Pins the proposed workflow (hash-pinned install, switch set, no weakening flag, no secrets, `contents: read`, action SHAs match `action-pins.json`), the lock (every package hashed, tools present) and guards **all** workflow files against invalid plain-scalar YAML. |
| `.github/workflows/chrome-ai-integration.yml` | The job: Python 3.11 and 3.12, `CHROME_AI_REQUIRE_INTEGRATION: '1'`, hash-locked install, prints `aws --version`, `moto_server --help`, the PostgreSQL `initdb` paths, then `python -m pytest tests -q -rs`. Triggers: `pull_request`, `workflow_dispatch`. |

The lock is regenerated with
`uv pip compile infra/github/requirements-integration.in --universal --generate-hashes --python-version 3.11 -o infra/github/requirements-integration.lock`.

## How the switch works

`CHROME_AI_REQUIRE_INTEGRATION=1` (any of `1/true/yes/on`) does three things:

1. `require_module(...)`/`unavailable(...)` (used by every integration test file and fixture) **fail** instead of skipping.
2. A `pytest_runtest_makereport` / `pytest_make_collect_report` hook in `tests/conftest.py` converts **any other skip** (a `skip` or
   `skipif` mark, `pytest.skip()` inside a fixture or test, `importorskip`, a module-level skip) into a failure with
   "unexpected skip converted to a failure" unless its reason is on the allow-list. `xfail` is left alone.
3. Without the variable nothing changes: developer machines still skip politely.

`tests/test_integration_gate.py` proves each skip kind in a real subprocess, with the switch on and off.

### Remaining skips (the complete list, one by one)

| # | Test | Skips when | Why it is legitimate |
|---|---|---|---|
| 1 | `tests/test_offsite_integration.py` "command log is only recorded by the fake CLI backend" (`[moto]` variant of the command-log test) | always, for the moto backend | The assertion inspects the *fake* `aws` script's call log. A real `aws` CLI talking to moto records no such log, so there is nothing to assert; the fake variant of the same test runs and passes. It is not a missing dependency. |
| 2 | `tests/test_ledger_schema_rebuild.py` "MAINTAIN exists from PostgreSQL 17" | only on PostgreSQL 16 | The test grants the `MAINTAIN` privilege to the writer and expects detection. `MAINTAIN` does not exist before PostgreSQL 17, so on 16 the statement is invalid and there is nothing to detect. On 17/18 it runs. |

Every other skip is now a failure when the switch is set. The allow-list has exactly these two entries and a test fails if it grows.

## Observed results (local, this review)

Local run of exactly the proposed job's configuration, in fresh virtualenvs created with
`python -m pip install --require-hashes --only-binary=:all: -r infra/github/requirements-integration.lock`, `env -i` (no ambient AWS
variables), `aws` and `moto_server` resolved from the venv only, `CHROME_AI_REQUIRE_INTEGRATION=1`, full `tests` directory:

| Python | PostgreSQL | Result |
|---|---|---|
| 3.11.18 | 16.15 | **941 passed, 2 skipped** (both allow-listed) |
| 3.12.16 | 17.11 | **942 passed, 1 skipped** (command log only) |
| 3.13.5 | 18.6 | **942 passed, 1 skipped** (command log only) |
| 3.13.5 | 16.15 | **941 passed, 2 skipped** (both allow-listed) |

The first required run had **3 failures** that the previous skipping had hidden; see "Defect found" below. After the fix the counts above are
what remains.

Deliberate missing dependency (the job must go red):

| Run (Python 3.12.16, PostgreSQL 16.15, full `tests`, clean `env -i`) | Result |
|---|---|
| `aws` and `moto_server` **not** on `PATH`, `CHROME_AI_REQUIRE_INTEGRATION=1` | **FAIL, exit 1: 909 passed, 1 skipped, 1 failed, 32 errors.** Every error/failure reads "integration prerequisite missing: moto_server and the aws CLI are not installed" (the failed test is `test_required_prerequisites_are_present_when_required`). |
| Same environment, switch **off** (control) | **exit 0: 910 passed, 33 skipped.** This is what the current CI would show: the same missing tools pass silently. |
| A Python environment without moto/awscli (`grok-venv3.12`), switch on | **FAIL, exit 1** (same counts as the first row; the tools are absent there too) |

A missing PostgreSQL binary could **not** be demonstrated end to end on this box: `/usr/lib/postgresql/17` exists here and the tests fall
back to it, so pointing `CHROME_AI_TEST_PG_BIN` at a bad path still finds a server. That case is covered by `tests/test_integration_gate.py`
(prerequisite assertions and the fixture's `unavailable()` path), not by a failing end-to-end run.

### Defect found by the required run

`tests/test_offsite_integration.py::Store.overwrite` (used by the disaster-recovery tamper tests `test_a_corrupted_offsite_copy...`,
`..._truncated_...`, `test_rollback_to_an_older_offsite_copy...`, moto variants) ran the real `aws s3 cp` with the ambient environment.
It passed on a developer box that exports `AWS_*` variables and failed on a clean runner because the CLI refuses to run without a
credential. Fixed (dummy moto credentials supplied by the helper); regression test
`test_overwriting_an_object_needs_no_ambient_aws_credentials` (both backends; fails if the fix is reverted, mutation-checked).

### Defect found by `actionlint` (pre-existing in #17)

Both `infra/github/workflows-proposed/chrome-ai-offsite-backup.yml` and `chrome-ai-offsite-restore-drill.yml` contained
`run: python -m pip install --require-hashes --only-binary=:all: -r ...`. `:all: ` (colon + space) inside an unquoted YAML scalar is a
syntax error, so GitHub would have rejected both workflows the moment they were activated. Fixed by using a `run: |` block in both
files; `test_no_workflow_in_the_repository_contains_an_invalid_plain_scalar` now guards every workflow file in the repository.

## Validation of the proposed workflow

OBSERVED:

* `actionlint 1.7.12` (installed with `pip install actionlint-py`): **no findings** on `chrome-ai-integration.yml`, on the other three proposed
  workflows and on the active `.github/workflows/chrome-ai-tests.yml` (after the YAML fix above; before it, three files failed to parse).
* `python infra/github/verify_pins.py --skip-images`: both pinned actions (`checkout` v7.0.1, `setup-python` v7.1.0) resolve to the pinned SHAs.
* The install line and the full test command were executed locally in the configuration above.

NOT DONE (state plainly): `act` dry run - **not feasible on this box** (no Docker). It would not reproduce GitHub's `ubuntu-latest` image
(PostgreSQL binaries) anyway. Command for a machine with Docker: `act pull_request -W .github/workflows/chrome-ai-integration.yml -j integration --matrix python-version:3.12`.
OBSERVED on GitHub for an earlier head only (PR #23, head `fa3f7bb`, run 43588173594, switch `CHROME_AI_REQUIRE_INTEGRATION: 1` visible in the job environment). This merge needs its own run before those numbers are claimed for the new commit:

| Job | Result | Skips |
|---|---|---|
| `integration (3.11)` (Python 3.11.18) | **942 passed, 1 skipped**, 156 s | `test_offsite_integration.py` command-log (allow-listed) |
| `integration (3.12)` (Python 3.12.16) | **942 passed, 1 skipped**, 300 s | the same one |

The runner image has exactly one PostgreSQL installed: `/usr/lib/postgresql/18/bin/initdb` (major 18; the minor was not logged). With 18 the
MAINTAIN test runs, which is why only one skip remains. The unit `tests` jobs of the same head: 911 passed, 32 skipped (3.11 and 3.12). Those skips are the ones the integration job is there to stop hiding. **Still not enforced:** these jobs are not a branch-protection required check. The branch-protection API is unavailable on this private repository (HTTP 403), and this PR does not change that protection.

### Expected result once activated

Two jobs, `integration (3.11)` and `integration (3.12)`, both green, about 940 passed, **at most 2 skipped** and only the allow-listed ones in `-rs`
(1 skip if the runner's PostgreSQL is 17 or newer, 2 if it is 16; observed: 1, runner PostgreSQL 18). The "Show the tools" step prints the PostgreSQL major(s) installed
on the runner. Any other skip, or a missing `aws`, `moto_server`, `psycopg`, `cryptography` or PostgreSQL binary, makes
the job fail with the reason in the log.

## Activation remaining (repository owner)

The workflow file is already at `.github/workflows/chrome-ai-integration.yml` on this branch, stacked on PR #22. Do not merge this PR into `main`. Run `python infra/github/verify_pins.py --skip-images`, confirm the GitHub jobs for this commit are green with only the allow-listed skips, then, as a separate change, add `integration (3.11)` and `integration (3.12)` to branch protection for the intended base. Confirm they block a deliberately failing PR before calling the CI gap closed. The two offsite workflows still need the review in `docs/ACTIVATION_CHECKLIST.md`; do not activate them as part of this change.
