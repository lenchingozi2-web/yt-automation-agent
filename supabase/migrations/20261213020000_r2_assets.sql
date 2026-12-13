create table if not exists public.r2_assets (
  id uuid primary key default gen_random_uuid(),
  file_key text not null unique,
  folder text not null check (folder in ('avatars','audio-library','custom-clips','podcasts','renders')),
  display_name text not null,
  tags text[] not null default '{}',
  size_bytes bigint not null check (size_bytes >= 0),
  created_at timestamptz not null default now(),
  last_used_at timestamptz,
  use_count bigint not null default 0 check (use_count >= 0),
  is_pinned boolean not null default false,
  status text not null default 'active' check (status in ('active','deleted','untracked')),
  eviction_warning_at timestamptz
);
create index if not exists r2_assets_folder_created_idx on public.r2_assets (folder, created_at);
create index if not exists r2_assets_lru_idx on public.r2_assets (folder, last_used_at, use_count) where is_pinned = false;
create index if not exists r2_assets_warning_idx on public.r2_assets (eviction_warning_at) where eviction_warning_at is not null;
alter table public.r2_assets enable row level security;
comment on table public.r2_assets is 'Server-managed Cloudflare R2 inventory. Access only through the Studio server service role.';
comment on column public.r2_assets.is_pinned is 'Protected from automatic eviction; Tier 0 assets are always protected.';
