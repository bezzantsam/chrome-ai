-- 0002 source archive: the two deployed tables, DDL verbatim from docs/CLOUD_SOURCE_ARCHIVE.md, plus the protections that
-- document describes in prose (FORCE RLS, no browser grants, before-UPDATE/DELETE rejection triggers).
create table if not exists chrome_ai.source_blobs (
  sha256 text primary key check (sha256 ~ '^[0-9a-f]{64}$'),
  content bytea not null check (octet_length(content) between 1 and 5000000),
  byte_count integer generated always as (octet_length(content)) stored,
  stored_at_utc timestamptz not null default clock_timestamp(),
  check (sha256 = encode(extensions.digest(content, 'sha256'), 'hex'))
);
create table if not exists chrome_ai.source_captures (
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
alter table chrome_ai.source_blobs enable row level security;
alter table chrome_ai.source_captures enable row level security;
alter table chrome_ai.source_blobs force row level security;
alter table chrome_ai.source_captures force row level security;
drop trigger if exists source_blobs_immutable on chrome_ai.source_blobs;
create trigger source_blobs_immutable before update or delete on chrome_ai.source_blobs
  for each row execute function chrome_ai.reject_ledger_mutation();
drop trigger if exists source_captures_immutable on chrome_ai.source_captures;
create trigger source_captures_immutable before update or delete on chrome_ai.source_captures
  for each row execute function chrome_ai.reject_ledger_mutation();
