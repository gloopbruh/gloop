"""Gloop: the community's research and notes bot. Runs 24/7 on one PC.

- Joins a voice call when someone joins, records with a consent notice, and turns what was discussed into
  forum threads (UnknownCheats style: sections, prefixes, credits, one living thread per topic).
- @Gloop anywhere (or "hey Gloop" in a call) to research and answer, using the forum knowledge base and the web.
- Slash commands: /search, /solved, /rep, /leaderboard, /about, /hwid, /setup.
- HWID Checker: reads exports people post, announces new releases.
"""
import asyncio
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import discord
import httpx

import forum
import hwid
from agent import Agent
from config import CREDIT, OWNER_HANDLE, OWNER_NAME, load_settings
from discord_util import send_rich
from instance import single_instance
from kb import KB
from library import Library
from notes import extract_topics
from recorder import ChunkSink, user_id
from transcriber import format_transcript, load_model, pcm_from_audio, transcribe_tracks
from voice import VOICE_CMD, VoiceChat

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("gloop")
logging.getLogger("discord.voice").setLevel(logging.WARNING)
settings = load_settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)

intents = discord.Intents.none()
intents.guilds = True
intents.voice_states = True
intents.members = True            # Developer Portal > Bot > Server Members Intent must be ON
intents.guild_reactions = True
intents.guild_messages = True
intents.message_content = True    # Developer Portal > Bot > Message Content Intent must be ON
bot = discord.Bot(intents=intents)
kb = KB(settings.db_path, settings.notes_dir)
library = Library(kb, settings.guild_id)
agent = Agent(bot, settings, library)
voice = VoiceChat(settings, agent, bot)

log.info("Loading Whisper model %s (first run downloads it)...", settings.whisper_model)
model = load_model(settings.whisper_model, settings.whisper_device, threads=max(1, (os.cpu_count() or 4) // 2))
worker = ThreadPoolExecutor(max_workers=1)

OPT_OUT = "❌"
VOICE_TOGGLE = "🔇"
THANKS = {"👍", "🙏", "❤️", "🔥"}
STATUS_FILE = "status.json"
processing = [0]
_tasks: dict[str, asyncio.Task] = {}

NOTICE = ("🔴 **Recording this call for the forum notes.** Gloop turns what you discuss into threads in **{cat}**, "
          "with credits to whoever said it.\nDon't want to be recorded? React {x} and your voice is dropped (remove it to rejoin).")
VOICE_ON = "\n🎙️ Say **\"hey Gloop\"** and ask anything, I'll answer in this chat. Tap 🔇 to turn that off."
VOICE_OFF = "\n🔇 \"Hey Gloop\" is off. Tap 🔇 to turn it back on."


def notice_text() -> str:
    return NOTICE.format(cat=forum.CATEGORY, x=OPT_OUT) + (VOICE_ON if voice.enabled else VOICE_OFF) + f"\n-# Gloop · {CREDIT}"


def is_busy() -> bool:
    """The auto-updater waits until this is False (no call, no notes being written, no reply in progress)."""
    return bool(sessions or starting or processing[0] or any(l.locked() for l in agent.locks.values()))


async def write_status():
    while True:
        try:
            tmp = STATUS_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"busy": is_busy(), "ts": time.time()}, f)
            os.replace(tmp, STATUS_FILE)
        except Exception as e:
            log.warning("status write: %s", e)
        await asyncio.sleep(10)


# ---------------- voice recording -> forum notes ----------------
class Session:
    def __init__(self, channel, vc):
        self.channel, self.vc = channel, vc
        self.started = time.monotonic()
        self.started_at = datetime.now()
        self.optout: set[int] = set()
        self.people: dict[int, str] = {}
        self.jobs: list[asyncio.Future] = []
        self.sink: ChunkSink | None = None
        self.notice: discord.Message | None = None
        self.rotator: asyncio.Task | None = None
        self.ending = False

    def note_people(self):
        for m in self.channel.members:
            if not m.bot:
                self.people[m.id] = m.display_name


sessions: dict[int, Session] = {}
starting: set[int] = set()
kicked: set[int] = set()


def humans(channel) -> list:
    return [m for m in channel.members if not m.bot]


