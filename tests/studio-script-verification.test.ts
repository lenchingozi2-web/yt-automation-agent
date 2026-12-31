import { test } from "node:test";
import assert from "node:assert/strict";
import {
  ResearchError,
  modelJson,
  researchedDraft,
  resetProviderCooldowns,
} from "../src/lib/studio-research.ts";
import { statusFor } from "../src/lib/studio-server.ts";

const HISTORICAL_SCENES = [
  {
    narration: "In 1453, the massive stone walls of Constantinople had stood unbroken for over a thousand years, shielding the last remnant of the Eastern Roman Empire.",
    search_queries: ["ancient stone fortress walls", "historic walled city"],
    source_ids: [],
  },
  {
    narration: "Outside those battlements, Ottoman engineers cast bronze cannons of unprecedented scale, dragging them over muddy hills toward the Golden Horn as spring arrived.",
    search_queries: ["historic bronze cannon", "medieval siege camp"],
    source_ids: [],
  },
  {
    narration: "When defenders stretched a heavy iron chain across the harbor, Ottoman crews hauled wooden ships overland across greased timber logs in a single night.",
    search_queries: ["wooden ships overland", "harbor iron chain"],
    source_ids: [],
  },
  {
    narration: "By late May, the breached walls marked not just a military victory, but a turning point that reshaped trade routes, scholarship, and empires across two continents.",
    search_queries: ["historic trade route map", "old manuscript library"],
    source_ids: [],
  },
];

