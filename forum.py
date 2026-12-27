"""The forum side, modeled on how UnknownCheats organizes knowledge:

- Narrow subject sections, each a Discord Forum channel under one "Knowledge" category.
- Every thread carries a typed prefix (forum tag): Discussion, Question, Tutorial, Source, ...
- One topic, one living thread: when a topic comes up again it gets an update reply, not a new thread.
- Every post ends with a credits line (who discussed it) and the bot credit.
- A pinned "Useful Threads" index per section.
"""
import re
from dataclasses import dataclass
from datetime import datetime

import discord

from config import CREDIT

CATEGORY = "📚 Knowledge"
HWID_CHANNEL = "hwid-checker"


@dataclass(frozen=True)
class Section:
    slug: str
    name: str
    about: str


SECTIONS = [
    Section("general-reversing", "General Programming & Reversing", "Reverse engineering, debugging, disassembly, binaries, file formats, protocols."),
    Section("ai-reversing", "Reverse Engineering with AI", "Using AI models and agents to read, decompile, explain and map code and binaries."),
    Section("hardware-id", "Hardware & Identification", "How hardware is identified: serials, firmware, drivers, device trees, HWID Checker."),
    Section("languages", "C, C++, C#, Rust & ASM", "Language-specific questions, snippets and sources."),
    Section("tools-research", "Tools & Research", "Tools, papers, write-ups and forum/search finds worth keeping."),
    Section("general", "General", "Anything else the group talks about."),
]
SECTION_SLUGS = [s.slug for s in SECTIONS]

# Thread prefixes, as forum tags. Order matters only for display.
PREFIXES = {
    "Discussion": "💬", "Question": "❓", "Help": "🆘", "Tutorial": "📘", "Information": "ℹ️",
    "Source": "💾", "Release": "📦", "Request": "🙋", "Call Notes": "🎙️", "Solved": "✅", "Outdated": "🕸️",
}
NOTE_PREFIXES = ["Discussion", "Tutorial", "Information", "Source", "Question"]  # what call notes may be filed as
FOOTER = f"-# 📝 Notes by Gloop · {CREDIT}"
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


def credits_line(speakers: list[str], mentions: dict[str, int], day: str) -> str:
    who = [f"<@{mentions[s]}>" if s in mentions else s for s in speakers if s]
    return f"Discussed by {', '.join(who)} in the {day} call." if who else f"From the {day} call."


def render_topic(topic: dict, day: str, mentions: dict[str, int] | None = None, update: bool = False) -> list[str]:
    """A topic from the call notes -> the thread body (or an update reply), split into Discord-sized messages."""
    mentions = mentions or {}
    parts = []
    if update:
        parts.append(f"## 🔁 Update · {day}")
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
    parts.append(f"**Credits**\n{credits_line(topic.get('speakers') or [], mentions, day)}\n{FOOTER}")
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


async def ensure_layout(guild) -> dict[str, object]:
    """Create the Knowledge category, one forum per section (with prefix tags) and #hwid-checker if missing.
    Returns {section_slug: ForumChannel, "hwid": TextChannel}. Needs Manage Channels; skips what it can't make."""
    out = {}
    cat = discord.utils.get(guild.categories, name=CATEGORY)
    if cat is None:
        cat = await guild.create_category(CATEGORY, reason="Gloop knowledge layout")
    wanted = [discord.ForumTag(name=n, emoji=e) for n, e in PREFIXES.items()]
    for s in SECTIONS:
        forum = discord.utils.get(getattr(guild, "forum_channels", []) or [], name=s.slug)
        if forum is None:
            forum = await guild.create_forum_channel(s.slug, category=cat, topic=f"{s.name}: {s.about}", reason="Gloop knowledge layout")
        missing = [t for t in wanted if t.name not in tag_map(forum)]
        if missing:
            await forum.edit(available_tags=list(getattr(forum, "available_tags", []) or []) + missing)
        out[s.slug] = forum
    hw = discord.utils.get(guild.text_channels, name=HWID_CHANNEL)
    if hw is None:
        hw = await guild.create_text_channel(HWID_CHANNEL, category=cat, topic="HWID Checker releases, and post your exports here to get them read.", reason="Gloop")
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


def index_text(section: Section, threads: list, guild_id: int) -> str:
    """The pinned 'Useful Threads' post for one section."""
    lines = [f"# 📌 Useful Threads · {section.name}", section.about, ""]
    by_prefix: dict[str, list] = {}
    for t in threads:
        if t.discord_id and t.prefix not in ("Question", "Help", "Request"):
            by_prefix.setdefault(t.prefix, []).append(t)
    for prefix in ("Tutorial", "Source", "Information", "Release", "Discussion"):
        items = by_prefix.get(prefix) or []
        if items:
            lines.append(f"**{PREFIXES.get(prefix, '')} {prefix}**")
            lines += [f"- [{t.title}](https://discord.com/channels/{guild_id}/{t.discord_id})" for t in items[:10]]
            lines.append("")
    if len(lines) == 3:
        lines.append("Nothing here yet. Talk about it in a call and Gloop will write it up.")
    lines.append(f"-# Updated {datetime.now():%Y-%m-%d} · Search everything with /search · {CREDIT}")
    return "\n".join(lines)[:MAX_MSG]
