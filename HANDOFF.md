# Chrome.ai research pipeline integration handoff

## 2026-11-17 sustained-operations continuation

Final implementation candidate: local `a8180f02f2fba558a5da2871d708566f8e3f049e`,
published remote `40e4d040b078600dcec2ff6621298feb72fa6cfd`, identical tree
`878aea7d299ba1d71e241ad753a395a2456e84b8`. The two commit identities differ
because the connector created a descendant of the published branch; their Git
trees were verified equal. Independent 05 review of the operations changes
**passed its exercised synthetic offline scope**: 28 existing changed-area
tests plus seasonal and future timestamp boundaries, warning propagation,
private POSIX modes, no-overwrite, content verification and injected failures.
Failed copies leave a private partial directory and cannot be retried at the
same destination. Real ACLs, restore, offsite durability and scheduler changes
were not validated. Report:
`/Users/sambezzant/release-qa/20261117-chrome-a8180f/REPORT-20261117-1451-PST.md`.
This paragraph is a documentation-only successor.

Full suite on that exact implementation tree, with the command below and no
network, returned **570 passed, 2 failed**; the two unchanged failures are the
historical bundle identity assertions. Log: `/private/tmp/chrome-20261117-final-suite.log`.
To verify those assertions at their actual historical scope, the same unmodified
acceptance tests were copied to a separate detached worktree at historical
commit `bd36ee86daa6db1850781822818b7529b801d35d` and both passed. No expected
value was changed. 05 independently reviewed the exact published `f8d77db`:
`/Users/sambezzant/release-qa/20261117-chrome-f8d77/REPORT-20261117-1441-PST.md`.
It found 68 acceptance cases plus seven changed-behavior tests passed and
supports a **separate bounded offline checkpoint**, not retrospective pin
approval, live readiness or predictive performance. Its P2 smoke finding was
subsequently closed only for the exercised mocked paths at `4580346`, per the
separate QA report below. The complete candidate still fails the historical
assertions when the entire suite is run on its changed working bundle.

```sh
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m pytest -q -p no:cacheprovider
```

Current candidate: use `git rev-parse HEAD` and `git rev-parse HEAD^{tree}`. The
latest separate QA report is `/Users/sambezzant/release-qa/20261117-chrome-4580346/REPORT-20261117-1431-PST.md`.
It independently closed the exercised HTTP error-body read/write finding on
`4580346b53db9f8fa5116dc7a310ef6eb8ded536`, with 68 other acceptance checks
passing and two historical pin assertions failing. The older reviewed bundle
blob `4538e7a3455d4ad8747fc1e5f5fa60ccc33fdf24` and current blob
`a477412a32ca2a8dda77d0cb86b556d48f79b3f5` differ; the historical commit is
an ancestor, and the binding blob is unchanged. The difference includes CO-OPS
local-day request windows and USGS year and malformed-response handling. The
old review remains valid for its original commit, not automatically for this
bundle. 05 was asked for a separate evidence-based acceptance of the changed
bundle; do not change historical assertions or call the two failures passing.

Cloud is not wholly blocked: on main, the Nov 16 source archive run
`43974563699` successfully captured four official source families with zero
approved observations and no forecast changes; Nov 15 backup `43762861652`
verified nine app tables, seven captures and 31 original forecasts; Nov 13
restore drill `43502864323` verified a disposable restore. GitHub artifacts
expire after 90 days; this is not a full PostgreSQL/PITR restore. Nov 17 shadow
run `44148126938` passed read-only preflight and skipped issuance; Nov 13 WDFW
evaluation `43382742042` passed preflight with no eligible forecast vintages
or approved scoring rows and skipped scoring. Nov 14 alert run `43647460890`
checked workflow recency; its alert-delivery path did not execute. A successful
workflow does not establish fresh, eligible observations or predictive skill.

