"""Builds the whole community server from one blueprint: roles, categories, text chats, announcement channels,
news, voice rooms, a stage, staff-only channels, permissions, welcome/rules posts and a role picker.

Safe to run again and again: it only ADDS what is missing. It never deletes, renames or reorders anything
a human made. The Knowledge forums are built by forum.ensure_layout.
"""
import logging
import re
from dataclasses import dataclass, field

import discord

from config import CREDIT, OWNER_HANDLE, OWNER_NAME

log = logging.getLogger("gloop-server")


@dataclass(frozen=True)
class Role:
    name: str
    color: int
    hoist: bool = False        # shown separately in the member list
    mentionable: bool = False
    staff: bool = False
    topic: bool = False        # self-assign in #roles
    emoji: str = ""
    about: str = ""


# Staff and trust roles first (top of the list), then earned levels, then roles people pick themselves.
# Modeled on Reverse Engineering, Hack The Box, TryHackMe, pwn.college and OSDev servers.
ROLES = [
    Role("Admin", 0xE74C3C, hoist=True, staff=True),
    Role("Moderator", 0xE67E22, hoist=True, staff=True),
    Role("Mentor", 0x9B59B6, hoist=True, about="Trusted helpers. Can mark help threads solved."),
    Role("Contributor", 0xF1C40F, hoist=True, about="Earned with write-ups, tools and resources."),
    Role("Event Host", 0x1ABC9C, about="Runs talks, study halls and CTF nights."),
    Role("CTF-Team", 0x2ECC71, mentionable=True, about="Unlocks the CTF War Room."),
    Role("Researcher", 0x1F618D, about="Level 3"),
    Role("Reverser", 0x2980B9, about="Level 2"),
    Role("Novice", 0x3498DB, about="Level 1"),
    Role("Member", 0x95A5A6),
    Role("Reverse Engineering", 0, mentionable=True, topic=True, emoji="🔍", about="Disassembly, debugging, binaries, protocols"),
    Role("Malware Analysis", 0, mentionable=True, topic=True, emoji="🦠", about="Analysis and detection, never distribution"),
    Role("Exploitation", 0, mentionable=True, topic=True, emoji="💥", about="Pwn, exploit dev, CTF binaries"),
    Role("Hardware", 0, mentionable=True, topic=True, emoji="🔌", about="Chips, firmware, embedded, identification"),
    Role("Systems", 0, mentionable=True, topic=True, emoji="⚙️", about="C, C++, Rust, assembly, OS internals"),
    Role("AI Reversing", 0, mentionable=True, topic=True, emoji="🤖", about="LLMs and agents for reading and mapping code"),
    Role("Game Modding", 0, mentionable=True, topic=True, emoji="🎮", about="Modding and engine internals (no cheat selling)"),
    Role("News Pings", 0, mentionable=True, topic=True, emoji="📰", about="Pinged for big news"),
    Role("Event Pings", 0, mentionable=True, topic=True, emoji="📅", about="Pinged for talks and study halls"),
    Role("CTF Pings", 0, mentionable=True, topic=True, emoji="🚩", about="Pinged when we play a CTF"),
    Role("Call Pings", 0, mentionable=True, topic=True, emoji="🎙️", about="Pinged when a group call starts"),
]
TOPIC_ROLES = [r for r in ROLES if r.topic]
STAFF = ("Admin", "Moderator")

HELP_TAGS = ["Windows", "Linux", "macOS", "Android", "Firmware", "x86", "ARM", "MIPS", "Ghidra", "IDA", "Binja", "Needs-Info", "Solved"]


@dataclass(frozen=True)
class Chan:
    name: str                   # display name, emoji prefix allowed
    kind: str = "text"          # text | news (announcement) | forum | voice | stage
    topic: str = ""
    readonly: bool = False      # everyone reads, only staff (and Gloop) post
    slowmode: int = 0
    tags: tuple = ()            # forum tags
    limit: int = 0              # voice user limit
    only_role: str = ""         # visible only to this role (and staff)

    @property
    def key(self) -> str:
        """Stable name used in code: the display name without its emoji prefix."""
        return re.sub(r"^[^a-zA-Z0-9]+", "", self.name).strip("-").lower().replace(" ", "-") or self.name


