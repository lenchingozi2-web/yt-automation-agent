import { normalizeDraft, type Draft, type Scene } from "./studio.ts";
import { MAX_VIDEO_SCENES, MAX_VIDEO_SECONDS, MAX_VIDEO_MINUTES, MIN_AI_CINEMA_SECONDS, MIN_VIDEO_SECONDS } from "./studio-limits.ts";

export type ParsedImport = { drafts: Draft[]; notes: string[] };
export type ImportOptions = { format?: Draft["format"]; formatChosen?: boolean; durationSeconds?: number; aiCinemaMode?: boolean };
type Block = { heading?: string; lines: string[]; visuals: string[] };
const count = (s: string) => s.trim().split(/\s+/).filter(Boolean).length;
const ignore = new Set("the and of to in on it is that this with for from then about these those which what they you your have has was were who how why when there here some also will would could should video scene narration voiceover visuals images screen use show make".split(" "));
function duration(s: string): number {
  let m = /^(\d{1,2}):(\d\d)$/.exec(s.trim());
  if (m) return +m[1]*60 + +m[2];
  m = /(\d+(?:\.\d+)?)\s*(minutes?|mins?|min\b)/i.exec(s);
  if (m) return Math.round(+m[1]*60);
  m = /(\d+(?:\.\d+)?)\s*(seconds?|secs?|sec\b)/i.exec(s);
  return m ? Math.round(+m[1]) : 0;
}
const DIALOGUE_CUE_SPLIT_RE = /(?<!\w)(?:\*\*|__)?(?:HOST[_\s-]?[AB]|Host[\s-][AB]|Speaker[\s_-]?[AB12])(?:\*\*|__)?\s*:/gi;
const DIALOGUE_LINE_RE = /^\s*(?:\*\*|__)?(HOST[_\s-]?[AB]|Host[\s-][AB]|Speaker[\s_-]?[AB12])(?:\*\*|__)?\s*[:\-–—]\s*(.*)$/i;

function normalizeDialoguePrefix(label: string): "HOST_A" | "HOST_B" {
  const norm = label.toLowerCase().replace(/[\s_-]+/g, "");
  return norm.endsWith("b") || norm.endsWith("2") ? "HOST_B" : "HOST_A";
}

function splitDialogueTurns(lines: string[]): string[] | null {
  const rawJoined = lines.filter((l) => l.trim().length > 0).join("\n");
  if (!DIALOGUE_CUE_SPLIT_RE.test(rawJoined)) return null;
  DIALOGUE_CUE_SPLIT_RE.lastIndex = 0;

  const splitLines: string[] = [];
  for (const rawLine of rawJoined.split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    const matches = [...line.matchAll(DIALOGUE_CUE_SPLIT_RE)];
    if (matches.length === 0) {
      splitLines.push(line);
      continue;
    }
    for (let i = 0; i < matches.length; i += 1) {
      const m = matches[i];
      const start = m.index ?? 0;
      if (i === 0 && start > 0) {
        const prefix = line.slice(0, start).trim();
        if (prefix) splitLines.push(prefix);
      }
      const end = i + 1 < matches.length ? (matches[i + 1].index ?? line.length) : line.length;
      const piece = line.slice(start, end).trim();
      if (piece) splitLines.push(piece);
    }
  }

  const turns: string[] = [];
  for (const item of splitLines) {
    const m = DIALOGUE_LINE_RE.exec(item);
    if (m) {
      const speaker = normalizeDialoguePrefix(m[1]);
      const body = m[2].replace(/\s+/g, " ").trim();
      if (body) turns.push(`${speaker}: ${body}`);
    } else if (turns.length) {
      turns[turns.length - 1] = `${turns[turns.length - 1]} ${item.replace(/\s+/g, " ").trim()}`.trim();
    } else {
      turns.push(`HOST_A: ${item.replace(/\s+/g, " ").trim()}`);
    }
  }
  return turns.length ? turns : null;
}

