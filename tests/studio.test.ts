import { test } from 'node:test';
import './studio-depth.test.ts';
import './studio-depth-draft.test.ts';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { promotionAvailable, promotionPending, canRetryYouTubeThumbnail, durationFromBrief, normalizeVideo, normalizeDraft, youtubePublishAction, youtubeStudioUrl } from '../src/lib/studio.ts';
import { attachmentContentDisposition, downloadHeaders, presignR2AttachmentUrl, safeDownloadFilename } from '../src/lib/studio-download-core.ts';
import { VIDEO_DURATION_OPTIONS, validVideoDuration, validAiCinemaDuration, MAX_AI_CINEMA_SECONDS, STUDIO_STORAGE_BUDGET_BYTES } from '../src/lib/studio-limits.ts';
import { DEFAULT_TEMPLATE, validateTemplate } from '../src/lib/custom-video-templates.ts';
import { alignedThumbnail, selectPackaging } from '../src/lib/studio-packaging.ts';
import { freshBriefing, lagosDay, scheduledResearch } from '../src/lib/studio-schedule.ts';

test('Studio storage budget leaves room below the free storage allowance', () => {
  assert.equal(STUDIO_STORAGE_BUDGET_BYTES, 900 * 1024 * 1024);
  assert.ok(STUDIO_STORAGE_BUDGET_BYTES < 1_000_000_000);
});

test('briefing durations include 20 and 30 minutes and require an explicit valid choice', () => {
  assert.ok(VIDEO_DURATION_OPTIONS.includes(1800));
  assert.ok(VIDEO_DURATION_OPTIONS.includes(1200));
  for (const value of [undefined, null, "1800", NaN, Infinity, 1801, 0]) assert.equal(validVideoDuration(value), false);
  assert.equal(validVideoDuration(1800), true);
  assert.equal(normalizeDraft({ duration_seconds: 1800, scenes: [{ narration: "Full length video." }] }).duration_seconds, 1800);
});

test('custom creation settings survive normalization while unsafe R2 keys are dropped', () => {
  const draft = normalizeDraft({ custom_creation: true, avatar_mode: 'pip', avatar_asset_key: 'avatars/host.mp4',
    audio_track_key: 'audio-library/theme.mp3', podcast_source_key: 'podcasts/source.wav', scenes: [
      { narration: 'Opening scene.', source_override: 'custom_image', custom_image: 'custom-clips/intro.webp', pixabay_fallback: true },
      { narration: 'Unsafe image.', custom_image: 'custom-clips/../../private.png' },
    ] });
  assert.equal(draft.custom_creation, true);
  assert.equal(draft.avatar_mode, 'pip');
  assert.equal(draft.avatar_asset_key, 'avatars/host.mp4');
  assert.equal(draft.audio_track_key, 'audio-library/theme.mp3');
  assert.equal(draft.podcast_source_key, 'podcasts/source.wav');
  assert.equal(draft.scenes[0].custom_image, 'custom-clips/intro.webp');
  assert.equal(draft.scenes[0].source_override, 'custom_image');
  assert.equal(draft.scenes[0].pixabay_fallback, true);
  assert.equal(draft.scenes[1].custom_image, undefined);
});

test('custom template preserves a deliberate zero background-music volume', () => {
  const template = validateTemplate({ ...DEFAULT_TEMPLATE, music_volume: 0 });
  assert.equal(template.music_volume, 0);
  assert.equal(validateTemplate({ ...DEFAULT_TEMPLATE }).music_volume, 0.18);
});

test('packaging rewards complete topic-aligned thumbnail messages and rejects recent angles', () => {
  const candidates = [
    {title: "Exploring the future of AI learning", thumbnail_title: "AI Learning"},
    {title: "Why AI Tutors Can Change How Students Learn at Home", thumbnail_title: "AI Tutors Change How Students Learn"},
    {title: "Why AI Tutors Can Miss What Students Actually Learn", thumbnail_title: "The Feedback Gap"},
  ];
  assert.equal(selectPackaging(candidates, "AI tutors and students learning", [])?.thumbnail_title, "AI Tutors Change How Students Learn");
  assert.equal(selectPackaging([candidates[2]], "AI tutors", [candidates[2].title]), undefined);
  const dental = "How AI-Assisted Radiographs Are Improving Dental Caries Detection Accuracy";
  const brain = "How Your Unique Brain Map Predicts Abstract Reasoning";
  assert.equal(alignedThumbnail(dental, "Automated Tooth Scan"), dental);
  assert.equal(alignedThumbnail(brain, "Your Neural Fingerprint"), brain);
  assert.equal(alignedThumbnail(brain, "How Brain Maps Predict Abstract Reasoning"), "How Brain Maps Predict Abstract Reasoning");
  assert.equal(alignedThumbnail(dental, "The New AI Revolution Today"), dental);
});

test('daily research uses Lagos date, verifies every topic, and skips fresh briefings', async () => {
  const now = new Date("2026-11-27T23:11:00Z");
  assert.equal(lagosDay(now), "2026-11-28");
  const rows = ["health", "education", "intelligence"].map(topic_area => ({ topic_area, briefing_date: "2026-11-28", references: ["a", "b"], research_ready: true }));
  assert.equal(freshBriefing(rows.slice(0, 2), "2026-11-28"), false);
  assert.equal(freshBriefing(rows, "2026-11-28"), true);
  assert.equal(freshBriefing([{...rows[0], research_ready:false}, ...rows.slice(1)], "2026-11-28"), false);
  const calls: string[] = [];
  const request: typeof fetch = async input => { calls.push(String(input)); return Response.json(rows); };
  assert.deepEqual(await scheduledResearch({url:"https://studio.invalid",key:"sb_secret_fixture",token:"fixture"}, now, request), {dispatched:false,fresh:true});
  assert.equal(calls.length, 1);
  assert.ok(!calls[0].includes("scenes"));
});

