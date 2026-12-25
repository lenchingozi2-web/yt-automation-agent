import { test } from "node:test";
import assert from "node:assert/strict";
import {
  allocateAiCinemaBeats,
  applyAiCinemaBeats,
  buildFallbackAiPrompt,
  buildFallbackAiStyleBible,
} from "../src/lib/studio-ai-director.ts";
import type { Draft, Scene } from "../src/lib/studio.ts";

const scenes: Scene[] = [
  { scene_number: 1, narration: "The opening follows a researcher into the laboratory.", search_queries: ["researcher laboratory"], estimated_duration: 30 },
  { scene_number: 2, narration: "A sample moves through a careful analysis.", search_queries: ["sample analysis"], estimated_duration: 30 },
];

test("AI Cinema strategies allocate hook-only, hybrid, and full-cinema beats predictably", () => {
  const hook = allocateAiCinemaBeats(scenes, 60, "hook_only");
  const hybrid = allocateAiCinemaBeats(scenes, 60, "hybrid");
  const full = allocateAiCinemaBeats(scenes, 60, "full_cinema");
  assert.equal(hook.length, 12);
  assert.equal(hook.filter(beat => beat.source === "ai_t2v").length, 2);
  assert.equal(hook.slice(0, 2).every(beat => beat.source === "ai_t2v"), true);
  assert.equal(hybrid.filter(beat => beat.source === "ai_t2v").length, 6);
  assert.equal(full.every(beat => beat.source === "ai_t2v"), true);
  assert.equal(hybrid.filter(beat => beat.source === "pixabay").length, 6);
  assert.equal(full[0].scene_number, 1);
  assert.equal(full.at(-1)?.scene_number, 2);
});

test("deterministic fallback style bible defines camera, color, lighting, continuity and presenter choice", () => {
  const bible = buildFallbackAiStyleBible("How samples are analyzed", scenes, false);
  assert.match(bible, /Camera and lens/i);
  assert.match(bible, /Color palette/i);
  assert.match(bible, /Lighting/i);
  assert.match(bible, /Environment continuity/i);
  assert.match(bible, /do not add an on-screen presenter/i);
  assert.match(buildFallbackAiStyleBible("Story", scenes, true), /Presenter: a consistent/i);
});

test("fallback Wan prompts use the required positive five-step order", () => {
  const prompt = buildFallbackAiPrompt(scenes[0], buildFallbackAiStyleBible("Story", scenes, false), false);
  const labels = ["Camera move:", "Subject & action:", "Setting:", "Lighting:", "Style:"];
  const positions = labels.map(label => prompt.indexOf(label));
  assert.ok(positions.every(position => position >= 0));
  assert.deepEqual([...positions].sort((a, b) => a - b), positions);
  assert.doesNotMatch(prompt, /negative prompt/i);
  assert.match(prompt, /no legible text/i);
});

test("visual beat attachment preserves imported narration verbatim and does not drop scenes", () => {
  const narration = "  We measured the samples—then compared the results carefully.  ";
  const draft: Draft = { title: "Imported", description: "", tags: [], format: "16:9", duration_seconds: 60,
    scenes: [{ scene_number: 1, narration, search_queries: ["sample comparison"] }] };
  const result = applyAiCinemaBeats(draft, "Consistent camera, color, lighting, and setting.", new Map([[1, [
    { beat_index: 1, source: "ai_t2v", prompt: "Positive camera and subject direction.", duration_sec: 5 },
  ]]]));
  assert.equal(result.scenes.length, 1);
  assert.equal(result.scenes[0].narration, narration);
  assert.deepEqual(result.scenes[0].ai_beats?.map(beat => beat.beat_index), [1]);
});
