# Scientific QA findings

Independent check of the Chinook season-tides Ridge control and of the
expanding-year scorer. This note does not promote a model and does not treat
9.18% as prospective skill.

## What was recomputed

Read-only inputs (parent checkout, not modified):

- `outputs/seasonal_baseline_comparison/seasonal_comparison_summary.csv`
- `outputs/seasonal_baseline_comparison/seasonal_baseline_daily_predictions.csv`
- `outputs/seasonal_baseline_comparison/yearly_seasonal_comparison.csv`
- `outputs/seasonal_baseline_comparison/seasonal_comparison_manifest.json`
- `outputs/first_historical_comparison/year_holdout_predictions.csv`
- `outputs/first_historical_comparison/year_holdout_metrics.csv`

Summary, daily, and yearly seasonal files match the SHA-256 values in
`seasonal_comparison_manifest.json`. The manifest still says
`approved_for_modeling: false`, `2027_data_used: false`, and
`status: retrospective_unapproved`.

Chinook, `season_tides`, Ridge, baseline name
`seasonal_climatology_pm5_august_day`:

| Check | Value |
| --- | ---: |
| Published seasonal MAE | 0.11163023523215948 |
| Published model MAE | 0.10138168633020607 |
| Published skill | 9.180800238071086 |
| Skill from `100 * (1 - model_mae / seasonal_mae)` | 9.180800238071086 |
| Absolute skill difference | 0 |
| Seasonal MAE recomputed on 275 joined days | 0.11163023523215948 |
| Model MAE recomputed on those days | 0.10138168633020607 |
| Holdout years / days | 11 / 275 |
| Years with lower model MAE | 9 |
| `posthoc_selected_model` | true |
| `approved_for_modeling` | false |
| `prospective_skill` | false |

The joined days are 2016–2026 only. Every scored row is `source=wdfw`,
`target=chinook_cpue`, and the calendar year of `date` equals `holdout_year`.
No ODFW source is in the prediction file. Chinook and Coho do not share a
target column (`chinook_cpue` vs `coho_cpue`). No 2027 date or holdout year
appears in the prediction file or the seasonal daily file.

The prediction file has no train-year column (`train_years`, `max_train_year`,
or equivalent). Train-year identity was **not** verified from that file.
`year_holdout_metrics.csv` does show, for this one model and feature set, that
each holdout's `train_rows` equals the previous holdout's `train_rows +
test_rows` (2016 starts at 53 train rows / 29 test rows). That is consistent
with an expanding window and with 53 pre-holdout rows never appearing as
scored days. It does not name those rows' calendar years.

`decision_supported` returns false when the year-resample lower bound is
`<= 0`. The local year-block file
`outputs/year_block_robustness/year_block_robustness_summary.csv` (read, not
re-fit) reports Chinook skill resample percentiles about 3.83 to 16.55, with
`year_resampling_spans_zero=false`, and also
`not_prospective_confidence_interval=true` and
`selection_after_observing_historical_scores=true`. A numeric screen can
therefore pass for that historical interval. `prospective_skill_claim_allowed`
is hard-coded false. Passing the screen is not evidence that 9.18% will
recur in 2027. Coho's depth-2 calendar tree interval in the same file spans
zero (about -3.37 to 3.42); that candidate is not supported.

Record written by:

```bash
python -m chrome_ai.scientific_invariants \
  --summary-csv outputs/seasonal_baseline_comparison/seasonal_comparison_summary.csv \
  --seasonal-daily-csv outputs/seasonal_baseline_comparison/seasonal_baseline_daily_predictions.csv \
  --yearly-csv outputs/seasonal_baseline_comparison/yearly_seasonal_comparison.csv \
  --manifest-json outputs/seasonal_baseline_comparison/seasonal_comparison_manifest.json \
  --predictions-csv outputs/first_historical_comparison/year_holdout_predictions.csv \
  --metrics-csv outputs/first_historical_comparison/year_holdout_metrics.csv \
  --output research_results/control_reproduction_check.json
```

The command was run against the parent `outputs/` paths above. The JSON
contains metrics and booleans only.

## Add-ons that are not supported improvements

These ablations were **not** re-run. Figures below were read from existing
local manifests. None is an approval over matched Chinook Ridge.

| Candidate | Comparison | Result |
| --- | --- | --- |
| Sunrise ±60 min high/low | same 275 days, original Ridge MAE 0.101382 | candidate MAE 0.102058 (−0.67% vs Ridge; 6/11 years better) |
| Sunrise ±60 × tide range | same days | candidate MAE 0.101948 (−0.56% vs Ridge; 6/11 years) |
| Columbia flow lag 3 days | 244 matched days, years through 2025, Ridge MAE 0.097716 | candidate MAE 0.101050 (−3.41% vs Ridge). Median year gain was positive; pooled MAE was worse |
| Wave height lag 3 days | 243 matched days, years through 2025, Ridge MAE 0.097963 | candidate MAE 0.100299 (−2.39% vs Ridge; 3 years improved) |
| Bonneville Chinook passage, D-9..D-3 | 275 days, Ridge MAE 0.101382 | candidate MAE 0.103705 (−2.29% vs Ridge; 3/11 years) |

Sunrise, flow, wave, and passage add-ons are not supported improvements on
the matched retrospective Ridge comparison.

## Leakage risks that remain

- **Post-selection on 2014–2026.** The summary row is
  `posthoc_selected_model=true`. The same years were used to choose Ridge,
  tides, and the seasonal window. Forward folds stop random day leakage; they
  do not undo researcher degrees of freedom.