New **unactivated** candidate operational changes: `portfolio_health` marks
missing, future and stale capture timestamps separately; daily-season recency
uses three days after a three-day August transition, versus sixteen days in the
weekly season. It is capture-age monitoring, not observation or model-input
eligibility. The main workflow pins an older revision, so this change is not
running in the cloud until a reviewed workflow revision is integrated. The
local retention helper can preserve an existing downloaded backup without DB
access or overwrites; its result explicitly does not certify independent
durability. A failed copy may leave a private partial directory for inspection.

```sh
python -m chrome_ai.retain_private_backup --source /PRIVATE/VERIFIED-BACKUP \
  --destination /EXISTING/PRIVATE/VOLUME/NEW-UNUSED-BACKUP-DIR
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m pytest -q -p no:cacheprovider \
  tests/test_portfolio_health.py tests/test_private_cloud_backup.py tests/test_research_capture_safety.py \
  tests/test_retained_rehearsal.py tests/test_estuary_live_capture_bounds.py
```

An operator must choose and verify a separate durable private destination and
its retention policy. The helper alone does not supply offsite storage, a full
database restore, backup automation, or a retention guarantee. Do not publish
the backup, captures, private dashboard or forecasts.

The existing private `bezzantsam/chrome-ai-web` main was reconstructed as tree
`03dffc54bb5ccf4b16cc917567275f391e22ff92` in
`/Users/sambezzant/chrome-ai-worktrees/web-research-preview`. Its existing
exporter produced a one-commit local public-review tree
`297becd43b2a18be795a5aeadfa2df47de6c946b` at
`/Users/sambezzant/chrome-ai-worktrees/chrome-ai-web-public-preview`. The
export and independent tree/history scan passed; production data validation
confirmed `APPROVED_RELEASE=null` and did not open a candidate. These offline
checks used supplemental non-lockfile dependencies, not a production build.
Private candidate fingerprint markers were unavailable, so the clean export
has NOT completed the required real-candidate marker scan. Nothing was deployed
or published. Follow that repository's `docs/PUBLIC-EXPORT.md`: obtain a
network-enabled Node environment for `npm ci` and `npm run check`, rerun the
export and independent scanner on the authorized private machine with the
actual candidate markers, obtain independent review and the required principal
approval, and only then create/deploy the clean export. The preview has no
approved data or unvalidated forecasts.

Status: **inputs not ready; independent review of the integration is outstanding**. This branch is a research-only candidate, not a forecast, deployment, model-accuracy result, or permission to train. Worktree: `/Users/sambezzant/chrome-ai-worktrees/research-pipeline-integration`; branch: `codex/research-pipeline-integration-20261117`. Implementation commit: `bc1b68fb8c50b53c616dcdb01f359c0dd550cfba`. This file is committed on top; use `git rev-parse HEAD` for the complete candidate.

## Integration and contracts

The candidate starts at `0cb85d7`, which already contains the repaired vintage selector, input bundle, source binding, readiness repair and independent acceptance through PRs #41–#46. Do not add those overlapping stacks again. It incorporates the focused estuary repair `c82358a` and its independent acceptance (`f764365`, `fa6745d`), plus the vintage repair acceptance (`d7ec032`, `ffe97b8`); the original independent review evidence and historical ledgers were preserved. See `git log` for the resulting cherry-pick commits. The repaired vintage selector itself was already in the base.

The owned fix corrects the CO-OPS live-capture URL: the archived snapshot's fixed November 15, 2026 limit previously rejected a later *completed* day, and GMT date-only endpoints failed to span a full Pacific day. Capture now requests the full local window expressed in UTC, handles both DST transitions, and refuses future/incomplete windows using the capture clock. The historical archive's `data_url` and its fixed capture boundary remain fixed. The focused tests use controlled, synthetic clocks and source fixtures; they do not demonstrate live NOAA availability. `tests/independent_vintage_repair_acceptance/__init__.py` prevents pytest's duplicate test module name from breaking suite collection.

