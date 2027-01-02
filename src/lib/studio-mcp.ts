import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import {
  evaluatePodcastAssetMatch,
  filterPodcastAssetsForVault,
  matchPodcastAssets,
  normalizePodcastVisualAsset,
  sanitizeAssetText,
  sanitizeMultilineText,
  type PodcastVisualAsset,
} from "./podcast-assets.ts";
import {
  fetchAllPodcastVisualAssetRows,
  findOwnedPodcastVisualAsset,
  updatePodcastVisualAsset,
} from "./podcast-assets-server.ts";
import {
  KOKORO_VOICE_IDS,
  DEFAULT_FEMALE_CO_HOST_AVATAR_KEY,
  DEFAULT_HOST_A_VOICE,
  DEFAULT_HOST_B_VOICE,
  DEFAULT_USER_HOST_AVATAR_KEY,
  normalizeVideo,
  type Draft,
  type PodcastCutawayMode,
  type PodcastDisplayMode,
  type PodcastTurnInput,
  type Scene,
} from "./studio.ts";
import {
  MODAL_APP_HARD_CAP_USD,
  MODAL_SOFT_WARNING_USD,
  estimateMuseTalkLipSync,
  estimatePodcastSpeakingSeconds,
  getMonthlyModalUsage,
} from "./studio-ai-budget.ts";
import { runtimeEnv, sanitizeUpstreamError } from "./studio-env.ts";
import {
  dispatchStudioWorker,
  findVideo,
  jobIdOf,
  quotaOf,
  safeInsertVideo,
  StudioRequestError,
} from "./studio-server.ts";
import { dispatchRepositoryEvent } from "./studio-dispatch.ts";
import {
  applyYouTubeProposalUpdate,
  getVideoPerformance,
  isValidYouTubeVideoId,
  listChannelVideos,
} from "./studio-youtube.ts";

export const MCP_PROTOCOL_VERSION = "2024-11-05";
export const MCP_SERVER_INFO = {
  name: "lenxiq-studio-mcp",
  version: "1.0.0",
} as const;

export const DEFAULT_MCP_MAX_DAILY_JOBS = 5;
export const MIN_MCP_SCHEDULE_MINUTES = 60;
export const MAX_MCP_SCHEDULE_MINUTES = 43_200; // 30 days

export const PROPOSAL_TYPES = [
  "title_swap",
  "thumbnail_swap",
  "description_update",
  "hook_improvement",
  "next_topic_plan",
] as const;
export type ChannelProposalType = (typeof PROPOSAL_TYPES)[number];

export const PROPOSAL_STATUSES = [
  "pending",
  "approved",
  "applied",
  "dismissed",
  "failed",
] as const;
export type ChannelProposalStatus = (typeof PROPOSAL_STATUSES)[number];

export type ChannelOptimizationProposal = {
  id: string;
  owner_email: string;
  video_id: string;
  proposal_type: ChannelProposalType;
  title: string;
  summary: string;
  hook_diagnosis: string;
  suggested_changes: Record<string, unknown>;
  expected_impact: string;
  status: ChannelProposalStatus;
  decision_note: string;
  decided_by: string | null;
  decided_at: string | null;
  applied_at: string | null;
  created_at: string;
  updated_at: string;
};

export type McpAuditLogRow = {
  id: string;
  owner_email: string;
  tool_name: string;
  status: "ok" | "error" | "blocked";
  summary: string;
  meta: Record<string, unknown>;
  created_at: string;
};

export type McpAuthResult =
  | { ok: true; ownerEmail: string }
  | { ok: false; status: 401 | 503; error: string };

export type McpRuntimeDeps = {
  db?: SupabaseClient;
  fetchImpl?: typeof fetch;
  dispatchWorker?: (videoId?: string) => Promise<{ dispatched: boolean; note?: string }>;
  dispatchEvent?: (eventType: string, payload: Record<string, unknown>) => Promise<{ dispatched: boolean; note?: string }>;
  now?: () => Date;
  insertVideo?: typeof safeInsertVideo;
  ownerUserId?: string;
};

export type JsonRpcRequest = {
  jsonrpc?: unknown;
  id?: string | number | null;
  method?: unknown;
  params?: unknown;
};

export type JsonRpcResponse = {
  jsonrpc: "2.0";
  id: string | number | null;
  result?: unknown;
  error?: { code: number; message: string; data?: unknown };
};

export function constantTimeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  const len = Math.max(ab.length, bb.length);
  let diff = ab.length ^ bb.length;
  for (let i = 0; i < len; i += 1) {
    diff |= (ab[i] ?? 0) ^ (bb[i] ?? 0);
  }
  return diff === 0 && ab.length > 0;
}

export function getMcpMaxDailyJobs(): number {
  const raw = Number(runtimeEnv("LENXIQ_MCP_MAX_DAILY_JOBS") || DEFAULT_MCP_MAX_DAILY_JOBS);
  if (!Number.isFinite(raw)) return DEFAULT_MCP_MAX_DAILY_JOBS;
  return Math.max(1, Math.min(25, Math.round(raw)));
}

export function resolveMcpOwnerEmail(): string {
  const explicit = runtimeEnv("LENXIQ_MCP_OWNER_EMAIL").trim().toLowerCase();
  if (explicit) return explicit;
  const fallback = (runtimeEnv("STUDIO_ALLOWED_EMAILS") || runtimeEnv("STUDIO_OWNER_EMAIL"))
    .split(/[,;]/)
    .map((entry) => entry.trim().toLowerCase())
    .filter(Boolean);
  return fallback[0] || "";
}

export function isMcpConfigured(): boolean {
  return Boolean(runtimeEnv("LENXIQ_MCP_TOKEN").trim() && resolveMcpOwnerEmail());
}

export function authenticateMcpRequest(request: Request): McpAuthResult {
  const expectedToken = runtimeEnv("LENXIQ_MCP_TOKEN").trim();
  if (!expectedToken) {
    return {
      ok: false,
      status: 503,
      error:
        "LENXIQ_MCP_TOKEN is not configured on the Cloudflare Worker. Set LENXIQ_MCP_TOKEN in Cloudflare Worker secrets before calling /api/mcp.",
    };
  }
  const ownerEmail = resolveMcpOwnerEmail();
  if (!ownerEmail) {
    return {
      ok: false,
      status: 503,
      error:
        "LENXIQ_MCP_OWNER_EMAIL (or STUDIO_ALLOWED_EMAILS) is not configured on the Cloudflare Worker.",
    };
  }
  const header = request.headers.get("authorization") || "";
  const match = /^Bearer\s+(.+)$/i.exec(header.trim());
  const supplied = match?.[1]?.trim() || "";
  if (!supplied || !constantTimeEqual(supplied, expectedToken)) {
    return {
      ok: false,
      status: 401,
      error: "Unauthorized MCP request. Supply Authorization: Bearer <LENXIQ_MCP_TOKEN>.",
    };
  }
  return { ok: true, ownerEmail };
}

export function mcpServiceClient(): SupabaseClient {
  const url = runtimeEnv("NEXT_PUBLIC_SUPABASE_URL") || runtimeEnv("SUPABASE_URL");
  const key = runtimeEnv("SUPABASE_SERVICE_ROLE_KEY") || runtimeEnv("SUPABASE_SECRET_KEY");
  if (!url || !key) {
    throw new StudioRequestError("Studio Supabase service-role credentials are missing.", 503);
  }
  return createClient(url, key, { auth: { autoRefreshToken: false, persistSession: false } });
}

export function isMissingPhase4TableError(error: unknown): boolean {
  const err = error as { code?: string; message?: string; details?: string } | null;
  const text = `${err?.message || ""} ${err?.details || ""}`;
  return (
    err?.code === "PGRST205" ||
    err?.code === "42P01" ||
    /(?:mcp_audit_logs|channel_optimization_proposals).*(?:does not exist|schema cache)|could not find the table .*(?:mcp_audit_logs|channel_optimization_proposals)/i.test(text)
  );
}

export async function recordMcpAuditLog(
  db: SupabaseClient,
  entry: {
    owner_email: string;
    tool_name: string;
    status: "ok" | "error" | "blocked";
    summary: string;
    meta?: Record<string, unknown>;
  },
): Promise<void> {
  try {
    const safeSummary = sanitizeUpstreamError(entry.summary || "", 400);
    const { error } = await db.from("mcp_audit_logs").insert({
      owner_email: entry.owner_email.trim().toLowerCase(),
      tool_name: entry.tool_name.slice(0, 120),
      status: entry.status,
      summary: safeSummary,
      meta: entry.meta || {},
    });
    if (error && !isMissingPhase4TableError(error)) {
      console.error("Failed to record MCP audit log", error);
    }
  } catch (err) {
    console.error("Unexpected MCP audit log failure", err);
  }
}

export async function getMcpDailyJobUsage(
  db: SupabaseClient,
  ownerEmail: string,
  now: Date = new Date(),
): Promise<{ used: number; limit: number; migration_needed: boolean }> {
  const limit = getMcpMaxDailyJobs();
  const since = new Date(now.getTime() - 24 * 60 * 60 * 1000).toISOString();
  const { data, error } = await db
    .from("mcp_audit_logs")
    .select("id")
    .eq("owner_email", ownerEmail.trim().toLowerCase())
    .eq("tool_name", "create_podcast_job")
    .eq("status", "ok")
    .gte("created_at", since)
    .limit(100);
  if (error) {
    if (isMissingPhase4TableError(error)) {
      return { used: 0, limit, migration_needed: true };
    }
    throw error;
  }
  return { used: (data || []).length, limit, migration_needed: false };
}

export async function resolveMcpOwnerUserId(
  db: SupabaseClient,
  ownerEmail: string,
  explicitUserId?: string,
): Promise<string | undefined> {
  const fromArg = jobIdOf(explicitUserId);
  if (fromArg) return fromArg;
  const fromEnv = jobIdOf(runtimeEnv("LENXIQ_MCP_OWNER_USER_ID") || runtimeEnv("STUDIO_OWNER_USER_ID"));
  if (fromEnv) return fromEnv;

  const targetEmail = ownerEmail.trim().toLowerCase();
  // 1. Authoritative lookup via Supabase Auth Admin API (service-role client).
  try {
    const authAdmin = (db as unknown as { auth?: { admin?: { listUsers?: (params?: { page?: number; perPage?: number }) => Promise<{ data?: { users?: Array<{ id?: string; email?: string | null }> }; error?: unknown }> } } }).auth?.admin;
    if (authAdmin?.listUsers) {
      for (let page = 1; page <= 5; page += 1) {
        const res = await authAdmin.listUsers({ page, perPage: 100 });
        const users = res?.data?.users || [];
        const matched = users.find((u) => typeof u.email === "string" && u.email.trim().toLowerCase() === targetEmail);
        const matchedId = jobIdOf(matched?.id);
        if (matchedId) return matchedId;
        if (users.length < 100) break;
      }
    }
  } catch {
    // Fall through to DB lookup if auth.admin is unavailable (e.g. mocked test client).
  }

  // 2. Fallback: recover owner user_id from the most recent video row that has a valid user_id.
  try {
    const res = await db
      .from("videos")
      .select("user_id")
      .order("created_at", { ascending: false })
      .limit(20);
    if (!res.error && Array.isArray(res.data)) {
      for (const row of res.data as Array<{ user_id?: unknown }>) {
        const candidate = jobIdOf(row?.user_id);
        if (candidate) return candidate;
      }
    }
  } catch {
    // Best-effort fallback for unit-test stubs.
  }

  return undefined;
}

