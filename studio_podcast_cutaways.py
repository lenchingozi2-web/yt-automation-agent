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


# Generic & conversational tokens that alone can never justify a visual match or card headline.
_GENERIC_SUBJECT_TOKENS: frozenset[str] = frozenset({
    "cell", "cells", "blood", "tissue", "level", "levels", "pathway", "patient", "body",
    "work", "works", "block", "blocks", "blocked", "effect", "effects", "drug", "drugs",
    "dose", "doses", "high", "low", "important", "also", "first", "then", "really",
    "vessel", "vessels", "protein", "enzyme", "receptor", "membrane", "acid", "organ",
    "system", "factor", "mechanism", "process", "response", "change", "rate", "time",
    "exam", "question", "trap", "student", "point", "thing", "way", "part", "type",
    "wait", "pause", "always", "alway", "felt", "feel", "backwards", "backward",
    "completely", "harder", "bigger", "smaller", "better", "worse", "think", "thought",
    "know", "mean", "literally", "basically", "actually", "totally", "honestly",
    "seriously", "look", "listen", "remember", "never", "every", "single", "year",
    "wild", "crazy", "weird", "shouldn", "doesn", "didn", "won", "can", "could",
    "would", "might", "going", "want", "need", "right", "exact", "exactly", "click",
})

_ORGAN_SYSTEM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pharmacology": (
        "aspirin", "ibuprofen", "nsaid", "inhibitor", "antagonist", "agonist",
        "pharmacology", "cyclooxygenase", "cox 1", "cox 2", "cox1", "cox2",
        "thromboxane", "txa2", "prostacyclin", "pgi2", "antiplatelet", "acetyl",
        "salicyl", "acetylation", "irreversible", "reversible", "bioavailability",
        "half life", "pharmacokinetic", "pharmacodynamic", "enzyme inhibitor",
        "low dose", "baby aspirin", "high dose",
    ),
    "biochemistry": (
        "glycolysis", "krebs", "citric acid", "oxidative phosphorylation", "atp",
        "nadh", "michaelis", "enzyme kinetics", "allosteric", "gluconeogenesis",
        "urea cycle", "beta oxidation", "pentose phosphate",
    ),
    "cardiovascular": (
        "platelet", "cardiac", "coronary", "artery", "arterial", "endothelial",
        "endothelium", "myocardial", "heart failure", "hypertension", "atherosclerosis",
        "mitral", "tricuspid", "aortic", "ventricle", "atrium", "thrombus", "clot",
    ),
    "respiratory": ("alveol", "bronchi", "trachea", "pneumonia", "surfactant", "airway", "ventilation", "hypoxia", "cilia", "goblet"),
    "renal": ("kidney", "renal", "nephron", "glomerul", "tubule", "loop of henle", "bowman", "podocyte"),
    "hepatic_gastrointestinal": (
        "liver", "hepatoc", "gastric", "intestinal", "bowel", "pancreatic", "portal",
        "peyer", "m cell", "esophagus", "oesophagus", "duodenum", "jejunum", "ileum",
        "colon", "villi", "mucosa", "crypt",
    ),
    "endocrine": ("insulin", "thyroid", "adrenal", "diabetes", "hormone", "glucose", "pituitary", "cortisol"),
    "nervous": ("neuron", "synap", "brain", "cranial", "spinal", "myelin", "schwann", "axon", "dendrite"),
    "hematology": ("anemia", "anemic", "hemoglobin", "haemoglobin", "leukocyt", "leucocyt", "thrombocytopenia", "erythrocyte"),
}

_BROAD_BEAT_RE = re.compile(
    r"\b(?:welcome|in this (?:episode|lesson|video)|let'?s (?:start|begin|explore|unpack)|"
    r"today we|in summary|to recap|wrap(?:ping)? up|next episode|coming up)\b",
    re.IGNORECASE,
)

