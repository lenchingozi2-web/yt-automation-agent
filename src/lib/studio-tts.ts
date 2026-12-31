import { authenticateMcpRequest } from "./studio-mcp.ts";

const AURA_SPEAKERS = new Set([
  "orion",
  "helios",
  "arcas",
  "angus",
  "zeus",
  "perseus",
  "orpheus",
  "asteria",
  "athena",
  "luna",
  "hera",
  "stella",
]);

const OPENAI_VOICE_MAP: Record<string, string> = {
  alloy: "orion",
  echo: "helios",
  fable: "perseus",
  onyx: "zeus",
  ash: "arcas",
  ballad: "orpheus",
  nova: "asteria",
  shimmer: "luna",
  coral: "hera",
  sage: "athena",
  verse: "angus",
};

export const MAX_TTS_CHARS = 1200;

export type WorkersAiBinding = {
  run: (
    model: string,
    input: Record<string, unknown>,
    options?: Record<string, unknown>,
  ) => Promise<Response | ReadableStream<Uint8Array> | ArrayBuffer | Uint8Array>;
};

export function resolveAuraSpeaker(voice: unknown): string {
  const raw = typeof voice === "string" ? voice.trim().toLowerCase() : "";
  if (!raw) return "orion";
  if (AURA_SPEAKERS.has(raw)) return raw;
  return OPENAI_VOICE_MAP[raw] || "orion";
}

export function sanitizeTtsInput(raw: unknown, maxChars = MAX_TTS_CHARS): string {
  const text = typeof raw === "string" ? raw : "";
  return text
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/gi, " ")
    .replace(/[*_~#>|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, Math.max(1, maxChars));
}

function getWorkersAiBinding(): WorkersAiBinding | null {
  const runtime = (globalThis as typeof globalThis & {
    __LENSIQ_CLOUDFLARE_ENV__?: { AI?: WorkersAiBinding };
  }).__LENSIQ_CLOUDFLARE_ENV__;
  return runtime?.AI && typeof runtime.AI.run === "function" ? runtime.AI : null;
}

export async function handleTtsSpeechPost(
  request: Request,
  aiOverride?: WorkersAiBinding | null,
): Promise<Response> {
  const auth = authenticateMcpRequest(request);
  if (!auth.ok) {
    return Response.json({ error: auth.error }, { status: auth.status, headers: { "Cache-Control": "no-store" } });
  }

  let body: Record<string, unknown>;
  try {
    const parsed = await request.json();
    body = parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return Response.json({ error: "Invalid JSON request body." }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  const text = sanitizeTtsInput(body.input, MAX_TTS_CHARS);
  if (!text) {
    return Response.json({ error: "Provide a non-empty 'input' string." }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  const speaker = resolveAuraSpeaker(body.voice);
  const ai = aiOverride !== undefined ? aiOverride : getWorkersAiBinding();
  if (!ai) {
    return Response.json(
      { error: "Workers AI binding ('AI') is not configured on this Cloudflare Worker." },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }

  try {
    const output = await ai.run(
      "@cf/deepgram/aura-1",
      { text, speaker, encoding: "mp3" },
      { returnRawResponse: true },
    );

    const headers = {
      "Content-Type": "audio/mpeg",
      "Cache-Control": "no-store",
      "X-LenxiQ-TTS-Speaker": speaker,
      "X-LenxiQ-TTS-Chars": String(text.length),
    };

    if (output instanceof Response) {
      if (!output.ok) {
        return Response.json(
          { error: `Workers AI TTS failed (HTTP ${output.status}).` },
          { status: 502, headers: { "Cache-Control": "no-store" } },
        );
      }
      return new Response(output.body, { status: 200, headers });
    }
    return new Response(output as BodyInit, { status: 200, headers });
  } catch (err) {
    const detail = err instanceof Error ? err.message : "TTS synthesis failed.";
    return Response.json(
      { error: detail.slice(0, 200) },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
