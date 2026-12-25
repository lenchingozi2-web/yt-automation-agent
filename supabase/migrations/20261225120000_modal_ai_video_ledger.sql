-- MANUAL STEP: apply this migration in the Supabase SQL Editor before enabling
-- any Modal reservation or usage-ledger integration. It is not auto-applied.

create table if not exists public.modal_usage_ledger (
  id uuid primary key default gen_random_uuid(),
  month_key text not null,
  video_id text,
  request_id text,
  scene_number int,
  beat_index int,
  gpu_type text not null,
  gpu_seconds numeric(10,3) not null default 0,
  estimated_usd numeric(10,4) not null default 0,
  actual_usd numeric(10,4),
  status text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists modal_usage_ledger_month_status_idx
  on public.modal_usage_ledger (month_key, status);
create index if not exists modal_usage_ledger_video_id_idx
  on public.modal_usage_ledger (video_id);
create unique index if not exists modal_usage_ledger_request_id_uidx
  on public.modal_usage_ledger (request_id)
  where request_id is not null;

alter table public.modal_usage_ledger enable row level security;
revoke all on public.modal_usage_ledger from public, anon, authenticated;
grant select, insert, update on public.modal_usage_ledger to service_role;

comment on table public.modal_usage_ledger is
  'Service-role-only Modal AI video reservations and measured usage; apply migration manually in Supabase SQL Editor.';
comment on column public.modal_usage_ledger.estimated_usd is
  'Conservative pre-flight reservation; may be replaced with actual_usd after a measured run.';
comment on column public.modal_usage_ledger.actual_usd is
  'Measured Modal compute cost when available; null means use estimated_usd for conservative accounting.';

-- Serialize reservations per UTC billing month. The advisory lock closes the
-- preflight/read + insert race between simultaneous API requests; the partial
-- unique index makes a request retry idempotent as a second line of defense.
create or replace function public.reserve_modal_usage(
  p_month_key text,
  p_request_id text,
  p_video_id text,
  p_gpu_type text,
  p_gpu_seconds numeric,
  p_estimated_usd numeric,
  p_hard_cap_usd numeric
)
returns table(allowed boolean, reservation_id uuid, projected_usd numeric, duplicate boolean)
language plpgsql
security invoker
set search_path = ''
as $$
declare
  existing_id uuid;
  month_total numeric(12,4);
  new_id uuid;
begin
  if p_month_key !~ '^\d{4}-\d{2}$'
     or p_request_id is null or btrim(p_request_id) = ''
     or p_gpu_type is null or btrim(p_gpu_type) = ''
     or p_gpu_seconds < 0 or p_estimated_usd < 0 or p_hard_cap_usd <= 0 then
    raise exception 'Invalid Modal usage reservation';
  end if;

  perform pg_catalog.pg_advisory_xact_lock(
    pg_catalog.hashtextextended('modal_usage_ledger:' || p_month_key, 0)
  );

  select ledger.id into existing_id
  from public.modal_usage_ledger as ledger
  where ledger.request_id = p_request_id;
  if found then
    select coalesce(sum(coalesce(ledger.actual_usd, ledger.estimated_usd)), 0)
      into month_total
    from public.modal_usage_ledger as ledger
    where ledger.month_key = p_month_key;
    return query select true, existing_id, month_total, true;
    return;
  end if;

  select coalesce(sum(coalesce(ledger.actual_usd, ledger.estimated_usd)), 0)
    into month_total
  from public.modal_usage_ledger as ledger
  where ledger.month_key = p_month_key;

  if month_total + p_estimated_usd > p_hard_cap_usd then
    return query select false, null::uuid, month_total + p_estimated_usd, false;
    return;
  end if;

  insert into public.modal_usage_ledger (
    month_key, video_id, request_id, gpu_type, gpu_seconds,
    estimated_usd, status, created_at, updated_at
  ) values (
    p_month_key, p_video_id, p_request_id, p_gpu_type, p_gpu_seconds,
    p_estimated_usd, 'reserved', now(), now()
  ) returning id into new_id;

  return query select true, new_id, month_total + p_estimated_usd, false;
end;
$$;

revoke all on function public.reserve_modal_usage(text, text, text, text, numeric, numeric, numeric)
  from public, anon, authenticated;
grant execute on function public.reserve_modal_usage(text, text, text, text, numeric, numeric, numeric)
  to service_role;
