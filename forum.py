"""The forum side, modeled on how UnknownCheats organizes knowledge:

- One knowledge-base forum. Each thread carries a section tag (Reverse Engineering, Hardware, Development, General)
  and a typed prefix tag: Discussion, Question, Tutorial, Source, ...
- Members feed it: tag @Gloop with what you know, or use /teach. Calls are written up into it too.
- One topic, one living thread: when a topic comes up again it gets an update reply, not a new thread.
- Every post ends with a credits line (who discussed it) and the bot credit.
- One pinned index of the best threads, grouped by section.
"""
import re
from dataclasses import dataclass
from datetime import datetime

import discord

from config import CREDIT

CATEGORY = "KNOWLEDGE"
KB_FORUM = "knowledge-base"
OLD_CATEGORY = "📚 Knowledge"
HWID_CHANNEL = "hwid-checker"


@dataclass(frozen=True)
class Section:
    slug: str
    name: str
    about: str


SECTIONS = [
    Section("reverse-engineering", "Reverse Engineering", "Disassembly, debugging, binaries, protocols, anti-tamper, game internals."),
    Section("hardware", "Hardware", "Firmware, devices, identifiers, serials, drivers, HWID Checker."),
    Section("development", "Development", "C, C++, C#, Rust, assembly, kernel, and building with AI."),
    Section("general", "General", "Anything else worth keeping."),
]
# Old section slugs (first layout) -> new ones. kb.py migrates stored threads with this.
OLD_SECTIONS = {"general-reversing": "reverse-engineering", "tools-research": "reverse-engineering", "ai-reversing": "development",
                "languages": "development", "hardware-id": "hardware"}
SECTION_SLUGS = [s.slug for s in SECTIONS]

# Thread prefixes, as forum tags. Order matters only for display.
PREFIXES = {n: "" for n in ("Discussion", "Question", "Tutorial", "Information", "Source", "Release", "Contribution",
                             "Call Notes", "Solved", "Outdated")}
NOTE_PREFIXES = ["Discussion", "Tutorial", "Information", "Source", "Question", "Contribution"]  # what call notes may be filed as
FOOTER = f"-# Gloop · {CREDIT}"
MAX_TITLE = 100
MAX_MSG = 1950


def section_of(slug: str) -> Section:
    return next((s for s in SECTIONS if s.slug == slug), SECTIONS[-1])


def clean_prefix(p: str) -> str:
    p = (p or "").strip().strip("[]").title()
    return p if p in PREFIXES else "Discussion"


def thread_title(prefix: str, title: str) -> str:
    title = re.sub(r"\s+", " ", re.sub(r"[\[\]]", "", title or "Untitled")).strip()
    full = f"[{clean_prefix(prefix)}] {title}"
    return full if len(full) <= MAX_TITLE else full[: MAX_TITLE - 1] + "…"


def _bullets(items) -> str:
    return "\n".join(f"- {str(i).strip()}" for i in items or [] if str(i).strip())


def credits_line(speakers: list[str], mentions: dict[str, int], day: str, source: str = "call") -> str:
    who = [f"<@{mentions[s]}>" if s in mentions else s for s in speakers if s]
    if source != "call":
        return f"Contributed by {', '.join(who)} on {day}." if who else f"Added {day}."
    return f"Discussed by {', '.join(who)} in the {day} call." if who else f"From the {day} call."


def render_topic(topic: dict, day: str, mentions: dict[str, int] | None = None, update: bool = False) -> list[str]:
    """A topic from the call notes -> the thread body (or an update reply), split into Discord-sized messages."""
    mentions = mentions or {}
    parts = []
    if update:
        parts.append(f"## Update, {day}")
    if topic.get("summary"):
        parts.append(f"**Summary**\n{topic['summary'].strip()}")
    if topic.get("key_points"):
        parts.append(f"**Key points**\n{_bullets(topic['key_points'])}")
    for c in topic.get("code") or []:
        code = str(c.get("code") if isinstance(c, dict) else c).strip()
        if not code:
            continue
        lang = re.sub(r"[^a-z0-9+#]", "", str(c.get("lang") or "").lower()) if isinstance(c, dict) else ""
        note = str(c.get("note") or "").strip() if isinstance(c, dict) else ""
        parts.append((f"**Code** · {note}\n" if note else "**Code**\n") + f"```{lang}\n{code.replace('```', '`​``')}\n```")
    if topic.get("open_questions"):
        parts.append(f"**Open questions**\n{_bullets(topic['open_questions'])}")
    items = [f"{a.get('task')}" + (f" ({a['owner']})" if a.get("owner") else "") for a in topic.get("action_items") or [] if isinstance(a, dict) and a.get("task")]
    if items:
        parts.append(f"**Action items**\n{_bullets(items)}")
    if topic.get("resources"):
        parts.append(f"**Resources**\n{_bullets(topic['resources'])}")
    parts.append(f"**Credits**\n{credits_line(topic.get('speakers') or [], mentions, day, topic.get('source', 'call'))}\n{FOOTER}")
    return pack(parts)