def eligible(channel) -> bool:
    return (isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) and channel.guild.id == settings.guild_id
            and channel.id not in settings.ignore_channel_ids and channel != channel.guild.afk_channel)


def collect_tracks(s: Session, sink: ChunkSink) -> list[tuple]:
    tracks = []
    for user, audio in sink.audio_data.items():
        uid = user_id(user)
        if uid in s.optout:
            continue
        name = getattr(user, "display_name", None) or s.people.get(uid) or "Unknown"
        if uid:
            s.people.setdefault(uid, name)
        tracks.append((uid, name, pcm_from_audio(audio)))
    return tracks


def close_chunk(s: Session):
    sink, s.sink = s.sink, None
    if sink is None:
        return
    try:
        s.vc.stop_recording()
    except Exception as e:
        log.warning("stop_recording: %s", e)
    tracks = collect_tracks(s, sink)
    if tracks:
        s.jobs.append(asyncio.get_running_loop().run_in_executor(worker, transcribe_tracks, model, tracks, sink.started - s.started))


def open_chunk(s: Session):
    s.sink = ChunkSink(s.optout, on_pcm=voice.on_pcm)
    s.vc.start_recording(s.sink)


async def rotate(s: Session):
    while True:
        await asyncio.sleep(settings.chunk_minutes * 60)
        if s.ending:
            return
        close_chunk(s)
        open_chunk(s)


async def start_session(channel):
    gid = channel.guild.id
    if gid in sessions or gid in starting:
        return
    starting.add(gid)
    try:
        vc = await channel.connect(timeout=30, reconnect=True)
        s = Session(channel, vc)
        s.note_people()
        sessions[gid] = s
        try:
            s.notice = await channel.send(notice_text())
            await s.notice.add_reaction(OPT_OUT)
            await s.notice.add_reaction(VOICE_TOGGLE)
        except discord.DiscordException as e:
            log.warning("Could not post the recording notice: %s", e)
        voice.start(s)
        open_chunk(s)
        s.rotator = asyncio.create_task(rotate(s))
        log.info("Recording %s", channel.name)
    except Exception:
        log.exception("Could not join %s", channel.name)
        sessions.pop(gid, None)
        try:
            await channel.guild.voice_client.disconnect(force=True)
        except Exception:
            pass
    finally:
        starting.discard(gid)


async def end_session(s: Session, rejoin: bool = True):
    if s.ending:
        return
    s.ending = True
    if s.rotator:
        s.rotator.cancel()
    if voice.session is s:
        voice.stop()
    close_chunk(s)
    try:
        await s.vc.disconnect(force=True)
    except Exception:
        pass
    sessions.pop(s.channel.guild.id, None)
    minutes = max(1, round((time.monotonic() - s.started) / 60))
    log.info("Call in %s ended after %s min, writing notes", s.channel.name, minutes)
    processing[0] += 1
    try:
        if s.notice:
            await s.notice.edit(content=f"⏹️ Recording ended ({minutes} min). Writing the forum notes…\n-# Gloop · {CREDIT}")
        await finish(s, minutes)
    except Exception:
        log.exception("Writing the notes failed")
        if s.notice:
            await s.notice.edit(content=f"⚠️ Recording ended ({minutes} min), but writing the notes failed. The transcript is saved on the PC.")
    finally:
        processing[0] -= 1
    if rejoin:
        for ch in s.channel.guild.voice_channels:
            if eligible(ch) and humans(ch):
                await start_session(ch)
                break