test('stale briefing dispatches research and exposes dispatch failures', async () => {
  const config = {url:"https://studio.invalid",key:"sb_secret_fixture",token:"fixture"};
  const request: typeof fetch = async (input, init) => {
    if (String(input).includes("research_ideas?")) return Response.json([]);
    assert.deepEqual(JSON.parse(String(init?.body)), {ref:"main",inputs:{preview_only:"false"}});
    return new Response(null, {status:204});
  };
  assert.equal((await scheduledResearch(config, new Date(), request)).dispatched, true);
  const denied: typeof fetch = async input => String(input).includes("research_ideas?") ? Response.json([]) : new Response(null, {status:403});
  await assert.rejects(scheduledResearch(config, new Date(), denied), /dispatch failed: HTTP 403/);
});

test('saved settings beat database defaults and measured geometry describes the finished preview', () => {
  const row = { format: '16:9', duration_seconds: 180, scenes: [{ narration: 'Keep the selected settings.', _studio: {
    aspect_ratio: '9:16', duration_seconds: 60,
  } }] };
  assert.equal(normalizeDraft(row).format, '9:16');
  assert.equal(normalizeDraft(row).duration_seconds, 60);
  assert.equal(normalizeVideo({ ...row, actual_format: '16:9' }).format, '16:9');
});

test('AI Cinema settings and beat prompts round-trip through the first scene _studio JSON', () => {
  const draft = normalizeDraft({ ai_cinema_mode: true, ai_video_tier: 'hd_720p', ai_strategy: 'full_cinema',
    ai_style_bible: '35 mm lens, warm practical light, consistent laboratory palette.', ai_fallback_on_cap: false,
    ai_include_presenter: true, duration_seconds: 300, scenes: [{ narration: 'Keep these words exactly.', ai_beats: [
      { beat_index: 4, source: 'ai_i2v_chain', prompt: 'Camera move: a smooth push. Subject & action: a scientist studies a sample. Setting: a laboratory. Lighting: warm practicals. Style: cinematic documentary.', duration_sec: 5 },
    ] }] });
  const savedRow = { scenes: [{ ...draft.scenes[0], _studio: { ai_cinema_mode: draft.ai_cinema_mode,
    ai_video_tier: draft.ai_video_tier, ai_strategy: draft.ai_strategy, ai_style_bible: draft.ai_style_bible,
    ai_fallback_on_cap: draft.ai_fallback_on_cap, ai_include_presenter: draft.ai_include_presenter,
    duration_seconds: draft.duration_seconds } }] };
  const restored = normalizeVideo(savedRow);
  assert.equal(restored.ai_cinema_mode, true);
  assert.equal(restored.ai_video_tier, 'hd_720p');
  assert.equal(restored.ai_strategy, 'full_cinema');
  assert.equal(restored.ai_style_bible, draft.ai_style_bible);
  assert.equal(restored.ai_fallback_on_cap, false);
  assert.equal(restored.ai_include_presenter, true);
  assert.deepEqual(restored.scenes[0].ai_beats, draft.scenes[0].ai_beats);
});

test('AI Cinema duration guard is 15s–10 minutes while standard and Podcast limits remain unchanged', () => {
  assert.equal(MAX_AI_CINEMA_SECONDS, 600);
  for (const value of [15, 30, 60, 300, 600]) assert.equal(validAiCinemaDuration(value), true);
  for (const value of [14, 601, 1800, '600']) assert.equal(validAiCinemaDuration(value), false);
  assert.equal(validVideoDuration(1800), true);
  const podcast = normalizeDraft({ podcast_mode: true, custom_creation: true, duration_seconds: 7200, scenes: [{ narration: 'Podcast audio.' }] });
  assert.equal(podcast.duration_seconds, 7200);
  assert.equal(podcast.ai_cinema_mode, false);
  assert.equal(podcast.ai_fallback_on_cap, true);
  const custom = normalizeDraft({ custom_creation: true, template_id: 'existing-template', scenes: [{ narration: 'Custom video.' }] });
  assert.equal(custom.custom_creation, true);
  assert.equal(custom.ai_cinema_mode, false);
});

test('only a confirmed upload with a saved failed thumbnail can retry', () => {
  const video = normalizeVideo({ status: 'completed', scenes: [{ narration: 'A finished video.', _studio: {
    youtube_id: 'AbCdEf12345', publish_status: 'uploaded', publish_approved_at: '2026-11-12T17:00:00Z',
    thumbnail_publish_status: 'failed', thumbnail_url: 'https://example.org/thumbnail.jpg',
  } }] });
  assert.equal(youtubeStudioUrl(video), 'https://studio.youtube.com/video/AbCdEf12345/edit');
  assert.equal(canRetryYouTubeThumbnail(video), true);
  assert.equal(canRetryYouTubeThumbnail({ ...video, publish_status: 'pending' }), false);
  assert.equal(canRetryYouTubeThumbnail({ ...video, youtube_id: 'https://example.org' }), false);
  assert.equal(canRetryYouTubeThumbnail({ ...video, thumbnail_publish_status: 'uploaded' }), false);
});

test('actual production schema retains portrait, timing, tags and publish state through API/client normalization', () => {
  const row = { id: 'video', title: 'Test', status: 'completed', scenes: [
    { narration: 'Every scene has a voice.', search_queries: ['doctor'], _studio: {
      aspect_ratio: '9:16', duration_seconds: 90, tags: ['AI'], thumbnail_title: 'A useful hook',
      video_url: 'https://x.supabase.co/storage/v1/object/public/renders/video.mp4',
      actual_duration_seconds: 88, publish_status: 'auth_required', publish_error: 'Reconnect YouTube'
    } }
  ] };
  const api = normalizeVideo(row);
  const ui = normalizeVideo(api);
  assert.equal(ui.format, '9:16');
  assert.equal(ui.duration_seconds, 90);
  assert.equal(ui.actual_duration_seconds, 88);
  assert.equal(ui.publish_status, 'auth_required');
  assert.equal(ui.publish_error, 'Reconnect YouTube');
  assert.deepEqual(ui.tags, ['AI']);
  assert.equal(ui.thumbnail_title, 'A useful hook');
  assert.ok(ui.video_url?.endsWith('/video.mp4'));
});