const MCP_STAGE_INTERRUPT_RE = /\[\s*(?:interrupt|overlap)\s*\]/i;
const MCP_STAGE_BACKCHANNEL_RE = /\[\s*backchannel\s*\]/i;
const MCP_STAGE_PAUSE_RE = /\[\s*(?:pause|beat)\s*\]/i;
const MCP_STAGE_EMOTION_RE = /\[\s*(laughs?|laughing|chuckles?|chuckling|sighs?|gasps?|nods?|smiles?|whispers?|excited|surprised)\s*\]/i;
const MCP_STAGE_ANY_RE = /\[\s*(?:interrupt|overlap|backchannel|pause|beat|laughs?|laughing|chuckles?|chuckling|sighs?|gasps?|nods?|smiles?|whispers?|excited|surprised)\s*\]/gi;

function sanitizeMcpSpokenText(raw: string): string {
  return raw
    .replace(/\[ASSET:\s*[^\]]+\]/gi, " ")
    .replace(/\[DISPLAY:\s*[^\]]+\]/gi, " ")
    .replace(MCP_STAGE_ANY_RE, " ")
    .replace(/(?:^|(?<=[\s.!?,;—–\-)"']))(?:\*\*|__)?\b(?:HOST[_\s-]?[AB]|Host[\s-][AB]|Speaker[\s_-]?[AB12])\b(?:\*\*|__)?\s*:\s*/gi, " ")
    .replace(/\bHOST_[AB]\b\s*:?\s*/gi, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function parsePodcastDialogueScript(
  script: string,
  hostAName = "Host A",
  hostBName = "Host B",
): PodcastTurnInput[] {
  const esc = (s: string) => s.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const labelTokens = Array.from(new Set([
    "HOST_A", "HOST_B", "HOST A", "HOST B", "Host-A", "Host-B", "Host A", "Host B",
    "Speaker_A", "Speaker_B", "Speaker A", "Speaker B", "Speaker 1", "Speaker 2",
    ...(hostAName.trim() ? [hostAName.trim()] : []),
    ...(hostBName.trim() ? [hostBName.trim()] : []),
  ])).sort((a, b) => b.length - a.length);
  const alt = labelTokens.map(esc).join("|");
  const inlineCueRe = new RegExp(`(?<!\\w)(?:\\*\\*|__)?(?:${alt})(?:\\*\\*|__)?\\s*:`, "gi");

  // Split both on newlines AND on inline merged speaker labels.
  const splitLines: string[] = [];
  for (const rawLine of String(script || "").replace(/\r\n?/g, "\n").split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    const matches = [...line.matchAll(inlineCueRe)];
    if (matches.length <= 1) {
      if (matches.length === 1 && (matches[0].index ?? 0) > 0) {
        const idx = matches[0].index ?? 0;
        const lead = line.slice(0, idx).trim();
        const rest = line.slice(idx).trim();
        if (lead) splitLines.push(lead);
        if (rest) splitLines.push(rest);
      } else {
        splitLines.push(line);
      }
      continue;
    }
    for (let i = 0; i < matches.length; i += 1) {
      const start = matches[i].index ?? 0;
      if (i === 0 && start > 0) {
        const lead = line.slice(0, start).trim();
        if (lead) splitLines.push(lead);
      }
      const end = i + 1 < matches.length ? (matches[i + 1].index ?? line.length) : line.length;
      const chunk = line.slice(start, end).trim();
      if (chunk) splitLines.push(chunk);
    }
  }

  const turns: PodcastTurnInput[] = [];
  const aEsc = esc(hostAName || "HOST_A");
  const bEsc = esc(hostBName || "HOST_B");
  const hostARe = new RegExp(`^(?:\\*\\*|__)?(?:HOST_A|HOST[\\s-]A|SPEAKER_A|SPEAKER[\\s-]A|SPEAKER\\s*1|${aEsc})(?:\\*\\*|__)?\\s*[:\\-–—]\\s*(.*)$`, "i");
  const hostBRe = new RegExp(`^(?:\\*\\*|__)?(?:HOST_B|HOST[\\s-]B|SPEAKER_B|SPEAKER[\\s-]B|SPEAKER\\s*2|${bEsc})(?:\\*\\*|__)?\\s*[:\\-–—]\\s*(.*)$`, "i");

  let nextSpeaker: "host_a" | "host_b" = "host_a";
  for (const rawLine of splitLines) {
    let speaker: "host_a" | "host_b" = nextSpeaker;
    let body = rawLine;
    const matchA = hostARe.exec(rawLine);
    const matchB = hostBRe.exec(rawLine);
    if (matchA) {
      speaker = "host_a";
      body = matchA[1].trim();
    } else if (matchB) {
      speaker = "host_b";
      body = matchB[1].trim();
    }
    nextSpeaker = speaker === "host_a" ? "host_b" : "host_a";

    let assetCue: string | undefined;
    let displayMode: PodcastDisplayMode | undefined;
    const hasInterrupt = MCP_STAGE_INTERRUPT_RE.test(body);
    const hasBackchannel = MCP_STAGE_BACKCHANNEL_RE.test(body);
    const hasPause = MCP_STAGE_PAUSE_RE.test(body);
    const emoMatch = MCP_STAGE_EMOTION_RE.exec(body);
    const emotion = emoMatch ? emoMatch[1].trim().toLowerCase() : undefined;
    const overlapMode = hasInterrupt ? "interrupt" : hasBackchannel ? "backchannel" : hasPause ? "pause" : undefined;

    const assetMatch = /\[ASSET:\s*([^\]]+)\]/i.exec(body);
    if (assetMatch) {
      assetCue = assetMatch[1].trim().slice(0, 180);
      body = body.replace(assetMatch[0], " ").replace(/\s+/g, " ").trim();
    }
    const displayMatch = /\[DISPLAY:\s*(showcase_panel|popup_callout|detail_pip)\]/i.exec(body);
    if (displayMatch) {
      displayMode = displayMatch[1].toLowerCase() as PodcastDisplayMode;
      body = body.replace(displayMatch[0], " ").replace(/\s+/g, " ").trim();
    }
    body = sanitizeMcpSpokenText(body);
    if (!body) continue;
    turns.push({
      speaker,
      text: body.slice(0, 1200),
      ...(assetCue ? { asset_cue: assetCue } : {}),
      ...(displayMode ? { display_mode: displayMode } : {}),
      ...(hasInterrupt || hasBackchannel ? { interrupt: true } : {}),
      ...(overlapMode ? { overlap_mode: overlapMode } : {}),
      ...(emotion ? { emotion } : {}),
    });
  }
  return turns;
}

function normalizeTurnsArray(raw: unknown): PodcastTurnInput[] {
  if (!Array.isArray(raw)) return [];
  const out: PodcastTurnInput[] = [];
  for (const entry of raw.slice(0, 200)) {
    if (!entry || typeof entry !== "object") continue;
    const obj = entry as Record<string, unknown>;
    const sp = String(obj.speaker || "").toLowerCase().trim();
    const defaultSpeaker: "host_a" | "host_b" = sp === "host_b" || sp === "b" || sp === "cohost" ? "host_b" : "host_a";
    const rawText = typeof obj.text === "string" ? obj.text.trim() : "";
    if (!rawText) continue;
    // If a structured turn accidentally contains inline HOST_A:/HOST_B: markers, split them cleanly!
    const hasInlineCue = /(?<!\w)(?:HOST[_\s-]?[AB]|Host[\s-][AB])\s*:/i.test(rawText);
    if (hasInlineCue) {
      const prefix = defaultSpeaker === "host_b" ? "HOST_B" : "HOST_A";
      const seeded = /^\s*(?:\*\*|__)?(?:HOST[_\s-]?[AB]|Host[\s-][AB])(?:\*\*|__)?\s*:/i.test(rawText)
        ? rawText
        : `${prefix}: ${rawText}`;
      const split = parsePodcastDialogueScript(seeded);
      for (const s of split) out.push(s);
      continue;
    }
    const hasInterrupt = obj.interrupt === true || MCP_STAGE_INTERRUPT_RE.test(rawText);
    const hasBackchannel = MCP_STAGE_BACKCHANNEL_RE.test(rawText);
    const text = sanitizeMcpSpokenText(rawText).slice(0, 1200);
    if (!text) continue;
    const assetCue = typeof obj.asset_cue === "string" && obj.asset_cue.trim()
      ? obj.asset_cue.trim().slice(0, 180)
      : undefined;
    const dmRaw = typeof obj.display_mode === "string" ? obj.display_mode.trim().toLowerCase() : "";
    const displayMode = dmRaw === "showcase_panel" || dmRaw === "popup_callout" || dmRaw === "detail_pip"
      ? (dmRaw as PodcastDisplayMode)
      : undefined;
    const overlapMode = hasInterrupt ? "interrupt" : hasBackchannel ? "backchannel" : undefined;
    out.push({
      speaker: defaultSpeaker,
      text,
      ...(assetCue ? { asset_cue: assetCue } : {}),
      ...(displayMode ? { display_mode: displayMode } : {}),
      ...(hasInterrupt || hasBackchannel ? { interrupt: true } : {}),
      ...(overlapMode ? { overlap_mode: overlapMode } : {}),
    });
  }
  return out;
}

function formatTurnsToDialogueScript(turns: PodcastTurnInput[]): string {
  return turns
    .map((turn) => {
      const prefix = turn.speaker === "host_b" ? "HOST_B" : "HOST_A";
      const stage = turn.overlap_mode === "backchannel"
        ? "[backchannel] "
        : turn.interrupt || turn.overlap_mode === "interrupt"
          ? "[interrupt] "
          : "";
      const cue = turn.asset_cue ? ` [ASSET: ${turn.asset_cue}]` : "";
      const display = turn.display_mode ? ` [DISPLAY: ${turn.display_mode}]` : "";
      return `${prefix}: ${stage}${turn.text}${cue}${display}`;
    })
    .join("\n");
}

function buildScenesFromTurns(turns: PodcastTurnInput[]): Scene[] {
  // Group dialogue turns cleanly into balanced podcast scenes (every 2–4 turns).
  const scenes: Scene[] = [];
  const groupSize = turns.length <= 4 ? 1 : turns.length <= 12 ? 2 : 4;
  for (let i = 0; i < turns.length; i += groupSize) {
    const chunk = turns.slice(i, i + groupSize);
    const narration = formatTurnsToDialogueScript(chunk);
    const words = chunk.reduce((sum, t) => sum + t.text.split(/\s+/).filter(Boolean).length, 0);
    scenes.push({
      scene_number: scenes.length + 1,
      narration,
      search_queries: [],
      estimated_duration: Math.max(8, Math.round((words / 145) * 60)),
    });
  }
  return scenes;
}

export const MCP_TOOLS = [
  {
    name: "search_podcast_assets",
    description:
      "Search the owner's semantic Podcast Asset Vault (histology slides, anatomy models, diagrams) before writing podcast scripts so every [ASSET: <id>] cue references a real verified visual.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "Medical concept, structure, or organ keywords to search." },
        organ_system: { type: "string", description: "Optional organ system filter (e.g. Respiratory, Cardiovascular, Renal)." },
        category: {
          type: "string",
          enum: ["histology_slide", "anatomy_model", "diagram", "clinical_image", "pathway_chart", "other"],
        },
        verified_only: { type: "boolean", default: true, description: "Default true; only return human-verified assets safe for strict cutaways." },
        exclude_restricted: { type: "boolean", default: true, description: "Default true; exclude restricted-copyright slides for public YouTube renders." },
        limit: { type: "integer", minimum: 1, maximum: 50, default: 20 },
      },
    },
  },
  {
    name: "get_podcast_asset",
    description:
      "Return full semantic metadata (primary_concepts, synonyms, visible_structures, negative_tags, exam_notes, caption_label) for one Podcast Asset ID.",
    inputSchema: {
      type: "object",
      required: ["id"],
      properties: {
        id: { type: "string", description: "UUID of the podcast_visual_assets row." },
      },
    },
  },
  {
    name: "update_podcast_asset_notes",
    description:
      "Enrich metadata notes (exam_notes, synonyms, negative_tags, caption_label) on a Podcast Asset. Strictly blocks setting verified=true (human UI verification is mandatory).",
    inputSchema: {
      type: "object",
      required: ["id"],
      properties: {
        id: { type: "string", description: "UUID of the podcast_visual_assets row." },
        exam_notes: { type: "string" },
        synonyms: { type: "array", items: { type: "string" } },
        negative_tags: { type: "array", items: { type: "string" } },
        caption_label: { type: "string" },
      },
    },
  },
  {
    name: "estimate_podcast_cost",
    description:
      "Estimate pre-flight Modal MuseTalk v1.5 lip-sync cost and remaining monthly safe cap ($26.50) before queuing a podcast job.",
    inputSchema: {
      type: "object",
      required: ["script"],
      properties: {
        script: { type: "string", description: "Full HOST_A / HOST_B dialogue script." },
        lipsync_enabled: { type: "boolean", default: true },
        aspect_ratio: { type: "string", enum: ["16:9", "9:16"], default: "16:9" },
      },
    },
  },
  {
    name: "create_podcast_job",
    description:
      "Validate and queue a Dual-Host Kokoro Podcast render job through LenxiQ Studio's production pipeline, enforcing daily MCP job limits and the $26.50 Modal budget cap.",
    inputSchema: {
      type: "object",
      required: ["title", "description"],
      properties: {
        title: { type: "string" },
        description: { type: "string" },
        script: { type: "string", description: "Dialogue lines with HOST_A: / HOST_B: and optional [ASSET: <uuid>] cues." },
        turns: {
          type: "array",
          items: {
            type: "object",
            required: ["speaker", "text"],
            properties: {
              speaker: { type: "string", enum: ["host_a", "host_b"] },
              text: { type: "string" },
              asset_cue: { type: "string" },
              display_mode: { type: "string", enum: ["showcase_panel", "popup_callout", "detail_pip"] },
            },
          },
        },
        host_a_name: { type: "string", default: "Host A" },
        host_b_name: { type: "string", default: "Host B" },
        host_a_voice: { type: "string", default: "am_michael" },
        host_b_voice: { type: "string", default: "af_heart" },
        cutaway_mode: { type: "string", enum: ["verified_and_pixabay", "verified_only", "hosts_only", "sparse_cutaways"], default: "verified_and_pixabay" },
        display_style: { type: "string", enum: ["showcase_panel", "popup_callout", "detail_pip"], default: "showcase_panel" },
        aspect_ratio: { type: "string", enum: ["16:9", "9:16"], default: "16:9" },
        thumbnail_mode: { type: "string", enum: ["brand", "video_frame"], default: "brand" },
        thumbnail_asset_key: { type: "string", description: "Optional podcast-assets/... or custom-clips/... R2 key for the podcast thumbnail." },
        jarvis_ticket_id: { type: "string", description: "Optional Jarvis ticket ID (jrv-...) for async completion wake-up." },
        lipsync_enabled: { type: "boolean", default: true },
        tags: { type: "array", items: { type: "string" } },
      },
    },
  },
  {
    name: "list_queue",
    description: "List recent Studio render jobs with status, mode, progress note, YouTube staging status, and download readiness.",
    inputSchema: {
      type: "object",
      properties: {
        status: { type: "string", enum: ["pending", "rendering", "completed", "failed"] },
        limit: { type: "integer", minimum: 1, maximum: 50, default: 15 },
      },
    },
  },
  {
    name: "get_job_status",
    description: "Inspect detailed status, actual Modal spend, matched verified assets, warnings, and download/upload readiness for one Studio job_id.",
    inputSchema: {
      type: "object",
      required: ["job_id"],
      properties: {
        job_id: { type: "string" },
      },
    },
  },
  {
    name: "list_channel_videos",
    description: "List recent YouTube channel uploads (video_id, title, published_at, privacy_status, views, likes, comments) to avoid repeating recently covered exam topics.",
    inputSchema: {
      type: "object",
      properties: {
        limit: { type: "integer", minimum: 1, maximum: 50, default: 20 },
      },
    },
  },
  {
    name: "get_video_performance",
    description:
      "Fetch YouTube Data API stats + YouTube Analytics API watch time, average view duration/percentage, and first-30-second hook retention curve (gracefully handles missing yt-analytics.readonly scope or 48h reporting lag).",
    inputSchema: {
      type: "object",
      required: ["video_id"],
      properties: {
        video_id: { type: "string", description: "11-character YouTube video ID." },
        days: { type: "integer", minimum: 1, maximum: 365, default: 28 },
      },
    },
  },
  {
    name: "stage_youtube_upload",
    description:
      "Stage a completed render for YouTube upload with hard safety enforcement: ALWAYS uploads as privacyStatus='private' with publishAt at least max(60, schedule_minutes) minutes in the future (+1 hour minimum before Public; NEVER immediate public).",
    inputSchema: {
      type: "object",
      required: ["job_id"],
      properties: {
        job_id: { type: "string" },
        title: { type: "string" },
        description: { type: "string" },
        tags: { type: "array", items: { type: "string" } },
        chapters: {
          type: "array",
          items: {
            type: "object",
            required: ["start", "title"],
            properties: {
              start: { type: "integer", minimum: 0 },
              title: { type: "string" },
            },
          },
        },
        schedule_minutes: { type: "integer", minimum: 60, default: 60 },
        alternate_titles: { type: "array", items: { type: "string" } },
        thumbnail_notes: { type: "string" },
      },
    },
  },
  {
    name: "propose_channel_optimization",
    description:
      "Create a pending channel optimization proposal (title_swap, thumbnail_swap, description_update, hook_improvement, next_topic_plan) for 1-tap human approval on mobile. Never mutates live YouTube metadata directly.",
    inputSchema: {
      type: "object",
      required: ["proposal_type", "title", "summary"],
      properties: {
        video_id: { type: "string", description: "11-char YouTube video ID (required for title_swap, thumbnail_swap, description_update)." },
        proposal_type: {
          type: "string",
          enum: ["title_swap", "thumbnail_swap", "description_update", "hook_improvement", "next_topic_plan"],
        },
        title: { type: "string" },
        summary: { type: "string" },
        hook_diagnosis: { type: "string" },
        suggested_changes: { type: "object" },
        expected_impact: { type: "string" },
      },
    },
  },
  {
    name: "list_optimization_proposals",
    description: "List past and pending optimization proposals so Jarvis learns which recommendations the creator approved or dismissed.",
    inputSchema: {
      type: "object",
      properties: {
        status: { type: "string", enum: ["pending", "approved", "applied", "dismissed", "failed"] },
        limit: { type: "integer", minimum: 1, maximum: 50, default: 25 },
      },
    },
  },
  {
    name: "jarvis_get_boot_context",
    description:
      "Return Jarvis's model-agnostic boot context: hard safety rules, active 5-day MBBS course rotation (Africa/Lagos), current Studio queue summary, recent optimization proposals, and Google Drive read-only configuration so any AI model can attach and resume safely.",
    inputSchema: {
      type: "object",
      properties: {
        queue_limit: { type: "integer", minimum: 1, maximum: 25, default: 10 },
        proposals_limit: { type: "integer", minimum: 1, maximum: 25, default: 10 },
      },
    },
  },
  {
    name: "trigger_jarvis_run",
    description:
      "Dispatch a lightweight GitHub Actions repository_dispatch ('jarvis_wakeup') event to run Jarvis on lenchingozi2-web/yt-automation-agent.",
    inputSchema: {
      type: "object",
      properties: {
        mode: {
          type: "string",
          enum: ["auto", "sweep", "generate", "analyze", "research", "dry-run"],
          default: "sweep",
        },
        reason: { type: "string", description: "Short operational note for the dispatch payload." },
        video_id: { type: "string", description: "Optional Studio video UUID." },
        youtube_video_id: { type: "string", description: "Optional 11-char YouTube video ID." },
      },
    },
  },
] as const;

export const JARVIS_MB_COURSES = [
  "Anatomical Pathology",
  "Chemical Pathology",
  "Haematology/Immuno",
  "Microbiology",
  "Pharmacology",
] as const;

const BLOCKED_AUTO_MODES = new Set(["custom", "custom_video", "custom_creation", "ai_cinema", "ai_cinema_mode"]);
const PROMOTION_GUARD_RE = /(?:\/api\/promotion|promotion_package|youtube_promotion|paid_promotion|start_promotion|boost_video|google_ads)/i;

function asObj(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function summarizeAssetForMcp(asset: PodcastVisualAsset) {
  return {
    id: asset.id,
    title: asset.title,
    category: asset.category,
    organ_system: asset.organ_system,
    stain_or_modality: asset.stain_or_modality,
    primary_concepts: asset.primary_concepts,
    synonyms: asset.synonyms,
    visible_structures: asset.visible_structures,
    negative_tags: asset.negative_tags,
    caption_label: asset.caption_label,
    exam_notes: asset.exam_notes,
    copyright_status: asset.copyright_status,
    verified: asset.verified,
    usage_count: asset.usage_count,
  };
}

export async function executeMcpTool(
  toolName: string,
  rawArgs: unknown,
  ownerEmail: string,
  deps: McpRuntimeDeps = {},
): Promise<{ ok: true; data: Record<string, unknown>; summary: string; meta?: Record<string, unknown> } | { ok: false; blocked?: boolean; error: string; meta?: Record<string, unknown> }> {
  const args = asObj(rawArgs);
  const db = deps.db || mcpServiceClient();
  const fetchImpl = deps.fetchImpl || fetch;
  const dispatch = deps.dispatchWorker || dispatchStudioWorker;
  const now = (deps.now || (() => new Date()))();
  const insertVideoFn = deps.insertVideo || safeInsertVideo;
  const owner = ownerEmail.trim().toLowerCase();

  // Hard guard: never invoke YouTube Promotions / paid promotion endpoints.
  if (PROMOTION_GUARD_RE.test(toolName) || PROMOTION_GUARD_RE.test(JSON.stringify(args))) {
    return {
      ok: false,
      blocked: true,
      error: "Blocked by Monetization Safety Rule: YouTube Promotions package and /api/promotion endpoints are strictly forbidden.",
    };
  }

  // Hard guard: block autonomous Custom Video or AI Cinema unless explicitly commanded by the owner.
  const explicitOwnerCommand = args.explicit_owner_command === true;
  const requestedMode = typeof args.mode === "string" ? args.mode.trim().toLowerCase() : "";
  const wantsBlockedCustom = args.custom_creation === true && toolName !== "create_podcast_job" && args.podcast_mode !== true;
  const wantsBlockedCinema = args.ai_cinema_mode === true;
  if (!explicitOwnerCommand && (BLOCKED_AUTO_MODES.has(requestedMode) || wantsBlockedCustom || wantsBlockedCinema)) {
    return {
      ok: false,
      blocked: true,
      error: "Blocked by Mandate Rule: Custom Video (custom_creation) and AI Cinema (ai_cinema_mode) require explicit_owner_command: true.",
    };
  }

  switch (toolName) {
    case "jarvis_get_boot_context": {
      const queueLimit = Math.max(1, Math.min(25, Math.round(Number(args.queue_limit) || 10)));
      const proposalsLimit = Math.max(1, Math.min(25, Math.round(Number(args.proposals_limit) || 10)));
      const lagosDay = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Africa/Lagos",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(now);
      const epochDay = Math.floor(Date.parse(`${lagosDay}T00:00:00Z`) / 86_400_000);
      const rotationIndex = ((epochDay % JARVIS_MB_COURSES.length) + JARVIS_MB_COURSES.length) % JARVIS_MB_COURSES.length;
      const activeCourse = JARVIS_MB_COURSES[rotationIndex];

      const queueRes = await db.from("videos").select("*").order("created_at", { ascending: false }).limit(queueLimit);
      const recentJobs = (queueRes.error ? [] : (queueRes.data || [])).map((row) => {
        const video = normalizeVideo(row);
        return {
          job_id: video.id,
          title: video.title,
          status: video.status,
          mode: video.podcast_mode ? "podcast" : video.ai_cinema_mode ? "ai_cinema" : video.custom_creation ? "custom" : "auto",
          publish_status: video.publish_status || null,
          youtube_id: video.youtube_id || null,
          created_at: video.created_at || null,
        };
      });
      const statusCounts: Record<string, number> = { pending: 0, rendering: 0, completed: 0, failed: 0 };
      for (const job of recentJobs) {
        statusCounts[job.status] = (statusCounts[job.status] || 0) + 1;
      }

      const proposalsRes = await db
        .from("channel_optimization_proposals")
        .select("*")
        .eq("owner_email", owner)
        .order("created_at", { ascending: false })
        .limit(proposalsLimit);
      const proposalsMigrationNeeded = Boolean(proposalsRes.error && isMissingPhase4TableError(proposalsRes.error));
      const recentProposals = (proposalsRes.error ? [] : (proposalsRes.data || [])) as ChannelOptimizationProposal[];
      const pendingCount = recentProposals.filter((p) => p.status === "pending").length;

      const driveFolderId = runtimeEnv("JARVIS_DRIVE_FOLDER_ID") || "1zeqZMXAzpxP4hes2khmrY4-__SCbfG-B";
      const serviceAccount = runtimeEnv("GCP_SERVICE_ACCOUNT") || "lenxiq-drive-reader@project-8d606356-f1fd-48ec-96c.iam.gserviceaccount.com";

      return {
        ok: true,
        summary: `Jarvis boot context loaded (day=${lagosDay}, course=${activeCourse}, jobs=${recentJobs.length}, proposals=${recentProposals.length}).`,
        data: {
          version: MCP_SERVER_INFO.version,
          timezone: "Africa/Lagos",
          current_day_lagos: lagosDay,
          course_cycle: {
            courses: JARVIS_MB_COURSES,
            rotation_index: rotationIndex,
            active_course: activeCourse,
          },
          daily_targets: {
            podcasts: { count: 2, duration_minutes: 30, format: "16:9", source: "Google Drive text-only (MCQs/theory/practical)" },
            auto_long: { count: 1, duration_minutes: "10-30", format: "16:9", thumbnail_mode: "video_frame" },
            auto_short: { count: 1, duration_minutes: "1-3", format: "9:16", source: "derived strictly from same-day uploaded auto_long" },
            custom_video: 0,
            ai_cinema: 0,
          },
          safety_guards: {
            allow_promotions: false,
            block_api_promotion_endpoint: true,
            auto_custom_video: false,
            auto_ai_cinema: false,
            require_explicit_owner_command_for_custom_or_cinema: true,
            keyless_wif_oidc_only: true,
            drive_read_only: true,
            min_schedule_minutes: MIN_MCP_SCHEDULE_MINUTES,
            respect_manual_thumbnail_overrides: true,
            verified_assets_only: true,
            modal_monthly_safe_cap_usd: MODAL_APP_HARD_CAP_USD,
            mcp_max_daily_jobs: getMcpMaxDailyJobs(),
          },
          core_rules: [
            "ZERO YouTube Promotions package — organic growth only (monetization eligibility).",
            "NEVER auto-generate Custom Video (custom_creation) or AI Cinema (ai_cinema_mode) without explicit_owner_command=true.",
            "Keyless WIF/OIDC authentication only — zero static Service Account JSON keys.",
            "Google Drive is strictly read-only (drive.readonly, text extraction only).",
            "Stage all uploads as private with publishAt >= now + 60 minutes.",
            "Never overwrite manually overridden or locked YouTube thumbnails.",
            "Never invent [ASSET: <uuid>] IDs or set verified=true on podcast visual assets.",
          ],
          drive: {
            folder_id: driveFolderId,
            service_account: serviceAccount,
            scope: "https://www.googleapis.com/auth/drive.readonly",
          },
          queue_summary: {
            counts_in_window: statusCounts,
            recent_count: recentJobs.length,
            recent_jobs: recentJobs,
          },
          optimization_proposals: {
            migration_needed: proposalsMigrationNeeded,
            pending_count: pendingCount,
            recent_count: recentProposals.length,
            recent: recentProposals,
          },
        },
      };
    }

    case "search_podcast_assets": {
      const query = typeof args.query === "string" ? args.query.trim() : "";
      const organSystem = typeof args.organ_system === "string" ? args.organ_system.trim() : "";
      const category = typeof args.category === "string" ? args.category.trim() : "";
      const verifiedOnly = args.verified_only !== false;
      const excludeRestricted = args.exclude_restricted !== false;
      const limit = Math.max(1, Math.min(50, Math.round(Number(args.limit) || 20)));

      const { rows, error } = await fetchAllPodcastVisualAssetRows(db, owner);
      if (error) {
        const message = (error as { message?: string } | null)?.message || "Could not query podcast_visual_assets.";
        return { ok: false, error: sanitizeUpstreamError(message, 240) };
      }

      let assets = rows.map((row) => normalizePodcastVisualAsset(row));
      if (verifiedOnly) assets = assets.filter((item) => item.verified);
      if (excludeRestricted) assets = assets.filter((item) => item.copyright_status !== "restricted");
      if (category) assets = assets.filter((item) => item.category === category);
      if (organSystem) {
        const needle = organSystem.toLowerCase();
        assets = assets.filter((item) => item.organ_system.toLowerCase().includes(needle));
      }

      let matched: { asset: PodcastVisualAsset; score?: number }[];
      if (query) {
        const strict = matchPodcastAssets(query, assets, {
          verifiedOnly,
          excludeRestricted,
          limit,
        });
        if (strict.length > 0) {
          matched = strict.map((m) => ({ asset: m.asset, score: m.score }));
        } else {
          // Fall back to vault text filter while STILL respecting negative_tags exclusion & verifiedOnly.
          const fallback = filterPodcastAssetsForVault(assets, { query, category, organSystem, verified: verifiedOnly ? "verified" : "all" });
          const blockedIds = new Set(
            assets
              .filter((item) => evaluatePodcastAssetMatch(query, item, { verifiedOnly, excludeRestricted }).rejectedReason === "negative_tag")
              .map((item) => item.id),
          );
          matched = fallback.filter((item) => !blockedIds.has(item.id)).slice(0, limit).map((asset) => ({ asset }));
        }
      } else {
        matched = assets.slice(0, limit).map((asset) => ({ asset }));
      }

      return {
        ok: true,
        summary: `Found ${matched.length} podcast asset(s) (verified_only=${verifiedOnly}).`,
        meta: { count: matched.length, verified_only: verifiedOnly },
        data: {
          count: matched.length,
          verified_only: verifiedOnly,
          exclude_restricted: excludeRestricted,
          assets: matched.map(({ asset, score }) => ({
            ...summarizeAssetForMcp(asset),
            ...(typeof score === "number" ? { match_score: score } : {}),
          })),
        },
      };
    }

    case "get_podcast_asset": {
      const id = jobIdOf(args.id);
      if (!id) return { ok: false, error: "Provide a valid Podcast Asset UUID in id." };
      const row = await findOwnedPodcastVisualAsset(db, owner, id);
      const asset = normalizePodcastVisualAsset(row);
      return {
        ok: true,
        summary: `Loaded podcast asset ${asset.title}.`,
        meta: { asset_id: asset.id },
        data: { asset: summarizeAssetForMcp(asset) },
      };
    }

    case "update_podcast_asset_notes": {
      const id = jobIdOf(args.id);
      if (!id) return { ok: false, error: "Provide a valid Podcast Asset UUID in id." };
      if ("verified" in args && args.verified === true) {
        return {
          ok: false,
          blocked: true,
          error: "MCP cannot set verified=true; human verification in LenxiQ Studio UI is mandatory for medical accuracy.",
          meta: { asset_id: id },
        };
      }
      const safePatch: Record<string, unknown> = {};
      if (typeof args.exam_notes === "string") safePatch.exam_notes = sanitizeMultilineText(args.exam_notes, 2000);
      if (Array.isArray(args.synonyms)) safePatch.synonyms = args.synonyms;
      if (Array.isArray(args.negative_tags)) safePatch.negative_tags = args.negative_tags;
      if (typeof args.caption_label === "string") safePatch.caption_label = sanitizeAssetText(args.caption_label, 120);
      if (!Object.keys(safePatch).length) {
        return { ok: false, error: "Provide at least one of exam_notes, synonyms, negative_tags, or caption_label." };
      }
      const updated = await updatePodcastVisualAsset(db, owner, id, safePatch);
      return {
        ok: true,
        summary: `Updated notes on podcast asset ${updated.asset.title} (verified=${updated.asset.verified}).`,
        meta: { asset_id: updated.asset.id },
        data: { asset: summarizeAssetForMcp(updated.asset), message: updated.message },
      };
    }

    case "estimate_podcast_cost": {
      const script = typeof args.script === "string" ? args.script.trim() : "";
      if (!script) return { ok: false, error: "Provide a non-empty podcast script to estimate cost." };
      const lipsyncEnabled = args.lipsync_enabled !== false;
      const aspectRatio = args.aspect_ratio === "9:16" ? "9:16" : "16:9";
      const speakingSeconds = estimatePodcastSpeakingSeconds(script, 2);
      const estimate = lipsyncEnabled
        ? estimateMuseTalkLipSync({ speakingSeconds, visibleHostRatio: 0.85, gpuType: "L4", includeColdStart: true })
        : {
            speaking_seconds: speakingSeconds,
            visible_speaking_seconds: 0,
            gpu_type: "L4" as const,
            gpu_seconds: 0,
            estimated_usd: 0,
            reserved_usd: 0,
            per_speaking_minute_usd: 0,
          };

      let monthlyUsage: { committed_usd: number; remaining_safe_budget_usd: number } | null = null;
      let budgetNote = "";
      try {
        const usage = await getMonthlyModalUsage(db);
        const committed = Number(usage.total_usd.toFixed(4));
        const remaining = Math.max(0, Number((MODAL_APP_HARD_CAP_USD - usage.total_usd).toFixed(4)));
        monthlyUsage = {
          committed_usd: committed,
          remaining_safe_budget_usd: remaining,
        };
      } catch (err) {
        budgetNote = sanitizeUpstreamError(err instanceof Error ? err.message : "Budget ledger unavailable.", 160);
      }

      const fitsBudget = monthlyUsage ? monthlyUsage.remaining_safe_budget_usd >= estimate.reserved_usd : true;
      return {
        ok: true,
        summary: `Estimated $${estimate.estimated_usd.toFixed(4)} (${Math.round(speakingSeconds)}s, lipsync=${lipsyncEnabled}).`,
        data: {
          aspect_ratio: aspectRatio,
          lipsync_enabled: lipsyncEnabled,
          estimated_speaking_seconds: speakingSeconds,
          estimated_cost_usd: estimate.estimated_usd,
          reserved_cost_usd: estimate.reserved_usd,
          per_speaking_minute_usd: estimate.per_speaking_minute_usd,
          monthly_safe_cap_usd: MODAL_APP_HARD_CAP_USD,
          monthly_soft_warning_usd: MODAL_SOFT_WARNING_USD,
          monthly_committed_usd: monthlyUsage?.committed_usd ?? null,
          remaining_safe_budget_usd: monthlyUsage?.remaining_safe_budget_usd ?? null,
          fits_monthly_budget: fitsBudget,
          ...(budgetNote ? { note: budgetNote } : {}),
        },
      };
    }

    case "create_podcast_job": {
      const title = typeof args.title === "string" ? args.title.replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 120) : "";
      const description = typeof args.description === "string" ? args.description.replace(/[<>]/g, "").trim().slice(0, 4800) : "";
      if (!title || title.length < 3) return { ok: false, error: "Provide a podcast title (at least 3 characters)." };
      if (!description || description.length < 10) return { ok: false, error: "Provide a podcast description (at least 10 characters)." };

      const hostAName = typeof args.host_a_name === "string" && args.host_a_name.trim() ? args.host_a_name.trim().slice(0, 40) : "Host A";
      const hostBName = typeof args.host_b_name === "string" && args.host_b_name.trim() ? args.host_b_name.trim().slice(0, 40) : "Host B";
      const rawHostAVoice = typeof args.host_a_voice === "string" ? args.host_a_voice.trim() : DEFAULT_HOST_A_VOICE;
      const rawHostBVoice = typeof args.host_b_voice === "string" ? args.host_b_voice.trim() : DEFAULT_HOST_B_VOICE;
      const hostAVoice = KOKORO_VOICE_IDS.includes(rawHostAVoice) ? rawHostAVoice : DEFAULT_HOST_A_VOICE;
      const hostBVoice = KOKORO_VOICE_IDS.includes(rawHostBVoice) ? rawHostBVoice : DEFAULT_HOST_B_VOICE;

      const structuredTurns = normalizeTurnsArray(args.turns);
      const parsedScriptTurns = typeof args.script === "string" && args.script.trim()
        ? parsePodcastDialogueScript(args.script, hostAName, hostBName)
        : [];
      const turns = structuredTurns.length ? structuredTurns : parsedScriptTurns;
      if (!turns.length) {
        return { ok: false, error: "Provide a non-empty dialogue script (HOST_A:/HOST_B:) or turns array." };
      }

      // 1. Enforce MCP 24h job limit
      const dailyMcp = await getMcpDailyJobUsage(db, owner, now);
      if (dailyMcp.used >= dailyMcp.limit) {
        return {
          ok: false,
          blocked: true,
          error: `Daily MCP job cap reached (${dailyMcp.used}/${dailyMcp.limit} jobs in the last 24 hours). Wait before queuing another podcast job.`,
          meta: { mcp_daily_used: dailyMcp.used, mcp_daily_limit: dailyMcp.limit },
        };
      }

      // 2. Enforce Studio daily production quota
      const studioQuota = await quotaOf(db);
      if (studioQuota.used >= studioQuota.limit) {
        return {
          ok: false,
          blocked: true,
          error: `Studio daily production allowance reached (${studioQuota.used}/${studioQuota.limit} today, resets 00:00 WAT).`,
          meta: { studio_daily_used: studioQuota.used, studio_daily_limit: studioQuota.limit },
        };
      }

      // 3. Enforce Modal monthly safe budget cap when MuseTalk lip-sync is enabled
      const lipsyncEnabled = args.lipsync_enabled !== false;
      const fullDialogue = formatTurnsToDialogueScript(turns);
      const speakingSeconds = estimatePodcastSpeakingSeconds(fullDialogue, 2);
      const estimate = lipsyncEnabled
        ? estimateMuseTalkLipSync({ speakingSeconds, visibleHostRatio: 0.85, gpuType: "L4", includeColdStart: true })
        : { speaking_seconds: speakingSeconds, visible_speaking_seconds: 0, gpu_type: "L4" as const, gpu_seconds: 0, estimated_usd: 0, reserved_usd: 0, per_speaking_minute_usd: 0 };

      let remainingBudget: number | null = null;
      if (lipsyncEnabled) {
        const usage = await getMonthlyModalUsage(db);
        remainingBudget = Math.max(0, Number((MODAL_APP_HARD_CAP_USD - usage.total_usd).toFixed(4)));
        if (remainingBudget < estimate.reserved_usd) {
          return {
            ok: false,
            blocked: true,
            error: `Modal monthly safe budget ($${MODAL_APP_HARD_CAP_USD.toFixed(2)}) would be exceeded (remaining $${remainingBudget.toFixed(2)}, estimated reserve $${estimate.reserved_usd.toFixed(4)}). Retry with lipsync_enabled=false.`,
            meta: { remaining_safe_budget_usd: remainingBudget, reserved_usd: estimate.reserved_usd },
          };
        }
      }

      const cutawayMode: PodcastCutawayMode =
        args.cutaway_mode === "verified_only" ||
        args.cutaway_mode === "hosts_only" ||
        args.cutaway_mode === "sparse_cutaways"
          ? args.cutaway_mode
          : "verified_and_pixabay";
      const displayStyle: PodcastDisplayMode =
        args.display_style === "popup_callout" || args.display_style === "detail_pip"
          ? args.display_style
          : "showcase_panel";
      const aspectRatio = args.aspect_ratio === "9:16" ? "9:16" : "16:9";
      const thumbnailMode = args.thumbnail_mode === "video_frame" ? "video_frame" : "brand";
      const rawThumbKey = typeof args.thumbnail_asset_key === "string" ? args.thumbnail_asset_key.trim() : "";
      const thumbnailAssetKey = /^(?:podcast-assets|custom-clips)\/[A-Za-z0-9._/-]{1,220}\.(?:jpe?g|png|webp)$/i.test(rawThumbKey) && !rawThumbKey.includes("..") && !rawThumbKey.includes("//")
        ? rawThumbKey
        : undefined;
      const rawJarvisTicketId = typeof args.jarvis_ticket_id === "string" ? args.jarvis_ticket_id.trim() : "";
      const jarvisTicketId = /^jrv-[A-Za-z0-9:_-]{4,80}$/.test(rawJarvisTicketId) ? rawJarvisTicketId : undefined;
      const tags = Array.isArray(args.tags)
        ? args.tags.filter((t): t is string => typeof t === "string" && !!t.trim()).map((t) => t.trim().slice(0, 40)).slice(0, 20)
        : ["podcast", "lenxiq"];

      const scenes = buildScenesFromTurns(turns);
      const durationSeconds = Math.max(60, Math.round(speakingSeconds));
      const draft: Draft = {
        title,
        description,
        tags,
        format: aspectRatio,
        duration_seconds: durationSeconds,
        thumbnail_title: title,
        thumbnail_mode: thumbnailMode,
        ...(thumbnailAssetKey ? { thumbnail_asset_key: thumbnailAssetKey } : {}),
        ...(jarvisTicketId ? { jarvis_ticket_id: jarvisTicketId } : {}),
        custom_creation: true,
        podcast_mode: true,
        podcast_script_mode: "dual_kokoro",
        podcast_turns: turns,
        podcast_cutaway_mode: cutawayMode,
        podcast_display_mode: displayStyle,
        lipsync_enabled: lipsyncEnabled,
        host_a_name: hostAName,
        host_b_name: hostBName,
        host_a_voice: hostAVoice,
        host_b_voice: hostBVoice,
        podcast_host_a_asset_key: DEFAULT_USER_HOST_AVATAR_KEY,
        podcast_host_b_asset_key: DEFAULT_FEMALE_CO_HOST_AVATAR_KEY,
        speaker_count: 2,
        speaker_layout: "dynamic_studio",
        show_captions: true,
        avatar_mode: "off",
        scenes,
      };

      const ownerUserId = await resolveMcpOwnerUserId(db, owner, deps.ownerUserId);
      const saved = await insertVideoFn(db, draft, ownerUserId);
      const normalized = normalizeVideo(saved);
      // Never pass normalized.id here: dispatchStudioWorker's optional arg is thumbnail_video_id (--retry-thumbnail).
      const workerDispatch = await dispatch();

      return {
        ok: true,
        summary: `Queued dual-host podcast job ${normalized.id} ("${title}").`,
        meta: { job_id: normalized.id, lipsync_enabled: lipsyncEnabled, estimated_cost_usd: estimate.estimated_usd },
        data: {
          job_id: normalized.id,
          status: normalized.status,
          title: normalized.title,
          aspect_ratio: aspectRatio,
          turns_count: turns.length,
          estimated_speaking_seconds: speakingSeconds,
          lipsync_enabled: lipsyncEnabled,
          estimated_cost_usd: estimate.estimated_usd,
          remaining_safe_budget_usd: remainingBudget,
          mcp_daily_jobs_used: dailyMcp.used + 1,
          mcp_daily_jobs_limit: dailyMcp.limit,
          worker_dispatched: workerDispatch.dispatched,
          note: workerDispatch.note || "Podcast render queued.",
        },
      };
    }

    case "list_queue": {
      const statusFilter = typeof args.status === "string" && ["pending", "rendering", "completed", "failed"].includes(args.status)
        ? args.status
        : "";
      const limit = Math.max(1, Math.min(50, Math.round(Number(args.limit) || 15)));
      let query = db.from("videos").select("*").order("created_at", { ascending: false }).limit(limit);
      if (statusFilter) query = query.eq("status", statusFilter);
      const { data, error } = await query;
      if (error) return { ok: false, error: sanitizeUpstreamError(error.message || "Could not list Studio queue.", 220) };
      const items = (data || []).map((row) => {
        const video = normalizeVideo(row);
        return {
          job_id: video.id,
          title: video.title,
          status: video.status,
          mode: video.podcast_mode ? "podcast" : video.ai_cinema_mode ? "ai_cinema" : video.custom_creation ? "custom" : "auto",
          format: video.format,
          created_at: video.created_at || null,
          completed_at: video.completed_at || null,
          progress_note: video.progress_note || null,
          publish_status: video.publish_status || null,
          publish_at: video.publish_at || null,
          youtube_id: video.youtube_id || null,
          download_ready: Boolean(video.status === "completed" && video.video_url),
          error_message: video.error_message || null,
        };
      });
      return {
        ok: true,
        summary: `Listed ${items.length} Studio queue job(s).`,
        data: { count: items.length, jobs: items },
      };
    }

    case "get_job_status": {
      const jobId = jobIdOf(args.job_id);
      if (!jobId) return { ok: false, error: "Provide a valid UUID in job_id." };
      const row = await findVideo(db, jobId);
      if (!row) return { ok: false, error: "Studio job not found." };
      const video = normalizeVideo(row);
      const rawScenes = typeof row.scenes === "string" ? (() => { try { return JSON.parse(row.scenes); } catch { return []; } })() : row.scenes;
      const firstStudio = Array.isArray(rawScenes) && rawScenes[0] && typeof rawScenes[0] === "object"
        ? ((rawScenes[0] as Record<string, unknown>)._studio as Record<string, unknown> | undefined) || {}
        : {};

      let actualModalUsd = 0;
      const ledgerRes = await db
        .from("modal_usage_ledger")
        .select("actual_usd,estimated_usd,status")
        .eq("video_id", jobId)
        .limit(50);
      if (!ledgerRes.error && Array.isArray(ledgerRes.data)) {
        actualModalUsd = Number(
          ledgerRes.data
            .reduce((sum, entry) => sum + Number(entry.actual_usd ?? entry.estimated_usd ?? 0), 0)
            .toFixed(6),
        );
      }

      return {
        ok: true,
        summary: `Job ${jobId} status=${video.status}.`,
        meta: { job_id: jobId, status: video.status },
        data: {
          job_id: video.id,
          title: video.title,
          status: video.status,
          mode: video.podcast_mode ? "podcast" : video.ai_cinema_mode ? "ai_cinema" : video.custom_creation ? "custom" : "auto",
          format: video.format,
          actual_duration_seconds: video.actual_duration_seconds ?? null,
          progress_note: video.progress_note || null,
          error_message: video.error_message || null,
          actual_modal_usd: actualModalUsd,
          download_ready: Boolean(video.status === "completed" && video.video_url),
          has_full_quality_master: Boolean(video.has_full_quality_master),
          publish_status: video.publish_status || null,
          publish_at: video.publish_at || null,
          youtube_id: video.youtube_id || null,
          youtube_url: video.youtube_url || null,
          verified_assets_matched: firstStudio.verified_assets_matched ?? firstStudio.podcast_cutaways_matched ?? [],
          warnings: firstStudio.render_warnings ?? firstStudio.lipsync_warnings ?? [],
          jarvis_staging_notes: firstStudio.jarvis_staging_notes ?? null,
        },
      };
    }

    case "list_channel_videos": {
      const limit = Math.max(1, Math.min(50, Math.round(Number(args.limit) || 20)));
      const report = await listChannelVideos({ limit, fetchImpl, db });
      return {
        ok: true,
        summary: `Loaded ${report.videos.length} channel video(s) via ${report.source}.`,
        data: report as unknown as Record<string, unknown>,
      };
    }

    case "get_video_performance": {
      const videoId = typeof args.video_id === "string" ? args.video_id.trim() : "";
      if (!isValidYouTubeVideoId(videoId)) {
        return { ok: false, error: "Provide a valid 11-character YouTube video_id." };
      }
      const days = Math.max(1, Math.min(365, Math.round(Number(args.days) || 28)));
      const report = await getVideoPerformance({ videoId, days, fetchImpl });
      return {
        ok: true,
        summary: `Performance report for ${videoId}: analytics_status=${report.analytics_status}.`,
        meta: { video_id: videoId, analytics_status: report.analytics_status },
        data: report as unknown as Record<string, unknown>,
      };
    }

    case "stage_youtube_upload": {
      const jobId = jobIdOf(args.job_id);
      if (!jobId) return { ok: false, error: "Provide a valid Studio UUID in job_id." };

      // Hard safety enforcement: NEVER allow immediate public publishing via MCP!
      if (args.publish_now === true || args.immediate === true) {
        return {
          ok: false,
          blocked: true,
          error: "MCP cannot publish directly to immediate public. All MCP-staged uploads must be private with publishAt at least 60 minutes in the future.",
          meta: { job_id: jobId },
        };
      }
      if (typeof args.privacy_status === "string" && args.privacy_status.trim().toLowerCase() !== "private") {
        return {
          ok: false,
          blocked: true,
          error: `MCP cannot set privacy_status='${args.privacy_status}'. All MCP-staged uploads are strictly locked to privacyStatus='private' with a future publishAt (>= +60 minutes).`,
          meta: { job_id: jobId },
        };
      }

      const requestedMinutes = args.schedule_minutes === undefined ? MIN_MCP_SCHEDULE_MINUTES : Number(args.schedule_minutes);
      if (!Number.isFinite(requestedMinutes)) {
        return { ok: false, error: "schedule_minutes must be a valid number (>= 60)." };
      }
      const effectiveScheduleMinutes = Math.max(
        MIN_MCP_SCHEDULE_MINUTES,
        Math.min(MAX_MCP_SCHEDULE_MINUTES, Math.round(requestedMinutes)),
      );
      const clampedToMin = requestedMinutes < MIN_MCP_SCHEDULE_MINUTES;
      const publishAtIso = new Date(now.getTime() + effectiveScheduleMinutes * 60_000).toISOString();

      const original = await findVideo(db, jobId);
      if (!original) return { ok: false, error: "Studio job not found." };
      const video = normalizeVideo(original);
      if (video.status !== "completed" || !video.video_url) {
        return { ok: false, error: "Only completed renders with a saved MP4 can be staged for YouTube upload." };
      }
      if (video.youtube_url || video.youtube_id || video.publish_status === "uploaded") {
        return { ok: false, error: "This video is already uploaded to YouTube." };
      }

      const storedScenes = typeof original.scenes === "string" ? JSON.parse(original.scenes) : original.scenes;
      const scenes = Array.isArray(storedScenes) ? storedScenes.map((scene: Record<string, unknown>) => ({ ...scene })) : [];
      if (!scenes.length) return { ok: false, error: "This video has no editable scene metadata." };
      const first = scenes[0];
      const meta = (first._studio && typeof first._studio === "object" ? first._studio : {}) as Record<string, unknown>;
      if (meta.discard_requested_at) return { ok: false, error: "This production is being deleted." };

      const nextTitle = typeof args.title === "string" && args.title.trim()
        ? args.title.replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 100)
        : video.title;
      const nextDescription = typeof args.description === "string" && args.description.trim()
        ? args.description.replace(/[<>]/g, "").trim().slice(0, 4800)
        : video.description;
      const nextTags = Array.isArray(args.tags)
        ? args.tags.filter((t): t is string => typeof t === "string" && !!t.trim()).map((t) => t.replace(/[<>]/g, "").trim()).slice(0, 25)
        : video.tags;
      const nextChapters = Array.isArray(args.chapters)
        ? args.chapters
            .filter((item): item is { start: number; title: string } =>
              Boolean(item && typeof item === "object" && Number.isFinite(Number((item as Record<string, unknown>).start)) && typeof (item as Record<string, unknown>).title === "string"))
            .map((item) => ({
              start: Math.max(0, Math.round(Number(item.start))),
              title: String(item.title).replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 80),
            }))
            .filter((item) => item.title.length > 0)
            .slice(0, 30)
        : undefined;
      const alternateTitles = Array.isArray(args.alternate_titles)
        ? args.alternate_titles
            .filter((t): t is string => typeof t === "string" && !!t.trim())
            .map((t) => t.replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 100))
            .slice(0, 5)
        : [];
      const thumbnailNotes = typeof args.thumbnail_notes === "string"
        ? sanitizeMultilineText(args.thumbnail_notes, 800)
        : "";

      first._studio = {
        ...meta,
        description: nextDescription,
        tags: nextTags,
        ...(nextChapters?.length ? { youtube_chapters: nextChapters } : {}),
        publish_at: publishAtIso,
        publish_approved_at: now.toISOString(),
        publish_approved_by: "mcp:jarvis",
        publish_requested: true,
        publish_status: "pending",
        publish_attempts: 0,
        publish_error: null,
        publish_retry_at: null,
        jarvis_staging_notes: {
          alternate_titles: alternateTitles,
          thumbnail_notes: thumbnailNotes,
          staged_at: now.toISOString(),
        },
        progress_note: `Staged by Jarvis as private (scheduled for ${publishAtIso}).`,
      };

      const packedScenes = typeof original.scenes === "string" ? JSON.stringify(scenes) : scenes;
      const { data: updatedRow, error: updateError } = await db
        .from("videos")
        .update({ title: nextTitle, scenes: packedScenes })
        .eq("id", jobId)
        .eq("status", "completed")
        .select("*")
        .maybeSingle();
      if (updateError) return { ok: false, error: sanitizeUpstreamError(updateError.message || "Could not stage upload.", 220) };
      if (!updatedRow) return { ok: false, error: "This video changed while staging. Retry once." };

      // Drain pending YouTube uploads (never pass jobId as thumbnail_video_id).
      const workerDispatch = await dispatch();
      return {
        ok: true,
        summary: `Staged job ${jobId} as private for YouTube publishAt ${publishAtIso} (+${effectiveScheduleMinutes}m).`,
        meta: { job_id: jobId, publish_at: publishAtIso, schedule_minutes: effectiveScheduleMinutes },
        data: {
          job_id: jobId,
          title: nextTitle,
          privacy_status: "private",
          publish_at: publishAtIso,
          schedule_minutes: effectiveScheduleMinutes,
          clamped_to_minimum_60m: clampedToMin,
          alternate_titles: alternateTitles,
          thumbnail_notes: thumbnailNotes,
          worker_dispatched: workerDispatch.dispatched,
          note: workerDispatch.note || "Queued for private scheduled YouTube upload.",
        },
      };
    }

    case "propose_channel_optimization": {
      const proposalType = String(args.proposal_type || "").trim() as ChannelProposalType;
      if (!PROPOSAL_TYPES.includes(proposalType)) {
        return { ok: false, error: `proposal_type must be one of: ${PROPOSAL_TYPES.join(", ")}.` };
      }
      const videoId = typeof args.video_id === "string" ? args.video_id.trim() : "";
      if (["title_swap", "thumbnail_swap", "description_update"].includes(proposalType) && !isValidYouTubeVideoId(videoId)) {
        return { ok: false, error: `${proposalType} requires a valid 11-character YouTube video_id.` };
      }
      if (videoId && !isValidYouTubeVideoId(videoId)) {
        return { ok: false, error: "video_id must be empty or a valid 11-character YouTube video ID." };
      }
      const title = sanitizeAssetText(args.title, 180);
      const summary = sanitizeMultilineText(args.summary, 2000);
      const hookDiagnosis = sanitizeMultilineText(args.hook_diagnosis, 2000);
      const expectedImpact = sanitizeMultilineText(args.expected_impact, 800);
      const suggestedChanges = asObj(args.suggested_changes);
      if (!title || title.length < 3) return { ok: false, error: "Provide a proposal title (at least 3 characters)." };
      if (!summary || summary.length < 5) return { ok: false, error: "Provide a clear proposal summary." };

      // Always store as status='pending' — MCP can NEVER apply live metadata directly.
      const { data, error } = await db
        .from("channel_optimization_proposals")
        .insert({
          owner_email: owner,
          video_id: videoId,
          proposal_type: proposalType,
          title,
          summary,
          hook_diagnosis: hookDiagnosis,
          suggested_changes: suggestedChanges,
          expected_impact: expectedImpact,
          status: "pending",
        })
        .select("*")
        .single();
      if (error) {
        if (isMissingPhase4TableError(error)) {
          return {
            ok: false,
            error: "channel_optimization_proposals table is missing. Run supabase/migrations/20261229210000_mcp_jarvis_loop.sql in Supabase SQL Editor.",
          };
        }
        return { ok: false, error: sanitizeUpstreamError(error.message || "Could not create proposal.", 220) };
      }
      return {
        ok: true,
        summary: `Created pending ${proposalType} proposal "${title}".`,
        meta: { proposal_id: data.id, proposal_type: proposalType, video_id: videoId || null },
        data: {
          proposal: data,
          note: "Proposal saved as pending for 1-tap human approval in LenxiQ Studio Overview.",
        },
      };
    }

    case "list_optimization_proposals": {
      const status = typeof args.status === "string" && PROPOSAL_STATUSES.includes(args.status as ChannelProposalStatus)
        ? args.status
        : "";
      const limit = Math.max(1, Math.min(50, Math.round(Number(args.limit) || 25)));
      let query = db
        .from("channel_optimization_proposals")
        .select("*")
        .eq("owner_email", owner)
        .order("created_at", { ascending: false })
        .limit(limit);
      if (status) query = query.eq("status", status);
      const { data, error } = await query;
      if (error) {
        if (isMissingPhase4TableError(error)) {
          return { ok: true, summary: "Proposals table not yet migrated.", data: { count: 0, proposals: [], migration_needed: true } };
        }
        return { ok: false, error: sanitizeUpstreamError(error.message || "Could not list proposals.", 220) };
      }
      const proposals = (data || []) as ChannelOptimizationProposal[];
      return {
        ok: true,
        summary: `Listed ${proposals.length} optimization proposal(s).`,
        data: { count: proposals.length, proposals },
      };
    }

    case "trigger_jarvis_run": {
      const allowedModes = new Set(["auto", "sweep", "generate", "analyze", "research", "dry-run"]);
      const runMode = typeof args.mode === "string" && allowedModes.has(args.mode.trim()) ? args.mode.trim() : "sweep";
      const reason = sanitizeAssetText(args.reason, 180);
      const videoId = typeof args.video_id === "string" ? args.video_id.trim() : "";
      const ytId = typeof args.youtube_video_id === "string" ? args.youtube_video_id.trim() : "";
      const payload: Record<string, unknown> = {
        mode: runMode,
        status: "manual_trigger",
        triggered_at: now.toISOString(),
        ...(reason ? { reason } : {}),
        ...(videoId ? { video_id: videoId } : {}),
        ...(isValidYouTubeVideoId(ytId) ? { youtube_video_id: ytId } : {}),
      };
      if (deps.dispatchEvent) {
        const res = await deps.dispatchEvent("jarvis_wakeup", payload);
        return {
          ok: true,
          summary: `Dispatched jarvis_wakeup (mode=${runMode}, dispatched=${res.dispatched}).`,
          data: { event_type: "jarvis_wakeup", mode: runMode, dispatched: res.dispatched, note: res.note || null, payload },
        };
      }
      const token = (
        runtimeEnv("STUDIO_GITHUB_DISPATCH_TOKEN") ||
        runtimeEnv("GITHUB_TOKEN") ||
        runtimeEnv("GH_PAT") ||
        runtimeEnv("GH_TOKEN")
      ).trim();
      if (!token) {
        return {
          ok: false,
          error: "GitHub dispatch token is not configured on this Worker (set STUDIO_GITHUB_DISPATCH_TOKEN).",
        };
      }
      try {
        const res = await dispatchRepositoryEvent(token, "jarvis_wakeup", payload, fetchImpl);
        return {
          ok: true,
          summary: `Dispatched jarvis_wakeup to lenchingozi2-web/yt-automation-agent (mode=${runMode}).`,
          data: { event_type: "jarvis_wakeup", mode: runMode, dispatched: res.dispatched, payload },
        };
      } catch (error) {
        return {
          ok: false,
          error: sanitizeUpstreamError(error instanceof Error ? error.message : "Could not dispatch jarvis_wakeup.", 240),
        };
      }
    }

    default:
      return { ok: false, error: `Unknown MCP tool: ${toolName}` };
  }
}

