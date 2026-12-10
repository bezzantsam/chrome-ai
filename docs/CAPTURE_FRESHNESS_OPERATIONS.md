# Private source archive freshness

This change updates the private read-only portfolio health report. It compares
each configured source family's latest archive acceptance timestamp to the UTC
report clock. It reports missing, future, stale and current timestamps and
includes warnings in the existing private report; it does not change captures,
observations, source promotion, forecasts or models.

The existing archive schedule is daily in August and September and weekly in
other months. A capture older than three days is stale during the daily season,
except on August 1–3, when the previous weekly cadence has a transition grace
period. In the weekly season and transition, the threshold is sixteen days.
The exact threshold is inclusive. A timestamp in the future is an anomaly, not
fresh evidence. The private health workflow currently runs weekly; a daily
archive is therefore not checked daily by this report.

These thresholds are operational warnings, not service guarantees. Acceptance
recency says nothing about whether the captured payload has recent observations,
or whether any observation was available before a forecast cutoff or approved
for model use. Missing values must never become zero. The status is not a
prediction, an accuracy claim, or permission to use data in the frozen 2027
experiment. A successful workflow and an accepted raw capture do not establish
model eligibility.

## Validation

```sh
python -m pytest -q tests/test_portfolio_health.py \
  tests/test_wdfw_prospective_eval.py tests/test_cloud_source_archive.py
```

Independent QA reviewed the identical health-module and test blobs in local
`a8180f02f2fba558a5da2871d708566f8e3f049e`, including date boundaries,
future timestamps, warning propagation and SELECT-only behavior. See the
private report `release-qa/20261117-chrome-a8180f/REPORT-20261117-1451-PST.md`.
The review used synthetic offline data; no cloud scheduler or live database
was exercised.

The main-branch workflow checks out a separately pinned immutable revision.
This branch alone does not activate the change. Review the companion workflow
pin update against main, then integrate it only through the normal release
process; no schedule, model, source list or write permissions need to change.