async def finish(s: Session, minutes: int):
    segments = []
    for job in s.jobs:
        segments.extend(await job)
    if not segments:
        if s.notice:
            await s.notice.edit(content=f"⏹️ Recording ended ({minutes} min). No speech captured, so no notes.\n-# Gloop · {CREDIT}")
        return
    segments.sort(key=lambda x: x.start)
    transcript = format_transcript(segments)
    tdir = settings.data_dir / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / f"{s.started_at:%Y-%m-%d_%H%M}_{s.channel.name}.md").write_text(transcript, encoding="utf-8")
    people = sorted({seg.speaker for seg in segments} | {n for i, n in s.people.items() if i not in s.optout})
    mentions = {n: i for i, n in s.people.items()}
    topics = []
    if settings.anthropic_key:
        loop = asyncio.get_running_loop()
        for attempt in range(3):
            try:
                topics = await loop.run_in_executor(None, extract_topics, settings.anthropic_key, settings.claude_model, transcript, people, kb.recent(40))
                break
            except Exception:
                log.exception("topic extraction failed (attempt %s)", attempt + 1)
                await asyncio.sleep(20 * (attempt + 1))
    links = []
    day = s.started_at.strftime("%Y-%m-%d")
    for t in topics:
        try:
            links.append(f"- [{forum.thread_title(t['prefix'], t['title'])}]({await library.write_topic(t, mentions, day)})")
        except Exception:
            log.exception("posting topic %s failed", t.get("title"))
    if s.notice:
        body = (f"⏹️ Recording ended ({minutes} min). **{len(links)} thread(s) written:**\n" + "\n".join(links[:15])) if links else \
               f"⏹️ Recording ended ({minutes} min). Nothing technical to write up (transcript saved on the PC)."
        await s.notice.edit(content=f"{body}\n-# Gloop · {CREDIT}"[:2000])


# ---------------- events ----------------
@bot.event
async def on_ready():
    log.info("Gloop online as %s (%s)", bot.user, CREDIT)
    if "status" not in _tasks:
        _tasks["status"] = asyncio.create_task(write_status())
    await bot.change_presence(activity=discord.CustomActivity(name=f"Taking notes · {CREDIT}"))
    guild = bot.get_guild(settings.guild_id)
    if not guild:
        log.error("The bot is not in server %s. Invite it, or fix GUILD_ID in .env.", settings.guild_id)
        return
    if not settings.owner_id:
        owner = discord.utils.find(lambda m: m.name.lower() == OWNER_HANDLE.lower(), guild.members)
        if owner:
            settings.owner_id = owner.id
    try:
        library.attach(await forum.ensure_layout(guild))
    except discord.Forbidden:
        log.error("Gloop needs the Manage Channels permission to create the Knowledge forums.")
    except Exception:
        log.exception("forum layout")
    if "releases" not in _tasks:
        _tasks["releases"] = asyncio.create_task(watch_releases())
    for ch in guild.voice_channels:
        if eligible(ch) and humans(ch):
            await start_session(ch)
            break


@bot.event
async def on_voice_state_update(member, before, after):
    if member.guild.id != settings.guild_id:
        return
    if bot.user and member.id == bot.user.id:
        s = sessions.get(member.guild.id)
        if s and not s.ending and before.channel and after.channel != before.channel:
            kicked.add(before.channel.id)
            await end_session(s, rejoin=False)
        return
    if member.bot:
        return
    if before.channel and before.channel.id in kicked and not humans(before.channel):
        kicked.discard(before.channel.id)
    s = sessions.get(member.guild.id)
    if s and after.channel == s.channel:
        s.people[member.id] = member.display_name
    if s and before.channel == s.channel and after.channel != s.channel and not humans(s.channel):
        await end_session(s)
        return
    if not s and after.channel and before.channel != after.channel and eligible(after.channel) and after.channel.id not in kicked:
        await start_session(after.channel)


async def set_voice(on: bool):
    voice.set_enabled(on)
    if on:
        voice.warm_up()
    for s in list(sessions.values()):
        if s.notice:
            try:
                await s.notice.edit(content=notice_text())
            except discord.DiscordException:
                pass


async def _reaction(payload, added: bool):
    if not bot.user or payload.user_id == bot.user.id:
        return
    emoji = str(payload.emoji)
    s = sessions.get(payload.guild_id or 0)
    if s and s.notice and payload.message_id == s.notice.id:
        if emoji == VOICE_TOGGLE:
            await set_voice(not voice.enabled)
        elif emoji == OPT_OUT:
            (s.optout.add if added else s.optout.discard)(payload.user_id)
        return
    if added and emoji in THANKS and payload.guild_id == settings.guild_id:
        ch = bot.get_channel(payload.channel_id)
        if isinstance(ch, discord.Thread) and isinstance(ch.parent, discord.ForumChannel):
            try:
                msg = await ch.fetch_message(payload.message_id)
            except discord.DiscordException:
                return
            if not msg.author.bot:
                kb.thank(msg.id, payload.user_id, msg.author.id, msg.author.display_name)


