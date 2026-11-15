-- ============================================================================
-- PROPOSAL ONLY. NOT APPLIED. DO NOT RUN AGAINST PRODUCTION WITHOUT A SEPARATE
-- REVIEW AND AN EXPLICIT OWNER DECISION.
--
-- Narrows chrome_ai_forecast_writer from table-wide INSERT on the seven
-- writable tables to the columns the application actually supplies. Server-
-- assigned columns stay denied.
--
-- Atomicity: the change is one DO block. Any preflight or post-check failure
-- raises, which aborts the block's transaction before any privilege change is
-- committed. Do not split this block. Run with ON_ERROR_STOP.
--
-- Live-schema status: a read-only catalog review found table-wide INSERT and
-- reported drift from expected_schema.json. The session-pooler CLI has not
-- run. This script fails closed on column drift, missing defaults, missing
-- FORCE RLS, PUBLIC grants, writer ownership, role membership, and
-- SECURITY DEFINER functions the writer can execute. It does not assume the
-- reconstructed migrations match production.
--
-- Rollback: a successful run records the exact prior INSERT ACLs in
-- chrome_ai._proposal_0006_prior_insert_grants. The rollback block at the
-- bottom restores those exact grants. It is not executed by this script.
-- ============================================================================

-- Change (atomic). Raises on any unsafe condition; the raise aborts this
-- block, so no REVOKE/GRANT survives a failed preflight.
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
  col text;
  live_cols text[];
  want text[];
  missing text[];
  extra text[];
  rls_ok boolean;
  has_default boolean;
  is_generated text;
  is_nullable text;
  owner name;
  public_insert boolean;
  member_of text;
  secdef text;
