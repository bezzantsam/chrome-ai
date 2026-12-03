# Chrome AI — instructions for AI coding assistants

## Mission
Create an auditable, end-to-end fisheries data pipeline and defensible machine-learning portfolio project predicting daily Chinook and Coho fishing quality at Buoy 10 on the Columbia River.

## Current architecture
- `chrome_ai/targets.py`: source-specific CPUE definitions and validation.
- `chrome_ai/benchmark.py`: shallow models with expanding-year evaluation.
- `chrome_ai/refresh_sources.py`: time-stamped, hashed source snapshots for review only.
- `chrome_ai/public_release.py`: offline, deterministic, review-only *candidate* builder for the public Chinook history contract (`docs/PUBLIC_RELEASE_BUILDER.md`). It never publishes; promotion is a separate principal decision.
- `.github/workflows/`: Python test CI and scheduled source snapshots.
- Root-level processing/model scripts: exploratory and often dependent on local, untracked data.
- Raw data, processed data and generated artifacts are intentionally excluded from git.

## Non-negotiable scientific rules
1. ODFW encounter CPUE (kept + released)/angler trips and WDFW retained CPUE (kept/sampled anglers) are **different targets**. Never pool them.
2. Missing observations, closed species retention, parser errors and zero sampling effort are not zero catch.
3. Aggregate WDFW sample strata **as counts and effort** before computing CPUE, never average stratum CPUE.
4. The August 2027 prospective sunrise tidal-state experiment is frozen. Do not change its definition or use 2027+ catch data in fitting, tuning, model selection or exploratory testing.
5. Forecast-ahead features must be known at issuance: calendar and predicted astronomical tides qualify; later-published creel and future or full-day environmental observations do not.
6. Every source and processed dataset needs provenance: source URL, retrieval timestamp, raw checksum, parser/schema version, record coverage, missingness and explicit warnings.
7. Source changes or audit failures must **fail closed**: no automatic promotion of unreviewed data, retraining, or publication of fishing forecasts.
8. Evaluate using forward-year holdouts against simple baselines; explicitly label exploratory/historically examined data.
9. CPUE is a standardized catch index, not a literal per-angler probability.

## Next development steps
- Parse and stage recent WDFW Buoy 10 creel tables, and NOAA Astoria predicted tides from archived snapshots, with unit tests against source-style fixtures.
- Review ODFW PDF source variations using real samples, then add validated PDF parsing (not OCR).
- Add reliable data lineage, report-publication time handling, and temporal joins for NOAA/NDBC, USGS, and Bonneville features.
- Implement configurable reproducible ETL, quality reports, leakage gates, time-based model evaluation and versioned model cards.
- Only automate retraining and forecast delivery after approval of the data-quality and time-availability gates.

## Working style
Prefer small pull requests, clear CLI commands, deterministic tests, and careful documentation. Run `python -m pip install -r requirements-research.txt` then `python -m pytest tests -q`. Keep secrets and data files out of git. When in doubt, preserve raw inputs and stop rather than silently guess or impute outcomes.
## Data coverage is not finished
**Keep pursuing missing Chinook and Coho histories.** See `docs/SALMON_DATA_BACKFILL_TRACKER.md` for the prioritized research/data collection backlog. Current 2014–2026 WDFW table rows, 2025 Bonneville/Willamette passage, and a week of predicted tides do **not** constitute complete salmon/environment coverage. In particular, recover ODFW daily encounters 2023–2026, check older daily records and annual 1982+ joint reports, finish multi-year dam passage, and capture historic fishing regulations and pre-season forecasts. Keep missing-date/source and provenance matrices and do not silently conflate retained versus encounter targets.

## Candidate feature policy

New historical sources should be collected and catalogued widely, but model capacity must stay small. Consult `docs/PRE2014_SOURCE_INVENTORY.md` for pre-2014 agency and environment archives; consult `chrome_ai/feature_policy.py` for candidate feature groups, required data-quality and publication-time approvals, a compact ten-column experimental budget, and forward-year comparison screens. Passing any retrospective screen does not authorize auto-training, production forecasts, or alteration of the frozen 2027 experiment. Avoid same-day/future dam counts, post-date ocean observations, repeated correlated sensors, naive use of annual full-season outcomes, arbitrary year IDs, and large search grids.
