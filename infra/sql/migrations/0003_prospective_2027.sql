-- 0003 prospective evaluation tables.
-- RECONSTRUCTED, NOT COPIED: the deployed DDL of these two tables is not in version control (docs/PROSPECTIVE_2027_EVALUATION.md
-- describes them in prose only). The columns, types and checks below are derived from the INSERT/SELECT statements in
-- chrome_ai/wdfw_prospective_eval.py, the backup exporter and the documented contract (FORCE RLS, SELECT+INSERT for the
-- limited writer only, no scoring approval, UPDATE/DELETE rejected). Before this is trusted as the production schema, run
-- `python -m chrome_ai.ledger_schema fingerprint` read-only against the live project and diff it with
-- infra/sql/expected_schema.json (docs/DB_REPRODUCIBILITY.md). `accepted_at_utc` mirrors the other tables' convention.
create table if not exists chrome_ai.wdfw_2027_daily_candidates (
  candidate_id text primary key check (candidate_id ~ '^[0-9a-f]{64}$'),
  capture_id text not null references chrome_ai.source_captures(capture_id),
  forecast_date_local date not null,
  parser_version text not null,
  source_strata integer not null check (source_strata >= 0),
  sampled_strata integer not null check (sampled_strata >= 0 and sampled_strata <= source_strata),
  sample_status text not null check (sample_status in (
    'observed_unverified_regulations', 'retention_note_conflict', 'illegal_retention_flagged',
    'retention_closed_or_release_only', 'not_sampled', 'incomplete_strata', 'implausible_cpue_review')),
  chinook_kept double precision check (chinook_kept is null or chinook_kept >= 0),
  sampled_anglers double precision check (sampled_anglers is null or sampled_anglers >= 0),
  observed_retained_cpue double precision check (observed_retained_cpue is null or observed_retained_cpue >= 0),
  scoring_approved boolean not null default false check (scoring_approved = false),
  accepted_at_utc timestamptz not null default clock_timestamp()
);
create table if not exists chrome_ai.provisional_2027_evaluation_snapshots (
  snapshot_id text primary key check (snapshot_id ~ '^[0-9a-f]{64}$'),
  evaluation_version text not null,
  model_sha256 text not null references chrome_ai.model_versions(model_sha256),
  scoring_status text not null,
  scoring_approved boolean not null default false check (scoring_approved = false),
  coverage_days integer not null check (coverage_days >= 0),
  eligible_forecast_days integer not null check (eligible_forecast_days >= 0),
  observed_candidate_days integer not null check (observed_candidate_days >= 0),
  paired_diagnostic_days integer not null check (paired_diagnostic_days >= 0),
  revision_conflict_days integer not null check (revision_conflict_days >= 0),
  provisional_model_mae double precision,
  provisional_baseline_mae double precision,
  evidence jsonb not null,
  accepted_at_utc timestamptz not null default clock_timestamp()
);
create index if not exists wdfw_candidates_by_capture on chrome_ai.wdfw_2027_daily_candidates (capture_id);
create index if not exists wdfw_candidates_by_date on chrome_ai.wdfw_2027_daily_candidates (forecast_date_local);
create index if not exists source_captures_by_source_time on chrome_ai.source_captures (source_key, accepted_at_utc);
create index if not exists forecast_predictions_by_date on chrome_ai.forecast_predictions (forecast_date_local);
alter table chrome_ai.wdfw_2027_daily_candidates enable row level security;
alter table chrome_ai.provisional_2027_evaluation_snapshots enable row level security;
alter table chrome_ai.wdfw_2027_daily_candidates force row level security;
alter table chrome_ai.provisional_2027_evaluation_snapshots force row level security;
drop trigger if exists wdfw_2027_daily_candidates_immutable on chrome_ai.wdfw_2027_daily_candidates;
create trigger wdfw_2027_daily_candidates_immutable before update or delete on chrome_ai.wdfw_2027_daily_candidates
  for each row execute function chrome_ai.reject_ledger_mutation();
drop trigger if exists provisional_2027_evaluation_snapshots_immutable on chrome_ai.provisional_2027_evaluation_snapshots;
create trigger provisional_2027_evaluation_snapshots_immutable before update or delete on chrome_ai.provisional_2027_evaluation_snapshots
  for each row execute function chrome_ai.reject_ledger_mutation();