No feature has been removed or zero-filled. Preserve station, parameter, statistic, units, source-byte identity and capture-seal checks; seven complete Pacific days and availability by the issue cutoff are mandatory. No newly retrieved historical body proves availability before its actual capture. WDFW and ODFW targets, river/estuary/offshore sensors, and distinct turbidity statistics remain separate. The existing fixed baseline and historical evaluation artifacts were not modified. The fixed-ridge SHA-256 checked during integration was `7450d0115e4e2209c30e288045fc78ff766644e89b33cde048b211a97f077cdd` and the preserved feature-table SHA-256 was `0e235610a1450257d889a2d1d36ae786a38f9ddea52d1f4524cdb9d685bc4821`.

## Validation

With `/private/tmp/chrome-ai-integration-venv/bin/python`, `PYTHONDONTWRITEBYTECODE=1` and pytest cache disabled, the full suite on the integrated implementation produced **542 passed, 2 failed** (1,788 warnings). Both failures are the unchanged independent tests `test_reviewed_sha_is_the_pinned_checkpoint` and `test_source_binding_module_is_the_pinned_commit`: they require the working input-bundle blob to equal the earlier independently reviewed `4538e7a3455d4ad8747fc1e5f5fa60ccc33fdf24`; this implementation has `bf0c6144d70d7a4c1aa072c2d57123f596983923`. These are legitimate review-boundary failures, not evidence of a parser failure. The original reviewer pins and assertions were not rewritten; obtain fresh independent review of the new diff before accepting a new checkpoint. Before the new capture fix, the integrated stack passed **539 tests**, and the four independent acceptance groups passed **78 tests**. The new capture-bound and neighboring focused pipeline tests passed **38**. Synthetic fixture/test success does not establish predictive utility.

Run the exact full-suite command from this worktree:

```bash
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m pytest tests -q -ra -p no:cacheprovider
```

The logs from this session are `/private/tmp/chrome-ai-research-full-before-commit.log` and `/private/tmp/chrome-ai-research-focused.log`. If the private temporary environment no longer exists, create a separate venv and install `requirements-research.txt`; formal reproducibility requires a locked environment, since that requirements file specifies ranges.

## Real-data replay and representative output

The following uses the existing CLI, an isolated scratch staging directory and the already sealed **real USGS capture**, without modifying the original. Run from this worktree:

```bash
scratch_dir=$(mktemp -d /private/tmp/chrome-ai-replay.XXXXXX)
mkdir -p "$scratch_dir/staging/captures"
cp -R /Users/sambezzant/chrome-ai-worktrees/environment-vintage-snapshots/artifacts/environment_vintage_snapshots/captures/d0dfc99c97f29eb767fca9a1f106ebdc31ad14cc3786232a0bd94e23eb1c5beb "$scratch_dir/staging/captures/"
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m chrome_ai.environment_input_bundle replay \
  --target 2026-11-15 --cutoff 2026-11-08T16:00:00+00:00 \
  --staging "$scratch_dir/staging" --output "$scratch_dir/runs" \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --estuary-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --pinned-dir /Users/sambezzant/chrome-ai/artifacts/environment \
  --label integrated-candidate
```

Inspect the resulting `runs/<run-id>/manifest.json` and companion files. On the integrated implementation the existing copy is `/private/tmp/chrome-ai-research-rehearsal-NM19uT/candidate-runs/ff89a9a39bea066e4c7a0fdc9374057f6619e447a1b78ec5b47d9a6a7a732ddf/manifest.json`. Representative result: `inputs_not_ready`, target 2026-11-15, cutoff 2026-11-08 16:00 UTC, window November 1–7, **0/13 usable**. USGS-14246900 discharge `00060`/daily mean `00003` has `value: null`, units `cubic_feet_per_second`, reason `response_completed_after_cutoff`; actual response and archive times were November 15, after the historical cutoff. The CO-OPS corrected daily table has no capture seal. The other 12 non-estuary series are unavailable at cutoff. The real source body hash is `6ec2b6604de12519c0d108864977ad2038fa95212d1cba05911b7512c498366b`. This is a historical replay, not a current observation.