export async function handleMcpJsonRpcMessage(
  message: unknown,
  ownerEmail: string,
  deps: McpRuntimeDeps = {},
): Promise<JsonRpcResponse | null> {
  if (!message || typeof message !== "object" || Array.isArray(message)) {
    return {
      jsonrpc: "2.0",
      id: null,
      error: { code: -32600, message: "Invalid JSON-RPC request object." },
    };
  }
  const req = message as JsonRpcRequest;
  const id = typeof req.id === "string" || typeof req.id === "number" ? req.id : null;
  const isNotification = req.id === undefined;

  if (req.jsonrpc !== "2.0" || typeof req.method !== "string" || !req.method.trim()) {
    return {
      jsonrpc: "2.0",
      id,
      error: { code: -32600, message: "Expected jsonrpc='2.0' and a non-empty method." },
    };
  }

  const method = req.method.trim();
  if (method === "notifications/initialized" || method === "notifications/cancelled") {
    return isNotification ? null : { jsonrpc: "2.0", id, result: {} };
  }
  if (method === "ping") {
    return { jsonrpc: "2.0", id, result: {} };
  }
  if (method === "initialize") {
    const params = asObj(req.params);
    const requestedVersion = typeof params.protocolVersion === "string" && params.protocolVersion.trim()
      ? params.protocolVersion.trim()
      : MCP_PROTOCOL_VERSION;
    return {
      jsonrpc: "2.0",
      id,
      result: {
        protocolVersion: requestedVersion,
        capabilities: { tools: { listChanged: false } },
        serverInfo: MCP_SERVER_INFO,
        instructions:
          "LenxiQ Studio MCP server. Always search verified podcast assets before scripting, estimate costs before creating jobs, stage uploads as private (+60m minimum), and file pending optimization proposals for human approval.",
      },
    };
  }
  if (method === "tools/list") {
    return {
      jsonrpc: "2.0",
      id,
      result: { tools: MCP_TOOLS },
    };
  }
  if (method === "tools/call") {
    const params = asObj(req.params);
    const toolName = typeof params.name === "string" ? params.name.trim() : "";
    if (!toolName) {
      return {
        jsonrpc: "2.0",
        id,
        error: { code: -32602, message: "tools/call requires params.name." },
      };
    }
    const known = MCP_TOOLS.some((t) => t.name === toolName);
    if (!known) {
      return {
        jsonrpc: "2.0",
        id,
        error: { code: -32601, message: `Unknown tool: ${toolName}` },
      };
    }
    const db = deps.db || mcpServiceClient();
    try {
      const outcome = await executeMcpTool(toolName, params.arguments, ownerEmail, { ...deps, db });
      await recordMcpAuditLog(db, {
        owner_email: ownerEmail,
        tool_name: toolName,
        status: outcome.ok ? "ok" : outcome.blocked ? "blocked" : "error",
        summary: outcome.ok ? outcome.summary : outcome.error,
        meta: outcome.meta,
      });
      if (!outcome.ok) {
        return {
          jsonrpc: "2.0",
          id,
          result: {
            isError: true,
            content: [{ type: "text", text: JSON.stringify({ ok: false, blocked: Boolean(outcome.blocked), error: outcome.error }) }],
          },
        };
      }
      return {
        jsonrpc: "2.0",
        id,
        result: {
          isError: false,
          content: [{ type: "text", text: JSON.stringify({ ok: true, ...outcome.data }) }],
          structuredContent: { ok: true, ...outcome.data },
        },
      };
    } catch (error) {
      const messageText = sanitizeUpstreamError(error instanceof Error ? error.message : "Tool execution failed.", 320);
      await recordMcpAuditLog(db, {
        owner_email: ownerEmail,
        tool_name: toolName,
        status: "error",
        summary: messageText,
      });
      return {
        jsonrpc: "2.0",
        id,
        result: {
          isError: true,
          content: [{ type: "text", text: JSON.stringify({ ok: false, error: messageText }) }],
        },
      };
    }
  }

  return {
    jsonrpc: "2.0",
    id,
    error: { code: -32601, message: `Method not found: ${method}` },
  };
}