@bot.event
async def on_raw_reaction_add(payload):
    await _reaction(payload, True)


@bot.event
async def on_raw_reaction_remove(payload):
    await _reaction(payload, False)


@bot.event
async def on_thread_create(thread):
    """A member started a forum thread: index it, and for questions suggest existing threads (search before you post)."""
    if thread.guild.id != settings.guild_id or not isinstance(thread.parent, discord.ForumChannel) or thread.owner_id == getattr(bot.user, "id", 0):
        return
    section = thread.parent.name if thread.parent.name in forum.SECTION_SLUGS else None
    if section is None:
        return
    await asyncio.sleep(2)  # the starter message arrives just after the thread
    try:
        starter = await thread.fetch_message(thread.id)
        text = starter.content or ""
        author = starter.author.display_name
    except discord.DiscordException:
        text, author = "", "member"
    names = [t.name for t in getattr(thread, "applied_tags", []) or []]
    prefix = next((n for n in names if n in forum.PREFIXES), "Discussion")
    related = [t for t in kb.search(thread.name, limit=4) if t.discord_id != thread.id]
    kb.add(section, prefix, thread.name, text[:300], text, author, author=author, discord_id=thread.id)
    if prefix in ("Question", "Help", "Request") and related:
        lines = "\n".join(f"- [{t.label}]({library.link(t.discord_id)})" for t in related if t.discord_id)
        if lines:
            await thread.send(f"🔎 These threads may already cover it:\n{lines}\n-# Gloop · {CREDIT}", allowed_mentions=discord.AllowedMentions.none())


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild or message.guild.id != settings.guild_id:
        return
    try:
        m = VOICE_CMD.match((message.content or "").strip())
        if m and bot.user in message.mentions and agent.is_admin(message.author):
            await set_voice(m.group(1).lower() == "on")
            await message.add_reaction("👍")
            return
        if bot.user not in message.mentions and await auto_read_hwid(message):
            return
        await agent.handle(message)
    except Exception:
        log.exception("on_message")


async def auto_read_hwid(message) -> bool:
    """Someone posted a HWID Checker export: read it right away (no AI needed)."""
    for a in message.attachments:
        if a.filename.lower().endswith((".json", ".csv", ".txt")) and a.size < 2_000_000:
            text = (await a.read()).decode("utf-8", "replace")
            if hwid.looks_like_export(a.filename, text):
                try:
                    await send_rich(message.channel, hwid.summary(hwid.parse(text, a.filename)), discord.AllowedMentions.none(), reply_to=message)
                except Exception as e:
                    log.info("hwid parse failed: %s", e)
                    await message.reply("I couldn't read that HWID Checker export. Re-export it from HWID Checker and post it again.", mention_author=False)
                return True
    return False