# Mechanism / exam-teaching verbs & signals that warrant a distilled editorial graphic
_MECHANISM_SIGNAL_RE = re.compile(
    r"\b(?:irreversibl\w*|reversibl\w*|inhibit\w*|acetylat\w*|blocks?|prevents?|synthesiz\w*|"
    r"synthes[ie]s\w*|nucleu\w*|enucleat\w*|cannot\s+make|regenerat\w*|recovers?|"
    r"cox[\s-]?[12]|cyclooxygenase|thromboxane|txa2|prostacyclin|pgi2|"
    r"platelet\w*|endotheli\w*|vasoconstrict\w*|vasodilat\w*|aggregat\w*|"
    r"versus|vs\.?|whereas|unlike|compared\s+to|contrast|"
    r"causes?|leads?\s+to|results?\s+in|converts?|activates?|suppresses?|"
    r"receptor|enzyme|pathway|cascade|feedback|threshold|half[\s-]?life|"
    r"high[\s-]?dose|low[\s-]?dose|75\s*mg|81\s*mg|325\s*mg|7\s*(?:to|[-–])\s*10\s*days?|"
    r"epithelium|glomerul\w*|podocyt\w*|nephron|mitral\s+valve|chordae|papillary|"
    r"stratified\s+squamous|pseudostratified|basement\s+membrane)\b",
    re.IGNORECASE,
)

_BANTER_FILLER_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|mhm|mm-?hmm|uh-?huh|right|exactly|totally|wait|pause|hold on|"
    r"oh+|whoa|wow|nah|no way|seriously|really|okay|ok|alright|well|so|hey|welcome|haha|lol)\b",
    re.IGNORECASE,
)

_CONVERSATIONAL_CARD_REJECT_RE = re.compile(
    r"(?:\bHOST[_\s-]?[AB]\b|\bHost[\s-][AB]\b|\[\s*(?:interrupt|backchannel|overlap|pause|laughs?)\s*\]|"
    r"^(?:yes|yeah|mhm|wait|pause|hold\s+on|right|exactly|oh+|wow|okay|so|well|hey|listen|look)\b|"
    r"\b(?:i\s+literally|you\s+know|let's\s+talk|i\s+got\s+burned|wait,\s*pause|hold\s+on|felt\s+completely)\b)",
    re.IGNORECASE,
)


def _detect_organ_system(text: str) -> str | None:
    lowered = f" {normalize_phrase(text)} "
    best: tuple[str, int] | None = None
    for system, keywords in _ORGAN_SYSTEM_KEYWORDS.items():
        hits = sum(1 for kw in keywords if f" {kw}" in lowered or kw in lowered)
        if hits and (best is None or hits > best[1]):
            best = (system, hits)
    return best[0] if best else None


