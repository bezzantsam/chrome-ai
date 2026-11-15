-- 0005 the scheduled-job credential (`chrome_ai_forecast_writer`): least privilege, written down.
-- RECONSTRUCTED from what the code does (docs describe "only SELECT and INSERT grants with scoped RLS policies"; the actual
-- grants and policies are not in version control). Differences from a plain table-level INSERT, all additive hardening:
-- INSERT is granted per COLUMN and omits every server-assigned column (accepted_at_utc, stored_at_utc, data_status,
-- shadow_only, no_actual_outcomes_used, source_kind, scoring_approved where the code never sets it), so a stolen writer
-- credential cannot supply a backdated server acceptance time; the defaults (clock_timestamp()) always apply.
-- The writer gets no UPDATE, DELETE, TRUNCATE, REFERENCES or TRIGGER privilege on anything, owns nothing, cannot create objects.
revoke all on schema chrome_ai from public, anon, authenticated;
revoke all on all tables in schema chrome_ai from public, anon, authenticated, chrome_ai_forecast_writer;
alter default privileges in schema chrome_ai revoke all on tables from public, anon, authenticated;
alter default privileges in schema chrome_ai revoke all on functions from public, anon, authenticated;
revoke all on all functions in schema chrome_ai from public, anon, authenticated, chrome_ai_forecast_writer;

grant usage on schema chrome_ai to chrome_ai_forecast_writer;
grant usage on schema extensions to chrome_ai_forecast_writer;   -- extensions.digest() is used to verify stored bytes

grant select on chrome_ai.project_identity, chrome_ai.model_versions, chrome_ai.private_artifacts,
  chrome_ai.source_blobs, chrome_ai.source_captures, chrome_ai.forecast_issuances, chrome_ai.forecast_predictions,
  chrome_ai.wdfw_2027_daily_candidates, chrome_ai.provisional_2027_evaluation_snapshots to chrome_ai_forecast_writer;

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

-- model_versions and project_identity are written once by the owner-run importer (chrome_ai.cloud_import): no writer INSERT.
do $$
declare t text;
begin
  foreach t in array array['project_identity','model_versions','private_artifacts','source_blobs','source_captures',
      'forecast_issuances','forecast_predictions','wdfw_2027_daily_candidates','provisional_2027_evaluation_snapshots']
  loop
    execute format('drop policy if exists %I on chrome_ai.%I', 'writer_select', t);
    execute format('create policy writer_select on chrome_ai.%I for select to chrome_ai_forecast_writer using (true)', t);
  end loop;
  foreach t in array array['private_artifacts','source_blobs','source_captures','forecast_issuances','forecast_predictions',
      'wdfw_2027_daily_candidates','provisional_2027_evaluation_snapshots']
  loop
    execute format('drop policy if exists %I on chrome_ai.%I', 'writer_insert', t);
    execute format('create policy writer_insert on chrome_ai.%I for insert to chrome_ai_forecast_writer with check (true)', t);
  end loop;
end $$;
