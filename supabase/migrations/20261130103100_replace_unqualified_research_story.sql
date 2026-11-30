-- Only a fully qualified replacement may displace a legacy unready suggestion.
-- Never replace a story that has been queued, rendered, or selected for production.
create function public.replace_unready_research_story(p_story_id uuid, p_idea jsonb)
returns boolean
language plpgsql
security invoker
set search_path = ''
as $$
declare
    old_story public.research_ideas%rowtype;
begin
    perform pg_advisory_xact_lock(8040173201);
    select * into old_story from public.research_ideas
      where id = p_story_id and briefing_date = (now() at time zone 'Africa/Lagos')::date
        and status = 'pending' and not research_ready
      for update;
    if not found or exists (select 1 from public.videos where id = p_story_id) then
        return false;
    end if;

    if p_idea->>'topic_area' is distinct from old_story.topic_area
        or not coalesce(jsonb_typeof(p_idea->'references') = 'array'
                       and jsonb_array_length(p_idea->'references') between 2 and 3, false)
        or (select count(distinct url) from jsonb_array_elements_text(p_idea->'references') as refs(url)) < 2
        or exists (select 1 from jsonb_array_elements_text(p_idea->'references') as refs(url)
                   where url is null or url !~ '^https://(pubmed\.ncbi\.nlm\.nih\.gov/[0-9]+/|eric\.ed\.gov/\?id=E[JD][0-9]+)$')
        or p_idea->'research_packet' is null
        or p_idea->'research_packet' = 'null'::jsonb
        or exists (select 1 from public.research_ideas where briefing_date = old_story.briefing_date
                   and lower(btrim(title)) = lower(btrim(p_idea->>'title')))
        or exists (select 1 from public.research_story_history where lead_url = p_idea->'references'->>0)
    then
        raise exception 'Replacement must be new, source-checked, and match the same topic area';
    end if;

    -- Both writes are in this transaction. The research_packet_complete check
    -- rejects malformed/insufficient packets and rolls back the replacement.
    insert into public.research_story_history (lead_url, briefing_date, title)
    values (p_idea->'references'->>0, old_story.briefing_date, btrim(p_idea->>'title'));
    delete from public.research_ideas where id = old_story.id;
    insert into public.research_ideas (briefing_date, position, title, hook_summary, "references", topic_area, research_packet)
    values (old_story.briefing_date, old_story.position, btrim(p_idea->>'title'), btrim(p_idea->>'hook_summary'),
            array(select jsonb_array_elements_text(p_idea->'references')), old_story.topic_area, p_idea->'research_packet');
    return true;
end;
$$;

revoke execute on function public.replace_unready_research_story(uuid, jsonb) from public, anon, authenticated;
grant execute on function public.replace_unready_research_story(uuid, jsonb) to service_role;
