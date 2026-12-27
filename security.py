"""Server security, modeled on Wick / Security Bot / Beemo and Discord's own tools.

- AutoMod: native Discord rules (spam, slurs/sexual presets, mention spam, invite + scam keywords), alerts to #mod-log.
- Scam links: live phishing-domain lists (Sinking Yachts + community lists, refreshed hourly), shortener unwrapping,
  punycode and lookalike domains (disc0rd, steamcommunlty...), Discord invites to other servers.
- Hacked-account spam: same message in 3+ channels within 10 s, or mass mentions -> timeout + delete everywhere.
- Raids: 10 joins in 10 s or 20 in 60 s -> lockdown (pause invites, highest verification), kick fresh accounts that join
  during it, auto-unlock after 30 quiet minutes.
- Anti-nuke: watches the audit log. Mass deletes/bans/kicks, bot adds, webhooks and admin grants by anyone not
  trusted -> roles stripped, bot kicked, webhook deleted, owner DM'd.
- New-account risk score logged on join.
Pure logic lives in small functions (tested). Discord calls are in Guard.
"""
import asyncio
import datetime as dt
import logging
import re
import time
import unicodedata
from collections import defaultdict, deque
from urllib.parse import urlparse

import discord

log = logging.getLogger("gloop-security")

# ---------- thresholds (research defaults) ----------
RAID_WINDOWS = ((10, 10), (60, 20))          # (seconds, joins)
RAID_QUIET_UNLOCK = 30 * 60
RAID_KICK_AGE_DAYS = 7
SPAM_CHANNELS, SPAM_WINDOW = 3, 10           # same text in 3+ channels within 10 s
SPAM_REPEAT = 5                              # or 5 identical messages within 30 s
MASS_MENTIONS = 6
SPAM_TIMEOUT = dt.timedelta(hours=1)
SCAM_TIMEOUT = dt.timedelta(hours=1)
NUKE_WINDOW = 600
NUKE_LIMITS = {"channel_delete": 3, "role_delete": 3, "ban": 3, "kick": 5, "channel_create": 8, "role_create": 8, "member_prune": 1}
NUKE_INSTANT = {"bot_add", "webhook_create"}
DANGEROUS_PERMS = ("administrator", "manage_guild", "manage_roles", "ban_members", "manage_webhooks", "manage_channels")

PHISH_LISTS = [
    ("https://phish.sinking.yachts/v2/all", "json"),
    ("https://raw.githubusercontent.com/nikolaischunk/discord-phishing-links/main/txt/domain-list.txt", "text"),
    ("https://raw.githubusercontent.com/Discord-AntiScam/scam-links/main/list.txt", "text"),
]
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "cutt.ly", "is.gd", "rebrand.ly", "ow.ly", "shorturl.at", "rb.gy", "t.ly", "tiny.cc", "s.id", "v.gd"}
PROTECTED = ["discord.com", "discord.gg", "discordapp.com", "discord.media", "discordapp.net", "steamcommunity.com",
             "steampowered.com", "github.com", "epicgames.com", "roblox.com", "x.com", "twitter.com", "paypal.com"]
BRAND_WORDS = ("discord", "steam", "nitro", "epicgames")
SCAM_PHRASES = re.compile(r"(free\s*nitro|nitro\s*(gift|giveaway|for\s*free)|steam\s*(gift|giveaway)|gift\s*for\s*you.*nitro|"
                          r"\b(airdrop|claim\s+your\s+(reward|prize))\b|i('m| am)\s+leaving\s+cs|accidentally\s+reported)", re.I)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>()\"']+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:gg|com|net|org|ru|xyz|io|me|co|link|click|gift|shop|site|online|top|info)(?:/[^\s<>()\"']*)?", re.I)
INVITE_RE = re.compile(r"(?:discord(?:app)?\.(?:gg|com/invite|io|me|li)|dsc\.gg|discord\.gg)/([a-z0-9-]{2,32})", re.I)

AUTOMOD_INVITE_REGEX = r"discord(?:app)?\.(?:gg|com/invite|io|me|li)/\S+"
AUTOMOD_SCAM_KEYWORDS = ["*free nitro*", "*nitro gift*", "*steam gift*", "*nitro for free*", "*claim your nitro*", "*@everyone free*"]
AUTOMOD_SCAM_REGEX = [r"\[[^\]]*\]\(https?://[^)]+\)"]   # masked links: [discord.com](evil.site)