test('legacy voiceover alias survives normalization', () => {
  assert.equal(normalizeDraft({ scenes: [{ voiceover: 'Legacy narration.' }] }).scenes[0].narration, 'Legacy narration.');
});

test("review instructions resolve one scene and protect against a mismatched selection", async () => {
  const { revisionMode, revisionTarget } = await import("../src/lib/studio.ts");
  assert.equal(revisionTarget(undefined, "Scene 5 lacks voice", 7), 5);
  assert.equal(revisionMode(undefined, "Scene 5 lacks voice"), "audio");
  assert.equal(revisionMode(undefined, "Change scene 3 to a lab demonstration"), "visual");
  assert.equal(revisionMode(undefined, "Rewrite the claim in scene 3"), "rewrite");
  assert.equal(revisionTarget(3, "Scene 5 lacks voice", 7), undefined);
  assert.equal(revisionTarget(undefined, "Fix scene 2 and scene 3", 7), undefined);
});

test("the reported Scene 5 edit selects footage and uses the saved scene's subjects", async () => {
  const { footageSearches, revisionMode, revisionTarget } = await import("../src/lib/studio.ts");
  const direction = "Replace the footage to be more aligned with the scene/script";
  const scene = { scene_number: 5, narration: "A newborn bloodspot sample can be examined in a laboratory.", search_queries: ["doctor consultation"] };
  assert.equal(revisionTarget(5, direction, 5), 5);
  assert.equal(revisionMode(undefined, direction), "visual");
  assert.deepEqual(footageSearches(scene, direction), ["blood sample laboratory", "newborn hospital", "doctor consultation"]);
  assert.equal(footageSearches(scene, "Replace the footage with a laboratory technician")[0], "laboratory technician");
});

test("revision metadata and logical scene times survive API normalization", () => {
  const video = normalizeVideo({ id: "child", status: "completed", scenes: [{
    narration: "Start here.", _studio: { revision: { parent_id: "parent", scene_number: 1, mode: "audio", original_media: true },
      scene_timeline: [{ scene_number: 1, start: 0 }, { scene_number: 1, start: 8 }, { scene_number: 2, start: 16 }] },
  }, { narration: "Second scene." }] });
  assert.equal(video.revision?.parent_id, "parent");
  assert.deepEqual(normalizeVideo(video).scene_times, [{ scene_number: 1, start: 0 }, { scene_number: 2, start: 16 }]);
  assert.equal(video.publish_approved_at, "");
});

test("revisions share one production card and the newest playable version becomes the preview", async () => {
  const { groupProductions } = await import("../src/lib/studio.ts");
  const root = normalizeVideo({ id: "original", title: "Shared title", status: "completed", video_url: "/original.mp4", created_at: "2026-11-12T12:00:00Z" });
  const revision = normalizeVideo({ id: "second", title: root.title, status: "completed", video_url: "/second.mp4",
    revision: { parent_id: root.id, scene_number: 3, mode: "audio", original_media: true }, created_at: "2026-11-12T13:00:00Z" });
  const pending = normalizeVideo({ id: "third", title: root.title, status: "pending",
    revision: { parent_id: revision.id, scene_number: 5, mode: "visual", original_media: true }, created_at: "2026-11-12T14:00:00Z" });
  const independent = { ...root, id: "unrelated" };
  const grouped = groupProductions([root, revision, pending, independent]);
  assert.equal(grouped.length, 2);
  assert.equal(grouped[0].id, root.id);
  assert.equal(grouped[0].latest.id, pending.id);
  assert.equal(grouped[0].playable?.id, revision.id);
  assert.deepEqual(grouped[0].versions.map(({ id }) => id), ["third", "second", "original"]);
  const completed = { ...pending, status: "completed", video_url: "/third.mp4" };
  assert.equal(groupProductions([root, revision, completed])[0].playable?.id, completed.id);
  assert.equal(groupProductions([{ ...pending, revision: { ...pending.revision!, root_id: root.id } }, root])[0].id, root.id);
});