export async function approveOptimizationProposal(
  db: SupabaseClient,
  ownerEmail: string,
  proposalId: string,
  options?: { decisionNote?: string; fetchImpl?: typeof fetch },
): Promise<{ ok: true; proposal: ChannelOptimizationProposal; message: string }> {
  const validId = jobIdOf(proposalId);
  if (!validId) throw new StudioRequestError("Provide a valid proposal ID.", 400);
  const owner = ownerEmail.trim().toLowerCase();

  const { data: row, error } = await db
    .from("channel_optimization_proposals")
    .select("*")
    .eq("id", validId)
    .maybeSingle();
  if (error) {
    if (isMissingPhase4TableError(error)) {
      throw new StudioRequestError("Run supabase/migrations/20261229210000_mcp_jarvis_loop.sql first.", 503);
    }
    throw error;
  }
  if (!row) throw new StudioRequestError("Optimization proposal not found.", 404);
  const proposal = row as ChannelOptimizationProposal;
  if (proposal.owner_email.trim().toLowerCase() !== owner) {
    throw new StudioRequestError("You do not have permission to modify this proposal.", 403);
  }
  if (proposal.status === "applied") {
    return { ok: true, proposal, message: "This proposal has already been applied to YouTube." };
  }
  if (proposal.status === "dismissed") {
    throw new StudioRequestError("Dismissed proposals cannot be approved.", 409);
  }

  const nowIso = new Date().toISOString();
  const isLiveAction =
    proposal.proposal_type === "title_swap" ||
    proposal.proposal_type === "description_update" ||
    proposal.proposal_type === "thumbnail_swap";

  let nextStatus: ChannelProposalStatus = "approved";
  let appliedAt: string | null = null;
  let resultMessage = "Proposal approved.";

  if (isLiveAction && isValidYouTubeVideoId(proposal.video_id)) {
    try {
      const outcome = await applyYouTubeProposalUpdate({
        videoId: proposal.video_id,
        proposalType: proposal.proposal_type as "title_swap" | "description_update" | "thumbnail_swap",
        suggestedChanges: asObj(proposal.suggested_changes),
        fetchImpl: options?.fetchImpl,
      });
      if (outcome.applied) {
        nextStatus = "applied";
        appliedAt = nowIso;
      }
      resultMessage = outcome.message;
    } catch (ytError) {
      const errMsg = sanitizeUpstreamError(ytError instanceof Error ? ytError.message : "YouTube update failed.", 320);
      await db
        .from("channel_optimization_proposals")
        .update({
          status: "failed",
          decision_note: errMsg,
          decided_by: owner,
          decided_at: nowIso,
        })
        .eq("id", validId)
        .eq("owner_email", owner);
      throw new StudioRequestError(errMsg, 502);
    }
  }

  const { data: updated, error: updateErr } = await db
    .from("channel_optimization_proposals")
    .update({
      status: nextStatus,
      decision_note: sanitizeAssetText(options?.decisionNote || resultMessage, 400),
      decided_by: owner,
      decided_at: nowIso,
      ...(appliedAt ? { applied_at: appliedAt } : {}),
    })
    .eq("id", validId)
    .eq("owner_email", owner)
    .select("*")
    .single();
  if (updateErr) throw updateErr;

  return { ok: true, proposal: updated as ChannelOptimizationProposal, message: resultMessage };
}

