create table if not exists public.studio_upload_history (
  id uuid primary key,
  title text not null,
  created_at timestamptz not null,
  published_at timestamptz not null,
  youtube_id text not null check (youtube_id ~ '^[A-Za-z0-9_-]{11}$')
);
alter table public.studio_upload_history enable row level security;
revoke all on public.studio_upload_history from anon, authenticated;
grant select, insert, update on public.studio_upload_history to service_role;
create index if not exists studio_upload_history_created_idx on public.studio_upload_history(created_at desc);
