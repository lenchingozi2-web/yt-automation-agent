-- Phase 4: Remote LenxiQ MCP Server & YouTube Channel Optimization Loop
-- Creates public.mcp_audit_logs and public.channel_optimization_proposals
-- with owner-scoped Row-Level Security aligned with public.podcast_visual_assets.

create table if not exists public.mcp_audit_logs (
  id uuid primary key default gen_random_uuid(),
  owner_email text not null check (char_length(btrim(owner_email)) > 0),
  tool_name text not null check (char_length(btrim(tool_name)) between 1 and 120),
  status text not null check (status in ('ok', 'error', 'blocked')),
  summary text not null default '',
  meta jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists mcp_audit_logs_owner_created_idx
  on public.mcp_audit_logs (lower(owner_email), created_at desc);

create index if not exists mcp_audit_logs_owner_tool_status_created_idx
  on public.mcp_audit_logs (lower(owner_email), tool_name, status, created_at desc);

alter table public.mcp_audit_logs enable row level security;

drop policy if exists mcp_audit_logs_select_own on public.mcp_audit_logs;
create policy mcp_audit_logs_select_own
  on public.mcp_audit_logs
  for select
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists mcp_audit_logs_insert_own on public.mcp_audit_logs;
create policy mcp_audit_logs_insert_own
  on public.mcp_audit_logs
  for insert
  to authenticated
  with check (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

comment on table public.mcp_audit_logs is
  'Audit trail and daily job-cap ledger for LenxiQ MCP (/api/mcp) tool invocations (never stores secrets).';

create table if not exists public.channel_optimization_proposals (
  id uuid primary key default gen_random_uuid(),
  owner_email text not null check (char_length(btrim(owner_email)) > 0),
  video_id text not null default '' check (video_id = '' or video_id ~ '^[A-Za-z0-9_-]{11}$'),
  proposal_type text not null check (
    proposal_type in (
      'title_swap',
      'thumbnail_swap',
      'description_update',
      'hook_improvement',
      'next_topic_plan'
    )
  ),
  title text not null check (char_length(btrim(title)) between 1 and 180),
  summary text not null default '',
  hook_diagnosis text not null default '',
  suggested_changes jsonb not null default '{}'::jsonb,
  expected_impact text not null default '',
  status text not null default 'pending' check (
    status in ('pending', 'approved', 'applied', 'dismissed', 'failed')
  ),
  decision_note text not null default '',
  decided_by text,
  decided_at timestamptz,
  applied_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create or replace function public.set_channel_optimization_proposals_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists channel_optimization_proposals_set_updated_at on public.channel_optimization_proposals;
create trigger channel_optimization_proposals_set_updated_at
  before update on public.channel_optimization_proposals
  for each row
  execute function public.set_channel_optimization_proposals_updated_at();

create index if not exists channel_optimization_proposals_owner_status_idx
  on public.channel_optimization_proposals (lower(owner_email), status, created_at desc);

create index if not exists channel_optimization_proposals_video_idx
  on public.channel_optimization_proposals (video_id)
  where video_id <> '';

alter table public.channel_optimization_proposals enable row level security;

drop policy if exists channel_optimization_proposals_select_own on public.channel_optimization_proposals;
create policy channel_optimization_proposals_select_own
  on public.channel_optimization_proposals
  for select
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists channel_optimization_proposals_insert_own on public.channel_optimization_proposals;
create policy channel_optimization_proposals_insert_own
  on public.channel_optimization_proposals
  for insert
  to authenticated
  with check (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists channel_optimization_proposals_update_own on public.channel_optimization_proposals;
create policy channel_optimization_proposals_update_own
  on public.channel_optimization_proposals
  for update
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))))
  with check (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists channel_optimization_proposals_delete_own on public.channel_optimization_proposals;
create policy channel_optimization_proposals_delete_own
  on public.channel_optimization_proposals
  for delete
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

comment on table public.channel_optimization_proposals is
  'Approve-first YouTube optimization recommendations submitted by Jarvis/MCP for 1-tap human review.';
