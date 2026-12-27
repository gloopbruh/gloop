"""Gloop: the community's research and notes bot. Runs 24/7 on one PC.

- Joins a voice call when someone joins, records with a consent notice, and turns what was discussed into
  forum threads (UnknownCheats style: sections, prefixes, credits, one living thread per topic).
- @Gloop anywhere (or "hey Gloop" in a call) to research and answer, using the forum knowledge base and the web.
- Slash commands: /search, /solved, /rep, /leaderboard, /about, /hwid, /setup.
- HWID Checker: reads exports people post, announces new releases.
- Builds and maintains the server (server.py): lean layout, verification gate, rules, news feed, security.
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
import news
import scanner
import security
import server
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
try:
    from updater import ensure_autostart
    ensure_autostart()  # start with Windows; no need to run autostart.bat
except Exception as e:
    logging.getLogger("gloop").warning("autostart: %s", e)

intents = discord.Intents.none()
intents.guilds = True
intents.voice_states = True
intents.members = True            # Developer Portal > Bot > Server Members Intent must be ON
intents.guild_reactions = True
intents.guild_messages = True
intents.message_content = True    # Developer Portal > Bot > Message Content Intent must be ON
intents.moderation = True         # audit-log events for anti-nuke
intents.invites = True
intents.auto_moderation_execution = True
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


def trusted(uid: int) -> bool:
    return uid in settings.trusted_ids or uid in settings.admin_ids or uid == settings.owner_id or uid in {
        int(x) for x in (kb.get_meta("trusted", "") or "").split(",") if x}


async def _mod_log(text):
    await mod_log(text)


guard = security.Guard(bot, settings, kb, _mod_log, trusted)
_vt_http = httpx.AsyncClient(timeout=90)
vt = scanner.VirusTotal(_vt_http, settings.vt_api_key) if settings.vt_api_key else None
# Research channels: risky (not malicious) files are allowed with a warning, people reverse real binaries here.
RESEARCH_KEYS = {"reverse-engineering", "windows-internals", "hardware", "programming", "ai-development", "help", "projects", "hwid-checker",
                 "systems-help", "ai-reversing", "prompt-lab", "hardware-id", "writeups", "asm", "osdev-kernel"}

NOTICE = ("**This call is being recorded for the knowledge base.** Gloop writes up what is discussed in **{cat}**, "
          "credited to whoever said it.\nTo opt out, react {x} and your audio is dropped. Remove the reaction to rejoin.")
VOICE_ON = "\nSay \"hey Gloop\" followed by a question and the answer appears in this chat. React 🔇 to turn it off."
VOICE_OFF = "\n\"Hey Gloop\" is off. React 🔇 to turn it on."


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
            and channel.id not in settings.ignore_channel_ids and channel != channel.guild.afk_channel
            and channel.name not in server.NO_RECORD)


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
            await s.notice.edit(content=f"Recording ended ({minutes} min), but writing the notes failed. The transcript is saved on the PC.")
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
    if "views" not in _tasks:
        server.VerifyView.handler = verify_click
        bot.add_view(server.VerifyView())  # the Verify button keeps working after restarts
        _tasks["views"] = True
    await build_server(guild)
    if "releases" not in _tasks:
        _tasks["releases"] = asyncio.create_task(watch_releases())
    if "news" not in _tasks:
        _tasks["news"] = asyncio.create_task(watch_news())
    if "verify" not in _tasks:
        _tasks["verify"] = asyncio.create_task(kick_unverified())
    if "phish" not in _tasks:
        _tasks["phish"] = asyncio.create_task(watch_phish())
    for ch in guild.voice_channels:
        if eligible(ch) and humans(ch):
            await start_session(ch)
            break


CHANNELS: dict[str, object] = {}


async def build_server(guild, report: bool = False) -> str:
    """Build or repair the whole server (idempotent). Tells the owner if Gloop lacks permissions."""
    missing = server.missing_permissions(guild.me)
    if missing:
        msg = (f"Gloop needs more permissions to build the server ({', '.join(missing)}). "
               f"Re-invite it with this link (same bot, Administrator): {server.invite_url(bot.user.id)}")
        log.error(msg)
        owner = (guild.get_member(settings.owner_id) if settings.owner_id else None) or guild.owner
        if owner and kb.get_meta("perm_dm_sent") != ",".join(missing):
            try:
                await owner.send(msg + "\nOne click: open the link, pick this server, press Authorize. "
                                       "Gloop builds the server the moment the permission lands.")
                kb.set_meta("perm_dm_sent", ",".join(missing))
            except discord.DiscordException:
                pass
        # Never half-build: without Manage Roles the verification gate could hide channels from everyone.
        return f"Not built yet. Gloop is missing: {', '.join(missing)}. Re-invite link: {server.invite_url(bot.user.id)}"
    b = server.Builder(guild, kb, library)
    try:
        CHANNELS.update(await b.build(settings.verify_min_age_days, settings.verify_kick_hours))
        if b.layout:
            library.attach(dict(b.layout))
        library.hwid_channel = CHANNELS.get("hwid-checker") or library.hwid_channel
        await library.refresh_index()
        made = await guard.ensure_automod(guild, CHANNELS.get("mod-log"))
        if made:
            b.made += made
        await guard.load_invites(guild)
    except Exception:
        log.exception("server build")
    log.info("Server build: %s", b.report().replace("\n", " "))
    return b.report()


async def mod_log(text: str):
    ch = CHANNELS.get("mod-log")
    if ch is not None:
        try:
            await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.DiscordException:
            pass


async def watch_phish():
    """Hourly: refresh the scam-domain lists."""
    async with httpx.AsyncClient(timeout=40) as http:
        while True:
            await guard.phish.refresh(http)
            await asyncio.sleep(3600)


async def audit(text: str):
    ch = CHANNELS.get("audit-log")
    if ch is not None:
        try:
            await ch.send(text[:1900], allowed_mentions=discord.AllowedMentions.none())
        except discord.DiscordException:
            pass


@bot.event
async def on_guild_role_update(before, after):
    """Owner re-authorized Gloop with more permissions: build right away, no /setup needed."""
    g = after.guild
    if g.id != settings.guild_id or after not in g.me.roles or before.permissions == after.permissions:
        return
    if not server.missing_permissions(g.me):
        log.info("permissions granted, building the server")
        report = await build_server(g)
        try:
            owner = (g.get_member(settings.owner_id) if settings.owner_id else None) or g.owner
            if owner:
                await owner.send(f"Permissions received. Server built.\n{report}"[:1990])
        except discord.DiscordException:
            pass


@bot.event
async def on_raw_audit_log_entry(payload):
    if payload.guild_id == settings.guild_id:
        try:
            await guard.on_audit(payload)
        except Exception:
            log.exception("anti-nuke")


@bot.event
async def on_message_delete(message):
    if message.guild and message.guild.id == settings.guild_id and not message.author.bot:
        await audit(f"Message by {message.author.mention} deleted in {message.channel.mention}:\n>>> {message.content[:1500] or '(no text)'}"
                    + "".join(f"\n{a.filename}" for a in message.attachments))


@bot.event
async def on_message_edit(before, after):
    if after.guild and after.guild.id == settings.guild_id and not after.author.bot and before.content != after.content:
        await audit(f"{after.author.mention} edited in {after.channel.mention} ({after.jump_url}):\n**Before:** {before.content[:800]}\n**After:** {after.content[:800]}")
        try:
            await guard.on_message(after)
        except Exception:
            log.exception("guard edit")


@bot.event
async def on_member_update(before, after):
    if after.guild.id != settings.guild_id or before.roles == after.roles:
        return
    added = [r.name for r in after.roles if r not in before.roles]
    removed = [r.name for r in before.roles if r not in after.roles]
    await audit(f"{after.mention} roles" + (f" +{', '.join(added)}" if added else "") + (f" -{', '.join(removed)}" if removed else ""))


@bot.event
async def on_member_ban(guild, user):
    if guild.id == settings.guild_id:
        await mod_log(f"**{user}** was banned.")


@bot.event
async def on_auto_moderation_action_execution(payload):
    pass  # AutoMod already posts its own alert into #mod-log


@bot.event
async def on_member_join(member):
    if member.guild.id != settings.guild_id or member.bot:
        return
    await guard.on_join(member)
    if guard.raid.active() and member.guild.get_member(member.id) is None:
        return
    await mod_log(f"Join: {member.mention} (account created {member.created_at:%Y-%m-%d}).")


_codes: dict[int, str] = {}


async def verify_click(interaction):
    """#verify button: account checks, then a code modal, then the Verified role."""
    member, guild = interaction.user, interaction.guild
    role = discord.utils.get(guild.roles, name=server.VERIFIED)
    if role is None:
        return await interaction.response.send_message("Verification isn't set up yet. Ask a moderator.", ephemeral=True)
    if role in getattr(member, "roles", []):
        return await interaction.response.send_message("You're already verified.", ephemeral=True)
    why = server.refuse_reason(member, settings.verify_min_age_days, guard.raid.active())
    if why:
        await mod_log(f"Verification refused: {member.mention}. {why}")
        return await interaction.response.send_message(why, ephemeral=True)
    code = server.new_code()
    _codes[member.id] = code

    async def passed(i2):
        try:
            await member.add_roles(role, reason="Gloop verification")
        except discord.DiscordException:
            return await i2.response.send_message("I couldn't give you the role. A moderator has been notified.", ephemeral=True)
        _codes.pop(member.id, None)
        score, signals = security.risk(member)
        await mod_log(f"Verified: {member.mention}" + (f" (risk {score}: {', '.join(signals)})" if score >= 3 else ""))
        await i2.response.send_message("Verified. Welcome. Start with the knowledge base and `/search`.", ephemeral=True)

    await interaction.response.send_modal(server.CodeModal(code, passed))