begin
  -- Role must exist, own nothing, and be a member of nothing (SET ROLE path).
  if not exists (select 1 from pg_roles where rolname = 'chrome_ai_forecast_writer') then
    raise exception 'preflight failed: chrome_ai_forecast_writer does not exist';
  end if;
  -- ownership of tables
  for tbl in select jsonb_object_keys(expected) loop
    select pg_get_userbyid(c.relowner) into owner
      from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = 'chrome_ai' and c.relname = tbl;
    if owner = 'chrome_ai_forecast_writer' then
      raise exception 'preflight failed: chrome_ai_forecast_writer owns chrome_ai.% (ownership bypasses grants)', tbl;
    end if;
  end loop;
  select string_agg(pg_get_userbyid(roleid), ',') into member_of
    from pg_auth_members where member = (select oid from pg_roles where rolname = 'chrome_ai_forecast_writer');
  if member_of is not null then
    raise exception 'preflight failed: chrome_ai_forecast_writer is a member of % (SET ROLE path)', member_of;
  end if;

  -- No SECURITY DEFINER function the writer can execute.
  select string_agg(p.proname, ',') into secdef
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace
   where n.nspname = 'chrome_ai' and p.prosecdef
     and has_function_privilege('chrome_ai_forecast_writer', p.oid, 'EXECUTE');
  if secdef is not null then
    raise exception 'preflight failed: writer can execute SECURITY DEFINER function(s) %', secdef;
  end if;

  for tbl in select jsonb_object_keys(expected) loop
    if not exists (
      select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
      where n.nspname = 'chrome_ai' and c.relname = tbl and c.relkind in ('r','p')
    ) then
      raise exception 'preflight failed: chrome_ai.% does not exist (live catalog drift)', tbl;
    end if;

    select coalesce(array_agg(column_name order by ordinal_position), '{}') into live_cols
      from information_schema.columns where table_schema = 'chrome_ai' and table_name = tbl;
    select array(select jsonb_array_elements_text(expected->tbl->'supplied')
                 union select jsonb_array_elements_text(expected->tbl->'server')) into want;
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

    -- Server-assigned columns must have a default or be generated, or the
    -- narrowed INSERT cannot succeed and the application paths break.
    for col in select jsonb_array_elements_text(expected->tbl->'server') loop
      select c.column_default is not null, c.is_generated, c.is_nullable
        into has_default, is_generated, is_nullable
        from information_schema.columns c
       where c.table_schema = 'chrome_ai' and c.table_name = tbl and c.column_name = col;
      if is_generated <> 'ALWAYS' and not has_default and is_nullable = 'NO' then
        raise exception 'preflight failed: chrome_ai.%.% is NOT NULL, not generated, and has no default', tbl, col;
      end if;
    end loop;

    -- Table-wide INSERT must be present (reported live pattern). Column-only
    -- grants do not satisfy this: has_table_privilege is false for them on
    -- PostgreSQL 15, and we also require an ACL entry with no column list.
    if not has_table_privilege('chrome_ai_forecast_writer', format('chrome_ai.%I', tbl), 'INSERT') then
      raise exception 'preflight failed: chrome_ai_forecast_writer lacks table-level INSERT on % (reported live pattern not present)', tbl;
    end if;
    if not exists (
      select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
      where n.nspname = 'chrome_ai' and c.relname = tbl
        and a.privilege_type = 'INSERT' and pg_get_userbyid(a.grantee) = 'chrome_ai_forecast_writer'
    ) then
      raise exception 'preflight failed: chrome_ai.% has no table-level INSERT ACL for the writer', tbl;
    end if;

    -- PUBLIC must not have INSERT (survives a REVOKE from the writer).
    select exists (
      select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
      where n.nspname = 'chrome_ai' and c.relname = tbl
        and a.privilege_type = 'INSERT' and a.grantee = 0
    ) into public_insert;
    if public_insert then
      raise exception 'preflight failed: PUBLIC has INSERT on chrome_ai.%', tbl;
    end if;
  end loop;

  -- Capture exact prior INSERT ACLs (table-level and column-level) so rollback
  -- restores them rather than assuming every table had the same grant.
  create table if not exists chrome_ai._proposal_0006_prior_insert_grants (
    captured_at timestamptz not null default clock_timestamp(),
    table_name text not null,
    column_name text not null default '',
    grantee text not null,
    primary key (table_name, column_name, grantee)
  );
  delete from chrome_ai._proposal_0006_prior_insert_grants;
  insert into chrome_ai._proposal_0006_prior_insert_grants (table_name, column_name, grantee)
  select c.relname, '', pg_get_userbyid(a.grantee)
    from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
   where n.nspname = 'chrome_ai' and a.privilege_type = 'INSERT'
     and c.relname in (select jsonb_object_keys(expected));
  insert into chrome_ai._proposal_0006_prior_insert_grants (table_name, column_name, grantee)
  select c.relname, t.attname, pg_get_userbyid(a.grantee)
    from pg_attribute t join pg_class c on c.oid = t.attrelid
    join pg_namespace n on n.oid = c.relnamespace, aclexplode(t.attacl) a
   where n.nspname = 'chrome_ai' and a.privilege_type = 'INSERT' and not t.attisdropped
     and c.relname in (select jsonb_object_keys(expected));

  -- Change: revoke table-wide INSERT, then grant only supplied columns.
  for tbl in select jsonb_object_keys(expected) loop
    execute format('revoke insert on chrome_ai.%I from chrome_ai_forecast_writer', tbl);
    execute format('grant insert (%s) on chrome_ai.%I to chrome_ai_forecast_writer',
      (select string_agg(quote_ident(x), ', ') from jsonb_array_elements_text(expected->tbl->'supplied') x), tbl);
  end loop;

  -- Post-check: supplied columns insertable, server-assigned columns not.
  for tbl in select jsonb_object_keys(expected) loop
    for col in select jsonb_array_elements_text(expected->tbl->'supplied') loop
      if not has_column_privilege('chrome_ai_forecast_writer', format('chrome_ai.%I', tbl), col, 'INSERT') then
        raise exception 'post-check failed: chrome_ai.%.% lost INSERT', tbl, col;
      end if;
    end loop;
    for col in select jsonb_array_elements_text(expected->tbl->'server') loop
      if has_column_privilege('chrome_ai_forecast_writer', format('chrome_ai.%I', tbl), col, 'INSERT') then
        raise exception 'post-check failed: chrome_ai.%.% still insertable', tbl, col;
      end if;
    end loop;
  end loop;
end $$;

-- ============================================================================
-- ROLLBACK. Not executed above. Run only to reverse a successful application.
-- Restores the exact prior INSERT grants recorded in
-- chrome_ai._proposal_0006_prior_insert_grants. Does not assume every table
-- started with table-wide INSERT.
-- ============================================================================
-- do $$
-- declare r record;
-- begin
--   if not exists (select 1 from chrome_ai._proposal_0006_prior_insert_grants) then
--     raise exception 'rollback refused: no prior-grant snapshot';
--   end if;
--   for r in select distinct table_name from chrome_ai._proposal_0006_prior_insert_grants loop
--     execute format('revoke insert on chrome_ai.%I from chrome_ai_forecast_writer', r.table_name);
--   end loop;
--   for r in select table_name, column_name, grantee from chrome_ai._proposal_0006_prior_insert_grants
--             where grantee = 'chrome_ai_forecast_writer' loop
--     if r.column_name = '' then
--       execute format('grant insert on chrome_ai.%I to chrome_ai_forecast_writer', r.table_name);
--     else
--       execute format('grant insert (%I) on chrome_ai.%I to chrome_ai_forecast_writer', r.column_name, r.table_name);
--     end if;
--   end loop;
-- end $$;