@dataclass(frozen=True)
class Category:
    name: str
    channels: list = field(default_factory=list)
    staff_only: bool = False


BLUEPRINT = [
    Category("📌 Start Here", [
        Chan("📜-rules", topic="Read before posting.", readonly=True),
        Chan("👋-welcome", topic="What this server is and how it works.", readonly=True),
        Chan("📣-announcements", "news", "Server news from the staff.", readonly=True),
        Chan("🗺️-server-guide", topic="Where everything is, and the best resources to start with.", readonly=True),
        Chan("🎭-roles", topic="Pick your topics. You only get pinged for what you choose.", readonly=True),
    ]),
    Category("📰 News", [
        Chan("🗞️-security-news", "news", "Automatic: security news and advisories.", readonly=True),
        Chan("🔬-research-feed", "news", "Automatic: research blogs and write-ups.", readonly=True),
        Chan("🛠️-tool-releases", "news", "Automatic: Ghidra, IDA, Binary Ninja and other tool releases, plus HWID Checker.", readonly=True),
        Chan("🚩-ctf-calendar", "news", "Automatic: upcoming CTFs and fresh write-ups from CTFtime.", readonly=True),
        Chan("💬-news-discussion", topic="Talk about the news here.", slowmode=10),
    ]),
    Category("💬 Community", [
        Chan("💬-general", topic="Main chat.", slowmode=5),
        Chan("🙋-introductions", topic="Say hi: what you work on and what you want to learn.", slowmode=21600),
        Chan("🖼️-showcase", "forum", "Show what you built, reversed or found. Credit others.", tags=("Tool", "Write-up", "Project", "Research")),
        Chan("💼-careers", "forum", "Jobs, certs, interviews, career questions.", tags=("Question", "Job", "Certification", "Advice")),
        Chan("🎲-off-topic", topic="Anything that isn't research."),
        Chan("🤖-bot-commands", topic="Use /search, /rep, /leaderboard and talk to @Gloop here."),
    ]),
    Category("🧠 Reverse Engineering", [
        Chan("🔍-reversing", topic="Disassembly, debugging, decompilers, file formats, protocols."),
        Chan("🦠-malware-analysis", topic="Analysis and detection only. No live samples, no distribution. Password-zip samples, defang links."),
        Chan("💥-exploitation-pwn", topic="Exploit development, pwn, mitigations. Only on systems you own or are allowed to test."),
        Chan("🎮-game-modding", topic="Modding, engine internals, file formats. No cheat selling, no bypass requests."),
        Chan("📱-mobile-firmware", topic="Android, iOS, firmware images, bootloaders."),
    ]),
    Category("🤖 AI-Assisted Reversing", [
        Chan("🤖-ai-reversing", topic="LLM workflows, MCP servers for IDA and Ghidra, agents that read code."),
        Chan("🧪-prompt-lab", "forum", "Share prompts, pipelines and results.", tags=("Prompt", "Pipeline", "MCP", "Results", "Question")),
    ]),
    Category("🔌 Hardware", [
        Chan("🔌-hardware-id", "forum", "Identify chips, boards and devices. Post HWID Checker exports here.", tags=("Chip-ID", "PCB", "UART-JTAG", "Flash-Dump", "HWID", "Solved")),
        Chan("📟-embedded-iot", topic="Microcontrollers, IoT devices, embedded Linux."),
        Chan("📡-rf-sdr", topic="Radio, SDR, wireless protocols."),
    ]),
    Category("⚙️ Systems Programming", [
        Chan("⚙️-c-cpp", topic="C and C++."),
        Chan("🦀-rust", topic="Rust."),
        Chan("🧩-asm", topic="Assembly: x86, ARM, RISC-V."),
        Chan("🖥️-osdev-kernel", topic="Operating systems, kernels, drivers, bootloaders."),
        Chan("🔗-compilers-linkers", topic="Compilers, linkers, loaders, binary formats."),
    ]),
    Category("🆘 Help", [
        Chan("🆘-re-help", "forum", "Reverse engineering help. Include the hash, the tool, and what you tried.", tags=tuple(HELP_TAGS)),
        Chan("🆘-systems-help", "forum", "Programming and systems help. Include code and the exact error.", tags=tuple(HELP_TAGS)),
    ]),
    Category("📚 Study Group", [
        Chan("📅-schedule", topic="Study halls, talks, CTF weekends.", readonly=True),
        Chan("✍️-writeups", "forum", "CTF and crackme write-ups. Spoiler-tag anything from a live event.", tags=("CTF", "Crackme", "Malware", "Hardware", "Spoilers")),
        Chan("📚-resources", "forum", "Books, courses, papers and tools worth keeping. Say why it is good.", tags=("Book", "Course", "Paper", "Tool", "Video")),
        Chan("🏋️-crackme-of-the-week", topic="New crackme every Monday, reviewed in voice on Sunday."),
    ]),
    Category("🔊 Voice", [
        Chan("🎙️ Study Hall", "voice"),
        Chan("👥 Pair Reversing 1", "voice", limit=4),
        Chan("👥 Pair Reversing 2", "voice", limit=4),
        Chan("🎥 Screen-Share Lab", "voice"),
        Chan("🎤 Talks", "stage", "Workshops and talks"),
        Chan("🚩 CTF War Room", "voice", only_role="CTF-Team"),
        Chan("🎧 Focus Room", "voice"),
        Chan("💤 AFK", "voice"),
    ]),
    Category("🛡️ Staff", [
        Chan("mod-chat", topic="Staff only."),
        Chan("mod-log", topic="Gloop: AutoMod alerts, scanned files, joins and leaves."),
        Chan("audit-log", topic="Gloop: message edits and deletes, role and channel changes."),
        Chan("reports", topic="Member reports."),
        Chan("🛡️ Staff Room", "voice"),
    ], staff_only=True),
]
BY_KEY = {ch.key: ch for cat in BLUEPRINT for ch in cat.channels}