A separate bounded real-source attempt for target 2026-11-24 and window November 10–16, with one attempt, four-second timeouts, a one-second interval and a 2 MB limit, occurred **before the capture URL fix**. USGS and NDBC DNS lookups failed in this environment; CO-OPS was blocked by the now-repaired stale bound. The subsequent offline replay had 0/13 usable. Its capture and replay manifests remain under `/private/tmp/chrome-ai-current-rehearsal-1y7dYd/`. No NOAA live request was verified after the fix. No paid API was called.

## Exact blockers and resume steps

1. Have an independent reviewer assess commit `bc1b68f` against `0cb85d7`, including the original estuary/vintage repair ancestry and the new CO-OPS request interval, and issue a new acceptance/checkpoint without changing historical review claims. The two original pin assertions intentionally fail on the modified working bundle.
2. From an environment with DNS access to the official free sources, follow `docs/ENVIRONMENT_INPUT_REHEARSAL.md` and `docs/ENVIRONMENT_SOURCE_BINDING.md` to run one appropriately bounded capture using the real current clock. Use a fresh staging/output directory, a target whose issue day is the current Pacific date, and replay with a real cutoff later than sealed capture completion on that same issue day. Do not backdate either clock. Verify source identity, units, complete days, QC, timestamps and the individual reason codes. No assumption is made that the sources supply every required measurement.
3. Required coverage is six USGS-14246900 series: discharge `00060/00003`, water temperature `00010/00003`, and turbidity `63680` statistics `00001`, `00002`, `00003`, `00008`; Astoria CO-OPS 9439040 E1 water temperature; and NDBC 46029 and 46243 each for WTMP, WSPD and WVHT. A fresh valid seal, complete observations and local availability at or before the relevant cutoff are needed for each. The current replay's corrected CO-OPS daily table alone is not such a seal. If any source is missing or fails QC, retain `inputs_not_ready`; do not omit it or substitute a different domain.
4. Only if all inputs are eligible, consult the existing baseline/evaluation documentation and actual authorization before any approved research evaluation; do not change approval flags. Report predictive metrics only for an evaluation actually run, with target and period. None was run here because input eligibility failed; no model-inference, training or public-forecast approval was granted.

## Continuation check — 2026-11-17 20:11 UTC

A new DNS check from the integration environment returned `gaierror` for all three required official hosts: `api.waterdata.usgs.gov`, `api.tidesandcurrents.noaa.gov`, and `www.ndbc.noaa.gov`. No new source body was obtained, so the prior eligibility result remains a historical replay; DNS failure is not evidence that the agencies lack the observations. Once connectivity is restored, follow the bounded capture procedure above with the actual clocks and inspect the resulting seals before replaying.

The documented replay was independently repeated from a fresh scratch copy of the real sealed capture and again returned 0/13 usable. The focused capture, bundle, and source-binding tests were rerun: 38 passed. Both historical checkpoint tests were rerun separately and still failed on the old bundle-blob pin, as described above. The prior full-suite result applies to implementation `bc1b68f`; this continuation changes documentation only. A full diff against `0cb85d7` also reports trailing whitespace in the preserved historical `research_results/independent_environment_review/pytest_runxfail.txt`; its SHA-256 matches the original independent-review branch, and the later implementation/handoff diff passes `git diff --check`. Do not rewrite the historical log to remove it.

## 02 Chrome.ai candidate — source outcomes and capture hardening

Implementation commit `1690a502c1c155cb20259e9dbe467f93d25d60a7`; the final local candidate includes the documentation commit after it. The machine-readable file `docs/qa/research-input-outcomes-20261117.json` records all 13 requested identities, units, timezone, historical and later attempt decisions, selector reasons, candidate provenance, and capture outcomes. Its SHA-256 is `0c6bf8585f48004259a23605e005f175d8299a496e22a75f2edca82fc10d776a`. Regenerate it from the original manifests:

```bash
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python scripts/research_input_outcomes.py \
  --historical /private/tmp/chrome-ai-research-rehearsal-NM19uT/candidate-runs/ff89a9a39bea066e4c7a0fdc9374057f6619e447a1b78ec5b47d9a6a7a732ddf/manifest.json \
  --current-capture /private/tmp/chrome-ai-current-rehearsal-1y7dYd/capture-runs/2fa2820636d359c5322cd613af5a69b0d52d8c157281511c846da3d6767f74cd/manifest.json
```