function chunkDialogueTurns(turns: string[]): string[] {
  const out: string[] = [];
  let batch: string[] = [];
  let words = 0;
  for (const turn of turns) {
    const turnWords = count(turn);
    if (batch.length >= 4 || (batch.length >= 2 && words + turnWords > 95)) {
      out.push(batch.join("\n"));
      batch = [];
      words = 0;
    }
    batch.push(turn);
    words += turnWords;
  }
  if (batch.length) out.push(batch.join("\n"));
  return out;
}

function chunk(text: string): string[] {
  const words=text.replace(/\s+/g," ").trim().split(" ").filter(Boolean), out:string[]=[];
  for(let i=0;i<words.length;){
    let j=Math.min(i+42,words.length);
    if(j<words.length)for(let k=j-1;k>=i+23;k--)if(/[.!?]["')\]]*$/.test(words[k])){j=k+1;break;}
    out.push(words.slice(i,j).join(" "));i=j;
  }
  return out;
}
function topicTerms(text: string, limit = 5): string[] {
  const filler = /^(imagine|something|simply|actually|particularly|interesting|important|first|next|real|just|designed|medicine|scientists|researchers|people|human|different|rather|every|ordinary|extraordinary|because|requires|question|become|began|eventually|today|inside|around|potential|process|happens|might|help|system|things|story|problem|example|consider|understand)$/i;
  const frequency = new Map<string, number>();
  for (const w of text.match(/[\p{L}][\p{L}\p{N}-]{2,}/gu) || []) {
    const key = w.toLowerCase();
    if (!ignore.has(key) && !filler.test(key)) frequency.set(key, (frequency.get(key) || 0) + 1);
  }
  return [...frequency].sort((a,b) => b[1]-a[1]).slice(0,limit).map(([w])=>w);
}
function keywords(narration: string, visuals:string[], context = ""): string[] {
  const visual=visuals.join("; ").split(/[;,]/).map(x=>x.replace(/^(show|display|cut to|use|image of|b-roll|on screen)\s+/i,"").trim()).filter(Boolean);
  if(visual.length)return [...new Set(visual.map(v=>v.split(/\s+/).slice(0,7).join(" ")))].slice(0,5);
  const combined = narration + " " + context;
  const concepts: [RegExp,string][] = [
    [/pulmonary fibrosis|scar(?:red|ring)? lung|lung tissue|alveoli|spirometry|forced vital capacity/i,"pulmonary fibrosis lung medical illustration"],
    [/spirometry|forced vital capacity|exhale/i,"patient spirometry lung function test"],
    [/kinase|TNIK|protein binding|molecular target/i,"protein molecule binding 3d animation"],
    [/chemical compound|molecule|drug discovery|molecular structure/i,"pharmaceutical molecular research laboratory"],
    [/clinical trial|placebo|patients|dosage/i,"doctor clinical research patient examination"],
    [/biological age|aging clock|collagen|cellular/i,"cell biology medical animation"],
    [/artificial intelligence|\bAI\b/i,"artificial intelligence computer research"],
  ];
  const direct = concepts.filter(([pattern]) => pattern.test(narration)).map(([,query])=>query);
  const nearby = concepts.filter(([pattern]) => pattern.test(combined)).map(([,query])=>query);
  const local = topicTerms(narration, 3).join(" ");
  return [...new Set([...direct, ...nearby, local].filter(Boolean))].slice(0,3).concat(!direct.length && !nearby.length && !local ? ["documentary contextual illustration"] : []);
}
function readContent(content:string): {draft:Draft; seconds:number; notes:string[]; formatFound:boolean} {
  let title="",description="",thumbnail="",format:Draft["format"]="16:9",formatFound=false,seconds=0,timeline=0;
  let tags:string[]=[],mode:"speech"|"visual"|"skip"|"description"="speech",started=false,inFence=false,foundCode=false;
  let current:Block={lines:[],visuals:[]};
  const blocks:Block[]=[];
  const flush=()=>{if(current.lines.some(Boolean))blocks.push(current);current={lines:[],visuals:[]};};
  const inputLines = content.replace(/\r\n?/g,"\n").split("\n");
  const first = inputLines.findIndex(raw => raw.trim());
  const next = inputLines.slice(first+1).find(raw => raw.trim())?.trim() || "";
  // Clipboard copies often strip Markdown heading syntax.
  if (first >= 0 && /^\s*(?:#{1,6}\s*)?(?:chapter|scene|part|segment)\s+\d+\b/i.test(next)
      && !/^(?:title|description|narration|script)\s*:|^(?:#{1,6}\s*)?(?:chapter|scene|part|segment)\s+\d+\b/i.test(inputLines[first].trim())
      && count(inputLines[first]) <= 18) {
    title = inputLines[first].trim().replace(/^#{1,6}\s*|\*\*/g,"");
    inputLines[first] = "";
  }
  for(const raw of inputLines){
    const line=raw.trim().replace(/^>\s?/,"");
    if(line.startsWith(String.fromCharCode(96,96,96))||line.startsWith("~~~")){inFence=!inFence;foundCode=true;continue;}
    if(inFence)continue;
    if(!line){if(mode==="speech")current.lines.push("");continue;}
    const clean=line.replace(/^#{1,6}\s*/,"").replace(/\*\*/g,"").trim();
    if (/^(?:-{3,}|_{3,}|end of script)$/i.test(clean)) continue;
    const meta=/^(?:video\s+)?(title|description|thumbnail(?:\s+(?:title|headline|text))?|tags|keywords|format|aspect\s*ratio|orientation|duration|length)\s*:\s*(.*)$/i.exec(clean);
    if(meta&&!started){
      const key=meta[1].toLowerCase(),v=meta[2].trim();
      if(key==="title")title=v;
      else if(key==="description"){description=v;mode="description";}
      else if(key.startsWith("thumbnail"))thumbnail=v;
      else if(key==="tags"||key==="keywords")tags=v.split(/[,;]/).map(x=>x.trim()).filter(Boolean);
      else if(key==="duration"||key==="length")seconds=duration(v);
      else{if(/9\s*:\s*16|portrait|vertical/i.test(v)){format="9:16";formatFound=true;}
        else if(/16\s*:\s*9|landscape|horizontal/i.test(v)){format="16:9";formatFound=true;}}
      continue;
    }
    const times=/(\d{1,2}:\d\d)\s*[-–—]\s*(\d{1,2}:\d\d)/.exec(clean);
    if(times)timeline=Math.max(timeline,duration(times[2]));
    const field=/^(narration|voice\s*over|voiceover|spoken|script|visuals?(?:\s+(?:directions?|cues?|notes?))?|b-roll|footage|on[- ]screen(?:\s+(?:text|visuals?))?|camera|shots?|what\s+to\s+show|stage\s+directions?|music|sfx|notes?|directions?)\s*:\s*(.*)$/i.exec(clean.replace(/^\[|\]$/g,""));
    if(field){
      const isSpeech=/^(narration|voice|spoken|script)/i.test(field[1]);
      mode=isSpeech?"speech":/^(visual|b-roll|footage|on-|camera|shot|direction|what to show|stage direction)/i.test(field[1])?"visual":"skip";
      if(mode==="speech"&&field[2]){current.lines.push(field[2]);started=true;}
      if(mode==="visual"&&field[2])current.visuals.push(field[2]);
      continue;
    }
    if(/^(?:narration|voiceover|voice over|spoken|script)$/i.test(clean)){mode="speech";started=true;continue;}
    if(/^(?:visuals?|b-roll|footage|visual directions?|on[- ]screen(?: visuals?)?|what to show)$/i.test(clean)){mode="visual";continue;}
    if(/^(?:scene|segment|chapter)\s+\d+\s*:?$/i.test(clean)){flush();current.heading=clean;mode="speech";started=true;continue;}
    const marker=/^(?:#{1,5}\s+)(.+)$/.exec(line);
    const numbered=/^(?:(?:scene|segment|chapter|part)\s+\d+\s*(?:[:.\-–—]\s*|\s+)|\d{1,2}:\d\d\s*[-–—]\s*\d{1,2}:\d\d\s*[-–—:]?\s*)(.+)$/i.exec(clean);
    if(marker||numbered){
      const rawLabel=(marker?.[1]||numbered?.[1]||"").trim();
      const label=rawLabel.replace(/^(?:scene|segment|chapter|part)\s+\d+\s*(?:[:.\-–—]\s*|\s+)/i,"").trim() || rawLabel;
      if(!started&&!title&&marker&&!/^(opening|hook|intro|scene|narration|part|chapter|segment|script)/i.test(rawLabel))title=label;
      else if(/^(narration|voiceover|script)$/i.test(label))mode="speech";
      else if(/^(visuals?|footage|b-roll)$/i.test(label))mode="visual";
      else {
        const isInlineSpeech = Boolean(numbered && !marker && (/^scene\s+\d+\s*:/i.test(clean) || /^\d{1,2}:\d\d/.test(clean)) && (label.split(/\s+/).length >= 5 || /[.!?]["”]*$/.test(label)));
        flush();
        current.heading = isInlineSpeech ? "Scene" : label.replace(/\d{1,2}:\d\d\s*[-–—]\s*\d{1,2}:\d\d/g, "").trim().slice(0, 80);
        mode="speech";started=true;
        if (isInlineSpeech) current.lines.push(label);
      }
      continue;
    }
    if(/^\[(visual|b-roll|footage|camera|on.screen)/i.test(line)){current.visuals.push(line.replace(/^\[|\]$/g,""));continue;}
    if(mode==="speech"){current.lines.push(clean.replace(/^[-*]\s+/,""));started=true;}
    else if(mode==="visual")current.visuals.push(clean.replace(/^[-*]\s+/,""));
    else if(mode==="description")description+=(description?"\n":"")+clean;
  }
  flush();
  const scenes:Scene[]=[];
  for(const b of blocks){
    const dialogueTurns = splitDialogueTurns(b.lines);
    const parts = dialogueTurns ? chunkDialogueTurns(dialogueTurns) : chunk(b.lines.join(" "));
    for(const [i,part] of parts.entries())scenes.push({
      scene_number:scenes.length+1,narration:part,search_queries:keywords(part,b.visuals,[b.heading,title].filter(Boolean).join(" ")),
      ...(i===0&&b.heading?{chapter_title:b.heading}:{}),
      ...(b.visuals.length?{visual_notes:b.visuals.join("\n")}:{})
    });
  }
  if(!scenes.length)throw Error("No narration detected. Paste your full script, optionally using Narration: and Visuals: labels.");
  const notes:string[]=[];
  if(foundCode)notes.push("Code blocks were excluded from spoken narration; check the scene directions.");
  const full = scenes.map(s=>s.narration).join(" ");
  const themes = topicTerms(full, 5);
  if(!title){title = themes.length ? themes.slice(0,4).map(w=>w[0].toUpperCase()+w.slice(1)).join(" ") : "An In-Depth Exploration";notes.push("Title inferred from narration.");}
  if(!description){description = "Explore " + title + ". " + (full.match(/^.{1,320}?(?:[.!?](?=\s|$)|$)/)?.[0] || full.slice(0,320).trim()); notes.push("Description inferred from narration.");}
  if(!thumbnail){thumbnail=title;notes.push("Thumbnail headline inferred from narration.");}
  if(!tags.length){tags=themes;notes.push("Tags inferred from narration.");}
  return {draft:{title,description,thumbnail_title:thumbnail||title,tags,format,duration_seconds:180,scenes},
    seconds:seconds||timeline,notes,formatFound};
}
/** An import is always ONE video job. Internal scene boundaries are never separate uploads. */
function singleDraft(draft: Draft, requestedSeconds: number, minSeconds = MIN_VIDEO_SECONDS): Draft {
  const spokenWords = draft.scenes.reduce((sum, scene) => sum + count(scene.narration), 0);
  if (!spokenWords) throw Error("No spoken narration was found.");
  if (draft.scenes.length > MAX_VIDEO_SCENES)
    throw Error("This script contains " + draft.scenes.length + " scenes. The limit is " + MAX_VIDEO_SCENES + " scenes in a single video. Shorten or combine scene headings; nothing has been removed.");
  if (requestedSeconds > MAX_VIDEO_SECONDS)
    throw Error("This script requests " + Math.ceil(requestedSeconds / 60) + " minutes. Studio's current single-video maximum is " + MAX_VIDEO_MINUTES + " minutes. No part of your script was queued or discarded.");
  const minimumSpeechSeconds = Math.ceil(spokenWords * 60 / 185);
  if (minimumSpeechSeconds > MAX_VIDEO_SECONDS)
    throw Error("This script has " + spokenWords + " words, too many to narrate naturally within " + MAX_VIDEO_MINUTES + " minutes. Please shorten it; the importer will not cut or split your content.");
  const seconds = Math.max(minSeconds, requestedSeconds, minimumSpeechSeconds);
  return { ...draft, duration_seconds: seconds,
    scenes: draft.scenes.map((scene, index) => ({ ...scene, scene_number: index + 1 })) };
}

const PROMPT_INSTRUCTION_RE = /^\s*(?:create|make|write|generate|explain|describe|tell me|give me|choose a fresh topic|build|summarize|produce|draft)\b/i;

/**
 * Detect when a user pasted a finished narration script (or structured Scene/Narration/Visuals block)
 * into the prompt box instead of a short topic brief, so AI Cinema preserves every spoken word verbatim.
 */
export function looksLikePastedNarration(input: string): boolean {
  const trimmed = String(input || "").trim();
  if (!trimmed) return false;
  if (/^\s*(?:title|narration|voiceover|visuals?|scene\s+\d+)\s*:/im.test(trimmed)) return true;
  if (PROMPT_INSTRUCTION_RE.test(trimmed)) return false;
  const wordCount = count(trimmed);
  const sentences = trimmed.split(/(?<=[.!?])\s+/).map((s) => s.trim()).filter((s) => count(s) >= 3);
  return wordCount >= 28 && sentences.length >= 2;
}

/**
 * Segment pasted narration cleanly at exact sentence boundaries for AI Cinema without
 * rewriting, paraphrasing, or altering a single spoken word.
 */
function segmentVerbatimSentences(text: string, targetWordsPerScene = 22): string[] {
  const normalized = text.replace(/\s+/g, " ").trim();
  if (!normalized) return [];
  const sentences = normalized.split(/(?<=[.!?]["')\]]*)\s+/).map((s) => s.trim()).filter(Boolean);
  if (sentences.length <= 1) return [normalized];
  const groups: string[] = [];
  let current: string[] = [];
  let currentWords = 0;
  for (const sentence of sentences) {
    const sw = count(sentence);
    if (current.length > 0 && currentWords + sw > targetWordsPerScene) {
      groups.push(current.join(" "));
      current = [sentence];
      currentWords = sw;
    } else {
      current.push(sentence);
      currentWords += sw;
    }
  }
  if (current.length) groups.push(current.join(" "));
  return groups;
}

/**
 * Build an AI Cinema Draft from pasted narration (plain prose or structured Scene/Narration/Visuals)
 * preserving 100% verbatim spoken sentences and passing explicit Visuals cues straight into visual_notes.
 */
export function buildVerbatimAiCinemaDraft(
  input: string,
  options: { format?: Draft["format"]; durationSeconds?: number; title?: string } = {},
): Draft {
  const raw = String(input || "").replace(/^\uFEFF/, "").trim();
  if (!raw) throw Error("Paste your narration script.");
  const hasExplicitStructure = /^\s*(?:title|narration|voiceover|visuals?|scene\s+\d+|#{1,5}\s+)/im.test(raw) || raw.startsWith("{") || raw.startsWith("[");
  if (hasExplicitStructure) {
    const parsed = parseFullScript(raw, {
      format: options.format || "16:9",
      formatChosen: Boolean(options.format),
      durationSeconds: options.durationSeconds,
      aiCinemaMode: true,
    });
    const base = parsed.drafts[0];
    return {
      ...base,
      ...(options.title?.trim() ? { title: options.title.trim().slice(0, 95) } : {}),
      format: options.format || base.format,
    };
  }
  const parts = segmentVerbatimSentences(raw, 24);
  const totalWords = count(raw);
  const estimatedTotal = Math.max(MIN_AI_CINEMA_SECONDS, options.durationSeconds || Math.ceil((totalWords * 60) / 145));
  const themes = topicTerms(raw, 5);
  const inferredTitle = (options.title || "").trim()
    || (themes.length ? themes.slice(0, 4).map((w) => w[0].toUpperCase() + w.slice(1)).join(" ") : "AI Cinema Production");
  const scenes: Scene[] = parts.map((part, idx) => {
    const partWords = Math.max(1, count(part));
    const est = Math.max(4, Math.round((partWords / Math.max(1, totalWords)) * estimatedTotal));
    return {
      scene_number: idx + 1,
      narration: part,
      search_queries: keywords(part, [], inferredTitle),
      estimated_duration: est,
    };
  });
  return {
    title: inferredTitle.slice(0, 95),
    description: raw.slice(0, 320),
    thumbnail_title: inferredTitle.slice(0, 76),
    tags: themes,
    format: options.format || "16:9",
    duration_seconds: Math.min(600, Math.max(MIN_AI_CINEMA_SECONDS, estimatedTotal)),
    scenes,
  };
}

export function parseFullScript(input:string,options:ImportOptions={}):ParsedImport {
  const raw=input.replace(/^\uFEFF/,"").trim();
  if(!raw)throw Error("Paste your complete video content.");
  if(raw.length>180000)throw Error("This paste is too large. Use a block smaller than 180,000 characters.");
  let json:string=raw;
  const marker=String.fromCharCode(96,96,96);
  if(raw.startsWith(marker)){
    const first=raw.indexOf("\n"),last=raw.lastIndexOf(marker);
    if(first>0&&last>first)json=raw.slice(first+1,last).trim();
  }
  let object:unknown;
  try{object=JSON.parse(json);}catch{/* written script, not JSON */}
  let draft:Draft,seconds=0,notes:string[]=[],found=false;
  if(object&&typeof object==="object"){
    const rec=object as Record<string,unknown>;
    if(Array.isArray(object))draft=normalizeDraft({scenes:object});
    else if(Array.isArray(rec.scenes)||rec.script)draft=normalizeDraft(object);
    else throw Error("JSON requires a scenes array. Paste a full Studio draft or a written script.");
    if(!draft.scenes.length)throw Error("This JSON contains no scenes.");
    const original=Array.isArray(object)?object:Array.isArray(rec.scenes)?rec.scenes:[];
    draft.scenes=draft.scenes.map((s,i)=>({...s,
      ...(typeof (original[i] as Record<string,unknown>)?.visual_notes==="string"?
        {visual_notes:(original[i] as Record<string,string>).visual_notes}:{})}));
    seconds=draft.duration_seconds;found=true;
  } else {
    const p=readContent(raw);
    draft=p.draft;seconds=p.seconds;notes=p.notes;found=p.formatFound;
  }
  if(options.format&&(!found||options.formatChosen))draft.format=options.format;
  const wordCount=draft.scenes.reduce((n,s)=>n+count(s.narration),0);
  const selected=options.durationSeconds||seconds||Math.ceil(wordCount*60/145);
  if(selected<Math.ceil(wordCount*60/185))
    notes.push("The requested duration is too short for comfortable delivery. Studio extended it to preserve every spoken word.");
  const minSeconds = options.aiCinemaMode ? MIN_AI_CINEMA_SECONDS : MIN_VIDEO_SECONDS;
  const single = singleDraft(draft, selected, minSeconds);
  const estimatedSeconds = Math.ceil(wordCount * 60 / 145);
  if (estimatedSeconds > single.duration_seconds * 1.2)
    notes.push("Your spoken text may run longer than your selected target at a comfortable narration pace. Review the word count and duration before rendering; no words were removed.");
  if (estimatedSeconds < single.duration_seconds * .75)
    notes.push("The narration may finish sooner than the target duration. Studio follows the actual spoken audio rather than padding it with silence.");
  notes.push("All "+single.scenes.length+" scenes will render as ONE continuous MP4 and ONE upload approval.");
  return {drafts:[single],notes};
}
