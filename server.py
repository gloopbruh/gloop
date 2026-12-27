"""Builds and maintains the server from one blueprint.

Layout is deliberately lean, the way long-running developer communities are set up: a public INFORMATION
category with rules and verification, and everything else visible only to verified members.

Re-running only adds what is missing. The one exception is the move off the first (oversized) layout:
channels and roles that Gloop itself created and nobody has used are removed, and knowledge threads from the old
forums are re-posted into #knowledge-base. Anything a human created or posted in is never deleted.
"""
import datetime as dt
import logging
import random
import re
from dataclasses import dataclass, field

import discord

import forum
from config import CREDIT

log = logging.getLogger("gloop-server")

LAYOUT_VERSION = 2
VERIFIED = "Verified"
STAFF = ("Admin", "Moderator")


@dataclass(frozen=True)
class Role:
    name: str
    color: int
    hoist: bool = False
    about: str = ""


ROLES = [
    Role("Admin", 0xC0392B, hoist=True),
    Role("Moderator", 0x2E86C1, hoist=True),
    Role("Trusted", 0x8E44AD, hoist=True, about="Long-standing members with a record of quality contributions."),
    Role(VERIFIED, 0x7F8C8D),
]
OLD_MEMBER_ROLE = "Member"   # first layout's member role; renamed to Verified


@dataclass(frozen=True)
class Chan:
    name: str
    kind: str = "text"          # text | news | forum | voice
    topic: str = ""
    readonly: bool = False      # members read, only staff and Gloop post
    slowmode: int = 0
    tags: tuple = ()
    unverified_only: bool = False

    @property
    def key(self) -> str:
        return re.sub(r"^[^a-zA-Z0-9]+", "", self.name).strip("-").lower().replace(" ", "-") or self.name

    @property
    def discord_name(self) -> str:
        return self.name if self.kind == "voice" else self.name.lower().replace(" ", "-")


@dataclass(frozen=True)
class Category:
    name: str
    channels: list = field(default_factory=list)
    public: bool = False        # visible before verification
    staff_only: bool = False


BLUEPRINT = [
    Category("INFORMATION", [
        Chan("rules", topic="Server rules. Read before verifying.", readonly=True),
        Chan("announcements", "news", "Announcements from the staff.", readonly=True),
        Chan("verify", topic="Verify here to unlock the server.", readonly=True, unverified_only=True),
    ], public=True),
    Category("COMMUNITY", [
        Chan("general", topic="General discussion. Keep it civil.", slowmode=3),
        Chan("off-topic", topic="Anything unrelated to development.", slowmode=3),
        Chan("projects", "forum", "Releases, sources, write-ups and research. One post per project. Credit others.",
             tags=("Release", "Source", "Research", "Tool", "Work in Progress")),
        Chan("news", "news", "Research blogs, advisories and tool releases. Posted automatically.", readonly=True),
    ]),
    Category("DEVELOPMENT", [
        Chan("reverse-engineering", topic="Disassembly, debugging, decompilation, protocols, anti-tamper."),
        Chan("windows-internals", topic="Kernel, drivers, hypervisors, Windows internals."),
        Chan("hardware", topic="Firmware, devices, identifiers, serials, embedded."),
        Chan("ai-development", topic="Building with AI models and agents: tooling, pipelines, automation."),
        Chan("programming", topic="C, C++, C#, Rust, assembly."),
        Chan("help", "forum", "One post per problem. Include what you tried, the exact error, and your environment.",
             tags=("Windows", "Kernel", "Hardware", "Reversing", "Programming", "AI", "Needs Info", "Solved")),
        Chan("hwid-checker", topic="HWID Checker releases. Post an export and Gloop reads it."),
    ]),
    Category("VOICE", [
        Chan("Lounge", "voice"),
        Chan("Development", "voice"),
        Chan("Development 2", "voice"),
        Chan("AFK", "voice"),
    ]),
    Category("STAFF", [
        Chan("mod-chat", topic="Staff only."),
        Chan("mod-log", topic="Gloop: security actions, scans, joins, verifications."),
        Chan("audit-log", topic="Gloop: edits, deletes, role changes."),
        Chan("Staff", "voice"),
    ], staff_only=True),
]
BY_KEY = {ch.key: ch for cat in BLUEPRINT for ch in cat.channels}
NO_RECORD = {"AFK", "Staff"}