def pack(parts: list[str], limit: int = MAX_MSG) -> list[str]:
    """Join sections into as few messages as fit. A section longer than one message is split on lines."""
    out, cur = [], ""
    for p in parts:
        for piece in _split_long(p, limit):
            if cur and len(cur) + 2 + len(piece) > limit:
                out.append(cur)
                cur = piece
            else:
                cur = f"{cur}\n\n{piece}" if cur else piece
    if cur:
        out.append(cur)
    return out


def _split_long(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, cur, fence = [], "", None  # fence = the opening ``` line while inside a code block
    lines = []
    for line in text.split("\n"):  # hard-cut single lines that alone don't fit
        while len(line) > limit - 40:
            lines.append(line[: limit - 40])
            line = line[limit - 40:]
        lines.append(line)
    for line in lines:
        nxt = f"{cur}\n{line}" if cur else line
        if cur and len(nxt) + 4 > limit:
            chunks.append(cur + ("\n```" if fence else ""))  # close an open code block, reopen it in the next message
            cur = (fence + "\n" if fence else "") + line
        else:
            cur = nxt
        if line.startswith("```"):
            fence = None if fence else line
    if cur:
        chunks.append(cur)
    return chunks


def plain_text(parts: list[str]) -> str:
    """Searchable text of a rendered post (for the knowledge base)."""
    return "\n\n".join(parts).replace(FOOTER, "").strip()


# ---------------- Discord side ----------------
def tag_map(forum) -> dict[str, object]:
    return {t.name: t for t in getattr(forum, "available_tags", []) or []}


def section_tag(slug: str) -> str:
    return section_of(slug).name


async def ensure_layout(guild, overwrites: dict | None = None) -> dict[str, object]:
    """Create the KNOWLEDGE category and the knowledge-base forum (section + prefix tags) if missing.
    Returns {section_slug: the forum} for every section (+ "hwid" if #hwid-checker exists). Needs Manage Channels."""
    cat = discord.utils.get(guild.categories, name=CATEGORY)
    if cat is None:
        old = discord.utils.get(guild.categories, name=OLD_CATEGORY)
        if old is not None:  # first layout: rename instead of making a second category
            await old.edit(name=CATEGORY, reason="Gloop knowledge layout")
            cat = old
        else:
            cat = await guild.create_category(CATEGORY, overwrites=overwrites or {}, reason="Gloop knowledge layout")
    wanted = [discord.ForumTag(name=n) for n in [s.name for s in SECTIONS] + list(PREFIXES)]
    kb = discord.utils.get(getattr(guild, "forum_channels", []) or [], name=KB_FORUM)
    if kb is None:
        kb = await guild.create_forum_channel(KB_FORUM, category=cat, overwrites=overwrites or {}, reason="Gloop knowledge layout",
                                              topic="The community knowledge base. Tag @Gloop with something you know, or use /teach, "
                                                    "and it is written up here with credit to you. Search with /search.")
    missing = [t for t in wanted if t.name not in tag_map(kb)]
    if missing:
        await kb.edit(available_tags=(list(getattr(kb, "available_tags", []) or []) + missing)[:20])
    out = {s.slug: kb for s in SECTIONS}
    hw = discord.utils.get(guild.text_channels, name=HWID_CHANNEL)
    if hw is not None:
        out["hwid"] = hw
    return out


async def post_thread(forum, title: str, messages: list[str], prefixes: list[str]):
    """New forum thread: first message is the post, the rest follow as replies. Returns the thread."""
    tags = [t for name, t in tag_map(forum).items() if name in prefixes][:5]
    created = await forum.create_thread(name=title, content=messages[0], applied_tags=tags,
                                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=False))
    thread = getattr(created, "thread", created)  # some versions return (thread, message)
    for extra in messages[1:]:
        await thread.send(extra, allowed_mentions=discord.AllowedMentions.none())
    return thread


async def post_update(thread, messages: list[str]):
    for m in messages:
        await thread.send(m, allowed_mentions=discord.AllowedMentions.none())
    try:
        if getattr(thread, "archived", False):
            await thread.edit(archived=False)
    except discord.DiscordException:
        pass


async def set_prefix(thread, add: str, remove: tuple[str, ...] = ()):
    forum = thread.parent
    tags = tag_map(forum)
    current = [t for t in getattr(thread, "applied_tags", []) or [] if t.name not in remove]
    if add in tags and all(t.name != add for t in current):
        current.append(tags[add])
    await thread.edit(applied_tags=current[:5])


def index_text(threads: list, guild_id: int) -> str:
    """The pinned index of the knowledge base: best threads per section."""
    lines = ["# Index", "The most useful threads in the knowledge base. Search everything with /search.", ""]
    for sec in SECTIONS:
        items = [t for t in threads if t.discord_id and t.section == sec.slug and t.prefix not in ("Question", "Outdated")]
        if items:
            lines.append(f"**{sec.name}**")
            lines += [f"- [{t.prefix}] [{t.title}](https://discord.com/channels/{guild_id}/{t.discord_id})" for t in items[:8]]
            lines.append("")
    if len(lines) == 3:
        lines.append("Nothing here yet. Tag @Gloop with something you know, or use /teach.")
    lines.append(f"-# Updated {datetime.now():%Y-%m-%d} · {CREDIT}")
    return "\n".join(lines)[:MAX_MSG]
