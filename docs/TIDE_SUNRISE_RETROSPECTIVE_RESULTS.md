# Tide × sunrise retrospective ablation: results (issue #14)

**Research only. Retrospective and exploratory. Private repository. No public accuracy claim.**
Plan: `docs/TIDE_SUNRISE_RETROSPECTIVE_PLAN.md` (pre-registered; config SHA-256 `0f57a1c993eef7f63a29d57e0cf5558c13f47b0b1b16a35531f6bf0b6ca06884`).
The frozen August 2027 model and its ±150-minute hypothesis were not touched, no 2027 outcome was read, and no model was saved.

## Bottom line

**No supported incremental benefit.** None of the three pre-registered primary contrasts improved held-out error over the existing
Ridge control by a margin distinguishable from zero. All three confidence intervals include zero, all Holm-adjusted p-values are 1.000,
and the pre-registered decision rule returns "no" for each. The literal "daily double" flags (sunrise within ±60 minutes of a predicted
high or low) were slightly *worse* than the control in pooled error (-0.67%), and the continuous tide-phase-at-sunrise features were within
±0.3% of it. With 11 held-out years this is a "no detectable benefit here", not a proof that no effect exists.

## What was run

* 328 audited WDFW August Chinook days (2014–2026); 275 days in 11 forward-year folds (held-out 2016–2026); the control Ridge re-fit
  **reproduced the archived control predictions on all 275 scored days** (tolerance 1e-8).
* Ridge(alpha=10), fixed, no tuning, identical days for every variant. Features come only from the calendar and NOAA **predicted** tide events (Astoria 9439040).
* Tide-aligned days among the 328 eligible days: HIGH 41, LOW 55, NEITHER 232; 18 days sit within ±5 minutes of the 60-minute cutoff.

## Primary contrasts (pre-registered, Holm-corrected over three)

| Contrast (base → variant) | MAE base → variant | Pooled MAE change* | 95% year-bootstrap CI | Years better | p (sign-flip) | Holm p |
|---|---|---|---|---|---|---|
| control → sunrise_phase | 0.1014 → 0.1012 | +0.19% | [-0.62%, +0.98%] | 6/11 | 0.658 | 1.000 |
| control → daily_double_flags | 0.1014 → 0.1021 | -0.67% | [-2.60%, +0.92%] | 6/11 | 0.519 | 1.000 |
| control → sunrise_phase_x_range | 0.1014 → 0.1012 | +0.22% | [-0.76%, +1.20%] | 6/11 | 0.577 | 1.000 |

\*Positive = lower error than the control (improvement); negative = worse. Year-cluster bootstrap, 10,000 resamples, seed 20261114. Exact two-sided sign-flip test on 11 year-level MAE differences.

| Primary variant | Supported by the decision rule? |
|---|---|
| sunrise_phase | no |
| daily_double_flags | no |
| sunrise_phase_x_range | no |

## Secondary contrasts (not multiplicity-corrected, not decisive)

| Contrast (base → variant) | MAE base → variant | Pooled MAE change* | 95% year-bootstrap CI | Years better | p (sign-flip) | Holm p |
|---|---|---|---|---|---|---|
| control → season_only | 0.1014 → 0.1113 | -9.75% | [-16.50%, -5.34%] | 1/11 | 0.002 | – |
| control → fixed_clock_phase | 0.1014 → 0.1007 | +0.69% | [-0.14%, +1.71%] | 5/11 | 0.125 | – |
| control → sunrise_clock | 0.1014 → 0.1016 | -0.18% | [-0.55%, +0.13%] | 5/11 | 0.428 | – |
| fixed_clock_phase → sunrise_phase | 0.1007 → 0.1012 | -0.51% | [-1.05%, -0.09%] | 2/11 | 0.040 | – |

How to read these:

