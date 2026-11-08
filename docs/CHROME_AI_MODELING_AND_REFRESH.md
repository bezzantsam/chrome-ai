# Chrome AI — leak-safe model evaluation and refresh

These additions do not replace the historical model scripts or modify the frozen August 2027 prospective tide hypothesis.

## Run the synthetic unit tests

~~~bash
python -m pip install -r requirements-research.txt
python -m pytest tests -q
~~~

## Model comparison — local CSVs required

For ODFW encounter CPUE (kept + released per angler trip):

~~~bash
python -m chrome_ai.benchmark \
  --input chrome/data/processed/buoy10_model_table.csv \
  --source odfw --species chinook --feature-set season \
  --output-dir outputs/chinook_season
~~~

To compare seasonal calendar features plus NOAA *predicted* tides, substitute --feature-set season_tides and a different output directory. Check that tide columns actually originate from forecast-ahead astronomical predictions before describing those models as deployable.

For historic WDFW retained-only Chinook CPUE (different outcome):

~~~bash
python -m chrome_ai.benchmark \
  --input data/processed/wdfw_buoy10_daily_2014_2026.csv \
  --source wdfw --species chinook --feature-set season \
  --output-dir outputs/wdfw_retained_chinook
~~~

The WDFW and ODFW targets are **never combined**. WDFW input must already be aggregated across sampling strata: daily retained catches divided by daily sampled anglers. ODFW encounters include released fish.

The benchmark compares a training mean, Ridge, depth-2/3 decision trees, a constrained random forest, and constrained histogram gradient boosting. Hyperparameters are fixed in advance. Each test year is later than every training year; per-year MAE/RMSE/R² and predictions are saved. The engine rejects 2027 or later outcomes.

Only calendar and pre-published NOAA tide-prediction features are whitelisted. Full-day environmental observations or future Bonneville passage are NOT permitted in these forecast-ahead benchmarks. The 2026 season has already been explored, so current historical holdout scores are NOT independent prospective validation.

All generated metrics, predictions and source snapshots are excluded from the Git repository by .gitignore.

## Scheduled source snapshots — not automated retraining

The Chrome AI source refresh snapshots GitHub Actions workflow runs each day in August–September and weekly otherwise (UTC), or on request via Actions > Run workflow.

It archives:
- ODFW Columbia sport fishery update index
- WDFW Buoy 10 creel report index
- NOAA Astoria predicted high/low tides for the next week
- NOAA NDBC Columbia River Bar station 46029 recent observations

Every run saves the source URLs, download hashes, UTC collection time, and explicit failures in an Actions artifact retained for 30 days. Failed feeds fail the workflow while preserving any successful snapshots.

**Important:** This is stage-one monitoring. It does not yet parse newly published creel reports, automatically rebuild the local CSVs, refresh historical Bonneville/USGS series, train models, overwrite experiments, or issue live fishing forecasts. Build those features only after schema and publication-time validation.

## Before reporting a real result

1. Verify original ODFW and WDFW catch and effort definitions, coverage, missingness and timestamp.
2. Preserve the raw source snapshot with checksum, even after processing.
3. Never infer missing released fish are zero.
4. Aggregate WDFW sampling strata before computing rates; review anomalous observations.
5. Run forward-year validation and compare performance with a simple seasonal baseline.
6. Keep real prospective testing on 2027 separate from historical model exploration.


## Historical data depth (November 2026)

There are *different time resolutions* and *different response variables* in the archival record:

| Archive | Coverage | Observation unit | Target definition | Intended use |
| --- | --- | --- | --- | --- |
| WDFW Buoy 10 creel tables | 2014–2026 | Sample day, sometimes with separate boat/charter strata | Retained Chinook/Coho divided by sampled anglers | Day-level historical feature modeling and forward-year validation |
| ODFW Buoy 10 sample summaries | 2023–2026 | Sample day | Kept plus released per angler trip | Separate encounter-CPUE models |
| ODFW Lower Columbia fishery summaries | 2008–2022 | Mixed; report-specific aggregation | Audit before comparison | Supplementary historical context, not assumed day-level targets |
| Oregon/Washington fall joint staff reports | 1982–2024 in the 2025 report | Year / fishery season | Estimated retained catches and angler trips | Long-term run/effort context; NOT daily outcomes |

Official history: https://wdfw.wa.gov/sites/default/files/2025-07/2025-or-wa-fall-joint-staff-report.pdf (Table 25). The reported fishery boundary, management rules, and eligible retained species changed over the decades. Those categories are metadata to audit, not interchangeable observations.

### Historical WDFW staging command

After downloading the WDFW page with `chrome_ai.refresh_sources`, stage all archived sample years:

~~~bash
python -m chrome_ai.history \
  --snapshot-dir artifacts/source_refresh \
  --output-dir artifacts/historical \
  --start-year 2014 --end-year 2026
~~~

Review `artifacts/historical/historical_audit.json` and the daily/source-row CSVs. This command does not approve data, train models, or publish fishing advice. The historical pipeline audits every year and reports source-format changes, missing seasons, rejected rows, implausible catch rates, date coverage, and species-specific missingness. Parsing partial years is useful for debugging but **not evidence of a complete 13-year training set**.

### Training strategy

1. Train and compare **WDFW daily retained-CPUE** models across all sufficiently validated available years using forward-year holdouts. Distinguish differing retention regimes, fishing closures, changing sampling strata and charter/private composition.
2. Train **ODFW daily encounter-CPUE** models separately. Do not silently pool the WDFW and ODFW outcome columns.
3. Use the historical 1982+ annual report as **long-term background** or previous-season features only. The *final* catch/effort totals for season Y must not be used as forecast-ahead predictors for dates inside season Y (lookahead leakage).
4. Assemble year/date-matched predicted astronomical tides, documented pre-issuance river and ocean conditions, and documented previously published fishing indicators. Preserve the original timestamp and feature-availability time.
5. Compare season-only baselines with shallow regularized and tree-based approaches before any complex models. More years improve potential generalization, but changed regulations and nonstationarity mean *more rows are not automatically better predictions*.
6. Keep the frozen August 2027 sunrise tidal-state hypothesis and its prospective evaluation separate from all model-selection decisions.

