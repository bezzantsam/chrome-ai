# Chinook holdout check and sealed seven-day vintage

This note records two checks. Neither promotes a model or changes the frozen 2026-11-11 issuance.

## Retrospective Ridge skill

Recomputed from the archived WDFW daily files, not from the prose summary:

- Chinook Ridge, August day plus NOAA predicted tide high, low, and range
- Baseline: prior-year mean within ±5 August days
- Split: expanding calendar year, holdouts 2016–2026
- 275 days
- Model MAE 0.10138168633020607
- Seasonal MAE 0.11163023523215948
- Skill 9.180800238071086%
- Year-cluster bootstrap, 10,000 draws, seed 20261110: 3.8268082988699206% to 16.554311118064803%
- The interval is above zero. It is not a prospective confidence interval. The candidate was chosen after these years were examined.
- `train_rows` for each holdout equals the previous holdout's `train_rows` plus `test_rows`. The prediction file does not name the training years.
- No scored date is in 2027. Each holdout year matches the fishing-date year. The source is WDFW only.

The frozen shadow file `chinook-wdfw-ridge-2014-2026-shadow-v1` matches SHA-256 `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`. An in-memory refit on the same 328 audited rows reproduces its coefficients, scaler, imputer, and 31-day seasonal reference with maximum absolute difference 0. That file is one fit on 2014–2026. The 9.18% skill is from eleven separate expanding-window fits. Those are different objects. The shadow file remains the research candidate. It is not approved for paid forecasts.

Command:

```bash
python -m chrome_ai.ridge_holdout_audit \
  --predictions outputs/first_historical_comparison/year_holdout_predictions.csv \
  --seasonal-daily outputs/seasonal_baseline_comparison/seasonal_baseline_daily_predictions.csv \
  --metrics outputs/first_historical_comparison/year_holdout_metrics.csv \
  --shadow-model artifacts/shadow_models/chinook_ridge_2027_v1.json \
  --model-views-dir artifacts/model_views \
  --quality-dir artifacts/quality_audit \
  --historical-dir artifacts/historical \
  --summary-json research_results/ridge_holdout_audit.json
```

## Seven-day vintage seal

`chrome_ai.cloud_automation.run` used to write the issuance manifest, then add the seven-day target and write the file again. The horizon is now chosen before the manifest is created, and the file is not rewritten. Prediction rows are unchanged, so the 2026-11-11 ledger still replays. That early batch has no primary-horizon label. A scheduled run inside 25 July–24 August 2027 labels 1 August–31 August respectively. Rows other than the exact seven-day date stay in the ledger and are not the scoring vintage. A missing seven-day row stays missing.