The historical input manifest SHA-256 is `05fe1f2918b654de17eb92b51c7ebd8a1598240e17f4acfcfdc5f269a978fad1`; rerunning the actual candidate produced that exact hash under `/private/tmp/chrome-ai-02-candidate.zWPmgp/runs/ff89a9a39bea066e4c7a0fdc9374057f6619e447a1b78ec5b47d9a6a7a732ddf/manifest.json`. The earlier current-capture manifest hash is `42725acb084131b304e1e746f18e02c858379d68dd9b9c2119c383adf5f0199f`. These represent different targets and cutoffs; do not merge them or infer 13 source data absences from a DNS failure. The prior current capture encountered 12 missing non-estuary inputs and an unsealed estuary dependency; the historical replay had 12 unavailable-at-cutoff non-estuary inputs plus an unsealed estuary dependency. In both cases the CO-OPS selector's underlying reason is also recorded. These attempts did not receive a malformed HTTP body; malformed-response behavior below was verified offline.

The capture layer now rejects HTTP redirects rather than attributing a redirected response to the original allowlisted URL. Official HTTPS, certificate and hostname checks remain in force; an agency redirect is a visible failure for review, not silently followed. A malformed USGS JSON top-level shape is now `usgs_malformed_feature_collection` and no longer aborts attempts for the remaining series; a structurally valid empty FeatureCollection remains `usgs_capture_has_no_dated_rows`. Tests use a retained USGS body and synthetic mutations/clocks, not fabricated observations.

A separate **synthetic-clock diagnostic** replayed the existing real NDBC realtime2 bodies into isolated scratch storage for the November 8–14 window. It marked five of six buoy series usable under the synthetic test clock and kept station 46243 `WSPD` null as `absent_series` for all seven days. The input bodies' original SHA-256 values were `2827ce1a403f88c4c44a9ef17ab2493aa6d91bcb87fa0d4652a753025d153358` (46029) and `8365f759068ab0252a4548d1c90151c1c933076e7a1fe6a98a895784fb0bd278` (46243); diagnostic manifest SHA-256 is `9f03949b0c906fb83f908f0a5c3578e46c70054eac708d185dcc1376436a599e`. This is a parser and missingness check, **not** evidence that all requested values were available by any historical cutoff. It has only the six diagnostic requests, not the 13-series readiness contract.

The complete test run on the implementation reported **546 passed, 2 failed**, with the same two unmodified independent blob-pin tests failing because they pin the earlier bundle. Log: `/private/tmp/chrome-ai-02-full.log`. The focused repair tests passed 4. These results do not establish model skill or independent acceptance of this candidate.

### Private live-source smoke for 06 Environment