RULES = """# {server}
A community for developers working in reverse engineering, Windows internals, hardware, and building with AI.

## Rules
**1. Respect.** No harassment, hate speech, slurs or personal attacks. Argue with the work, not the person.
**2. No selling, trading or advertising.** No paid services, no "DM me" offers, no shop links, no invites to other servers.
**3. No malware.** Never post live malicious files or links. Samples for analysis go in a password-protected archive with the password stated. Every upload is scanned before anyone can download it.
**4. No personal data.** No doxxing, no leaked databases, no unmasked serials or identifiers belonging to anyone else. Mask your own.
**5. Credit your sources.** Passing off someone else's code, research or release as your own gets you removed.
**6. Do the work first.** Search the knowledge base and the docs, then ask with what you tried. Low-effort requests are deleted.
**7. Stay on topic.** Problems go in <#{help}>, releases and write-ups in <#{projects}>, everything else in <#{offtopic}>.
**8. No begging** for tools, access, roles or invites.
**9. No NSFW, gore or shock content.** Including names and avatars.
**10. English in public channels**, so moderators can read it.
**11. Voice may be recorded** by Gloop to write up the knowledge base. Opt out from the notice it posts.
**12. Staff have the final say.** Appeal calmly by DM to a moderator.

## Enforcement
Warnings, timeouts and bans scale with the offense. Scams, malware, doxxing and selling are an immediate ban.

## Getting started
Verify in <#{verify}>. Then search with `/search`, read <#{kb}>, and tag @Gloop with questions or with something you know.

-# {server} · Gloop {credit}"""

VERIFY_TEXT = """# Verification
Press **Verify** and enter the code shown. Verifying means you accept the rules in <#{rules}>.
Accounts younger than {days} days cannot verify yet. Unverified members are removed after {hours} hours.
-# Gloop {credit}"""


def missing_permissions(me) -> list[str]:
    p = me.guild_permissions
    if p.administrator:
        return []
    need = {"Manage Roles": p.manage_roles, "Manage Channels": p.manage_channels, "Manage Threads": p.manage_threads,
            "Manage Messages": p.manage_messages, "View Audit Log": p.view_audit_log, "Kick Members": p.kick_members,
            "Moderate Members": p.moderate_members, "Manage Server": p.manage_guild}
    return [k for k, ok in need.items() if not ok]


def invite_url(app_id: int) -> str:
    return f"https://discord.com/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands&permissions=8"


# ---------- verification ----------
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_code(n: int = 5) -> str:
    return "".join(random.choice(CODE_CHARS) for _ in range(n))


def refuse_reason(member, min_age_days: int, raid_active: bool, now=None) -> str | None:
    """Why this member may not verify right now (None = allowed)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if raid_active:
        return "Verification is paused while the server is in lockdown. Try again later."
    age = (now - member.created_at).days
    if age < min_age_days:
        return f"Your account is {age} day(s) old. Accounts must be at least {min_age_days} days old to join. Try again later."
    return None


class VerifyView(discord.ui.View):
    """Persistent Verify button in #verify. bot.py sets VerifyView.handler."""
    handler = None

    def __init__(self):
        super().__init__(timeout=None)
        b = discord.ui.Button(label="Verify", style=discord.ButtonStyle.success, custom_id="gloop:verify")
        b.callback = self._click
        self.add_item(b)

    async def _click(self, interaction):
        if VerifyView.handler:
            await VerifyView.handler(interaction)


class CodeModal(discord.ui.Modal):
    def __init__(self, code: str, on_pass):
        super().__init__(discord.ui.InputText(label=f"Type this code: {code}", min_length=len(code), max_length=len(code)),
                         title="Verification")
        self.code, self.on_pass = code, on_pass

    async def callback(self, interaction):
        if (self.children[0].value or "").strip().upper() == self.code:
            await self.on_pass(interaction)
        else:
            await interaction.response.send_message("Wrong code. Press Verify to try again.", ephemeral=True)


