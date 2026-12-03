# Chrome AI — Ridge + Sunrise / High-Low Tide "Daily Double"

**Status: exploratory historical ablation, not a deployed model.**

This experiment responds to the hypothesis that Chinook fishing quality depends on **tide stage relative to sunrise**, potentially *in addition to* the signal already captured by **Ridge regression + daily NOAA predicted tidal heights/range**.

## Exactly what we are comparing

The comparison has **three fixed variants**, all trained on exactly the same **quality-audited WDFW August 2014–2026 Chinook retained CPUE** observations, and tested on the same **whole later years, 2016–2026**:

| Experiment | Model | Prediction-time features |
| --- | --- | --- |
| Original, audited control | Ridge(alpha=10) | Day of August, NOAA Astoria predicted high/low tide heights, predicted daily range |
| Sunrise ±60 minutes | Same Ridge(alpha=10) | Original features **plus** binary: high tide within 60 min of sunrise, low tide within 60 min of sunrise |
| Sunrise × tide range | Same Ridge(alpha=10) | Above features **plus** separate high/low alignment × daily predicted tidal range interaction terms |

The only changed inputs are sunrise-alignment/tide-range features; **model type, regularization, held-out dates, outcome definition, and source QA are held fixed**. A **60-minute** window is tested separately for both high and low tide. It is not the 150-minute 2027 prospective hypothesis. We do **not** switch over to this augmented Ridge solely because one of three variants scores well.

### Astronomy and provenance

- NOAA station **9439040 Astoria**, forecast **high/low event times** with station-local DST; archives must pass the existing per-year SHA-256 raw/events/daily manifests.
- Legacy sunrise calculation inherited from existing `model_chinook_sunrise_slack.py` at **46.1879° N, 123.8313° W**, approximately PDT for August, reused without retuning; values close to ±60 minutes can be sensitive to small astronomy/station changes. We report the dates within ±5 minutes of the cutoff.
- Historical tide predictions downloaded in 2026 do not establish original historical NOAA publication vintages. Tide and sunrise features are astronomically predictable, but they remain research-only until production data publication and operational QA are separately approved.
- This feature idea was **previously explored on ODFW 2023–2026** using several windows (30/60/90/120 minutes). Therefore this WDFW ±60 analysis **cannot be presented as a pre-registered independent discovery**.

### Scientific evaluation and safeguards

- Keep WDFW **retained Chinook per sampled angler** separate from ODFW **encounter CPUE**. The earlier sunrise observations on ODFW cannot be pooled into the WDFW training target.
- WDFW illegal-retention counts remain separate biological catch evidence, not automatically legal harvest labels. Closed/missing dates do not turn into zero CPUE.
- Use **identical expanding whole-year historical splits** (no random fishing-day shuffle). Verify that the control Ridge predictions exactly reproduce the previous SHA-verified research output and compare all three on identical scoring dates.
- Compare against both original Ridge and the ±5-August-day previous-year seasonal baseline. Report **year-by-year**, not only pooled, improvements.
- If the sunrise 60-minute alignment adds no held-out benefit, **keep the simpler Ridge**. If it appears better, examine the year-by-year behavior, ±5-minute threshold ambiguity, sample balance, and timing/regulation confounding before making any research-model update. No live release claims.
- **No 2027 prospective outcomes**, no redefinition of the previously frozen **±150-minute sunrise HIGH / LOW / NEITHER 2027 hypothesis**, no model serialization/deployment from this experiment.

## Run after fetching the GitHub branch

```bash
python -m chrome_ai.sunrise_ridge_ablation
```

Local prerequisites: full verified NOAA predicted tide event files in `artifacts/tides_historical/` for **2014–2026**, the original vetted WDFW model-view and August quality-audit manifests, plus prior historical and seasonal score files under `outputs/`. The script **fails closed** when a required file or hash is missing.

Results will be saved (locally, ignored by Git) in `outputs/sunrise_ridge_ablation/`: `sunrise_ridge_yearly.csv`, `sunrise_ridge_predictions.csv`, `sunrise_ridge_summary.csv`, `sunrise_ridge_manifest.json`.

The prior packaging task is **also preserved**: `python -m chrome_ai.research_model_package` produces a versioned **research-only**, non-operational JSON representation of the independently selected Chinook Ridge model and Coho seasonal baseline (under `outputs/research_model_package/`), using source and robustness hashes; 2027 and future inference remain disabled. The new sunrise experiment **does not modify** this existing research package.

## Follow-up (issue #14)

A pre-registered tide-at-sunrise comparison with controls, uncertainty and multiplicity control, including a fixed-clock tide-phase control and a station sensitivity, is in `docs/TIDE_SUNRISE_RETROSPECTIVE_PLAN.md` and `docs/TIDE_SUNRISE_RETROSPECTIVE_RESULTS.md`. This earlier exploratory note and script are unchanged.
