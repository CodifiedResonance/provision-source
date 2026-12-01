-- DRAFT: offline-first foundation for Provision. NOT APPLIED.
-- Design: design/offline-first/README.md
--
-- Principles: every phone action is an append, IDs are made on the phone,
-- and both clocks are recorded (asserted_at = device, recorded_at = server).

-- 1. Ledger: server receipt time, and a guard on device clocks -------------
alter table public.provision_event
  add column if not exists recorded_at timestamptz not null default now();

create or replace function public.guard_device_clock()
returns trigger language plpgsql set search_path = public as $$
begin
  if new.asserted_at > now() + interval '5 minutes' then
    raise exception 'DEVICE_CLOCK_AHEAD' using errcode = '22007';
  end if;
  if new.asserted_at < now() - interval '14 days' then
    raise exception 'OFFLINE_TOO_LONG' using errcode = '22007';
  end if;
  return new;
end $$;

drop trigger if exists provision_event_clock_guard on public.provision_event;
create trigger provision_event_clock_guard
before insert on public.provision_event
for each row execute function public.guard_device_clock();

-- The offer projection already orders by asserted_at
-- (where excluded.asserted_at >= current_offer.asserted_at), so an older event
-- that syncs late cannot overwrite a newer one. No change needed there.

-- 2. Order decisions as appends ----------------------------------------------
-- The phone inserts a decision. A trigger applies it through the existing,
-- tested functions. If it can't be applied (for example the customer
-- cancelled while the trader was offline), the row is still stored, with
-- outcome = 'rejected', so the phone's upload queue never jams.
create table if not exists public.claim_decision (
  id             uuid primary key,                 -- made on the phone
  claim_id       uuid not null references public.claim(id),
  source_id      uuid not null references public.source(id),
  decision       text not null check (decision in ('accept','decline','fulfil')),
  decided_at     timestamptz not null,             -- device time of the tap
  decided_by     uuid not null default auth.uid() references auth.users(id),
  recorded_at    timestamptz not null default now(),
  outcome        text not null default 'pending'
                 check (outcome in ('pending','applied','superseded','rejected')),
  outcome_reason text
);
create index if not exists claim_decision_claim_idx on public.claim_decision(claim_id);
create index if not exists claim_decision_source_idx on public.claim_decision(source_id);
alter table public.claim_decision enable row level security;

create policy claim_decision_member_read on public.claim_decision
  for select to authenticated using (public.is_source_member(source_id));

create policy claim_decision_operator_insert on public.claim_decision
  for insert to authenticated with check (
    decided_by = auth.uid()
    and public.has_source_role(source_id, array['owner','admin','editor']::text[])
    and exists (select 1 from public.claim c where c.id = claim_id and c.source_id = claim_decision.source_id)
  );

grant select, insert on public.claim_decision to authenticated;

create or replace function public.apply_claim_decision()
returns trigger language plpgsql security definer set search_path = public as $$
declare v_status text;
begin
  perform public.guard_device_clock_at(new.decided_at);
  select status into v_status from public.claim where id = new.claim_id for update;

  -- Already in the state this decision leads to (e.g. decided on two phones).
  if (new.decision = 'accept'  and v_status = 'accepted')
  or (new.decision = 'decline' and v_status = 'declined')
  or (new.decision = 'fulfil'  and v_status = 'fulfilled') then
    new.outcome := 'superseded';
    new.outcome_reason := 'already ' || v_status;
    return new;
  end if;

  begin
    if new.decision in ('accept','decline') then
      perform public.respond_to_claim(new.claim_id, new.decision = 'accept');
    else
      perform public.fulfil_claim(new.claim_id);
    end if;
    new.outcome := 'applied';
  exception when others then
    new.outcome := 'rejected';
    new.outcome_reason := sqlerrm;
  end;
  return new;
end $$;

-- Small helper so decisions get the same clock guard as ledger events.
create or replace function public.guard_device_clock_at(p_at timestamptz)
returns void language plpgsql set search_path = public as $$
begin
  if p_at > now() + interval '5 minutes' then raise exception 'DEVICE_CLOCK_AHEAD' using errcode = '22007'; end if;
  if p_at < now() - interval '14 days'  then raise exception 'OFFLINE_TOO_LONG'   using errcode = '22007'; end if;
end $$;

drop trigger if exists claim_decision_apply on public.claim_decision;
create trigger claim_decision_apply
before insert on public.claim_decision
for each row execute function public.apply_claim_decision();

create or replace function public.prevent_claim_decision_change()
returns trigger language plpgsql as $$
begin raise exception 'claim_decision is append-only'; end $$;

drop trigger if exists claim_decision_append_only on public.claim_decision;
create trigger claim_decision_append_only
before update or delete on public.claim_decision
for each row execute function public.prevent_claim_decision_change();

-- TODO before applying: respond_to_claim checks expiry against now(). A
-- decision tapped before expiry that syncs after it would be rejected.
-- Option: pass decided_at through, and judge expiry against
-- least(decided_at, now()) within the clock guard window.

-- 3. Device keys (ready for signed order codes and stamps) -----------------
create table if not exists public.device_key (
  id             uuid primary key,                 -- made on the phone
  user_id        uuid not null default auth.uid() references auth.users(id),
  source_id      uuid references public.source(id),-- set when the key signs for a stall
  public_key_jwk jsonb not null,                   -- ECDSA P-256; private key never leaves the phone
  label          text,
  created_at     timestamptz not null default now(),
  revoked_at     timestamptz
);
alter table public.device_key enable row level security;

-- Public keys are public: anyone can check a signature offline.
create policy device_key_public_read on public.device_key
  for select to anon, authenticated using (revoked_at is null or user_id = auth.uid());
create policy device_key_own_insert on public.device_key
  for insert to authenticated with check (
    user_id = auth.uid()
    and (source_id is null or public.has_source_role(source_id, array['owner','admin','editor']::text[]))
  );
create policy device_key_own_revoke on public.device_key
  for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

grant select on public.device_key to anon, authenticated;
grant insert, update (revoked_at, label) on public.device_key to authenticated;

-- 4. PowerSync replication -----------------------------------------------------
-- Run by hand. Set the password in the dashboard, never in git.
--
-- create role powersync_role with replication bypassrls login password '<set-by-hand>';
-- grant select on public.food, public.source, public.source_member, public.lot,
--   public.provision_event, public.current_offer, public.claim,
--   public.claim_decision, public.evidence, public.device_key to powersync_role;
-- create publication powersync for table public.food, public.source,
--   public.source_member, public.lot, public.provision_event,
--   public.current_offer, public.claim, public.claim_decision,
--   public.evidence, public.device_key;
