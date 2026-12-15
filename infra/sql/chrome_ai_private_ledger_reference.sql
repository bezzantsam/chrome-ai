-- Chrome-AI private Supabase ledger schema — declarative reference (Nov 2026)
-- Project-specific guard: pjwwdqlchncvhssbndwz, not RateMyGuidePNW.
-- This SQL mirrors the deployed schema; it is NOT a Supabase CLI migration
-- and has not been applied by an automated CI workflow.
-- Use reviewed SQL migrations for future changes; never apply blindly.

create schema if not exists chrome_ai;
revoke all on schema chrome_ai from public, anon, authenticated;

-- Private schema is intentionally not exposed via the Supabase Data API.
-- pgcrypto digest is already available as extensions.digest(bytea, text).
-- Do not grant any permissions to anon or authenticated for this schema.

create or replace function chrome_ai.reject_ledger_mutation()
returns trigger language plpgsql set search_path = ''
as $$
begin
  raise exception 'Chrome-AI forecast ledger is append-only: corrections require a new record';
end;
$$;
revoke all on function chrome_ai.reject_ledger_mutation() from public, anon, authenticated;

create table if not exists chrome_ai.model_versions (
  model_sha256 text primary key check (model_sha256 ~ '^[0-9a-f]{64}$'),
  model_id text not null unique,
  target text not null check (target = 'sampled_legal_retained_chinook_per_sampled_angler'),
  source text not null check (source = 'wdfw'),
  training_through_year integer not null check (training_through_year <= 2026),
  model_artifact_storage_key text,
  metadata jsonb not null default '{}'::jsonb,
  registered_at timestamptz not null default clock_timestamp(),
  public_advice_approved boolean not null default false check (public_advice_approved = false),
  paid_forecasts_approved boolean not null default false check (paid_forecasts_approved = false)
);

create table if not exists chrome_ai.forecast_issuances (
  run_id text primary key,
  forecast_year integer not null check (forecast_year >= 2027),
  claimed_issued_at_utc timestamptz not null,
  accepted_at_utc timestamptz not null default clock_timestamp(),
  model_sha256 text not null references chrome_ai.model_versions(model_sha256),
  noaa_sha256 text not null check (noaa_sha256 ~ '^[0-9a-f]{64}$'),
  prediction_ledger_sha256 text not null check (prediction_ledger_sha256 ~ '^[0-9a-f]{64}$'),
  local_manifest_sha256 text not null check (local_manifest_sha256 ~ '^[0-9a-f]{64}$'),
  source_object_key text,
  predictions_object_key text,
  forecast_count integer not null check (forecast_count between 1 and 31),
  first_forecast_date date not null,
  last_forecast_date date not null,
  source_kind text not null default 'NOAA predicted astronomical tide',
  shadow_only boolean not null default true check (shadow_only = true),
  no_actual_outcomes_used boolean not null default true check (no_actual_outcomes_used = true),
  check (first_forecast_date <= last_forecast_date),
  check (extract(year from first_forecast_date) = forecast_year),
  check (extract(month from first_forecast_date) = 8),
  check (extract(year from last_forecast_date) = forecast_year),
  check (extract(month from last_forecast_date) = 8)
);

create table if not exists chrome_ai.forecast_predictions (
  prediction_id text primary key check (prediction_id ~ '^[0-9a-f]{64}$'),
  run_id text not null references chrome_ai.forecast_issuances(run_id),
  forecast_date_local date not null,
  predicted_retained_chinook_cpue double precision not null check (predicted_retained_chinook_cpue >= 0),
  fixed_seasonal_baseline_cpue double precision not null check (fixed_seasonal_baseline_cpue >= 0),
  tide_high_ft double precision not null,
  tide_low_ft double precision not null,
  tide_range_ft double precision not null check (tide_range_ft >= 0),
  regulation_status text not null default 'not_verified_for_fishing_date',
  accepted_at_utc timestamptz not null default clock_timestamp(),
  unique (run_id, forecast_date_local),
  check (extract(month from forecast_date_local) = 8),
  check (abs(tide_range_ft - (tide_high_ft - tide_low_ft)) < 0.001)
);

create table if not exists chrome_ai.private_artifacts (
  sha256 text primary key check (sha256 ~ '^[0-9a-f]{64}$'),
  artifact_type text not null check (
    artifact_type in (
      'frozen_model_json', 'noaa_predictions_csv',
      'shadow_predictions_jsonl', 'issuance_manifest_json'
    )
  ),
  content bytea not null check (octet_length(content) between 1 and 2000000),
  byte_count integer generated always as (octet_length(content)) stored,
  stored_at_utc timestamptz not null default clock_timestamp(),
  check (sha256 = encode(extensions.digest(content, 'sha256'), 'hex'))
);

create table if not exists chrome_ai.project_identity (
  project_ref text primary key check (project_ref = 'pjwwdqlchncvhssbndwz'),
  created_at_utc timestamptz not null default clock_timestamp()
);
insert into chrome_ai.project_identity(project_ref)
values ('pjwwdqlchncvhssbndwz')
on conflict (project_ref) do nothing;

alter table chrome_ai.model_versions enable row level security;
alter table chrome_ai.forecast_issuances enable row level security;
alter table chrome_ai.forecast_predictions enable row level security;
alter table chrome_ai.private_artifacts enable row level security;
alter table chrome_ai.project_identity enable row level security;

alter table chrome_ai.model_versions force row level security;
alter table chrome_ai.forecast_issuances force row level security;
alter table chrome_ai.forecast_predictions force row level security;
alter table chrome_ai.private_artifacts force row level security;
alter table chrome_ai.project_identity force row level security;

revoke all on all tables in schema chrome_ai from public, anon, authenticated;

drop trigger if exists model_versions_immutable on chrome_ai.model_versions;
create trigger model_versions_immutable
before update or delete on chrome_ai.model_versions for each row
execute function chrome_ai.reject_ledger_mutation();

drop trigger if exists forecast_issuances_immutable on chrome_ai.forecast_issuances;
create trigger forecast_issuances_immutable
before update or delete on chrome_ai.forecast_issuances for each row
execute function chrome_ai.reject_ledger_mutation();

drop trigger if exists forecast_predictions_immutable on chrome_ai.forecast_predictions;
create trigger forecast_predictions_immutable
before update or delete on chrome_ai.forecast_predictions for each row
execute function chrome_ai.reject_ledger_mutation();

drop trigger if exists private_artifacts_immutable on chrome_ai.private_artifacts;
create trigger private_artifacts_immutable
before update or delete on chrome_ai.private_artifacts for each row
execute function chrome_ai.reject_ledger_mutation();

drop trigger if exists project_identity_immutable on chrome_ai.project_identity;
create trigger project_identity_immutable
before update or delete on chrome_ai.project_identity for each row
execute function chrome_ai.reject_ledger_mutation();

-- Expected verify: 5 tables, 5 update/delete rejecting triggers, RLS+FORCE
-- enabled on all; 0 project-specific grants or policies to browser users.
-- The privileged postgres database operator has BYPASSRLS in this project.
-- Never give its connection URI to untrusted clients or Github source code.
