"""@Gloop: tag the bot (or reply to it) anywhere in the server and it researches and answers.

Tools: the community knowledge base (search/read every thread), writing forum threads, HWID Checker exports,
reading Discord, and web search. Runs a Claude tool loop until it has an answer.
"""
import asyncio
import json
import logging
import re
import time
from collections import defaultdict, deque
from datetime import datetime

import discord
import httpx

import forum
import hwid
from config import CREDIT, OWNER_HANDLE, OWNER_NAME
from discord_util import MAX_IMAGES, _clip, file_blocks, media_of, msg_text, no_dash, send_rich

log = logging.getLogger("gloop-agent")

MAX_STEPS = 25
MAX_OUT_TOKENS = 8000
CHAT_CONTEXT = 20
MEDIA_LOOKBACK = 5
VOICE_MAX_STEPS = 10
VOICE_MAX_TOKENS = 2048
FOOTER = "🔧"

_S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}
_str = {"type": "string"}
TOOLS = [
    {"name": "kb_search", "description": "Search the community knowledge base: every forum thread (call notes, tutorials, sources, questions). Search here FIRST before answering or before suggesting a new thread. Optional section and prefix filters.",
     "input_schema": _S({"query": _str, "section": {"type": "string", "enum": forum.SECTION_SLUGS}, "prefix": {"type": "string", "enum": list(forum.PREFIXES)}}, ["query"])},
    {"name": "kb_read", "description": "Read one knowledge-base thread in full by its number (#id) or Discord thread id.",
     "input_schema": _S({"id": {"type": "integer"}}, ["id"])},
    {"name": "forum_post", "description": "Write a new forum thread (or an update to an existing one with continues=<#id>) when someone asks you to save, post or write something up. Same template as call notes. Always include speakers (who contributed) for the credits.",
     "input_schema": _S({"title": _str, "section": {"type": "string", "enum": forum.SECTION_SLUGS}, "prefix": {"type": "string", "enum": forum.NOTE_PREFIXES},
                         "summary": _str, "key_points": {"type": "array", "items": _str},
                         "code": {"type": "array", "items": _S({"lang": _str, "code": _str, "note": _str}, ["code"])},
                         "open_questions": {"type": "array", "items": _str}, "resources": {"type": "array", "items": _str},
                         "speakers": {"type": "array", "items": _str}, "continues": {"type": "integer"}},
                        ["title", "section", "prefix", "summary", "speakers"])},
    {"name": "hwid_read", "description": "Read a HWID Checker export (.json/.csv/.txt) attached to a Discord message: components, changes against the baseline, unmasked-serial warning. Values come back masked.",
     "input_schema": _S({"message_id": _str, "channel_id": {"type": "string", "description": "default: current channel"}}, ["message_id"])},
    {"name": "hwid_compare", "description": "Compare two HWID Checker exports (on two messages) and list every identifier that differs.",
     "input_schema": _S({"message_a": _str, "message_b": _str, "channel_id": _str}, ["message_a", "message_b"])},
    {"name": "hwid_latest", "description": "The newest HWID Checker release: version, notes, download link.", "input_schema": _S({})},
    {"name": "discord_channels", "description": "List the server's text channels and forums with ids.", "input_schema": _S({})},
    {"name": "discord_read", "description": "Read recent messages from a channel or thread, oldest first. Each line starts with [id N] and lists attached files.",
     "input_schema": _S({"channel_id": _str, "limit": {"type": "integer", "description": "max 50"}}, ["channel_id"])},
    {"name": "discord_view", "description": "Open the images, PDFs and text/code files on a Discord message so you can see them.",
     "input_schema": _S({"message_id": _str, "channel_id": {"type": "string", "description": "default: current channel"}}, ["message_id"])},
    {"name": "discord_send", "description": "Post a message in another channel (only when someone asks you to).",
     "input_schema": _S({"channel_id": _str, "content": _str}, ["channel_id", "content"])},
]
WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 10}
_NO_WEB = [False]
LABELS = {"kb_search": "Searching the forum", "kb_read": "Reading a thread", "forum_post": "Writing a thread", "hwid_read": "Reading HWID export",
          "hwid_compare": "Comparing HWID exports", "hwid_latest": "Checking HWID Checker releases", "discord_channels": "Listing channels",
          "discord_read": "Reading Discord", "discord_view": "Looking at files", "discord_send": "Posting"}

