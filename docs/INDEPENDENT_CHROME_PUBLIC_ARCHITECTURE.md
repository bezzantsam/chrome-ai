# Chrome-AI architecture decision — independent public fishery research product

**Owner decision November 13, 2026:** Chrome-AI and RateMyGuidePNW shall be **separate customer-facing sites and product brands**, with a deliberately limited exchange of **approved public evidence**. The private Python research engine and its PostgreSQL/Supabase archive do not move into the guide-review system.

The authoritative cross-product boundary is documented publicly in [RateMyGuidePNW ADR 0001](https://github.com/bezzantsam/ratemyguidepnw.com/blob/architecture/two-product-boundary/docs/adr/0001-two-independent-products.md) and the proposed [Chinook public-release v1 schema](https://github.com/bezzantsam/ratemyguidepnw.com/blob/architecture/two-product-boundary/docs/contracts/chrome-public-observations-v1.schema.json). Links should be updated to merged `main` paths after acceptance.

## Systems and deployments

1. **Private Chrome-AI core (this repository):** official WDFW/ODFW/NOAA source captures, SHA-256 provenance, read-only private analysis, frozen Chinook model and seven-day shadow forecast issuances, the 2027 candidate/evaluation protocol, private operations dashboard, backups, disposable-Postgres restore tests and failure-only alerts. Source ingestion and model evaluation must remain separate jobs with strict date/vintage semantics.
2. **New public Chrome-AI presentation:** independently branded research site with an independently deployed frontend, likely a third **public frontend-only GitHub repository** so a web-build credential can never fetch the private core's models, source blobs or private environment. Deployment hostname and domain are **not selected**. Its first content is factual historical Chinook analytics plus methodology; do **not** expose raw issuance rows or unvalidated 2027 model skill.
3. **RateMyGuidePNW:** a separate Next.js guide discovery, review, moderation and verification product in `bezzantsam/ratemyguidepnw.com`, with its own Supabase trust/auth data, domain, deployment and roadmap. Existing `/intel` content may remain temporarily as published agency-source context but will eventually refer to the separate Chrome-AI public home; do not merge Chrome backend or whole chart ownership into it.

**No shared authentication, review datastore, private database URL, service-role secret, customer account, DNS configuration or billing plan in the MVP.**

## Privacy-safe data flow

```text
WDFW / ODFW / NOAA agency source
        |
        v
  Private, SHA-verified capture --> deterministic private analysis / frozen 2027 issuance
        |
        v
  Offline release candidate (Chinook historical only; excludes personal data)
        |
        v
  Read-only validation (original source SHA, agency date, closed/unsampled,
  unit, denominator, no 2027, no unapproved model predictions)
        |
        v
  Explicit principal-reviewed publication decision
        |
        v
  Immutable versioned PUBLIC JSON / signed manifest (SHA, version, timestamp)
        |
        +--> independent Chrome-AI public research website
        |
        +--> optional read-only RateMyGuidePNW preview / cross-site link
```

These arrows are **architecture**, not a claim that a cross-repository publisher is deployed. Today, the two repositories independently fetch the public agency source. Do not copy private Supabase URLs into the public website repo or use a powerful personal access token simply to shortcut the boundary. For future GitHub-to-GitHub publishing, review a narrowly scoped GitHub App with write permission only to public release artifacts and never to guides/reviews.

## Minimal first public surface

A real research product should provide: historical WDFW retained Chinook per sampled angler, sampled effort and raw counts; agency/source-as-of dates; Astoria NOAA historical predicted tide exploration clearly separate from measured currents; an accessible date table; methodology and licensing/regulatory source links; experimental forecast status clearly **unvalidated**; reproducible source hashes. **Do not show fake telemetry**, confidence scores, paid guide rankings or private preview forecasts.

**Frozen evaluation:** retain all 31 original November 2026 model issuances/forecast rows as independently stored historical artifacts. They are *not* 31 evaluated August 2027 outcomes. The August 2027 prospective seven-day scoring protocol remains private and does not justify an accuracy claim in November 2026.

## Suggested engineering milestones

- **M1:** Contract and release validator: Python against the public v1 JSON Schema plus additional invariants (unique ordered days, rational numerators/denominators, retention closure exclusions, source hash, reviewed agency as-of date). Unit tests against malicious/invalid fixtures; all exports are **data only**.
- **M2:** Public historical-release renderer (separate repo/deployment) sourced solely from deliberately approved immutable data files; never a live query against private Supabase.
- **M3:** Dataset revision provenance, publication UI and regression/e2e tests for stale/failing releases; provide a visible last-reviewed timestamp.
- **M4:** Optional read-only preview card and verified Chrome-AI website link on RateMyGuidePNW, with no shared account or raw private source.
- **M5:** Prospectively evaluated model results only after independent 2027 agency results, source-vintage checks and user approval. No commercial forecast claims beforehand.

## Three-agent orchestration

- **Principal:** decides product direction, release permissions, domains, business models and paid trust policy.
- **ChatGPT:** architecture, GitHub issue dependency board, code review, CI, integration, cross-product interface consistency and launch gates.
- **Grok:** bounded code tasks for the private exporter, independent public frontend scaffolding and mathematical/privacy tests; branch + draft PR and evidence, never main directly.
- **Gemini Pro:** external research and distinct UX flows for two sites; findings are source-checked before engineering. No GitHub code connection is assumed.

Opening issues does not automatically launch Grok or Gemini; they must receive the issue link in their own sessions. No agent may self-authorize production deployment, merge, secrets, billing or domains.

## Do-not-merge notice for earlier web work

The RateMyGuidePNW draft [Chinook/NOAA scatter PR #10](https://github.com/bezzantsam/ratemyguidepnw.com/pull/10) represents the **earlier joint-site architecture** and must be held. Its math/visualization may be reused in the **separate** public Chrome-AI site after test-backed extraction; it is not proof the parent public site should own the Chrome-AI application.