test("researched drafting revises an unsupported claim and keeps cited source records", async (context) => {
  const { researchedDraft } = await import("../src/lib/studio-research.ts");
  const original = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture";
  context.after(() => {
    if (original === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = original;
  });
  const lines = [
    "Wikipedia describes retrieval practice as recalling information from memory. Try closing the notebook and explaining the idea as if a friend had asked a question.",
    "If you cannot remember a detail, keep going until you reach the end of your explanation. Open the notebook and compare your explanation with the text.",
    "Suppose you are reviewing three definitions. Write each one down from memory and mark the parts you would like to revisit when you next sit down.",
    "You can try that with one topic today. Keep the question you struggled with and use it as your starting point the next time you study.",
  ];
  const generated = { title: "Try a closed-notebook recall exercise", description: "A short example of recalling a topic from memory.",
    scenes: lines.map((narration, i) => ({ narration: i === 0 ? narration + " This guarantees a ninety percent success rate." : narration, search_queries: ["student studying", "open notebook"], source_ids: [1] })) };
  let writes = 0;
  let repairs = 0;
  let packaging = 0;
  let audits = 0;
  let referenceReads = 0;
  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    if (input.includes("europepmc")) return Response.json({ resultList: { result: [] } });
    if (input.includes("api.ies.ed.gov")) return Response.json({ response: { docs: [] } });
    if (input.includes("wikipedia")) {
      referenceReads++;
      return Response.json({ query: { pages: [{ pageid: 100 + referenceReads, title: "Testing effect",
        extract: "Retrieval practice is the act of trying to recall information from memory. A learner can use questions about studied material to practise retrieval." }] } });
    }
    const instruction = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    let payload;
    if (instruction.startsWith("Plan research")) payload = { angle: "Use closed-book recall", clinical: false, queries: ["retrieval practice", "testing effect"] };
    else if (instruction.startsWith("You are an independent fact checker")) {
      audits++;
      assert.ok(instruction.includes("act of trying to recall"));
      assert.equal(instruction.includes("guarantees a ninety percent success rate"), audits === 1);
      payload = { issues: audits === 1 ? ["Scene 1 includes an unsupported success rate."] : [] };
    } else if (instruction.startsWith("You are a YouTube editorial packaging specialist")) {
      packaging++;
      payload = { title: "Try a closed-notebook recall exercise", thumbnail_title: "Recall Without Notes" };
    } else if (instruction.includes("Fix every audit finding below")) {
      repairs++;
      assert.ok(instruction.includes("unsupported success rate"));
      payload = { scenes: [{ scene_number: 1, narration: lines[0], search_queries: ["student studying", "open notebook"], source_ids: [1] }] };
    } else {
      writes++;
      payload = generated;
    }
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(payload) }] } }] });
  });
  const draft = await researchedDraft("Choose a fresh topic under learning and healthcare", 60, "9:16", ["Past video"]);
  assert.equal(writes, 1);
  assert.equal(repairs, 1);
  assert.equal(packaging, 1);
  assert.ok(!draft.scenes[0].narration.includes("success rate"));
  assert.equal(audits, 2);
  assert.equal(referenceReads, 2);
  assert.deepEqual(draft.sources?.map(({ id }) => id), [1]);
});

