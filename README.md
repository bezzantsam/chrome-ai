
---

## Current Research Notes

### Project Goal

Build an end-to-end data science and machine learning pipeline for estimating daily salmon fishing quality at Buoy 10 in the Columbia River estuary.

The primary modeling targets are species-specific catch-per-unit-effort measures for:

- Chinook salmon
- Coho salmon

The project combines fisheries observations with tidal, hydrologic, marine, meteorological, and run-timing data.

### Current Data Sources

The working pipeline includes or is developing data from:

- Oregon Department of Fish and Wildlife (ODFW) Buoy 10 creel summaries
- Washington Department of Fish and Wildlife (WDFW) Buoy 10 creel data
- NOAA Astoria tide predictions
- NOAA marine buoy observations
- USGS lower Columbia River discharge and turbidity
- Bonneville Dam fish passage
- Bonneville water temperature

ODFW 2023-2026 provides the richest recent target data because both retained and released fish are available.

Current encounter-CPUE targets are:

`chinook_encounter_cpue = (chinook_kept + chinook_released) / angler_trips`

`coho_encounter_cpue = (coho_kept + coho_released) / angler_trips`

WDFW data extend the historical record back to 2014, but target definitions and sampling strata differ from the newer ODFW data. These data will therefore be audited and harmonized carefully rather than assumed to be directly interchangeable.

### Validation Philosophy

This project treats temporal leakage as a major modeling risk.

For a deployable fishing forecast, a feature must be information that would actually have been available before the fishing period being predicted.

Examples:

- NOAA predicted tides are known in advance and are deployable.
- Future Bonneville fish passage can be useful for retrospective biological analysis but cannot be used as a real-time predictor.
- Full-day environmental summaries may contain information from after the fishing period and therefore require timing restrictions before deployment.
- Recent catch/CPUE can only be considered deployable after its actual publication timing is verified.

Random cross-validation is used only for diagnostic purposes when appropriate. Year-based temporal holdouts are preferred for realistic evaluation.

### Sunrise Tidal-State Hypothesis

Exploratory analysis of August Chinook fishing from 2023-2026 identified a repeated association between tidal phase near sunrise and Chinook encounter CPUE.

A frozen exploratory definition is now used:

- HIGH: predicted Astoria high tide occurs within +/-150 minutes of sunrise
- LOW: predicted Astoria low tide occurs within +/-150 minutes of sunrise
- NEITHER: neither condition occurs

Across the 2023-2026 August dataset:

- HIGH mean Chinook encounter CPUE: 0.734
- NEITHER mean: 0.562
- LOW mean: 0.478

Because run timing could confound this relationship, each fishing day was also compared with a local +/-3-day run/bite baseline.

Mean detrended residuals were:

- HIGH: +0.077
- NEITHER: -0.033
- LOW: -0.043

The direction of the HIGH and LOW effects repeated in every individual year from 2023 through 2026.

A within-year label permutation experiment produced an exploratory one-sided p-value of approximately 0.0003. This should NOT be interpreted as definitive statistical significance because consecutive fishing days and tidal states are serially correlated and therefore are not fully independent observations.

The current interpretation is that sunrise tidal state may act as a catchability modifier rather than determine underlying salmon abundance.

### Frozen 2027 Prospective Test

The +/-150-minute sunrise definition was frozen before observing any 2027 Buoy 10 fishing results.

Using NOAA Astoria 2027 predicted tides, the pre-declared August 2027 Chinook tidal-state forecast is:

**Favorable / HIGH**
- August 5-9
- August 21-25

**Neutral / NEITHER**
- August 3-4
- August 10
- August 18-20
- August 26

**Unfavorable / LOW**
- August 1-2
- August 11-17
- August 27-31

These categories should not be changed after observing 2027 fishing results.

The 2027 season will therefore provide a prospective validation of a hypothesis developed from the 2023-2026 data.

### Important Limitations

The sunrise/tide relationship is observational and should not currently be described as causal.

The 2023-2026 August ODFW dataset contains only about 119 fishing-day observations. This is small for machine learning and especially small for neural networks.

Multiple environmental and tidal hypotheses have been explored during development, creating a risk of researcher degrees of freedom and multiple-testing effects.

Serial correlation exists in both fishing quality and tidal state.

Absolute encounter CPUE may not equal literal individual angler encounter probability. It is being used as a standardized fishing-quality index.

### Next Major Milestones

1. Audit and aggregate WDFW Buoy 10 data from 2014-2026.
2. Build separate historical Chinook and Coho targets.
3. Test the already-frozen sunrise tidal-state hypothesis against older 2014-2022 data without retuning the threshold.
4. Develop separate Chinook and Coho models.
5. Establish reproducible temporal train/validation/test splits.
6. Compare simple baselines, regularized linear models, tree-based models, and neural-network models where sample size supports them.
7. Improve feature timing so deployable models contain only information available before fishing.
8. Add model explainability and error analysis.
9. Preserve 2027 as a prospective validation season.
10. Package the project with reproducible pipelines, figures, methodology, limitations, and model documentation.
11. Test whether climate events improve forecasts of salmon run timing and strength, starting with El Niño and La Niña.

### Planned experiment: salmon run timing and strength during climate events

Can a preseason forecast tell us **how many days earlier or later** a run will pass Bonneville, and **how many adults** will pass that season? Start with fall Chinook and coho separately. A second question for Buoy 10 is whether knowing the climate outlook improves forecasts of fishing quality.

