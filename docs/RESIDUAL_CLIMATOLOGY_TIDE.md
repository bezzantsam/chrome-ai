# Chinook residual climatology plus predicted tides

**Status: not supported. Do not merge. Do not deploy.**

Retrospective, post-selection-aware, and unapproved. No production model was saved, no shadow forecast was written, and the frozen August 2027 sunrise HIGH/LOW/NEITHER hypothesis was not changed. CPUE here is WDFW retained Chinook per sampled angler, not a catch probability and not an ODFW encounter rate.

## Question

After removing the predeclared ±5-day prior-year seasonal climatology, do NOAA predicted Astoria tide high, low, and range still reduce held-out-year MAE?

The arms below were fixed before the scores in this file were read. Nothing was retuned after the result.

## Data and leakage controls

- Target: quality-audited WDFW August retained Chinook CPUE. Missing, closed, and zero-effort days stay excluded. The 2025-08-27 source anomaly stays excluded. Illegal-retention counts are not the target.
- ODFW encounter CPUE is not concatenated with this WDFW target.
- Expanding calendar-year holdouts, minimum two prior train years, train years strictly earlier than the test year. No random day splits. No 2027 labels.
- Seasonal climatology is `previous_year_seasonal_mean` from `chrome_ai.seasonal_climatology`: ±5 August days, at least 5 prior local samples, otherwise the prior-year mean. The window was not retuned.
- Residual training targets are CPUE minus that same climatology computed from years strictly inside the training fold and strictly before the training row's year. The earliest training year has no residual rows. The holdout year never enters climatology or the residual fit.
- Residual features are only `tide_high_ft`, `tide_low_ft`, and `tide_range_ft`. `august_day` is not in the residual model.
- Days with missing CPUE or missing tides are excluded. They are not filled with zero. The Ridge median imputer is fit on the training fold only and, on this audited extract, sees complete tide rows.
- Final predictions are clipped at zero, the same nonnegative constraint as the archived Ridge comparison. The clip was not tuned.
- Staged historical tide predictions are not proof of the original NOAA issuance vintage.

## Pre-registered arms

All four arms are scored on the same eligible days.

| Arm | Prediction |
| --- | --- |
| 1. Seasonal climatology | Prior-year ±5-day climatology |
| 2. Residual Ridge | Climatology plus `Ridge(alpha=10)` with train-fold median impute and `StandardScaler`, fit to the residual on the three tide columns |
| 3. Residual gradient boosting | Same residual target and tide columns, using `benchmark.make_models()["gradient_boosting"]` with no search |
| 4. Negative control | Climatology plus an intercept-only residual of exactly zero |

The negative control has to match arm 1 within numerical noise. A free mean residual would be a level shift, not a tide effect, and on these folds the training residual mean is not zero (about +0.078 in the 2016 fold and about −0.02 to −0.06 later). That mean is a diagnostic only. It is not a fifth arm. Ridge and gradient boosting still keep the benchmark intercepts.

The original single-stage Ridge on August day plus the three tides is the reproduction control, not a new arm.

## Decision rule

Support residual Ridge only if all three hold:

1. The year-cluster bootstrap 95% interval of pooled-MAE skill versus seasonal excludes 0 on the skill-positive side.
2. At least 8 of 11 holdout years have lower MAE than seasonal.
3. Pooled MAE is strictly better than the reproduced original Ridge MAE 0.10138168633020607.

Otherwise the result is null or negative. Keep the existing Ridge. The bootstrap resamples whole holdout years with replacement (4000 replicates, seed 42), weighted by the number of scored days in each year. It is not a prospective confidence interval.

## Reproduction

Recomputed on the audited WDFW August Chinook days before any residual claim. Relative error versus the archived constants is 0, inside the 1e-6 tolerance. The archived `seasonal_comparison_summary.csv` Chinook `season_tides` / `ridge` row matches those constants on 275 days and 11 years.

| Control | Pooled MAE | Pooled RMSE | Days | Years |
| --- | ---: | ---: | ---: | --- |
| Seasonal climatology | 0.11163023523215948 | 0.14152992169735631 | 275 | 2016–2026 |
| Original Ridge, season + tides | 0.10138168633020607 | 0.13413882362888255 | 275 | 2016–2026 |

## Results

| Arm | Pooled MAE | Pooled RMSE | Skill vs seasonal | Skill vs original Ridge | Years better than seasonal |
| --- | ---: | ---: | ---: | ---: | ---: |
| Seasonal climatology | 0.11163023523215948 | 0.14152992169735631 | 0% | −10.108875944885432% | 0/11 |
| Residual Ridge | 0.11422436551534497 | 0.15233095680159037 | −2.323859909271375% | −12.66765196951798% | 6/11 |
| Residual gradient boosting | 0.11675932654862446 | 0.15546670470451304 | −4.594715137702532% | −15.168065135879205% | 7/11 |
| Intercept-only residual | 0.11163023523215948 | 0.14152992169735631 | 0% | −10.108875944885432% | 0/11 |

Residual Ridge year-bootstrap 95% interval of skill versus seasonal: **−17.086762332832294% to 12.479936499814025%** (median −1.4828024968268183%). The interval includes 0.

Worst residual-Ridge year by absolute MAE gain (seasonal MAE minus model MAE): **2016**. Seasonal MAE 0.16104631660461075, residual Ridge MAE 0.2299178975943857, gain −0.06887158098977494.

Residual Ridge was better than seasonal in 2018, 2019, 2020, 2021, 2023, and 2024, and worse in 2016, 2017, 2022, 2025, and 2026. Six of eleven is short of the pre-registered eight. Pooled MAE is also worse than both seasonal climatology and the original Ridge.

Gradient boosting is reported because it was a pre-registered arm. It is worse than seasonal and worse than original Ridge. It was not eligible for promotion under the Ridge decision rule.

## Decision

**Not supported.** All three checks failed. Keep the existing season-plus-tides Ridge. Do not promote either residual model.

| Check | Result |
| --- | --- |
| Bootstrap 95% interval excludes 0 on the skill-positive side | Fail (interval spans 0) |
| At least 8 of 11 years better than seasonal | Fail (6/11) |
| Pooled MAE strictly better than original Ridge 0.10138168633020607 | Fail (0.11422436551534497) |

## Limitations

- These seasons were already explored. The year bootstrap is a sensitivity check, not a prospective interval, and neighboring years can share salmon cohorts.
- Days inside a year are serially correlated. 275 days are not 275 independent trials.
- Historical tide values joined into the staged model view do not establish the vintage at which those predictions were originally issued.
- The Ridge intercept can absorb a nonzero mean residual. The negative control does not remove that intercept from the Ridge arm.
- This run does not authorize training, shadow forecasts, artifact changes, or a change to the frozen 2027 sunrise hypothesis.

## Reproduce

From this worktree, with the parent artifacts read only:

```bash
python -m chrome_ai.residual_climatology_tide \
  --model-views-dir /path/to/chrome-ai/artifacts/model_views \
  --quality-dir /path/to/chrome-ai/artifacts/quality_audit \
  --historical-dir /path/to/chrome-ai/artifacts/historical \
  --archived-summary /path/to/chrome-ai/outputs/seasonal_baseline_comparison/seasonal_comparison_summary.csv \
  --output-dir outputs/residual_climatology_tide \
  --summary-path research_results/residual_climatology_tide_summary.json
```

The script refuses to write into the parent checkout. `outputs/` is gitignored. The committed score file is `research_results/residual_climatology_tide_summary.json`.

Tests use synthetic fixtures only:

```bash
python -m pytest tests/test_residual_climatology_tide.py -q
```
