# 2027 shadow-forecast integrity: ledger anchors, WDFW retractions and revision reports

Private research documentation. It makes **no accuracy, skill or publication claim**, changes **no model** (the frozen
model `7450d011...` and its attestation are byte-identical; `tests/test_frozen_model_unchanged.py` pins that), provisions
**no storage** and activates **no workflow**.

## 1. Weekly hash-only ledger anchors

### Why
The in-database append-only trigger and the hash chain in `shadow_ledger_audit` can both be defeated by whoever can modify
the forecast database (they can recompute a consistent chain). An anchor copies the chain head **somewhere that person
cannot write**.

### Scheme (`chrome_ai/ledger_anchor.py`)
One small JSON file per week on a dedicated branch `ledger-anchors`: `ledger-anchors/anchor-000001.json`, `-000002`, ...

| Field | Purpose |
|---|---|
| `seq` | contiguous, equals the file name |
| `ledger.{entries, head_run_id, head_accepted_at_utc, head_hash}` | the chain head (hashes and a count; **no forecast values, no credentials**) |
| `prev_anchor_hash` | chains each anchor to the previous anchor |
| `parent_commit` | the git commit it was written on top of; verified against the commit that actually added it |
| `anchor_hash` | SHA-256 over a domain tag and the canonical body |
| `signature` (optional) | Ed25519 over `anchor_hash`; private seed lives in a CI secret, **never in the database**; the public key is pinned outside the repo |

`verify` reads **git objects only** (never the working tree) and requires: linear first-parent history; every anchor file
added exactly once and never modified, renamed or deleted; contiguous `seq`; matching `prev_anchor_hash`, `anchor_hash` and
`parent_commit`; non-shrinking entry counts and non-decreasing time; with the live ledger, **every** anchor (not just the
latest) must still be a prefix of the recomputed chain; with a pinned public key, every anchor must carry a valid signature;
with `--expect-commit`, a witness-pinned commit must remain an ancestor. `create` refuses unless the full ledger audit passes
and the existing anchors verify against the live ledger, writes the new file with exclusive-create mode, and never commits
(the workflow does, with a plain fast-forward push).

An optional second copy goes to PR #17's Object-Lock bucket (`chrome_ai/ledger_anchor_offsite.py`): it **reuses**
`offsite_backup`'s hardened `aws` wrapper (put/get/list only), uses its own prefix `chrome-ai/ledger-anchors/`, writes each
object once, reads it back, and never overwrites a differing object (that is reported as a tamper signal).

