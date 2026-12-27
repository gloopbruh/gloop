"""Library = the knowledge base (kb.py) + the Discord forums (forum.py), kept in sync.
Everything that writes knowledge goes through here: call notes, @Gloop "post this as a tutorial", member threads."""
import asyncio
import logging
from datetime import datetime

import discord

import forum
from kb import KB

log = logging.getLogger("gloop-library")


class Library:
    def __init__(self, kb: KB, guild_id: int):
        self.kb, self.guild_id = kb, guild_id
        self.forums: dict[str, object] = {}   # section slug -> ForumChannel (filled by bot.on_ready)
        self.hwid_channel = None
        self._index_lock = asyncio.Lock()

    def attach(self, layout: dict):
        self.hwid_channel = layout.pop("hwid", None)
        self.forums = layout

    def link(self, discord_id: int) -> str:
        return f"https://discord.com/channels/{self.guild_id}/{discord_id}"

    async def write_topic(self, topic: dict, mentions: dict[str, int] | None = None, day: str | None = None,
                          extra_prefixes: tuple[str, ...] = ("Call Notes",), author: str = "Gloop") -> str:
        """Post one topic: a new thread in its section, or an update reply on the thread it continues. Returns the link."""
        day = day or datetime.now().strftime("%Y-%m-%d")
        speakers = ", ".join(topic.get("speakers") or [])
        existing = self.kb.get(topic["continues"]) if topic.get("continues") else None
        if existing and existing.discord_id:
            msgs = forum.render_topic(topic, day, mentions, update=True)
            thread = await self._thread(existing.discord_id)
            if thread is not None:
                await forum.post_update(thread, msgs)
                self.kb.append(existing.id, forum.plain_text(msgs), speakers)
                await self.refresh_index()
                return self.link(existing.discord_id)
        msgs = forum.render_topic(topic, day, mentions)
        title = forum.thread_title(topic["prefix"], topic["title"])
        rec = self.kb.add(topic["section"], topic["prefix"], topic["title"], topic.get("summary") or "",
                          forum.plain_text(msgs), speakers, author=author)
        target = self.forums.get(topic["section"]) or self.forums.get("general")
        if target is None:
            log.warning("no forum for %s; saved to the knowledge base only", topic["section"])
            return f"(saved locally as #{rec.id}; forum channels aren't set up)"
        thread = await forum.post_thread(target, title, msgs, [forum.section_tag(topic["section"]), topic["prefix"], *extra_prefixes])
        self.kb.set_discord_id(rec.id, thread.id)
        await self.refresh_index()
        return self.link(thread.id)

    async def _thread(self, discord_id: int):
        for f in self.forums.values():
            t = getattr(f, "get_thread", lambda _i: None)(discord_id)
            if t is not None:
                return t
        try:
            return await next(iter(self.forums.values())).guild.fetch_channel(discord_id)
        except Exception:
            return None

    async def refresh_index(self, section: str | None = None):
        """Create or edit the one pinned index post of the knowledge base (forums allow one pinned post)."""
        f = next(iter(self.forums.values()), None)
        if f is None:
            return
        async with self._index_lock:
            text = forum.index_text(self.kb.recent(300) if hasattr(self.kb, "recent") else [], self.guild_id)
            key = "index:kb"
            tid = int(self.kb.get_meta(key, "0") or 0)
            try:
                thread = await self._thread(tid) if tid else None
                if thread is not None:
                    starter = await thread.fetch_message(thread.id)
                    await starter.edit(content=text)
                    return
                created = await f.create_thread(name="Index", content=text, allowed_mentions=discord.AllowedMentions.none())
                thread = getattr(created, "thread", created)
                self.kb.set_meta(key, str(thread.id))
                try:
                    await thread.edit(pinned=True)
                except discord.DiscordException:
                    pass
            except Exception as e:
                log.warning("index: %s", e)

    async def republish(self, t) -> bool:
        """Re-post a stored thread into the knowledge-base forum (used when an old layout forum is removed)."""
        f = self.forums.get(t.section) or next(iter(self.forums.values()), None)
        if f is None:
            return False
        msgs = forum.pack([t.body.strip() or t.summary or t.title, forum.FOOTER])
        thread = await forum.post_thread(f, forum.thread_title(t.prefix, t.title), msgs, [forum.section_tag(t.section), t.prefix])
        self.kb.set_discord_id(t.id, thread.id)
        return True

    def search_text(self, query: str, section: str | None = None, prefix: str | None = None, limit: int = 8) -> str:
        hits = self.kb.search(query, section, prefix, limit)
        if not hits:
            return "No threads found."
        return "\n".join(
            f"- **{t.label}** ({forum.section_of(t.section).name})" + (" (solved)" if t.solved else "")
            + (f" · {self.link(t.discord_id)}" if t.discord_id else f" · #{t.id}") + (f"\n  {t.summary[:160]}" if t.summary else "")
            for t in hits)
