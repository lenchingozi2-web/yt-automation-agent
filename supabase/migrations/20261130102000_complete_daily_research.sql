-- Keep only today's complete reusable evidence, and one temporary staging checkpoint.
-- Existing stories are backfilled in place by the daily research workflow.
alter table public.research_ideas
    add column research_packet jsonb,
    add column research_ready boolean generated always as (research_packet is not null) stored,
    add constraint research_packet_complete check (
        research_packet is null or coalesce(
            research_packet->>'version' = '1'
            and research_packet->>'max_seconds' = '1800'
            and jsonb_array_length(research_packet->'evidence') between 8 and 12
            and jsonb_array_length(research_packet->'chapters') = 8
            and research_packet->'evidence'->0->>'url' = "references"[1]
            and research_packet->'evidence'->1->>'url' = "references"[2]
            and (cardinality("references") = 2 or research_packet->'evidence'->2->>'url' = "references"[3])
            and octet_length(research_packet::text) <= 100000,
            false)
    );

create table public.research_briefing_stage (
    briefing_date date primary key,
    ideas jsonb not null check (jsonb_typeof(ideas) = 'array' and jsonb_array_length(ideas) = 3
                                and octet_length(ideas::text) <= 330000)
);
alter table public.research_briefing_stage enable row level security;
revoke all on public.research_briefing_stage from public, anon, authenticated;
grant select, insert, update, delete on public.research_briefing_stage to service_role;

create or replace function public.replace_research_briefing(p_briefing_date date, p_ideas jsonb)
returns boolean
language plpgsql
security invoker
set search_path = ''
as $$
begin
    perform pg_advisory_xact_lock(8040173201);
    if p_briefing_date is null or p_briefing_date > (now() at time zone 'Africa/Lagos')::date then
        raise exception 'Invalid briefing date';
    end if;
    if exists (select 1 from public.research_ideas where briefing_date >= p_briefing_date) then
        return false;
    end if;
    if jsonb_typeof(p_ideas) is distinct from 'array' or jsonb_array_length(p_ideas) <> 3 then
        raise exception 'A briefing must contain three stories';
    end if;
    if (select count(distinct lower(btrim(idea->>'title'))) from jsonb_array_elements(p_ideas) as entries(idea)) <> 3 then
        raise exception 'A briefing must contain three different titles';
    end if;
    if (select count(distinct idea->>'topic_area') from jsonb_array_elements(p_ideas) as entries(idea)
        where idea->>'topic_area' in ('health', 'education', 'intelligence')) <> 3 then
        raise exception 'Include one story from each channel topic';
    end if;
    if exists (
        select 1 from jsonb_array_elements(p_ideas) as entries(idea)
        where (select count(distinct url) from jsonb_array_elements_text(idea->'references') as refs(url)) < 2
        or exists (select 1 from jsonb_array_elements_text(idea->'references') as refs(url)
                   where url is null or url !~ '^https://(pubmed\.ncbi\.nlm\.nih\.gov/[0-9]+/|eric\.ed\.gov/\?id=E[JD][0-9]+)$')
    ) then
        raise exception 'Each story must cite distinct approved source URLs';
    end if;

    if exists (
        select 1 from jsonb_array_elements(p_ideas) as entries(idea)
        where not coalesce(
            idea->'research_packet'->>'version' = '1'
            and idea->'research_packet'->>'max_seconds' = '1800'
            and jsonb_array_length(idea->'research_packet'->'evidence') between 8 and 12
            and jsonb_array_length(idea->'research_packet'->'chapters') = 8,
            false)
    ) then
        raise exception 'All three stories must have complete 30-minute research packets';
    end if;

    delete from public.research_story_history where briefing_date < p_briefing_date - 90;
    insert into public.research_story_history (lead_url, briefing_date, title)
    select idea->'references'->>0, p_briefing_date, btrim(idea->>'title')
    from jsonb_array_elements(p_ideas) as entries(idea);

    insert into public.research_ideas (briefing_date, position, title, hook_summary, "references", topic_area, research_packet)
    select p_briefing_date, position, btrim(idea->>'title'), btrim(idea->>'hook_summary'),
           array(select jsonb_array_elements_text(idea->'references')), idea->>'topic_area', idea->'research_packet'
    from jsonb_array_elements(p_ideas) with ordinality as entries(idea, position);

    delete from public.research_ideas where briefing_date < p_briefing_date;
    return true;
end;
$$;

revoke execute on function public.replace_research_briefing(date, jsonb) from public, anon, authenticated;
grant execute on function public.replace_research_briefing(date, jsonb) to service_role;
