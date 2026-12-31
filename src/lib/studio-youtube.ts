import { GetObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import { readUpstreamErrorDetail, runtimeEnv, sanitizeUpstreamError } from "./studio-env.ts";
import { r2Client } from "./studio-r2.ts";

export const YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload";
export const YOUTUBE_MANAGE_SCOPE = "https://www.googleapis.com/auth/youtube";
export const YOUTUBE_ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly";

export const YOUTUBE_OAUTH_SCOPES = [
  YOUTUBE_UPLOAD_SCOPE,
  YOUTUBE_MANAGE_SCOPE,
  YOUTUBE_ANALYTICS_SCOPE,
] as const;

export const YOUTUBE_VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const MAX_YOUTUBE_THUMBNAIL_BYTES = 2 * 1024 * 1024;
const ALLOWED_THUMBNAIL_KEY_RE = /^(?:renders|thumbnails|podcast-assets|custom-clips)\/[A-Za-z0-9._/-]{1,240}\.(?:jpe?g|png)$/i;

export type YouTubeTokenConfig = {
  client_id: string;
  client_secret: string;
  refresh_token: string;
  token_uri: string;
  scopes: string[];
};

export type YouTubeConnectionStatus = {
  configured: boolean;
  source?: "token_json" | "split_env" | null;
  config_issue?: string | null;
  has_upload_scope: boolean | null;
  has_manage_scope: boolean | null;
  has_analytics_scope: boolean | null;
  reconnect_required: boolean;
  reconnect_url: string | null;
  note: string;
};

export type ChannelVideoItem = {
  video_id: string;
  title: string;
  published_at: string;
  privacy_status: string;
  publish_at: string | null;
  views: number;
  likes: number;
  comments: number;
};

export type VideoRetentionPoint = {
  elapsed_ratio: number;
  elapsed_seconds: number | null;
  audience_watch_ratio_pct: number;
  relative_retention_performance: number | null;
};

export type VideoPerformanceReport = {
  ok: boolean;
  video_id: string;
  title: string;
  published_at: string | null;
  privacy_status: string | null;
  duration_seconds: number | null;
  data_api_stats: {
    views: number;
    likes: number;
    comments: number;
  } | null;
  analytics_status: "ok" | "scope_missing" | "processing_lag" | "not_configured" | "error";
  analytics_window_days: number;
  analytics: {
    views: number;
    estimated_minutes_watched: number;
    average_view_duration_seconds: number;
    average_view_percentage: number;
    likes: number;
    comments: number;
    subscribers_gained: number;
    hook_30s_retention_pct: number | null;
    midpoint_retention_pct: number | null;
    retention_samples: VideoRetentionPoint[];
  } | null;
  reconnect_required: boolean;
  reconnect_url: string | null;
  diagnostic: string;
};

export function isValidYouTubeVideoId(value: unknown): value is string {
  return typeof value === "string" && YOUTUBE_VIDEO_ID_RE.test(value.trim());
}

export function parseIso8601DurationSeconds(raw: unknown): number | null {
  if (typeof raw !== "string") return null;
  const match = /^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$/i.exec(raw.trim());
  if (!match) return null;
  const hours = Number(match[1] || 0);
  const mins = Number(match[2] || 0);
  const secs = Number(match[3] || 0);
  const total = hours * 3600 + mins * 60 + secs;
  return total > 0 ? total : null;
}

const DEFAULT_YOUTUBE_TOKEN_URI = "https://oauth2.googleapis.com/token";
const DEFAULT_UNCONFIGURED_YOUTUBE_NOTE =
  "Set YOUTUBE_TOKEN_JSON (or GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and YOUTUBE_REFRESH_TOKEN) in Cloudflare Worker secrets to enable live YouTube Analytics and 1-tap metadata updates.";

function readFirstEnv(...names: string[]): string {
  for (const name of names) {
    const value = runtimeEnv(name).trim();
    if (value) return value;
  }
  return "";
}

function asPlainObject(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseScopesField(parsed: Record<string, unknown>): string[] {
  if (Array.isArray(parsed.scopes)) {
    return parsed.scopes.filter((item): item is string => typeof item === "string" && !!item.trim()).map((s) => s.trim());
  }
  if (typeof parsed.scope === "string") {
    return parsed.scope.split(/\s+/).filter(Boolean);
  }
  return [];
}

function parseTokenJsonValue(raw: string): unknown {
  const cleaned = raw.replace(/^\uFEFF/, "").trim();
  try {
    let decoded: unknown = JSON.parse(cleaned);
    // Tolerate JSON pasted as an escaped JSON string literal once.
    if (typeof decoded === "string") {
      decoded = JSON.parse(decoded);
    }
    return decoded;
  } catch (firstError) {
    if (
      cleaned.length >= 2 &&
      ((cleaned.startsWith("'") && cleaned.endsWith("'")) || (cleaned.startsWith('"') && cleaned.endsWith('"')))
    ) {
      const inner = cleaned.slice(1, -1).trim();
      if (inner.startsWith("{") && inner.endsWith("}")) {
        return JSON.parse(inner);
      }
    }
    throw firstError;
  }
}

export function diagnoseYouTubeTokenConfig(): {
  config: YouTubeTokenConfig | null;
  source: "token_json" | "split_env" | null;
  issue: string | null;
} {
  const splitClientId = readFirstEnv("YOUTUBE_CLIENT_ID", "GOOGLE_CLIENT_ID");
  const splitClientSecret = readFirstEnv("YOUTUBE_CLIENT_SECRET", "GOOGLE_CLIENT_SECRET");
  const splitRefreshToken = readFirstEnv("YOUTUBE_REFRESH_TOKEN");
  const rawJson = runtimeEnv("YOUTUBE_TOKEN_JSON").trim();

  let jsonIssue: string | null = null;
  if (rawJson) {
    try {
      const decoded = parseTokenJsonValue(rawJson);
      const parsed = asPlainObject(decoded);
      if (!parsed) {
        jsonIssue = "YOUTUBE_TOKEN_JSON must be a JSON object with client_id, client_secret, and refresh_token.";
      } else {
        const nested = asPlainObject(parsed.installed) ?? asPlainObject(parsed.web);
        const clientId =
          (typeof parsed.client_id === "string" ? parsed.client_id.trim() : "") ||
          (typeof nested?.client_id === "string" ? nested.client_id.trim() : "") ||
          splitClientId;
        const clientSecret =
          (typeof parsed.client_secret === "string" ? parsed.client_secret.trim() : "") ||
          (typeof nested?.client_secret === "string" ? nested.client_secret.trim() : "") ||
          splitClientSecret;
        const refreshToken =
          (typeof parsed.refresh_token === "string" ? parsed.refresh_token.trim() : "") ||
          splitRefreshToken;
        const rawTokenUri =
          (typeof parsed.token_uri === "string" ? parsed.token_uri.trim() : "") ||
          (typeof nested?.token_uri === "string" ? nested.token_uri.trim() : "");
        const tokenUri = /^https:\/\//i.test(rawTokenUri) ? rawTokenUri : DEFAULT_YOUTUBE_TOKEN_URI;
        const scopes = parseScopesField(parsed);

        if (clientId && clientSecret && refreshToken) {
          return {
            config: { client_id: clientId, client_secret: clientSecret, refresh_token: refreshToken, token_uri: tokenUri, scopes },
            source: "token_json",
            issue: null,
          };
        }
        const missing = [
          !clientId ? "client_id" : "",
          !clientSecret ? "client_secret" : "",
          !refreshToken ? "refresh_token" : "",
        ].filter(Boolean);
        jsonIssue = `YOUTUBE_TOKEN_JSON is set but missing required field(s): ${missing.join(", ")}.`;
      }
    } catch {
      jsonIssue = "YOUTUBE_TOKEN_JSON is set in Worker secrets but could not be parsed as valid JSON (check quotes or newlines).";
    }
  }

  if (splitClientId && splitClientSecret && splitRefreshToken) {
    return {
      config: {
        client_id: splitClientId,
        client_secret: splitClientSecret,
        refresh_token: splitRefreshToken,
        token_uri: DEFAULT_YOUTUBE_TOKEN_URI,
        scopes: [],
      },
      source: "split_env",
      issue: jsonIssue,
    };
  }

  if (jsonIssue) {
    return { config: null, source: null, issue: jsonIssue };
  }

  if (splitClientId || splitClientSecret || splitRefreshToken) {
    const missingSplit = [
      !splitClientId ? "GOOGLE_CLIENT_ID (or YOUTUBE_CLIENT_ID)" : "",
      !splitClientSecret ? "GOOGLE_CLIENT_SECRET (or YOUTUBE_CLIENT_SECRET)" : "",
      !splitRefreshToken ? "YOUTUBE_REFRESH_TOKEN" : "",
    ].filter(Boolean);
    return {
      config: null,
      source: null,
      issue: `Partial YouTube OAuth secrets detected — missing: ${missingSplit.join(", ")}.`,
    };
  }

  return { config: null, source: null, issue: null };
}

export function parseYouTubeTokenConfig(): YouTubeTokenConfig | null {
  return diagnoseYouTubeTokenConfig().config;
}

export function buildYouTubeOAuthConsentUrl(options?: {
  clientId?: string;
  redirectUri?: string;
  state?: string;
  scopes?: readonly string[];
}): string | null {
  const config = parseYouTubeTokenConfig();
  const clientId = (options?.clientId || config?.client_id || readFirstEnv("YOUTUBE_CLIENT_ID", "GOOGLE_CLIENT_ID")).trim();
  if (!clientId) return null;
  const redirectUri = (
    options?.redirectUri ||
    runtimeEnv("YOUTUBE_OAUTH_REDIRECT_URI") ||
    "http://localhost:8080/"
  ).trim();
  const scopes = options?.scopes?.length ? [...options.scopes] : [...YOUTUBE_OAUTH_SCOPES];
  const params = new URLSearchParams({
    client_id: clientId,
    redirect_uri: redirectUri,
    response_type: "code",
    access_type: "offline",
    prompt: "consent",
    include_granted_scopes: "true",
    scope: scopes.join(" "),
  });
  if (options?.state) params.set("state", options.state);
  return `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`;
}

export async function refreshYouTubeAccessToken(
  config: YouTubeTokenConfig,
  fetchImpl: typeof fetch = fetch,
): Promise<{ accessToken: string; grantedScopes: string[] }> {
  const body = new URLSearchParams({
    client_id: config.client_id,
    client_secret: config.client_secret,
    refresh_token: config.refresh_token,
    grant_type: "refresh_token",
  });
  const response = await fetchImpl(config.token_uri, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
    cache: "no-store",
    signal: AbortSignal.timeout(15_000),
  });
  if (!response.ok) {
    const detail = await readUpstreamErrorDetail(response, 180);
    throw new Error(`YouTube OAuth refresh failed (HTTP ${response.status})${detail ? `: ${detail}` : ""}`);
  }
  const payload = (await response.json()) as { access_token?: string; scope?: string };
  if (!payload.access_token || typeof payload.access_token !== "string") {
    throw new Error("YouTube OAuth refresh returned no access token.");
  }
  const grantedScopes = typeof payload.scope === "string" && payload.scope.trim()
    ? payload.scope.trim().split(/\s+/)
    : config.scopes;
  return { accessToken: payload.access_token, grantedScopes };
}

function hasScope(scopes: string[], target: string): boolean | null {
  if (!scopes.length) return null;
  return scopes.includes(target);
}

function isScopeError(status: number, detail: string): boolean {
  if (status === 401 || status === 403) {
    if (/insufficient|scope|permission|forbidden|unauthorized|not authorized/i.test(detail)) return true;
    return status === 403;
  }
  return false;
}

export async function getYouTubeConnectionStatus(
  fetchImpl: typeof fetch = fetch,
  options?: { verifyToken?: boolean },
): Promise<YouTubeConnectionStatus> {
  const { config, source, issue } = diagnoseYouTubeTokenConfig();
  const reconnectUrl = buildYouTubeOAuthConsentUrl();
  if (!config) {
    return {
      configured: false,
      source: null,
      config_issue: issue,
      has_upload_scope: null,
      has_manage_scope: null,
      has_analytics_scope: null,
      reconnect_required: false,
      reconnect_url: reconnectUrl,
      note: issue || DEFAULT_UNCONFIGURED_YOUTUBE_NOTE,
    };
  }
  let scopes = config.scopes;
  if (options?.verifyToken !== false) {
    try {
      const refreshed = await refreshYouTubeAccessToken(config, fetchImpl);
      scopes = refreshed.grantedScopes;
    } catch (error) {
      return {
        configured: true,
        source,
        config_issue: issue,
        has_upload_scope: hasScope(scopes, YOUTUBE_UPLOAD_SCOPE),
        has_manage_scope: hasScope(scopes, YOUTUBE_MANAGE_SCOPE),
        has_analytics_scope: hasScope(scopes, YOUTUBE_ANALYTICS_SCOPE),
        reconnect_required: true,
        reconnect_url: reconnectUrl,
        note: sanitizeUpstreamError(error instanceof Error ? error.message : "YouTube token refresh failed.", 200),
      };
    }
  }
  const hasUpload = hasScope(scopes, YOUTUBE_UPLOAD_SCOPE);
  const hasManage = hasScope(scopes, YOUTUBE_MANAGE_SCOPE);
  const hasAnalytics = hasScope(scopes, YOUTUBE_ANALYTICS_SCOPE);
  const reconnectRequired = hasAnalytics === false || hasManage === false;
  return {
    configured: true,
    source,
    config_issue: issue,
    has_upload_scope: hasUpload,
    has_manage_scope: hasManage,
    has_analytics_scope: hasAnalytics,
    reconnect_required: reconnectRequired,
    reconnect_url: reconnectUrl,
    note: reconnectRequired
      ? "YouTube is connected, but the token needs youtube + yt-analytics.readonly scopes for Analytics & 1-tap metadata updates."
      : hasAnalytics === true
        ? "YouTube Data & Analytics scopes are active."
        : source === "split_env" && issue
          ? "YouTube OAuth is active via split secrets. Tap Check to verify live Analytics & metadata scopes."
          : "YouTube OAuth secrets are configured. Tap Check to verify live Analytics & metadata scopes.",
  };
}

export async function listChannelVideos(options: {
  limit?: number;
  fetchImpl?: typeof fetch;
  db?: SupabaseClient;
}): Promise<{
  ok: boolean;
  source: "youtube_api" | "studio_history_fallback" | "unavailable";
  channel_id: string | null;
  videos: ChannelVideoItem[];
  reconnect_required: boolean;
  reconnect_url: string | null;
  diagnostic: string;
}> {
  const limit = Math.max(1, Math.min(50, Math.round(Number(options.limit) || 20)));
  const fetchImpl = options.fetchImpl || fetch;
  const { config, issue } = diagnoseYouTubeTokenConfig();
  const reconnectUrl = buildYouTubeOAuthConsentUrl();

  const fallbackFromStudio = async (diagnostic: string, reconnectRequired: boolean) => {
    if (!options.db) {
      return {
        ok: false,
        source: "unavailable" as const,
        channel_id: null,
        videos: [] as ChannelVideoItem[],
        reconnect_required: reconnectRequired,
        reconnect_url: reconnectUrl,
        diagnostic,
      };
    }
    const { data, error } = await options.db
      .from("studio_upload_history")
      .select("youtube_id,title,created_at")
      .order("created_at", { ascending: false })
      .limit(limit);
    const items: ChannelVideoItem[] = (!error && Array.isArray(data) ? data : [])
      .filter((row) => typeof row.youtube_id === "string" && YOUTUBE_VIDEO_ID_RE.test(row.youtube_id))
      .map((row) => ({
        video_id: String(row.youtube_id),
        title: String(row.title || "Untitled upload"),
        published_at: String(row.created_at || ""),
        privacy_status: "unknown",
        publish_at: null,
        views: 0,
        likes: 0,
        comments: 0,
      }));
    return {
      ok: true,
      source: "studio_history_fallback" as const,
      channel_id: null,
      videos: items,
      reconnect_required: reconnectRequired,
      reconnect_url: reconnectUrl,
      diagnostic,
    };
  };

  if (!config) {
    return fallbackFromStudio(
      issue
        ? `${issue} Returning recent Studio upload history instead.`
        : "YOUTUBE_TOKEN_JSON is not configured on the Cloudflare Worker; returning recent Studio upload history instead.",
      false,
    );
  }

  try {
    const { accessToken } = await refreshYouTubeAccessToken(config, fetchImpl);
    const headers = { Authorization: `Bearer ${accessToken}` };

    const channelRes = await fetchImpl(
      "https://www.googleapis.com/youtube/v3/channels?part=contentDetails&mine=true",
      { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
    );
    if (!channelRes.ok) {
      const detail = await readUpstreamErrorDetail(channelRes, 180);
      const scopeIssue = isScopeError(channelRes.status, detail);
      return fallbackFromStudio(
        scopeIssue
          ? `YouTube token lacks channel read permission (${detail || `HTTP ${channelRes.status}`}). Reconnect YouTube with youtube + yt-analytics.readonly scopes.`
          : `YouTube channel list failed (HTTP ${channelRes.status}): ${detail}`,
        scopeIssue,
      );
    }
    const channelData = (await channelRes.json()) as {
      items?: { id?: string; contentDetails?: { relatedPlaylists?: { uploads?: string } } }[];
    };
    const channel = channelData.items?.[0];
    const uploadsPlaylistId = channel?.contentDetails?.relatedPlaylists?.uploads;
    if (!uploadsPlaylistId) {
      return {
        ok: true,
        source: "youtube_api",
        channel_id: channel?.id || null,
        videos: [],
        reconnect_required: false,
        reconnect_url: reconnectUrl,
        diagnostic: "Connected channel has no uploads yet.",
      };
    }

    const playlistRes = await fetchImpl(
      `https://www.googleapis.com/youtube/v3/playlistItems?part=contentDetails,snippet,status&playlistId=${encodeURIComponent(uploadsPlaylistId)}&maxResults=${limit}`,
      { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
    );
    if (!playlistRes.ok) {
      const detail = await readUpstreamErrorDetail(playlistRes, 180);
      return fallbackFromStudio(`YouTube playlistItems failed (HTTP ${playlistRes.status}): ${detail}`, isScopeError(playlistRes.status, detail));
    }
    const playlistData = (await playlistRes.json()) as {
      items?: { contentDetails?: { videoId?: string }; snippet?: { title?: string; publishedAt?: string }; status?: { privacyStatus?: string } }[];
    };
    const ids = (playlistData.items || [])
      .map((item) => item.contentDetails?.videoId)
      .filter((id): id is string => typeof id === "string" && YOUTUBE_VIDEO_ID_RE.test(id));
    if (!ids.length) {
      return {
        ok: true,
        source: "youtube_api",
        channel_id: channel?.id || null,
        videos: [],
        reconnect_required: false,
        reconnect_url: reconnectUrl,
        diagnostic: "No videos found in channel uploads playlist.",
      };
    }

    const videosRes = await fetchImpl(
      `https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics,status&id=${encodeURIComponent(ids.join(","))}`,
      { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
    );
    if (!videosRes.ok) {
      const detail = await readUpstreamErrorDetail(videosRes, 180);
      return fallbackFromStudio(`YouTube videos.list failed (HTTP ${videosRes.status}): ${detail}`, isScopeError(videosRes.status, detail));
    }
    const videosData = (await videosRes.json()) as {
      items?: {
        id?: string;
        snippet?: { title?: string; publishedAt?: string };
        status?: { privacyStatus?: string; publishAt?: string };
        statistics?: { viewCount?: string; likeCount?: string; commentCount?: string };
      }[];
    };
    const videos: ChannelVideoItem[] = (videosData.items || [])
      .filter((item) => typeof item.id === "string")
      .map((item) => ({
        video_id: String(item.id),
        title: String(item.snippet?.title || "Untitled video"),
        published_at: String(item.snippet?.publishedAt || ""),
        privacy_status: String(item.status?.privacyStatus || "unknown"),
        publish_at: typeof item.status?.publishAt === "string" ? item.status.publishAt : null,
        views: Number(item.statistics?.viewCount || 0) || 0,
        likes: Number(item.statistics?.likeCount || 0) || 0,
        comments: Number(item.statistics?.commentCount || 0) || 0,
      }));
    return {
      ok: true,
      source: "youtube_api",
      channel_id: channel?.id || null,
      videos,
      reconnect_required: false,
      reconnect_url: reconnectUrl,
      diagnostic: `Loaded ${videos.length} channel video(s) from YouTube Data API.`,
    };
  } catch (error) {
    return fallbackFromStudio(
      sanitizeUpstreamError(error instanceof Error ? error.message : "YouTube API request failed.", 220),
      true,
    );
  }
}

export function extractHookRetention(
  rows: unknown[][],
  durationSeconds: number | null,
): {
  hook_30s_retention_pct: number | null;
  midpoint_retention_pct: number | null;
  samples: VideoRetentionPoint[];
} {
  const parsed: VideoRetentionPoint[] = [];
  for (const row of rows) {
    if (!Array.isArray(row) || row.length < 2) continue;
    const ratio = Number(row[0]);
    const watchRatio = Number(row[1]);
    const relPerf = row.length >= 3 && row[2] != null ? Number(row[2]) : null;
    if (!Number.isFinite(ratio) || !Number.isFinite(watchRatio)) continue;
    parsed.push({
      elapsed_ratio: Number(ratio.toFixed(4)),
      elapsed_seconds: durationSeconds ? Math.round(ratio * durationSeconds) : null,
      audience_watch_ratio_pct: Number((watchRatio * 100).toFixed(1)),
      relative_retention_performance: relPerf !== null && Number.isFinite(relPerf) ? Number(relPerf.toFixed(3)) : null,
    });
  }
  parsed.sort((a, b) => a.elapsed_ratio - b.elapsed_ratio);
  if (!parsed.length) {
    return { hook_30s_retention_pct: null, midpoint_retention_pct: null, samples: [] };
  }

  const target30sRatio = durationSeconds && durationSeconds > 30 ? Math.min(1, 30 / durationSeconds) : 0.2;
  const nearest = (target: number) =>
    parsed.reduce((best, item) =>
      Math.abs(item.elapsed_ratio - target) < Math.abs(best.elapsed_ratio - target) ? item : best,
    parsed[0]);

  const hookPoint = nearest(target30sRatio);
  const midPoint = nearest(0.5);

  const step = Math.max(1, Math.floor(parsed.length / 10));
  const samples = parsed.filter((_, index) => index === 0 || index === parsed.length - 1 || index % step === 0).slice(0, 12);
  return {
    hook_30s_retention_pct: hookPoint.audience_watch_ratio_pct,
    midpoint_retention_pct: midPoint.audience_watch_ratio_pct,
    samples,
  };
}

function isoDateDaysAgo(days: number): string {
  const date = new Date(Date.now() - days * 86_400_000);
  return date.toISOString().slice(0, 10);
}

export async function getVideoPerformance(options: {
  videoId: string;
  days?: number;
  fetchImpl?: typeof fetch;
}): Promise<VideoPerformanceReport> {
  const videoId = String(options.videoId || "").trim();
  const days = Math.max(1, Math.min(365, Math.round(Number(options.days) || 28)));
  const fetchImpl = options.fetchImpl || fetch;
  const reconnectUrl = buildYouTubeOAuthConsentUrl();

  if (!isValidYouTubeVideoId(videoId)) {
    throw new Error("Provide a valid 11-character YouTube video_id.");
  }

  const { config, issue } = diagnoseYouTubeTokenConfig();
  if (!config) {
    return {
      ok: false,
      video_id: videoId,
      title: "",
      published_at: null,
      privacy_status: null,
      duration_seconds: null,
      data_api_stats: null,
      analytics_status: "not_configured",
      analytics_window_days: days,
      analytics: null,
      reconnect_required: false,
      reconnect_url: reconnectUrl,
      diagnostic: issue || "YOUTUBE_TOKEN_JSON is not configured on the Cloudflare Worker. Add it to enable live YouTube performance and retention queries.",
    };
  }

  let accessToken = "";
  let grantedScopes: string[] = [];
  try {
    const refreshed = await refreshYouTubeAccessToken(config, fetchImpl);
    accessToken = refreshed.accessToken;
    grantedScopes = refreshed.grantedScopes;
  } catch (error) {
    return {
      ok: false,
      video_id: videoId,
      title: "",
      published_at: null,
      privacy_status: null,
      duration_seconds: null,
      data_api_stats: null,
      analytics_status: "error",
      analytics_window_days: days,
      analytics: null,
      reconnect_required: true,
      reconnect_url: reconnectUrl,
      diagnostic: sanitizeUpstreamError(error instanceof Error ? error.message : "YouTube OAuth refresh failed.", 220),
    };
  }

  const headers = { Authorization: `Bearer ${accessToken}` };
  let title = "";
  let publishedAt: string | null = null;
  let privacyStatus: string | null = null;
  let durationSeconds: number | null = null;
  let dataStats: { views: number; likes: number; comments: number } | null = null;

  const videoRes = await fetchImpl(
    `https://www.googleapis.com/youtube/v3/videos?part=snippet,statistics,contentDetails,status&id=${encodeURIComponent(videoId)}`,
    { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
  );
  if (videoRes.ok) {
    const videoJson = (await videoRes.json()) as {
      items?: {
        snippet?: { title?: string; publishedAt?: string };
        status?: { privacyStatus?: string };
        contentDetails?: { duration?: string };
        statistics?: { viewCount?: string; likeCount?: string; commentCount?: string };
      }[];
    };
    const item = videoJson.items?.[0];
    if (item) {
      title = String(item.snippet?.title || "");
      publishedAt = item.snippet?.publishedAt || null;
      privacyStatus = item.status?.privacyStatus || null;
      durationSeconds = parseIso8601DurationSeconds(item.contentDetails?.duration);
      dataStats = {
        views: Number(item.statistics?.viewCount || 0) || 0,
        likes: Number(item.statistics?.likeCount || 0) || 0,
        comments: Number(item.statistics?.commentCount || 0) || 0,
      };
    }
  }

  // If the OAuth token explicitly reports scopes and lacks yt-analytics.readonly, return clear guidance immediately.
  if (grantedScopes.length > 0 && !grantedScopes.includes(YOUTUBE_ANALYTICS_SCOPE)) {
    return {
      ok: true,
      video_id: videoId,
      title,
      published_at: publishedAt,
      privacy_status: privacyStatus,
      duration_seconds: durationSeconds,
      data_api_stats: dataStats,
      analytics_status: "scope_missing",
      analytics_window_days: days,
      analytics: null,
      reconnect_required: true,
      reconnect_url: reconnectUrl,
      diagnostic:
        "YouTube OAuth token is missing the yt-analytics.readonly scope. Reconnect YouTube once with https://www.googleapis.com/auth/yt-analytics.readonly to unlock watch-time and first-30s hook retention metrics.",
    };
  }

  const startDate = isoDateDaysAgo(days);
  const endDate = new Date().toISOString().slice(0, 10);
  const summaryParams = new URLSearchParams({
    ids: "channel==MINE",
    startDate,
    endDate,
    metrics: "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,subscribersGained",
    filters: `video==${videoId}`,
  });

  const analyticsRes = await fetchImpl(
    `https://youtubeanalytics.googleapis.com/v2/reports?${summaryParams.toString()}`,
    { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
  );

  if (!analyticsRes.ok) {
    const detail = await readUpstreamErrorDetail(analyticsRes, 200);
    const missingScope = isScopeError(analyticsRes.status, detail);
    return {
      ok: true,
      video_id: videoId,
      title,
      published_at: publishedAt,
      privacy_status: privacyStatus,
      duration_seconds: durationSeconds,
      data_api_stats: dataStats,
      analytics_status: missingScope ? "scope_missing" : "error",
      analytics_window_days: days,
      analytics: null,
      reconnect_required: missingScope,
      reconnect_url: reconnectUrl,
      diagnostic: missingScope
        ? "YouTube Analytics API rejected the token due to missing yt-analytics.readonly scope. Reconnect YouTube once to grant Analytics read access."
        : `YouTube Analytics query returned HTTP ${analyticsRes.status}${detail ? `: ${detail}` : ""}`,
    };
  }

  const summaryJson = (await analyticsRes.json()) as { rows?: unknown[][] };
  const row = summaryJson.rows?.[0];
  if (!row || !Array.isArray(row)) {
    return {
      ok: true,
      video_id: videoId,
      title,
      published_at: publishedAt,
      privacy_status: privacyStatus,
      duration_seconds: durationSeconds,
      data_api_stats: dataStats,
      analytics_status: "processing_lag",
      analytics_window_days: days,
      analytics: null,
      reconnect_required: false,
      reconnect_url: reconnectUrl,
      diagnostic:
        "YouTube Analytics has no processed rows for this video yet (normal 24–48h reporting lag for new uploads). Check again after 48 hours.",
    };
  }

  let retention: {
    hook_30s_retention_pct: number | null;
    midpoint_retention_pct: number | null;
    samples: VideoRetentionPoint[];
  } = { hook_30s_retention_pct: null, midpoint_retention_pct: null, samples: [] };

  const retentionParams = new URLSearchParams({
    ids: "channel==MINE",
    startDate,
    endDate,
    dimensions: "elapsedVideoTimeRatio",
    metrics: "audienceWatchRatio,relativeRetentionPerformance",
    filters: `video==${videoId}`,
    sort: "elapsedVideoTimeRatio",
  });
  const retentionRes = await fetchImpl(
    `https://youtubeanalytics.googleapis.com/v2/reports?${retentionParams.toString()}`,
    { headers, cache: "no-store", signal: AbortSignal.timeout(15_000) },
  ).catch(() => null);
  if (retentionRes?.ok) {
    const retentionJson = (await retentionRes.json().catch(() => null)) as { rows?: unknown[][] } | null;
    if (Array.isArray(retentionJson?.rows) && retentionJson.rows.length) {
      retention = extractHookRetention(retentionJson.rows, durationSeconds);
    }
  }

  return {
    ok: true,
    video_id: videoId,
    title,
    published_at: publishedAt,
    privacy_status: privacyStatus,
    duration_seconds: durationSeconds,
    data_api_stats: dataStats,
    analytics_status: "ok",
    analytics_window_days: days,
    analytics: {
      views: Number(row[0] || 0) || 0,
      estimated_minutes_watched: Number(row[1] || 0) || 0,
      average_view_duration_seconds: Number(row[2] || 0) || 0,
      average_view_percentage: Number(row[3] || 0) || 0,
      likes: Number(row[4] || 0) || 0,
      comments: Number(row[5] || 0) || 0,
      subscribers_gained: Number(row[6] || 0) || 0,
      hook_30s_retention_pct: retention.hook_30s_retention_pct,
      midpoint_retention_pct: retention.midpoint_retention_pct,
      retention_samples: retention.samples,
    },
    reconnect_required: false,
    reconnect_url: reconnectUrl,
    diagnostic: "YouTube Data API & Analytics metrics loaded.",
  };
}

export async function applyYouTubeProposalUpdate(options: {
  videoId: string;
  proposalType: "title_swap" | "description_update" | "thumbnail_swap";
  suggestedChanges: Record<string, unknown>;
  fetchImpl?: typeof fetch;
}): Promise<{ applied: boolean; message: string }> {
  const videoId = String(options.videoId || "").trim();
  if (!isValidYouTubeVideoId(videoId)) {
    throw new Error("A valid 11-character YouTube video_id is required to apply metadata changes.");
  }
  const { config, issue } = diagnoseYouTubeTokenConfig();
  if (!config) {
    throw new Error(issue || "YOUTUBE_TOKEN_JSON is not configured on the Cloudflare Worker. Configure it before applying live YouTube updates.");
  }
  const fetchImpl = options.fetchImpl || fetch;
  const { accessToken } = await refreshYouTubeAccessToken(config, fetchImpl);
  const authHeaders = { Authorization: `Bearer ${accessToken}` };

  if (options.proposalType === "thumbnail_swap") {
    const r2Key = typeof options.suggestedChanges.thumbnail_r2_key === "string"
      ? options.suggestedChanges.thumbnail_r2_key.trim()
      : "";
    if (!r2Key || !ALLOWED_THUMBNAIL_KEY_RE.test(r2Key) || r2Key.includes("//") || r2Key.split("/").includes("..")) {
      return {
        applied: false,
        message: "Approved as guidance (no valid R2 thumbnail_r2_key attached to auto-upload to YouTube).",
      };
    }
    const { client, bucket } = await r2Client();
    const obj = await client.send(new GetObjectCommand({ Bucket: bucket, Key: r2Key }));
    if (!obj.Body) throw new Error("Referenced R2 thumbnail object is empty.");
    const bytes = await obj.Body.transformToByteArray();
    if (!bytes.byteLength || bytes.byteLength > MAX_YOUTUBE_THUMBNAIL_BYTES) {
      throw new Error("YouTube custom thumbnails must be between 1 byte and 2 MiB.");
    }
    const contentType = /\.png$/i.test(r2Key) ? "image/png" : "image/jpeg";
    const uploadRes = await fetchImpl(
      `https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId=${encodeURIComponent(videoId)}&uploadType=media`,
      {
        method: "POST",
        headers: { ...authHeaders, "Content-Type": contentType },
        body: new Blob([bytes as unknown as BlobPart], { type: contentType }),
        cache: "no-store",
        signal: AbortSignal.timeout(25_000),
      },
    );
    if (!uploadRes.ok) {
      const detail = await readUpstreamErrorDetail(uploadRes, 200);
      throw new Error(`YouTube thumbnail update failed (HTTP ${uploadRes.status})${detail ? `: ${detail}` : ""}`);
    }
    return { applied: true, message: `Updated YouTube thumbnail for ${videoId} from ${r2Key}.` };
  }

  // title_swap or description_update -> preserve existing snippet fields cleanly.
  const newTitle = typeof options.suggestedChanges.new_title === "string"
    ? options.suggestedChanges.new_title.replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 100)
    : "";
  const newDescription = typeof options.suggestedChanges.new_description === "string"
    ? options.suggestedChanges.new_description.replace(/[<>]/g, "").trim().slice(0, 5000)
    : "";
  const newTags = Array.isArray(options.suggestedChanges.tags)
    ? options.suggestedChanges.tags
        .filter((item): item is string => typeof item === "string" && !!item.trim())
        .map((tag) => tag.replace(/[<>]/g, "").trim())
        .slice(0, 30)
    : undefined;

  if (options.proposalType === "title_swap" && !newTitle) {
    throw new Error("Proposal is missing suggested_changes.new_title.");
  }
  if (options.proposalType === "description_update" && !newDescription && !newTags) {
    throw new Error("Proposal is missing suggested_changes.new_description or suggested_changes.tags.");
  }

  const getRes = await fetchImpl(
    `https://www.googleapis.com/youtube/v3/videos?part=snippet&id=${encodeURIComponent(videoId)}`,
    { headers: authHeaders, cache: "no-store", signal: AbortSignal.timeout(15_000) },
  );
  if (!getRes.ok) {
    const detail = await readUpstreamErrorDetail(getRes, 200);
    throw new Error(`Could not fetch current YouTube video snippet (HTTP ${getRes.status})${detail ? `: ${detail}` : ""}`);
  }
  const getJson = (await getRes.json()) as {
    items?: { snippet?: { title?: string; description?: string; tags?: string[]; categoryId?: string; defaultLanguage?: string } }[];
  };
  const currentSnippet = getJson.items?.[0]?.snippet;
  if (!currentSnippet) {
    throw new Error(`YouTube video ${videoId} was not found on the connected channel.`);
  }

  const updatedSnippet = {
    ...currentSnippet,
    categoryId: currentSnippet.categoryId || "27",
    title: newTitle || currentSnippet.title || "LenxiQ Studio Video",
    description: newDescription || currentSnippet.description || "",
    ...(newTags ? { tags: newTags } : {}),
  };

  const putRes = await fetchImpl(
    "https://www.googleapis.com/youtube/v3/videos?part=snippet",
    {
      method: "PUT",
      headers: { ...authHeaders, "Content-Type": "application/json" },
      body: JSON.stringify({ id: videoId, snippet: updatedSnippet }),
      cache: "no-store",
      signal: AbortSignal.timeout(20_000),
    },
  );
  if (!putRes.ok) {
    const detail = await readUpstreamErrorDetail(putRes, 200);
    throw new Error(`YouTube metadata update failed (HTTP ${putRes.status})${detail ? `: ${detail}` : ""}`);
  }
  return {
    applied: true,
    message: options.proposalType === "title_swap"
      ? `Updated live YouTube title for ${videoId}.`
      : `Updated live YouTube description for ${videoId}.`,
  };
}
