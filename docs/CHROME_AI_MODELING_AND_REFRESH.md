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