- **Serial correlation.** 275 scored days are not 275 independent seasons.
  Adjacent August days share run timing, effort, and regulations. The
  year-block resample is the relevant uncertainty display, and that file
  already labels itself as not a prospective confidence interval.
- **Tide issuance vintage.** `FEATURE_SETS["season_tides"]` accepts
  `tide_high_ft`, `tide_low_ft`, and `tide_range_ft` with no issue timestamp.
  Astronomical predictions can be known ahead, but a later NOAA revision used
  as if it were the pre-season vintage would not be caught by `run_benchmark`.
- **Median imputer.** Inside `run_benchmark` the imputer and scaler are fit
  on the training fold only (new pipeline from `make_models()` per fold).
  The frozen shadow spec in `shadow_model.create_spec` is a separate
  full-sample 2014–2026 fit after that selection. Importing the module does
  not fit; calling `register_model` on a new path would.
- **Direct `run_benchmark` on unaudited rows.** Zero effort becomes a
  non-finite CPUE and is dropped. A closure flag is not read. A closed day
  supplied with positive effort and zero catch would be scored as 0.
  `provisional_eval.select_audited_august` drops missing or closed days
  before the audited historical comparison. That upstream gate is not inside
  `benchmark.py`.
- **Legacy shuffled CV.** `model_chinook_5fold_cv.py` and
  `model_chinook_recent_bite_cv.py` use `KFold(shuffle=True)`. They are not
  the official scorer. `reject_random_split_claim` accepts only
  `expanding_calendar_year`.
- **Prediction schema.** Official prediction rows still omit the train-year
  list, so a future leaked fit could not be detected from the CSV alone.

## Defects

No scoring defect was found that lets `expanding_year_folds` or
`run_benchmark` train on the test year, score 2027, pool WDFW retained CPUE
with ODFW encounter CPUE, or treat a random split as the official benchmark.

`run_benchmark` drops rows with `year > through_year`. The default
`through_year` is 2026, so 2027 rows are excluded and not fit. Passing
`through_year=2027` raises `ValueError` before any model fit.

Proposed patches, **not applied** (owned by the integrator, not this branch):

1. `chrome_ai/benchmark.py`, metrics and prediction rows. Add
   `max_train_year = int(data.loc[train_idx, "year"].max())` and fail the
   fold unless `max_train_year < holdout`. The published prediction file
   cannot currently prove the train years.
2. `chrome_ai/benchmark.py`, optional `closed` column. If that column is
   present, drop closed rows before scoring, in addition to the existing
   non-finite-target drop. Do not zero-fill them.
3. Align the non-negative clip. `provisional_eval.historical_comparison`
   uses `np.maximum(0.0, model.predict(...))`. `run_benchmark` does not.
   Published Chinook Ridge `season_tides` predictions are all positive
   (minimum about 0.056), so this did not move the 9.18% figure. Pick one
   rule and use it in both scorers.

## Tests and commands

New tests: 19 (`tests/test_scientific_invariants.py`,
`tests/test_adversarial_leakage.py`).

They lock expanding folds on duplicate and unsorted years, the 2027 drop and
the `through_year=2027` rejection, train-fold-only imputer and scaler
statistics versus a fit that includes the test fold, rejection of same-day
and future-year features even when Ridge MAE improves, rejection of
zero-filled missing CPUE, pooled targets, and random splits, and a shadow
import that does not fit or import `cloud_automation`. The parent-CSV
recompute is skipped when that path is absent.

```bash
/Users/sambezzant/chrome-ai/.venv/bin/python -m pytest \
  tests/test_scientific_invariants.py tests/test_adversarial_leakage.py -q
/Users/sambezzant/chrome-ai/.venv/bin/python -m pytest tests -q
```

No pip install, network, or Postgres was used. Shadow `issue` and
`register_model` were not called.

## CI and monitoring gaps

`.github/workflows/chrome-ai-tests.yml` runs on pull requests and on pushes
to `main` and `feature/staged-source-ingestion`. The job installs
`requirements-cloud.txt` and runs `python -m pytest tests -q` on Python 3.11
and 3.12. It does not start Postgres. Cloud tests in the unit suite are
offline.

Postgres issuance is a different workflow,
`.github/workflows/chrome-ai-shadow-cloud.yml` (`workflow_dispatch` and a
cron, secret `CHROME_AI_FORECAST_DATABASE_URL`). It is not the PR unit gate.
`.github/workflows/chrome-ai-refresh.yml` snapshots public sources on a
schedule. It does not score models.

Unit CI has no model-monitoring test and no data-snapshot test against the
gitignored `outputs/` or `artifacts/` trees. The new parent-CSV check skips
cleanly on GitHub, so CI will not recompute 9.18% from the original files.
The committed JSON only checks that the stored record is internally
consistent and that `prospective_skill` is false.

## Limitations

- The 9.18% figure is retrospective skill of a post-selected Ridge against a
  ±5 August-day prior-year mean, on 275 audited WDFW retained-Chinook days.
  It is not a 2027 forecast, not a probability of catching a fish, and not
  an approval to fish or to deploy.
- Train-year labels for the 53 pre-2016 rows were not in the prediction file.
- Sunrise, flow, wave, and passage numbers were read from prior local
  outputs, not regenerated here.
- No new model was fit on the historical creel, and no frozen forecast was
  rewritten.