# Gloop never records these (quiet rooms, staff, AFK).
NO_RECORD = {"🎧 Focus Room", "💤 AFK", "🛡️ Staff Room"}

WELCOME = f"""# Welcome
This is a community for people who take software and hardware apart to understand them: **reverse engineering**, **AI-assisted reversing**, **hardware identification**, **low-level programming** and the tools around them.

**How it works**
1. Read <#{{rules}}> and pick your topics in <#{{roles}}>.
2. Say hi in <#{{intro}}>.
3. Stuck? Open a post in <#{{help}}> with a tag. Talk in the research chats, or join a voice room.
4. Gloop sits in calls and turns what we discuss into threads in **📚 Knowledge**, with credit to whoever said it. Search everything with **/search**.
5. Ask **@Gloop** anything. It searches our forum first, then the web.

Everything else is mapped in <#{{guide}}>.

**Help etiquette** (search first, then ask): say what you tried, show the error or the bytes, post code in code blocks, and mark your thread **/solved** when it is.

-# Server and Gloop {CREDIT}."""

RULES = """# Rules
1. **Be decent.** No harassment, slurs, hate or personal attacks. Disagree with ideas, not people.
2. **Learning and research only.** No malware distribution, no doxxing, no selling or trading stolen accounts, keys or data, no attacking systems you do not own or have permission to test.
3. **No piracy or cracked software.** Do not post or request warez, keygens or license bypasses.
4. **Credit people.** If you post someone else's code, write-up or finding, credit and link them. Passing off others' work as your own gets removed.
5. **Search before you ask.** Use /search and the Knowledge forums. Ask in the right channel with details.
6. **Keep it safe.** Defang malicious links (hxxp://), password-protect samples, never post live payloads. Never post your own or anyone's unmasked hardware serials or personal data.
7. **No spam or self-promo** outside #showcase and #resources. No DM advertising.
8. **Calls are recorded for notes.** React ❌ on the recording notice to be left out.
9. **Staff decisions are final.** Talk to a Moderator in DMs if something is wrong.

-# Breaking these gets a warning, a timeout or a ban, depending on how bad it is."""