test("a briefing draft reuses its saved reports and keeps all exact links in the description", async (context) => {
  const { researchedDraft } = await import("../src/lib/studio-research.ts");
  const original = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = "fixture";
  context.after(() => {
    if (original === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = original;
  });
  const references = ["https://pubmed.ncbi.nlm.nih.gov/901/", "https://eric.ed.gov/?id=EJ902"];
  const narration = [
    "A team writing in the Example Journal looked at a hospital's new handover process. The team wanted to see where details went missing between shifts.",
    "The case study describes how staff agreed on a simple list of items for handover. Each item was assigned a place in the conversation.",
    "Here's what that can look like in practice. Imagine handing over a task to a colleague just as the next shift walks in the door.",
    "A second paper examined checklists in another setting. The results describe each team separately, and neither paper says every hospital should follow the same steps.",
  ];
  const draftInput = { title: "The missing detail between shifts", description: "Two teams studied how staff hand over their work.",
    scenes: [{ narration: "  " }, ...narration.map((line, index) => ({
      narration: index === 0 ? line.replace("writing in the Example Journal ", "") : line,
      search_queries: index === 0 ? [] : ["hospital staff handover"], source_ids: index < 2 ? ["1", 999] : index === 3 ? [2] : [],
    }))] };
  const evidence = Array.from({length:8}, (_,i) => ({
    id:i+1, title: i===0?"Report 901":i===1?"ERIC study":"Context report "+i,
    url:references[i] || `https://pubmed.ncbi.nlm.nih.gov/${903+i}/`,
    publisher:i===0?"Example Journal":i===1?"Example Education Journal":"Journal "+i, text:"Source evidence. ".repeat(18)
  }));
  const chapters = Array.from({length:8},(_,i)=>({ title:`Distinct chapter ${i+1}`, question:`What does study ${i+1} establish?`, source_ids:[i+1],
    key_points:Array.from({length:4},(_,n)=>({point:`Distinct explanation ${i+1}.${n+1} grounded in the assigned source.`, source_id:i+1})) }));
  let lookups = 0;
  context.mock.method(globalThis, "fetch", async (input: string, init?: RequestInit) => {
    if (input.includes("europepmc") || input.includes("api.ies.ed.gov")) {
      lookups++;
      throw new Error("Unexpected source lookup during production");
    }
    const instruction = JSON.parse(String(init?.body)).contents[0].parts[0].text as string;
    assert.ok(!instruction.startsWith("Plan research"));
    assert.ok(!instruction.includes("Fixture headline with an unsupported comparison"));
    assert.ok(!instruction.includes("Fixture summary with an unsupported claim"));
    const audit = instruction.startsWith("You are an independent fact checker");
    assert.match(instruction, audit ? /voiceover must naturally name/ : /Naturally name a cited journal/);
    return Response.json({ candidates: [{ content: { parts: [{ text: JSON.stringify(audit ? { issues: [] } : draftInput) }] } }] });
  });
  const draft = await researchedDraft("Create a video from this briefing", 60, "9:16", [], {
    title: "Fixture headline with an unsupported comparison", hook_summary: "Fixture summary with an unsupported claim", references, research_packet:{version:1,max_seconds:1800,evidence,chapters},
  });
  assert.equal(lookups, 0);
  assert.match(draft.scenes[0].narration, /Example Journal/);
  assert.equal(draft.scenes.length, narration.length + 1);
  assert.equal(draft.scenes.filter(scene => /subscribe to LenxiQ/i.test(scene.narration)).length, 1);
  assert.deepEqual(draft.scenes[0].source_ids, [1]);
  assert.ok(draft.scenes[0].search_queries.length);
  assert.deepEqual(draft.sources?.map((source) => source.url), references);
  assert.deepEqual(draft.description.split("\n").slice(-2), references.map((url, index) => ["Example Journal", "Example Education Journal"][index] + " — " + url));
});


test("duration stated in a video brief can override the untouched default", () => {
  assert.equal(durationFromBrief("Generate a 10 minutes video on AI in education"), 600);
  assert.equal(durationFromBrief("Create a 12-minute video"), 720);
  assert.equal(durationFromBrief("Create a 20-minute video"), 1200);
  assert.equal(durationFromBrief("Create a 30-minute video"), 1800);
  assert.equal(durationFromBrief("Create a 31-minute video"), undefined);
  assert.equal(durationFromBrief("Create a video about a 10-minute study break"), undefined);
});


test("the upload action is available for a saved MP4 and tracks approval, retries and uncertain uploads", () => {
  const video = normalizeVideo({ id: "saved", status: "completed", video_url: "https://example.org/video.mp4" });
  const approved = { ...video, publish_approved_at: "2026-11-13T08:00:00Z" };
  assert.equal(youtubePublishAction(video), "approve");
  assert.equal(youtubePublishAction({ ...approved, publish_status: "pending" }), undefined);
  assert.equal(youtubePublishAction({ ...approved, publish_status: "uploading" }), undefined);
  assert.equal(youtubePublishAction({ ...approved, publish_status: "failed" }), "retry");
  assert.equal(youtubePublishAction({ ...approved, publish_status: "upload_uncertain" }), "recheck");
  assert.equal(youtubePublishAction({ ...approved, youtube_id: "AbCdEf12345" }), undefined);
  assert.equal(youtubePublishAction({ ...video, video_url: "" }), undefined);
});


test("a long draft gets one spoken CTA at a chapter transition without changing its facts", async () => {
  const { addViewerPrompt } = await import("../src/lib/studio-growth.ts");
  const draft = normalizeDraft({ duration_seconds: 720, scenes: Array.from({ length: 12 }, (_, index) => ({
    narration: `Scene ${index + 1} explains a different part of the study.`,
    source_ids: [1], search_queries: ["laboratory"],
    chapter_title: [0, 4, 8].includes(index) ? "A study chapter" : undefined,
  })) });
  const result = addViewerPrompt(draft, "If this study breakdown helped, like the video and subscribe for more.");
  assert.equal(result.scenes.length, 13);
  assert.match(result.scenes[10].narration, /like the video and subscribe/);
  assert.deepEqual(result.scenes[10].source_ids, []);
  assert.equal(result.scenes[11].chapter_title, undefined);
  assert.equal(addViewerPrompt(result).scenes.length, 13);
  const short = addViewerPrompt({ ...draft, duration_seconds: 90 });
  assert.equal(short.scenes.length, 13);
  assert.equal(short.scenes.filter(s => /subscribe to LenxiQ/i.test(s.narration)).length, 1);
});

test("every duration gets a single invitation, not an incidental subscription reference", async () => {
  const { addViewerPrompt }=await import("../src/lib/studio-growth.ts");
  for (const duration_seconds of [60,180,300,600,720,1200,1800]) {
    const draft=normalizeDraft({duration_seconds,scenes:[{narration:"Researchers subscribe to journals.",search_queries:["research"]}]});
    const result=addViewerPrompt(draft);
    assert.equal(result.scenes.length,2);
    assert.match(result.scenes[1].narration,/subscribe to LenxiQ/i);
    assert.equal(addViewerPrompt(result).scenes.length,2);
  }
});

test("a like-only line does not suppress the subscription request in an imported long draft", async () => {
  const { addViewerPrompt } = await import("../src/lib/studio-growth.ts");
  const draft=normalizeDraft({duration_seconds:600,scenes:[
    {narration:"Here is the opening question.",search_queries:["student reading"]},
    {narration:"Like this video if the example helped.",search_queries:["student writing"]},
    {narration:"Here is the final practical takeaway.",search_queries:["study notes"]},
  ]});
  const result=addViewerPrompt(draft);
  assert.equal(result.scenes.filter(scene=>/\bsubscribe\b/i.test(scene.narration)).length,1);
  assert.equal(addViewerPrompt(result).scenes.length,result.scenes.length);
  assert.equal(result.scenes.at(-1)?.narration,draft.scenes.at(-1)?.narration);
});

test("teaser reuses reviewed narration and schedule uses the displayed Lagos time", async () => {
  const { teaserDraft, parseLagosPublishTime, formatLagosPublishInput } = await import("../src/lib/studio-growth.ts");
  const video = normalizeVideo({ title: "How this study works", status: "completed",
    duration_seconds: 700, youtube_id: "AbCdEf12345",
    scenes: Array.from({ length: 7 }, () => ({ narration: "This was the approach the authors described when they published their methods and study details.", search_queries: ["lab"] })),
  });
  const short = teaserDraft(video, 2);
  assert.equal(short?.format, "9:16");
  assert.equal(short?.duration_seconds, 60);
  assert.ok(short?.description.includes("AbCdEf12345"));
  assert.equal(short?.scenes[0].narration, video.scenes[1].narration);
  assert.equal(teaserDraft(video, 7), undefined);
  assert.equal(teaserDraft({ ...video, youtube_url: "" }, 2), undefined);
  const stamp = parseLagosPublishTime("2026-12-01T08:15");
  assert.equal(stamp, "2026-12-01T07:15:00.000Z");
  assert.equal(formatLagosPublishInput(stamp), "2026-12-01T08:15");
  assert.equal(parseLagosPublishTime("2026-02-31T08:15"), undefined);
});


test("one paste parses metadata, narration and visual notes into the manual scene editor", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const pasted = [
    "Title: My AI YouTube Engine",
    "Duration: 5 minutes",
    "Format: 9:16",
    "Thumbnail: I Built This!",
    "Description: A step by step guide.",
    "Tags: AI, Tutorial, YouTube",
    "",
    "## Scene 1 — Hook",
    "Narration:",
    "Imagine making a video using only your phone. Let me show you how it works.",
    "Visuals:",
    "A phone displaying an AI dashboard",
    "",
    "## Scene 2 — Build",
    "Narration:",
    "Open GitHub and create a new repository. Then connect your project to a deployment service.",
    "B-roll:",
    "A developer working at a laptop",
  ].join("\n");
  const { drafts } = parseFullScript(pasted, { format: "16:9" });
  assert.equal(drafts.length, 1);
  const draft = drafts[0];
  assert.equal(draft.format, "9:16");
  assert.equal(draft.duration_seconds, 300);
  assert.equal(draft.title, "My AI YouTube Engine");
  assert.equal(draft.thumbnail_title, "I Built This!");
  assert.deepEqual(draft.tags, ["AI", "Tutorial", "YouTube"]);
  assert.equal(draft.description, "A step by step guide.");
  assert.equal(draft.scenes.length, 2);
  assert.match(draft.scenes[0].narration, /Imagine making a video/);
  assert.ok(!draft.scenes.some(s => /A phone displaying/.test(s.narration)));
  assert.match(draft.scenes[0].visual_notes || "", /phone displaying/);
  assert.equal(normalizeDraft(draft).scenes[0].visual_notes, draft.scenes[0].visual_notes);
  assert.match(draft.scenes[1].search_queries.join(" "), /developer working/);
});

