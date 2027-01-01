create table if not exists public.jarvis_alerts (
  id uuid primary key default gen_random_uuid(),
  severity text not null check (severity in ('critical','opportunity','action_needed','report')),
  title text not null,
  spoken_summary text not null,
  action_url text,
  needs_reply boolean not null default false,
  status text not null default 'unread' check (status in ('unread','read','replied','dismissed')),
  user_reply text,
  created_at timestamptz not null default now(),
  read_at timestamptz
);
create index if not exists jarvis_alerts_status_created_idx on public.jarvis_alerts(status, created_at desc);
alter table public.jarvis_alerts enable row level security;
revoke all on public.jarvis_alerts from anon, authenticated;
grant select, insert, update on public.jarvis_alerts to service_role;

create table if not exists public.jarvis_push_subscriptions (
  id uuid primary key default gen_random_uuid(),
  endpoint text not null unique,
  p256dh text not null,
  auth text not null,
  device_label text,
  created_at timestamptz not null default now()
);
alter table public.jarvis_push_subscriptions enable row level security;
revoke all on public.jarvis_push_subscriptions from anon, authenticated;
grant select, insert, update, delete on public.jarvis_push_subscriptions to service_role;

create table if not exists public.jarvis_feedback_snapshots (
  id uuid primary key default gen_random_uuid(),
  day_lagos date not null unique,
  snapshot jsonb not null,
  created_at timestamptz not null default now()
);
alter table public.jarvis_feedback_snapshots enable row level security;
revoke all on public.jarvis_feedback_snapshots from anon, authenticated;
grant select, insert, update on public.jarvis_feedback_snapshots to service_role;
