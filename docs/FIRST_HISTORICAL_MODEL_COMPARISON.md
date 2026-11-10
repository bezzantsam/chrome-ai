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
