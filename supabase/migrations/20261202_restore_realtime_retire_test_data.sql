-- Restore the realtime feed and retire synthetic test data (2026-12-02)
--
-- The integrity test harness had emptied the supabase_realtime publication.
-- Both apps subscribe to these four tables, as the original contract
-- (20260830_04) set up.
do $$
declare t text;
begin
  foreach t in array array['source','current_offer','claim','evidence'] loop
    if not exists (select 1 from pg_publication_tables
                   where pubname='supabase_realtime' and schemaname='public' and tablename=t) then
      execute format('alter publication supabase_realtime add table public.%I', t);
    end if;
  end loop;
end $$;

-- Synthetic test stalls and food left by the harness: deactivate, don't
-- delete (ledger history is preserved, and the archive keeps a copy).
-- The owner's own test stall ("Provision Synthetic Test Business") is kept.
update public.source set active = false
 where source_type = 'prototype' and name ilike 'synthetic%';
update public.food set active = false
 where common_name = 'Synthetic potatoes';