async def kick_unverified():
    """Every 30 minutes: remove members who joined after verification went live and never verified."""
    while True:
        await asyncio.sleep(1800)
        hours, since = settings.verify_kick_hours, kb.get_meta("verify_since")
        guild = bot.get_guild(settings.guild_id)
        if not hours or not since or guild is None:
            continue
        role = discord.utils.get(guild.roles, name=server.VERIFIED)
        start = datetime.fromisoformat(since)
        now = discord.utils.utcnow()
        for m in list(guild.members):
            if m.bot or role is None or role in m.roles or not m.joined_at or m.joined_at < start:
                continue
            if (now - m.joined_at).total_seconds() > hours * 3600:
                try:
                    await m.kick(reason=f"Gloop: not verified within {hours} hours")
                    await mod_log(f"Removed {m} (not verified within {hours} hours).")
                except discord.DiscordException:
                    pass


@bot.event
async def on_member_remove(member):
    if member.guild.id == settings.guild_id:
        await mod_log(f"**{member}** left.")


async def watch_news():
    """Every 20 minutes: post new items from the news feeds."""
    async with httpx.AsyncClient(timeout=25) as http:
        while True:
            first = not kb.get_meta("news_started")
            try:
                n = await news.run_once(http, kb, CHANNELS, first_run=first)
                kb.set_meta("news_started", "1")
                if n:
                    log.info("news: posted %s item(s)", n)
            except Exception:
                log.exception("news")
            await asyncio.sleep(1200)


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
    names = [t.name for t in getattr(thread, "applied_tags", []) or []]
    if thread.parent.name == "help":
        await asyncio.sleep(2)
        related = [t for t in kb.search(thread.name, limit=4) if t.discord_id]
        if related:
            lines = "\n".join(f"- [{t.label}]({library.link(t.discord_id)})" for t in related)
            await thread.send(f"These knowledge-base threads may already cover it:\n{lines}", allowed_mentions=discord.AllowedMentions.none())
        return
    if thread.parent.name != forum.KB_FORUM:
        return
    section = next((s.slug for s in forum.SECTIONS if s.name in names), "general")
    await asyncio.sleep(2)  # the starter message arrives just after the thread
    try:
        starter = await thread.fetch_message(thread.id)
        text = starter.content or ""
        author = starter.author.display_name
    except discord.DiscordException:
        text, author = "", "member"
    prefix = next((n for n in names if n in forum.PREFIXES), "Discussion")
    related = [t for t in kb.search(thread.name, limit=4) if t.discord_id != thread.id]
    kb.add(section, prefix, thread.name, text[:300], text, author, author=author, discord_id=thread.id)
    if prefix in ("Question", "Help", "Request") and related:
        lines = "\n".join(f"- [{t.label}]({library.link(t.discord_id)})" for t in related if t.discord_id)
        if lines:
            await thread.send(f"These threads may already cover it:\n{lines}", allowed_mentions=discord.AllowedMentions.none())


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild or message.guild.id != settings.guild_id:
        return
    try:
        if await guard.on_message(message):
            return
        if message.attachments and await scan_files(message):
            return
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