- **Define the outcomes.** Use daily adult counts from [the existing Bonneville passage workflow](bonneville_runs.py). Fix the run window for each species before fitting. For each complete season, record the dates when 10%, 50% and 90% of passage has occurred and the total adult count within the window. Audit gaps and count corrections first. These counts cover fish that pass Bonneville. For Buoy 10, score ODFW encounter CPUE and WDFW retained CPUE separately.
- **Represent the events.** Start with El Niño, La Niña and neutral conditions. Set a preseason issue date and use the latest [NOAA ENSO outlook](https://www.cpc.ncep.noaa.gov/products/expert_assessment/ENSO_DD_archive.php) available on that date. Save the issue date, index definition and target season. Use [NOAA’s historical event record](https://cpc.ncep.noaa.gov/products/analysis_monitoring/enso/roni/) for retrospective comparisons. Test return-season conditions and a prespecified earlier ocean-exposure window separately. Apply the same design later to coastal marine heatwaves or unusually high Columbia flows.
- **Test added value.** Start with the historical median date and count for each species, using only earlier years. Compare a Ridge regression and a depth-2 decision tree with and without climate inputs on identical forward-year holdouts through 2026. For the Buoy 10 comparison, use the existing seasonal CPUE benchmark and exclude future dam counts from predictors.
- **Report what changes.** Publish one row per species and held-out year with observed and predicted dates and counts. Report mean absolute error in days, fish and CPUE as applicable, plus the number of independent climate episodes represented. Flag results driven by a single episode. Freeze any candidate and its forecast date before scoring 2027 prospectively.

### Planned experiment: historical salmon prey and marine food-web conditions

Investigate whether historical prey abundance, distribution, and food quality improve forecasts of Chinook and coho run strength, timing, and Buoy 10 catchability beyond existing climate, hydrology, calendar, and tide predictors.

- **Forage fish:** seek annual and seasonal abundance, biomass, recruitment, and regional survey indices for Pacific herring, northern anchovy, Pacific sardine, Pacific sand lance, smelt (including eulachon where relevant), and other larval/juvenile fish documented in salmon diets.
- **Invertebrates:** investigate krill (euphausiids), squid, shrimp, amphipods, copepods, and other zooplankton. Distinguish direct prey from organisms supporting the wider food web; prioritize diet evidence by salmon species, life stage, stock, and region. Consider prey size, energy/lipid content and community composition as well as abundance.
- **Initial verified sources:** [NOAA Ocean Conditions Indicators Trends (downloadable annual raw data, 1998–2025 as currently displayed)](https://cd3-www.fisheries.noaa.gov/west-coast/science-data/ocean-conditions-indicators-trends); [NOAA Ocean Ecosystem Indicators](https://www.fisheries.noaa.gov/west-coast/science-data/ocean-ecosystem-indicators-pacific-salmon-marine-survival-northern); [Newport Hydrographic Line](https://www.integratedecosystemassessment.noaa.gov/regions/california-current/newport-hydrographic-line); [Juvenile Salmon and Ocean Ecosystem Survey station catalog](https://www.fisheries.noaa.gov/inport/item/75805); and [NOAA 2026 ocean indicators summary](https://www.fisheries.noaa.gov/west-coast/ecosystems/2026-summary-ocean-ecosystem-indicators). Investigate NOAA/PFMC forage-stock assessments, acoustic/trawl surveys, ODFW/WDFW surveys, and published salmon diet studies for additional species-specific time series. Availability and comparability of individual prey datasets remain to be verified.
- **Separate mechanisms:** test earlier ocean feeding conditions as predictors of adult survival/run strength using stock- and age-specific cohort lags (candidate 1–5 years where biologically justified), and local/current-season prey distribution near the Columbia River plume as a potential migration timing or catchability modifier. Do not treat coastwide stock biomass or commercial landings as a direct measurement of local prey density.
- **Data engineering and validation:** record survey location, date, sampling effort, units, species, biomass/abundance index, publication date, provenance and missingness. Align features to forecast issue dates; compare existing baselines and regularized models with and without prey variables using identical expanding-year holdouts. Evaluate run-count, timing, and CPUE errors separately, limit feature/lag searches given the small number of independent years, and keep 2027 prospective results untouched. Report improvements and failures rather than assuming prey effects are predictive.

### Portfolio Objective

The final project is intended to demonstrate the complete applied data science workflow:

**data acquisition -> cleaning -> integration -> exploratory analysis -> domain-informed feature engineering -> hypothesis testing -> machine learning -> temporal validation -> leakage prevention -> prospective validation**

The objective is not simply to maximize an ML score, but to build a defensible and reproducible predictive analysis from messy real-world fisheries and environmental data.


---

## Leakage-safe ensemble benchmark and source monitoring (Nov 2026)

A new independent research module, `chrome_ai/benchmark.py`, evaluates an intentionally shallow decision tree, random forest, gradient boosting, Ridge and mean-only baselines using **expanding calendar-year holdouts**. It keeps ODFW encounter CPUE and WDFW retained CPUE as separate targets and blocks use of 2027 prospective outcomes. Only pre-known calendar and NOAA *predicted* tide features are eligible for this forecast-ahead comparison; prior experimental scripts remain preserved.

The `chrome_ai/refresh_sources.py` script and scheduled GitHub Actions workflow collect ODFW/WDFW index pages, Astoria tide predictions and NDBC 46029 observations with SHA-256 manifests for **manual review**. This first automation stage does **not** parse new creel reports into model tables, automatically retrain, or publish predictions.

See `docs/CHROME_AI_MODELING_AND_REFRESH.md` for commands, scientific limitations and next steps. Run offline tests with `python -m pip install -r requirements-research.txt` and `python -m pytest tests -q`. Local processed datasets are not committed to this repository.
