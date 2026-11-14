-- 0004 additive hardening, NOT in the deployed schema until the owner applies it: row-level BEFORE UPDATE/DELETE triggers do
-- not fire on TRUNCATE, so a role holding TRUNCATE (or the owner) could empty a ledger table without tripping them. A
-- statement-level BEFORE TRUNCATE trigger rejects it for everyone, including the owner (who can still drop the trigger on
-- purpose; that residual is covered by the hash chain, anchors and the offsite backup, not by this file).
do $$
declare t text;
begin
  foreach t in array array['project_identity','model_versions','private_artifacts','source_blobs','source_captures',
      'forecast_issuances','forecast_predictions','wdfw_2027_daily_candidates','provisional_2027_evaluation_snapshots']
  loop
    execute format('drop trigger if exists %I on chrome_ai.%I', t || '_no_truncate', t);
    execute format('create trigger %I before truncate on chrome_ai.%I for each statement execute function chrome_ai.reject_ledger_mutation()',
                   t || '_no_truncate', t);
  end loop;
end $$;