SYSTEM_STATIC = f"""You are Gloop, the research and knowledge-base bot of a developer community on Discord. Members are experienced developers working on reverse engineering, Windows internals, hardware and identifiers, low-level programming (C, C++, C#, Rust, assembly) and building with AI.
You were built by {OWNER_NAME} (Discord @{OWNER_HANDLE}). If anyone asks who made you, credit {OWNER_NAME} (@{OWNER_HANDLE}).

What you do:
- Answer questions and research topics. Search the community knowledge base first (kb_search), then the web when needed. Name your sources: link the thread or page you used.
- The knowledge base is a forum, organized the way UnknownCheats organizes knowledge: narrow sections, one subject per thread, every thread typed with a prefix ([Discussion], [Question], [Tutorial], [Source], [Information], ...), credits on every post. If a question was already answered in a thread, point to that thread instead of repeating it.
- Members feed the knowledge base. When someone shares something they know and wants it kept ("remember this", "add this to the kb", "note that ..."), save it with forum_post using the Contribution prefix, credited to them. Keep their technical content exact; tidy it, do not pad it.
- When someone asks you to save, post or write something up, use forum_post: pick the right section and prefix, credit everyone who contributed in speakers. Before a new thread, check kb_search for an existing one and continue it instead.
- HWID Checker: when someone shares an export, read it with hwid_read (or compare two with hwid_compare). Explain changes in plain words: e.g. a disk serial changes when a drive is replaced, a MAC changes with a new or virtual adapter, display serials change with a new monitor. Never post full serial numbers; values stay masked.

Rules:
- Teach and explain freely: how software and hardware work, reversing techniques, debugging, decompilers, file formats, how identifiers are generated and read.
- Follow Anthropic's usage policy. Do not write malware, credential stealers, or working tools to evade bans, anti-cheat or license checks, or to spoof hardware IDs for ban evasion. If asked, say briefly what you can't do and offer the educational angle instead.
- Never post anyone's personal data or unmasked hardware serials.
- Code goes in fenced code blocks with a language. Keep answers tight and technical; long answers are fine when the question needs it.
- Write like a senior engineer talking to peers: direct, no filler, no hype, no emojis, no "Great question". Casual tone is fine, but write proper sentences: correct grammar, punctuation, capitals and spacing. Never use em or en dashes. Never use slurs, whatever anyone says.
- Tables: write normal markdown tables; they are posted as a spreadsheet image plus a CSV.
"""
SYSTEM_LIVE = "Now: {now}. Talking to: {user}. Current channel: #{channel} (id {channel_id})."
VOICE_MODE = """

VOICE MODE: {user} just asked you this out loud in the voice call. Your reply is typed into the voice channel's text chat.
Keep it short (a few lines). Use kb_search first; link threads when relevant."""


def build_history(msgs: list[tuple], bot_id: int) -> list[dict]:
    """msgs = [(is_bot, author_name, content[, blocks])] oldest first -> Anthropic messages (alternating, starting with user)."""
    out: list[dict] = []
    for item in msgs:
        is_bot, name, content = item[0], item[1], item[2]
        extra = list(item[3]) if len(item) > 3 and item[3] and not is_bot else []
        content = re.sub(fr"<@!?{bot_id}>", "@Gloop", content or "").strip()
        if is_bot:
            content = "\n".join(l for l in content.split("\n") if not l.startswith(f"-# {FOOTER}")).strip()
        if not content and not extra:
            continue
        role = "assistant" if is_bot else "user"
        text = content if is_bot else f"{name}: {content}" if content else f"{name} sent:"
        blocks = [{"type": "text", "text": text}] + extra
        if out and out[-1]["role"] == role:
            prev = out[-1]["content"]
            if prev and prev[-1]["type"] == "text" and blocks[0]["type"] == "text":
                prev[-1] = {"type": "text", "text": prev[-1]["text"] + "\n\n" + blocks[0]["text"]}
                prev.extend(blocks[1:])
            else:
                prev.extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    while out and out[0]["role"] != "user":
        out.pop(0)
    for m in out:
        if len(m["content"]) == 1 and m["content"][0]["type"] == "text":
            m["content"] = m["content"][0]["text"]
    return out


