-- ============================================================================
-- PROPOSAL ONLY. NOT APPLIED. DO NOT RUN AGAINST PRODUCTION WITHOUT A SEPARATE
-- REVIEW AND AN EXPLICIT OWNER DECISION.
--
-- Purpose: narrow chrome_ai_forecast_writer from table-wide INSERT on the seven
-- writable tables to column-scoped INSERT that matches the columns the
-- application actually supplies, while denying INSERT on server-assigned
-- columns (byte_count, stored_at_utc, accepted_at_utc, source_kind,
-- data_status, shadow_only, no_actual_outcomes_used, scoring_approved on
-- candidates).
--
-- Live-schema status: a read-only Supabase catalog review of project
-- pjwwdqlchncvhssbndwz found table-wide INSERT on the seven writable tables and
-- reported that the live catalog differs from infra/sql/expected_schema.json.
-- The CHROME_AI_SCHEMA_DSN session-pooler CLI has not been run. This script
-- therefore fails closed on any mismatch between the live catalog and the
-- column sets below. It does not assume the reconstructed migrations match
-- production.
--
-- Rollback: the final DO block can re-grant table-wide INSERT (the reported
-- prior state) if a post-check fails. Run it only if the change must be
-- reversed.
-- ============================================================================

-- Preflight: refuse to continue unless every expected column exists, no
-- unclassified column is present, RLS is forced, and the writer currently has
-- table-wide INSERT (the reported live pattern). Any difference raises.
do $$
declare
  expected constant jsonb := $json$
  {
    "private_artifacts": {
      "supplied": ["sha256", "artifact_type", "content"],
      "server": ["byte_count", "stored_at_utc"]
    },
    "source_blobs": {
      "supplied": ["sha256", "content"],
      "server": ["byte_count", "stored_at_utc"]
    },
    "source_captures": {
      "supplied": ["capture_id", "source_key", "source_url", "sha256", "retrieved_at_utc", "metadata"],
      "server": ["accepted_at_utc", "data_status"]
    },
    "forecast_issuances": {
      "supplied": ["run_id", "forecast_year", "claimed_issued_at_utc", "model_sha256", "noaa_sha256", "prediction_ledger_sha256", "local_manifest_sha256", "source_object_key", "predictions_object_key", "forecast_count", "first_forecast_date", "last_forecast_date"],
      "server": ["accepted_at_utc", "shadow_only", "no_actual_outcomes_used", "source_kind"]
    },
    "forecast_predictions": {
      "supplied": ["prediction_id", "run_id", "forecast_date_local", "predicted_retained_chinook_cpue", "fixed_seasonal_baseline_cpue", "tide_high_ft", "tide_low_ft", "tide_range_ft", "regulation_status"],
      "server": ["accepted_at_utc"]
    },
    "wdfw_2027_daily_candidates": {
      "supplied": ["candidate_id", "capture_id", "forecast_date_local", "parser_version", "source_strata", "sampled_strata", "sample_status", "chinook_kept", "sampled_anglers", "observed_retained_cpue"],
      "server": ["accepted_at_utc", "scoring_approved"]
    },
    "provisional_2027_evaluation_snapshots": {
      "supplied": ["snapshot_id", "evaluation_version", "model_sha256", "scoring_status", "scoring_approved", "coverage_days", "eligible_forecast_days", "observed_candidate_days", "paired_diagnostic_days", "revision_conflict_days", "provisional_model_mae", "provisional_baseline_mae", "evidence"],
      "server": ["accepted_at_utc"]
    }
  }
  $json$;
  tbl text;
  live_cols text[];
  want text[];
  missing text[];
  extra text[];
  rls_ok boolean;
begin
  for tbl in select jsonb_object_keys(expected) loop
    if not exists (
      select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
      where n.nspname = 'chrome_ai' and c.relname = tbl and c.relkind in ('r','p')
    ) then
      raise exception 'preflight failed: chrome_ai.% does not exist (live catalog drift)', tbl;
    end if;

    select coalesce(array_agg(column_name order by ordinal_position), '{}')
      into live_cols
      from information_schema.columns
     where table_schema = 'chrome_ai' and table_name = tbl;

    select array(select jsonb_array_elements_text(expected->tbl->'supplied')
                 union
                 select jsonb_array_elements_text(expected->tbl->'server'))
      into want;

    select array(select unnest(want) except select unnest(live_cols)) into missing;
    select array(select unnest(live_cols) except select unnest(want)) into extra;
    if missing is not null and array_length(missing, 1) > 0 then
      raise exception 'preflight failed: chrome_ai.% missing expected columns % (live catalog drift)', tbl, missing;
    end if;
    if extra is not null and array_length(extra, 1) > 0 then
      raise exception 'preflight failed: chrome_ai.% has unclassified columns % (live catalog drift; refuse to proceed)', tbl, extra;
    end if;

    select c.relrowsecurity and c.relforcerowsecurity into rls_ok
      from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = 'chrome_ai' and c.relname = tbl;
    if not coalesce(rls_ok, false) then
      raise exception 'preflight failed: chrome_ai.% does not have RLS enabled and forced', tbl;
    end if;

    if not has_table_privilege('chrome_ai_forecast_writer', format('chrome_ai.%I', tbl), 'INSERT') then
      raise exception 'preflight failed: chrome_ai_forecast_writer lacks table-level INSERT on % (reported live pattern not present; refuse to rewrite grants)', tbl;
    end if;
  end loop;