* `season_only` is clearly worse than the control (−9.75%, CI excludes 0, 1 of 11 years better): the existing predicted-tide features carry real out-of-year signal, so the harness can detect an effect when one is present.
* `fixed_clock_phase` (tide phase at a fixed 06:15 clock, no sunrise) was nominally the best variant (+0.69%) but its CI includes zero (-0.14% to +1.71%); it was not a pre-registered primary and is not claimed.
* `sunrise_clock` ≈ control, as expected (sunrise time is almost a function of day of August, r = 0.9985).
* Sunrise-specific check (`fixed_clock_phase → sunrise_phase`): −0.51%, uncorrected p = 0.040, 2 of 11 years better. Given the number of looks this is a hint that the sunrise anchor is not better than a fixed clock, not a finding.

## Robustness (pooled MAE change versus the control, by subset)

| Variant | Aug 1–15 | Aug 16–31 | 2016–2020 | 2021–2026 | low range | mid range | high range | no ±5 min days | leave-one-year-out range |
|---|---|---|---|---|---|---|---|---|---|
| sunrise_phase | +0.70% | -0.35% | -0.36% | +0.74% | +0.83% | -0.25% | -0.19% | +0.25% | -0.07% to +0.43% |
| daily_double_flags | +0.02% | -1.38% | -0.62% | -0.72% | +0.74% | -1.02% | -2.25% | -0.43% | -1.04% to -0.14% |
| sunrise_phase_x_range | +0.78% | -0.37% | -0.02% | +0.46% | +1.01% | +0.30% | -1.05% | +0.31% | -0.04% to +0.56% |

The sign of the gain is not stable across subsets for any primary variant (it flips between August halves, between early and late years, and across tide-range terciles), which fails the pre-registered consistency criterion independently of the confidence intervals. The leave-one-year-out range for `daily_double_flags` is entirely negative; for the two phase variants it spans zero.

## Sensitivity analyses

**Hammond (NOAA 9439011) timing instead of Astoria** (control columns unchanged; 51 of 656 high/low flag cells change):

| Contrast (base → variant) | MAE base → variant | Pooled MAE change* | 95% year-bootstrap CI | Years better | p (sign-flip) | Holm p |
|---|---|---|---|---|---|---|
| control → sunrise_phase | 0.1014 → 0.1013 | +0.07% | [-0.73%, +0.81%] | 6/11 | 0.918 | – |
| control → daily_double_flags | 0.1014 → 0.1021 | -0.73% | [-2.43%, +0.53%] | 6/11 | 0.315 | – |
| control → sunrise_phase_x_range | 0.1014 → 0.1013 | +0.06% | [-0.96%, +1.01%] | 6/11 | 0.830 | – |

**Independent NOAA/Meeus sunrise instead of the legacy algorithm** (largest gap 1.29 minutes; 1 flag cell changes):

| Contrast (base → variant) | MAE base → variant | Pooled MAE change* | 95% year-bootstrap CI | Years better | p (sign-flip) | Holm p |
|---|---|---|---|---|---|---|
| control → sunrise_phase | 0.1014 → 0.1012 | +0.20% | [-0.61%, +0.99%] | 6/11 | 0.633 | – |
| control → daily_double_flags | 0.1014 → 0.1020 | -0.57% | [-2.60%, +1.07%] | 6/11 | 0.601 | – |
| control → sunrise_phase_x_range | 0.1014 → 0.1011 | +0.23% | [-0.75%, +1.22%] | 6/11 | 0.562 | – |

Neither changes the conclusion. Dropping the 18 days within ±5 minutes of the cutoff also does not (last column of the robustness table).

## Descriptive association versus predictive skill

| Measure | Category | Days | Mean | NEITHER mean (days) | Difference | 95% year-bootstrap CI |
|---|---|---|---|---|---|---|
| Retained Chinook per sampled angler, all 13 years (association only) | HIGH | 41 | +0.2911 | +0.1984 (232) | +0.0928 | [+0.0542, +0.1346] |
| Retained Chinook per sampled angler, all 13 years (association only) | LOW | 55 | +0.1894 | +0.1984 (232) | -0.0090 | [-0.0453, +0.0390] |
| Control Ridge out-of-sample residual (actual − predicted), 11 held-out years | HIGH | 31 | +0.0066 | -0.0117 (199) | +0.0183 | [-0.0268, +0.0713] |
| Control Ridge out-of-sample residual (actual − predicted), 11 held-out years | LOW | 45 | -0.0148 | -0.0117 (199) | -0.0031 | [-0.0461, +0.0554] |