# ---------- pure helpers ----------
def host_of(url: str) -> str:
    u = url if "://" in url else "http://" + url
    try:
        h = (urlparse(u).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def urls_in(text: str) -> list[str]:
    return [m.group(0).rstrip(".,;:!?*_~|>") for m in URL_RE.finditer(text or "")]


def registrable(host: str) -> str:
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def lev(a: str, b: str) -> int:
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


CONFUSE = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "|": "l"})


def skeleton(host: str) -> str:
    try:
        h = host.encode().decode("idna") if "xn--" in host else host
    except UnicodeError:
        h = host
    h = unicodedata.normalize("NFKD", h).encode("ascii", "ignore").decode()
    return h.translate(CONFUSE).replace("rn", "m").replace("vv", "w")


def lookalike(host: str) -> str | None:
    """Return the protected domain this host imitates, or None."""
    reg = registrable(host)
    if reg in PROTECTED or host in PROTECTED:
        return None
    skel = skeleton(reg)
    for p in PROTECTED:
        if skel == p or lev(skel, p) <= 2 and len(p) > 6:
            return p
    if "xn--" in host:
        return "punycode domain"
    name = skel.split(".")[0]
    for w in BRAND_WORDS:
        if w in name and reg not in PROTECTED:
            return f"{w} (fake)"
    return None


class PhishList:
    def __init__(self):
        self.domains: set[str] = set()
        self.loaded_at = 0.0

    def add_text(self, text: str):
        for line in text.splitlines():
            d = line.strip().lower()
            if d and not d.startswith(("#", "!")):
                self.domains.add(host_of(d) or d)

    def add_json(self, items):
        self.domains.update(str(d).lower() for d in items if d)

    def bad(self, host: str) -> bool:
        if not host:
            return False
        parts = host.split(".")
        return any(".".join(parts[i:]) in self.domains for i in range(len(parts) - 1))

    async def refresh(self, http):
        n = len(self.domains)
        for url, kind in PHISH_LISTS:
            try:
                r = await http.get(url, headers={"X-Identity": "gloop-discord-bot", "User-Agent": "gloop-discord-bot"}, timeout=30, follow_redirects=True)
                r.raise_for_status()
                self.add_json(r.json()) if kind == "json" else self.add_text(r.text)
            except Exception as e:
                log.info("phish list %s: %s", url, e)
        self.loaded_at = time.time()
        log.info("phishing domains: %s (+%s)", len(self.domains), len(self.domains) - n)


def check_links(text: str, phish: PhishList, own_invites: set[str] = frozenset()) -> list[str]:
    """Reasons this message's links are dangerous (empty = fine). Invites to other servers count."""
    reasons = []
    for u in urls_in(text):
        h = host_of(u)
        if not h:
            continue
        if phish.bad(h):
            reasons.append(f"known scam domain `{h}`")
        elif (fake := lookalike(h)):
            reasons.append(f"lookalike domain `{h}` imitating {fake}")
    for code in INVITE_RE.findall(text or ""):
        if code.lower() not in own_invites:
            reasons.append(f"invite to another server (`{code}`)")
    if SCAM_PHRASES.search(text or "") and urls_in(text):
        reasons.append("scam wording with a link")
    return list(dict.fromkeys(reasons))


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


class SpamTracker:
    """Per-user recent messages: catches hacked accounts blasting the same thing everywhere."""

    def __init__(self):
        self.recent: dict[int, deque] = defaultdict(lambda: deque(maxlen=30))

    def add(self, user_id: int, channel_id: int, message_id: int, content: str, now: float | None = None) -> list[tuple[int, int]] | None:
        """Record; return [(channel_id, message_id)] to delete if this is spam."""
        now = now or time.time()
        key = norm(content)
        if len(key) < 6:
            return None
        q = self.recent[user_id]
        q.append((now, channel_id, message_id, key))
        same = [(c, m) for t, c, m, k in q if k == key and now - t <= 30]
        chans = {c for t, c, m, k in q if k == key and now - t <= SPAM_WINDOW}
        if len(chans) >= SPAM_CHANNELS or len(same) >= SPAM_REPEAT:
            q.clear()
            return same
        return None


class RaidWatch:
    def __init__(self):
        self.joins: deque = deque(maxlen=500)
        self.locked_until = 0.0
        self.last_join = 0.0

    def join(self, now: float | None = None) -> bool:
        """Record a join. True when a raid starts."""
        now = now or time.time()
        self.joins.append(now)
        self.last_join = now
        if self.active(now):
            return False
        return any(sum(1 for t in self.joins if now - t <= w) >= n for w, n in RAID_WINDOWS)

    def active(self, now: float | None = None) -> bool:
        return self.locked_until > (now or time.time())


