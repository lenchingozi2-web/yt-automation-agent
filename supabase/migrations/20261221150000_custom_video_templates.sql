create table if not exists public.custom_video_templates (
  id uuid primary key default gen_random_uuid(),
  user_id uuid references auth.users(id) on delete cascade,
  name text not null check (char_length(btrim(name)) between 1 and 120),
  aspect_ratio text not null default '9:16' check (aspect_ratio in ('16:9','9:16')),
  fit_mode text not null default 'fill' check (fit_mode in ('fill','fit')),
  avatar_placement text not null default 'pip' check (avatar_placement in ('off','pip','full-scene')),
  clip_audio_mode text not null default 'hybrid' check (clip_audio_mode in ('keep_native','replace_tts','hybrid')),
  music_volume numeric(4,3) not null default 0.180 check (music_volume >= 0 and music_volume <= 1),
  watermark_enabled boolean not null default true,
  scene_layouts jsonb not null default '[]'::jsonb check (jsonb_typeof(scene_layouts) = 'array'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (user_id, name)
);

alter table public.custom_video_templates enable row level security;
create policy custom_video_templates_read on public.custom_video_templates
  for select to authenticated using (user_id is null or user_id = auth.uid());
create policy custom_video_templates_insert on public.custom_video_templates
  for insert to authenticated with check (user_id = auth.uid());
create policy custom_video_templates_update on public.custom_video_templates
  for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());
create policy custom_video_templates_delete on public.custom_video_templates
  for delete to authenticated using (user_id = auth.uid());

insert into public.custom_video_templates
  (user_id, name, aspect_ratio, fit_mode, avatar_placement, clip_audio_mode, music_volume, watermark_enabled, scene_layouts)
values
  (null, 'Ad-Style Promo 9:16', '9:16', 'fill', 'pip', 'hybrid', 0.180, true, '[
    {"scene_number":1,"key":"hook","start":0,"end":3,"display_type":"zoom_punch","motion":"slow_zoom_in","transition_in":"cut","caption_position":"center","overlay_text_style":"bold hook headline"},
    {"scene_number":2,"key":"demo","start":3,"end":12,"display_type":"fullscreen_clip","motion":"none","transition_in":"slide_left","caption_position":"bottom","overlay_text_style":"minimal lower-third"},
    {"scene_number":3,"key":"callout","start":12,"end":20,"display_type":"clip_with_pip","motion":"slow_zoom_in","transition_in":"crossfade","caption_position":"bottom","overlay_text_style":"bold benefit callout card"},
    {"scene_number":4,"key":"cta","start":20,"end":25,"display_type":"text_callout_card","motion":"none","transition_in":"zoom","caption_position":"center","overlay_text_style":"high-contrast CTA card"}
  ]'::jsonb)
on conflict (user_id, name) do nothing;

create index if not exists custom_video_templates_user_idx on public.custom_video_templates(user_id, updated_at desc);
