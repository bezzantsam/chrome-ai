# Chrome AI — salmon data completeness and backfill tracker

**Status:** ACTIVE, not complete. Keep this tracker alongside the data-ingestion work; do not stop after the first Bonneville passage backfill. Update the audit/status here as sources are actually verified.

## Goal

Build the **widest defensible historical Chinook and Coho record for Buoy 10**, with independent fishery outcomes, dam counts, upstream/downstream run context, and regulatory/effort covariates. Preserve raw source data and differences in target definitions. The 2027 August prospective experiment is frozen, and no data from that season may be used to train or tune its hypothesis.

## High-priority salmon records still missing, incomplete, or unapproved

| Priority | Data to acquire or audit | Current known status | Definition and required next action |
| --- | --- | --- | --- |
| P0 | WDFW Buoy 10 daily sample data, 2014–2026 | 742 daily date rows **staged**; 2015 and 2025 flagged; not approved | Inspect `artifacts/historical/historical_audit.json`, rejected rows, retention-closure dates, charter/private strata, 2025 anomalous effort/catches; audit year completeness before labeling any year usable |
| P0 | ODFW Buoy 10 daily recreational creel data, 2023–2026 | **ODFW PDF importer and paired Oregon/Washington model views implemented, not yet live-tested or approved; 2023–2026 PDF sources identified** | Run `python -m chrome_ai.odfw_reports --start-year 2023 --end-year 2026` against verified official PDFs, inspect per-year table basis and daily catch/effort, and then generate separate source-specific model views with `python -m chrome_ai.dual_source_views`; audit before fitting; never pool same-date labels or methods |
| P0 | Fish Passage Center adult Chinook and Coho at Bonneville and Willamette Falls, 2014–2026 | **Acquired** 52 source-year-station-species export series for 2014–2026 with 18,660 daily source rows and zero reported download/parse failures; **136 negative source values in 34 series** require review; none approved | Inspect `artifacts/passage/passage_backfill_inventory.json`; audit 136 flagged values, verify site/species counts and missingness against FPC/DART, evaluate as-of publication availability; preserve raw hashes |
| P1 | Older daily ODFW / Columbia River recreational records, pre-2023 | Not ingested | Inventory archived annual/interim PDFs and tables back as far as *daily* observations actually exist (ODFW archive includes older summaries); record date granularity; never manufacture daily rows from seasonal totals |
| P1 | Joint Oregon/Washington Columbia fall-salmon seasonal fishery statistics, historical to 1982 | Mentioned in research docs, **not downloaded/parsed** | Import annual Buoy 10 effort, seasonal Chinook/Coho retained harvest, fishery boundaries, method changes and regulations as **annual/seasonal context**, not daily training labels. Avoid using final same-year totals in earlier-in-season forecasts |
| P1 | WDFW/ODFW river-wide catch and effort outside Buoy 10 | Not ingested | Search official fishery catch/effort tables for nearby lower-river reaches; store reach, method, species, retained vs released, regulation and sampling denominators; test *lagged* value separately from Buoy 10 targets |
| P1 | Historical Chinook and Coho passage series and run timing from FPC/UW DART, potentially further Columbia/Snake/Willamette stations | BON and Willamette Falls collectors added; further stations not selected or verified | Inventory only biologically relevant stations with clear river geography, avoid same-day/future passage leakage, verify source count definitions and release timing |
| P2 | Pre-season adult run-size forecasts, age composition, jack returns and in-season official run updates | Not ingested | Preserve **issue/publication date**, species, stock, basin and uncertainty; compare to prior-year signal. Only use what was published before forecast issue time |
| P2 | Hatchery release/marking, escapement and stock composition where defensible | Not ingested | Investigate agency datasets with year/stock/date provenance; separate hatchery/wild and other reporting conventions; seasonal features only when timestamp-valid |
| P2 | Regulations and fishing opportunity (Chinook retention closures, Coho limits, opening dates, selective rules) | Partial WDFW note parsing; incomplete longitudinal history | Build daily regulation/eligibility table per species and fishery area. Closure-related retained zero must **never** be interpreted as poor fishing |
| P2 | Chinook/Coho run timing and comparative historical abundance from official annual/weekly reports | Not ingested | Test as *lagged* historical context; guard against using final published seasonal summaries as future-known features |

## Additional non-salmon predictors

Keep the environmental data effort moving alongside salmon coverage: NOAA Astoria predicted tide histories (not only the next eight days), Columbia discharge and water temperature, turbidity, ocean temperature, bar wave/wind histories, and documented forecast-time availability. For all sources, audit dates, locations, units, missingness, and release timestamps. See `chrome_ai/environment_archive.py` and `docs/CHROME_AI_MODELING_AND_REFRESH.md`.

## Order of execution and acceptance gates

1. **Acquisition done:** audit the completed 2014–2026 FPC passage inventory (52 series, 18,660 daily source rows), negative values, count definitions and availability timestamps; never zero-fill.
2. Resolve the **2015 and 2025 WDFW daily table QA**. Check whether 742 staged dates accurately represent observed sampling and the 2014–2026 coverage, not a continuous calendar.
3. Recover the missing **ODFW 2023–2026 daily Chinook/Coho catch, kept/released and trips** from official report PDFs/HTML, with certified TLS or verified alternative official links.
4. Inventory and extract the **pre-2023 ODFW** daily reports where present, plus **1982 onward annual joint reports** as separate seasonal context.
5. Add relevant salmon run forecasts, regulations, additional lower-Columbia catch data and fish passage sites, each with source-specific schema and time-availability audits.
6. Build a *coverage matrix* by source/site/species/year/date and separate source-specific labels. Produce candidate model tables only after review. Run time-forward ablation experiments to establish whether the extra data improves held-out-year skill.

## Non-negotiable quality constraints

- **Never merge** WDFW retained CPUE and ODFW encounter CPUE as the same target.
- Keep sample effort, legal retention opportunity, catch, release and no-sample states explicit. Zero recorded catch ≠ no sample; closed retention ≠ zero fish.
- Save raw bytes, URL, retrieval timestamp, checksum, parser revision, date resolution, source notes, unit, flags and approved/review state.
- Mark season/year aggregate data separately from daily observations.
- For forecasting, require documented source publication/availability timing. Calendar-day lag assumptions are research-only until validated.
- Do not auto-train or publish while dataset QA is unresolved; the August 2027 prospective experiment remains frozen.

**Definition of done:** a documented, audited inventory of *all discoverable relevant source families*, reliable repeatable downloads/parsers for the highest-value available histories, an explicit missing-data matrix, and forward-year benchmark results with feature-group ablations. This is a backlog, **not** a claim that the sources are already collected.

## Newly prioritized historic source inventory and feature screening

See [Pre-2014 source inventory](PRE2014_SOURCE_INVENTORY.md) for ODFW Buoy 10 2002–2008, joint 1982+ seasonal reports, DART older dam counts, USGS flow, NDBC historical waves, OISST SST, and PDO climate series. These are **candidate sources**, not completed imports. See `chrome_ai/feature_policy.py` for the conservative feature-group registry, publication-time gates and forward-year ablation criteria; **source coverage and predictive value are still unverified**.


## Environmental archive milestone (November 2026)

The first live 2025 environmental archive has been downloaded for staging:

