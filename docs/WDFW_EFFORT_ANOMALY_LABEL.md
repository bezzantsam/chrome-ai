# WDFW 2025-08-27 effort anomaly label

WDFW's Buoy 10 table for 2025-08-27 reports 124 boats, 5 anglers, 3 Chinook kept, and 141 Coho kept. The staged retained rates are 0.6 Chinook per sampled angler and 28.2 Coho per sampled angler. The same 5-angler denominator is why both species are excluded from research fitting. `chrome_ai.provisional_eval.QUARANTINED_SOURCE_DATES` already drops that date. The August quality audit previously still called both species `observed_retained_cpue`.

## What changed

`audit_august` now assigns `inconsistent_cross_species_sample_effort` when that reviewed date would otherwise have been cleared as an observation. The staged CPUE, kept counts, and source row stay in the audit table. They are not replaced with zero and the row is not deleted. The day is not counted as an observed August day.

`select_audited_august` accepts that reason on the quarantined date and still excludes the date. The same reason on any other date is rejected. The older quality files, which still say `observed_retained_cpue` for this date, keep the previous exclusion path. The selector records those dates in `legacy_observed_label_on_quarantine_dates` and does not rewrite the quality file.

## What was not done

The pinned files under `artifacts/quality_audit/` were not regenerated. A fresh audit would change `wdfw_august_date_reasons.csv`, its SHA-256, and the quality manifest. That re-audit is a separate, deliberate step. It does not approve modeling, does not refit `chinook-wdfw-ridge-2014-2026-shadow-v1`, and does not change the frozen issuance.

An in-memory rerun of `audit_august` on the local staged strata and daily aggregate is recorded in `research_results/effort_anomaly_label_check.json`. Before this change the auditor reproduced all 806 pinned August reason cells (403 dates, two species). After this change the only reason cells that differ are Chinook and Coho on 2025-08-27. Their staged rates stay 0.6 and 28.2. The 2025 year summary moves from 29 observed days to 28 observed days plus 1 source-effort anomaly day for each species. Parent artifact SHA-256 values were unchanged, including the frozen model `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd`.