# ---------- builder ----------
class Builder:
    def __init__(self, guild, kb, library=None):
        self.g, self.kb, self.library = guild, kb, library
        self.made: list[str] = []
        self.failed: list[str] = []
        self.removed: list[str] = []
        self.kept: list[str] = []
        self.layout: dict = {}

    async def _try(self, label: str, coro):
        try:
            out = await coro
            self.made.append(label)
            return out
        except discord.DiscordException as e:
            self.failed.append(f"{label} ({e.__class__.__name__})")
            log.warning("setup %s: %s", label, e)
            return None

    # roles
    async def roles(self) -> dict:
        have = {r.name: r for r in self.g.roles}
        if VERIFIED not in have and OLD_MEMBER_ROLE in have:
            try:
                await have[OLD_MEMBER_ROLE].edit(name=VERIFIED, reason="Gloop layout v2")
                have[VERIFIED] = have.pop(OLD_MEMBER_ROLE)
                have[VERIFIED].name = VERIFIED
            except (discord.DiscordException, AttributeError):
                pass
        for r in ROLES:
            if r.name in have:
                continue
            perms = (discord.Permissions(administrator=True) if r.name == "Admin" else
                     discord.Permissions(kick_members=True, ban_members=True, manage_messages=True, manage_threads=True, moderate_members=True,
                                         mute_members=True, move_members=True, view_audit_log=True, manage_nicknames=True)
                     if r.name == "Moderator" else discord.Permissions.none())
            made = await self._try(f"role {r.name}", self.g.create_role(name=r.name, colour=discord.Colour(r.color), hoist=r.hoist,
                                                                         mentionable=False, permissions=perms, reason="Gloop server setup"))
            if made:
                have[r.name] = made
        return have

    # permissions
    def _staff(self, roles):
        return [roles[n] for n in STAFF if n in roles]

    def category_overwrites(self, cat: Category, roles: dict) -> dict:
        everyone, me, ver = self.g.default_role, self.g.me, roles.get(VERIFIED)
        ow = {me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_messages=True, manage_threads=True,
                                              manage_channels=True, connect=True)}
        if cat.staff_only:
            ow[everyone] = discord.PermissionOverwrite(view_channel=False)
        elif cat.public:
            ow[everyone] = discord.PermissionOverwrite(view_channel=True, send_messages=False, add_reactions=False,
                                                       create_public_threads=False, send_messages_in_threads=False)
        else:
            ow[everyone] = discord.PermissionOverwrite(view_channel=False)
            if ver is not None:
                ow[ver] = discord.PermissionOverwrite(view_channel=True)
        for s in self._staff(roles):
            ow[s] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True)
        return ow

    def overwrites(self, cat: Category, ch: Chan, roles: dict) -> dict:
        ow = dict(self.category_overwrites(cat, roles))
        ver = roles.get(VERIFIED)
        if ch.unverified_only and ver is not None:
            ow[ver] = discord.PermissionOverwrite(view_channel=False)
        if ch.readonly and not cat.public and ver is not None:
            ow[ver] = discord.PermissionOverwrite(view_channel=True, send_messages=False, create_public_threads=False,
                                                  send_messages_in_threads=False, add_reactions=True)
        return ow

    def member_overwrites(self, roles: dict) -> dict:
        return self.category_overwrites(Category("members"), roles)

    # channels
    def _find(self, category, ch: Chan):
        names = {ch.discord_name, ch.name, ch.key}
        here = [x for x in getattr(category, "channels", []) or [] if x.name in names]
        return here[0] if here else next((x for x in self.g.channels if x.name in names and not isinstance(x, discord.CategoryChannel)), None)

    async def _make(self, c, ch: Chan, ow: dict):
        why = "Gloop server setup"
        if ch.kind == "voice":
            return await self._try(f"voice {ch.name}", self.g.create_voice_channel(ch.name, category=c, overwrites=ow, reason=why))
        if ch.kind == "forum":
            tags = [discord.ForumTag(name=t) for t in ch.tags][:20]
            made = await self._try(f"forum {ch.name}", self.g.create_forum_channel(ch.discord_name, category=c, topic=ch.topic, overwrites=ow,
                                                                                   available_tags=tags, reason=why))
            if made is None:  # forums need a Community server: text channel until Community is on
                self.failed.pop()
                made = await self._try(f"#{ch.name}", self.g.create_text_channel(ch.discord_name, category=c, overwrites=ow, topic=ch.topic, reason=why))
            return made
        kw = {"topic": ch.topic} if ch.topic else {}
        made = await self._try(f"#{ch.name}", self.g.create_text_channel(ch.discord_name, category=c, overwrites=ow, slowmode_delay=ch.slowmode,
                                                                          reason=why, **kw))
        if made is not None and ch.kind == "news":
            try:
                await made.edit(type=discord.ChannelType.news)
            except discord.DiscordException:
                pass
        return made

    async def channels(self, roles: dict, repair: bool = False) -> dict:
        out = {}
        for cat in BLUEPRINT:
            c = discord.utils.get(self.g.categories, name=cat.name)
            if c is None:
                c = await self._try(f"category {cat.name}", self.g.create_category(cat.name, overwrites=self.category_overwrites(cat, roles),
                                                                                   reason="Gloop server setup"))
                if c is None:
                    continue
            elif repair:
                await self._fix(c, self.category_overwrites(cat, roles), f"category {cat.name}")
            out[f"cat:{cat.name}"] = c
            for ch in cat.channels:
                found = self._find(c, ch)
                if found is None:
                    found = await self._make(c, ch, self.overwrites(cat, ch, roles))
                elif repair:
                    await self._fix(found, self.overwrites(cat, ch, roles), ch.name, category=c)
                if found is not None:
                    out[ch.key] = found
        return out

    async def _fix(self, obj, ow: dict, label: str, category=None):
        try:
            kw = {"overwrites": ow, "reason": "Gloop layout v2"}
            if category is not None and getattr(obj, "category", None) != category:
                kw["category"] = category
            await obj.edit(**kw)
        except discord.DiscordException as e:
            self.failed.append(f"permissions {label} ({e.__class__.__name__})")

    def kb_forum(self):
        return next((v for k, v in self.layout.items() if k != "hwid"), None)

    async def knowledge(self, roles: dict, repair: bool):
        ow = self.member_overwrites(roles)
        try:
            self.layout = await forum.ensure_layout(self.g, overwrites=ow)
        except discord.DiscordException as e:
            self.failed.append(f"knowledge base ({e.__class__.__name__})")
            return
        if self.library is not None:
            self.library.attach(dict(self.layout))
        if repair and self.kb_forum() is not None:
            cat = discord.utils.get(self.g.categories, name=forum.CATEGORY)
            if cat is not None:
                await self._fix(cat, ow, "category KNOWLEDGE")
            await self._fix(self.kb_forum(), ow, forum.KB_FORUM)

    # first-layout cleanup
    def keep_names(self) -> set[str]:
        names = {cat.name for cat in BLUEPRINT} | {forum.CATEGORY, forum.KB_FORUM}
        return names | {ch.discord_name for ch in BY_KEY.values()}

    async def _bot_created(self, action) -> set[int]:
        ids = set()
        try:
            async for e in self.g.audit_logs(limit=1000, user=self.g.me, action=action):
                if getattr(e, "target", None) is not None:
                    ids.add(e.target.id)
        except discord.DiscordException as e:
            self.failed.append(f"read audit log ({e.__class__.__name__})")
        return ids

    async def _threads(self, ch) -> list:
        threads = list(getattr(ch, "threads", []) or [])
        try:
            threads += [t async for t in ch.archived_threads(limit=200)]
        except (discord.DiscordException, AttributeError):
            pass
        return threads

    async def _human_used(self, ch) -> bool:
        me = self.g.me.id
        kind = getattr(ch, "type", None)
        if kind in (discord.ChannelType.voice, discord.ChannelType.stage_voice):
            return bool(getattr(ch, "members", []))
        if kind == discord.ChannelType.forum:
            return any(t.owner_id != me for t in await self._threads(ch))
        try:
            async for m in ch.history(limit=100):
                if not m.author.bot:
                    return True
        except discord.DiscordException:
            return True
        return False

    async def _move_knowledge(self, ch):
        """Re-post Gloop's own knowledge threads from an old forum into #knowledge-base."""
        if self.library is None or getattr(ch, "type", None) != discord.ChannelType.forum:
            return
        for t in await self._threads(ch):
            rec = self.kb.by_discord(t.id)
            if rec is not None:
                try:
                    await self.library.republish(rec)
                except Exception as e:
                    log.warning("republish %s: %s", rec.id, e)

    async def cleanup(self):
        keep = self.keep_names()
        created = await self._bot_created(discord.AuditLogAction.channel_create)
        cats = []
        for ch in list(self.g.channels):
            if ch.id not in created or ch.name in keep:
                continue
            if getattr(ch, "type", None) == discord.ChannelType.category:
                cats.append(ch)
                continue
            if await self._human_used(ch):
                self.kept.append(ch.name)
                continue
            await self._move_knowledge(ch)
            try:
                await ch.delete(reason="Gloop layout v2: unused channel from the first layout")
                self.removed.append(ch.name)
            except discord.DiscordException as e:
                self.failed.append(f"delete {ch.name} ({e.__class__.__name__})")
        removed_ids = set()
        for c in cats:
            if not [x for x in self.g.channels if getattr(x, "category_id", None) == c.id and x.name not in self.removed]:
                try:
                    await c.delete(reason="Gloop layout v2: empty category")
                    self.removed.append(c.name)
                    removed_ids.add(c.id)
                except discord.DiscordException:
                    pass
            else:
                self.kept.append(c.name)
        wanted = {r.name for r in ROLES}
        made_roles = await self._bot_created(discord.AuditLogAction.role_create)
        for r in list(self.g.roles):
            if r.id in made_roles and r.name not in wanted and not getattr(r, "managed", False) and not r.is_default():
                try:
                    await r.delete(reason="Gloop layout v2: unused role")
                    self.removed.append(f"@{r.name}")
                except discord.DiscordException:
                    pass

    async def grant_verified(self, roles: dict):
        """Everyone already here when verification is switched on keeps access."""
        ver = roles.get(VERIFIED)
        if ver is None:
            return
        for m in list(getattr(self.g, "members", []) or []):
            if not m.bot and ver not in m.roles:
                try:
                    await m.add_roles(ver, reason="Gloop: member before verification was enabled")
                except discord.DiscordException:
                    pass

    async def settings(self, chans: dict):
        kw = {}
        if getattr(self.g, "verification_level", None) in (None, discord.VerificationLevel.none, discord.VerificationLevel.low):
            kw["verification_level"] = discord.VerificationLevel.medium
        if getattr(self.g, "explicit_content_filter", None) != discord.ContentFilter.all_members:
            kw["explicit_content_filter"] = discord.ContentFilter.all_members
        if chans.get("afk") is not None and self.g.afk_channel is None:
            kw.update(afk_channel=chans["afk"], afk_timeout=900)
        if "COMMUNITY" not in (getattr(self.g, "features", None) or []) and chans.get("rules") is not None and chans.get("mod-chat") is not None:
            kw.update(community=True, rules_channel=chans["rules"], public_updates_channel=chans["mod-chat"])
        if kw:
            await self._try("server settings", self.g.edit(**kw, reason="Gloop server setup"))

    async def post_once(self, key: str, channel, content: str, view=None):
        """One bot post per key, edited in place on later runs."""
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

    async def build(self, min_age_days: int = 7, kick_hours: int = 24) -> dict:
        roles = await self.roles()
        migrate = int(self.kb.get_meta("layout_version", "0") or 0) < LAYOUT_VERSION
        chans = await self.channels(roles, repair=migrate)
        await self.knowledge(roles, repair=migrate)
        await self.settings(chans)
        if "server settings" in self.made:
            chans = await self.channels(roles)   # Community just turned on: forums and announcement channels now allowed
        if migrate and VERIFIED not in roles:
            migrate = False  # role creation failed: don't lock anyone out or clean up; retry next start
        if migrate:
            await self.grant_verified(roles)
            await self.cleanup()
            self.kb.set_meta("layout_version", str(LAYOUT_VERSION))
            self.kb.set_meta("verify_since", dt.datetime.now(dt.timezone.utc).isoformat())
        ids = {k: getattr(chans.get(v), "id", 0) for k, v in (("help", "help"), ("projects", "projects"), ("offtopic", "off-topic"),
                                                               ("verify", "verify"), ("rules", "rules"))}
        ids["kb"] = getattr(self.kb_forum(), "id", 0)
        await self.post_once("rules", chans.get("rules"), RULES.format(server=self.g.name, credit=CREDIT, **ids))
        await self.post_once("verify", chans.get("verify"),
                             VERIFY_TEXT.format(rules=ids["rules"], days=min_age_days, hours=kick_hours or "never", credit=CREDIT), view=VerifyView())
        return chans

    def report(self) -> str:
        out = [f"Created {len(self.made)} item(s)." if self.made else "Layout already in place."]
        if self.removed:
            out.append(f"Removed {len(self.removed)} unused item(s) from the old layout.")
        if self.kept:
            out.append("Kept because people posted in them (delete by hand if unwanted): " + ", ".join(self.kept[:15]))
        if self.failed:
            out.append("Failed: " + ", ".join(self.failed[:8]) + ". Give Gloop Administrator, put its role at the top, then run /setup.")
        return "\n".join(out)
