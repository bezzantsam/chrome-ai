# Chrome-AI + RateMyGuidePNW: Chinook-only V1 intel contract

**Decision (November 13, 2026):** Chrome-AI V1 is exclusively **Buoy 10 Chinook**, particularly **WDFW retained Chinook per sampled angler**. Coho, sockeye, steelhead and other species are out of the V1 training, forecasting, scoring and dashboard scope. No retroactive relabeling or averaging incompatible targets.

## The user problem

Anglers need useful fishing and guide intel that isn't merely friends promoting friends, selectively posting good days, or sales copy. Combine **independently measured catch/effort patterns** with **anonymous, trustworthy, accountable trip reviews**, without presenting either as proof of the other.

**Two independent evidence lanes, never collapsed into one rating:**

1. **Chrome-AI: objective aggregate Chinook conditions.** WDFW creel-sampled retained Chinook per angler, original NOAA forecast tides, clearly labeled sample coverage and closure/regulation QA, fixed 2027 seven-day-ahead future predictions. It measures sampled population-level retention — **not** whether an individual angler will catch a fish, guide quality, an exact bite forecast or legal retention advice.
2. **RateMyGuidePNW: anonymous guided-trip experience.** Guide identity/region/date/species, reviewer narrative and optional verifiable trip evidence (private), communication, punctuality, safety, instruction, honest expectations and perceived value. These are **human experiences**, not independently measured WDFW fish counts.

Visitors can *view both panels side by side*: public facts about Buoy 10 Chinook timing and a separate guide experience summary. **Do not train the Chinook forecast on anonymous guide reviews, testimonials, creator engagement, unverified catch reports or paid guide profiles.** Verified WDFW data is the evaluation ground truth when eligible.

## Trust, independence and anti-shill measures

- Reviews may be anonymous **to the public**, not uncontrolled. An internal privacy-preserving identity or verified-booking proof can help deter duplicates, but never expose personal reviewer identity in public UI or model datasets. Don't solicit IDs or sensitive information by default.
- **Paid guide profile ≠ ranking advantage.** Paid listing is visibly labeled sponsored; free and paid profiles follow the same review standards. Sponsors cannot remove, buy or suppress unfavorable legitimate reviews.
- Require clear **conflict-of-interest disclosure** if reviewer is a friend, employee, family member, guide, business partner, influencer with free trip or discount, or competitor; self-reviews are not independent.
- Flag coordinated review bursts, repeated device/account patterns and marketing-similar language for **manual moderation**, not automatic accusations or bans. Reviews remain attributed to a specific trip/experience even when reviewer identity is shielded.
- Guide right of reply and private appeal/correction procedure; challenge factual claims with evidence before prominent display. Don't promise perfect anonymity or falsely imply a review was verified.
- Rank by transparent, stable criteria, preferably minimum sample size and recency with confidence intervals; suppress numerical summary when too few independent reviews. Don't equate a handful of five-star reviews with high certainty.
- For a location/date recommendation, disclose report vintage, sample effort, missingness and retention restrictions; **never** infer legal Chinook retention rules solely from model or reviews.
- No sharing of private reviewer identities, booking proofs, credentials, exact contact details or unmoderated text with the Chrome-AI model or ML training.

## Suggested first combined screen

**Buoy 10 Chinook | Independent Intel**
- **Official evidence:** WDFW sampled retained Chinook/angler, sampling and regulation status, date ranges and whether actual 2027 data is available; NOAA predicted tide range labeled as astronomical forecast
- **Model research:** frozen Ridge experimental forecast, issue timestamp, horizon, seasonal baseline and explicit *unvalidated until 2027* status. No unsupported bite times, false certainty or fishing regulations
- **Guide experiences:** reviews clearly separated from catch data. Count of distinct recent reviewers, verified-trip indicator when substantiated, visible paid partnership disclosure, moderation state, guide response, and confidence context
- **Contribution:** anonymous review flow with abuse prevention, trip date, Chinook vs other species distinction, guide identity, optional private proof, disclosure of affiliations or compensation, and public safety/content rules
- **"Why trust this?"** a short explanation: objective WDFW sample evidence vs subjective anonymous testimony; neither is a guarantee.

## Technical separation / schema boundaries

- Keep Chrome-AI's existing **isolated Supabase project** and existing `chrome_ai` tables unchanged. It stays private and uses append-only SHA-verified official data and private prospective evaluation.
- **RateMyGuidePNW's live MVP has its own code and production data lifecycle.** Do not connect its credentials or merge databases as a shortcut. Use a separately authorized, least-privilege server-to-server endpoint providing only explicitly approved aggregate metrics and no personal reviewer information.
- Public-facing published metrics must come from a **curated public-safe release** with thresholds/approval; private source blobs, embargoed forecasts and 2027 unapproved diagnostic error are not publishable.
- A future optional Chinook intel annotation from community reports should remain provenance-tagged `anecdotal_unverified` and must not participate in frozen model evaluation.

## Implementation order

1. **Now:** prove private database application-data restoration from a real backup into a disposable PostgreSQL environment. No production schema mutation or password prompt.
2. **Next:** produce a publishable *static, source-backed* Chinook scientific-methodology page explaining what is measured and the forthcoming 2027 test, with no fabricated skill score.
3. **Then:** connect approved objective aggregate output to RateMyGuidePNW **without** leaking private artifacts or giving paid profiles a weighting advantage.
4. **Later:** consent/verification/privacy controls, conflict-of-interest disclosure and anti-shill moderation; test against sockpuppets, paid placements and falsely "verified" fishing outcomes.
5. **After August 2027:** independently verify WDFW Chinook outcomes and publish registered forecast-vs-baseline metrics *only after manual outcome/closure audits*.

**V1 success metric:** greater trust in decision-making through transparent source provenance and high-quality honest trip reviews; the ML scientific evaluation remains separately tracked by predeclared 7-day-ahead Chinook error versus the frozen seasonal baseline.