class NukeWatch:
    def __init__(self):
        self.acts: dict[tuple[int, str], deque] = defaultdict(deque)

    def hit(self, user_id: int, action: str, now: float | None = None) -> bool:
        """Record an audit action. True when this user crossed a limit."""
        if action in NUKE_INSTANT:
            return True
        limit = NUKE_LIMITS.get(action)
        if not limit:
            return False
        now = now or time.time()
        q = self.acts[(user_id, action)]
        q.append(now)
        while q and now - q[0] > NUKE_WINDOW:
            q.popleft()
        return len(q) >= limit


def dangerous_grant(changes) -> list[str]:
    """Permissions newly granted in a role_update audit entry."""
    for c in changes or []:
        if c.get("key") == "permissions":
            old, new = int(c.get("old_value") or 0), int(c.get("new_value") or 0)
            added = discord.Permissions(new & ~old)
            return [p for p in DANGEROUS_PERMS if getattr(added, p)]
    return []


def risk(member, now: dt.datetime | None = None) -> tuple[int, list[str]]:
    """Alt / bot-account score from public profile signals."""
    now = now or dt.datetime.now(dt.timezone.utc)
    age = (now - member.created_at).days
    score, why = 0, []
    if age < 1:
        score, why = score + 3, why + ["account under 1 day old"]
    elif age < 7:
        score, why = score + 2, why + [f"account {age} days old"]
    elif age < 30:
        score, why = score + 1, why + [f"account {age} days old"]
    if getattr(member, "avatar", None) is None:
        score, why = score + 1, why + ["default avatar"]
    name = (member.name or "").lower()
    if re.fullmatch(r"[a-z]+[0-9]{4,}", name) or re.fullmatch(r"[a-z0-9]{12,}", name) and sum(ch.isdigit() for ch in name) >= 4:
        score, why = score + 1, why + ["random-looking username"]
    if re.search(r"(discord|nitro|support|staff|moderator|admin)", name):
        score, why = score + 2, why + ["impersonation-style name"]
    return score, why