test("20-minute full-script import produces exactly one video with every word and chapter intact", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const sentences = Array.from({ length: 210 }, (_, i) =>
    "Step " + i + " explains one practical feature and shows precisely how viewers can follow along using their phone.");
  const script = "Title: Build a YouTube Engine\nDuration: 20 minutes\n\n## Scene 1 — Tutorial\nNarration:\n" + sentences.join(" ");
  const { drafts, notes } = parseFullScript(script);
  assert.equal(drafts.length, 1, "The importer must not create a second production");
  assert.ok(drafts[0].duration_seconds >= 1200 && drafts[0].duration_seconds <= 1800);
  assert.ok(drafts[0].scenes.length > 60 && drafts[0].scenes.length <= 160);
  assert.equal(drafts[0].title, "Build a YouTube Engine");
  assert.equal(drafts[0].scenes[0].chapter_title, "Tutorial");
  const actual = drafts[0].scenes.map(s => s.narration).join(" ").replace(/\s+/g, " ").trim();
  assert.equal(actual, sentences.join(" "));
  assert.match(notes.join(" "), /ONE continuous MP4/);
  assert.ok(!notes.join(" ").includes("Part 2"));
});

test("30-minute draft is one production, but exceeding the limit rejects without splitting or trimming", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const draft = JSON.stringify({ title: "Long masterclass", duration_seconds: 1800,
    scenes: Array.from({ length: 120 }, (_, i) => ({
      narration: "Lesson number " + i + " preserves the complete order of this continuous training session.",
      search_queries: ["training lesson"] })) });
  const result = parseFullScript(draft);
  assert.equal(result.drafts.length, 1);
  assert.equal(result.drafts[0].duration_seconds, 1800);
  assert.equal(result.drafts[0].scenes.length, 120);
  assert.match(result.drafts[0].scenes[119].narration, /Lesson number 119/);
  assert.throws(() => parseFullScript(JSON.stringify({ title: "Too long", duration_seconds: 1801,
    scenes: [{ narration: "This video must not be truncated or secretly split." }] })), /30 minutes/);
  assert.throws(() => parseFullScript(JSON.stringify({ title: "Too many scenes", duration_seconds: 1200,
    scenes: Array.from({ length: 161 }, () => ({ narration: "A continuous lesson." })) })), /160 scenes/);
});

test("multiline video description and visual directions never become spoken narration", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const script = [
    "Title: Build It Once", "Duration: 20 minutes", "Format: 16:9",
    "Description:", "Learn what GitHub does.", "Learn to connect storage.",
    "---", "Scene 1 — Hook", "Narration:", "This is the original uninterrupted opening.",
    "Visuals:", "Show a phone with a production dashboard.",
    "---", "Scene 2 — Build", "Narration:",
    "Next we configure the background worker and keep the same video flowing.",
    "Visuals:", "Show a long rendering progress timeline.",
    "---", "END OF SCRIPT"
  ].join("\n");
  const { drafts } = parseFullScript(script);
  assert.equal(drafts.length, 1);
  assert.match(drafts[0].description, /Learn to connect storage/);
  assert.equal(drafts[0].scenes.length, 2);
  assert.equal(drafts[0].duration_seconds, 1200);
  assert.equal(drafts[0].scenes[0].chapter_title, "Hook");
  assert.equal(drafts[0].scenes[1].chapter_title, "Build");
  const narration = drafts[0].scenes.map(s => s.narration).join(" ");
  assert.ok(!narration.includes("Learn what GitHub does"));
  assert.ok(!narration.includes("Show a phone"));
  assert.ok(!narration.includes("END OF SCRIPT"));
  assert.match(narration, /uninterrupted opening/);
  assert.match(narration, /same video flowing/);
});

test("JSON complete-draft imports keep saved settings and visual directions", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const script = JSON.stringify({ title: "Clinical innovation", format: "9:16", duration_seconds: 90,
    thumbnail_title: "Learn AI", scenes: [{ narration: "Doctors evaluate the new device.",
      visual_notes: "Display a clinical laboratory", search_queries: ["clinical lab"] }] });
  const { drafts } = parseFullScript(script);
  assert.equal(drafts.length, 1);
  assert.equal(drafts[0].format, "9:16");
  assert.equal(drafts[0].duration_seconds, 90);
  assert.deepEqual(drafts[0].scenes[0].search_queries, ["clinical lab"]);
  assert.equal(drafts[0].scenes[0].visual_notes, "Display a clinical laboratory");
  assert.equal(parseFullScript(script, { format: "16:9", formatChosen: true }).drafts[0].format, "16:9");
  assert.throws(() => parseFullScript('{"unrelated":true}'), /scenes array/);
});

