import { authenticateMcpRequest } from "./studio-mcp.ts";
import { runtimeEnv, sanitizeUpstreamError } from "./studio-env.ts";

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

const GEMINI_VOICE_MAP: Record<string, string> = {
  zeus: "Charon",
  orion: "Orus",
  helios: "Puck",
  perseus: "Fenrir",
  arcas: "Fenrir",
  angus: "Fenrir",
  orpheus: "Fenrir",
  asteria: "Kore",
  luna: "Kore",
  stella: "Kore",
  athena: "Aoede",
  hera: "Aoede",
};

export const GEMINI_TTS_FALLBACK_MODELS = [
  "gemini-3.8-flash-lite-tts",
  "gemini-2.5-flash-preview-tts",
] as const;

export const MAX_TTS_CHARS = 1200;

export const TTS_CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept",
  "Access-Control-Expose-Headers": "X-LenxiQ-TTS-Speaker, X-LenxiQ-TTS-Chars, X-LenxiQ-TTS-Provider",
  "Cache-Control": "no-store",
};

export const TTS_MODELS = ["tts-1", "tts-1-hd", "aura-1"] as const;

export function handleTtsOptions(): Response {
  return new Response(null, { status: 204, headers: TTS_CORS_HEADERS });
}

function ttsJson(payload: unknown, status: number): Response {
  return Response.json(payload, { status, headers: TTS_CORS_HEADERS });
}

export function handleTtsModelsGet(): Response {
  return ttsJson(
    {
      object: "list",
      data: TTS_MODELS.map((id) => ({
        id,
        object: "model",
        created: 0,
        owned_by: "lenxiq-cloudflare-ai",
      })),
    },
    200,
  );
}

export function handleTtsVoicesGet(): Response {
  return ttsJson(
    {
      object: "list",
      voices: Array.from(AURA_SPEAKERS),
      aliases: OPENAI_VOICE_MAP,
      default_voice: "orion",
    },
    200,
  );
}

export function handleTtsInfoGet(aiOverride?: WorkersAiBinding | null): Response {
  const ai = aiOverride !== undefined ? aiOverride : getWorkersAiBinding();
  const hasGeminiFallback = Boolean(runtimeEnv("GEMINI_API_KEY").trim());
  return ttsJson(
    {
      ok: Boolean(ai) || hasGeminiFallback,
      provider: "@cf/deepgram/aura-1",
      fallback_provider: GEMINI_TTS_FALLBACK_MODELS[0],
      ai_binding: Boolean(ai),
      gemini_fallback_configured: hasGeminiFallback,
      speech_endpoint: "/api/tts/v1/audio/speech",
      models: TTS_MODELS,
      default_voice: "orion",
    },
    ai || hasGeminiFallback ? 200 : 503,
  );
}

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

export function resolveGeminiVoice(auraSpeaker: string): string {
  return GEMINI_VOICE_MAP[auraSpeaker] || "Charon";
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

function decodeBase64ToBytes(b64: string): Uint8Array {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function wrapPcm16AsWav(pcm: Uint8Array, sampleRate = 24000, channels = 1): Uint8Array {
  const bitsPerSample = 16;
  const blockAlign = (channels * bitsPerSample) / 8;
  const byteRate = sampleRate * blockAlign;
  const wav = new Uint8Array(44 + pcm.byteLength);
  const view = new DataView(wav.buffer);
  const writeAscii = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      wav[offset + i] = str.charCodeAt(i);
    }
  };
  writeAscii(0, "RIFF");
  view.setUint32(4, 36 + pcm.byteLength, true);
  writeAscii(8, "WAVE");
  writeAscii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  writeAscii(36, "data");
  view.setUint32(40, pcm.byteLength, true);
  wav.set(pcm, 44);
  return wav;
}