export async function dismissOptimizationProposal(
  db: SupabaseClient,
  ownerEmail: string,
  proposalId: string,
  decisionNote?: string,
): Promise<{ ok: true; proposal: ChannelOptimizationProposal; message: string }> {
  const validId = jobIdOf(proposalId);
  if (!validId) throw new StudioRequestError("Provide a valid proposal ID.", 400);
  const owner = ownerEmail.trim().toLowerCase();

  const { data: row, error } = await db
    .from("channel_optimization_proposals")
    .select("*")
    .eq("id", validId)
    .maybeSingle();
  if (error) {
    if (isMissingPhase4TableError(error)) {
      throw new StudioRequestError("Run supabase/migrations/20261229210000_mcp_jarvis_loop.sql first.", 503);
    }
    throw error;
  }
  if (!row) throw new StudioRequestError("Optimization proposal not found.", 404);
  const proposal = row as ChannelOptimizationProposal;
  if (proposal.owner_email.trim().toLowerCase() !== owner) {
    throw new StudioRequestError("You do not have permission to modify this proposal.", 403);
  }

  const nowIso = new Date().toISOString();
  const { data: updated, error: updateErr } = await db
    .from("channel_optimization_proposals")
    .update({
      status: "dismissed",
      decision_note: sanitizeAssetText(decisionNote || "Dismissed by creator.", 400),
      decided_by: owner,
      decided_at: nowIso,
    })
    .eq("id", validId)
    .eq("owner_email", owner)
    .select("*")
    .single();
  if (updateErr) throw updateErr;

  return { ok: true, proposal: updated as ChannelOptimizationProposal, message: "Proposal dismissed." };
}

