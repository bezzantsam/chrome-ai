# Chrome AI | First historical ML results

**Project:** Forecasting Chinook and Coho fishing quality at Columbia River Buoy 10  
**Research checkpoint:** November 2026  
**Status:** Historical evaluation complete; **no production model trained, saved, approved, or deployed**.

## Executive summary

Chrome AI turns messy official fishery reports and NOAA tide predictions into source-audited, species-specific experiments. Its first real-data, full-year historical holdouts reveal an important difference:

> **Chinook:** A regularized **Ridge regression** using August calendar day and precomputed NOAA Astoria tide heights/range reduces mean absolute error (MAE) by **9.18%** versus a stronger seasonal-history baseline, and wins in **9 of 11** held-out years.
>
> **Coho:** A shallow decision tree is **essentially tied** with that baseline (**0.10% lower MAE**, 6/11 years). Complex ML has **not yet shown a meaningful advantage** for Coho.

This is a **promising retrospective research finding, not a verified future-fishing forecast**. The candidates were chosen after inspecting these same historical years, so the 2027 season remains the genuine prospective test.

## Visual scorecard

| Outcome | Historically selected candidate | Seasonal-history baseline MAE | Model MAE | Change vs seasonal baseline | Held-out years beating seasonal | Held-out days |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| **Chinook** | **Ridge; calendar + predicted tides** | **0.1116** | **0.1014** | **9.18% less error** | **9/11** | **275** |
| **Coho** | Depth-2 decision tree; calendar only | 0.1586 | 0.1585 | 0.10% less error (near tie) | 6/11 | 289 |

MAE units are **WDFW retained fish per sampled angler**. Lower is better. These values describe an index of reported retained catch, **not the probability of an individual angler catching a fish**.

### What feature engineering actually changed

| Species and model | Calendar-only MAE | Calendar + predicted-tides MAE | Tides improved that model in |
| --- | ---: | ---: | ---: |
| Chinook Ridge | 0.1113 | **0.1014** | **10/11 held-out years** |
| Coho depth-2 tree | **0.1585** | 0.1735 | Only **3/11 years** |

**Interpretation:** Tide height and range add useful retrospective information to **Chinook** Ridge forecasts beyond day-of-August timing. Coho performance appears substantially accounted for by seasonal timing alone. This does **not** mean tides cannot influence Coho bite windows: the tested features are daily predicted high/low/range, not exact tidal phase at sunrise, moon phase, or bite-time effects.

### Prior constant-mean results (weaker comparison)

| Species | Historical overall-mean MAE | Historically best ML MAE | Reduction |
| --- | ---: | ---: | ---: |
| Chinook | 0.1123 | 0.1014 | 9.74% |
| Coho | 0.1876 | 0.1585 | 15.50% |

The 15.50% initial Coho headline **disappears** against a stronger seasonal baseline; the small **0.10%** remaining advantage is more informative. This was a useful scientific correction, not a failed project.

## Experimental design

- **Fishery:** Columbia River Buoy 10, **August** fishing dates only.
- **Outcome:** Washington Department of Fish and Wildlife (**WDFW**) sampled **retained catch per sampled angler**, separately for Chinook and Coho.
- **Available history:** WDFW daily reporting **2014–2026**; **742 staged date records** spanning the full reported seasons, but only quality-cleared August labels enter scoring. Oregon ODFW daily estimates and samples are separately staged, not mixed with WDFW outcomes.
- **Split:** Expanding time-ordered historical years. Train only on earlier calendar years; evaluate complete later August seasons **2016–2026**. No random daily train/test split and no 2027 outcome data.
- **Candidate inputs:** August day; optionally **predicted NOAA Astoria daily tide high, low, and range**. These tidal predictions are available before the fishing day.
- **Algorithms compared:** Training mean, regularized Ridge regression, depth-2 and depth-3 decision trees, constrained random forest, and constrained gradient boosting.
- **Stronger baseline:** For each held-out August date, mean observed CPUE from *earlier years only*, within **±5 calendar days**; when fewer than five matching source observations exist, fallback is the earlier-years overall mean.
- **Quality controls:** SHA-256-verified original/staged source snapshots, independent missing/closure/effort audits, rejection of implausible catch-rate anomalies, separate illegal-retention evidence, no missing-days-as-zero substitution, no same-day fishery observations used as predictive features.