test("plain paragraphs are accepted without inventing extra spoken visual instructions", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const { drafts } = parseFullScript("First we open GitHub and make a repository.\n\nNext we connect the app to our database.");
  assert.equal(drafts[0].scenes.length, 1);
  assert.match(drafts[0].scenes[0].narration, /Next we connect/);
  assert.ok(drafts[0].scenes[0].search_queries.length);
});


test("complete paste preserves short inline scene narration and excludes explicit direction cues", async () => {
  const { parseFullScript } = await import("../src/lib/studio-import.ts");
  const raw = [
    "Video title: One-paste tutorial",
    "Duration: 2 minutes",
    "Scene 1: Hello, welcome back!",
    "Visual directions: Show a mobile phone",
    "Scene 2: Today we build the engine step by step.",
    "On-screen visuals: Show the dashboard",
    "Scene 3",
    "Narration",
    "We keep narration separate from the footage instructions.",
    "Visuals",
    "A glowing progress bar",
  ].join("\n");
  const { drafts } = parseFullScript(raw);
  assert.equal(drafts.length, 1);
  assert.equal(drafts[0].title, "One-paste tutorial");
  assert.equal(drafts[0].scenes.length, 3);
  const allSpoken = drafts[0].scenes.map(x => x.narration).join(" ");
  assert.match(allSpoken, /Hello, welcome back!/);
  assert.match(allSpoken, /Today we build the engine/);
  assert.match(allSpoken, /We keep narration separate/);
  assert.ok(!allSpoken.includes("glowing progress"));
  assert.ok(!allSpoken.includes("Show a mobile phone"));
  assert.match(drafts[0].scenes[1].visual_notes || "", /dashboard/);
});


test("topic scout rejects unsupported sensational pitches and near-duplicate past videos", async () => {
  const { evaluateTopic, rankTopicOptions } = await import("../src/lib/studio-topic-scoring.ts");
  const primary = [
    { title: "Unexpected learning effects in digital classrooms", text: "Researchers measured " + "learning results. ".repeat(20),
      url: "https://eric.ed.gov/?id=EJ456", year: "2026", publisher: "Journal of Education" },
    { title: "Cognitive offloading after AI assistance", text: "The authors compared " + "cognitive effort. ".repeat(20),
      url: "https://pubmed.ncbi.nlm.nih.gov/456/", year: "2025", publisher: "Science Journal" },
  ];
  const strong = { angle: "Unexpected learning effects and cognitive offloading using AI", queries: ["cognitive offloading", "learning effects"], clinical: false };
  const old = { angle: "Why AI changes studying habits", queries: ["AI learning"], clinical: false };
  assert.equal(evaluateTopic(strong, primary, []).eligible, true);
  assert.equal(evaluateTopic(strong, primary, []).primaryCount, 2);
  assert.equal(evaluateTopic(strong, [primary[0]], []).eligible, false);
  assert.equal(evaluateTopic(strong, [{ ...primary[0], url: "https://en.wikipedia.org/?curid=5" }, { ...primary[1], url: "https://en.wikipedia.org/?curid=6" }], []).eligible, false);
  assert.equal(evaluateTopic(strong, primary, [strong.angle]).eligible, false);
  const ranked = rankTopicOptions([
    { option: old, sources: [{ ...primary[0], title: "AI studying habits" }] },
    { option: strong, sources: primary },
  ], []);
  assert.deepEqual(ranked.map(x => x.option.angle), [strong.angle]);
});

test("automatic CTA arrives after the content, stays topic-aware and never duplicates", async () => {
  const { addViewerPrompt } = await import("../src/lib/studio-growth.ts");
  const draft = normalizeDraft({ duration_seconds: 1200, title: "How science works", tags: ["Medical Research"],
    scenes: Array.from({ length: 20 }, (_, index) => ({
      narration: "This scene explains a distinct finding from a study.",
      chapter_title: index === 0 || index === 16 ? "New chapter" : undefined,
      source_ids: [1], search_queries: ["laboratory procedures"]
    }))
  });
  const result = addViewerPrompt(draft);
  assert.equal(result.scenes.length, 21);
  assert.match(result.scenes[16].narration, /medical research/i);
  assert.match(result.scenes[16].narration, /subscribe to LenxiQ/i);
  assert.deepEqual(result.scenes[16].source_ids, []);
  assert.equal(addViewerPrompt(result).scenes.length, 21);
  assert.equal(result.scenes[0].narration, draft.scenes[0].narration);
  assert.equal(result.scenes.at(-1)?.narration, draft.scenes.at(-1)?.narration);
});
test("video metadata distinguishes original master from compressed browser preview", () => {
  const video = normalizeVideo({ title: "Test", status: "completed",
    scenes: [{ narration: "Hello", _studio: { preview_resolution: 480,
      upload_master: { parts: 12, sha256: "example" } } }] });
  assert.equal(video.preview_resolution, 480);
  assert.equal(video.has_full_quality_master, true);
});


test("clipboard-stripped headings and missing metadata produce a contextual single-document import", async () => {
  const {parseFullScript}=await import("../src/lib/studio-import.ts");
  const opening="Imagine waking up and discovering that a machine can design a drug.";
  const next="Pulmonary fibrosis makes lung tissue stiff and damages alveoli.";
  const result=parseFullScript(["AI Just Designed a REAL Drug — Medicine Will Never Be the Same","",
    "CHAPTER 1 — The molecule that never existed",opening,"",
    "CHAPTER 2 — When breathing becomes a luxury",next].join("\n"));
  const d=result.drafts[0];
  assert.equal(d.title,"AI Just Designed a REAL Drug — Medicine Will Never Be the Same");
  assert.equal(d.scenes.map(s=>s.narration).join(" "),opening+" "+next);
  assert.equal(d.scenes[1].chapter_title,"When breathing becomes a luxury");
  assert.ok(d.description && d.thumbnail_title && d.tags.length);
  assert.match(d.scenes[1].search_queries.join(" "),/pulmonary fibrosis lung/);
  const plain=parseFullScript(next).drafts[0];
  assert.notEqual(plain.title,"Manual production");
  assert.ok(plain.description && plain.tags.length);
});


