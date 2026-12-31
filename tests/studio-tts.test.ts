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
  sanitizeTtsInput,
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
});

test("sanitizeTtsInput strips markdown/URLs and enforces 1200-char cap", () => {
  const cleaned = sanitizeTtsInput("**Hello** [world](https://example.com) https://foo.bar/x `code` ```ignored```");
  assert.equal(cleaned, "Hello world code");
  assert.equal(sanitizeTtsInput("a".repeat(2500)).length, MAX_TTS_CHARS);
});

test("handleTtsSpeechPost enforces Bearer auth, validates input, and returns audio/mpeg", async () => {
  await withEnv({ LENXIQ_MCP_TOKEN: "secret-tts-token", LENXIQ_MCP_OWNER_EMAIL: "lenchingozi2@gmail.com" }, async () => {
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
  });
});
