import { test } from "node:test";
import assert from "node:assert/strict";
import {
  MAX_TTS_CHARS,
  handleTtsInfoGet,
  handleTtsModelsGet,
  handleTtsOptions,
  handleTtsSpeechPost,
  handleTtsVoicesGet,
  resolveAuraSpeaker,
  resolveGeminiVoice,
  sanitizeTtsInput,
  wrapPcm16AsWav,
} from "../src/lib/studio-tts.ts";

async function withEnv(vars: Record<string, string | undefined>, fn: () => Promise<void> | void) {
  const saved: Record<string, string | undefined> = {};
  for (const [k, v] of Object.entries(vars)) {
    saved[k] = process.env[k];
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
  try {
    await fn();
  } finally {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
}

test("resolveAuraSpeaker maps OpenAI aliases and direct Aura speakers safely", () => {
  assert.equal(resolveAuraSpeaker("alloy"), "orion");
  assert.equal(resolveAuraSpeaker("nova"), "asteria");
  assert.equal(resolveAuraSpeaker("unknown_voice"), "orion");
  assert.equal(resolveAuraSpeaker("Athena"), "athena");
  assert.equal(resolveAuraSpeaker("stella"), "stella");
  assert.equal(resolveAuraSpeaker(""), "orion");
  assert.equal(resolveGeminiVoice("zeus"), "Charon");
  assert.equal(resolveGeminiVoice("asteria"), "Kore");
});

test("sanitizeTtsInput strips markdown/URLs and enforces 1200-char cap", () => {
  const cleaned = sanitizeTtsInput("**Hello** [world](https://example.com) https://foo.bar/x `code` ```ignored```");
  assert.equal(cleaned, "Hello world code");
  assert.equal(sanitizeTtsInput("a".repeat(2500)).length, MAX_TTS_CHARS);
});

test("wrapPcm16AsWav produces valid 44-byte RIFF/WAVE header", () => {
  const pcm = new Uint8Array([1, 2, 3, 4, 5, 6]);
  const wav = wrapPcm16AsWav(pcm, 24000, 1);
  assert.equal(wav.byteLength, 50);
  assert.equal(String.fromCharCode(...wav.slice(0, 4)), "RIFF");
  assert.equal(String.fromCharCode(...wav.slice(8, 12)), "WAVE");
  assert.deepEqual(Array.from(wav.slice(44)), [1, 2, 3, 4, 5, 6]);
});

test("handleTtsSpeechPost enforces Bearer auth, validates input, and returns audio/mpeg", async () => {
  await withEnv(
    { LENXIQ_MCP_TOKEN: "secret-tts-token", LENXIQ_MCP_OWNER_EMAIL: "lenchingozi2@gmail.com", GEMINI_API_KEY: undefined },
    async () => {
      const calls: { model: string; input: Record<string, unknown>; options?: Record<string, unknown> }[] = [];
      const fakeAi = {
        async run(model: string, input: Record<string, unknown>, options?: Record<string, unknown>) {
          calls.push({ model, input, options });
          return new Response(new Uint8Array([0xff, 0xfb, 0x90, 0x00]), { status: 200 });
        },
      };

      const preflight = handleTtsOptions();
      assert.equal(preflight.status, 204);
      assert.equal(preflight.headers.get("access-control-allow-origin"), "*");
      assert.equal(preflight.headers.get("access-control-allow-methods"), "GET, POST, OPTIONS");

      const info = handleTtsInfoGet(fakeAi);
      assert.equal(info.status, 200);
      assert.equal(info.headers.get("access-control-allow-origin"), "*");
      assert.equal(((await info.json()) as { ai_binding: boolean }).ai_binding, true);

      const models = handleTtsModelsGet();
      assert.equal(models.status, 200);
      assert.equal(models.headers.get("access-control-allow-origin"), "*");
      assert.equal(((await models.json()) as { data: { id: string }[] }).data[0].id, "tts-1");

      const voices = handleTtsVoicesGet();
      assert.equal(voices.status, 200);
      assert.equal(((await voices.json()) as { default_voice: string }).default_voice, "orion");

      const unauth = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1/audio/speech", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer wrong" },
          body: JSON.stringify({ input: "Test" }),
        }),
        fakeAi,
      );
      assert.equal(unauth.status, 401);
      assert.equal(unauth.headers.get("access-control-allow-origin"), "*");

      const empty = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1/audio/speech", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer secret-tts-token" },
          body: JSON.stringify({ input: "https://only-url.example" }),
        }),
        fakeAi,
      );
      assert.equal(empty.status, 400);
      assert.equal(empty.headers.get("access-control-allow-origin"), "*");

      const ok = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1/audio/speech", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer secret-tts-token" },
          body: JSON.stringify({ model: "tts-1", voice: "nova", input: "Acute inflammation **hallmarks**!" }),
        }),
        fakeAi,
      );
      assert.equal(ok.status, 200);
      assert.equal(ok.headers.get("content-type"), "audio/mpeg");
      assert.equal(ok.headers.get("cache-control"), "no-store");
      assert.equal(ok.headers.get("access-control-allow-origin"), "*");
      assert.equal(ok.headers.get("x-lenxiq-tts-speaker"), "asteria");
      assert.equal(ok.headers.get("x-lenxiq-tts-provider"), "cloudflare-aura-1");
      const bytes = new Uint8Array(await ok.arrayBuffer());
      assert.equal(bytes.length, 4);
      assert.equal(calls.length, 1);
      assert.equal(calls[0].model, "@cf/deepgram/aura-1");
      assert.equal(calls[0].input.speaker, "asteria");
      assert.equal(calls[0].input.encoding, "mp3");
      assert.equal(calls[0].options?.returnRawResponse, true);

      const textFallback = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer secret-tts-token" },
          body: JSON.stringify({ model: "tts-1", voice: "orion", text: "Hello Jarvis" }),
        }),
        fakeAi,
      );
      assert.equal(textFallback.status, 200);
      assert.equal(calls.length, 2);
      assert.equal(calls[1].input.text, "Hello Jarvis");
      assert.equal(calls[1].input.speaker, "orion");
    },
  );
});