end $$;

-- Change: revoke table-wide INSERT, then grant only the columns the application
-- supplies. Server-assigned columns are omitted so defaults (clock_timestamp(),
-- generated byte_count, fixed status/kind/shadow flags) always apply.
revoke insert on chrome_ai.private_artifacts, chrome_ai.source_blobs, chrome_ai.source_captures,
  chrome_ai.forecast_issuances, chrome_ai.forecast_predictions,
  chrome_ai.wdfw_2027_daily_candidates, chrome_ai.provisional_2027_evaluation_snapshots
  from chrome_ai_forecast_writer;

grant insert (sha256, artifact_type, content) on chrome_ai.private_artifacts to chrome_ai_forecast_writer;
grant insert (sha256, content) on chrome_ai.source_blobs to chrome_ai_forecast_writer;
grant insert (capture_id, source_key, source_url, sha256, retrieved_at_utc, metadata) on chrome_ai.source_captures to chrome_ai_forecast_writer;
grant insert (run_id, forecast_year, claimed_issued_at_utc, model_sha256, noaa_sha256, prediction_ledger_sha256,
  local_manifest_sha256, source_object_key, predictions_object_key, forecast_count, first_forecast_date, last_forecast_date)
  on chrome_ai.forecast_issuances to chrome_ai_forecast_writer;
grant insert (prediction_id, run_id, forecast_date_local, predicted_retained_chinook_cpue, fixed_seasonal_baseline_cpue,
  tide_high_ft, tide_low_ft, tide_range_ft, regulation_status) on chrome_ai.forecast_predictions to chrome_ai_forecast_writer;
grant insert (candidate_id, capture_id, forecast_date_local, parser_version, source_strata, sampled_strata, sample_status,
  chinook_kept, sampled_anglers, observed_retained_cpue) on chrome_ai.wdfw_2027_daily_candidates to chrome_ai_forecast_writer;
grant insert (snapshot_id, evaluation_version, model_sha256, scoring_status, scoring_approved, coverage_days,
  eligible_forecast_days, observed_candidate_days, paired_diagnostic_days, revision_conflict_days, provisional_model_mae,
  provisional_baseline_mae, evidence) on chrome_ai.provisional_2027_evaluation_snapshots to chrome_ai_forecast_writer;

-- Post-change checks: fail if any server-assigned column remains insertable, or
-- if a writer-supplied column lost INSERT. Uses effective privileges.
do $$
declare
  checks constant text[][] := array[
    array['private_artifacts', 'sha256', 'true'],
    array['private_artifacts', 'byte_count', 'false'],
    array['private_artifacts', 'stored_at_utc', 'false'],
    array['source_blobs', 'content', 'true'],
    array['source_blobs', 'byte_count', 'false'],
    array['source_captures', 'metadata', 'true'],
    array['source_captures', 'accepted_at_utc', 'false'],
    array['source_captures', 'data_status', 'false'],
    array['forecast_issuances', 'run_id', 'true'],
    array['forecast_issuances', 'accepted_at_utc', 'false'],
    array['forecast_issuances', 'source_kind', 'false'],
    array['forecast_issuances', 'shadow_only', 'false'],
    array['forecast_issuances', 'no_actual_outcomes_used', 'false'],
    array['forecast_predictions', 'prediction_id', 'true'],
    array['forecast_predictions', 'accepted_at_utc', 'false'],
    array['wdfw_2027_daily_candidates', 'candidate_id', 'true'],
    array['wdfw_2027_daily_candidates', 'accepted_at_utc', 'false'],
    array['wdfw_2027_daily_candidates', 'scoring_approved', 'false'],
    array['provisional_2027_evaluation_snapshots', 'snapshot_id', 'true'],
    array['provisional_2027_evaluation_snapshots', 'scoring_approved', 'true'],
    array['provisional_2027_evaluation_snapshots', 'accepted_at_utc', 'false']
  ];
  i int;
  ok boolean;
begin
  for i in 1..array_length(checks, 1) loop
    execute format('select has_column_privilege(%L, %L, %L, %L)',
                   'chrome_ai_forecast_writer',
                   'chrome_ai.' || checks[i][1],
                   checks[i][2],
                   'INSERT') into ok;
    if ok::text <> checks[i][3] then
      raise exception 'post-check failed: chrome_ai.%.% INSERT expected % got %',
        checks[i][1], checks[i][2], checks[i][3], ok;
    end if;
  end loop;
end $$;

-- Rollback (run only if the change must be reversed; restores the reported
-- prior table-wide INSERT pattern). Not executed by this script.
-- revoke insert on chrome_ai.private_artifacts, chrome_ai.source_blobs, chrome_ai.source_captures,
--   chrome_ai.forecast_issuances, chrome_ai.forecast_predictions,
--   chrome_ai.wdfw_2027_daily_candidates, chrome_ai.provisional_2027_evaluation_snapshots
--   from chrome_ai_forecast_writer;
-- grant insert on chrome_ai.private_artifacts, chrome_ai.source_blobs, chrome_ai.source_captures,
--   chrome_ai.forecast_issuances, chrome_ai.forecast_predictions,
--   chrome_ai.wdfw_2027_daily_candidates, chrome_ai.provisional_2027_evaluation_snapshots
--   to chrome_ai_forecast_writer;
