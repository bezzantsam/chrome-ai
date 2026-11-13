# Chrome-AI scheduled shadow issuance: activation checklist

**November 2026:** The first forecast run is already securely archived in the isolated Supabase project: 31 predictions, one issuance, and four original SHA-verified files. The original 2026-11-11 forecast and the frozen 2027 sunrise experiment must remain unchanged.

## New cloud code is STAGED, not activated

This implementation deliberately does not turn on GitHub's scheduled workflow from a feature branch. GitHub Actions scheduled workflows run from the default branch only. The 2027 run is inactive until this change passes CI, the credential preflight succeeds and a reviewed PR is merged to the default branch.

- Runner: `chrome_ai/cloud_automation.py`.
- Workflow: `.github/workflows/chrome-ai-shadow-cloud.yml`.
- Repo secret setup helper: `chrome_ai/setup_forecast_secret.py`.
- Dedicated non-superuser role: `chrome_ai_forecast_writer`, currently **NOLOGIN**, with 8 RLS policies and only SELECT on model/identity, SELECT+INSERT on archive/issuance/prediction. No UPDATE, DELETE or model-registration INSERT privileges. It is not a public/browser role.
- Required Actions secret: `CHROME_AI_FORECAST_DATABASE_URL` (the **writer** role, not postgres). No secrets are tracked in Git.
- SHA-pinned research model: `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`. Always retrieved from the already archived database bytes; **no retraining** in GitHub Actions.

## Activate credentials safely — user runs once on Mac

**First rotate the previously exposed `postgres` password in Supabase database settings.** This changes no archived forecasts. Never reuse the password that was pasted into chat. Don't paste any password or connection URI into chat.

On Mac, install/authenticate GitHub CLI if necessary:

```bash
brew install gh
gh auth login
```

Check out this feature branch on the existing Mac clone and install pinned dependencies:

```bash
git fetch origin feature/scheduled-shadow-cloud-issuance
git switch feature/scheduled-shadow-cloud-issuance
python -m pip install -r requirements-cloud.txt
```

Run the local helper:

```bash
python -m chrome_ai.setup_forecast_secret
```

It requires an already authenticated `gh` CLI; prompts invisibly for your **new rotated** admin password; creates a **different random, 48-byte-token password** for the restricted writer; checks it can log into the correct project and read the matching frozen model; then pipes the entire URL directly into `gh secret set CHROME_AI_FORECAST_DATABASE_URL --repo bezzantsam/chrome-ai`. The password is never displayed or stored in `.env`, and the GitHub secret value is not committed. If setup fails, the script disables the writer role again.

`.gitignore` already excludes `.env` and `.env.*`; however, **GitHub Actions Secrets**, not a local env file, is required for unattended Actions execution.

## Preflight and launch

Review CI results on the new PR; if tests pass and the secret is configured, review/merge this code onto the **default branch**, because the new YAML has no active schedule before then. Run the workflow manually with its `preflight` choice to confirm the project identity, scoped credential, and original frozen SHA. Preflight does **not** fetch NOAA or write forecasts.

After successful preflight, the job checks on July 25–August 24, 2027 at 13:00 UTC (06:00 PDT), whether it should issue an August 2027 shadow vintage. Outside those dates it makes no database write. Actions schedule may be delayed; an individual missed day is never backdated.

Predeclared prospective scoring vintage: for each August target date, choose the **first successful server-accepted issuance whose Los Angeles local calendar date is exactly seven days earlier**. Multiple runs are permitted as separate timestamped vintages. If none was accepted on that calendar date, primary scoring coverage for the target is missing; do not invent one. This selection will be implemented in the later evaluation service.

Each run fetches the official NOAA Astoria predicted tide CSV, verifies all August tide dates, loads only the SHA-pinned model, generates strictly future shadow predictions, replays them from the original source bytes, then writes and re-verifies the issued source/ledger/manifest bytes and all predictions **in one Postgres transaction**. It rejects missing days, hash mismatches, wrong project/role, inconsistent clocks, and stale issuance claims. The job does not publish user-facing fishing advice, evaluate 2027 outcomes, auto-train a replacement, or charge customers.

Still needed beyond this step: external object backup/retention, real scheduled preflight and run evidence, after-publication WDFW observations, prospective scoring, operational monitoring, read-only dashboard and subsequent human-gated model promotion.