test("handleTtsSpeechPost falls back to Gemini TTS when Workers AI returns HTTP 429", async () => {
  await withEnv(
    {
      LENXIQ_MCP_TOKEN: "secret-tts-token",
      LENXIQ_MCP_OWNER_EMAIL: "lenchingozi2@gmail.com",
      GEMINI_API_KEY: "fake-gemini-key",
    },
    async () => {
      const rateLimitedAi = {
        async run() {
          return new Response("Too Many Requests", { status: 429 });
        },
      };

      const fetchUrls: string[] = [];
      let capturedVoice = "";
      const fakeFetch: typeof fetch = async (input, init) => {
        fetchUrls.push(String(input));
        const parsed = JSON.parse(String(init?.body || "{}")) as {
          generationConfig?: { speechConfig?: { voiceConfig?: { prebuiltVoiceConfig?: { voiceName?: string } } } };
        };
        capturedVoice = parsed.generationConfig?.speechConfig?.voiceConfig?.prebuiltVoiceConfig?.voiceName || "";
        return Response.json({
          candidates: [
            {
              content: {
                parts: [
                  {
                    inlineData: {
                      mimeType: "audio/wav",
                      data: btoa("RIFF0000WAVE"),
                    },
                  },
                ],
              },
            },
          ],
        });
      };

      const res = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1/audio/speech", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer secret-tts-token" },
          body: JSON.stringify({ model: "tts-1", voice: "zeus", input: "Ready now, Boss Lenchi." }),
        }),
        rateLimitedAi,
        fakeFetch,
      );

      assert.equal(res.status, 200);
      assert.equal(res.headers.get("content-type"), "audio/wav");
      assert.equal(res.headers.get("x-lenxiq-tts-speaker"), "zeus");
      assert.equal(res.headers.get("x-lenxiq-tts-provider"), "gemini-3.8-flash-lite-tts");
      assert.equal(capturedVoice, "Charon");
      assert.equal(fetchUrls.length, 1);
      assert.ok(fetchUrls[0].includes("gemini-3.8-flash-lite-tts:generateContent"));

      // PCM L16 fallback wraps bytes in a valid WAV container
      const pcmFetch: typeof fetch = async (input) => {
        if (String(input).includes("gemini-3.8-flash-lite-tts")) {
          return new Response("busy", { status: 503 });
        }
        return Response.json({
          candidates: [
            {
              content: {
                parts: [
                  {
                    inlineData: {
                      mimeType: "audio/L16;codec=pcm;rate=24000",
                      data: btoa("ABCD"),
                    },
                  },
                ],
              },
            },
          ],
        });
      };

      const pcmRes = await handleTtsSpeechPost(
        new Request("https://lenxiq-studio.lenxiq.workers.dev/api/tts/v1/audio/speech", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer secret-tts-token" },
          body: JSON.stringify({ model: "tts-1", voice: "zeus", input: "Fallback check." }),
        }),
        rateLimitedAi,
        pcmFetch,
      );

      assert.equal(pcmRes.status, 200);
      assert.equal(pcmRes.headers.get("content-type"), "audio/wav");
      assert.equal(pcmRes.headers.get("x-lenxiq-tts-provider"), "gemini-2.5-flash-preview-tts");
      const wavBytes = new Uint8Array(await pcmRes.arrayBuffer());
      assert.equal(wavBytes.byteLength, 48);
      assert.equal(String.fromCharCode(...wavBytes.slice(0, 4)), "RIFF");
    },
  );
});
