"""Context-aware video glossary extraction and protected-term guard for ASR & NLLB translation."""

from __future__ import annotations

import re

# Curated brand/product/tech terms that must NEVER be literally translated (e.g. "Claude" -> "garras")
PROTECTED_TECH_TERMS: tuple[str, ...] = (
    "Claude Duet",
    "Claude Code",
    "Claude Team",
    "Claude Cowork",
    "Claude Enterprise",
    "Anthropic",
    "Claude",
    "OpenAI",
    "ChatGPT",
    "GPT-4o",
    "GPT-4",
    "GPT-5",
    "Gemini",
    "DeepSeek",
    "Copilot",
    "Antigravity",
    "Cursor",
    "Windsurf",
    "GitHub",
    "GitLab",
    "Docker",
    "Kubernetes",
    "TypeScript",
    "JavaScript",
    "Python",
    "Next.js",
    "Node.js",
    "React",
    "VS Code",
    "FastAPI",
    "PyTorch",
    "ONNX",
    "CTranslate2",
    "Whisper",
    "Ollama",
    "MCP",
    "API",
    "SDK",
    "CLI",
    "JSON",
    "YAML",
    "SQL",
    "HTML",
    "CSS",
    "LLM",
    "LLMs",
    "RAG",
    "OAuth",
    "YouTube",
    "WhatsApp",
    "Slack",
    "Notion",
    "Gmail",
    "Google Drive",
    "Google Docs",
    "Google Sheets",
    "Telegram",
    "Discord",
    "Windows",
    "macOS",
    "Linux",
    "iPhone",
    "Android",
)

# High-frequency EN -> ES idiomatic & AI-domain phrases that NLLB-200 mistranslates literally
EN_TO_ES_IDIOM_MAP: tuple[tuple[str, str], ...] = (
    ("prompt injection", "inyección de prompts"),
    ("prompt engineering", "ingeniería de prompts"),
    ("system prompt", "prompt del sistema"),
    ("standing rules", "reglas permanentes"),
    ("off-limits actions", "acciones prohibidas"),
    ("usage limits", "límites de uso"),
    ("starter kit", "kit inicial"),
    ("morning brief", "resumen matutino"),
    ("main thread", "hilo principal"),
    ("auto mode", "modo automático"),
    ("check-ins", "check-ins"),
    ("pull requests", "pull requests"),
    ("pull request", "pull request"),
    ("open source", "código abierto"),
    ("machine learning", "machine learning"),
    ("deep learning", "deep learning"),
    ("ai agent", "agente de IA"),
    ("ai agents", "agentes de IA"),
    ("fine-tuning", "ajuste fino"),
    ("fine tuning", "ajuste fino"),
    ("use cases", "casos de uso"),
    ("use case", "caso de uso"),
    ("workflow", "flujo de trabajo"),
    ("workflows", "flujos de trabajo"),
    ("pipeline", "pipeline"),
    ("pipelines", "pipelines"),
    ("backend", "backend"),
    ("frontend", "frontend"),
    ("framework", "framework"),
    ("frameworks", "frameworks"),
    ("dashboard", "panel"),
    ("plug-in", "plugin"),
    ("reach out", "contactarte"),
    ("off switch", "interruptor de apagado"),
)

_TITLE_PROPER_PHRASE_RE = re.compile(r"\b([A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+){0,2})\b")
_STOP_TITLE_WORDS: frozenset[str] = frozenset(
    {
        "The",
        "This",
        "That",
        "Every",
        "How",
        "Why",
        "What",
        "When",
        "Where",
        "For",
        "And",
        "But",
        "With",
        "From",
        "Your",
        "You",
        "Normal",
        "People",
        "Explained",
        "Complete",
        "Guide",
        "Tutorial",
        "Review",
        "Full",
        "Course",
        "Best",
        "Top",
        "New",
        "Free",
        "Build",
        "Using",
        "Into",
        "About",
        "Part",
        "Concept",
        "Concepts",
        "Step",
        "First",
        "Last",
        "Make",
        "Tasks",
        "Hidden",
        "Team",
        "Plans",
        "Its",
    }
)