const MCP_CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id",
  "Cache-Control": "no-store, no-cache, must-revalidate",
};

function mcpSseFrame(event: string, data: string): string {
  return `event: ${event}\ndata: ${data}\n\n`;
}

function mcpJsonResponse(payload: unknown, status: number, extraHeaders: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      ...MCP_CORS_HEADERS,
      "Content-Type": "application/json; charset=utf-8",
      ...extraHeaders,
    },
  });
}

export function handleMcpOptions(): Response {
  return new Response(null, { status: 204, headers: MCP_CORS_HEADERS });
}

export function handleMcpGet(request: Request): Response {
  const auth = authenticateMcpRequest(request);
  if (!auth.ok) {
    return mcpJsonResponse({ ok: false, error: auth.error }, auth.status);
  }
  const url = new URL(request.url);
  const sessionId = url.searchParams.get("sessionId") || crypto.randomUUID();
  const postEndpoint = `${url.pathname}?sessionId=${encodeURIComponent(sessionId)}`;
  const encoder = new TextEncoder();

  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(mcpSseFrame("endpoint", postEndpoint)));
      controller.enqueue(encoder.encode(": lenxiq-studio-mcp ready\n\n"));
      const heartbeat = setInterval(() => {
        try {
          controller.enqueue(encoder.encode(": ping\n\n"));
        } catch {
          clearInterval(heartbeat);
        }
      }, 20_000);
      request.signal.addEventListener("abort", () => {
        clearInterval(heartbeat);
        try {
          controller.close();
        } catch {
          // Stream already closed.
        }
      });
    },
  });

  return new Response(stream, {
    status: 200,
    headers: {
      ...MCP_CORS_HEADERS,
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      "Mcp-Session-Id": sessionId,
    },
  });
}