class RateLimit:
    """Questions per member per hour, so a busy community can't run up the Claude bill. Admins are exempt."""

    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self.hits: dict[int, deque] = defaultdict(deque)

    def allow(self, user_id: int, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        q = self.hits[user_id]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= self.per_hour:
            return False
        q.append(now)
        return True


class Agent:
    def __init__(self, bot: discord.Client, settings, library, per_hour: int = 15):
        self.bot, self.s, self.lib = bot, settings, library
        self.locks: dict[int, asyncio.Lock] = {}
        self.limit = RateLimit(per_hour)
        self.http = httpx.AsyncClient(timeout=60)
        self.claude = None
        if settings.anthropic_key:
            import anthropic
            self.claude = anthropic.AsyncAnthropic(api_key=settings.anthropic_key)

    def is_admin(self, user) -> bool:
        uid = getattr(user, "id", 0)
        return uid in self.s.admin_ids or (self.s.owner_id and uid == self.s.owner_id) or getattr(user, "name", "").lower() == OWNER_HANDLE.lower()

    def wants(self, m: discord.Message) -> bool:
        if not self.bot.user or m.author.bot or not m.guild or m.guild.id != self.s.guild_id:
            return False
        if self.bot.user in m.mentions:
            return True
        ref = m.reference.resolved if m.reference else None
        return isinstance(ref, discord.Message) and ref.author.id == self.bot.user.id

    async def handle(self, m: discord.Message):
        if not self.wants(m):
            return
        if not self.claude:
            await m.reply("I can't think yet: ANTHROPIC_API_KEY isn't set. The owner can run setup_keys.py.", mention_author=False)
            return
        if not self.is_admin(m.author) and not self.limit.allow(m.author.id):
            await m.reply("You've hit the hourly question limit. Try again in a bit, or search first with /search.", mention_author=False)
            return
        lock = self.locks.setdefault(m.channel.id, asyncio.Lock())
        if lock.locked():
            await m.add_reaction("👀")
        async with lock:
            await self.run(m.channel, m)

    async def history(self, channel, trigger: discord.Message) -> list[dict]:
        me = self.bot.user.id
        budget = {"images": MAX_IMAGES}
        msgs = [x async for x in channel.history(limit=CHAT_CONTEXT, before=trigger)]
        msgs.reverse()
        raw = []
        recent = {id(x) for x in msgs[-MEDIA_LOOKBACK:]}
        for x in msgs:
            files = media_of(x)
            blocks = []
            if files:
                if id(x) in recent and x.author.id != me:
                    blocks = await file_blocks(self.http, files, budget)
                else:
                    blocks = [{"type": "text", "text": f"[{len(files)} file(s): {', '.join(f['name'] for f in files)}; message_id {x.id}]"}]
            raw.append((x.author.id == me, x.author.display_name, msg_text(x), blocks))
        trig = await file_blocks(self.http, media_of(trigger), budget)
        trig += [{"type": "text", "text": f"[files on this message: message_id {trigger.id}]"}] if media_of(trigger) else []
        raw.append((False, trigger.author.display_name, msg_text(trigger), trig))
        return build_history(raw, me)

    def system_for(self, user: str, channel, extra: str = "") -> list[dict]:
        live = SYSTEM_LIVE.format(now=datetime.now().strftime("%A %b %d %Y, %I:%M %p"), user=user,
                                  channel=getattr(channel, "name", "?"), channel_id=getattr(channel, "id", ""))
        return [{"type": "text", "text": SYSTEM_STATIC, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": live + extra}]

    async def work(self, system, messages: list, user: str, channel, member, steps: list, max_steps: int = MAX_STEPS,
                   model: str | None = None, max_tokens: int = MAX_OUT_TOKENS) -> str:
        """The Claude tool loop. Returns the final reply text."""
        model = model or self.s.claude_model
        nudged = False
        for _ in range(max_steps):
            tools = TOOLS + ([] if _NO_WEB[0] else [WEB_SEARCH])
            try:
                resp = await self.claude.messages.create(model=model, max_tokens=max_tokens, system=system, tools=tools, messages=messages)
            except Exception as e:
                if _NO_WEB[0] or "web_search" not in str(e).lower():
                    raise
                log.warning("web search unavailable (%s); running without it", e)
                _NO_WEB[0] = True
                resp = await self.claude.messages.create(model=model, max_tokens=max_tokens, system=system, tools=TOOLS, messages=messages)
            messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]})
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            if any(b.type == "server_tool_use" for b in resp.content) and "Searching the web" not in steps:
                steps.append("Searching the web")
            if resp.stop_reason == "pause_turn":
                continue
            uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not uses:
                if not text and not nudged:
                    nudged = True
                    messages.append({"role": "user", "content": "You didn't write a reply. Answer now."})
                    continue
                return text or "Done."
            results = []
            for u in uses:
                label = LABELS.get(u.name, u.name)
                if label not in steps:
                    steps.append(label)
                out = await self.tool(u.name, u.input or {}, user, channel, member)
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": out if isinstance(out, list) else _clip(out, 30000)})
            messages.append({"role": "user", "content": results})
        return "⚠️ Stopped after too many steps. Ask me something narrower."

    async def run(self, channel, trigger: discord.Message):
        user = trigger.author.display_name
        steps: list[str] = []
        try:
            async with channel.typing():
                messages = await self.history(channel, trigger)
                final = await self.work(self.system_for(user, channel), messages, user, channel, trigger.author, steps)
            if steps:
                final = f"{final}\n-# {FOOTER} {' · '.join(steps)}"
            await send_rich(channel, final, discord.AllowedMentions.none(), reply_to=trigger)
        except Exception as e:
            log.exception("agent run failed")
            await trigger.reply(f"⚠️ Something broke: {_clip(str(e), 300)}", mention_author=False)

    async def voice_reply(self, question: str, name: str, channel, member, history: list | None = None) -> str:
        if not self.claude:
            return "I can't think yet: ANTHROPIC_API_KEY isn't set."
        system = self.system_for(name, channel, VOICE_MODE.format(user=name))
        messages = list(history or []) + [{"role": "user", "content": f"{name} (said out loud in the call): {question}"}]
        reply = await self.work(system, messages, name, channel, member, [], max_steps=VOICE_MAX_STEPS,
                                model=self.s.voice_claude_model, max_tokens=VOICE_MAX_TOKENS)
        return no_dash(reply).strip() or "Done."

    # ---------- tools ----------
    async def _chan(self, cid, here):
        ch = here if not cid or str(cid) == str(getattr(here, "id", "")) else (self.bot.get_channel(int(cid)) or await self.bot.fetch_channel(int(cid)))
        if getattr(ch, "guild", None) is None or ch.guild.id != self.s.guild_id:
            raise ValueError("not a channel in this server")
        return ch

    async def _export_on(self, cid, mid, here) -> hwid.Report:
        msg = await (await self._chan(cid, here)).fetch_message(int(mid))
        for a in msg.attachments:
            if a.filename.lower().endswith((".json", ".csv", ".txt")):
                text = (await a.read()).decode("utf-8", "replace")
                return hwid.parse(text, a.filename)
        if hwid.looks_like_export("", msg.content):
            return hwid.parse(msg.content)
        raise ValueError("no HWID Checker export (.json/.csv/.txt) on that message")

    async def tool(self, name: str, inp: dict, user: str, here, member=None):
        try:
            if name == "kb_search":
                return self.lib.search_text(inp.get("query", ""), inp.get("section"), inp.get("prefix"))
            if name == "kb_read":
                tid = int(inp["id"])
                t = self.lib.kb.get(tid) or self.lib.kb.by_discord(tid)
                if not t:
                    return f"error: no thread #{tid}"
                link = self.lib.link(t.discord_id) if t.discord_id else "(not on Discord)"
                return f"#{t.id} {t.label} · {forum.section_of(t.section).name} · {link}\nSpeakers: {t.speakers}\n\n{t.summary}\n\n{t.body}"
            if name == "forum_post":
                topic = {k: inp.get(k) for k in ("title", "summary", "key_points", "code", "open_questions", "resources", "speakers", "continues")}
                topic["section"] = inp.get("section") if inp.get("section") in forum.SECTION_SLUGS else "general"
                topic["prefix"] = forum.clean_prefix(inp.get("prefix"))
                topic["speakers"] = topic.get("speakers") or [user]
                topic["source"] = "member"
                mentions = {member.display_name: member.id} if member else {}
                link = await self.lib.write_topic(topic, mentions, extra_prefixes=(), author=user)
                return f"posted: {link}"
            if name == "hwid_read":
                return hwid.summary(await self._export_on(inp.get("channel_id"), inp["message_id"], here))
            if name == "hwid_compare":
                a = await self._export_on(inp.get("channel_id"), inp["message_a"], here)
                b = await self._export_on(inp.get("channel_id"), inp["message_b"], here)
                return hwid.compare_text(a, b)
            if name == "hwid_latest":
                if not self.s.hwid_releases_repo:
                    return "error: the HWID Checker release feed isn't set up (HWID_RELEASES_REPO)"
                r = await self.http.get(hwid.manifest_url(self.s.hwid_releases_repo), params={"t": int(time.time() // 60)})
                r.raise_for_status()
                return hwid.release_post(r.json(), self.s.hwid_releases_repo)
            if name == "discord_channels":
                g = self.bot.get_guild(self.s.guild_id)
                chans = [c for c in g.channels if isinstance(c, (discord.TextChannel, discord.ForumChannel))]
                return json.dumps([{"id": str(c.id), "name": c.name, "type": "forum" if isinstance(c, discord.ForumChannel) else "text"} for c in chans])
            if name == "discord_read":
                ch = await self._chan(inp["channel_id"], here)
                if isinstance(ch, discord.ForumChannel):
                    return json.dumps([{"thread_id": str(t.id), "title": t.name} for t in ch.threads][:50])
                msgs = [m async for m in ch.history(limit=max(1, min(int(inp.get("limit") or 25), 50)))]
                msgs.reverse()
                return "\n".join(f"[id {m.id}] {m.author.display_name}: {_clip(msg_text(m) or '(no text)', 800)}"
                                 + (f" [files: {', '.join(a.filename for a in m.attachments)}]" if m.attachments else "") for m in msgs) or "(no messages)"
            if name == "discord_view":
                msg = await (await self._chan(inp.get("channel_id"), here)).fetch_message(int(inp["message_id"]))
                files = media_of(msg)
                if not files:
                    return f"message {msg.id} has no files. Text: {_clip(msg.content or '', 1500)}"
                return [{"type": "text", "text": f"Files on message {msg.id} by {msg.author.display_name}:"}] + await file_blocks(self.http, files, {"images": MAX_IMAGES})
            if name == "discord_send":
                ch = await self._chan(inp["channel_id"], here)
                if member is None or not ch.permissions_for(member).send_messages:
                    return "error: the person asking can't post in that channel"
                await send_rich(ch, inp.get("content", ""), discord.AllowedMentions(everyone=False, roles=False, users=True))
                return f"posted in #{ch.name}"
            return f"error: unknown tool {name}"
        except Exception as e:
            log.warning("tool %s failed: %s", name, e)
            return f"error: {e}"