The source-side [CO-OPS API documentation](https://api.tidesandcurrents.noaa.gov/api/prod/) specifies `yyyyMMdd HH:mm` begin/end times, GMT, metric Celsius, and hourly `water_temperature`, consistent with the repaired request's syntax and 7-day span. DST-boundary checks pass offline. A live response from the repaired URL was not obtained: the last local DNS check could not resolve the three official hosts; a later GitHub DNS lookup also failed, and the web-access tool could read NOAA documentation but could not fetch the data API URL. No claim is made that the repaired query succeeds live. No 06 Environment thread was present in the available thread list; **route this DNS/TLS runtime blocker to 06** rather than repeating the same requests.

In a permitted environment with working DNS and the existing research venv, from the worktree run the following once. It requests each planned official URL at most once, verifies TLS certificates and hostnames, refuses redirects, caps bytes and time, stops after a shared DNS failure, and writes raw responses and an outcome manifest into a new `0700` directory with `0600` files. HTTP error bodies, when present and within the cap, are retained privately. It does not create eligibility seals or run a model.

```bash
umask 077
smoke_parent=$(mktemp -d /private/tmp/chrome-ai-smoke.XXXXXX)
smoke_target=$(PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -c 'from datetime import datetime, timezone, timedelta; from chrome_ai.environment_feature_table import pacific_calendar_date; print((pacific_calendar_date(datetime.now(timezone.utc))+timedelta(days=7)).isoformat())')
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. /private/tmp/chrome-ai-integration-venv/bin/python scripts/research_source_smoke.py \
  --target "$smoke_target" --output "$smoke_parent/raw" --timeout 4 --max-bytes 2000000 --min-interval 1
```

Inspect `$smoke_parent/raw/manifest.json`, raw file SHA-256 values and provider response shapes. If the raw smoke shows valid sources, run the existing bounded `environment_input_bundle capture` and then `replay` with real clocks on the same Pacific issue day as described above; the smoke's raw files themselves are **not** vintage seals. Missing fields, sentinel-only series, source errors and cutoffs still fail closed. 05 QA should review `1690a50` and its ancestry, the final branch tree, both input manifest hashes, the retained raw fixture mutations and the unchanged historical pin assertions; do not repin them as a substitute for independent review.

### Publication identity and review scope

The GitHub connector published local candidate `4e7e4d7fba9b2cb5ab43bcbd9cc89928ad31760b` as remote commit `7b1dced70609a859562f03bdf62179b0af292d1c` on `codex/research-pipeline-integration-20261117`. Both had identical Git tree `707251e1829007fa011a585a00edb201d0a18249`; the connector commit is a single tree-equivalent commit based on `0cb85d7`, so its commit identity and intermediate ancestry differ from the local cherry-pick history. This handoff update follows that pair; compare the current remote and local `^{tree}` before QA. Never assume matching trees imply independent acceptance. The full suite on local `4e7e4d7` repeated the same result: 546 passed and the two original pin failures (`/private/tmp/chrome-ai-02-final-full.log`).

## 02 retained-source collection-to-bundle rehearsal — 2026-11-17

**Status: offline-only, inputs not ready, awaiting new independent QA.** Code commit exercised: `47a85b8929df0947e05c83b894622079af1a9cc8`, tree `881f0d370602cff7a03e5f3bc87495fc031778c6`. This section is committed after that code. The later 05 review `/Users/sambezzant/release-qa/20261117-followup/CHROME-REPORT-20261117-1322.md` applies to `9798db4`, not this changed candidate. The current 06 handoff `/Users/sambezzant/environment-qa/20261117/HANDOFF.md` establishes an offline execution path only; it explicitly reports no supported network-enabled runtime. We did not retry known-denied requests or bypass managed policy. A live source capture, TLS handshake, and prospective input readiness remain unverified.

Run the new rehearsal from this worktree with a **new, private, nonexistent output directory** and the explicitly dated retained files still present:

```sh
umask 077
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. /private/tmp/chrome-ai-integration-venv/bin/python scripts/rehearse_retained_inputs.py \
  --recovery-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/environment_recovery \
  --estuary-dir /Users/sambezzant/chrome-ai-worktrees/source-coverage-matrix/artifacts/estuary_temperature \
  --output /Users/sambezzant/chrome-ai-private/research-rehearsals/NEW-UNUSED-DIRECTORY
```

It checks the original URL, source identity, HTTP status, sidecar hash/length and retrieval timestamp; copies nine retained bodies and their unchanged sidecars to private storage; normalizes applicable sources; and records new archive times from the real current clock. It runs the existing 13-series bundle after archive completion. Every run selects its current Pacific issue day and will have a different cutoff, archive times and content hashes; it must not reuse or backdate another run's capture seals. Source SHA-256 values do not prove remote authenticity or historical availability. The manifest records source/sidecar hashes, source URL, timestamp meaning, seal IDs/hashes, derived-input hashes, code commit/tree, bundle hash, and each series outcome. Historical response data and cutoffs are never relabeled live or prospectively eligible.

The actual run is `/Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-03/candidate-manifest.json`, SHA-256 `956d8a6e05eb436347a31346478e61df478cdeb88c7f9427fbd0ffbd20a11c29`. Its bundle manifest SHA-256 is `113fe07263a3c154d18bf0d4fd3c3763e6fbc2be253d65fb48dad6e80913b68f`. Target `2026-11-24`; cutoff `2026-11-17T21:26:46.541664+00:00`; seven-day window November 10–16. Original USGS/NDBC retrievals date to November 15; new local archive seals are timestamped November 17 before the cutoff. Ten retained seals and their body, seal and derived-hash links were checked. The capture is offline-only, explicitly not live, and does not approve modeling or a forecast.

Reproduce the **same bundle** from those already-created private seals, retaining the original cutoff (no source retrieval or resealing):

```sh
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m chrome_ai.environment_input_bundle replay \
  --target 2026-11-24 --cutoff 2026-11-17T21:26:46.541664+00:00 \
  --staging /Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-03/staging \
  --output /Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-03/replay-check \
  --label retained-offline-not-live
```

The result is `inputs_not_ready`, 0/13 usable. The candidate manifest lists each identity separately:

- USGS-14246900 `00060/00003`, `63680/00001`, `63680/00002`, `63680/00008`: `beyond_capture`; `00010/00003` and `63680/00003`: `missing_capture` after the retained response had no dated rows.
- CO-OPS 9439040 E1 hourly temperature: `corrected_daily_table_has_no_capture_seal`; selector `missing_capture`. The retained sidecar's `retrieved_utc` was the legacy batch-start timestamp; its response-completion time is unproven and it is held. Its retained body is not promoted.
- NDBC 46029 WTMP, WSPD and WVHT, and 46243 WTMP and WVHT: `beyond_capture`; 46243 WSPD: `absent_series`.

The preliminary offline run exposed `outside_requested_year` rows in multi-year USGS bodies incorrectly invalidating a later year's target window. The fix discards only rows the identity-validating parser explicitly marks outside the requested years; invalid rows in the requested year still fail. The actual mean/max/min source histories, cutoff and missingness are unchanged. We also fixed future legacy CO-OPS captures to record response completion **after each fetch**, mark the timestamp's meaning, and preserve all existing bytes and sidecars untouched. Neither repair changes the old historical acceptance pins.

Regression on code commit `47a85b8`: `pytest tests/test_retained_rehearsal.py tests/test_estuary_live_capture_bounds.py tests/test_research_capture_safety.py -q -p no:cacheprovider` passed 13; full `pytest tests -q -ra -p no:cacheprovider` reported **550 passed, 2 failed**, the unchanged old bundle blob-pin tests. Full log `/private/tmp/chrome-ai-02-retained-full.log`. The pin failures are not a new independent acceptance; 05 must review the new code and manifest. No predictive evaluation was run.

The replay-check command above was executed and produced the identical bundle SHA-256 `113fe07263a3c154d18bf0d4fd3c3763e6fbc2be253d65fb48dad6e80913b68f`.

## 02 follow-up: traced readiness and recovery

Read the concise per-series, per-source readiness report `docs/qa/RESEARCH_INPUT_READINESS_20261117.md` alongside the existing private candidate manifest. On this pass, 17 targeted existing tests passed for missing/unavailable inputs, incomplete days, malformed bodies, retries, conflicting duplicates and replay; `tests/test_environment_vintage_snapshot.py::test_repeated_seal_of_the_same_body_does_not_move_the_archive_clock` also passed. All ten archived pairs were independently rechecked here against copied raw body SHA-256, original sidecar hash, seal file SHA-256, canonical derived-quality hash, scientific binding digest, original retrieval timestamp and the bundle cutoff. The result remains offline `inputs_not_ready`, 0/13. No supported network-enabled execution environment was supplied in the latest 06 handoff, so no denied network operation was repeated.

At the time of this follow-up, 05's last completed formal Chrome report was `/Users/sambezzant/release-qa/20261117-followup/CHROME-REPORT-20261117-1322.md`, applying to `9798db4`. A later review of `5487242` was in progress; the reviewer's preliminary log separately reported matching source/seal hashes, stable bundle replay and year-filter checks. Await 05's final report before treating those checks as an independent verdict. This follow-up changes documentation only and must not be mistaken for a new acceptance of the implementation or the old pins.

## 02 QA/Environment follow-up: retained rehearsal and smoke redaction

The latest completed independent review is `/Users/sambezzant/release-qa/20261117-retained-review/CHROME-REPORT-20261117-1348.md`: **PASS for exercised offline source-binding, timestamp, replay and tamper/recovery scope** at local `889bb71dc989ace67ea770538da151450709cf2e` and same-tree remote `2d82ff47815f277c300cafd315ec1b7e99439c5d`; **BLOCKED** for live/prospective readiness and prediction performance. It found no new product defect in that tested scope. It is not acceptance of the later changes below and does not supersede historical acceptance pins.

The latest `/Users/sambezzant/environment-qa/20261117/HANDOFF.md` reports no supported network-enabled shell and demonstrates that the smoke helper wrote raw exception text to its private manifest. We reproduced that finding with a synthetic canary and repaired `scripts/research_source_smoke.py`: errors now use bounded, non-sensitive categories instead of exception text; DNS, timeout, TLS, HTTP and local I/O remain distinguishable. HTTP response bodies remain private raw evidence and require inspection before sharing. The smoke manifest also now records `tls_verification_required: true` and leaves `tls_certificate_and_hostname_verified: null`: configuration is not a demonstrated TLS handshake. No network restriction, certificate check, captured evidence or old acceptance pin was altered.

Code exercised: `64e7072d21d69a3f2d2d79f338970a2a78efe01a`, tree `48fc95d286bf5aa373d79b605206270bd7d71fbd`. The documented retained-source command above was rerun with a new output directory `/Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-05`. Candidate manifest `candidate-manifest.json` SHA-256 `bfd2034c963d7bfa13d71e74c3a919a54abf5746f2709a6f144d56c53f51c75f` binds that code, nine retained bodies and sidecars, ten new seals and derived hashes, 13 requested identities and bundle output. The associated bundle manifest SHA-256 is `000fc750f55312078f079cbc6eec7cab84af63f153acc1cb7578b7c2d851e049`. It is offline, non-prospective and not modeling-approved.

The target is `2026-11-24`; cutoff `2026-11-17T21:54:33.128277+00:00`; window November 10–16. The result remains 0/13: nine `beyond_capture`, two USGS `missing_capture` following retained empty dated responses, one NDBC `absent_series`, and the held CO-OPS unsealed dependency. The manifest lists each identity and reason. Comparison against the previous source manifest and the actual original files confirmed all nine original bodies and sidecars were unchanged; all ten new body/seal/scientific-binding/derived hashes and clock order were rechecked. This does not prove a historical pre-capture archive or remote authenticity.

Exact no-network replay of these preserved seals, into a **new** output directory:

```sh
PYTHONDONTWRITEBYTECODE=1 /private/tmp/chrome-ai-integration-venv/bin/python -m chrome_ai.environment_input_bundle replay \
  --target 2026-11-24 --cutoff 2026-11-17T21:54:33.128277+00:00 \
  --staging /Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-05/staging \
  --output /Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-05/replay-check \
  --label retained-offline-not-live
```

Focused capture, retained-import and CO-OPS tests: **20 passed**; broader affected/source/vintage checks: **53 passed** before the final TLS-label-only check. Full suite: **557 passed, 2 failed**, with the same untouched original bundle blob-pin identity checks (`/private/tmp/chrome-ai-02-redaction-full.log`). 05 must independently review the newer tree and manifest; prior 05 scope remains the older tree. No training, prediction, model evaluation or accuracy claim was made.

The exact replay command in this section was executed: it returned `inputs_not_ready`, 0/13 and reproduced bundle SHA-256 `000fc750f55312078f079cbc6eec7cab84af63f153acc1cb7578b7c2d851e049` without resealing or modifying source captures.
