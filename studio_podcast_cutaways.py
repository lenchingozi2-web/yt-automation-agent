"""Phase 2: Strict 3-Tier Podcast Visual Cutaway Resolver.

Hierarchy:
  Tier 1 — Verified Lecture Asset (`podcast_visual_assets` with `verified = True`,
           strict `negative_tags` hard-block, high semantic score threshold,
           and `exclude_restricted = True` for public YouTube renders).
  Tier 2 — Contextual Pixabay B-Roll (ONLY on broad framing/intro/transition beats
           where no Tier 1 asset matched and the beat does NOT reference specific
           histology/anatomy concepts; displayed briefly via `popup_callout`).
  Tier 3 — Live Studio Anchor (NO overlay; clean dynamic studio host camera cuts).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Sequence

VALID_CUTAWAY_MODES: frozenset[str] = frozenset({
    "verified_and_pixabay",
    "verified_only",
    "hosts_only",
    "sparse_cutaways",  # legacy alias -> verified_and_pixabay
})
VALID_DISPLAY_MODES: frozenset[str] = frozenset({"showcase_panel", "popup_callout", "detail_pip"})

_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "into", "is", "it", "its", "of", "on", "or", "per", "that", "the",
    "their", "this", "to", "via", "was", "were", "what", "when", "where", "which",
    "with", "you", "your", "our", "can", "also", "shows", "showing", "seen",
})

# Specific histology / anatomy / pathology markers where generic stock B-roll
# must NEVER be substituted if a verified lecture asset is unavailable.
_SPECIFIC_MEDICAL_RE = re.compile(
    r"\b(?:"
    r"epitheli\w*|histolog\w*|microscop\w*|h\s*&\s*e|h\s+and\s+e|pas\s+stain|trichrome|"
    r"pseudostratified|squamous|cuboidal|columnar|transitional|goblet\s+cell\w*|cilia\w*|"
    r"basement\s+membrane|lamina\s+propria|submucosa|muscularis|adventitia|serosa|"
    r"glomerul\w*|bowman|nephron\w*|podocyt\w*|tubul\w*|loop\s+of\s+henle|juxtaglomerular|"
    r"myocardi\w*|intercalated\s+disc\w*|sarcomer\w*|myofibril\w*|purkinje|endocardium|epicardium|"
    r"alveol\w*|bronchiol\w*|trachea\w*|pneumocyt\w*|surfactant|"
    r"hepatocyt\w*|portal\s+triad|sinusoid\w*|islets?\s+of\s+langerhans|acin\w*|"
    r"osteon\w*|haversian|chondrocyt\w*|hyaline\s+cartilage|fibrocartilage|elastic\s+cartilage|"
    r"synaps\w*|myelin\w*|oligodendrocyt\w*|astrocyt\w*|schwann|cranial\s+nerve\w*|brachial\s+plexus|"
    r"mitral\s+valve|tricuspid\s+valve|aortic\s+valve|pulmonary\s+valve|coronary\s+arter\w*|"
    r"cross[\s-]section\w*|histology\s+slide\w*|anatomy\s+model\w*|specimen\w*"
    r")\b",
    re.IGNORECASE,
)


# Generic tokens that alone can never justify a visual match (the classic "cell"/"blood" trap).
_GENERIC_SUBJECT_TOKENS: frozenset[str] = frozenset({
    "cell", "blood", "tissue", "level", "levels", "pathway", "patient", "body",
    "work", "works", "block", "blocks", "blocked", "effect", "effects", "drug",
    "dose", "high", "low", "important", "also", "first", "then", "really",
})

_ORGAN_SYSTEM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pharmacology": ("aspirin", "ibuprofen", "inhibitor", "antagonist", "agonist", "pharmacology", "cyclooxygenase", "cox", "thromboxane", "enzyme inhibitor"),
    "cardiovascular": ("platelet", "cardiac", "coronary", "artery", "arterial", "endothelial", "myocardial", "heart failure", "hypertension", "atherosclerosis"),
    "respiratory": ("alveol", "bronchi", "trachea", "pneumonia", "surfactant", "airway", "ventilation", "hypoxia"),
    "renal": ("kidney", "renal", "nephron", "glomerul", "tubule", "loop of henle"),
    "hepatic_gastrointestinal": ("liver", "hepatoc", "gastric", "intestinal", "bowel", "pancreatic", "portal"),
    "endocrine": ("insulin", "thyroid", "adrenal", "diabetes", "hormone", "glucose"),
    "nervous": ("neuron", "synap", "brain", "cranial", "spinal", "myelin", "schwann"),
    "hematology": ("anemia", "anemic", "hemoglobin", "haemoglobin", "leukocyt", "leucocyt", "thrombocytopenia"),
}

_BROAD_BEAT_RE = re.compile(
    r"\b(?:welcome|in this (?:episode|lesson|video)|let'?s (?:start|begin|explore|unpack)|"
    r"today we|first,|finally,|in summary|to recap|wrap(?:ping)? up|next episode|coming up)\b",
    re.IGNORECASE,
)


def _detect_organ_system(text: str) -> str | None:
    lowered = f" {normalize_phrase(text)} "
    best: tuple[str, int] | None = None
    for system, keywords in _ORGAN_SYSTEM_KEYWORDS.items():
        hits = sum(1 for kw in keywords if kw in lowered)
        if hits and (best is None or hits > best[1]):
            best = (system, hits)
    return best[0] if best else None


def beat_visual_intent(text: str, *, cue: str = "") -> dict[str, Any]:
    """Derive explicit per-beat visual intent: concept, organ system, required subject, mode."""
    norm = normalize_phrase(text)
    stems = _meaningful_tokens(norm)
    required = [s for s in stems if s not in _GENERIC_SUBJECT_TOKENS]
    specific = is_specific_medical_concept(text) or len(required) >= 2
    organ = _detect_organ_system(text)
    # Broad framing beats (welcome/intro/summary) may use Pixabay B-roll — but NEVER on
    # specific clinical content; the specific-medical regex is the hard guard here.
    broad = bool(_BROAD_BEAT_RE.search(text or "")) and not is_specific_medical_concept(text)
    if cue.strip():
        visual_mode = "verified_asset"
        concept = cue.strip()
    elif broad:
        visual_mode = "pixabay_broad"
        concept = ""
    elif specific:
        visual_mode = "concept_card"
        concept = " ".join(required[:3])
    else:
        visual_mode = "studio_only"
        concept = ""
    return {
        "exact_medical_concept": concept,
        "organ_system": organ,
        "required_visual_subject": norm,
        "required_stems": required,
        "negative_tags": [],
        "visual_mode": visual_mode,
        "is_specific_medical": specific,
    }


def _concept_card_content(text: str, intent: dict[str, Any]) -> tuple[str, list[str]]:
    title = str(intent.get("exact_medical_concept") or "").strip()
    if title:
        # Prefer substantive medical stems for the card headline over filler words.
        substantive = [s for s in intent.get("required_stems", []) if len(str(s)) >= 6]
        if substantive:
            title = " ".join(str(s).title() for s in substantive[:3])
    if not title:
        title = " ".join(str(s).title() for s in intent.get("required_stems", [])[:3])
    title = title[:64] or "Key Concept"
    stems = set(intent.get("required_stems") or [])
    bullets: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", str(text or "")):
        clean = re.sub(r"\s+", " ", sentence).strip()
        if not clean:
            continue
        sent_stems = set(_meaningful_tokens(normalize_phrase(clean)))
        if stems & sent_stems:
            bullets.append(clean[:118])
        if len(bullets) >= 3:
            break
    return title, bullets


def normalize_cutaway_mode(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw == "sparse_cutaways":
        return "verified_and_pixabay"
    if raw in {"verified_and_pixabay", "verified_only", "hosts_only"}:
        return raw
    return "verified_and_pixabay"


def normalize_display_mode(value: Any, default: str = "showcase_panel") -> str:
    raw = str(value or "").strip().lower()
    if raw in VALID_DISPLAY_MODES:
        return raw
    return default if default in VALID_DISPLAY_MODES else "showcase_panel"


def normalize_phrase(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _stem_token(token: str) -> str:
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    if token.endswith("es") and re.search(r"(?:sh|ch|x|z|s)es$", token):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def _meaningful_tokens(normalized: str) -> list[str]:
    return [
        _stem_token(tok)
        for tok in normalized.split(" ")
        if len(tok) >= 2 and tok not in _STOPWORDS
    ]


def _contains_exact_phrase(normalized_query: str, normalized_term: str) -> bool:
    if not normalized_query or not normalized_term:
        return False
    padded = f" {normalized_query} "
    if f" {normalized_term} " in padded:
        return True
    words = normalized_term.split(" ")
    last = words[-1]
    stem_last = _stem_token(last)
    for alt in {stem_last, f"{stem_last}s", f"{stem_last}es"}:
        candidate = " ".join([*words[:-1], alt])
        if f" {candidate} " in padded:
            return True
    return False


def _term_overlap_strength(normalized_query: str, query_stems: set[str], raw_term: Any) -> str:
    term = normalize_phrase(raw_term)
    if not term:
        return "none"
    if _contains_exact_phrase(normalized_query, term):
        return "exact"
    tokens = _meaningful_tokens(term)
    if not tokens:
        return "none"
    hits = sum(1 for tok in tokens if tok in query_stems)
    if hits == len(tokens):
        return "all_tokens"
    if len(tokens) >= 2 and hits >= 2 and (hits / len(tokens)) >= 0.6:
        return "partial"
    return "none"


def _negative_tag_triggered(normalized_query: str, query_stems: set[str], raw_negative: Any) -> bool:
    strength = _term_overlap_strength(normalized_query, query_stems, raw_negative)
    return strength in {"exact", "all_tokens"}


def is_specific_medical_concept(text: str) -> bool:
    """Return True if the text references specific histology/anatomy/pathology structures."""
    return bool(_SPECIFIC_MEDICAL_RE.search(text or ""))


def evaluate_podcast_asset_match(
    query_text: str,
    asset: dict[str, Any],
    *,
    verified_only: bool = True,
    exclude_restricted: bool = True,
    min_score: int = 32,
    beat_organ_system: str | None = None,
    required_stems: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate a podcast_visual_assets record against a turn/query.

    Parity with `src/lib/podcast-assets.ts` `evaluatePodcastAssetMatch`:
      1. Enforces `verified is True` when `verified_only=True`.
      2. Enforces `copyright_status != 'restricted'` when `exclude_restricted=True`.
      3. Hard-rejects immediately if ANY `negative_tags` entry matches the query.
      4. Scores `primary_concepts`, `synonyms`, `visible_structures`, `title`,
         `organ_system`, `stain_or_modality`, `caption_label`, and `exam_notes`.
    """
    if verified_only and asset.get("verified") is not True:
        return {"asset": asset, "eligible": False, "score": 0, "rejected_reason": "unverified", "matched_terms": [], "matched_fields": []}
    if exclude_restricted and str(asset.get("copyright_status") or "").strip().lower() == "restricted":
        return {"asset": asset, "eligible": False, "score": 0, "rejected_reason": "restricted", "matched_terms": [], "matched_fields": []}

    norm_query = normalize_phrase(query_text)
    if not norm_query:
        return {"asset": asset, "eligible": False, "score": 0, "rejected_reason": "below_threshold", "matched_terms": [], "matched_fields": []}
    query_stems = set(_meaningful_tokens(norm_query))

    for neg in asset.get("negative_tags") or []:
        if _negative_tag_triggered(norm_query, query_stems, neg):
            return {
                "asset": asset,
                "eligible": False,
                "score": 0,
                "rejected_reason": "negative_tag",
                "rejected_by_negative_tag": str(neg),
                "matched_terms": [],
                "matched_fields": [],
            }

    score = 0
    matched_terms: list[str] = []
    matched_fields: list[str] = []

    def _add(term: str, field: str) -> None:
        if field not in matched_fields:
            matched_fields.append(field)
        if term and term not in matched_terms:
            matched_terms.append(term)

    primary_score = 0
    strong_match = False
    for concept in asset.get("primary_concepts") or []:
        strength = _term_overlap_strength(norm_query, query_stems, concept)
        if strength == "exact":
            primary_score += 42
            strong_match = True
            _add(str(concept), "primary_concepts")
        elif strength == "all_tokens":
            primary_score += 36
            strong_match = True
            _add(str(concept), "primary_concepts")
        elif strength == "partial":
            primary_score += 18
            _add(str(concept), "primary_concepts")
    score += min(primary_score, 90)

    synonym_score = 0
    for syn in asset.get("synonyms") or []:
        strength = _term_overlap_strength(norm_query, query_stems, syn)
        if strength == "exact":
            synonym_score += 30
            strong_match = True
            _add(str(syn), "synonyms")
        elif strength == "all_tokens":
            synonym_score += 25
            strong_match = True
            _add(str(syn), "synonyms")
        elif strength == "partial":
            synonym_score += 12
            _add(str(syn), "synonyms")
    score += min(synonym_score, 55)

    struct_score = 0
    for structure in asset.get("visible_structures") or []:
        strength = _term_overlap_strength(norm_query, query_stems, structure)
        if strength == "exact":
            struct_score += 22
            _add(str(structure), "visible_structures")
        elif strength == "all_tokens":
            struct_score += 18
            _add(str(structure), "visible_structures")
        elif strength == "partial":
            struct_score += 9
            _add(str(structure), "visible_structures")
    score += min(struct_score, 44)

    title_stems = set(_meaningful_tokens(normalize_phrase(asset.get("title"))))
    title_hits = sum(1 for stem in query_stems if stem in title_stems)
    if title_hits > 0:
        score += min(20, title_hits * 6)
        if "title" not in matched_fields:
            matched_fields.append("title")

    organ = str(asset.get("organ_system") or "").strip()
    if organ and _term_overlap_strength(norm_query, query_stems, organ) in {"exact", "all_tokens"}:
        score += 10
        _add(organ.lower(), "organ_system")

    stain = str(asset.get("stain_or_modality") or "").strip()
    if stain and _term_overlap_strength(norm_query, query_stems, stain) in {"exact", "all_tokens"}:
        score += 8
        _add(stain.lower(), "stain_or_modality")

    caption_stems = set(_meaningful_tokens(normalize_phrase(asset.get("caption_label"))))
    caption_hits = sum(1 for stem in query_stems if stem in caption_stems)
    if caption_hits >= 2:
        score += min(10, caption_hits * 3)
        if "caption_label" not in matched_fields:
            matched_fields.append("caption_label")

    notes_stems = set(_meaningful_tokens(normalize_phrase(asset.get("exam_notes"))))
    notes_hits = sum(1 for stem in query_stems if stem in notes_stems)
    if notes_hits >= 2:
        score += min(8, notes_hits * 2)
        if "exam_notes" not in matched_fields:
            matched_fields.append("exam_notes")

    # Strict relevance gate: partial/generic-word overlap alone can NEVER pass.
    # Requires a strong (exact/full-token) concept or synonym match, a cleared score
    # floor, organ-system agreement when both sides are known, and genuine depiction
    # of the beat's required subject in the asset's title/caption/concepts.
    if not strong_match:
        return {
            "asset": asset,
            "eligible": False,
            "score": score,
            "rejected_reason": "no_strong_concept_match",
            "matched_terms": matched_terms,
            "matched_fields": matched_fields,
        }
    if score < min_score:
        return {
            "asset": asset,
            "eligible": False,
            "score": score,
            "rejected_reason": "below_threshold",
            "matched_terms": matched_terms,
            "matched_fields": matched_fields,
        }
    asset_organ = _detect_organ_system(str(asset.get("organ_system") or ""))
    if beat_organ_system and asset_organ and beat_organ_system != asset_organ:
        return {
            "asset": asset,
            "eligible": False,
            "score": score,
            "rejected_reason": "organ_system_mismatch",
            "matched_terms": matched_terms,
            "matched_fields": matched_fields,
        }
    required = [s for s in (required_stems or []) if s not in _GENERIC_SUBJECT_TOKENS]
    if len(required) >= 2:
        depict_text = " ".join(
            str(asset.get(field) or "")
            for field in ("title", "caption_label")
        ) + " " + " ".join(str(x) for x in (asset.get("primary_concepts") or [])) + " " + " ".join(str(x) for x in (asset.get("synonyms") or []))
        depict_stems = set(_meaningful_tokens(normalize_phrase(depict_text)))
        if len(set(required) & depict_stems) < 2 and "primary_concepts" not in matched_fields:
            return {
                "asset": asset,
                "eligible": False,
                "score": score,
                "rejected_reason": "subject_not_depicted",
                "matched_terms": matched_terms,
                "matched_fields": matched_fields,
            }

    return {
        "asset": asset,
        "eligible": True,
        "score": score,
        "matched_terms": matched_terms,
        "matched_fields": matched_fields,
    }


