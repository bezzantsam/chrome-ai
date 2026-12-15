# ENSO × salmon age-cohort hypothesis — exploration only

## Scientific question

Does a prior **El Niño** or **La Niña** ocean-climate anomaly correlate with
Buoy 10 **Chinook** or **Coho** catch-per-effort **2, 3, 4 or 5 years later**?
The user suspects strong warm events precede poor returns a few years later.
This is **not established** by the current Chrome AI data.

The age-lag hypothesis must be tested separately by species and preferably
individual stocks, because annual catch rates mix run sizes, cohort age
composition, effort, regulations, fishing access, selective-retention rules,
hatchery releases and ocean survival. A climate-to-adult association is not
automatically a climate-to-*angler-catch-rate* causal explanation.

## Source already implemented

Run \`python -m chrome_ai.enso_history\` to snapshot and parse:

- **NOAA CPC Relative Oceanic Niño Index (RONI), ERSSTv6**, NOAA's current
  official ENSO monitoring index:
  https://www.cpc.ncep.noaa.gov/data/indices/RONI.ascii.txt
- **NOAA CPC Oceanic Niño Index (ONI), ERSSTv6**, an older comparison definition:
  https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt

Both supply three-month overlapping seasons, 1950–present. Each raw file,
parsed seasonal table and yearly 2014–2026 candidate table has a SHA-256 and
source URL in \`artifacts/climate/enso_manifest.json\`. Each archived year is
checked for all twelve seasons; the latest current year may legitimately be
partial. Both climate indices are **retrospectively revised** and not the exact
historical vintage an angler would have seen on each original issue date.
They therefore remain **review only** and unavailable to production fitting.

Source-specific annual candidate columns include \`roni_peak_warm_lag2y\`
through \`roni_peak_warm_lag5y\`, analogous cold/anomaly and ONI columns,
descriptive warm/cold index bands, and a compact
\`roni_max_warm_2to5y\`. These numbers refer to the **complete prior climate
years** two to five years before the fishing year, not values from the
fishing/forecast year. "Strong warm" means a seasonal **index threshold**
(1.5 °C), **not** a NOAA five-consecutive-season ENSO episode declaration.
One calendar year can include both warm and cold regimes.

Do not silently equate ONI and RONI or one warm index season with an official
El Niño event. The two indices are highly related and cannot simply be
stacked as independent predictors.

## Model-integration status

\`python -m chrome_ai.dual_source_views --climate-dir artifacts/climate\`
checks the raw and staged NOAA hashes and date coverage, then joins the
**candidate-only** annual ENSO values by calendar year into each of the three
independent source-specific research model views:
WDFW retained CPUE, ODFW estimated encounters and ODFW sampled encounters.
Both Chinook and Coho are represented. Every joined record remains
\`approved_for_modeling=False\`; the original tide/calendar baseline in
\`chrome_ai.benchmark\` **does not use ENSO** at present.

Evaluate one or two preregistered ENSO summary candidates against the same
season+tide baseline, using **expanding full-year holdouts, not randomly split
daily rows**. Compare sources and species without pooling different catch-rate
denominators. At most 13 WDFW historical years (2014–2026) are currently
available; only one ODFW sampled-method year (2024) exists, so the sampled-only
ODFW series cannot support a multi-year out-of-year model. Any discovered
association must be reported with wide uncertainty and potential confounders.
There is no basis yet for assuming a universal delayed downturn.

## Forecast-time limitations

The entire prior calendar-year ENSO record should be physically known before
the next August, but NOAA reanalyses can revise it and the actual publication
timestamp of each historic value has **not been established**. Annual values
computed from **current-year** seasons are prohibited as August forecast
features. During retrospective analysis, do not train using any 2027 outcomes,
nor change the frozen 2027 sunrise/high-tide hypothesis after seeing its
results.

For a more directly biological test, retrieve stock/cohort age composition and
preseason abundance estimates, plus the official historical season-regulation
timeline. Reconstruct stocks' actual ocean-entry years and age-at-return instead
of assuming all fish born the same year return exactly two to five years later.
