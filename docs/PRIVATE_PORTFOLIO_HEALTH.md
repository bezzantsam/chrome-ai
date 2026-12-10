# Chrome-AI private portfolio health report

Chrome-AI's forecasting and WDFW prospective-evaluation workflows are already installed on the default branch using commit-pinned reviewed source and GitHub Actions Secrets. This additional feature builds a **private, read-only ML operations dashboard** from the isolated Supabase database. It is not a new database or public website, does not require any new password, and does not change any forecasts, sources or observations.

## What the report shows

- Attested frozen Ridge model SHA-256 is reverified directly from original archived bytes.
- The 31 unchanged November 2026 predictions are checked against the exact original run ID. Missing originals make the job fail.
- Total forecast/prediction counts, and how many August 2027 dates actually have a first **server-accepted** issuance exactly seven Pacific calendar days ahead. The original November 2026 vintage does not count toward that 7-day coverage.
- Count and latest cloud acceptance time for the four official-source families: WDFW Buoy 10, ODFW Columbia weekly report, NOAA Astoria predicted tides and NDBC 46029 observations; stale or missing sources are explicitly flagged.
- Number of **unapproved** WDFW 2027 candidate observations and diagnostic snapshots, if any. Future MAE is never described as proven skill; missing forecasts/outcomes do not become zero values.
- A self-contained `index.html` file and `summary.md` GitHub Actions run summary. These exist **only inside the private repo's GitHub Actions run/artifact**, not on a public site or external hosted dashboard.

## Security and research limits

The code validates the existing scoped `chrome_ai_forecast_writer` credentials and isolated project identity, rechecks frozen-model original bytes and wraps all queries in a **PostgreSQL transaction READ ONLY**. It emits only aggregate counts, dates and operational statuses. It does not include database URL, credentials, source bytes, individual forecasts, individual fishing outcomes or personally identifying information.

`independent_prospective_skill_approved` is always false. Real 2027 skill cannot be claimed until post-season official WDFW sampling, regulations, revisions and publication times have been independently checked.

The workflow intentionally pins its source code to a specific reviewed commit SHA and uses the existing `CHROME_AI_FORECAST_DATABASE_URL` GitHub Actions secret; **no terminal setup required**.

## Live validation

Test locally without connecting to a database:

```bash
python -m pytest tests/test_portfolio_health.py -q
```

Run cloud checks via GitHub Actions in the private repo:
`Chrome AI private portfolio health dashboard` → latest run → `Summary`, or download the private `chrome-ai-health-*` HTML artifact.

The first run should show 31 original predictions, 0 exact seven-day accepted 2027 forecasts, and 0 approved 2027 scoring results. All of these are expected before July/August 2027.