**Why Ridge?** Ridge is a linear regression with an L2 regularization penalty. It helps stabilize coefficients when predictors such as tide high, low, and range are correlated, and is simple to explain and reproduce. The current result **does not establish a causal tide effect**, nor does it prove Ridge will remain optimal when other properly timed inputs are added.

## Stability and failure analysis

**Chinook Ridge + tides** improved upon the constant historical mean in **10/11 years**, and tide features improved Ridge relative to calendar alone in **10/11 years**. However, **2026 was weaker**: Chinook Ridge + tides had MAE **0.130** against the constant-mean MAE **0.123** in that year (approximately **6.4% worse**). The strong-seasonal-baseline comparison was better in 9/11 years; the individual-year breakdown remains available in local output files.

**Coho calendar tree** improved upon the constant historical mean in **9/11 years**, but only **6/11 years** versus the stronger seasonal history. A shallow tree is not justified for deployment on this evidence alone.

## Year-block robustness findings (November 2026)

The user's latest Mac run passed **201 tests** and recomputed the previously selected candidates against the archived ±5-day seasonal baseline on identical fishing dates. Crucially, the uncertainty analysis resampled **whole held-out fishing years**, not correlated daily observations.

| Candidate | Improvement vs seasonal | Years better | Leave-one-year-out skill range | Whole-year resampling 2.5–97.5% range |
| --- | ---: | ---: | ---: | ---: |
| **Chinook Ridge + NOAA predicted tide heights/range** | **9.18%** | **9/11** | **+7.56% to +10.74%** | **+3.83% to +16.55%** |
| **Coho depth-2 tree + calendar only** | **0.10%** | **6/11** | **−0.49% to +1.26%** | **−3.37% to +3.42%** |

The *worst year versus the stronger seasonal baseline*, by absolute MAE gain, was **2022 for Chinook** and **2018 for Coho**. This is different from the earlier comparison with the weak training-mean reference, which flagged **2026 for Chinook**. Always identify the baseline when reporting a failure year.

**Decision:** Ridge + predicted tides is a credible *research-only* Chinook packaging candidate; the Coho tree has not demonstrated a worthwhile advantage over seasonal climatology. The year-resampling distribution remained positive for the historical Chinook candidate, but these bounds are **not prospective confidence intervals or evidence of causal tide effects**, because model selection and feature comparisons used these same years. Adjacent years can also share correlated salmon cohorts.