# ---------- Discord side ----------
class Guard:
    def __init__(self, bot, settings, kb, log_fn, trusted_fn):
        self.bot, self.s, self.kb = bot, settings, kb
        self.modlog = log_fn                 # async (text) -> None
        self.trusted = trusted_fn            # (user_id) -> bool
        self.phish = PhishList()
        self.spam = SpamTracker()
        self.raid = RaidWatch()
        self.nuke = NukeWatch()
        self.own_invites: set[str] = set()
        self.saved_verification = None

    # --- AutoMod ---
    async def ensure_automod(self, guild, alert_channel) -> list[str]:
        made = []
        try:
            have = {r.name for r in await guild.fetch_auto_moderation_rules()}
        except discord.DiscordException as e:
            return [f"AutoMod unavailable ({e.__class__.__name__})"]
        alert = [discord.AutoModAction(discord.AutoModActionType.send_alert_message, discord.AutoModActionMetadata(channel_id=alert_channel.id))] if alert_channel else []
        block = lambda msg: discord.AutoModAction(discord.AutoModActionType.block_message, discord.AutoModActionMetadata(custom_message=msg))
        timeout = discord.AutoModAction(discord.AutoModActionType.timeout, discord.AutoModActionMetadata(timeout_duration=dt.timedelta(minutes=10)))
        staff = [r for r in guild.roles if r.name in ("Admin", "Moderator")]
        T, M = discord.AutoModTriggerType, discord.AutoModTriggerMetadata
        rules = [
            ("Gloop: spam", T.spam, M(), [block("Blocked as spam.")] + alert),
            ("Gloop: slurs and sexual content", T.keyword_preset, M(presets=[discord.AutoModKeywordPresetType.slurs, discord.AutoModKeywordPresetType.sexual_content]), [block("That language isn't allowed here.")] + alert),
            ("Gloop: mention spam", T.mention_spam, M(mention_total_limit=MASS_MENTIONS), [block("Too many mentions."), timeout] + alert),
            ("Gloop: scams and invites", T.keyword, M(keyword_filter=AUTOMOD_SCAM_KEYWORDS, regex_patterns=[AUTOMOD_INVITE_REGEX] + AUTOMOD_SCAM_REGEX), [block("Invites and scam links are blocked. Ask a mod.")] + alert),
        ]
        for name, trig, meta, actions in rules:
            if name in have:
                continue
            try:
                await guild.create_auto_moderation_rule(name=name, event_type=discord.AutoModEventType.message_send, trigger_type=trig,
                                                        trigger_metadata=meta, actions=actions, enabled=True, exempt_roles=staff, reason="Gloop security")
                made.append(name)
            except discord.DiscordException as e:
                log.info("automod %s: %s", name, e)
        return made

    async def load_invites(self, guild):
        try:
            self.own_invites = {i.code.lower() for i in await guild.invites()}
            if guild.vanity_url_code:
                self.own_invites.add(guild.vanity_url_code.lower())
        except discord.DiscordException:
            pass

    # --- messages ---
    async def on_message(self, message) -> bool:
        """True if the message was removed."""
        m = message.author
        if m.bot or not message.guild or self.trusted(m.id) or getattr(m, "guild_permissions", None) and m.guild_permissions.manage_messages:
            return False
        reasons = check_links(message.content, self.phish, self.own_invites)
        if reasons:
            await self._remove(message, reasons, SCAM_TIMEOUT if any("scam" in r for r in reasons) else None)
            return True
        everyone = "@everyone" in message.content or "@here" in message.content
        if len(set(message.raw_mentions)) >= MASS_MENTIONS or (everyone and urls_in(message.content)):
            await self._remove(message, ["mass mentions" if not everyone else "@everyone with a link"], SPAM_TIMEOUT)
            return True
        hits = self.spam.add(m.id, message.channel.id, message.id, message.content + " ".join(a.filename for a in message.attachments))
        if hits:
            await self._purge(message.guild, hits)
            await self._timeout(m, SPAM_TIMEOUT, "Same message in many channels (hacked account?)")
            await self.modlog(f"🚨 {m.mention} posted the same message in {len({c for c, _ in hits})} channels: timed out 1h, {len(hits)} messages deleted. Looks like a hacked account.")
            await self._dm(m, "Your account posted the same message in many channels, which usually means it was hacked. "
                              "Change your password, turn on 2FA, and log out other sessions. A mod will remove the timeout once you're safe.")
            return True
        return False

    async def _remove(self, message, reasons, timeout):
        try:
            await message.delete()
        except discord.DiscordException:
            pass
        if timeout:
            await self._timeout(message.author, timeout, reasons[0])
        await message.channel.send(f"🛡️ Removed a message from {message.author.mention}: {reasons[0]}.", delete_after=15,
                                   allowed_mentions=discord.AllowedMentions.none())
        await self.modlog(f"🛡️ Deleted message by {message.author.mention} in {message.channel.mention}: " + "; ".join(reasons)
                          + (f" (timed out {int(timeout.total_seconds() // 60)} min)" if timeout else "")
                          + f"\n```{discord.utils.escape_markdown(message.content[:300]).replace('http', 'hxxp')}```")

    async def _purge(self, guild, hits):
        for cid, mid in hits:
            ch = guild.get_channel_or_thread(cid)
            try:
                await ch.get_partial_message(mid).delete()
            except Exception:
                pass

    async def _timeout(self, member, d, why):
        try:
            await member.timeout_for(d, reason=f"Gloop: {why}")
        except discord.DiscordException:
            pass

    async def _dm(self, user, text):
        try:
            await user.send(text)
        except discord.DiscordException:
            pass

    # --- joins / raids ---
    async def on_join(self, member):
        score, why = risk(member)
        if self.raid.active():
            if (dt.datetime.now(dt.timezone.utc) - member.created_at).days < RAID_KICK_AGE_DAYS:
                try:
                    await member.kick(reason="Gloop: joined during a raid with a new account")
                    await self.modlog(f"🚪 Kicked {member} (new account, raid lockdown).")
                except discord.DiscordException:
                    pass
                return
        if score >= 3:
            await self.modlog(f"⚠️ Risky join {member.mention}: score {score} ({', '.join(why)}).")
        if self.raid.join():
            await self.lockdown(member.guild, "join spike")

    async def lockdown(self, guild, why: str):
        self.raid.locked_until = time.time() + RAID_QUIET_UNLOCK
        until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)
        done = []
        try:
            await guild.modify_incident_actions(invites_disabled_until=until, reason=f"Gloop raid lockdown: {why}")
            done.append("invites paused 2h")
        except Exception as e:
            log.info("incident actions: %s", e)
        if guild.verification_level != discord.VerificationLevel.highest:
            self.saved_verification = guild.verification_level
            try:
                await guild.edit(verification_level=discord.VerificationLevel.highest, reason="Gloop raid lockdown")
                done.append("verification set to phone-verified")
            except discord.DiscordException:
                pass
        await self.modlog(f"🚨 **RAID LOCKDOWN** ({why}): {', '.join(done) or 'could not change settings'}. "
                          f"New accounts joining now get kicked. Auto-unlocks after 30 quiet minutes, or use /unlock.")
        asyncio.create_task(self._auto_unlock(guild))

    async def _auto_unlock(self, guild):
        while self.raid.active():
            await asyncio.sleep(60)
            if time.time() - self.raid.last_join > RAID_QUIET_UNLOCK:
                break
            self.raid.locked_until = max(self.raid.locked_until, self.raid.last_join + RAID_QUIET_UNLOCK)
        await self.unlock(guild)

    async def unlock(self, guild):
        if not self.raid.locked_until:
            return
        self.raid.locked_until = 0
        try:
            await guild.modify_incident_actions(invites_disabled_until=None, reason="Gloop: raid over")
        except Exception:
            pass
        if self.saved_verification is not None:
            try:
                await guild.edit(verification_level=self.saved_verification, reason="Gloop: raid over")
            except discord.DiscordException:
                pass
            self.saved_verification = None
        await self.modlog("✅ Raid lockdown lifted.")

    # --- anti-nuke ---
    async def on_audit(self, payload):
        guild = getattr(payload, "guild", None) or self.bot.get_guild(payload.guild_id)
        uid, action = payload.user_id, payload.action_type.name
        if not guild or not uid or uid == self.bot.user.id or self.trusted(uid) or uid == guild.owner_id:
            return
        grant = dangerous_grant(payload.changes) if action == "role_update" else []
        if not (self.nuke.hit(uid, action) or grant):
            return
        member = guild.get_member(uid)
        steps = []
        if action == "bot_add" and payload.target_id:
            added = guild.get_member(payload.target_id)
            if added:
                try:
                    await added.kick(reason="Gloop anti-nuke: bot added by untrusted user")
                    steps.append(f"kicked bot {added}")
                except discord.DiscordException:
                    pass
        if action == "webhook_create" and payload.target_id:
            try:
                for w in await guild.webhooks():
                    if w.id == payload.target_id:
                        await w.delete(reason="Gloop anti-nuke")
                        steps.append("deleted webhook")
            except discord.DiscordException:
                pass
        if member and member.top_role < guild.me.top_role:
            try:
                await member.edit(roles=[r for r in member.roles if r.is_default() or r.managed], reason=f"Gloop anti-nuke: {action}")
                steps.append("stripped all roles")
            except discord.DiscordException:
                pass
        else:
            steps.append("could NOT strip roles (their role is above Gloop's: move Gloop's role to the top)")
        what = f"{action.replace('_', ' ')}" + (f" granting {', '.join(grant)}" if grant else "")
        msg = f"☢️ **Anti-nuke**: <@{uid}> triggered on {what}. Actions: {', '.join(steps) or 'none possible'}."
        await self.modlog(msg)
        owner = guild.owner or (guild.get_member(self.s.owner_id) if self.s.owner_id else None)
        if owner:
            await self._dm(owner, msg.replace("**", "") + f" Server: {guild.name}. Use /trust if this was a trusted admin.")


