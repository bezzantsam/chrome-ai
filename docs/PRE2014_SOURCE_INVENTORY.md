# Historic salmon and environment archives to evaluate for Chrome AI

**Status:** source inventory only. A verified agency/archive URL is not a downloaded, parsed, or modeling-approved dataset. This inventory extends the [salmon backfill tracker](SALMON_DATA_BACKFILL_TRACKER.md).

| Priority | Historical data family | Approximate first coverage (varies by station/source) | What to recover | Modeling limitations and source |
| --- | --- | --- | --- | --- |
| A | **ODFW Buoy 10 recreational fisheries reports** | **2002–2008** dedicated reports | Inspect official PDFs for actual day/week catch, releases, angler effort, regulations, Chinook/Coho separation; preserve granularity | *Potential* pre-2014 daily labels, **not verified as daily until reports inspected**. ODFW archive: https://www.dfw.state.or.us/fish/oscrp/crm/annual_reports_archive.asp |
| A | **ODFW 2023–2026 recreational creel updates** | 2023 | Fishery-day trips, kept fish, released fish; official PDF links, publication date | Missing high-information recent labels; don't mix encounter CPUE with WDFW retained CPUE |
| A | **Oregon–Washington fall joint report, Buoy 10 Table 25** | **1982** | Annual angler trips, Chinook/Coho harvest, CPUE, management-area boundary revisions | Annual outcome/context only. Final-year totals cannot be predictors within their own fishing season. Official report: https://wdfw.wa.gov/fishing/reports |
| B | **UW DART adult fish passage at Bonneville** | **1938** | Adult daily Chinook and Coho, species/counting-method changes, historical dates and gaps | FPC 2014–2026 separately staged. Do not use same-day/upstream/future passage to forecast Buoy 10. https://cbr.washington.edu/dart/query/adult_daily |
| B | **Willamette Falls historic fish counts** | Historic Chinook series reported from **1946**, variable detail by year | Count archives, seasonal/monthly reports, species and method changes | 1940s records may not be daily or distinguish adult/jack; verify before processing. https://www.dfw.state.or.us/fish/fish_counts/willamette%20falls.asp |
| B | **USGS Columbia River daily flow at The Dalles** | **1878**, with historical gaps | Discharge, units, station/method epochs | Upstream regulation changes weaken extreme-long-horizon comparability; use lagged/as-of features only. USGS-14105700: https://waterdata.usgs.gov/monitoring-location/USGS-14105700/ |
| B | **NDBC station 46029** | **1984** onward with missing years | Columbia River Bar hourly wind, pressure, wave/swell, sea temperature if available | Sensors/years vary. No same-day complete archive as day-ahead forecast. https://www.ndbc.noaa.gov/station_history.php?station=46029 |
| B | **NOAA regional OISST** | **1981** onward | Daily sea-surface temperature, 7/30-day anomalies, seasonal marine regime | Spatially broad satellite/model product; current-day finalized analysis unavailable pre-issuance. https://www.ncei.noaa.gov/products/optimum-interpolation-sst |
| C | **Monthly Pacific Decadal Oscillation index** | **1891** onward | Monthly Pacific climate regime | Low-frequency and often correlated with ocean temperature, weak daily explanatory power. Retain for ablation only. https://psl.noaa.gov/data/timeseries/month/PDO/ |
| C | **Historic fishery laws and hatchery production** | Varies by agency and series | Effective dates, retained Chinook/Coho eligibility, hatchery/wild rules, stock forecasts, stock composition | Crucial to explaining catch labels; no future-issued run projections or revised figures at forecast time. Use primary ODFW/WDFW releases |

**Initial selection principle:** acquire these sources at their true resolution, but do *not* give every historical table column to the model. Build a labeled feature-availability matrix and run forward-year ablations.

## Candidate model features in descending priority

1. Season/timing baseline (calendar day, sunrise).
2. Forecast-available astronomical tide phase, timing relative to sunrise, predicted exchange and tide height.
3. Published fishery regulations/retention eligibility and species-specific fishing opportunity.
4. **As-of** river flow, temperature, turbidity (verified station and report time).
5. **As-of** marine forecasts/lagged observations: wind, bar waves, sea temperature/anomaly.
6. Published preseason run-strength forecasts and prior-season run/effort; documented lagged upstream salmon passage.
7. Older monthly Pacific regime indices and more distant dams — only if independent held-out years show consistent benefit.

### Reject by default

- Future or same-day dam passages, final-season catch/flow figures, post-trip creel updates.
- Treating zero effort, closures, missing sample dates or missing counts as zero catch.
- Mixing ODFW encounter and WDFW retained targets, or annual and daily outcomes.
- Arbitrarily high-dimensional daily weather summaries, repeated near-duplicate sensor features, one-hot encoded individual years/locations, giant hyperparameter searches on 13 held-out seasons.

### Evidence needed to add a feature family

- A source-specific stable parser and raw checksum.
- Date, fishery location, species, units, reporting granularity, missingness and source notes.
- Timestamp **available to the forecaster** at the fishing forecast issue time, or explicit designation as retrospective-only.
- A meaningful standalone ablation against the unchanged season+tide baseline, with whole-year forward holdouts. Evaluate effects by held-out year; require practical improvement, not a single lucky year.
- Only after the training data and approvals are ready, consider a compact model family with fixed shallow regularization and documented model card.

The historical 2027 sunrise/tidal-state experiment is frozen and **not a feature-selection playground**. The 2014–2026 years have already been examined and remain exploratory until prospective evaluation.