Unadjusted, retained CPUE was higher on days with a predicted high tide within ±60 minutes of sunrise (+0.093 per sampled angler versus NEITHER days, CI excluding zero). That is the association the question started from, and it does **not** survive as incremental predictive information: the existing control Ridge already
absorbs most of it (its mean out-of-sample residual on HIGH days is +0.007, +0.018 above NEITHER days, CI −0.027 to +0.071, spanning zero), and adding the alignment features does not lower held-out error. The 41 HIGH days are not independent draws: they fall in 23 runs of consecutive days
(alignment recurs with the lunar cycle), and HIGH-aligned days have systematically smaller predicted tidal range (mean 7.44 ft versus 8.61 ft on NEITHER held-out days), a quantity the control already uses.

## Data adequacy and audit outcomes

* Data were adequate; no data-gap report was needed. Tide archives for 2014–2026 verified (SHA-256, station, predictions only, `lst_ldt`, complete coverage). Every eligible date had bracketing predicted events.
* Sunrise spans 05:57–06:36 PDT across all eligible dates (39 minutes), so a ±60-minute sunrise window is close to a fixed clock window. Fixed-clock and at-sunrise tide phase correlate at r = 0.9959; the data cannot separate "sunrise" from "early-morning tide stage".
* Astoria versus Hammond timing differs enough to move 51 flag cells, so the ±60-minute flags depend on which reach's tide is used; neither is the fishing grounds' own tide.
* Tide predictions were regenerated by NOAA's current service, not captured as issued; their historical vintage is unverified.
* Caveats from the plan stand: 11 held-out years, seasons examined repeatedly, retained CPUE is an index, and regulation/sampling changes are a confound (2020 has only 13 labelled days).
* The inputs were re-staged on this box with the repo's own tools from the WDFW snapshot `ef43d5b5…` and NOAA's API; headline control MAE 0.1014 matches `docs/PORTFOLIO_MODEL_RESULTS.md`.

## Reproduce

```bash
python -m pip install -r requirements-research.txt
python -m pytest tests -q                                   # 314 passed on Python 3.11, 3.12 and the default venv
python -m chrome_ai.history --snapshot-dir artifacts/source_refresh --output-dir artifacts/historical
python -m chrome_ai.tide_backfill --start-year 2014 --end-year 2026
python -m chrome_ai.odfw_reports && python -m chrome_ai.salmon_quality_audit && python -m chrome_ai.dual_source_views
python -m chrome_ai.provisional_eval && python -m chrome_ai.seasonal_climatology
python -m chrome_ai.tide_sunrise_retrospective --fetch-sensitivity-station
```

Outputs (git-ignored): `outputs/tide_sunrise_retrospective/` (predictions, yearly MAE, contrasts, descriptive table, features, manifest). The manifest records the plan, module and every input hash.

| Hash | SHA-256 |
|---|---|
| plan JSON | `0f57a1c993eef7f63a29d57e0cf5558c13f47b0b1b16a35531f6bf0b6ca06884` |
| plan doc | `c0bd091c743236c04ba8fabf8ab26c4edcbb2f5ebcf5e3fe66b5ebbcea331db5` |
| runner module | `e1d4953fbd8cbffb563567e89c1713c189f65931f399767ecc9284f8976a1cfd` |
| WDFW model view | `42eddfc66280b5757b406df37fcbbc6ac8108ad511a3bd3bfdd7efd7b215a965` |
| WDFW daily history | `b518703c9c26ac53b2a75eccc1db17ba463386ad21362bff5e198d640fdc874f` |
| August quality audit dates | `48a950466762ef4837007328d9770e6cef2db4b7ec914f3ba8f25385a2b41f82` |

## What this does not change

No model, forecast, deployment, public statement, credential, DNS record or public repository is affected. The 2027 prospective protocol is exactly as frozen.