GUIDE = """# Server guide
**📌 Start Here**: rules, announcements, roles.
**📰 News**: automatic feeds. Security news, research blogs, tool releases, the CTF calendar. Discuss in #news-discussion.
**💬 Community**: general chat, introductions, #showcase and #careers forums.
**🧠 Reverse Engineering / 🤖 AI / 🔌 Hardware / ⚙️ Systems**: topic chats. Pick roles to get pinged.
**🆘 Help**: forums. One post per problem, pick tags, include the hash, tool and what you tried. Mentors mark it Solved.
**📚 Study Group**: schedule, write-ups, curated resources, crackme of the week.
**📚 Knowledge**: Gloop's notes from calls, one thread per topic, credited. Search with /search.
**🔊 Voice**: Study Hall, Pair Reversing (4 max), Screen-Share Lab, Talks (stage), CTF War Room (CTF-Team), Focus Room (never recorded).

**Start with:** Practical Malware Analysis, Ghidra and x64dbg docs, crackmes.one, pwn.college, OALabs on YouTube.

**Security**: every file is scanned for malware, scam links are deleted, and new accounts may need to verify. Never run files from strangers outside a VM."""

SCHEDULE = """# Schedule
**Weekly**
- 🎙️ **Study Hall**: co-working in voice, about 2 hours.
- 🏋️ **Crackme of the Week**: posted Monday, walked through in voice Sunday.

**Every two weeks**
- 🎤 **Talk**: 30 minutes on stage by a member or guest. Notes land in Knowledge.

**Monthly**
- 🚩 **CTF Weekend**: we pick one from #ctf-calendar and play in the War Room, write-ups after.
- 🤖 **AI-RE Lab**: live LLM + Ghidra/IDA session.
- 🔌 **Hardware Teardown**: identify chips from member photos.

Times are posted as Discord Events. Grab **Event Pings** in #roles."""


def roles_text() -> str:
    lines = ["# Pick your topics", "Tap a button to add or remove a role. Topic roles get pinged for that topic only.", ""]
    lines += [f"{r.emoji} **{r.name}**: {r.about}" for r in TOPIC_ROLES]
    return "\n".join(lines)


class RolePicker(discord.ui.View):
    """Persistent buttons in #roles. custom_id = role:<name>, so they keep working after restarts."""

    def __init__(self):
        super().__init__(timeout=None)
        for r in TOPIC_ROLES:
            b = discord.ui.Button(label=r.name, emoji=r.emoji or None, style=discord.ButtonStyle.secondary, custom_id=f"role:{r.name}")
            b.callback = self._toggle(r.name)
            self.add_item(b)

    @staticmethod
    def _toggle(name: str):
        async def cb(interaction: discord.Interaction):
            role = discord.utils.get(interaction.guild.roles, name=name)
            member = interaction.user
            if role is None:
                return await interaction.response.send_message("That role is missing. An admin can run /setup.", ephemeral=True)
            try:
                if role in member.roles:
                    await member.remove_roles(role, reason="Role picker")
                    msg = f"Removed **{name}**."
                else:
                    await member.add_roles(role, reason="Role picker")
                    msg = f"Added **{name}**."
            except discord.Forbidden:
                msg = "I can't change roles yet: my role needs to be above the topic roles, with Manage Roles."
            await interaction.response.send_message(msg, ephemeral=True)
        return cb


def missing_permissions(me) -> list[str]:
    """What Gloop needs to build the server."""
    p = me.guild_permissions
    if p.administrator:
        return []
    need = {"Manage Roles": p.manage_roles, "Manage Channels": p.manage_channels, "Manage Threads": p.manage_threads,
            "Manage Messages": p.manage_messages, "Send Messages": p.send_messages, "Connect": p.connect}
    return [k for k, ok in need.items() if not ok]


def invite_url(app_id: int) -> str:
    """Re-invite link with Administrator, simplest for a bot that builds and runs the server."""
    return f"https://discord.com/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands&permissions=8"