- USGS station \`USGS-14246900\`: **365 reported daily parameter observations**. Check the per-parameter coverage in \`artifacts/environment/environment_2025_audit.json\`; these 365 source rows are **not evidence that all three requested sensors (flow, temperature, turbidity) are present**.
- NDBC 46029: **52,520 unparsed archive data rows**.
- NDBC 46243: **16,525 unparsed archive data rows**.

The two NDBC numbers count text rows, not yet clean ocean-variable observations. NOAA historical files use 9-filled missing-value sentinels depending on sensor type (e.g. \`99.0\`, \`999.0\`), so raw rows must not be treated as fully observed feature values. Validate timestamps, fields, station, sensor availability, and missingness before aggregating daily conditions. Source reference: https://www.ndbc.noaa.gov/faq/measdes.shtml

**High-value missing tide feature data:** Earlier scheduled NOAA collection only saved an 8-day Astoria prediction snapshot. \`chrome_ai/tide_backfill.py\` now stages independently hashed **full-calendar-year historical astronomical high/low tide predictions** for Astoria station 9439040, for 2014–2026. First perform a live 2025 smoke test, then the full range. Historical values returned by NOAA's service today do not prove that exactly the same prediction was issued historically; record this limitation. NOAA API: https://api.tidesandcurrents.noaa.gov/api/prod/

The *current model benchmark* still permits only validated calendar/tide features, and the frozen 2027 prospective experiment is not affected.


## Historical marine parsing and river-temperature source corrections

**2025 reality check:** The sampled USGS daily API returned **365 discharge records only** (parameter \`00060\`) for monitoring station \`USGS-14246900\`, **Columbia River at Port Westward near Quincy, Oregon**, a *tidal* monitoring site. No daily \`00010\` water temperature or \`63680\` turbidity came back in that request. They are **missing**, not zeros. The USGS site page documents historical continuous turbidity data, which may need a separate API and sampling-resolution audit. Its tidally influenced flow must not be casually interpreted as upstream basin discharge. Official station: https://waterdata.usgs.gov/monitoring-location/USGS-14246900/.

A 2022 Oregon DEQ report notes temperature at this station ended in 2003, and identifies **NOAA Astoria 9439040** and **NOAA Longview 9440422** as alternate water-temperature stations with their own coverage gaps. The USGS/USACE Bonneville forebay temperature series is another (upstream) candidate; retain station location, units and dates as explicit provenance. Relevant official documents: https://www.oregon.gov/deq/wq/Documents/tmdlWillQAPP.pdf and https://waterdata.usgs.gov/monitoring-location/USGS-453845121562000/. This is a source discovery task, **not yet an implemented water-temperature download**.

**NOAA 2025 historical NDBC raw archive:** 52,520 rows for buoy 46029 and 16,525 for buoy 46243; these are text records, not verified wind/wave/temperature values. \`chrome_ai/ndbc_history.py\` now parses the standard UTC/metric meteorological fields with field-specific missing codes and out-of-range checks. \`chrome_ai/environment_archive.py\` emits station-year time series, UTC daily research summaries, per-variable valid-row counts and source SHA checksums. The 2025 live parsing re-run is still outstanding. Source metadata: https://www.ndbc.noaa.gov/faq/measdes.shtml.

\`chrome_ai/environment_backfill.py\` provides **resumable** annual archives (2014–2026), checks that raw and processed file SHA-256 still agree, and creates \`environment_backfill_inventory.csv\` and JSON. Begin with the 2025 live re-run; once verified, use the multi-year collector. The daily summaries use full observed UTC dates and are **not** safe same-day forecast predictors. Research lag features and publication-time validation remain required.


## NOAA 46029 older annual archive boundary repair (November 2026)

The user completed the 2014–2025 environmental archive run. USGS Port Westward and NDBC 46243 staged for all 12 years; NDBC 46029 staged for 2021–2025 but **2014–2020 were initially marked failed**. Examination of each original gz file confirmed the first data line of each older 46029 file is **December 31 at 23:50 UTC of the preceding year** (e.g. 2014 archive starts at \`2013-12-31 23:50\`). This is not evidence the entire old-year archive is invalid.

\`chrome_ai/ndbc_history.py\` now excludes **at most one leading** prior-year \`Dec 31 23:50 UTC\` observation for 46029, while keeping the raw gzip intact and documenting the exclusion (line number, timestamp, reason and count) in each year audit. Other out-of-year dates, second boundary rows or wrong stations still fail closed.

Avoid re-downloading successful USGS and 46243 sources. Repair only the locally downloaded failed 46029 files:

~~~bash
git pull && python -m pytest tests -q && python -m chrome_ai.environment_restage --start-year 2014 --end-year 2020
~~~

This parses existing raw gz files, creates source/UTC daily stage files, updates each original \`environment_YEAR_audit.json\`, preserves the original retrieval timestamp and successful sources, and never approves/retrains a model. **Pending the user's live run**: other legacy source anomalies may still be found. If successful, rerun \`python -m chrome_ai.environment_backfill --start-year 2014 --end-year 2025\` to regenerate the inventory and confirm all 36 source-year archives are reusable without network.

### Live result: older buoy 46029 restaging succeeded

On November 9, 2026, the user ran `git pull --ff-only`, 80 tests passed, and `python -m chrome_ai.environment_restage --start-year 2014 --end-year 2020` successfully processed all **7 of 7 failed annual NDBC 46029 archives**, with **zero repair failures**. Exactly **one leading prior-year December 31 23:50 UTC observation was excluded from each archive**, retaining the raw gz files and audit records. Each year now has measured wind, waves and water temperature (with variable-specific missing coverage). All 12 USGS and 12 NDBC 46243 annual source archives had previously succeeded; the full 2014–2025 collection is **36/36 source-year archives staged**, subject to the refreshed inventory and scientific review. The immediate next command is `python -m chrome_ai.environment_backfill --start-year 2014 --end-year 2025` to verify all raw/staged checksums are reusable and regenerate the consolidated inventory without downloads. No model was trained.

## Discovered official ODFW Buoy 10 daily PDFs (November 2026)

The ODFW site [Columbia River sport fishery updates](https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/columbia.asp) links a **2026 Oregon Buoy 10 Sample Summary PDF** with a **date-by-date table** of August–October fishing activity, with angler effort, species-specific retained catch, catch-per-angler and released fish; the report should be treated as a **2026 Oregon source, not WDFW 2026 data**. The PDF has a 2026 page title and headings for **estimated boats, estimated angler trips, estimated retained catch, and estimated released catch**, with daily/weekly/grand totals. PDF URL: https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/docs/B10_2026.pdf . Other linked reports are https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/docs/B10_2025.pdf , and corresponding 2024/2023 links on the agency index. **Inspect downloaded bytes and render or extract table geometry before choosing the PDF parser; web text extraction can scramble the columns**. No source is automatically approved, and the observed zero-effort/zero-catch lines must not be treated as legitimate zero fishing quality. This is new confirmed source discovery; **no Oregon report has been ingested into the project by this change**.

The same ODFW index links **Lower Columbia River Recreational Fisheries Season and Catch Summaries 2008–2022**, potentially permitting earlier independent annual/seasonal context. Inspect their temporal granularity before using as daily model outcomes. Official report URL reference: https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/columbia.asp .

## Oregon plus Washington: source-aware modeling implementation

`chrome_ai/odfw_reports.py` downloads and stages original official 2023–2026 daily ODFW Buoy 10 PDF tables, retaining the official URL, raw PDF checksum, typed numeric columns, source-year, sampled/estimated *report basis*, and an explicit zero-effort-not-a-label status. It **must classify each report by the actual PDF table headers**. Different reports can use **sampled anglers / kept fish sampled / releases reported**, versus **estimated angler trips / estimated retained catch / estimated releases**. These are not numerically identical sampling methodologies. Initial PDF parsing has synthetic tests; live parsing and agency validation are pending. User may download official PDFs with a browser and pass `--local-pdf-dir` if their Mac cannot verify the older ODFW site's TLS certificate; never disable certificate verification.

`chrome_ai/dual_source_views.py` creates three distinct **provisional** tables for WDFW retained catch per sampled angler, ODFW estimated encounter catch per estimated trip, and ODFW sampled encounter catch per sampled angler, with reviewed date-matched NOAA predicted tides. It also creates a same-calendar-date paired Oregon/Washington audit table **containing one row per calendar date**. The paired same-day catch data are **not** forecast features: doing so would leak post-fishing observations. The purpose is separate source-specific modeling/ablation and cross-agency consistency checks. The existing `chrome_ai.benchmark` now accepts both Oregon source methods as **different targets**; unit tests exercise the source-specific fit/evaluation path. **No model has yet been retrained on the new PDFs**, because the source tables, report methodology and current QA have not been approved. Do not treat independent creel samples of the same day's fishing as independent years.

First live test: `git pull --ff-only && python -m pip install -r requirements-research.txt && python -m pytest tests -q && python -m chrome_ai.odfw_reports --start-year 2026 --end-year 2026`. After resolving any PDF/SSL/schema issues, import 2023–2025 and run `python -m chrome_ai.dual_source_views` to generate all verified-staged, still unapproved source-specific input views.


### Oregon 2023–2026 PDF importer: live validation update (November 9, 2026)

The user ran all 101 tests successfully and processed the four existing official PDF downloads from \`artifacts/historic_raw\`. **2023 imported 91 daily rows** (estimated method), **2024 imported 88 daily rows** (sampled method). **2025 and 2026 initially failed** only when PDF table extraction returned a bare \`1-Nov\` date with no associated numeric cells. The parser has since been revised to strictly audit/exclude this unparseable detached date label (with source table and source row), but never to fabricate effort/catch for that date. It still fails on incomplete August dates and other partial observations. Rerunning the user's local PDFs is required to confirm those 2025/2026 files now parse completely for August.

**Source-revision discovery:** The currently publicly linked **2026 Oregon Buoy 10 PDF** at the same \`B10_2026.pdf\` URL is titled **Sample Summary Report** (sampled anglers, kept fish sampled, released fish reported), whereas a previous 2026 PDF/source identification treated the year as estimated. **Do not hardcode the report basis by calendar year**: classify each *actual downloaded PDF* from its title and header, preserve the raw SHA-256, and keep sampled vs estimated CPUE targets separate. Historic and updated versions may differ even for the same year/URL. All PDF-derived observations are still review-only, not approved for model fitting.

Latest code changes have passing unit/CI tests; first confirm local 2025 and 2026 results with:

~~~bash
git pull --ff-only origin feature/staged-source-ingestion && python -m pytest tests -q && python -m chrome_ai.odfw_reports --start-year 2023 --end-year 2026 --local-pdf-dir artifacts/historic_raw
~~~


### Local ODFW PDF import status after user re-run (November 10, 2026)

The local PDFs downloaded in the user's long-haul harvest produced **2023: 91 estimated daily rows, 2024: 88 sampled daily rows, 2026: 92 estimated daily rows** (271 total), all staged but unapproved. The current archived **2026 local PDF is explicitly classified as estimated by its own title/header**, regardless of reports/versions seen at the same public URL elsewhere. Its SHA should be used as the identity for this interpretation. **2025 failed on sequential date-only November rows**: first \`1-Nov\` and, after fixing that label, \`2-Nov\`. Parser was generalized to audit every wholly empty 2025/2026 November date-label row, recording dates/source table positions and *never interpreting blank cells as zero*. The August date coverage, fully populated catch columns, arithmetic cross-checks, and human approval gates are unchanged. User must re-run real 2025 file to confirm no other source-layout issue is present. New per-year model views are not yet built nor trained.


### Milestone: all four Oregon PDFs staged; dual-species integration prepared

User's latest real Mac run of \`chrome_ai.odfw_reports --start-year 2023 --end-year 2026 --local-pdf-dir artifacts/historic_raw\` succeeded for **2023: 91 estimated daily records, 2024: 88 sampled daily records, 2025: 92 estimated daily records, 2026: 92 estimated daily records** = **363 date records** in total. All records remain **staged_needs_review** and **not yet used for ML fitting**. Source year/method reflects the archived PDFs' own headers; the 2026 local archived PDF is estimated. Some all-empty November PDF date labels are explicitly excluded and audited; they do not become catch records.

User expressly requested **Chinook AND Coho** for both states. \`chrome_ai/dual_source_views.py\` now computes two species-specific CPUE targets per observation source and emits \`source_year_coverage_review.csv\`, which separately reports Chinook and Coho observed days, WDFW Coho incomplete/closed coverage days, ODFW Coho days with released fish and ODFW zero-effort days. For WDFW, \`coho_complete=False\` (unsampled, incomplete or retention restricted) is **not** a zero CPUE label. ODFW estimated Coho encounter CPUE includes estimated Coho releases, sampled Coho encounter CPUE includes reported releases, and WDFW retains Coho-only retained-catch CPUE. \`chrome_ai.benchmark --species coho\` has separate paths for each source and expanding-year test, gated by manual data approval; synthetic tests do not imply approved data/model performance. **2024's sampled-method report is only one year, insufficient by itself for a forward-year sampled-only benchmark**, whereas the estimated-method 2023/2025/2026 reports offer only three annual seasons. Cross-method pooling is prohibited.

Next step, after pulling repository, produce review-only matched-day Oregon/Washington records and tide joins:

~~~bash
git pull --ff-only origin feature/staged-source-ingestion && python -m pytest tests -q && python -m chrome_ai.dual_source_views
~~~

This command creates CSV audit and provisional model views; it **does not fit/retrain** any model. Review source quality, suspicious WDFW 2015/2025 observations, calendar/tides and ODFW report semantics before authorizing a model benchmark.


## NOAA ENSO climate index — NEW review-only source

El Niño / La Niña data **was not in Chrome AI's staged data**; the historic source inventory previously mentioned PDO and regional SST only. The new \`chrome_ai/enso_history.py\` collects two official NOAA CPC seasonal index series, **RONI ERSSTv6** (current operational ENSO index) and **ONI ERSSTv6** (legacy comparison), from:

- https://www.cpc.ncep.noaa.gov/data/indices/RONI.ascii.txt
- https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt

Both extend from **1950 into 2026** and have season, calendar-year and observed Celsius anomaly columns. They are downloaded once and SHA-256 archived, parsed with 12 season/year coverage checks and summarized by completed **prior** calendar years to create **2014–2026 fishery-year research candidates**. For each fishing year, lag1–lag5 is exclusively from the prior calendar year; \`roni_peak_warm_lag2y\` to \`roni_peak_warm_lag5y\` and \`roni_max_warm_2to5y\` represent the specific user hypothesis that strong El Niño ocean regimes may be associated with poor Chinook/Coho returns **2–5 years later**. NOAA's official ENSO *episode* classification requires multiple overlapping seasons; a single warm-index threshold is only a descriptive signal, not a confirmed episode.

The new \`--climate-dir artifacts/climate\` option on \`chrome_ai.dual_source_views\` **verifies original RONI and ONI SHA-256 files and their staged data**, then attaches annual lag candidates by the matching calendar year separately to all three provisional Oregon/Washington Chinook and Coho research tables. **No contemporary ENSO future index is used**. Neither NOAA's historical issue-timestamp series nor original unrevised vintages have been verified; as-of availability remains \`False\`. The ENSO values remain exploratory candidates, are **not** inputs to the current calendar+tide benchmark, and do not constitute a trained model or proven association. RONI and ONI are correlated alternate measures, not independent training examples. See \`docs/ENSO_SALMON_COHORT_HYPOTHESIS.md\` for model evaluation, confounding and source details.

**Next local step after the user encountered \`fatal: Cannot fast-forward to multiple branches\` from \`git pull --ff-only origin feature/staged-source-ingestion\`:** replace pull with a one-ref fetch and separate fast-forward merge. Then run tests, ENSO staging and joint model-view export:

~~~bash
git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.enso_history && python -m chrome_ai.dual_source_views --climate-dir artifacts/climate
~~~

No data is automatically approved and no models train. Await the actual Mac output before claiming completed live import/joins.

## Verified Mac milestone — Oregon/Washington plus ENSO integrated (November 10, 2026)

User's terminal run of `git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.enso_history && python -m chrome_ai.dual_source_views --climate-dir artifacts/climate` succeeded. There were **124 passing local tests**; NOAA CPC RONI and ONI each staged **921 overlapping three-month seasonal index rows over 1950–2026**, and the derived climate candidate table has **13 retrospective fishing-year lag rows (2014–2026)**. Source-specific tide-joined candidate model views now have **742 WDFW retained-CPUE rows**, **275 ODFW estimated encounter rows** (2023, 2025, 2026) and **88 ODFW sampled encounter rows** (2024). **197 calendar dates** matched between the independent state reporting datasets. The NOAA ENSO variables are **candidate-only** for both Chinook and Coho: no source is automatically approved for training and the calendar/tides baseline is unchanged.

Next: inspect `artifacts/model_views/source_year_coverage_review.csv`, `source_model_views_manifest.json` and `matched_dates_cross_agency_audit.csv`. Audit species-specific Chinook/Coho observed coverage, WDFW 2015/2025 anomalies, ODFW November excluded labels and closures/effort before fitting models. Retrospective ENSO vintages do not prove a delayed salmon-return association.

## Confirmed species-level model-view coverage (user's Mac, November 10, 2026)

User ran `python -m chrome_ai.dual_source_views --climate-dir artifacts/climate` successfully with **124 passing tests** and then inspected `artifacts/model_views/source_year_coverage_review.csv`. The following counts are **days with nonmissing CPUE labels** from the review-only output, **not independent fishery-day replicates across agencies**, **not approved training data**, and not proof that catch reporting/retention rules are correct.

| Source | Year | Calendar rows | August rows | Chinook valid labels | Coho valid labels | Coho incomplete/closed days | Days reporting Coho releases |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ODFW estimated | 2023 | 91 | 31 | 67 | 67 | — | 58 |
| ODFW sampled | 2024 | 88 | 31 | 84 | 84 | — | 76 |
| ODFW estimated | 2025 | 92 | 31 | 84 | 84 | — | 78 |
| ODFW estimated | 2026 | 92 | 31 | 84 | 84 | — | 73 |
| WDFW | 2014 | 61 | 31 | 29 | 55 | 6 | — |
| WDFW | 2015 | 61 | 31 | 25 | 53 | 8 | — |
| WDFW | 2016 | 61 | 31 | 50 | 50 | 11 | — |
| WDFW | 2017 | 61 | 31 | 24 | 24 | **37** | — |
| WDFW | 2018 | 61 | 31 | 40 | 41 | 20 | — |
| WDFW | 2019 | 60 | 31 | 53 | 54 | 6 | — |
| WDFW | 2020 | 49 | **22** | 13 | 13 | **36** | — |
| WDFW | 2021 | 61 | 31 | 23 | 53 | 8 | — |
| WDFW | 2022 | 70 | 31 | 33 | 52 | 18 | — |
| WDFW | 2023 | 52 | 31 | 41 | 41 | 11 | — |
| WDFW | 2024 | **25** | **25** | 24 | 24 | 1 | — |
| WDFW | 2025 | 59 | 31 | 33 | 50 | 9 | — |
| WDFW | 2026 | 61 | 31 | 35 | 60 | 1 | — |

**Coverage checkpoints:** WDFW currently has **423 Chinook and 570 Coho valid-label day rows** across 2014–2026, but these span variable coverage and closures. Oregon contributes **319 valid-label day rows per species** across 2023–2026 (235 estimated-method and 84 sampled-method). Do not pool these two states' CPUE definitions or inflate sample size with duplicate calendar dates. Investigate WDFW's anomalous **2017 Coho 37 incomplete/closed days**, **2020 Coho 36 incomplete/closed days with only 22 August dates**, and **2024 25 August dates**. WDFW 2015 and 2025 also already carry separate audit warnings. Check closure schedules, season sampling, report gaps and species denominators against the agency tables before approval.

For Oregon the report shows **24 (2023), 4 (2024), 8 (2025), 8 (2026)** zero-effort days. Their CPUE labels remain missing, not zero. The original CPUE coverage CSV remains local; these counts in the tracker are reproducible output observations from the user's printed run, not independently inspected raw files. NOAA ENSO 1950–2026 RONI/ONI staging plus **13 lagged research climate-year rows** succeeded, but as-of publication vintage remains unverified and no model has been trained.


## WDFW missing August Coho/Chinook QA: executable, review-only report

\`chrome_ai/salmon_quality_audit.py\` now categorizes **every August day from 2014 through 2026**, separately for Chinook and Coho, using original WDFW source-stratum rows and agency retention notes. It distinguishes actual observed **zero retained catch with valid sampling** from (1) dates not listed in the agency report, (2) no sampling/zero effort, (3) species-retention closure or release-only regulation text, and (4) missing or incomplete source catch/stratum data. It verifies the source HTML against \`artifacts/historical/historical_audit.json\` SHA-256 and refuses a mismatched original. It does not assume missing report dates mean fishery closure, and parsing-derived closure flags must be verified against official notices.

Reports created on the user's Mac:
\`artifacts/quality_audit/wdfw_august_date_reasons.csv\` (date-by-date reason and source notes),
\`artifacts/quality_audit/wdfw_august_year_summary.csv\` (year/source/species reason counts),
\`artifacts/quality_audit/wdfw_august_quality_manifest.json\` (review state, hashes, prior warning list). It highlights 2015, 2017, 2020, 2024 and 2025 in the terminal; it never trains or approves any outcomes. Tests cover valid sampled zero, species-specific closure, no sampling, missing dates, checksum mismatch, invalid flags and duplicate records. CI passed **128 tests on Python 3.11 and 3.12** after this addition.

Next one-line command after the user's successful dual-source and NOAA ENSO integration:

~~~bash
git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.salmon_quality_audit
~~~

Await the user's actual local WDFW QA summary to interpret the 2017 Coho 37 invalid-label days, 2020 incomplete August coverage, 2024 25/31 listed August dates, and 2015/2025 WDFW anomalies before any model approvals. The existing Oregon 2023–2026 (363 rows) and NOAA ENSO candidate integrations remain unchanged.


## Source QA follow-up: 2020 singular Comment column and closure/kept conflict

**November 10, 2026 Mac QA:** all 128 tests passed; source-based WDFW August QA showed 2015 25 Chinook/27 Coho observed August days, 2017 24/24, 2020 13/13, 2024 24/24 and 2025 29/29; 2020 source lists **22/31 August days**, 2024 lists **25/31**. The earlier 2017 figure of 37 Coho incomplete/closed rows covered its full report duration, not August alone.

An additional check of the official WDFW Buoy 10 creel page exposed a genuine parsing vulnerability: **the 2020 table labels its regulation notes column \`Comment\` (singular)**, which our prior parser ignored. The 2020 August 27 source row reports **106 Chinook kept** yet has **\`Chinook retention closed\`** in the source note. This is **contradictory/ambiguous source text**, not automatically a proven closure effective date. Current revised staging catches singular \`Comment\`, flags positive kept fish plus closure language as \`chinook_retention_note_conflict\` (or Coho equivalent), excludes the resulting catch observation from model labels, and emits a distinct \`retention_note_conflicts_with_kept_catch\` audit reason for manual check against historical emergency rules. Older staged CSVs must be **reparsed from the verified original source HTML** to benefit; current script offers \`python -m chrome_ai.salmon_quality_audit --refresh-historical\` to accomplish that without stopping at known historical warning exit codes. The 2020 report also identifies **August 14 as its opener**; do not infer pre-opener daily catch from dates not listed. Official preliminary source: https://wdfw.wa.gov/fishing/reports/creel/buoy10.

After regeneration, \`artifacts/model_views\` is stale until \`python -m chrome_ai.dual_source_views --climate-dir artifacts/climate\` regenerates its WDFW labels and the independent Oregon/ENSO research views. **No model training or approval**. Investigate 2024's six unlisted August days and 2015/2025 anomaly source rows next, with original effective regulation dates before any claims.

## Post-reparse WDFW August audit: one 2020 Chinook contradiction isolated

Verified user's Mac terminal run of `python -m pytest tests -q && python -m chrome_ai.salmon_quality_audit --refresh-historical && python -m chrome_ai.dual_source_views --climate-dir artifacts/climate` succeeded: **132 tests passed**; the reparse reported **6 remaining source QA warnings** and generated independent provisional fishery views (**742 WDFW**, **275 ODFW estimated**, **88 ODFW sampled** records; **197 matched Oregon/Washington calendar dates**). No source approved, model fitted, or forecast published. NOAA ENSO lag candidates remain research-only.

**August-only WDFW QA after correcting singular `Comment` field:** 2015 31 dates listed, Chinook 25/Coho 27 observed days, 4 unsampled; 2017 31 listed, 24/24 observed, 7 unsampled; **2020 22/31 listed, Chinook 12/Coho 13 observed, 1 Chinook retention-note conflict, 9 unsampled and 9 unlisted dates**; **2024 25/31 listed, 24/24 observed, 1 unsampled and 6 unlisted dates**; 2025 31/31 listed, 29/29 observed, 2 unsampled. The 2020 Chinook contradiction is now excluded rather than interpreted as ordinary CPUE. Source-note parsing is still not formal confirmation of regulation status. Remaining work: read the six actual `historical_audit.json` warning strings, identify 2020/2024 unlisted August dates and source notes, verify effective official regulations, and reconcile 2015/2025 anomalies. The numbers are local observed report outputs, not independently inspected original raw file content.


## Documented illegal retention is still fish caught — separate biological signal, not legal harvest

The user explicitly emphasized that a fish retained illegally is nonetheless evidence that **a fish was caught**. Chrome AI now preserves both truths from Washington source strata:

1. **Legal retained CPUE** (\`chinook_cpue\`) continues to be missing on genuinely closed Chinook-retention days, rather than treating illegal harvest as legally retained fish.
2. **Reported kept count independent of legal status** (\`chinook_reported_kept_any_status\`) is retained per stratum and aggregated as \`chinook_reported_kept_any_status\` per date. The audit provides \`chinook_reported_kept_any_status_cpue_candidate\` (reported retained fish / all valid sampled anglers), a **research-only catch evidence rate** if source catches and effort are complete. WDFW does not report released fish consistently; therefore, this is **not** true total catch or encounter CPUE.
3. **Explicit illegal-harvest evidence** (\`chinook_illegal_retention_documented\`, \`chinook_documented_illegal_kept\`) records the starred 2018/2019 retained Chinook counts separately and by source date. Documented illegal retained fish count is a **minimum known** count, not an estimate of unreported illegal catches. A closed day with zero reported kept remains missing in the biological catch-rate candidate because releases cannot be observed.
4. An unstarred positive Chinook kept count alongside a closure note is retained in raw catch evidence but remains a **note/legality conflict requiring manual resolution**. Neither that nor the explicitly starred illegal counts are automatically promoted into forecast fitting. Source-specific Coho legal harvest CPUE remains separate, unaffected.
5. \`chrome_ai.dual_source_views\` passes the independently named candidate through the provisional WDFW table and separately into the matched Oregon/Washington **retrospective audit only**; it does not join it into Oregon's target or substitute it for \`chinook_cpue\`. NOAA ENSO lag features and the frozen 2027 experiment remain unaffected.

After code update, rerun WDFW staging from its hashed source snapshot, then the August QA and joint Oregon/Washington view exports. All remain \`approved_for_modeling=False\`. Test any future biological catch/evidence proxy as a separate, explicitly qualified outcome with reporting-bias sensitivity checks and independently held-out years; do not make statistical claims of illegal-catch rates from asterisks alone.


## 2015 source row repaired; 2024 source-version gap still unresolved

The user's \`chrome_ai.wdfw_source_compare --diagnose\` on their Mac confirmed the **2015** original/current Buoy 10 page has one HTML table and 61 dates, but \`parse_wdfw\` rejected a short 5-cell row \`['4', '7', '', '0', 'Private boats.']\` (source row 53). The official WDFW table places this directly after **16-Sep 2015**: \`16-Sep | 1 boat | 10 anglers | no Chinook | 1 Coho | Charters.\` The short row is the **private-boat continuation for September 16**, with 4 boats, 7 anglers, unspecified Chinook kept, and 0 Coho. The original older parser recognized undated **Charters** continuations but not undated **Private boats**; \`staging/0.6\` now recognizes strictly complementary immediately adjacent charter/private boat strata and aggregates their counts/effort before computing date CPUE. Added tests ensure 16-Sep becomes 17 sampled anglers, 1 Coho kept, Coho CPUE 1/17; an unpaired numeric date still rejects, and a missing Chinook count stays missing. **Do not describe the 2015 warning as fixed in the user's local data until their next reparse completes.**

For **2024**, the user's archived and newly downloaded WDFW HTML both had exactly one table containing **August 1–25 only** (25 date rows) and zero rejected rows. The source comparison correctly detected **no change** in locally downloaded parsed data, so 26–31 cannot be recovered from those saved source bytes. **However, a separately indexed version of the official WDFW webpage** at https://wdfw.wa.gov/fishing/reports/creel/buoy10 displays six additional dated records: **Aug 26 (51 boats/151 anglers/23 Chinook/22 Coho), Aug 27 (32/85/16/16), Aug 28–29 (0, closed to salmon angling), Aug 30 (46/120/15/36), Aug 31 (0 anglers)**. Why the two official-source representations differ is unresolved: do **not** insert those numbers into the hashed WDFW source as if the Mac directly downloaded them. \`chrome_ai.wdfw_source_compare\` now explicitly warns about remaining absent 2024 dates after downloading the same incomplete page, and already supports \`--local-html\` for an independently obtained browser-saved *verified official* full HTML. Preserve snapshots and no automatic promotion; once source lineage is verified, separately compare and stage newly verified dates. No retrospective label or 2027 frozen hypothesis is approved.

## First actual retrospective model-scoring pipeline ready — awaiting user's Mac run

Added `chrome_ai/provisional_eval.py` as an isolated research benchmark. It reads the SHA-256-linked WDFW 2014–2026 `artifacts/model_views/model_view_wdfw.csv`, independently hashed August quality-audit dates/manifest, and the hashed historical source and warnings. It requires all inputs to remain **unapproved** and checks sample completeness, effort/catch/CPUE agreement and historical quality reasons. Only plausible observed August *legal retained* CPUE counts (Chinook <=2, Coho <=3) enter the temporary fitting dataset; excluded anomalies and their dates are logged. Illegal-retained Chinook remain in separate research evidence, never silently converted into legal harvest labels. The original `chrome_ai.benchmark` still rejects unapproved sources.

For each species separately, use two predetermined forecast-ahead feature sets (day of August vs. day plus NOAA *predicted* Astoria tide highs/lows/range), and six previously fixed models (training mean, Ridge, depth-2/3 trees, random forest, constrained boosting). Train only on earlier fishing calendar years, hold out successive **whole later years**, and compare on exactly the same fishing dates. No ENSO lags, passage, river/marine same-day observations or 2027 results are training features. All model objects are **temporary in-memory**: no saved deployable model, no published forecasts or change to `approved_for_modeling=False`. The output is retrospectively exploratory and explicitly **not prospective validation**.

Initial synthetic GitHub CI after implementing this runner passed **154 tests on Python 3.11 and 3.12**. User's latest local staging succeeded (**144 previous tests**, 2015 private-boat correction, four source warnings, 742 WDFW + 363 ODFW rows); the new real-data score run remains to be executed on their Mac. Next single command:

~~~bash
git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.provisional_eval
~~~

Output files are `outputs/first_historical_comparison/{year_holdout_metrics.csv,year_holdout_predictions.csv,overall_model_comparison.csv,research_manifest.json}`. See `docs/FIRST_HISTORICAL_MODEL_COMPARISON.md`. After the user returns the actual scores, compare independent-year skill versus the training-mean baseline, examine years that deteriorate, and only then plan further features and a model package. No numerical skill estimates have been observed yet.


## November 2026: quarantined WDFW 2025-08-27 effort anomaly

The WDFW 2025-08-27 source table reports **124 boats, only 5 anglers, 3 retained Chinook and 141 retained Coho**, implying 0.6 Chinook/angler and an implausible 28.2 Coho/angler. Because the same suspect effort denominator affects both species, `chrome_ai.provisional_eval.select_audited_august` now excludes that **specific source date** from both Chinook and Coho research training and evaluation. The original WDFW HTML and staged daily records are **not edited or deleted**; the filter records `excluded_source_anomaly_dates` and a reason in the evaluation manifest. This is a documented data-quality exclusion, not removal of genuinely strong late-August Coho fishing.

The user's matched-day Chinook Ridge sensitivity comparison before committing the exclusion produced MAE **0.10140 with the source observation allowed versus 0.10138 without it**, +0.015% relative improvement. This is retrospective, post-selection, and not a new prospective performance estimate. Re-run dependent exploratory evaluations after updating local code; previously generated outputs and coefficient packages retain their original source-selection version until regenerated. No approved source, WDFW QA source hash, or frozen 2027 prospective experiment is changed.


## November 2026: environment archived; August-day coverage QA required

The user's Mac run `python -m chrome_ai.environment_backfill --start-year 2014 --end-year 2025` reported **all 36 source-year archives** as `staged_needs_review`. NDBC 46243 reported no valid wind-speed observations, while NDBC 46029 had variable valid wave sampling, particularly from 2020 onward. Raw observation totals are **not** day-level coverage. USGS archive printed 365/366 raw rows per year but does not prove availability of all river parameters.

Next: `python -m chrome_ai.environment_day_coverage` verifies the archived source hashes and prints a 31-day August coverage matrix of wind/wave/water-temperature by station and USGS river flow/temperature/turbidity by parameter. It writes `artifacts/environment/august_environment_day_coverage.csv`. Marine measurements are UTC dates and daily aggregates can include observations after a fishing trip; **do not join same-day values into a prospective model**. The output is a source-quality diagnostic only; no data or feature group is approved and 2027 stays frozen. After inspection, construct only strict historical, forecast-timestamp-audited lag features and compare on identical holdout years against the cleaned Chinook Ridge baseline.


## November 2026: first lagged river flow research comparison

The user's live `python -m chrome_ai.environment_day_coverage` ran with **182 tests passed**. USGS Port Westward streamflow (`00060`) had **31 of 31 August daily means in each of 2014–2025**, but daily temperature (`00010`) and turbidity (`63680`) were **0/31** throughout. NOAA 46243 wave height and sea temperature showed 30–31 August dates/year, no valid wind. NOAA 46029 had zero usable August wind records in 2015 and only 11 reported days that August; most other years had 31 days with at least one reading. This is day-level coverage, not complete within-day sampling or historical publication timing.

Created `chrome_ai.river_flow_lag_ablation` to compare the already selected **Chinook Ridge(alpha=10), season+tides** to the identical model with one additional `river_flow_lag3d` feature. It reads only SHA-verified original USGS daily-means, joins date D to date D-3, checks station, parameter, units, duplicate dates, and missingness. It fits matched retrospective holdout years (2016–2025) with training years strictly earlier, scoring both models on the **same** test dates and training pool. The comparison excludes 2026 since this environmental archive currently ends in 2025; its skill scores **must not** be compared directly with the 2016–2026 pooled results. Research outputs and SHA provenance are isolated under `outputs/river_flow_lag3d_ablation/`. Original agency data, previous results, current benchmark and frozen 2027 trial are unchanged.

**Critical limit:** USGS measurements returned from today's archive might have been corrected or published later. A three-day calendar lag does not itself prove the particular values were available when a fishing forecast would have been issued. No observed same-day data enters the experimental feature, but the new model is exploratory and categorically **not approved for production forecasting**.

Next local command, once the code is available: `git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.river_flow_lag_ablation`. Evaluate matched yearly and pooled MAE against unchanged Ridge. Keep the original model if extra flow does not show robust improvement; verify historical as-of publication records before any future promotion.


## November 2026: river-flow ablation interpreted, next ocean test

The user's run of `chrome_ai.river_flow_lag_ablation` passed **186 tests** and compared 244 matched days, held-out 2016–2025: **Ridge MAE 0.09772** versus **Ridge + USGS D-3 flow MAE 0.10105** (**3.412% worse**, despite 6/10 years individually improved). Year-by-year deterioration was concentrated in **2016 (-22.554%)** and **2025 (-23.155%)**, while 2021 (+12.537%) and 2024 (+19.440%) improved; these gains are relative per-year decreases in MAE. Ridge pipeline already applies StandardScaler, so large flow measurement units are not an unscaled-regression problem. **Do not promote D-3 flow.** Retain its record for research and do not tune many lag windows against already viewed holdouts.

Next candidate, fixed before results: **NOAA NDBC station 46243 significant wave height** (daily average meters, **UTC observation date D-3**). In `chrome_ai.wave_height_lag_ablation`, verify original archive hashes, station identity, values, duplicated dates and per-day measurement counts; compare same fixed Ridge model with and without one extra `wave_height_lag3d` feature, on the same training/test rows. 2014–2025 archives only; 2027 untouched. One or more observations per UTC day is not evidence of forecast-time availability or complete within-day coverage; historical archive values may have been updated after the fact. **Research only, no feature authorization.**

Local command: `git fetch origin refs/heads/feature/staged-source-ingestion && git merge --ff-only FETCH_HEAD && python -m pytest tests -q && python -m chrome_ai.wave_height_lag_ablation`.


## November 2026: NOAA 46243 wave height lag rejected

The user's local `python -m chrome_ai.wave_height_lag_ablation` completed with **190 tests passed**. WDFW Chinook retained CPUE, matched retrospective 2016–2025 holdout fishing dates (243 days): fixed calendar+predicted-tides Ridge **MAE 0.09796**, Ridge with NOAA 46243 D-3 UTC daily wave-height mean **MAE 0.10030**, candidate **2.385% worse**, beating Ridge in **3/10** years. One eligible fishing date lacked a matched lagged wave value. Original Ridge was refit on *exactly the same wave-eligible rows* as the candidate. Unlike prior tests ending in 2026, this test ends in 2025 due to current NDBC archive coverage; comparisons require matching years and dates.

**Decision:** reject the D-3 wave feature for the current Chinook benchmark, as with D-3 USGS flow (-3.412%); retain historical experiment outputs and provenance. Avoid repeated ad hoc lag/feature selection on the same holdouts. These exploratory environmental values still lack verified forecast-time publication timestamps.

**Higher priority next:** review the already downloaded 52 FPC adult-fish-passage source-year series (2014–2026), especially the 136 negative source values and their distribution across year/station/species and August. Do not zero-fill negative records, assume downstream predictive relevance of upstream counts, or fit new passage features until validation of missingness, station/stock alignment, and as-of publication timing.


## November 2026: historical FPC August negative source-count review

The user's local inventory aggregate confirms 52 source-year series and **18,660 rows** across 2014–2026, with **136 negative raw count values** total: Bonneville Chinook 30 (August 0); Bonneville Coho 70 (August 2); Willamette Falls Chinook 2 (August 1); Willamette Falls Coho 34 (August 0). Three affected August series: Bonneville Coho 2015 and 2023, Willamette Falls Chinook 2020, each one day. The negatives' biological or administrative meaning is **not determined**; preserve raw source and mark corresponding model counts unavailable pending validation.

FPC's [official adult metadata](https://www.fpc.org/111_sharedfiles/adult_metadatav3.php) says some historical **zero-count days are omitted from its database** (within a known counting season) and says fall Chinook at Bonneville begins **August 1** by run classification. FPC periodically polls upstream sources, but this does not prove exact source availability at historic model issue timestamps. Bonneville is upstream from Buoy 10, so upstream passage counts on a later date must never leak back into a previous Buoy 10 prediction.

Before feature development, run `python -m chrome_ai.passage_august_quality` on SHA-verified archived FPC files. This new read-only audit reports **calendar-listed August days, unlisted dates, explicit reported zeros, positive records, invalid negative source observations, and not-reported rows** independently by site/species/year. It refuses mismatched/malformed source data; preserves every raw value and does **not** zero-fill omitted dates. Results go to `outputs/passage_august_quality/` and have `approved_for_training_or_forecasting=false`. After verifying the August coverage, compare exceptional raw values against independent official datasets and obtain historical vintage/release timing before considering lagged passage features. Current Ridge, sources and frozen 2027 prospective experiment are unchanged.


## November 2026: Bonneville Chinook August passage audit and first candidate

The user's `chrome_ai.passage_august_quality` run passed **194 tests** and SHA-verified all **52 FPC source series**. For Bonneville Chinook (2014–2026), all **403/403 August days** were present with **403 positive adult counts, zero explicit zeros, zero negative raw values and zero not-reported values**. Bonneville Coho: 403 calendar dates, 336 positive, 65 zero, two negative source counts. Willamette Falls Chinook: 384 August dates, 19 unlisted, 349 positive, 34 explicit zeros, one negative. Willamette Falls Coho: 384 dates, 19 unlisted, 89 positive, 295 zeros, no negative. Flagged August source values: 2015-08-03 Bonneville Coho -4; 2020-08-26 Willamette Falls Chinook -3; 2023-08-07 Bonneville Coho -1. No source rows were imputed or approved.

**One predeclared, research-only migration test**: `python -m chrome_ai.bonneville_passage_ablation`. Use fixed `log1p` of *seven complete daily adult Chinook passage counts* from **D-9 to D-3 inclusive** at Bonneville as one extra input to existing WDFW Chinook Ridge (calendar + predicted tides). Days with any unlisted/flagged/missing passage count fail closed and are omitted from BOTH models' training/evaluation, never interpreted as zero. Only prior-year training, 2016–2026 held-out evaluation, same dates/training records for original and augmented models, seasonal climatology on exactly those dates. SHA-verified archived source series and per-year provenance; research artifacts isolated under `outputs/bonneville_passage_ablation/`. No existing model package, historical source, 2027 trial or live forecasts are changed.

**Major interpretive limitations:** Bonneville is *upstream* of Buoy 10; a prior count at the dam describes fish that already passed upstream, not fish remaining near the estuary. Historical FPC records may have been revised and their availability at original forecast issue timestamps has NOT been verified. This experiment can only assess a retrospective association, not establish usable forecasting skill. The candidate is post-selection research and should not be promoted without separately verified as-of vintages and a genuine future prospective evaluation.


## November 2026: Bonneville seven-day prior Chinook migration test rejected

The user's local run of `chrome_ai.bonneville_passage_ablation` passed **199 tests**. Historical fixed research feature: log1p(sum of reported adult Bonneville Chinook counts from D-9 through D-3) with strict complete-seven-day windows; matched WDFW sampled Chinook retained catch per angler and NOAA predicted tides across 11 held-out calendar years (2016–2026), **275 fishing dates**, zero incomplete windows. **Original Ridge MAE 0.10138**, **Ridge plus prior Bonneville passage MAE 0.10371** (2.292% worse), **matched ±5-day seasonal MAE 0.11163**. Passage candidate improved only **3/11** held-out years. No training or published model upgraded. Historic FPC publication/revision availability remains unverified, and Bonneville dam is upstream of Buoy 10; passed fish are not a direct count of fish still in the estuary.

**Decision:** reject this additional passage feature from existing Chinook Ridge; stop ad hoc feature/lag searches on the same repeatedly inspected historical holdout years. Current benchmark and frozen 2027 prospective design stay unchanged. The next important scientific step is **WDFW lawful retention opportunity and source classification completeness** rather than another post-hoc predictor ablation, especially unresolved 2015 WDFW flags. The existing `artifacts/quality_audit/wdfw_august_date_reasons.csv` contains source notes, species-specific reasons and recorded legal-CPUE flags. Review before selecting any new modeling experiment. ODFW independent sampled vs estimated reports must remain separate outcome types and cannot be silently pooled.


## November 2026: independently verified 2015 Buoy 10 Chinook closure

The user's 2015 WDFW day-reason output showed **August 13, 24, and 28** as no sampling; **August 29** as no effort in windy weather with the source note "All Chinook must be released through Sept. 30"; **August 30–31** as `missing_retained_catch_in_source` for Chinook, despite `observed_retained_cpue` for Coho. No retained-Chinook target is populated for August 29–31, so the existing retrospective Ridge evaluation excluded those dates already.

**Independent government confirmation:** The original [ODFW joint Aug 27 fact sheet](https://www.dfw.state.or.us/fish/OSCRP/CRM/FS/15/15_08_27_f5.pdf), [ODFW September commission adopted-rule summary](https://www.dfw.state.or.us/agency/commission/minutes/15/09_september/index.asp) and [WDFW/Oregon joint 2007–2016 retrospective](https://wdfw.wa.gov/sites/default/files/publications/01830/wdfw01830.pdf) all specify that **2015 Buoy 10 Chinook retention was prohibited from August 29 through September 30**, with hatchery Coho retention still open. **August 24–28** allowed only marked Chinook, and **August 28** must remain an eligible legally retained sample if sampling otherwise valid.

The QA classification in `chrome_ai/salmon_quality_audit.py` has been corrected to `official_2015_chinook_retention_closed` for August **29, 30 and 31**, overriding 'missing count' or 'no effort' *as the Chinook legal-retention reason*. A populated legal retained-Chinook CPUE on those dates now fails closed. Species-specific Coho status stays independent and Coho August 30–31 retains valid sampled CPUE. Regression tests cover that specific corner case and a contrary bad source observation. This is **label reason and metadata repair**, not invented fish or a new model fit. The staged WDFW source rows, original QA flags, dates and 2027 prospective experiment remain unmodified.

After the user pulls the branch, run tests followed by `python -m chrome_ai.salmon_quality_audit` to regenerate its SHA manifest and summary, inspect three verified closure days, then regenerate any downstream SHA-linked review-only model views and historical metrics before claiming byte-identical evaluations. The label selection was already excluding all three dates, but after audit manifest changes research tooling should not consume a stale hash. This correction applies only to documented 2015 and previously verified 2020 rules, NOT all ambiguous historical dates.


## November 11, 2026: post-2015-QA source refresh verified on Mac

Following the independently verified 2015 Chinook retention-closure correction (Aug 29–31), the user ran `python -m pytest tests -q` (**201 tests passed**) and regenerated `chrome_ai.salmon_quality_audit` successfully. The 2015 WDFW August summary still lists **25 observed legal retained-Chinook CPUE days**, **27 observed Coho CPUE days**, and **three independently verified Chinook closure days**. The source and stored catch values were unchanged.

The user then ran, successfully and in dependency order, `chrome_ai.provisional_eval`, `chrome_ai.yearly_diagnostics`, `chrome_ai.seasonal_climatology`, `chrome_ai.year_block_robustness`, `chrome_ai.research_model_package`, and `chrome_ai.sunrise_ridge_ablation`. The refreshed SHA-linked research artifacts **reproduced the prior model scores** rather than introducing new labels: WDFW Chinook Ridge(alpha=10), August calendar + NOAA predicted tides, 275 held-out day predictions across 11 years, **MAE 0.1014** vs seasonal **0.1116**, **+9.18%** seasonal-relative skill (9/11 years better). Coho seasonal ±5-day climatology **MAE 0.1586**; depth-2 season tree **MAE 0.1585**, only **+0.10%**, not meaningful. Versioned research package includes **328 audited Chinook historical samples** and **344 Coho samples** from 13 years; the 2025-08-27 source-wide anomaly remains excluded in the audited selector. Sunrise candidate still reduced Ridge performance (0.1021 and 0.1019 vs 0.1014). Source approval remains false, no production forecasts, 2027 prospective experiments untouched.

**Next priority** is source completeness/traceability rather than more exploratory ablations: WDFW Aug 26–31 2024 missing from the verified downloaded official table; require independently verifiable original archive/HTML before changing these six date labels, and investigate remaining WDFW source anomalies. Also distinguish season-specific lawful retention from fishing-quality outcomes in any independent Oregon verification. Research historical model selection is repeatedly inspected and cannot substitute for a pristine 2027 forward trial.


## Bounded final data-cleaning plan: no indefinite archaeology (Nov 11, 2026)

**Stop after two focused verification passes.** No new environmental, migration or sunrise feature ablations against repeatedly inspected 2016–2026 outcomes. Keep the frozen 2027 prospective design unchanged.

1. **2024 WDFW six-date recovery only.** The currently indexed [official WDFW Buoy 10 creel report](https://wdfw.wa.gov/fishing/reports/creel/buoy10) now visibly includes Aug 26 (51 boats, 151 anglers, 23 Chinook, 22 Coho), Aug 27 (32, 85, 16, 16), Aug 28–29 (closed to salmon angling; 0 anglers), Aug 30 (46, 120, 15, 36), Aug 31 (0 anglers; no sample). This is **three potentially usable WDFW CPUE fishing days**, not six. Search-indexed text is NOT yet a verified primary HTML snapshot, and the prior automated WDFW download/parser returned none of these six dates. FIRST run `python -m chrome_ai.wdfw_source_compare --diagnose` on the already downloaded `artifacts/wdfw_revision_review/wdfw_buoy10_fresh.html` to distinguish dates present in raw secondary tables vs data genuinely omitted from downloaded bytes. If verified source HTML can be saved in browser and SHA-audited, reconcile original/source-strata counts and stage only verified rows, never merge ODFW values into the WDFW target. If primary byte source cannot be recovered in this pass, leave dates missing with a documented limitation, NOT reconstructed from indexed snippets.
2. **Final QA gate.** Maintain 2015 Aug 29–31 closure, official 2020 season/closure dates, WDFW 2025-08-27 effort anomaly quarantined for both species, and missing/no-sample/closure exclusion. Verify species-specific CPUE denominators and source-provenance. Repair only demonstrated source or classification errors; do not “fix” to make scores better.
3. **Freeze.** Regenerate source-linked QA, source-specific model views and affected retrospective metrics only after a verified source change; compare outcomes with existing benchmark. Save hashes, test results, research package and a short unresolved-issues register. Define done as all historical August source dates either verified valid, explicitly excluded, or documented unresolved; successful tests and reproducible scores. **Unresolved is an acceptable final state.** No source automatically becomes training-approved; 2027 remains prospective.

After the two passes, stop even if remaining historical source ambiguities cannot be resolved from verifiable primary records.