export async function handleMcpPost(request: Request, deps: McpRuntimeDeps = {}): Promise<Response> {
  const auth = authenticateMcpRequest(request);
  if (!auth.ok) {
    return mcpJsonResponse({ ok: false, error: auth.error }, auth.status);
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    const parseError: JsonRpcResponse = {
      jsonrpc: "2.0",
      id: null,
      error: { code: -32700, message: "Parse error: expected valid JSON-RPC 2.0 payload." },
    };
    return mcpJsonResponse(parseError, 400);
  }

  const accept = (request.headers.get("accept") || "").toLowerCase();
  const wantsSseOnly = accept.includes("text/event-stream") && !accept.includes("application/json");
  const sessionId =
    request.headers.get("mcp-session-id") ||
    new URL(request.url).searchParams.get("sessionId") ||
    crypto.randomUUID();

  if (Array.isArray(body)) {
    if (!body.length) {
      return mcpJsonResponse(
        { jsonrpc: "2.0", id: null, error: { code: -32600, message: "Empty JSON-RPC batch." } },
        400,
      );
    }
    const responses = (
      await Promise.all(body.slice(0, 20).map((item) => handleMcpJsonRpcMessage(item, auth.ownerEmail, deps)))
    ).filter((res): res is JsonRpcResponse => res !== null);
    if (!responses.length) {
      return new Response(null, { status: 202, headers: { ...MCP_CORS_HEADERS, "Mcp-Session-Id": sessionId } });
    }
    if (wantsSseOnly) {
      return new Response(mcpSseFrame("message", JSON.stringify(responses)), {
        status: 200,
        headers: { ...MCP_CORS_HEADERS, "Content-Type": "text/event-stream; charset=utf-8", "Mcp-Session-Id": sessionId },
      });
    }
    return mcpJsonResponse(responses, 200, { "Mcp-Session-Id": sessionId });
  }

  const response = await handleMcpJsonRpcMessage(body, auth.ownerEmail, deps);
  if (response === null) {
    return new Response(null, { status: 202, headers: { ...MCP_CORS_HEADERS, "Mcp-Session-Id": sessionId } });
  }
  if (wantsSseOnly) {
    return new Response(mcpSseFrame("message", JSON.stringify(response)), {
      status: 200,
      headers: { ...MCP_CORS_HEADERS, "Content-Type": "text/event-stream; charset=utf-8", "Mcp-Session-Id": sessionId },
    });
  }
  return mcpJsonResponse(response, 200, { "Mcp-Session-Id": sessionId });
}