def audit_report(guild) -> list[str]:
    """/security audit: what a security bot checks."""
    out = []
    v = guild.verification_level
    out.append(("✅" if v in (discord.VerificationLevel.high, discord.VerificationLevel.highest) else "⚠️") + f" Verification level: {v.name}")
    out.append(("✅" if guild.mfa_level else "⚠️") + " 2FA required for moderators" + ("" if guild.mfa_level else ": turn on in Server Settings > Safety Setup"))
    out.append(("✅" if guild.explicit_content_filter == discord.ContentFilter.all_members else "⚠️") + f" Media filter: {guild.explicit_content_filter.name}")
    admins = [r.name for r in guild.roles if r.permissions.administrator and not r.managed]
    out.append(("✅" if len(admins) <= 2 else "⚠️") + f" Roles with Administrator: {', '.join(admins) or 'none'}")
    ev = guild.default_role.permissions
    bad = [p for p in ("administrator", "manage_guild", "manage_roles", "manage_channels", "mention_everyone", "manage_webhooks", "ban_members", "kick_members") if getattr(ev, p)]
    out.append(("✅" if not bad else "🛑") + " @everyone dangerous permissions: " + (", ".join(bad) or "none"))
    top = guild.me.top_role
    out.append(("✅" if top.position >= max(r.position for r in guild.roles) - 1 else "⚠️") + f" Gloop's role position: {top.position} of {len(guild.roles) - 1}"
               + ("" if top.position >= len(guild.roles) - 2 else " (drag it to the top so anti-nuke can act)"))
    return out
