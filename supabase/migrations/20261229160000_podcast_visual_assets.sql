-- Phase 1: Semantic Podcast Asset Vault (podcast_visual_assets)
-- Idempotent migration aligned with LenxiQ Studio Supabase tables & RLS best practices.

create table if not exists public.podcast_visual_assets (
  id uuid primary key default gen_random_uuid(),
  owner_email text not null check (char_length(btrim(owner_email)) > 0),
  r2_key text not null unique check (char_length(btrim(r2_key)) > 0),
  filename text not null check (char_length(btrim(filename)) between 1 and 255),
  mime_type text not null check (char_length(btrim(mime_type)) > 0),
  width integer check (width is null or width > 0),
  height integer check (height is null or height > 0),
  title text not null check (char_length(btrim(title)) between 1 and 180),
  category text not null default 'other' check (
    category in (
      'histology_slide',
      'anatomy_model',
      'diagram',
      'clinical_image',
      'pathway_chart',
      'other'
    )
  ),
  organ_system text not null default '',
  stain_or_modality text not null default '',
  primary_concepts text[] not null default '{}',
  synonyms text[] not null default '{}',
  visible_structures text[] not null default '{}',
  negative_tags text[] not null default '{}',
  caption_label text not null default '',
  exam_notes text not null default '',
  copyright_status text not null default 'personal_study' check (
    copyright_status in ('original', 'open_license', 'personal_study', 'restricted')
  ),
  verified boolean not null default false,
  usage_count integer not null default 0 check (usage_count >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- Keep updated_at current automatically on row updates.
create or replace function public.set_podcast_visual_assets_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists podcast_visual_assets_set_updated_at on public.podcast_visual_assets;
create trigger podcast_visual_assets_set_updated_at
  before update on public.podcast_visual_assets
  for each row
  execute function public.set_podcast_visual_assets_updated_at();

-- B-tree indexes for owner-scoped listings, RLS lookups, and category/organ filtering.
create index if not exists podcast_visual_assets_owner_verified_idx
  on public.podcast_visual_assets (lower(owner_email), verified, updated_at desc);

create index if not exists podcast_visual_assets_category_organ_idx
  on public.podcast_visual_assets (category, organ_system);

-- GIN indexes for fast array containment / overlap queries in Phase 2 cutaways & MCP search.
create index if not exists podcast_visual_assets_primary_concepts_gin_idx
  on public.podcast_visual_assets using gin (primary_concepts);

create index if not exists podcast_visual_assets_synonyms_gin_idx
  on public.podcast_visual_assets using gin (synonyms);

create index if not exists podcast_visual_assets_visible_structures_gin_idx
  on public.podcast_visual_assets using gin (visible_structures);

create index if not exists podcast_visual_assets_negative_tags_gin_idx
  on public.podcast_visual_assets using gin (negative_tags);

-- Row-Level Security aligned with Studio multi-tenant isolation.
-- Studio API routes also enforce allowlisted auth via studioContext + explicit owner_email checks.
alter table public.podcast_visual_assets enable row level security;

drop policy if exists podcast_visual_assets_select_own on public.podcast_visual_assets;
create policy podcast_visual_assets_select_own
  on public.podcast_visual_assets
  for select
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists podcast_visual_assets_insert_own on public.podcast_visual_assets;
create policy podcast_visual_assets_insert_own
  on public.podcast_visual_assets
  for insert
  to authenticated
  with check (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists podcast_visual_assets_update_own on public.podcast_visual_assets;
create policy podcast_visual_assets_update_own
  on public.podcast_visual_assets
  for update
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))))
  with check (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

drop policy if exists podcast_visual_assets_delete_own on public.podcast_visual_assets;
create policy podcast_visual_assets_delete_own
  on public.podcast_visual_assets
  for delete
  to authenticated
  using (lower(owner_email) = (select lower(coalesce(auth.jwt() ->> 'email', ''))));

comment on table public.podcast_visual_assets is
  'Semantic medical/lecture visual asset vault for Podcast Studio strict cutaways and LenxiQ MCP discovery.';
comment on column public.podcast_visual_assets.negative_tags is
  'Look-alike concepts/structures this image must NEVER match during automatic cutaway selection.';
comment on column public.podcast_visual_assets.verified is
  'Only verified = true assets are eligible for strict automatic podcast cutaways.';