def extract_video_context(
    title: str = "",
    tags: list[str] | None = None,
    chapters: list[dict[str, object]] | None = None,
) -> tuple[str, list[str]]:
    """Build a concise Whisper initial_prompt and protected proper-noun list from video metadata."""
    protected: list[str] = []
    seen_lower: set[str] = set()

    def _add_protected(term: str) -> None:
        cleaned = " ".join(term.split()).strip(" -–—:;,.!?\"'()[]")
        if len(cleaned) < 2:
            return
        low = cleaned.lower()
        if low in seen_lower:
            return
        words = cleaned.split()
        if all(w in _STOP_TITLE_WORDS for w in words):
            return
        seen_lower.add(low)
        protected.append(cleaned)

    # 1. Match known tech/brand terms appearing in title/tags/chapters (longest first)
    chapter_titles = [
        str(ch.get("title") or "").strip()
        for ch in (chapters or [])
        if isinstance(ch, dict) and ch.get("title")
    ]
    combined = " ".join([title] + list(tags or [])[:15] + chapter_titles[:20])
    combined_low = combined.lower()
    for known in sorted(PROTECTED_TECH_TERMS, key=len, reverse=True):
        if known.lower() in combined_low:
            _add_protected(known)

    # 2. Extract capitalized multi-word product/brand names from title (e.g. "Claude Duet")
    for m in _TITLE_PROPER_PHRASE_RE.finditer(title or ""):
        phrase = m.group(1).strip()
        words = [w for w in phrase.split() if w not in _STOP_TITLE_WORDS]
        if len(words) >= 2:
            _add_protected(" ".join(words))
        elif len(words) == 1 and len(words[0]) >= 3 and words[0].lower() in combined_low:
            # Keep single proper noun only if it looks like a distinctive product name (appears >=2x)
            if combined_low.count(words[0].lower()) >= 2:
                _add_protected(words[0])

    # 3. Also extract repeated capitalized single-word brand tokens inside multi-word terms (e.g. "Duet")
    for term in list(protected):
        parts = term.split()
        if len(parts) >= 2:
            for part in parts:
                if (
                    part
                    and part[0].isupper()
                    and part not in _STOP_TITLE_WORDS
                    and len(part) >= 4
                    and combined_low.count(part.lower()) >= 3
                ):
                    _add_protected(part)

    # 4. Build concise Whisper initial_prompt (<= 240 chars for crisp conditioning)
    prompt_bits: list[str] = []
    if title.strip():
        prompt_bits.append(title.strip().rstrip("."))
    for term in protected:
        if term not in " ".join(prompt_bits):
            prompt_bits.append(term)
    for ch_t in chapter_titles[:10]:
        short_ch = re.sub(r"^\d+\.\s*", "", ch_t).strip()
        if short_ch and len(short_ch) <= 36 and short_ch.lower() not in " ".join(prompt_bits).lower():
            prompt_bits.append(short_ch)

    prompt = ", ".join(prompt_bits)
    if len(prompt) > 240:
        prompt = prompt[:237].rsplit(",", 1)[0].strip() + "."
    return prompt, protected


def protect_terms_for_translation(
    text: str,
    source_lang: str = "en",
    target_lang: str = "es",
    extra_terms: list[str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Replace protected terms & domain idioms with NLLB-safe ZXQ0/ZXQ1 sentinel tokens."""
    if not text:
        return text, {}

    replacements: list[tuple[str, str]] = []
    if str(source_lang).lower().startswith("en") and str(target_lang).lower().startswith("es"):
        replacements.extend(EN_TO_ES_IDIOM_MAP)

    all_protected = list(PROTECTED_TECH_TERMS) + list(extra_terms or [])
    seen: set[str] = {src.lower() for src, _ in replacements}
    for term in all_protected:
        cleaned = term.strip()
        if len(cleaned) >= 2 and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            replacements.append((cleaned, cleaned))

    # Longest matches first so "Claude Duet" matches before "Claude" or "Duet"
    replacements.sort(key=lambda pair: len(pair[0]), reverse=True)

    mapping: dict[str, str] = {}
    working = text
    counter = 0
    for src_term, tgt_term in replacements:
        pattern = re.compile(rf"(?<!\w){re.escape(src_term)}(?!\w)", re.IGNORECASE)
        if pattern.search(working):
            token = f"ZXQ{counter}"
            counter += 1
            mapping[token] = tgt_term
            working = pattern.sub(token, working)
            if counter >= 18:
                break
    return working, mapping


def restore_protected_terms(text: str, mapping: dict[str, str]) -> str:
    """Restore ZXQ0/ZXQ1 sentinel tokens back to their exact protected brand/idiom text."""
    if not text or not mapping:
        return text
    restored = text
    for token in sorted(mapping.keys(), key=len, reverse=True):
        restored = re.sub(
            rf"(?<!\w){re.escape(token)}(?!\w)",
            lambda _m, val=mapping[token]: val,
            restored,
            flags=re.IGNORECASE,
        )
    return restored


def apply_spanish_post_edits(
    translated_es: str,
    source_en: str = "",
    protected_terms: list[str] | None = None,
) -> str:
    """Catch any literal NMT leaks when translating technical EN -> ES speech."""
    if not translated_es:
        return translated_es
    out = translated_es
    src_low = (source_en or "").lower()

    if "prompt injection" in src_low:
        out = re.sub(r"\binyección rápida\b", "inyección de prompts", out, flags=re.IGNORECASE)
    if "plain english" in src_low:
        out = re.sub(r"\binglés (?:sencillo|simple|claro)\b", "lenguaje sencillo", out, flags=re.IGNORECASE)
    if "claude duet" in src_low or (protected_terms and "Claude Duet" in protected_terms):
        out = re.sub(
            r"\b(?:el\s+)?(?:dúo|dueto)\s+(?:de|en|con)\s+(?:Claude|garras)\b",
            "Claude Duet",
            out,
            flags=re.IGNORECASE,
        )
    if "claude code" in src_low:
        out = re.sub(r"\bcódigo de Claude\b", "Claude Code", out, flags=re.IGNORECASE)
    if "claude team" in src_low:
        out = re.sub(r"\bequipo de (?:Claude|clavas)\b", "Claude Team", out, flags=re.IGNORECASE)

    # Smooth redundant Spanish "el" before protected multi-word product names & clean spaces
    out = re.sub(r"\baplicación clásica de Claude\b", "app normal de Claude", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    if source_en and source_en.lstrip()[:1].isupper() and out and out[0].islower():
        out = out[0].upper() + out[1:]
    return out
