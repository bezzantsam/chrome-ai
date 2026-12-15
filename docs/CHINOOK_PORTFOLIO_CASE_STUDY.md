# Chrome-AI | Forecasting Chinook catch rates at Buoy 10

**Sam Bezzant · Applied machine learning and data engineering**

## The question

Can information available before fishing improve the ranking of August Chinook fishing days at Buoy 10 over a seasonal baseline? The target is daily catch per unit effort from agency creel sampling. Catch per unit effort is a fishery-level index influenced by run timing, angler behavior and regulations. It cannot directly estimate one angler's probability of catching a fish.

## From agency records to a forecast

1. Archive dated agency source files with content hashes. Capture WDFW creel reports and NOAA Astoria tide predictions separately so new revisions can be reviewed.
2. Keep each agency's catch and effort definitions explicit. Distinguish closed, unsampled and missing days from observed zero catch.
3. Use only features available at forecast time. Astronomical tide predictions qualify in advance. Catch reports and realized environmental measurements require verified availability timestamps.
4. Register a fixed ridge model, issue timestamped forecasts, and use an append-only cloud ledger to preserve the original inputs and outputs. Compare model error and coverage against a fixed seasonal benchmark using the first server-accepted forecast issued seven local calendar days ahead.

## What the historical data showed

In the exploratory August 2023–2026 ODFW analysis, mean Chinook encounters per angler trip were **0.734** when Astoria high tide was within 150 minutes of sunrise, **0.562** when neither high nor low tide fell in that window, and **0.478** for low tide. These are descriptive means from the research sample. Seasonal timing, serial dependence and searching multiple hypotheses limit the inference. This tide analysis and the WDFW ridge forecast use different data definitions and answer different questions.

## Engineering evidence

- The original cloud archive held **31 daily predictions, one issuance and four hash-verified artifacts**. The later seven-day scoring rule excludes that early batch.
- An [unattended source-archive run](https://github.com/bezzantsam/chrome-ai/actions/runs/43380555743) captured four agency source families.
- The [outcome evaluator preflight](https://github.com/bezzantsam/chrome-ai/actions/runs/43382742042) exercised the restricted cloud connection and confirmed that no seven-day vintages were eligible before the season.
- The first real prospective score requires 2027 catch and effort observations. Historical model metrics and restore-drill evidence can be added from the reviewed rebuild once its outputs are available.

Private workflow links are included for internal review. A public version should replace them with shareable evidence and omit unpublished forecast values, credentials and private artifacts.