### Threat model (honest)
| Attacker | Detected? |
|---|---|
| Can modify the forecast DB (edit, delete, insert, back-date, re-order, replace the whole ledger, recompute the chain) but has no write access to GitHub | **Yes**, at the next verification, against every earlier anchor. They cannot change an anchor without a visible git modification, and cannot forge one without the signing key. |
| Can push to the anchor branch but not force-push (branch protection holds) | Cannot alter or delete anchors (only additions are legal); can add a bogus *new* anchor only if the pinned signature check is off; with it on, cannot sign one. |
| Can force-push or delete the anchor branch (admin, or protection absent) | **Only if** a witness commit was pinned elsewhere (`CHROME_AI_LEDGER_ANCHOR_WITNESS_COMMIT`, or any person's recorded commit hash) or an offsite copy exists and is compared. A wholesale, self-consistent rewrite of an *unprotected, unwitnessed* branch is **not** detectable (a test documents this). |
| Holds the signing key **and** can force-push | Not detected by anchors alone; the Object-Lock copy and witnesses are the remaining defence. |
| Can modify the DB *before* the first anchor, or between anchors | Not detected for the interval before it is anchored; anchors prove a prefix existed by that week, not that its contents were true. Weekly cadence bounds the window. |
| Controls both the DB host clock and the data pipeline | Out of scope: server acceptance time is the database clock. |

Anchors prove *append-only consistency since the anchor*, not correctness of the forecasts, the WDFW data, or the honesty of
the first write.

## 2. Prospective scoring: retractions, outages and recoveries

`wdfw_prospective_eval` derives the lifecycle of each 2027 observation day **at evaluation time** by re-parsing every archived
WDFW capture from its original bytes (`chrome_ai/wdfw_capture_history.py`). No schema change; captures, candidates, prediction
ids, timestamps and audit history are never rewritten.

### Capture-validity criteria (a capture that fails any is *no evidence*: it neither confirms nor breaks a retraction streak)
- **V1** `data_status` is `raw_needs_review` and the stored bytes hash to the capture's SHA-256;
- **V2** the page is structurally complete: it ends with `</html>` and its `<table` / `</table>` tags balance (a truncated download fails);
- **V3** a 2027 section exists and parses with the pinned production parser with no rejected rows (an error or maintenance page, a malformed table fails);
- **V4** section headings never shrink: every year section the previous valid capture listed is still listed;
- **V5** the 2027 table still lists published days if the previous valid capture had any (an empty table is an outage-like page);
- **V6** date coverage is plausible: if the previous valid capture had at least 4 published days, at least 50% of those same days are still present (a mass disappearance is a page change for a human, not 4+ simultaneous retractions).

### Rule
A day is **retracted** only after **N = 3 consecutive valid captures** that omit it, **spanning at least 24 hours**. Why 3 and 24 h:
one absence is the normal signature of a transient glitch; two can be one operator re-running a job twice; a burst of manual
re-runs inside a day must not confirm; in-season captures are daily (cron `23 13 * 8,9 *`), so confirmation takes about three
days, a conservative delay for a conflict that only *excludes pending review*. Outside August-September captures are weekly
(confirmation then takes weeks); that is accepted because no day is scored then.

- A retracted day is a **conflict**: counted in `revision_conflict_days` and `retraction_days`, excluded from `observed_days`
  and from every pair, **never zero**, never silently dropped (per-day evidence carries `retraction_state`, `absent_valid_captures`
  and the source history).
- A **recovered** day (listed again by a later valid capture) clears the retraction conflict; the event history
  (`published > retracted > recovered`, with confirming capture ids and whether the value matches the original) is kept. A day whose value
  changed across captures is still a revision conflict.
- `invalid_capture`, `source_structure_changed_needs_review` (3 or more trailing invalid captures), `absence_pending`,
  `retraction_confirmed` and `retraction_recovered` appear as review findings in the audit; the audit also fails a stored
  evaluation snapshot that paired a retracted day.
- The conservative direction on ambiguity is explicit: an invalid or implausible capture counts as no evidence, so the day stays scored
  *and* the page change is reported for a human.

## 3. Revision report (`python -m chrome_ai.revision_report --backup-dir D --out-dir O`)
JSON (content-addressed by `report_sha256`) plus Markdown, written exclusively (never overwrites), printing only counts.
It lists every target with several same-day vintages (original = used for scoring, later = not scored; run ids, accepted
times, prediction ids, NOAA / ledger / manifest hashes, field diffs), every observation day with several versions (capture ids
and original-byte hashes, status / kept / anglers / rate, field diffs; scoring use `quarantined_pending_review_not_scored`),
the retraction/recovery lifecycle, and the invalid captures. It contains forecast values: private research output only.

## 4. Tests
All offline and deterministic, on synthetic future data built by the production issuance and parsing code (fixture model;
the real frozen model is never read): happy path; tampered, replaced, deleted, reordered and back-dated ledgers and anchors;
missing observations (never zero); revised counts; outages and malformed pages (not retractions); genuine retractions;
recovered observations; a random-sequence oracle test; the revision report; the workflow's static safety; offsite adapter
(requires PR #17's module, skipped without it); frozen-model hashes.

## 5. Activation (nothing below has been done)
1. Merge PR #17 and PR #18 (or this branch) through review.
2. Create branch `ledger-anchors` and **protect it**: no force-push, no deletion, no bypass for admins, restrict pushes to the workflow's token (a ruleset).
3. Optional but recommended: `python -m chrome_ai.ledger_anchor generate-signing-key --out <file>`; store the seed as secret `CHROME_AI_LEDGER_ANCHOR_SIGNING_KEY`, the public key as variable `CHROME_AI_LEDGER_ANCHOR_PUBLIC_KEY`, and **keep a copy of the public key outside GitHub** (so a repo admin cannot swap both).
4. Move `infra/github/workflows-proposed/chrome-ai-ledger-anchor.yml` to `.github/workflows/` (needs a token with workflow scope); re-verify the action pins.
5. Set repository variable `CHROME_AI_LEDGER_ANCHOR_ENABLED=true` (the only switch); optionally `CHROME_AI_LEDGER_ANCHOR_OFFSITE=true` once PR #17's bucket exists.
6. After each anchor, record the anchor commit hash printed in the run summary somewhere independent (a person's notes, an external timestamp) and set `CHROME_AI_LEDGER_ANCHOR_WITNESS_COMMIT`.
7. Rehearse against a real backup before July 2027.

## 6. Remaining minimum requirements for defensible prospective 2027 scoring
Nothing here is an accuracy claim; these are the evidence conditions that still stand between the current system and a scoring
result a skeptical reviewer could accept.
1. **Independent regulation and retention evidence.** Scoring statuses still rely on WDFW comment text; an independent, archived record of the actual retention rules for each day is needed before `scoring_approved` can ever be true.
2. **Adjudication workflow** for revision and retraction conflicts (who reviews, what evidence, recorded decision), plus a pre-registered rule for how excluded days affect the metric.
3. **First-publication evidence.** Only capture time is evidenced; WDFW's own publication time is unknowable. Captures must run at least daily through the season, ideally from a second independent vantage point.
4. **A formal, pre-registered promotion decision**: metric, baseline, minimum days, handling of missing vintages, written before the first 2027 observation.
5. **Anchors outside the DB admin's control, actually running**: protected branch, pinned key or witness, offsite copy, and at least one verification per week, with the first anchor existing before the first 2027 issuance.
6. **A live rehearsal** on the real project (backup, audit, anchor, restore) before August; everything here is proven only on synthetic data.
7. **Schema reproducibility** of the production ledger (immutability trigger, RLS) from version control, so a restore cannot silently differ.
8. **Enough observations:** a season with few sampled days cannot support any conclusion; the plan must state the minimum before looking.