def _find_cued_asset(
    cue: str,
    assets: Sequence[dict[str, Any]],
    *,
    exclude_restricted: bool = True,
) -> dict[str, Any] | None:
    needle = cue.strip()
    if not needle:
        return None
    needle_lower = needle.lower()
    needle_norm = normalize_phrase(needle)
    for asset in assets:
        if asset.get("verified") is not True:
            continue
        if exclude_restricted and str(asset.get("copyright_status") or "").strip().lower() == "restricted":
            continue
        if str(asset.get("id") or "").strip().lower() == needle_lower:
            return asset
        if str(asset.get("r2_key") or "").strip().lower() == needle_lower:
            return asset
        title_norm = normalize_phrase(asset.get("title"))
        if title_norm and (title_norm == needle_norm or needle_norm in title_norm):
            return asset
    return None


def resolve_podcast_cutaways(
    turns: Sequence[dict[str, Any]],
    verified_assets: Sequence[dict[str, Any]],
    *,
    cutaway_mode: str = "verified_and_pixabay",
    default_display_mode: str = "showcase_panel",
    exclude_restricted: bool = True,
    min_score: int = 32,
    pixabay_resolver: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Resolve strict 3-tier broadcast cutaways for every podcast turn.

    Returns:
      - `cutaways`: list of scheduled cutaway dicts ready for `studio_podcast.py`
      - `used_asset_ids`: deduplicated list of verified `podcast_visual_assets.id` used
      - `decisions`: per-turn trace (`tier_1_verified`, `tier_2_pixabay`, `tier_3_studio`)
    """
    mode = normalize_cutaway_mode(cutaway_mode)
    base_display = normalize_display_mode(default_display_mode, "showcase_panel")

    if mode == "hosts_only" or not turns:
        return {
            "cutaways": [],
            "used_asset_ids": [],
            "decisions": [
                {"turn_index": t.get("index", i + 1), "tier": "tier_3_studio", "reason": "hosts_only mode"}
                for i, t in enumerate(turns)
            ],
        }

    cutaways: list[dict[str, Any]] = []
    used_asset_ids: list[str] = []
    decisions: list[dict[str, Any]] = []
    last_asset_id: str | None = None
    last_pixabay_end = -999.0

    for idx, turn in enumerate(turns):
        turn_index = int(turn.get("index") or (idx + 1))
        text = str(turn.get("text") or "").strip()
        start_sec = float(turn.get("start_sec", 0.0))
        end_sec = float(turn.get("end_sec", start_sec))
        duration = max(0.0, end_sec - start_sec)
        speaker = "host_b" if turn.get("speaker") == "host_b" else "host_a"
        cue = str(turn.get("asset_cue") or "").strip()
        turn_display = normalize_display_mode(turn.get("display_mode"), base_display)
        intent = beat_visual_intent(text, cue=cue)
        intent_summary = {
            "exact_medical_concept": intent["exact_medical_concept"],
            "organ_system": intent["organ_system"],
            "required_stems": intent["required_stems"][:6],
            "visual_mode": intent["visual_mode"],
        }

        if duration < 1.8:
            decisions.append({"turn_index": turn_index, "tier": "tier_3_studio", "reason": "turn too short for cutaway"})
            continue

        # Tier 1A: Explicit [ASSET: <uuid-or-title>] cue (strictly requires verified & non-restricted)
        chosen: dict[str, Any] | None = None
        chosen_score = 0
        chosen_reason = ""
        if cue:
            cued = _find_cued_asset(cue, verified_assets, exclude_restricted=exclude_restricted)
            if cued is not None:
                norm_q = normalize_phrase(text)
                q_stems = set(_meaningful_tokens(norm_q))
                blocked_by = next((str(neg) for neg in (cued.get("negative_tags") or []) if _negative_tag_triggered(norm_q, q_stems, neg)), None)
                if blocked_by is None:
                    chosen = cued
                    chosen_score = 100
                    chosen_reason = f"explicit asset cue: {cue}"
                else:
                    decisions.append({
                        "turn_index": turn_index,
                        "tier": "tier_3_studio",
                        "reason": f"cued asset blocked by negative_tag '{blocked_by}'",
                    })
                    continue

        # Tier 1B: Strict deterministic semantic match against verified_assets
        if chosen is None and verified_assets:
            candidates = []
            for asset in verified_assets:
                ev = evaluate_podcast_asset_match(
                    text,
                    asset,
                    verified_only=True,
                    exclude_restricted=exclude_restricted,
                    min_score=min_score,
                    beat_organ_system=intent["organ_system"],
                    required_stems=intent["required_stems"],
                )
                if ev["eligible"]:
                    candidates.append(ev)
            candidates.sort(
                key=lambda item: (
                    -int(item["score"]),
                    1 if str(item["asset"].get("id") or "") == last_asset_id else 0,
                    int(item["asset"].get("usage_count") or 0),
                    str(item["asset"].get("title") or ""),
                )
            )
            if candidates:
                best = candidates[0]
                # Avoid repeating the exact same slide on back-to-back turns unless explicitly cued.
                if str(best["asset"].get("id") or "") == last_asset_id and len(candidates) > 1:
                    best = candidates[1]
                if str(best["asset"].get("id") or "") != last_asset_id:
                    chosen = best["asset"]
                    chosen_score = int(best["score"])
                    chosen_reason = f"verified match ({chosen_score}): {', '.join(best['matched_terms'][:3])}"

        if chosen is not None:
            asset_id = str(chosen.get("id") or "")
            cut_start = round(start_sec + min(0.25, duration * 0.08), 3)
            cut_end = round(max(cut_start + 1.6, end_sec - 0.15), 3)
            cut_end = min(cut_end, round(end_sec, 3))
            caption = str(chosen.get("caption_label") or chosen.get("title") or "").strip()[:80]
            cutaways.append({
                "tier": 1,
                "source": "verified_asset",
                "asset_id": asset_id,
                "r2_key": str(chosen.get("r2_key") or ""),
                "local_path": chosen.get("local_path"),
                "title": str(chosen.get("title") or ""),
                "caption_label": caption,
                "display_mode": turn_display,
                "speaker": speaker,
                "turn_index": turn_index,
                "start": cut_start,
                "end": cut_end,
                "score": chosen_score,
            })
            if asset_id and asset_id not in used_asset_ids:
                used_asset_ids.append(asset_id)
            last_asset_id = asset_id
            decisions.append({
                "turn_index": turn_index,
                "tier": "tier_1_verified",
                "fallback_mode": "verified_asset",
                "asset_id": asset_id,
                "display_mode": turn_display,
                "score": chosen_score,
                "reason": chosen_reason,
                "intent": intent_summary,
            })
            continue

        # Tier 2: Contextual Pixabay B-Roll ONLY on broad framing/intro/transition beats
        # (NEVER substitute generic stock for specific histology/anatomy concepts!)
        if (
            mode == "verified_and_pixabay"
            and pixabay_resolver is not None
            and duration >= 3.5
            and (start_sec - last_pixabay_end) >= 12.0
            and intent["visual_mode"] == "pixabay_broad"
            and not is_specific_medical_concept(text)
        ):
            broad_query = (
                "medical laboratory" if re.search(r"\b(?:lab|laboratory|microscope)\b", text, re.I)
                else "hospital corridor" if re.search(r"\b(?:hospital|clinic|ward)\b", text, re.I)
                else "doctor consultation" if re.search(r"\b(?:doctor|physician)\b", text, re.I)
                else "medical discussion"
            )
            pix = pixabay_resolver(broad_query)
            if pix and (pix.get("local_path") or pix.get("url")):
                cut_start = round(start_sec + 0.4, 3)
                cut_len = min(5.5, max(3.0, duration - 0.7))
                cut_end = round(min(end_sec - 0.2, cut_start + cut_len), 3)
                if cut_end - cut_start >= 2.5:
                    cutaways.append({
                        "tier": 2,
                        "source": "pixabay",
                        "asset_id": None,
                        "r2_key": None,
                        "local_path": pix.get("local_path"),
                        "title": str(pix.get("title") or ""),
                        "caption_label": str(pix.get("caption_label") or "").strip()[:70],
                        "display_mode": "popup_callout",
                        "speaker": speaker,
                        "turn_index": turn_index,
                        "start": cut_start,
                        "end": cut_end,
                        "score": int(pix.get("score") or 0),
                    })
                    last_pixabay_end = cut_end
                    decisions.append({
                        "turn_index": turn_index,
                        "tier": "tier_2_pixabay",
                        "fallback_mode": "pixabay_broad",
                        "display_mode": "popup_callout",
                        "reason": f"broad framing beat contextual B-roll (query: {broad_query})",
                        "intent": intent_summary,
                    })
                    continue

        # Zero-mismatch fallback: specific concept with no cleared verified asset ->
        # programmatic Concept Callout Card (never a low-score asset, never random Pixabay).
        if mode != "hosts_only" and duration >= 3.5 and intent["visual_mode"] == "concept_card":
            concept_title, concept_bullets = _concept_card_content(text, intent)
            cut_start = round(start_sec + min(0.25, duration * 0.08), 3)
            cut_end = round(min(end_sec, max(cut_start + 1.6, end_sec - 0.15)), 3)
            if cut_end - cut_start >= 1.6:
                cutaways.append({
                    "tier": 3,
                    "source": "concept_card",
                    "asset_id": None,
                    "r2_key": None,
                    "local_path": None,
                    "title": concept_title,
                    "caption_label": concept_title,
                    "concept_title": concept_title,
                    "concept_bullets": concept_bullets,
                    "display_mode": turn_display,
                    "speaker": speaker,
                    "turn_index": turn_index,
                    "start": cut_start,
                    "end": cut_end,
                    "score": 0,
                })
                decisions.append({
                    "turn_index": turn_index,
                    "tier": "concept_card",
                    "fallback_mode": "concept_card",
                    "asset_id": None,
                    "display_mode": turn_display,
                    "score": 0,
                    "reason": "no verified asset cleared the strict gate — programmatic concept card (zero-mismatch rule)",
                    "intent": intent_summary,
                })
                continue

        # Tier 3: Live Studio Anchor (no overlay; stay on dynamic studio cameras)
        reason = (
            "specific medical concept with no verified asset — staying in live studio (no Pixabay substitution)"
            if is_specific_medical_concept(text)
            else "no strict visual match — live studio anchor"
        )
        decisions.append({"turn_index": turn_index, "tier": "tier_3_studio", "fallback_mode": "studio_only", "asset_id": None, "reason": reason, "intent": intent_summary})

    return {
        "cutaways": cutaways,
        "used_asset_ids": used_asset_ids,
        "decisions": decisions,
    }
