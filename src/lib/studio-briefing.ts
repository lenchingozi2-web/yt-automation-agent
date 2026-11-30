import type { SupabaseClient } from "@supabase/supabase-js";
import { archivedUpload, checkPreviewCapacity, StudioRequestError } from "@/src/lib/studio-server";
import { validateBriefingPacket, type BriefingEvidence } from "@/src/lib/studio-research";

export type ResearchIdea = BriefingEvidence & {
  id: string;
  briefing_date: string;
  topic_area: "health" | "education" | "intelligence" | null;
  status: "pending" | "queued" | "uploaded";
  youtube_id?: string;
  research_ready: boolean;
};

const columns = "id,briefing_date,title,hook_summary,references,status,topic_area,research_ready";
const packetColumns = `${columns},research_packet` as const;
function checkStorage(error: { code: string; message: string } | null) {
  if (!error) return;
  if (["PGRST205", "42P01", "42501"].includes(error.code)) {
    throw new StudioRequestError("Daily Briefing storage is not available yet.", 503);
  }
  throw error;
}

export async function getBriefing(client: SupabaseClient): Promise<ResearchIdea[]> {
  const { data, error } = await client.from("research_ideas").select(columns)
    .order("briefing_date", { ascending: false }).order("position").limit(3);
  checkStorage(error);
  const ideas = (data ?? []) as ResearchIdea[];
  if (!ideas.length) return ideas;
  const { data: archives, error: archiveError } = await client.from("studio_upload_history").select("id,youtube_id").in("id", ideas.map(idea => idea.id));
  if (archiveError) throw archiveError;
  const uploaded = new Map((archives || []).map(row => [row.id, row.youtube_id]));
  const current = ideas.map(idea => uploaded.has(idea.id) ? { ...idea, status: "uploaded" as const, youtube_id: uploaded.get(idea.id) } : idea);
  const pending = current.filter((idea) => idea.status === "pending").map((idea) => idea.id);
  if (!pending.length) return current;
  const { data: queued, error: jobError } = await client.from("videos").select("id").in("id", pending);
  if (jobError) throw jobError;
  const jobs = new Set(queued?.map((job) => job.id));
  return current.map((idea) => jobs.has(idea.id) ? { ...idea, status: "queued" } : idea);
}

export async function getResearchIdea(client: SupabaseClient, id: string): Promise<ResearchIdea> {
  const { data, error } = await client.from("research_ideas").select(packetColumns).eq("id", id).maybeSingle();
  checkStorage(error);
  if (!data) throw new StudioRequestError("This briefing story has rotated out. Refresh the briefing to see the current stories.", 404);
  const idea = data as ResearchIdea;
  if (!idea.research_ready) throw new StudioRequestError("This story is still completing its daily research. Refresh in a few minutes.", 409);
  try { validateBriefingPacket(idea); } catch { throw new StudioRequestError("This story's saved research is incomplete. Request the daily briefing again.", 409); }
  return idea;
}

export async function markBriefingQueued(client: SupabaseClient, id: string) {
  const { error } = await client.from("research_ideas").update({ status: "queued" }).eq("id", id);
  if (error) console.error("Studio could not mark the briefing story as queued", error.code);
}

export async function queueBriefingResearch(client: SupabaseClient, userId: string, idea: ResearchIdea,
  seconds: number, format: "9:16" | "16:9") {
  if (await archivedUpload(client, idea.id)) throw new StudioRequestError("This story was already uploaded to YouTube.", 409);
  await checkPreviewCapacity(client);
  const { title, hook_summary, references, topic_area } = idea;
  const research_packet = validateBriefingPacket(idea);
  const row = { id: idea.id, title, user_id: userId, status: "pending", scenes: [{ _studio: {
    briefing_request: { title, hook_summary, references, topic_area, research_packet }, briefing_production: true, script_verified: false, duration_seconds: seconds, format,
    progress_note: "Completed daily research saved. Waiting to write the selected video.",
  } }] };
  const { data, error } = await client.from("videos").insert(row).select("*").single();
  if (error?.code === "23505") {
    const existing = await client.from("videos").select("*").eq("id", idea.id).single();
    if (existing.error) throw existing.error;
    return existing.data;
  }
  if (error) throw error;
  return data;
}
