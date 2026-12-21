alter table public.custom_video_templates
  add column if not exists footage_fill_mode text not null default 'auto_fill_shortage'
    check (footage_fill_mode in ('custom_only', 'auto_fill_shortage', 'augment_scenes')),
  add column if not exists music_ducking numeric(4,1) not null default 12
    check (music_ducking >= 1 and music_ducking <= 24);

update public.custom_video_templates
set footage_fill_mode = 'auto_fill_shortage', music_ducking = 12
where name = 'Ad-Style Promo 9:16' and user_id is null;
