import { titleSimilarity } from "./studio-topic-scoring.ts";

type Packaging = { title: string; thumbnail_title: string };
const generic = /^(?:exploring|understanding|a deep dive|the future of|unlocking)\b|\b(?:mind.?blowing|you won.t believe|changes everything|miracle cure|shocking truth)\b/i;
const terms = (text: string) => new Set((text.toLowerCase().match(/[a-z][a-z-]*/g) ?? [])
  .filter(word => !/^(the|a|an|and|or|for|with|how|why|what|this|that|your|can|does|are|is|of|in|to|on|by|from|it|at|as|be|you|more)$/.test(word))
  .map(word => word.length > 4 ? word.replace(/(?:ies|s)$/, match => match === "ies" ? "y" : "") : word));

/** Keep the thumbnail's standalone message recognizably aligned with its title.
 * Repeating the topic is intentional; never reward an unrelated short slogan. */
export function alignedThumbnail(title: string, headline: unknown): string {
  const text = typeof headline === "string" ? headline.replace(/\s+/g, " ").trim() : "";
  const words = text.split(" ");
  const titleTerms = terms(title), headlineTerms = terms(text);
  const shared = [...headlineTerms].filter(word => titleTerms.has(word)).length;
  if (text && words.length >= 4 && words.length <= 11 && text.length <= 76 &&
      !generic.test(text) && !/[<>]|https?:/i.test(text) && shared >= 2 &&
      shared >= Math.ceil(headlineTerms.size * .5)) return text;
  // The title is already source-grounded and complete. Never truncate it into
  // a fragment or invent a claim to fit the thumbnail.
  return title.replace(/\s+/g, " ").trim();
}

/** Rank three editorial proposals without extra model requests. Evidence is audited afterward. */
export function selectPackaging(value: unknown, subject: string, recent: string[]): Packaging | undefined {
  if (!Array.isArray(value)) return;
  const subjectTerms = terms(subject);
  return value.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const title = typeof item.title === "string" ? item.title.replace(/\s+/g, " ").trim() : "";
    const headline = typeof item.thumbnail_title === "string" ? item.thumbnail_title.replace(/\s+/g, " ").trim() : "";
    if (title.length < 20 || title.length > 95 || generic.test(title) ||
        /[<>]|https?:/i.test(title) || recent.some(old => titleSimilarity(old, title) >= .8)) return [];
    const overlap = [...terms(title)].filter(word => subjectTerms.has(word)).length;
    if (overlap < Math.min(2, subjectTerms.size)) return [];
    const resolved = alignedThumbnail(title, headline);
    const score = Math.min(overlap, 5) * 3 + (title.length >= 45 && title.length <= 75 ? 4 : 0) +
      (resolved === headline ? 6 : 0);
    return [{ title, thumbnail_title: resolved, score }];
  }).sort((a, b) => b.score - a.score)[0];
}