## Dam passage and environmental-source expansion

### Adult Chinook and Coho passage

The FPC query supports Bonneville Dam on the Columbia (`BON`) and Willamette Falls at Oregon City (`WFA` in FPC metadata). DART uses `WFF` for the Willamette Falls reporting location; **do not assume station IDs agree across providers**. These passage counts represent upstream fish movement *after passage through the estuary*, so same-day and future dam passage are never eligible to predict Buoy 10 fishing.

The older experimental script `bonneville_runs.py` was research-only. The new, modular collector first archives one dam/species/year at a time and requires a live source-interface check before bulk collection:

~~~bash
python -m chrome_ai.passage --site bonneville --species chinook --year 2025
python -m chrome_ai.passage --site willamette_falls --species coho --year 2025
~~~

Each request records the original dynamic FPC response, downloaded CSV, hash, adult-only daily counts, and status. FPC web forms and CSV link formats can change. If they change, the collector **fails closed** and leaves the data unapproved. The 2025 test download is a *smoke test*, not a claim of full historical coverage.

Official sources: https://www.fpc.org/webapps/adultsalmon/Q_adultcounts_dataquery.php and https://www.cbr.washington.edu/dart/query/adult_daily. FPC warns that some recent zero counts mean reporting is delayed. Neither missing counts nor provisional/late counts can silently become fishery evidence.

### Environmental archives

The existing exploratory code includes NOAA historical weather files and USGS river monitoring. The new stand-alone archiver requests modern USGS daily values and NOAA NDBC historical standard meteorological archives for the Columbia River Bar (`46029`) and Clatsop Spit (`46243`):

~~~bash
python -m chrome_ai.environment_archive --year 2025 --output-dir artifacts/environment
~~~

Raw archived sources, USGS daily means, units, approval status, quality flags, SHA-256 and an audit JSON are written under ignored `artifacts/environment/`. Not all stations/years have each parameter. A feed failure or changed schema is explicit and never produces fake zeros. The USGS query uses station `USGS-14246900`, the original project's monitoring location; confirm actual historical parameter coverage and location suitability before downstream use.

Source references: https://api.waterdata.usgs.gov/docs/ogcapi/ and https://www.ndbc.noaa.gov/historical_data.shtml.

### Temporal feature rules

The research-only lag builder `chrome_ai.passage_features.research_lag_features` aligns *calendar-day* lags and rolling windows rather than dataframe-row shifts. For lag 3, the current fishing day never sees observations from dates t, t-1, or t-2. Missing calendar dates remain missing.

Those lags are **NOT** by themselves proof that the archived counts had actually been published before the forecast. `published_asof_features` requires actual UTC availability timestamps, matching the forecast issuance timestamp, before an observation can become a candidate deployable feature. Validate source reporting schedules and historical revisions before any claim of leakage-safe live accuracy.

### Required next scientific milestones

1. Audit WDFW years 2015 and 2025 flagged during the historical backfill. Inspect errors and raw/rejected tables, and correct source-specific anomalies without changing observations silently.
2. Confirm FPC query interface and actual CSV columns using a single-year smoke test. Only then build year-by-year Bonneville and Willamette Falls archives; cross-check with UW DART for coverage and definitions.
3. Audit annual USGS/NDBC files and NDBC sensor gaps; compare historical availability against the existing local data.
4. Build a daily feature availability matrix by year, station and variable. Use NOAA *predicted* tides separately from observed environmental readings.
5. Run expanding-year historical benchmarks with/without source groups and pre-declared feature recipes. Keep 2027 prospective data untouched.
6. Publish data dictionaries, model cards, reproducible environment lock files, visualizations and defensible limitations. A larger dataset is not by itself evidence of improved generalization.


### Resumable multi-year Bonneville / Willamette Falls backfill

Start with a **small live check** before attempting the full 2014–2026 range:

~~~bash
python -m chrome_ai.passage_backfill --start-year 2025 --end-year 2025
~~~

This attempts adult Chinook and Coho at Bonneville and Willamette Falls. It saves one raw FPC response, raw CSV, parsed daily series, source QA file, and manifest per site/species/year in ignored \`artifacts/passage/\`. The top-level \`passage_backfill_inventory.csv\` and JSON identify completeness, source-negative counts, August coverage, errors and whether a previously verified local archive was reused. Individual source failures do not erase successful collections.

After source interfaces and the four 2025 output files are confirmed, historical collection is:

~~~bash
python -m chrome_ai.passage_backfill --start-year 2014 --end-year 2026
~~~

The loop requests one year/site/species at a time and defaults to a one-second pause between new requests. It **resumes** by verifying existing CSV/checksum pairs and staged output files; use \`--force\` to explicitly re-download. Avoid excessive repeated requests or violating source access policies.

The initial 2025 Bonneville Chinook CSV contained 365 daily dates, including five negative source values in November–December. The source checksum was stable across two downloads. Negative values remain in \`adult_count_source_value\` and a QA CSV but are missing in the numeric \`adult_count\` feature column pending clarification. We **do not** assume they mean zero, or treat their presence as a verified reason to discard valid August observations. All archived data remain **unapproved for modeling** until the per-year source reconciliation is completed.

This module prepares the data acquisition and lineage layer, but does *not* by itself prove predictive value, release-time availability, or suitability for causal inference.
