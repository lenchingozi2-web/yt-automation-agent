alter table public.r2_assets
  add column if not exists notes text not null default '';

comment on column public.r2_assets.display_name is 'Human-readable asset label used by the Studio UI and Custom Video semantic matcher.';
comment on column public.r2_assets.tags is 'User-defined semantic keywords for asset search and Custom Video scene matching.';
comment on column public.r2_assets.notes is 'Optional short description or mood notes for asset search and scene matching.';
