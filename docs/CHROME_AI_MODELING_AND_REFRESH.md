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