def _is_banter_or_question_beat(text: str, required_stems: Sequence[str]) -> bool:
    """Return True when a turn is banter, a reaction, greeting, or question (must stay studio_only)."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return True
    words = clean.split()
    specific_med = is_specific_medical_concept(clean)
    # Short volleys, reactions, and backchannels NEVER get cards.
    if len(words) < (8 if specific_med else 12):
        return True
    # Conversational interruptions ending in a question are ALWAYS banter/questions (studio_only).
    if _BANTER_FILLER_RE.match(clean) and clean.endswith("?"):
        return True
    # Pure question beats without a substantive non-conversational declarative teaching sentence stay on studio hosts.
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    declarative = [
        s for s in sentences
        if not s.endswith("?")
        and len(s.split()) >= 7
        and not _BANTER_FILLER_RE.match(s)
        and not re.search(r"\b(?:i|i'm|me|my|you|your)\b", s, re.IGNORECASE)
    ]
    if clean.endswith("?") and not declarative:
        return True
    # Must contain concrete medical teaching mechanism or specific anatomy/pathology concepts.
    has_mech = bool(_MECHANISM_SIGNAL_RE.search(clean)) or specific_med
    if not has_mech or len(required_stems) < 2:
        return True
    if not declarative and len(words) < 18:
        return True
    return False


def beat_visual_intent(text: str, *, cue: str = "") -> dict[str, Any]:
    """Derive explicit per-beat visual intent: concept, organ system, required subject, mode."""
    norm = normalize_phrase(text)
    stems = _meaningful_tokens(norm)
    required = [s for s in stems if s not in _GENERIC_SUBJECT_TOKENS]
    specific_med = is_specific_medical_concept(text)
    organ = _detect_organ_system(text)
    # Broad framing beats (welcome/intro/summary) may use Pixabay B-roll — NEVER on
    # specific clinical mechanisms or anatomy/histology concepts.
    broad = bool(_BROAD_BEAT_RE.search(text or "")) and not specific_med and not _MECHANISM_SIGNAL_RE.search(text or "")
    banter = _is_banter_or_question_beat(text, required)
    if cue.strip():
        visual_mode = "verified_asset"
        concept = cue.strip()
    elif broad:
        visual_mode = "pixabay_broad"
        concept = ""
    elif not banter and (specific_med or _MECHANISM_SIGNAL_RE.search(text or "")):
        visual_mode = "concept_card"
        concept = " ".join(required[:4])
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
        "is_specific_medical": specific_med or bool(_MECHANISM_SIGNAL_RE.search(text or "")),
        "is_banter": banter,
    }


def validate_editorial_card(card: dict[str, Any] | None) -> bool:
    """Hard editorial quality gate: zero speaker tags, zero raw transcript filler, crisp medical brevity."""
    if not isinstance(card, dict) or card.get("show_card") is False:
        return False
    title = str(card.get("concept_title") or card.get("title") or "").strip()
    if not title or len(title.split()) > 6 or _CONVERSATIONAL_CARD_REJECT_RE.search(title) or "?" in title:
        return False

    layout = str(card.get("concept_layout") or card.get("layout") or "bullets").strip().lower()
    if layout == "comparison":
        left = card.get("concept_left") or {}
        right = card.get("concept_right") or {}
        l_pts = [str(x).strip() for x in (left.get("points") or []) if str(x).strip()]
        r_pts = [str(x).strip() for x in (right.get("points") or []) if str(x).strip()]
        if not left.get("header") or not right.get("header") or not l_pts or not r_pts:
            return False
        all_items = [str(left.get("header")), str(right.get("header")), *l_pts, *r_pts]
    elif layout == "pathway":
        steps = [str(x).strip() for x in (card.get("concept_steps") or []) if str(x).strip()]
        if len(steps) < 2 or len(steps) > 4:
            return False
        all_items = steps
    else:
        bullets = [str(x).strip() for x in (card.get("concept_bullets") or []) if str(x).strip()]
        if not bullets or len(bullets) > 3:
            return False
        all_items = bullets

    for item in all_items:
        if not item or len(item.split()) > 10 or "?" in item:
            return False
        if _CONVERSATIONAL_CARD_REJECT_RE.search(item):
            return False
        if _BANTER_FILLER_RE.match(item) and len(item.split()) <= 3:
            return False
    return True


def _distill_editorial_card_deterministic(text: str, intent: dict[str, Any]) -> dict[str, Any] | None:
    """Build a crisp structured editorial graphic (comparison / pathway / bullets) without raw dialogue."""
    from studio_podcast_engine import sanitize_spoken_text

    clean = sanitize_spoken_text(text)
    if not clean or intent.get("is_banter"):
        return None
    low = clean.lower()

    # 1. Domain-aware high-yield structured contrasts & pathways (crisp broadcast editorial quality)
    # Aspirin / COX-1 / Platelet vs Endothelium contrast
    if ("platelet" in low and ("endotheli" in low or "vessel" in low)) and any(
        k in low for k in ("nucleu", "recov", "hours", "days", "prostacyclin", "pgi2", "txa2", "thromboxane", "cox")
    ):
        return {
            "concept_layout": "comparison",
            "concept_kicker": "EXAM CONTRAST",
            "concept_title": "Platelet vs Endothelium Recovery",
            "concept_left": {
                "header": "Platelets (No Nucleus)",
                "points": ["Cannot synthesize new COX-1", "TXA2 blocked 7-10 days"],
            },
            "concept_right": {
                "header": "Endothelium (Has Nucleus)",
                "points": ["Transcribes fresh COX-1/2", "PGI2 recovers in hours"],
            },
            "concept_bullets": ["Platelets lack nucleus: blocked 7-10 days", "Endothelium regenerates COX in hours"],
        }

    # Low-dose vs High-dose Aspirin contrast
    if "aspirin" in low and any(k in low for k in ("low dose", "low-dose", "baby aspirin", "75", "81")) and any(
        k in low for k in ("high dose", "high-dose", "prostacyclin", "pgi2", "both", "anti-inflammatory")
    ):
        return {
            "concept_layout": "comparison",
            "concept_kicker": "DOSE SELECTIVITY",
            "concept_title": "Low-Dose vs High-Dose Aspirin",
            "concept_left": {
                "header": "Low Dose (75-81 mg)",
                "points": ["Selectively blocks platelet TXA2", "Spares endothelial PGI2"],
            },
            "concept_right": {
                "header": "High Dose (>325 mg)",
                "points": ["Inhibits both TXA2 and PGI2", "Loses antithrombotic balance"],
            },
            "concept_bullets": ["75-81 mg spares vessel PGI2", "High doses suppress both pathways"],
        }

    # Platelets lacking a nucleus -> 7-10 day block
    if "platelet" in low and "nucleu" in low and ("7" in low or "10" in low or "lifespan" in low or "new enzyme" in low):
        return {
            "concept_layout": "pathway",
            "concept_kicker": "PLATELET BIOLOGY",
            "concept_title": "Anucleate Platelet Block",
            "concept_steps": ["No Nucleus in Platelets", "Zero New COX-1 Synthesis", "Inhibited 7-10 Days"],
            "concept_bullets": ["Platelets lack nuclear DNA", "Blocked until new platelets form"],
        }

    # Endothelium having a nucleus -> recovers prostacyclin in hours
    if "endotheli" in low and "nucleu" in low and any(k in low for k in ("hour", "recov", "transcrib", "fresh", "prostacyclin", "pgi2")):
        return {
            "concept_layout": "pathway",
            "concept_kicker": "ENDOTHELIAL RECOVERY",
            "concept_title": "Nucleated Vessel Recovery",
            "concept_steps": ["Endothelium Has Nucleus", "Transcribes Fresh COX-1/2", "Restores PGI2 in Hours"],
            "concept_bullets": ["Endothelial cells regenerate COX rapidly", "Vascular PGI2 protection resumes"],
        }

    # Aspirin irreversible COX-1 / TXA2 pathway
    if any(k in low for k in ("aspirin", "salicyl")) and any(k in low for k in ("cox-1", "cox 1", "cyclooxygenase", "irreversibl", "acetylat", "txa2", "thromboxane")):
        steps = ["Low-Dose Aspirin", "Irreversible COX-1 Acetylation", "No Platelet TXA2"]
        if "aggregat" in low or "clot" in low:
            steps = ["Aspirin 75-81 mg", "Irreversible COX-1 Block", "Decreased TXA2 Clotting"]
        return {
            "concept_layout": "pathway",
            "concept_kicker": "MECHANISM PATHWAY",
            "concept_title": "Aspirin COX-1 Mechanism",
            "concept_steps": steps,
            "concept_bullets": ["Irreversibly acetylates COX-1 serine", "Halts platelet TXA2 synthesis"],
        }

    # TXA2 vs PGI2 balance
    if ("thromboxane" in low or "txa2" in low) and ("prostacyclin" in low or "pgi2" in low):
        return {
            "concept_layout": "comparison",
            "concept_kicker": "VASCULAR BALANCE",
            "concept_title": "TXA2 vs Prostacyclin (PGI2)",
            "concept_left": {
                "header": "Thromboxane A2 (TXA2)",
                "points": ["Made by platelets via COX-1", "Drives aggregation + vasoconstriction"],
            },
            "concept_right": {
                "header": "Prostacyclin (PGI2)",
                "points": ["Made by vascular endothelium", "Inhibits clotting + vasodilates"],
            },
            "concept_bullets": ["TXA2 promotes platelet aggregation", "PGI2 protects vessel patency"],
        }

    # Stratified squamous vs Pseudostratified / Histology contrasts
    if "stratified squamous" in low and ("esophag" in low or "oesophag" in low or "trachea" in low or "respiratory" in low):
        return {
            "concept_layout": "comparison",
            "concept_kicker": "HISTOLOGY CONTRAST",
            "concept_title": "Esophagus vs Trachea Lining",
            "concept_left": {
                "header": "Esophagus",
                "points": ["Non-keratinized stratified squamous", "Protects against friction"],
            },
            "concept_right": {
                "header": "Trachea",
                "points": ["Pseudostratified ciliated columnar", "Goblet cells + mucociliary clearance"],
            },
            "concept_bullets": ["Esophagus: non-keratinized stratified squamous", "Trachea: pseudostratified ciliated columnar"],
        }

    # Renal glomerulus / Bowman's capsule / podocytes
    if any(k in low for k in ("glomerul", "podocyte", "bowman")):
        return {
            "concept_layout": "pathway",
            "concept_kicker": "RENAL FILTRATION",
            "concept_title": "Glomerular Filtration Barrier",
            "concept_steps": ["Fenestrated Endothelium", "Glomerular Basement Membrane", "Podocyte Slit Diaphragm"],
            "concept_bullets": ["PAS highlights glomerular basement membrane", "Podocyte foot processes form slit diaphragms"],
        }

    # Mitral valve / chordae tendineae
    if "mitral valve" in low or ("chordae" in low and "papillary" in low):
        return {
            "concept_layout": "pathway",
            "concept_kicker": "CARDIAC ANATOMY",
            "concept_title": "Mitral Valve Apparatus",
            "concept_steps": ["Papillary Muscles Contract", "Chordae Tendineae Tense", "Prevents Leaflet Prolapse"],
            "concept_bullets": ["Bicuspid valve guards left AV orifice", "Chordae anchor cusps during systole"],
        }

    # 2. General structured medical extraction (NEVER raw spoken dialogue!)
    # Extract crisp noun-phrase medical concepts from substantive terms only.
    stems = [str(s) for s in (intent.get("required_stems") or []) if len(str(s)) >= 4 and str(s) not in _GENERIC_SUBJECT_TOKENS]
    if len(stems) < 2:
        return None

    # Build concise 2-4 word title from top domain terms
    title_words = [w.upper() if w in {"cox", "txa2", "pgi2", "atp", "pas", "dna", "rna", "nsaid", "ace"} else w.title() for w in stems[:3]]
    title = " ".join(title_words)[:42]

    # Distill crisp <=7-word medical facts by stripping conversational clauses & pronouns
    bullets: list[str] = []
    for raw_clause in re.split(r"[.!?;—–]+", clean):
        clause = re.sub(r"\s+", " ", raw_clause).strip()
        if not clause or "?" in clause:
            continue
        # Strip leading conversational fillers repeatedly
        clause = re.sub(
            r"^(?:and|but|so|because|that's why|which means|remember|notice|look at|compare that to|next|finally|"
            r"yes|yeah|right|exactly|wait|pause|hold on|basically|literally|actually|well)\b[\s,:-]*",
            "",
            clause,
            flags=re.IGNORECASE,
        ).strip()
        if not clause or re.search(r"\b(?:i|i'm|i've|we|we're|you|you're|your|my|our)\b", clause, re.IGNORECASE):
            continue
        words = clause.split()
        if 3 <= len(words) <= 6 and (_MECHANISM_SIGNAL_RE.search(clause) or is_specific_medical_concept(clause)):
            formatted = clause[0].upper() + clause[1:]
            if formatted not in bullets:
                bullets.append(formatted)
        elif len(words) > 6 and (_MECHANISM_SIGNAL_RE.search(clause) or is_specific_medical_concept(clause)):
            shortened = " ".join(words[:6]).rstrip(",;:-")
            formatted = shortened[0].upper() + shortened[1:]
            if formatted not in bullets:
                bullets.append(formatted)
        if len(bullets) >= 3:
            break

    if not bullets:
        return None

    card = {
        "concept_layout": "bullets",
        "concept_kicker": "HIGH-YIELD MECHANISM",
        "concept_title": title,
        "concept_bullets": bullets,
    }
    return card if validate_editorial_card(card) else None


def distill_cards_with_llm(beats: Sequence[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Batch-distill candidate mechanism beats into minimalist broadcast graphics in ONE fast LLM call.

    Uses GEMINI_API_KEY or GROQ_API_KEY when present; silently returns {} if unavailable so
    offline/CI runs remain fast and deterministic. Never logs API keys.
    """
    import json as _json
    import os as _os
    import urllib.request as _urlreq

    if not beats:
        return {}
    gemini_key = _os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = _os.getenv("GROQ_API_KEY", "").strip()
    if not gemini_key and not groq_key:
        return {}

    payload_items = [
        {"turn_index": int(b["turn_index"]), "text": str(b["text"])[:450]}
        for b in beats[:18]
    ]
    system_prompt = (
        "You are a broadcast medical graphics director. For each podcast beat, decide whether it teaches "
        "a concrete medical mechanism, pathway, or exam contrast. Banter, greetings, questions, reactions, "
        "or short comments MUST return show_card: false. For genuine teaching beats, distill the concept "
        "into a minimalist broadcast graphic (NEVER copy conversational sentences, filler words, or pronouns). "
        "Return ONLY valid JSON: {\"cards\": [{\"turn_index\": int, \"show_card\": bool, "
        "\"concept_layout\": \"comparison\"|\"pathway\"|\"bullets\", \"concept_kicker\": \"2-3 WORDS\", "
        "\"concept_title\": \"2-4 word crisp medical header\", "
        "\"concept_left\": {\"header\": \"...\", \"points\": [\"<=7 words\", \"<=7 words\"]}, "
        "\"concept_right\": {\"header\": \"...\", \"points\": [\"<=7 words\", \"<=7 words\"]}, "
        "\"concept_steps\": [\"<=4 words\", \"<=4 words\", \"<=4 words\"], "
        "\"concept_bullets\": [\"<=7 words\", \"<=7 words\"]}]}"
    )
    user_prompt = _json.dumps({"beats": payload_items}, ensure_ascii=False)
    raw_text = ""

    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}"
            req = _urlreq.Request(
                url,
                data=_json.dumps({
                    "contents": [{"role": "user", "parts": [{"text": system_prompt + "\n\n" + user_prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _urlreq.urlopen(req, timeout=20) as resp:
                body = _json.loads(resp.read().decode("utf-8"))
            raw_text = str(body.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text") or "")
        except Exception:
            raw_text = ""

    if not raw_text and groq_key:
        try:
            req = _urlreq.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=_json.dumps({
                    "model": "llama-3.3-70b-versatile",
                    "response_format": {"type": "json_object"},
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {groq_key}"},
                method="POST",
            )
            with _urlreq.urlopen(req, timeout=20) as resp:
                body = _json.loads(resp.read().decode("utf-8"))
            raw_text = str(body.get("choices", [{}])[0].get("message", {}).get("content") or "")
        except Exception:
            raw_text = ""

    if not raw_text:
        return {}
    try:
        parsed = _json.loads(raw_text)
        cards = parsed.get("cards") if isinstance(parsed, dict) else []
        out: dict[int, dict[str, Any]] = {}
        for item in cards or []:
            if isinstance(item, dict) and item.get("turn_index") is not None:
                out[int(item["turn_index"])] = item
        return out
    except Exception:
        return {}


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
    raw_words = [w for w in term.split(" ") if w]
    # Single-letter medical qualifiers (e.g. "M cells", "T cells", "B cells", "A band") MUST match
    # as an exact phrase — never drop the single letter and match on generic "cell" alone!
    if any(len(w) == 1 for w in raw_words):
        return "none"
    tokens = _meaningful_tokens(term)
    if not tokens:
        return "none"
    # A single generic word ("cell", "blood", "tissue", "vessel") can NEVER qualify as a match.
    if all(tok in _GENERIC_SUBJECT_TOKENS for tok in tokens):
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
    asset_organ = _detect_organ_system(
        " ".join(str(asset.get(f) or "") for f in ("organ_system", "title", "caption_label"))
    )
    if beat_organ_system and asset_organ and beat_organ_system != asset_organ:
        # Allow tightly coupled pharmacology <-> cardiovascular drug-target slides only when
        # the asset explicitly depicts the drug/pathway concepts, never unrelated anatomy/histology.
        coupled = {beat_organ_system, asset_organ} == {"pharmacology", "cardiovascular"}
        if not coupled or str(asset.get("category") or "") == "histology_slide":
            return {
                "asset": asset,
                "eligible": False,
                "score": score,
                "rejected_reason": "organ_system_mismatch",
                "matched_terms": matched_terms,
                "matched_fields": matched_fields,
            }
    # Never show a histology/anatomy slide on a pure pharmacology/biochemistry beat unless the
    # slide explicitly depicts the exact drug/pathway concept in its primary concepts.
    if beat_organ_system in {"pharmacology", "biochemistry"} and str(asset.get("category") or "") in {"histology_slide", "anatomy_model"}:
        if "primary_concepts" not in matched_fields or score < 55:
            return {
                "asset": asset,
                "eligible": False,
                "score": score,
                "rejected_reason": "domain_category_mismatch",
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
    min_score: int = 38,
    pixabay_resolver: Callable[[str], dict[str, Any] | None] | None = None,
    editorial_distiller: Callable[[Sequence[dict[str, Any]]], dict[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Resolve strict 3-tier broadcast cutaways for every podcast turn.

    Returns:
      - `cutaways`: list of scheduled cutaway dicts ready for `studio_podcast.py`
      - `used_asset_ids`: deduplicated list of verified `podcast_visual_assets.id` used
      - `decisions`: per-turn trace (`tier_1_verified`, `tier_2_pixabay`, `concept_card`, `tier_3_studio`)
    """
    mode = normalize_cutaway_mode(cutaway_mode)
    base_display = normalize_display_mode(default_display_mode, "showcase_panel")

    if mode == "hosts_only" or not turns:
        return {
            "cutaways": [],
            "used_asset_ids": [],
            "decisions": [
                {"turn_index": t.get("index", i + 1), "tier": "tier_3_studio", "fallback_mode": "studio_only", "reason": "hosts_only mode"}
                for i, t in enumerate(turns)
            ],
        }

    # Optional single batched LLM pass to distill true mechanism beats into sleek editorial cards.
    llm_cards_by_turn: dict[int, dict[str, Any]] = {}
    if editorial_distiller is not None:
        candidate_beats = []
        for idx, t in enumerate(turns):
            t_idx = int(t.get("index") or (idx + 1))
            t_text = str(t.get("text") or "").strip()
            t_dur = max(0.0, float(t.get("end_sec", 0.0)) - float(t.get("start_sec", 0.0)))
            t_intent = beat_visual_intent(t_text, cue=str(t.get("asset_cue") or "").strip())
            if t_dur >= 3.0 and t_intent["visual_mode"] == "concept_card":
                candidate_beats.append({"turn_index": t_idx, "text": t_text})
        if candidate_beats:
            try:
                llm_cards_by_turn = editorial_distiller(candidate_beats) or {}
            except Exception:
                llm_cards_by_turn = {}

    cutaways: list[dict[str, Any]] = []
    used_asset_ids: list[str] = []
    decisions: list[dict[str, Any]] = []
    last_asset_id: str | None = None
    last_card_title: str | None = None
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
            decisions.append({
                "turn_index": turn_index,
                "tier": "tier_3_studio",
                "fallback_mode": "studio_only",
                "asset_id": None,
                "reason": "turn too short for cutaway — staying cleanly on studio_only",
                "intent": intent_summary,
            })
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

        # Minimalist Editorial Concept Callout Card ONLY on genuine mechanism/exam beats
        # (NEVER raw transcript text; banter, reactions & questions stay cleanly on studio_only).
        if mode != "hosts_only" and duration >= 3.0 and intent["visual_mode"] == "concept_card":
            llm_candidate = llm_cards_by_turn.get(turn_index)
            card: dict[str, Any] | None = None
            if llm_candidate is not None:
                if llm_candidate.get("show_card") is False:
                    card = None
                elif validate_editorial_card(llm_candidate):
                    card = llm_candidate
                else:
                    card = _distill_editorial_card_deterministic(text, intent)
            else:
                card = _distill_editorial_card_deterministic(text, intent)

            if card is not None and validate_editorial_card(card):
                concept_title = str(card.get("concept_title") or card.get("title") or "").strip()[:52]
                # Don't repeat the exact same concept card on consecutive turns.
                if concept_title and concept_title != last_card_title:
                    cut_start = round(start_sec + min(0.25, duration * 0.08), 3)
                    cut_end = round(min(end_sec, max(cut_start + 1.8, end_sec - 0.15)), 3)
                    if cut_end - cut_start >= 1.8:
                        card_layout = str(card.get("concept_layout") or "bullets").strip().lower()
                        # Route 2-column comparisons to the large 58% Broadcast Speaker + Slide
                        # layout (zero co-host behind it, big phone-readable typography); keep
                        # concise bullets / 3-step pathways in the minimalist upper-center strip.
                        if card_layout == "comparison":
                            card_display = "showcase_panel"
                        else:
                            card_display = "popup_callout" if turn_display == "showcase_panel" else turn_display
                        cutaways.append({
                            "tier": 3,
                            "source": "concept_card",
                            "asset_id": None,
                            "r2_key": None,
                            "local_path": None,
                            "title": concept_title,
                            "caption_label": concept_title,
                            "concept_layout": card_layout,
                            "concept_title": concept_title,
                            "concept_left": card.get("concept_left"),
                            "concept_right": card.get("concept_right"),
                            "concept_steps": card.get("concept_steps"),
                            "concept_bullets": list(card.get("concept_bullets") or []),
                            "display_mode": card_display,
                            "speaker": speaker,
                            "turn_index": turn_index,
                            "start": cut_start,
                            "end": cut_end,
                            "score": 0,
                        })
                        last_card_title = concept_title
                        decisions.append({
                            "turn_index": turn_index,
                            "tier": "concept_card",
                            "fallback_mode": "concept_card",
                            "asset_id": None,
                            "display_mode": card_display,
                            "card_title": concept_title,
                            "card_layout": str(card.get("concept_layout") or "bullets"),
                            "card_bullets": list(card.get("concept_bullets") or []),
                            "card_steps": list(card.get("concept_steps") or []),
                            "score": 0,
                            "reason": f"distilled editorial {card.get('concept_layout') or 'bullets'} graphic: {concept_title}",
                            "intent": intent_summary,
                        })
                        continue

        # Tier 3: Live Studio Anchor (no overlay; stay cleanly in the unified dark 2-host studio)
        reason = (
            "banter/reaction/question beat — staying cleanly on studio_only"
            if intent.get("is_banter")
            else "no verified asset or distilled card — live studio anchor"
        )
        decisions.append({"turn_index": turn_index, "tier": "tier_3_studio", "fallback_mode": "studio_only", "asset_id": None, "reason": reason, "intent": intent_summary})

    return {
        "cutaways": cutaways,
        "used_asset_ids": used_asset_ids,
        "decisions": decisions,
    }
