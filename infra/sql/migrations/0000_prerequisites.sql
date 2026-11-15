-- 0000 prerequisites (idempotent). On the real Supabase project these roles and the extensions schema already exist and this
-- file changes nothing; on an empty PostgreSQL it supplies them so the ledger schema can be rebuilt (disaster recovery, CI).
-- It creates NO login credential: roles are NOLOGIN; the writer's password is set out of band (chrome_ai.setup_forecast_secret).
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'chrome_ai_forecast_writer') then
    create role chrome_ai_forecast_writer nologin nosuperuser nocreatedb nocreaterole noinherit noreplication nobypassrls;
  end if;
end $$;
create schema if not exists extensions;
create extension if not exists pgcrypto with schema extensions;
