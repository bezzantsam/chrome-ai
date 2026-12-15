# Chrome AI — first real-data retrospective WDFW evaluation

**Milestone: first historical ML evaluation, not production deployment or confirmed skill.**

This runner deliberately lives **outside** the production-authorized
\`chrome_ai.benchmark\` interface, whose \`approved_for_modeling=True\`
requirement is untouched. It creates temporary in-memory estimator fits from
still-unapproved historical **WDFW** observations, solely to find whether
calendar + prepublished predicted tides beat a simple historical mean on later
fishing years. It does not train/persist any deployable artifact, publish a
fishing forecast, or use 2027 outcomes.

## After your local Oregon/Washington+NOAA pipeline succeeded

~~~bash
python -m chrome_ai.provisional_eval
~~~

The program verifies that three **local** sets of SHA-256 manifests and source
files agree: \`artifacts/model_views\` (including the historical WDFW source
and model-view SHA), \`artifacts/historical\` (stage and historical warnings),
and \`artifacts/quality_audit\` (one audit reason per August date, 2014–2026).
If any file has changed since the others were built, evaluation **stops** and
the source pipelines must be rebuilt; never hand-edit a CSV or mark it approved
to force a benchmark.

## Evaluation protocol

- **Species**: two independent benchmarks, Chinook and Coho.
- **Source**: Washington WDFW sampled **retained** CPUE per angler. Do not pool
  with Oregon's estimated or sampled **encounter** CPUE. ODFW estimated years
  currently cover 2023, 2025 and 2026, with only one usable forward-year
  fold; ODFW sampled is only 2024. Both require separate later treatment.
- **Season**: August only. Prior 2014–2026 sample years may be used in the
  historical benchmark. All later years including **2027** are excluded.
- **Species-specific quality gate**: include only a sample date marked
  \`observed_retained_cpue\` in the independent August audit, with complete
  sampled effort and consistent kept counts. No missing source dates, no
  closed-species zero-catch substitution, and no illegal-retention research
  proxy in the legal-retained target. Flag and drop apparent Chinook
  CPUE >2 or Coho CPUE >3 fish per sampled angler as provisional source
  anomalies, recording the affected **dates** in the research manifest.
- **Feature comparisons**: day of August only, versus day of August plus NOAA
  *predicted* Astoria high, low and range. Never use catch or release
  information from the prediction date as a feature. **No RONI/ONI, PDO,
  FPC passage, marine or river observations** enter this first fit.
- **Models**: training-mean baseline, fixed ridge, 2-depth and 3-depth
  decision trees, fixed low-capacity random forest, constrained
  histogram gradient boosting. All model hyperparameters fixed, no
  test-fold grid search.
- **Holdout**: expand by entire calendar fishing **year**, starting with
  two full years for training; train on earlier years only and score the
  next year. Stop when a held-out year has less than three valid sampled days.
  Do not claim each fishing-day error is independent of adjacent days.
- **Comparisons**: both feature sets score **exactly the same source/species/
  dates**, and each algorithm is compared against its same-day, same-fold
  training mean. Nonnegative prediction floor is predeclared for all models.
  Export year-specific MAE/RMSE, predictions, and pooled held-out MAE/RMSE
  with number of better holdout years.
- **Interpretation**: these years have been investigated repeatedly during
  model research, so this is **not** pristine prospective validation.
  Good historical skill is a candidate for later validation, not evidence
  that actual 2027 fish catches are predictable.

## Research-only generated outputs

All saved under \`outputs/first_historical_comparison/\`:

- \`year_holdout_metrics.csv\`
- \`year_holdout_predictions.csv\`
- \`overall_model_comparison.csv\`
- \`research_manifest.json\`

The manifest records input and output hashes, complete source warnings,
species exclusion counts/dates, model lists, held-out years and status
\`exploratory_historical_only\`. No trained model binary is saved. Files are
ignored by Git and stay on the user's Mac.

## Next checkpoints after the user pastes metrics

1. Analyze per-year **Chinook** and **Coho** MAE independently. A model that
   wins on average but loses badly in multiple years is not a deployment
   candidate.
2. Check the 2025 anomalous WDFW row and four September 2025 retention-note
   conflicts against official notices, rather than interpreting them as
   ecological events. Preserve the 2018/2019 documented illegal catch evidence
   as a separate research signal.
3. Stage 2024 August 26–31 Washington reports only from a verified original
   official source, if recoverable. Missing dates do not need to be invented to
   start preliminary historical comparisons.
4. Evaluate ODFW estimated Chinook/Coho separately with honest acknowledgment
   of the small number of independent years. No formal joint target pooling.
5. Only after data quality and forecast-time availability approval: create
   reproducible final training and serialization, versioned model card,
   CLI/API predictions, scheduled source refresh, user-facing deployment, and
   prospective 2027 test reporting.


## Verified real-data Mac run — first historical scores

User ran the SHA-linked research pipeline on original local WDFW history after resolving the 2015 two-strata continuation; **154 synthetic tests passed** on Mac, then \`chrome_ai.provisional_eval\` completed with the following **real retrospective WDFW retained-CPUE** results:

| Species | Historical holdout fishing years | Held-out fishing days | Mean-only pooled MAE | Best observed algorithm | Best observed features | Best pooled MAE | Lower MAE vs mean | Years beating mean |
| --- | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: |
| Chinook | 11 | 276 | 0.1133 | Ridge | August calendar + NOAA predicted high, low and tide range | 0.1022 | ~9.8% | 10/11 |
| Coho | 11 | 289 | 0.1876 | Depth-2 tree | August calendar day only | 0.1585 | ~15.5% | 9/11 |

**Within-model tides comparison:** Chinook Ridge calendar-only MAE **0.1122** vs calendar+tides **0.1022** (about 8.9% less). Coho depth-2 tree calendar-only **0.1585** vs calendar+tides **0.1735** (about 9.5% *more* error). The simple mean baseline can be weak for salmon with seasonal run peaks, so this is not evidence that all ML models or tide features will beat a strong preseason seasonal baseline. These are different source-targets and historical model choices; **do not generalize as a quantified chance to catch a salmon**. The tides here are predicted daily **heights/range**, not the separately frozen *sunrise high/low-tide timing* hypothesis. That 2027 prospective experiment remains untouched.

Caveats: model selection and feature screening occurred after repeated inspection of the same 2014–2026 archive, so the reported 11 year folds are **retrospective temporal holdouts, not pristine prospective validation**. Calendar years can have differing regulations/retention availability, source sampling and fishing intensity; random year differences may affect results. Neighboring fishing dates within a year are not independent replicates. The models are temporary unsaved research fits from source rows still explicitly unapproved for production.

Next diagnostic tool: \`python -m chrome_ai.yearly_diagnostics\`, which verifies source-score output SHA hashes, compares annual MAE on identical fishing days for calendar Ridge/tree versus calendar+tide Ridge/tree, displays the strongest and weakest seasons, and saves \`outputs/first_historical_comparison/year_by_year_diagnostics.csv\`. Its chosen models are explicitly **post hoc**, and it cannot approve, refit or deploy anything. Inspect this before deciding whether a year or a model is genuinely stable.


## Stronger historical benchmark: prior-year August climatology

User's **actual Mac** retrospective WDFW year-by-year diagnostics confirm:

- Chinook Ridge + NOAA predicted tidal heights/range beat the training-mean MAE in **10/11** held-out years (276 observed days); including tide features improved **the same Ridge** in **10/11** years. However, the Ridge+tides MAE was **0.130 vs baseline mean 0.123 in 2026** (about 6.4% worse), making 2026 a critical model stress test.
- Coho calendar-only depth-2 tree beat the training mean in **9/11** held-out years (289 days); including predicted tides helped that same model in **only 3/11** years. Coho tree calendar-only did not beat the historical mean in 2016 or 2020.
- **Do not interpret tides as the independent frozen sunrise high/low tidal-timing hypothesis**: these first models use only day-of-August, predicted high, low and daily tide range.

The constant training mean is a weak comparator for seasonal salmon fishing with run timing. Added \`chrome_ai/seasonal_climatology.py\` to compare all **already-fitted** historical models to a **predeclared, stronger calendar-seasonal** baseline: for each held-out August fishing day, average CPUE across sampled August days in **earlier calendar years** within **±5 days of that day-of-month** (fallback to all prior-year training observations if fewer than five prior local samples). It uses exactly the same independently audited fishing-day labels and held-out dates as the prior model evaluation, independently checks source and result SHA-256 manifests, and refuses changed approval states or 2027 data. **The five-day window is fixed before seeing this new baseline's performance**, not selected to maximize results.

Run on the user's Mac after fetching this update:

~~~bash
python -m chrome_ai.seasonal_climatology
~~~

Output \`outputs/seasonal_baseline_comparison/\`: \`seasonal_comparison_summary.csv\`, \`yearly_seasonal_comparison.csv\`, \`seasonal_baseline_daily_predictions.csv\`, and a SHA-linked \`seasonal_comparison_manifest.json\`. The script never alters the original research scores, trains any estimators, saves model binaries, marks inputs approved or deploys predictions. The previously best **Ridge + tides / Chinook** and **depth-2 tree + calendar / Coho** are *post-hoc historical selections*; skill against the stronger baseline must still be evaluated, and 2027 prospective results remain untouched.


## Verified real-data seasonal-baseline comparison (Mac)

The user's Mac completed `python -m chrome_ai.seasonal_climatology` with **163 passing tests**. Against the **prior-year ±5-August-day seasonal CPUE baseline** (instead of the weaker training mean):

| Outcome | Historical model selected from the same test years | Historical holdout years | Days scored | Seasonal baseline pooled MAE | Model pooled MAE | MAE reduction vs seasonal | Years beating seasonal |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| WDFW Chinook retained CPUE | Ridge + calendar and predicted tide heights/range | 11 | 276 | 0.1127 | 0.1022 | **9.34%** | **9/11** |
| WDFW Coho retained CPUE | Depth-2 tree + calendar | 11 | 289 | 0.1586 | 0.1585 | **0.10%** | **6/11** |

Among alternative Chinook models, gradient boosting + tides achieved **8.37%**, random forest + tides **8.24%**, and depth-3 tree + tides **7.35%** lower MAE than the seasonal baseline; each is provisional. For Coho, the alternatives printed all scored *worse* than the seasonal baseline.

**Interpretation:** Historical Ridge + predicted tides is the present leading Chinook research candidate, but not a production or prospective winner. Coho's near-tie does not justify replacing a simpler seasonal benchmark. Ridge/tide height results must not be conflated with the separately frozen **2027 sunrise tidal-phase test**.

See **[Chrome AI portfolio scorecard and model interpretation](PORTFOLIO_MODEL_RESULTS.md)** for the public-facing report, including sampling limits, conservation of illegal-retention catch evidence, historical data/season caveats, and audit trail.



## Historical improvement robustness: year-level sensitivity

Next research checkpoint: \`python -m chrome_ai.year_block_robustness\`.

The **9.34%** Chinook MAE reduction vs the ±5-day seasonal baseline and the **0.10%** Coho difference come from **11** holdout fishing seasons. Fishing dates within each year are correlated; reporting a day-by-day uncertainty interval would give false precision. This utility verifies *both* original score manifests and daily predictions with SHA-256, recalculates the held-out MAE on precisely matched species/year/dates, and runs:

- An exact **leave-one-historical-year-out** comparison of pooled MAE skill (11 values per species), making it clear whether the 2026 Chinook weakness drives the aggregate result.
- A **10,000-replicate seeded bootstrap of entire held-out fishing years**, respecting each year's actual sampled-day count. Reports the middle 95% of *historical year-resampling sensitivity* and whether that range crosses zero; this is **not a valid prospective confidence interval** because the candidate models were already selected on these same outcomes.
- A record of each year's baseline MAE, model MAE and win/loss. No new fits, model persistence, training permissions, future-year features, or deployment.

Output under \`outputs/year_block_robustness/\` contains \`selected_year_errors.csv\`, \`leave_one_year_out.csv\`, \`year_resampling_10000.csv\`, \`year_block_robustness_summary.csv\` and an SHA-256 manifest. Results remain **research-only**, and should not be copied into a public statistical claim until actual local output has been inspected. Underlying years may share related salmon cohorts and therefore are not fully independent across years either.

No 2027 prospective catch outcomes are used, and the frozen sunrise-tidal-phase hypothesis is unchanged.