test("queue fingerprints detect changes, deletions and daily quota rollover without full rows", async () => {
  const { queueFingerprint } = await import("../src/lib/studio-queue-version.ts");
  const day = "2026-11-26";
  const rows = [{ id: "first", updated_at: "2026-11-26T10:00:00Z" }, { id: "second", updated_at: "2026-11-26T11:00:00Z" }];
  const original = await queueFingerprint(rows, rows.length, day);
  assert.ok(original);
  assert.equal(await queueFingerprint([...rows], 2, day), original);
  assert.notEqual(await queueFingerprint([{ ...rows[0], updated_at: "2026-11-26T12:00:00Z" }, rows[1]], 2, day), original);
  assert.notEqual(await queueFingerprint(rows.slice(0, 1), 1, day), original);
  assert.notEqual(await queueFingerprint(rows, 2, "2026-11-27"), original);
  assert.equal(await queueFingerprint(rows, 3, day), null);
  assert.equal(await queueFingerprint([{ id: "legacy", updated_at: null }], 1, day), null);
});

test('promotion survives media release and normalized queue refresh, but requires a confirmed upload', () => {
  const row = normalizeVideo({ id: "fixture", status: "completed", title: "Topic", scenes: [
    { narration: "Script stays available.", _studio: { publish_status: "uploaded", youtube_id: "abcdefghijk",
      promotion_status: "awaiting_decision", thumbnail_publish_status: "uploaded", preview_expired_at: "2026-11-30T12:00:00Z",
      video_url: "", thumbnail_url: "" } },
  ] });
  assert.equal(promotionAvailable(row), true);
  assert.equal(promotionAvailable(normalizeVideo(row)), true);
  assert.equal(promotionAvailable({ ...row, thumbnail_publish_status: "retry" }), false);
  assert.equal(promotionPending({ ...row, thumbnail_publish_status: "retry" }), true);
  assert.equal(promotionPending({ ...row, promotion_status: "in_progress" }), true);
  assert.equal(promotionPending({ ...row, promotion_status: "completed" }), false);
  assert.equal(promotionPending({ ...row, promotion_status: "skipped" }), false);
  assert.equal(promotionPending({ ...row, publish_status: "uploading" }), false);
});

test('global thumbnail_mode defaults to brand and preserves video_frame through normalization', () => {
  const legacy = normalizeDraft({ title: 'Legacy draft', scenes: [{ narration: 'Opening.' }] });
  assert.equal(legacy.thumbnail_mode, 'brand');
  const autoFrame = normalizeDraft({ title: 'Auto frame draft', thumbnail_mode: 'video_frame', scenes: [{ narration: 'Opening.' }] });
  assert.equal(autoFrame.thumbnail_mode, 'video_frame');
  const video = normalizeVideo({
    id: '11111111-1111-4111-8111-111111111111',
    status: 'completed',
    title: 'Auto frame video',
    scenes: [{ narration: 'Opening.', _studio: { thumbnail_mode: 'video_frame' } }],
  });
  assert.equal(video.thumbnail_mode, 'video_frame');
});

test('mobile download helpers and authenticated download route enforce attachment headers and strict auth', async () => {
  assert.equal(safeDownloadFilename('Café & AI Cinema / ../etc', 'review'), 'cafe-ai-cinema-etc.mp4');
  assert.equal(safeDownloadFilename('AI Cinema Film', 'master'), 'ai-cinema-film-master.mp4');
  assert.ok(attachmentContentDisposition('ai-cinema-film.mp4').startsWith('attachment; filename="ai-cinema-film.mp4"'));
  const headers = downloadHeaders('ai-cinema-film.mp4');
  assert.equal(headers['Content-Type'], 'video/mp4');
  assert.ok(headers['Content-Disposition'].startsWith('attachment;'));

  const signed = await presignR2AttachmentUrl({
    accountId: 'acc123',
    accessKeyId: 'AKIAEXAMPLE',
    secretAccessKey: 'secret-key-example',
    bucket: 'lenxiq-studio',
    key: 'renders/11111111-1111-4111-8111-111111111111.mp4',
    filename: 'ai-cinema-film-master.mp4',
    expiresSeconds: 300,
    now: new Date('2026-12-29T10:00:00.000Z'),
  });
  const parsed = new URL(signed);
  assert.equal(parsed.searchParams.get('response-content-type'), 'video/mp4');
  assert.ok((parsed.searchParams.get('response-content-disposition') || '').startsWith('attachment; filename="ai-cinema-film-master.mp4"'));
  assert.match(parsed.searchParams.get('X-Amz-Signature') || '', /^[0-9a-f]{64}$/);

  const routeSource = readFileSync(new URL('../app/api/videos/download/route.ts', import.meta.url), 'utf8');
  assert.ok(routeSource.includes('await studioContext(request)'));
  assert.ok(routeSource.includes('downloadHeaders('));
});

test('AI Cinema never inherits Custom Video text_callout_card templates or empty dark stripe drawbox', () => {
  const composerSource = readFileSync(new URL('../app/components/composer.tsx', import.meta.url), 'utf8');
  assert.ok(composerSource.includes('customCreation ? template : undefined'));
  const workerSource = readFileSync(new URL('../worker.py', import.meta.url), 'utf8');
  assert.ok(workerSource.includes('def _callout_card_filters('));
  assert.ok(workerSource.includes('if not custom_creation or ai_cinema'));
  assert.ok(workerSource.includes('use_custom_template = merged.get("custom_creation") is True'));
});