async def watch_releases():
    """Every 30 minutes: is there a new HWID Checker release? Announce it in #hwid-checker."""
    if not settings.hwid_releases_repo:
        log.info("HWID_RELEASES_REPO not set: no HWID Checker release announcements")
        return
    async with httpx.AsyncClient(timeout=20) as http:
        while True:
            try:
                r = await http.get(hwid.manifest_url(settings.hwid_releases_repo), params={"t": int(time.time() // 60)})
                if r.status_code == 200:
                    m = r.json()
                    seen = kb.get_meta("hwid_version", "")
                    if m.get("version") and hwid.version_tuple(m["version"]) > hwid.version_tuple(seen):
                        kb.set_meta("hwid_version", m["version"])
                        if library.hwid_channel is not None:
                            await library.hwid_channel.send(hwid.release_post(m, settings.hwid_releases_repo), allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:
                log.info("release check: %s", e)
            await asyncio.sleep(1800)


# ---------------- slash commands ----------------
GUILDS = [settings.guild_id] if settings.guild_id else None


@bot.slash_command(name="search", description="Search every forum thread and call note", guild_ids=GUILDS)
async def cmd_search(ctx, query: str, section: discord.Option(str, choices=forum.SECTION_SLUGS, required=False) = None,
                     prefix: discord.Option(str, choices=list(forum.PREFIXES), required=False) = None):
    await ctx.respond(f"🔎 **{query}**\n{library.search_text(query, section, prefix)}"[:2000], allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="solved", description="Mark this forum thread as solved", guild_ids=GUILDS)
async def cmd_solved(ctx):
    ch = ctx.channel
    if not (isinstance(ch, discord.Thread) and isinstance(ch.parent, discord.ForumChannel)):
        return await ctx.respond("Use /solved inside a forum thread.", ephemeral=True)
    if ctx.author.id != ch.owner_id and not agent.is_admin(ctx.author) and not ch.permissions_for(ctx.author).manage_threads:
        return await ctx.respond("Only the person who started the thread (or a mod) can mark it solved.", ephemeral=True)
    await forum.set_prefix(ch, "Solved")
    kb.set_solved(ch.id)
    await ctx.respond("✅ Marked solved.")


@bot.slash_command(name="rep", description="Someone's reputation (thanks received on forum posts)", guild_ids=GUILDS)
async def cmd_rep(ctx, member: discord.Option(discord.Member, required=False) = None):
    who = member or ctx.author
    await ctx.respond(f"⭐ **{who.display_name}** has **{kb.rep_of(who.id)}** rep. React 👍 🙏 ❤️ or 🔥 on a helpful forum post to give rep.",
                      allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="leaderboard", description="Most helpful members", guild_ids=GUILDS)
async def cmd_leaderboard(ctx):
    rows = kb.leaderboard()
    body = "\n".join(f"{i}. **{name}** · {pts} rep" for i, (name, _uid, pts) in enumerate(rows, 1)) or "No rep given yet."
    await ctx.respond(f"🏆 **Leaderboard**\n{body}", allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="about", description="About Gloop", guild_ids=GUILDS)
async def cmd_about(ctx):
    await ctx.respond(
        f"🧠 **Gloop** · research and notes bot, {CREDIT}.\n"
        f"- Sits in voice calls and turns what you discuss into forum threads in **{forum.CATEGORY}**, with credits.\n"
        "- Tag **@Gloop** or say **\"hey Gloop\"** in a call to ask anything; it searches the forum and the web.\n"
        "- **/search** everything, **/solved** to close a question, 👍 a post to give rep, **/leaderboard**.\n"
        "- Post a HWID Checker export and it gets read automatically.", allowed_mentions=discord.AllowedMentions.none())


hwid_cmd = bot.create_group("hwid", "HWID Checker", guild_ids=GUILDS)


@hwid_cmd.command(name="latest", description="Newest HWID Checker release")
async def cmd_hwid_latest(ctx):
    if not settings.hwid_releases_repo:
        return await ctx.respond("The HWID Checker release feed isn't set up yet (HWID_RELEASES_REPO in .env).", ephemeral=True)
    await ctx.defer()
    async with httpx.AsyncClient(timeout=20) as http:
        r = await http.get(hwid.manifest_url(settings.hwid_releases_repo))
    await ctx.respond(hwid.release_post(r.json(), settings.hwid_releases_repo) if r.status_code == 200 else "Couldn't reach the releases feed right now.")


@hwid_cmd.command(name="history", description="Recent hardware changes HWID Checker saw on the bot's PC (owner only)")
async def cmd_hwid_history(ctx):
    if not agent.is_admin(ctx.author):
        return await ctx.respond(f"Only {OWNER_NAME} can see this PC's history.", ephemeral=True)
    await ctx.respond(hwid.history_text(hwid.local_history(settings.hwid_data_dir)), ephemeral=True)


@bot.slash_command(name="setup", description="Create or repair the Knowledge forums and indexes (admins)", guild_ids=GUILDS)
async def cmd_setup(ctx):
    if not agent.is_admin(ctx.author) and not ctx.author.guild_permissions.manage_guild:
        return await ctx.respond("Admins only.", ephemeral=True)
    await ctx.defer(ephemeral=True)
    library.attach(await forum.ensure_layout(ctx.guild))
    for s in forum.SECTION_SLUGS:
        await library.refresh_index(s)
    await ctx.respond(f"✅ {len(library.forums)} forums ready in **{forum.CATEGORY}**, Useful Threads indexes updated.", ephemeral=True)


if __name__ == "__main__":
    _lock = single_instance()
    bot.run(settings.token)