async function synthesizeGeminiFallback(
  text: string,
  speaker: string,
  fetchImpl: typeof fetch,
): Promise<{ audio: Uint8Array; contentType: string; model: string } | null> {
  const apiKey = runtimeEnv("GEMINI_API_KEY").trim();
  if (!apiKey) return null;

  const voiceName = resolveGeminiVoice(speaker);
  for (const model of GEMINI_TTS_FALLBACK_MODELS) {
    try {
      const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(apiKey)}`;
      const res = await fetchImpl(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contents: [{ parts: [{ text }] }],
          generationConfig: {
            responseModalities: ["AUDIO"],
            speechConfig: {
              voiceConfig: {
                prebuiltVoiceConfig: { voiceName },
              },
            },
          },
        }),
        signal: AbortSignal.timeout(12_000),
      });
      if (!res.ok) continue;

      const data = (await res.json()) as {
        candidates?: Array<{
          content?: {
            parts?: Array<{
              inlineData?: { mimeType?: string; data?: string };
            }>;
          };
        }>;
      };
      const inline = data?.candidates?.[0]?.content?.parts?.find((p) => p?.inlineData?.data)?.inlineData;
      if (!inline?.data) continue;

      const rawBytes = decodeBase64ToBytes(inline.data);
      const mime = (inline.mimeType || "").toLowerCase();
      if (mime.includes("audio/wav") || mime.includes("audio/mpeg") || mime.includes("audio/mp3")) {
        return {
          audio: rawBytes,
          contentType: mime.includes("mpeg") || mime.includes("mp3") ? "audio/mpeg" : "audio/wav",
          model,
        };
      }
      // Gemini preview TTS returns raw 16-bit signed linear PCM (audio/L16;rate=24000)
      const rateMatch = mime.match(/rate=(\d+)/);
      const chanMatch = mime.match(/channels=(\d+)/);
      const sampleRate = rateMatch ? Number(rateMatch[1]) || 24000 : 24000;
      const channels = chanMatch ? Number(chanMatch[1]) || 1 : 1;
      return {
        audio: wrapPcm16AsWav(rawBytes, sampleRate, channels),
        contentType: "audio/wav",
        model,
      };
    } catch {
      // Try next fallback model.
    }
  }
  return null;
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
  fetchImpl: typeof fetch = fetch,
): Promise<Response> {
  const auth = authenticateMcpRequest(request);
  if (!auth.ok) {
    return ttsJson({ error: auth.error }, auth.status);
  }

  let body: Record<string, unknown>;
  try {
    const parsed = await request.json();
    body = parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return ttsJson({ error: "Invalid JSON request body." }, 400);
  }

  const rawInput = typeof body.input === "string" && body.input.trim() ? body.input : body.text;
  const text = sanitizeTtsInput(rawInput, MAX_TTS_CHARS);
  if (!text) {
    return ttsJson({ error: "Provide a non-empty 'input' string." }, 400);
  }

  const speaker = resolveAuraSpeaker(body.voice);
  const ai = aiOverride !== undefined ? aiOverride : getWorkersAiBinding();
  let primaryError = "";

  if (ai) {
    try {
      const output = await ai.run(
        "@cf/deepgram/aura-1",
        { text, speaker, encoding: "mp3" },
        { returnRawResponse: true },
      );

      const headers = {
        ...TTS_CORS_HEADERS,
        "Content-Type": "audio/mpeg",
        "X-LenxiQ-TTS-Speaker": speaker,
        "X-LenxiQ-TTS-Chars": String(text.length),
        "X-LenxiQ-TTS-Provider": "cloudflare-aura-1",
      };

      if (output instanceof Response) {
        if (output.ok) {
          return new Response(output.body, { status: 200, headers });
        }
        primaryError = `Workers AI TTS failed (HTTP ${output.status}).`;
      } else {
        return new Response(output as BodyInit, { status: 200, headers });
      }
    } catch (err) {
      primaryError = sanitizeUpstreamError(
        err instanceof Error ? err.message : "TTS synthesis failed.",
        200,
      );
    }
  } else {
    primaryError = "Workers AI binding ('AI') is not configured on this Cloudflare Worker.";
  }

  // Zero-downtime fallback when Workers AI hits daily Neurons HTTP 429 or transient errors.
  const fallback = await synthesizeGeminiFallback(text, speaker, fetchImpl);
  if (fallback) {
    return new Response(fallback.audio.buffer as ArrayBuffer, {
      status: 200,
      headers: {
        ...TTS_CORS_HEADERS,
        "Content-Type": fallback.contentType,
        "X-LenxiQ-TTS-Speaker": speaker,
        "X-LenxiQ-TTS-Chars": String(text.length),
        "X-LenxiQ-TTS-Provider": fallback.model,
      },
    });
  }

  return ttsJson({ error: primaryError || "TTS synthesis failed." }, ai ? 502 : 503);
}
