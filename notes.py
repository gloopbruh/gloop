"""Call transcript -> forum topics. One call usually covers several subjects; each becomes its own thread,
or an update to an existing thread when the subject was already written up."""
import json
import logging
import re

from forum import NOTE_PREFIXES, SECTIONS, SECTION_SLUGS, clean_prefix

log = logging.getLogger("gloop-notes")

PROMPT = """You take notes for a computer science community (reverse engineering, AI-assisted reversing, hardware identification, programming, tools).
Below is the transcript of one of their voice calls. Turn it into forum threads, the way a well-run technical forum (UnknownCheats style) keeps knowledge: one subject per thread, typed with a prefix, filed in the right section, with credits.

Sections (use the slug):
{sections}

Prefixes: {prefixes}. Tutorial = someone explained how to do something step by step. Source = code was shared or written. Information = facts, findings, references. Question = asked but not answered. Discussion = everything else.

Existing threads (id: [prefix] title). If a subject continues one of these, set "continues" to its id instead of starting a new thread:
{existing}

Return ONLY a JSON object, no markdown fences:
{{"topics": [{{
  "title": "specific, searchable title, max 12 words, no prefix in it",
  "section": "one section slug",
  "prefix": "one prefix",
  "continues": null or an existing thread id,
  "summary": "2 to 4 plain sentences",
  "key_points": ["self-contained facts, findings, explanations, commands, offsets/addresses or tool names exactly as said"],
  "code": [{{"lang": "c|cpp|cs|rust|asm|python|js|bash|...", "code": "code or commands that were said or pasted", "note": "what it does"}}],
  "open_questions": ["unresolved"],
  "action_items": [{{"task": "...", "owner": "name or null"}}],
  "resources": ["tools, repos, papers, sites, threads mentioned"],
  "speakers": ["names of who contributed to this subject"]
}}]}}

Rules:
- Skip greetings, scheduling, jokes and off-topic chatter. If nothing technical was discussed, return {{"topics": []}}.
- At most {max_topics} topics. Merge small related bits into one topic.
- Never invent anything that was not said. Use empty lists when nothing fits.
- Write like a person, no em dashes.

Participants: {people}

Transcript:
{transcript}"""


def build_prompt(transcript: str, people: list[str], existing: list, max_topics: int = 8) -> str:
    return PROMPT.format(
        sections="\n".join(f"- {s.slug}: {s.name}. {s.about}" for s in SECTIONS),
        prefixes=", ".join(NOTE_PREFIXES),
        existing="\n".join(f"{t.id}: {t.label}" for t in existing) or "(none yet)",
        max_topics=max_topics, people=", ".join(people) or "unknown", transcript=transcript,
    )


def parse_topics(text: str, valid_ids: set[int] | None = None) -> list[dict]:
    """Claude's reply -> clean topic dicts. Tolerates fences and stray text; fixes bad sections/prefixes."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON object in reply")
    topics = json.loads(m.group(0)).get("topics") or []
    out = []
    lst = lambda v: [x for x in (v if isinstance(v, list) else []) if x not in (None, "", {})]
    for t in topics:
        if not isinstance(t, dict) or not str(t.get("title") or "").strip():
            continue
        cont = t.get("continues")
        try:
            cont = int(cont) if cont not in (None, "", "null") else None
        except (TypeError, ValueError):
            cont = None
        if valid_ids is not None and cont not in valid_ids:
            cont = None
        out.append({
            "title": re.sub(r"\s+", " ", str(t["title"])).strip()[:90],
            "section": t.get("section") if t.get("section") in SECTION_SLUGS else "general",
            "prefix": clean_prefix(t.get("prefix")) if clean_prefix(t.get("prefix")) in NOTE_PREFIXES else "Discussion",
            "continues": cont,
            "summary": str(t.get("summary") or "").strip(),
            "key_points": [str(x).strip() for x in lst(t.get("key_points"))],
            "code": [c for c in lst(t.get("code")) if isinstance(c, dict) and str(c.get("code") or "").strip()],
            "open_questions": [str(x).strip() for x in lst(t.get("open_questions"))],
            "action_items": [a for a in lst(t.get("action_items")) if isinstance(a, dict) and a.get("task")],
            "resources": [str(x).strip() for x in lst(t.get("resources"))],
            "speakers": [str(x).strip() for x in lst(t.get("speakers"))],
        })
    return out


def extract_topics(api_key: str, model: str, transcript: str, people: list[str], existing: list) -> list[dict]:
    """Blocking (run in an executor)."""
    if not api_key:
        return []
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    msg = client.messages.create(model=model, max_tokens=12000,
                                 messages=[{"role": "user", "content": build_prompt(transcript, people, existing)}])
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    log.info("notes: %s in / %s out tokens", msg.usage.input_tokens, msg.usage.output_tokens)
    return parse_topics(text, {t.id for t in existing})