test("short ~105-word historical documentary script passes AI Cinema verification even without PubMed/ERIC sources", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) return Response.json({ query: { pages: [] } });
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload: unknown;
    if (prompt.startsWith("Plan research")) {
      payload = { angle: "The 1453 siege of Constantinople", clinical: false, queries: ["siege of Constantinople", "Golden Horn chain"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [{ title: "How Constantinople's Walls Fell in 1453", thumbnail_title: "How Constantinople Fell in 1453" }] };
    } else {
      payload = {
        title: "How Constantinople's Walls Fell in 1453",
        description: "A short historical documentary on the 1453 siege of Constantinople.",
        tags: ["history", "constantinople"],
        thumbnail_title: "How Constantinople Fell in 1453",
        scenes: HISTORICAL_SCENES,
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const brief = HISTORICAL_SCENES.map((s) => s.narration).join(" ");
  const draft = await researchedDraft(brief, 60, "16:9", [], undefined, true);
  assert.ok(draft.scenes.length >= 4);
  assert.match(draft.title, /Constantinople/);
  assert.ok(!draft.scenes[0].narration.includes("The source for this point is Wikipedia"));
});

test("podcast softEvidenceCheck downgrades persistent evidence audit mismatches to warnings instead of throwing", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  const longIssue =
    "Scene 1: The narration claims the study observed sperm samples over a 2 to 12-year range to see how storage duration affects biological stability, but the source (ID 1) specifies the study evaluated 450 frozen samples stored between 1 and 10 years for DNA fragmentation only.";

  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) {
      return Response.json({
        query: {
          pages: [{
            pageid: 901,
            title: "Cryopreservation",
            extract: "Cryopreservation preserves organelles, cells, tissues, or any other biological constructs susceptible to damage caused by unregulated chemical kinetics at low temperatures.",
          }],
        },
      });
    }
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload: unknown;
    if (prompt.startsWith("You are an independent fact checker")) {
      payload = { issues: [longIssue] };
    } else if (prompt.startsWith("Plan research")) {
      payload = { angle: "Cryopreservation stability", clinical: false, queries: ["cryopreservation"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [] };
    } else {
      payload = {
        title: "Cryopreservation and Biological Stability",
        description: "A podcast exploring how cold storage preserves biological samples.",
        tags: ["science", "cryopreservation"],
        thumbnail_title: "How Long Do Frozen Samples Last?",
        scenes: HISTORICAL_SCENES.map((scene) => ({ ...scene, source_ids: [1] })),
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const warnings: string[] = [];
  const draft = await researchedDraft(
    "Discuss cryopreservation and biological sample stability.",
    60,
    "16:9",
    [],
    undefined,
    true,
    { softEvidenceCheck: true, onWarning: (msg) => warnings.push(msg) },
  );
  assert.ok(draft.scenes.length >= 4);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /Non-blocking source-check warning/);
  assert.match(warnings[0], /1 and 10 years for DNA fragmentation only/);
});

test("podcast softEvidenceCheck returns on the first flagged audit instead of burning repair retries", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  let auditCalls = 0;
  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) {
      return Response.json({
        query: {
          pages: [{
            pageid: 901,
            title: "Cryopreservation",
            extract: "Cryopreservation preserves organelles, cells, tissues, or any other biological constructs susceptible to damage caused by unregulated chemical kinetics at low temperatures.",
          }],
        },
      });
    }
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload: unknown;
    if (prompt.startsWith("You are an independent fact checker")) {
      auditCalls++;
      payload = { issues: ["Scene 1: unsupported storage-duration claim."] };
    } else if (prompt.startsWith("Plan research")) {
      payload = { angle: "Cryopreservation stability", clinical: false, queries: ["cryopreservation"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [] };
    } else {
      payload = {
        title: "Cryopreservation and Biological Stability",
        description: "A podcast exploring how cold storage preserves biological samples.",
        tags: ["science", "cryopreservation"],
        thumbnail_title: "How Long Do Frozen Samples Last?",
        scenes: HISTORICAL_SCENES.map((scene) => ({ ...scene, source_ids: [1] })),
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const warnings: string[] = [];
  const draft = await researchedDraft(
    "Discuss cryopreservation and biological sample stability.",
    60,
    "16:9",
    [],
    undefined,
    true,
    { softEvidenceCheck: true, onWarning: (msg) => warnings.push(msg) },
  );
  assert.ok(draft.scenes.length >= 4);
  assert.equal(auditCalls, 1);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /Non-blocking source-check warning/);
});

test("podcast softEvidenceCheck still returns the latest draft when format checks keep failing", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) {
      return Response.json({
        query: {
          pages: [{
            pageid: 901,
            title: "Cryopreservation",
            extract: "Cryopreservation preserves organelles, cells, tissues, or any other biological constructs susceptible to damage caused by unregulated chemical kinetics at low temperatures.",
          }],
        },
      });
    }
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload: unknown;
    if (prompt.startsWith("Plan research")) {
      payload = { angle: "Cryopreservation stability", clinical: false, queries: ["cryopreservation"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [] };
    } else {
      payload = {
        title: "Cryopreservation and Biological Stability",
        description: "A podcast exploring how cold storage preserves biological samples.",
        tags: ["science", "cryopreservation"],
        thumbnail_title: "How Long Do Frozen Samples Last?",
        scenes: HISTORICAL_SCENES.slice(0, 2).map((scene) => ({ ...scene, source_ids: [1] })),
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const warnings: string[] = [];
  const draft = await researchedDraft(
    "Discuss cryopreservation and biological sample stability.",
    60,
    "16:9",
    [],
    undefined,
    true,
    { softEvidenceCheck: true, onWarning: (msg) => warnings.push(msg) },
  );
  assert.ok(draft.scenes.length >= 2);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /did not fully complete|Non-blocking/);
});

test("creator-mode AI Cinema falls back cleanly when the audit LLM fails transiently", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  let wikiCalls = 0;
  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) {
      wikiCalls++;
      return Response.json({
        query: {
          pages: [{
            pageid: 200 + wikiCalls,
            title: "Fall of Constantinople",
            extract: "The Fall of Constantinople was the capture of the capital of the Byzantine Empire by the Ottoman Empire in May 1453 after a 53-day siege.",
          }],
        },
      });
    }
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    if (prompt.startsWith("You are an independent fact checker")) {
      return new Response(JSON.stringify({ error: { message: "Overloaded" } }), { status: 503 });
    }
    let payload: unknown;
    if (prompt.startsWith("Plan research")) {
      payload = { angle: "Fall of Constantinople", clinical: false, queries: ["Fall of Constantinople", "Byzantine siege"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [] };
    } else {
      payload = {
        title: "How Constantinople's Walls Fell in 1453",
        description: "A concise historical documentary.",
        tags: ["history"],
        thumbnail_title: "How Constantinople Fell in 1453",
        scenes: HISTORICAL_SCENES.map((scene) => ({ ...scene, source_ids: [1] })),
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const draft = await researchedDraft("Fall of Constantinople documentary", 60, "16:9", [], undefined, true);
  assert.ok(draft.scenes.length >= 4);
  assert.match(draft.title, /Constantinople/);
});

test("strict short-video verification gets 2 repair attempts and returns HTTP 422 ResearchError on unresolved claims", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture-key";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
  });

  let wikiCalls = 0;
  let repairs = 0;
  let forceFailAudit = false;

  const baseScenes = [
    { narration: "Wikipedia notes that spaced recall strengthens memory over time by forcing active retrieval from long-term storage instead of passively scanning highlighted sentences on a familiar page.", search_queries: ["student studying notebook"], source_ids: [1] },
    { narration: "Instead of rereading chapters silently from top to bottom, learners test themselves after closing the page and check exactly which explanations or terms they missed during recall.", search_queries: ["person closing book"], source_ids: [1] },
    { narration: "Suppose you summarize three ideas aloud before looking back at your notebook. That immediate gap shows which explanation needs another careful review before moving on to new material.", search_queries: ["writing study notes"], source_ids: [] },
    { narration: "Try one short closed-book recall check after your next reading session and compare how much easier those core concepts feel when you revisit them again tomorrow morning.", search_queries: ["desk calendar planning"], source_ids: [] },
  ];

  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (url.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (url.includes("wikipedia")) {
      wikiCalls++;
      return Response.json({
        query: {
          pages: [{
            pageid: 300 + wikiCalls,
            title: "Spaced repetition",
            extract: "Spaced repetition and retrieval practice help learners retain information more reliably than passive rereading across repeated sessions.",
          }],
        },
      });
    }
    const prompt = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload: unknown;
    if (prompt.startsWith("Plan research")) {
      payload = { angle: "Spaced recall", clinical: false, queries: ["spaced repetition", "retrieval practice"] };
    } else if (prompt.startsWith("You are a YouTube editorial packaging specialist")) {
      payload = { candidates: [] };
    } else if (prompt.startsWith("You are an independent fact checker")) {
      // Pass on the 2nd repair (3rd audit) unless forceFailAudit is set
      payload = { issues: forceFailAudit || repairs < 2 ? ["Scene 1 overstates long-term storage guarantee."] : [] };
    } else if (prompt.includes("Fix every audit finding")) {
      repairs++;
      payload = { scenes: [{ scene_number: 1, narration: baseScenes[0].narration, search_queries: ["student notebook"], source_ids: [1] }] };
    } else {
      payload = {
        title: "Why Spaced Recall Beats Rereading",
        description: "How active recall improves retention.",
        tags: ["learning"],
        thumbnail_title: "Why Spaced Recall Beats Rereading",
        scenes: baseScenes,
      };
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });

  const repaired = await researchedDraft("Explain spaced recall for studying", 60, "16:9", []);
  assert.equal(repairs, 2);
  assert.ok(repaired.scenes.length >= 4);

  forceFailAudit = true;
  repairs = 0;
  await assert.rejects(
    researchedDraft("Explain spaced recall for studying", 60, "16:9", []),
    (error: unknown) => {
      assert.ok(error instanceof ResearchError);
      assert.equal(statusFor(error), 422);
      assert.equal(error.step, "evidence");
      assert.match(error.message, /claims its sources did not support/);
      assert.match(error.message, /Scene 1 overstates long-term storage guarantee/);
      return true;
    },
  );
});

