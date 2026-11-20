-- PROPOSAL ONLY. Apply to the existing Chrome-AI ledger only after owner review.
-- Baseline: retained backup 44381251313, schema.json.
-- Run before enabling the v2 evaluator. Keep this widening if rolling the writer back to v1.
-- This is one atomic statement. The original validated check must match exactly.
do $$
begin
  perform pg_catalog.set_config('lock_timeout', '5s', true);
  lock table chrome_ai.provisional_2027_evaluation_snapshots in access exclusive mode;

  if not exists (
    select 1
    from pg_catalog.pg_constraint
    where conrelid = 'chrome_ai.provisional_2027_evaluation_snapshots'::regclass
      and conname = 'provisional_2027_evaluation_snapshots_evaluation_version_check'
      and contype = 'c'
      and convalidated
      and pg_catalog.pg_get_constraintdef(oid) =
        'CHECK ((evaluation_version = ''seven-day-retained-chinook-v1''::text))'
  ) then
    raise exception 'Expected validated Chrome-AI v1 evaluation version check';
  end if;

  alter table chrome_ai.provisional_2027_evaluation_snapshots
    drop constraint provisional_2027_evaluation_snapshots_evaluation_version_check,
    add constraint provisional_2027_evaluation_snapshots_evaluation_version_check
      check (evaluation_version in ('seven-day-retained-chinook-v1', 'seven-day-retained-chinook-v2'));
end
$$;