For complete reproducibility: [year-block sensitivity module](../chrome_ai/year_block_robustness.py), with generated results stored locally at \`outputs/year_block_robustness/\`. The raw and modeled datasets remain unapproved for operational forecasting.


## Explicit limitations and evidence level

1. **Post-selection:** 2014–2026 have been explored repeatedly; choosing the best model/features on these years inflates apparent confidence even with time-forward folds. These are *retrospective* performance claims, not a prospective generalization estimate or calibrated catch probabilities.
2. **Reported fishery outcome, not biological abundance:** Retained fish per sampled angler depends on fishing effort, skill, legal retention, season access, sample design, run size and local catchability. WDFW's target does **not** measure all encounters or releases.
3. **Separate target definitions:** ODFW 2023–2026 includes estimated/sampled **kept-plus-released** measures with different denominators; these cannot simply be pooled with WDFW for extra training years. Documented **illegal Chinook retained counts** remain separate biological catch evidence, not interchangeable with legal-harvest CPUE.
4. **Source gaps:** The downloaded WDFW 2024 table ends August 25. Officially indexed later August entries require separately verified archival provenance before staging. 2025 source anomalies and September retention-note contradictions remain under review. Missing/closed is **not** zero catch.
5. **Candidate ENSO features are not approved:** NOAA RONI/ONI history and the proposed El Niño/La Niña **2–5-year lag** hypothesis are staged **research-only**; source publication vintage and causal relevance have not been independently validated. Dam-passage and contemporaneous marine/river observations were also excluded from this benchmark because of forecast-time leakage risk.
6. **Frozen future test:** An independent sunrise-tidal-state hypothesis for August **2027** was defined before any 2027 catch outcomes. It must not be redefined after seeing results. **Daily tide high/low/range regression is not that hypothesis.**
7. **Serial correlation:** Adjacent fishing days within the same season are not independent. 275 and 289 scoring days do not imply 275 and 289 independent years of ecological evidence.

## Reproducibility (local original datasets required)

```bash
python -m pytest tests -q
python -m chrome_ai.provisional_eval
python -m chrome_ai.yearly_diagnostics
python -m chrome_ai.seasonal_climatology
```

The source manifests must already have been built and verified with the documented WDFW/ODFW/NOAA staging commands. The local raw PDFs, source HTML, staged data and scored prediction CSVs are deliberately **not committed to Git**; tracked code and input/output SHA-256 manifests make the analysis auditable without publishing unreviewed data.

Relevant source: [initial research fitting](../chrome_ai/provisional_eval.py), [held-out-year diagnostics](../chrome_ai/yearly_diagnostics.py), [stronger seasonal baseline](../chrome_ai/seasonal_climatology.py), and [full methodology](FIRST_HISTORICAL_MODEL_COMPARISON.md).

**Local research output paths:**
- `outputs/first_historical_comparison/overall_model_comparison.csv`
- `outputs/first_historical_comparison/year_holdout_metrics.csv`
- `outputs/first_historical_comparison/year_holdout_predictions.csv`
- `outputs/first_historical_comparison/year_by_year_diagnostics.csv`
- `outputs/seasonal_baseline_comparison/seasonal_comparison_summary.csv`
- `outputs/seasonal_baseline_comparison/yearly_seasonal_comparison.csv`
- `outputs/seasonal_baseline_comparison/seasonal_comparison_manifest.json`


## Post-correction and shadow-forecast platform milestone — November 11, 2026

After documenting WDFW Chinook closure dates August 29–31, 2015, **201 tests passed** and the full local historical research pipeline reproduced Chinook MAE **0.1014** versus seasonal **0.1116**, skill **9.18%**, on **275** matched held-out fishing dates. Coho's depth-2 tree was essentially tied with its seasonal baseline (0.10% difference). The 2015 closure correction affected *classification*, not WDFW catch measurements or the valid sample dates. No live model was approved.

A distinct **prospective shadow model** and **NOAA future-date issuance recorder** have been added under `chrome_ai/shadow_model.py` and `chrome_ai/shadow_forecast.py`. They require local user execution against audited sources and issue archived research-only predictions for strictly future days. **Neither a deployed service nor independent prospective results exist yet.** The operational plan, external timestamping, scheduling and future outcome-scoring gates are in [ML operations roadmap](ML_OPERATIONS_ROADMAP.md). The original frozen 2027 sunrise hypothesis remains separate and unchanged.

## Next engineering milestones

**Immediate:** Review the toughest years, especially 2026 Chinook, against source sampling and retention rules; confirm stability relative to the seasonal baseline, and register a stable, versioned model-selection procedure.

**Next experiments:** Measure uncertainty at the **year** level, assess seasonal shifts and regulation effects, and test independently sourced Oregon targets without cross-agency label pooling. Evaluate ENSO lags only after verifying historical availability, maintaining the frozen 2027 hypothesis.

**Before launch:** A reviewed training dataset and feature availability gate, reproducible artifact serialization, calibrated/reasonable output scale, model card, prediction interface, source refresh and monitoring. **No production deployment is claimed by this report.**
