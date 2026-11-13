# Chrome-AI private official-source archive (deployed-schema reference)

This SQL documents the **two source archive tables already deployed** in the isolated Supabase project `pjwwdqlchncvhssbndwz`. This is a descriptive reference, **not** a migration to apply automatically. The original forecast ledger and 31 predictions remain unchanged.

```sql
create table chrome_ai.source_blobs (
  sha256 text primary key check (sha256 ~ '^[0-9a-f]{64}$'),
  content bytea not null check (octet_length(content) between 1 and 5000000),
  byte_count integer generated always as (octet_length(content)) stored,
  stored_at_utc timestamptz not null default clock_timestamp(),
  check (sha256 = encode(extensions.digest(content, 'sha256'), 'hex'))
);
create table chrome_ai.source_captures (
  capture_id text primary key check (capture_id ~ '^[0-9a-f]{64}$'),
  source_key text not null check (source_key in (
    'wdfw_buoy10_index', 'odfw_creel_index',
    'odfw_columbia_weekly_report', 'astoria_tide_predictions',
    'noaa_ndbc_46029_realtime'
  )),
  source_url text not null check (left(source_url, 8) = 'https://'),
  sha256 text not null references chrome_ai.source_blobs(sha256),
  retrieved_at_utc timestamptz not null,
  accepted_at_utc timestamptz not null default clock_timestamp(),
  data_status text not null default 'raw_needs_review' check (data_status = 'raw_needs_review'),
  metadata jsonb not null default '{}'::jsonb,
  unique (source_key, retrieved_at_utc, sha256)
);
```

Both tables have FORCE RLS, no anonymous/authenticated grants or policies, and before-UPDATE/DELETE rejection triggers. The existing limited `chrome_ai_forecast_writer` role has only SELECT and INSERT grants with four scoped SELECT/INSERT RLS policies. It cannot UPDATE/DELETE the archive. The Postgres administrator and host infrastructure can still administer the database; this is **not legal WORM storage or guaranteed redundant backup**.

## Capture contract

`chrome_ai.cloud_source_archive` fetches four existing approved HTTPS endpoints from `chrome_ai.refresh_sources.source_specs()`, preserves original bytes, checks the URL/source key/response format and SHA-256, inserts the content once by digest and records a new immutable capture for each retrieval with both `retrieved_at_utc` and Supabase `accepted_at_utc`. A second capture of unchanged source content reuses the stored blob but records a new retrieval time.

The four actively collected sources are WDFW Buoy 10 daily-index HTML, **ODFW Columbia Zone weekly recreation report on current `myodfw.com`**, NOAA Astoria high/low **predicted** tides, and NDBC buoy 46029 recent observations. The previous `www.dfw.state.or.us/.../columbia.asp` daily-creel index uses a TLS certificate that fails hostname validation on the GitHub Actions runner; it is **excluded** rather than fetched insecurely. The weekly replacement is NOT equivalent to ODFW's original daily Buoy 10 PDF/sample data and must never be parsed as a daily training label. The legacy source key remains a permissible historical schema value but the active runner does not fetch it.

**All raw captures explicitly remain unreviewed.** No caught fish/effort denominators are auto-approved, no missing day becomes a zero, no 2027 outcome enters the frozen model, and the WDFW retained-CPUE target is not pooled with Oregon's encounter-based targets.

A failed provider is reported, **not silently replaced**, and valid independent source captures still commit. The workflow must fail visibly if any approved source fetch fails.

## Later observed-outcome pipeline

A future, separate `official_observations` table should reference its exact `capture_id`, source/method, species, date, legal retention status, sampled effort/catch and explicit QA reason. It must preserve source strata, prevent anomaly/closure/unsampled dates being zero labels, and be evaluated strictly against the **server-accepted pre-issued seven-day-ahead** 2027 forecast vintage. No evaluation before WDFW actually publishes 2027 observations.

No automatic model promotion, public angling advice, billing, or training is authorized by this archive.