def _channel_key(channel) -> str:
    ch = getattr(channel, "parent", None) or channel
    return next((k for k, v in CHANNELS.items() if getattr(v, "id", None) == ch.id), "")


REUPLOAD_MAX = 25 * 1024 * 1024   # bot upload limit on a non-boosted server


def _needs_scan(a) -> bool:
    media = (a.content_type or "").startswith(("image/", "video/", "audio/"))
    disguised = a.filename.lower().endswith(tuple("." + e for e in scanner.EXEC_EXT | scanner.SCRIPT_EXT))
    return a.size <= scanner.MAX_DOWNLOAD and (not media or disguised or a.size > 20_000_000)


async def scan_files(message) -> bool:
    """Quarantine: pull the upload, scan it, re-post only if safe. True = handled (original removed)."""
    todo = [a for a in message.attachments if _needs_scan(a)]
    if not todo:
        return False
    research = _channel_key(message.channel) in RESEARCH_KEYS
    held = all(a.size <= REUPLOAD_MAX for a in message.attachments)
    files = []
    try:
        files = [(a, await a.read()) for a in message.attachments]
    except Exception:
        log.exception("download attachments")
        return False
    text_ext = (".txt", ".json", ".csv", ".md", ".log", ".xml", ".yaml", ".yml", ".ini", ".c", ".cpp", ".h", ".rs", ".asm", ".py")
    if all(a.filename.lower().endswith(text_ext) and a.size < 2_000_000 for a in todo) and \
            all(scanner.inspect(a.filename, d).verdict == "clean" for a, d in files if a in todo):
        return False  # plain text that really is text: no hold, HWID exports and code get read right away
    placeholder = None
    if held:
        try:
            await message.delete()
            names = ", ".join(f"`{a.filename}`" for a in todo)
            wait = "up to 3 minutes" if vt and settings.vt_upload else "a few seconds"
            placeholder = await message.channel.send(f"Scanning {names} from {message.author.mention} ({wait}). The file is posted here once it passes.",
                                                     allowed_mentions=discord.AllowedMentions.none())
        except discord.DiscordException:
            held = False  # can't delete (missing Manage Messages): fall back to scanning in place
    results = []
    for a, data in files:
        if a in todo:
            try:
                results.append((a, await scanner.scan(a.filename, data, vt=vt, deep=settings.vt_upload)))
            except Exception:
                log.exception("scan %s", a.filename)
    bad = [r for _, r in results if r.verdict == "malicious" or (r.verdict == "risky" and not research)]
    risky = [r for _, r in results if r.verdict == "risky" and research]
    if bad:
        text = "\n\n".join(scanner.report(r, message.author.mention, True) for r in bad)
        if not held:
            try:
                await message.delete()
            except discord.DiscordException:
                pass
        if placeholder:
            await placeholder.edit(content=text[:1990])
        else:
            await message.channel.send(text[:1990], allowed_mentions=discord.AllowedMentions.none())
        if any(r.verdict == "malicious" for r in bad):
            try:
                await message.author.timeout_for(security.SCAM_TIMEOUT, reason="Gloop: posted malware")
            except discord.DiscordException:
                pass
        await mod_log(text[:1800] + f"\nChannel: {message.channel.mention}")
        return True
    note = "\n".join(scanner.report(r, message.author.mention, False) for r in risky)
    if risky:
        note += "\n-# Allowed here because this is a research channel. Only open it in a VM."
    if not held:
        if note:
            await message.reply(note[:1990], mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return False
    ok = "Scanned clean" + (" (static analysis + VirusTotal)" if vt else " (static analysis)")
    head = f"**{message.author.display_name}** ({message.author.mention})" + (f"\n{message.content}" if message.content else "")
    head = head[:1500]
    body = f"{head}\n-# {ok}" + (f"\n{note}" if note else "")
    import io
    await message.channel.send(body[:1990], files=[discord.File(io.BytesIO(d), filename=a.filename, spoiler=a.is_spoiler()) for a, d in files],
                               allowed_mentions=discord.AllowedMentions.none())
    if placeholder:
        try:
            await placeholder.delete()
        except discord.DiscordException:
            pass
    return True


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
    await ctx.respond(f"**{query}**\n{library.search_text(query, section, prefix)}"[:2000], allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="solved", description="Mark this forum thread as solved", guild_ids=GUILDS)
async def cmd_solved(ctx):
    ch = ctx.channel
    if not (isinstance(ch, discord.Thread) and isinstance(ch.parent, discord.ForumChannel)):
        return await ctx.respond("Use /solved inside a forum thread.", ephemeral=True)
    if ctx.author.id != ch.owner_id and not agent.is_admin(ctx.author) and not ch.permissions_for(ctx.author).manage_threads:
        return await ctx.respond("Only the person who started the thread (or a mod) can mark it solved.", ephemeral=True)
    await forum.set_prefix(ch, "Solved")
    kb.set_solved(ch.id)
    await ctx.respond("Marked solved.")


@bot.slash_command(name="rep", description="Someone's reputation (thanks received on forum posts)", guild_ids=GUILDS)
async def cmd_rep(ctx, member: discord.Option(discord.Member, required=False) = None):
    who = member or ctx.author
    await ctx.respond(f"⭐ **{who.display_name}** has **{kb.rep_of(who.id)}** rep. React 👍 🙏 ❤️ or 🔥 on a helpful forum post to give rep.",
                      allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="leaderboard", description="Most helpful members", guild_ids=GUILDS)
async def cmd_leaderboard(ctx):
    rows = kb.leaderboard()
    body = "\n".join(f"{i}. **{name}** · {pts} rep" for i, (name, _uid, pts) in enumerate(rows, 1)) or "No rep given yet."
    await ctx.respond(f"**Leaderboard**\n{body}", allowed_mentions=discord.AllowedMentions.none())


@bot.slash_command(name="about", description="About Gloop", guild_ids=GUILDS)
async def cmd_about(ctx):
    await ctx.respond(
        f"**Gloop** · research and notes bot, {CREDIT}.\n"
        f"- Sits in voice calls and turns what you discuss into forum threads in **{forum.CATEGORY}**, with credits.\n"
        "- Tag **@Gloop** or say **\"hey Gloop\"** in a call to ask anything; it searches the forum and the web.\n"
        "- **/search** everything, **/solved** to close a question, react 👍 on a helpful post to give rep, **/leaderboard**.\n"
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


@bot.slash_command(name="setup", description="Build or repair the whole server: roles, channels, voice, news, forums (admins)", guild_ids=GUILDS)
async def cmd_setup(ctx):
    if not agent.is_admin(ctx.author) and not ctx.author.guild_permissions.manage_guild:
        return await ctx.respond("Admins only.", ephemeral=True)
    await ctx.defer(ephemeral=True)
    report = await build_server(ctx.guild)
    await ctx.respond(report[:1990], ephemeral=True)


if __name__ == "__main__":
    _lock = single_instance()
    bot.run(settings.token)


sec_cmd = bot.create_group("security", "Server security (staff)", guild_ids=GUILDS)


def _staff(user) -> bool:
    return agent.is_admin(user) or getattr(user, "guild_permissions", None) and user.guild_permissions.manage_guild


@sec_cmd.command(name="audit", description="Check the server's security settings")
async def cmd_sec_audit(ctx):
    if not _staff(ctx.author):
        return await ctx.respond("Staff only.", ephemeral=True)
    lines = security.audit_report(ctx.guild)
    lines.append(f"{'✅' if vt else '⚠️'} File scanning: local checks" + (" + VirusTotal" + (" deep scan" if settings.vt_upload else " hash lookup") if vt else " only (add VT_API_KEY for VirusTotal)"))
    lines.append(f"✅ Scam domains loaded: {len(guard.phish.domains):,}")
    lines.append(("🚨 Raid lockdown ACTIVE" if guard.raid.active() else "✅ No raid lockdown"))
    await ctx.respond("**Security audit**\n" + "\n".join(lines), ephemeral=True)


@sec_cmd.command(name="lockdown", description="Lock the server now: pause invites, max verification, kick new accounts")
async def cmd_lockdown(ctx):
    if not _staff(ctx.author):
        return await ctx.respond("Staff only.", ephemeral=True)
    await ctx.defer(ephemeral=True)
    await guard.lockdown(ctx.guild, f"manual, by {ctx.author}")
    await ctx.respond("Locked down. /security unlock to lift it.", ephemeral=True)


@sec_cmd.command(name="unlock", description="Lift a raid lockdown")
async def cmd_unlock(ctx):
    if not _staff(ctx.author):
        return await ctx.respond("Staff only.", ephemeral=True)
    await ctx.defer(ephemeral=True)
    if not guard.raid.locked_until:
        guard.raid.locked_until = 1  # lets unlock() restore invites even after a restart
    await guard.unlock(ctx.guild)
    await ctx.respond("Unlocked.", ephemeral=True)


@sec_cmd.command(name="trust", description="Owner: let a member do admin actions without anti-nuke stepping in")
async def cmd_trust(ctx, member: discord.Member, trust: bool = True):
    if ctx.author.id not in (ctx.guild.owner_id, settings.owner_id):
        return await ctx.respond("Only the server owner can change who is trusted.", ephemeral=True)
    ids = {x for x in (kb.get_meta("trusted", "") or "").split(",") if x}
    (ids.add if trust else ids.discard)(str(member.id))
    kb.set_meta("trusted", ",".join(sorted(ids)))
    await ctx.respond(f"{'Trusted' if trust else 'No longer trusted'}: {member.mention}", ephemeral=True)


@bot.slash_command(name="teach", description="Add something you know to the knowledge base, credited to you", guild_ids=GUILDS)
async def cmd_teach(ctx, title: discord.Option(str, max_length=90), content: discord.Option(str, max_length=4000),
                    section: discord.Option(str, choices=[s.slug for s in forum.SECTIONS], required=False) = "general",
                    prefix: discord.Option(str, choices=["Contribution", "Tutorial", "Information", "Source"], required=False) = "Contribution"):
    await ctx.defer(ephemeral=True)
    topic = {"title": title, "section": section, "prefix": prefix, "summary": content, "speakers": [ctx.author.display_name], "source": "member"}
    link = await library.write_topic(topic, {ctx.author.display_name: ctx.author.id}, extra_prefixes=(), author=ctx.author.display_name)
    await ctx.respond(f"Added to the knowledge base: {link}", ephemeral=True)