class Builder:
    def __init__(self, guild, kb):
        self.g, self.kb = guild, kb
        self.made: list[str] = []
        self.failed: list[str] = []

    async def _try(self, label: str, coro):
        try:
            out = await coro
            self.made.append(label)
            return out
        except discord.DiscordException as e:
            self.failed.append(f"{label} ({e.__class__.__name__})")
            log.warning("setup %s: %s", label, e)
            return None

    async def roles(self) -> dict:
        have = {r.name: r for r in self.g.roles}
        for r in ROLES:
            if r.name not in have:
                perms = discord.Permissions(administrator=True) if r.name == "Admin" else (
                    discord.Permissions(kick_members=True, ban_members=True, manage_messages=True, manage_threads=True,
                                        moderate_members=True, mute_members=True, move_members=True, view_audit_log=True)
                    if r.name == "Moderator" else discord.Permissions(manage_threads=True) if r.name == "Mentor" else discord.Permissions.none())
                made = await self._try(f"role {r.name}", self.g.create_role(name=r.name, colour=discord.Colour(r.color), hoist=r.hoist,
                                                                             mentionable=r.mentionable, permissions=perms, reason="Gloop server setup"))
                if made:
                    have[r.name] = made
        return have

    def _overwrites(self, cat: Category, ch: Chan, roles: dict) -> dict:
        everyone, me = self.g.default_role, self.g.me
        staff = [roles[n] for n in STAFF if n in roles]
        ow = {me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_messages=True, connect=True,
                                              manage_threads=True, manage_channels=True)}
        if cat.staff_only or ch.only_role:
            ow[everyone] = discord.PermissionOverwrite(view_channel=False)
            for r in staff + ([roles[ch.only_role]] if ch.only_role in roles else []):
                ow[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
        elif ch.readonly:
            ow[everyone] = discord.PermissionOverwrite(view_channel=True, send_messages=False, add_reactions=True,
                                                       create_public_threads=False, send_messages_in_threads=False)
            for r in staff:
                ow[r] = discord.PermissionOverwrite(send_messages=True)
        return ow

    def _find(self, category, ch: Chan):
        names = {ch.name, ch.name.lower().replace(" ", "-"), ch.key}
        pool = list(getattr(category, "channels", []) or []) + list(self.g.channels)
        return next((x for x in pool if x.name in names), None)

    async def _make(self, c, ch: Chan, ow: dict):
        why = "Gloop server setup"
        if ch.kind == "voice":
            kw = {"user_limit": ch.limit} if ch.limit else {}
            return await self._try(f"voice {ch.name}", self.g.create_voice_channel(ch.name, category=c, overwrites=ow, reason=why, **kw))
        if ch.kind == "stage":
            made = await self._try(f"stage {ch.name}", self.g.create_stage_channel(ch.name, category=c, topic=ch.topic or ch.name, overwrites=ow, reason=why))
            if made is None:  # stages need a Community server: fall back to a voice room
                self.failed.pop()
                made = await self._try(f"voice {ch.name}", self.g.create_voice_channel(ch.name, category=c, overwrites=ow, reason=why))
            return made
        if ch.kind == "forum":
            tags = [discord.ForumTag(name=t) for t in ch.tags][:20]
            made = await self._try(f"forum {ch.name}", self.g.create_forum_channel(ch.name, category=c, topic=ch.topic, overwrites=ow,
                                                                                   available_tags=tags, reason=why))
            if made is None:  # forums need a Community server: fall back to a text channel
                self.failed.pop()
                made = await self._try(f"#{ch.name}", self.g.create_text_channel(ch.name, category=c, overwrites=ow, topic=ch.topic, reason=why))
            return made
        kw = {"topic": ch.topic} if ch.topic else {}
        made = await self._try(f"#{ch.name}", self.g.create_text_channel(ch.name, category=c, overwrites=ow, slowmode_delay=ch.slowmode, reason=why, **kw))
        if made is not None and ch.kind == "news":
            try:  # announcement channel (followable from other servers); needs a Community server
                await made.edit(type=discord.ChannelType.news)
            except discord.DiscordException:
                pass
        return made

    async def channels(self, roles: dict) -> dict:
        out = {}
        for cat in BLUEPRINT:
            c = discord.utils.get(self.g.categories, name=cat.name)
            if c is None:
                base = {}
                if cat.staff_only:
                    base = {self.g.default_role: discord.PermissionOverwrite(view_channel=False), self.g.me: discord.PermissionOverwrite(view_channel=True)}
                    base.update({roles[n]: discord.PermissionOverwrite(view_channel=True) for n in STAFF if n in roles})
                c = await self._try(f"category {cat.name}", self.g.create_category(cat.name, overwrites=base, reason="Gloop server setup"))
                if c is None:
                    continue
            for ch in cat.channels:
                found = self._find(c, ch) or await self._make(c, ch, self._overwrites(cat, ch, roles))
                if found is not None:
                    out[ch.key] = found
        return out

    async def post_once(self, key: str, channel, content: str, view=None, pin: bool = True):
        """One bot post per key, edited in place on later runs (no duplicates)."""
        if channel is None or not hasattr(channel, "send"):
            return
        mid = int(self.kb.get_meta(f"post:{key}", "0") or 0)
        if mid:
            try:
                msg = await channel.fetch_message(mid)
                await msg.edit(content=content, view=view)
                return
            except discord.DiscordException:
                pass
        msg = await self._try(f"post {key}", channel.send(content, view=view, allowed_mentions=discord.AllowedMentions.none()))
        if msg:
            self.kb.set_meta(f"post:{key}", str(msg.id))
            if pin:
                try:
                    await msg.pin()
                except discord.DiscordException:
                    pass

    async def settings(self, chans: dict):
        """Like the big servers: Community on, High verification, scan all media, AFK room. Needs Manage Server."""
        kw = {}
        if getattr(self.g, "verification_level", None) not in (discord.VerificationLevel.high, discord.VerificationLevel.highest):
            kw["verification_level"] = discord.VerificationLevel.high
        if getattr(self.g, "explicit_content_filter", None) != discord.ContentFilter.all_members:
            kw["explicit_content_filter"] = discord.ContentFilter.all_members
        if chans.get("afk") is not None and self.g.afk_channel is None:
            kw.update(afk_channel=chans["afk"], afk_timeout=900)
        if "COMMUNITY" not in (getattr(self.g, "features", None) or []) and chans.get("rules") is not None and chans.get("mod-chat") is not None:
            kw.update(community=True, rules_channel=chans["rules"], public_updates_channel=chans["mod-chat"])
        if kw:
            await self._try("server settings", self.g.edit(**kw, reason="Gloop server setup"))

    async def build(self) -> dict:
        roles = await self.roles()
        chans = await self.channels(roles)
        before = bool(chans.get("talks")) and getattr(chans["talks"], "kind", None)
        await self.settings(chans)
        if "server settings" in self.made and before != "stage":
            chans = await self.channels(roles)  # Community just turned on: announcement/forum/stage channels now allowed
        ids = {k: getattr(chans.get(v), "id", 0) for k, v in (("rules", "rules"), ("roles", "roles"), ("intro", "introductions"),
                                                               ("help", "re-help"), ("guide", "server-guide"))}
        await self.post_once("welcome", chans.get("welcome"), WELCOME.format(**ids))
        await self.post_once("rules", chans.get("rules"), RULES)
        await self.post_once("guide", chans.get("server-guide"), GUIDE)
        await self.post_once("roles", chans.get("roles"), roles_text(), view=RolePicker())
        await self.post_once("schedule", chans.get("schedule"), SCHEDULE)
        return chans

    def report(self) -> str:
        done = f"✅ Created {len(self.made)} item(s)." if self.made else "✅ Everything was already in place."
        bad = ("\n⚠️ Couldn't create: " + ", ".join(self.failed[:10]) + ("…" if len(self.failed) > 10 else "")
               + "\nGive Gloop's role **Administrator** (or Manage Roles + Manage Channels) and run /setup again.") if self.failed else ""
        return done + bad


def welcome_member_text(member, roles_channel_id: int | None) -> str:
    where = f"<#{roles_channel_id}>" if roles_channel_id else "#roles"
    return f"👋 Welcome {member.mention}! Pick your topics in {where}, then say hi. Ask **@Gloop** anything."


OWNER_NOTE = f"Built and run by {OWNER_NAME} (@{OWNER_HANDLE})."