test("modelJson falls back from Gemini 404/429 to gemini-2.5-flash and Groq, parses wrapped JSON, and reports provider errors cleanly", async (context) => {
  resetProviderCooldowns();
  const oldGemini = process.env.GEMINI_API_KEY;
  const oldGroq = process.env.GROQ_API_KEY;
  process.env.GEMINI_API_KEY = "gemini-fixture";
  process.env.GROQ_API_KEY = "groq-fixture";
  context.after(() => {
    resetProviderCooldowns();
    if (oldGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = oldGemini;
    if (oldGroq === undefined) delete process.env.GROQ_API_KEY;
    else process.env.GROQ_API_KEY = oldGroq;
  });

  const seenUrls: string[] = [];
  context.mock.method(globalThis, "fetch", async (input: string) => {
    const url = String(input);
    seenUrls.push(url);
    if (url.includes("gemini-3.1-flash-lite")) {
      return new Response(JSON.stringify({ error: { message: "Model not found" } }), { status: 404 });
    }
    if (url.includes("gemini-2.5-flash")) {
      return Response.json({
        candidates: [{ content: { parts: [{ text: 'Here is the JSON result:\n{"ok":true,"source":"gemini-2.5"}\nDone.' }] } }],
      });
    }
    return new Response("Unexpected", { status: 500 });
  });

  const rescued = await modelJson("Return ok");
  assert.deepEqual(rescued, { ok: true, source: "gemini-2.5" });
  assert.ok(seenUrls.some((u) => u.includes("gemini-2.5-flash")));

  // Now fail all Gemini models and verify fallback to Groq
  resetProviderCooldowns();
  context.mock.method(globalThis, "fetch", async (input: string) => {
    const url = String(input);
    if (url.includes("generativelanguage.googleapis.com")) {
      return new Response(JSON.stringify({ error: { message: "Quota exceeded" } }), { status: 429 });
    }
    return Response.json({ choices: [{ message: { content: JSON.stringify({ ok: true, source: "groq" }) } }] });
  });
  const groqResult = await modelJson("Return ok");
  assert.deepEqual(groqResult, { ok: true, source: "groq" });

  // Now fail every provider and verify structured 503 ResearchError with provider statuses
  resetProviderCooldowns();
  context.mock.method(globalThis, "fetch", async (input: string) => {
    const url = String(input);
    if (url.includes("generativelanguage.googleapis.com")) {
      return new Response(JSON.stringify({ error: { message: "Invalid API key" } }), { status: 401 });
    }
    return new Response(JSON.stringify({ error: { message: "Rate limit reached" } }), { status: 429 });
  });
  await assert.rejects(
    modelJson("Return ok"),
    (error: unknown) => {
      assert.ok(error instanceof ResearchError);
      assert.equal(statusFor(error), 503);
      assert.equal(error.step, "model_provider");
      assert.match(error.message, /HTTP 401|HTTP 429/);
      return true;
    },
  );
});
