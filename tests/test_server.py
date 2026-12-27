import asyncio
import datetime as dt
from types import SimpleNamespace as NS

import discord

import forum
import server
from kb import KB

T = discord.ChannelType
KIND = {"text": T.text, "news": T.news, "voice": T.voice, "forum": T.forum, "category": T.category}


class O:
    """Hashable stand-in for roles / members (overwrites are keyed by them)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    async def edit(self, **kw):
        self.__dict__.update(kw)

    async def delete(self, reason=None):
        self.guild.roles.remove(self)

    def is_default(self):
        return self.name == "@everyone"


class Msg:
    def __init__(self, mid, content, author):
        self.id, self.content, self.author = mid, content, author

    async def edit(self, content=None, view=None):
        self.content = content


class Ch:
    _ids = 1000

    def __init__(self, guild, name, kind, category=None, overwrites=None, topic=None, tags=()):
        Ch._ids += 1
        self.id, self.g, self.name, self.kind, self.category, self.overwrites, self.topic = Ch._ids, guild, name, kind, category, overwrites or {}, topic
        self.sent, self.channels, self.members, self.threads = [], [], [], []
        self.available_tags = [NS(name=t) for t in tags]
        self.category_id = getattr(category, "id", None)

    @property
    def type(self):
        return KIND[self.kind]

    async def send(self, content, view=None, **kw):
        m = Msg(len(self.sent) + 1, content, self.g.me)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        return next(m for m in self.sent if m.id == mid)

    async def edit(self, **kw):
        if kw.get("type") == T.news:
            self.kind = "news"
        if "available_tags" in kw:
            self.available_tags = [NS(name=t.name) for t in kw["available_tags"]]
        if "overwrites" in kw:
            self.overwrites = kw["overwrites"]
        if "name" in kw:
            self.name = kw["name"]
        if "category" in kw:
            self.category = kw["category"]

    async def delete(self, reason=None):
        self.g.channels.remove(self)
        if self in self.g.categories:
            self.g.categories.remove(self)

    def history(self, limit=100):
        async def gen():
            for m in self.sent:
                yield m
        return gen()

    def archived_threads(self, limit=50):
        async def gen():
            if False:
                yield
        return gen()


class Guild:
    def __init__(self, community=True, can=True):
        self.name, self.roles, self.categories, self.channels, self.members, self.audit = "Test Server", [], [], [], [], []
        self.default_role = O(name="@everyone", guild=self, managed=False, id=1)
        self.roles.append(self.default_role)
        self.me = O(name="Gloop", id=2, bot=True, guild_permissions=discord.Permissions(administrator=can))
        self.afk_channel, self.community, self.can, self.edited = None, community, can, {}
        self.features = ["COMMUNITY"] if community else []
        self.verification_level, self.explicit_content_filter = discord.VerificationLevel.none, None

    @property
    def forum_channels(self):
        return [c for c in self.channels if c.kind == "forum"]

    @property
    def text_channels(self):
        return [c for c in self.channels if c.kind in ("text", "news")]

    def _check(self):
        if not self.can:
            raise discord.Forbidden(NS(status=403, reason="no"), "missing")

    async def create_role(self, name, **kw):
        self._check()
        r = O(name=name, guild=self, managed=False, id=len(self.roles) + 10, **kw)
        self.roles.append(r)
        self.audit.append(("role", r))
        return r

    async def create_category(self, name, overwrites=None, reason=None):
        self._check()
        c = Ch(self, name, "category", overwrites=overwrites)
        self.categories.append(c)
        self.channels.append(c)
        self.audit.append(("channel", c))
        return c

    def _add(self, name, kind, category, overwrites, topic=None, tags=()):
        self._check()
        ch = Ch(self, name, kind, category, overwrites, topic, tags)
        if category is not None:
            category.channels.append(ch)
        self.channels.append(ch)
        self.audit.append(("channel", ch))
        return ch

    async def create_text_channel(self, name, category=None, overwrites=None, slowmode_delay=0, reason=None, topic=None):
        return self._add(name, "text", category, overwrites, topic)

    async def create_voice_channel(self, name, category=None, overwrites=None, reason=None, user_limit=0):
        return self._add(name, "voice", category, overwrites)

    async def create_forum_channel(self, name, category=None, topic=None, overwrites=None, available_tags=None, reason=None):
        if not self.community:
            raise discord.HTTPException(NS(status=400, reason="community"), "needs community")
        return self._add(name, "forum", category, overwrites, topic, [t.name for t in available_tags or []])

    async def edit(self, **kw):
        self.edited.update(kw)

    def audit_logs(self, limit=100, user=None, action=None):
        want = "role" if action == discord.AuditLogAction.role_create else "channel"

        async def gen():
            for kind, obj in list(self.audit):
                if kind == want:
                    yield NS(target=obj)
        return gen()


def kb_of(tmp_path):
    return KB(tmp_path / "g.db", tmp_path / "n")


def build(g, k, **kw):
    b = server.Builder(g, k)
    chans = asyncio.run(b.build(**kw))
    return b, chans


def test_lean_layout(tmp_path):
    g = Guild()
    b, chans = build(g, kb_of(tmp_path))
    assert [r.name for r in g.roles[1:]] == ["Admin", "Moderator", "Trusted", "Verified"]
    assert [c.name for c in g.categories] == ["INFORMATION", "COMMUNITY", "DEVELOPMENT", "VOICE", "STAFF", "KNOWLEDGE"]
    keys = {k for k in chans if not k.startswith("cat:")}
    assert keys == set(server.BY_KEY) and len(keys) <= 25
    assert chans["help"].kind == "forum" and "Solved" in [t.name for t in chans["help"].available_tags]
    assert chans["news"].kind == "news" and chans["announcements"].kind == "news"
    assert chans["lounge"].kind == "voice" and chans["hwid-checker"].kind == "text"
    kbf = b.kb_forum()
    assert kbf.name == "knowledge-base" and {"Reverse Engineering", "Contribution", "Call Notes"} <= {t.name for t in kbf.available_tags}
    assert g.edited["afk_channel"] is chans["afk"] and g.edited["verification_level"] == discord.VerificationLevel.medium
    assert not b.failed


def test_no_emoji_or_dashes_in_layout_and_texts():
    import re
    emoji = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    names = [c.name for c in server.BLUEPRINT] + [ch.name for ch in server.BY_KEY.values()]
    texts = [server.RULES, server.VERIFY_TEXT] + [ch.topic for ch in server.BY_KEY.values()]
    assert not any(emoji.search(x) for x in names + texts)
    assert not any("\u2014" in x or "\u2013" in x for x in texts)


def test_verification_permissions(tmp_path):
    g = Guild()
    _, chans = build(g, kb_of(tmp_path))
    ver = next(r for r in g.roles if r.name == "Verified")
    everyone = g.default_role
    info = chans["cat:INFORMATION"].overwrites
    assert info[everyone].view_channel is True and info[everyone].send_messages is False
    assert chans["verify"].overwrites[ver].view_channel is False          # hidden once verified
    assert chans["general"].overwrites[everyone].view_channel is False and chans["general"].overwrites[ver].view_channel is True
    assert chans["news"].overwrites[ver].send_messages is False             # read-only for members
    mod = next(r for r in g.roles if r.name == "Moderator")
    assert chans["mod-chat"].overwrites[everyone].view_channel is False and chans["mod-chat"].overwrites[mod].view_channel is True
    kb_ow = chans["cat:KNOWLEDGE"].overwrites if "cat:KNOWLEDGE" in chans else discord.utils.get(g.categories, name="KNOWLEDGE").overwrites
    assert kb_ow[everyone].view_channel is False and kb_ow[ver].view_channel is True


def test_rules_and_verify_posts_edit_in_place(tmp_path):
    g = Guild()
    k = kb_of(tmp_path)
    _, chans = build(g, k, min_age_days=7, kick_hours=24)
    rules = chans["rules"].sent[0].content
    assert rules.startswith("# Test Server") and f"<#{chans['help'].id}>" in rules and "GLOOPBRUH" in rules
    assert "No selling" in rules and "No malware" in rules
    assert "at least" not in rules and "7 days" in chans["verify"].sent[0].content
    n = len(g.channels)
    build(g, k)
    assert len(g.channels) == n and len(chans["rules"].sent) == 1 and len(chans["verify"].sent) == 1


def test_migration_from_first_layout(tmp_path):
    g = Guild()
    k = kb_of(tmp_path)
    old_cat = asyncio.run(g.create_category("🧠 Research Chat"))
    unused = g._add("ctf", "text", old_cat, {})
    used = g._add("ai-reversing-chat", "text", old_cat, {})
    used.sent.append(Msg(1, "hi", NS(bot=False)))
    human_made = Ch(g, "my-channel", "text"); g.channels.append(human_made)   # not in audit log: never touched
    topic_role = asyncio.run(g.create_role("CTF Pings"))
    member_role = O(name="Member", guild=g, managed=False, id=99); g.roles.append(member_role)
    friend = O(name="nyx", bot=False, roles=[], id=5)

    async def add_roles(r, reason=None):
        friend.roles.append(r)
    friend.add_roles = add_roles
    g.members.append(friend)
    b, chans = build(g, k)
    names = {c.name for c in g.channels}
    assert "ctf" not in names and "ai-reversing-chat" in names and "my-channel" in names
    assert "🧠 Research Chat" in names                                       # still holds a used channel
    assert topic_role not in g.roles and member_role.name == "Verified"      # Member renamed, not duplicated
    assert [r.name for r in g.roles].count("Verified") == 1
    assert member_role in friend.roles                                        # existing members keep access
    assert "ai-reversing-chat" in b.report() and k.get_meta("layout_version") == str(server.LAYOUT_VERSION)
    build(g, k)                                                               # second run: no more cleanup
    assert "ai-reversing-chat" in {c.name for c in g.channels}


def test_without_community_and_without_permissions(tmp_path):
    b, chans = build(Guild(community=False), kb_of(tmp_path / "a"))
    assert chans["help"].kind == "text"
    b2, chans2 = build(Guild(can=False), kb_of(tmp_path / "b"))
    assert not [k for k in chans2 if not k.startswith("cat:")] and "Administrator" in b2.report()
    assert "Manage Roles" in server.missing_permissions(NS(guild_permissions=discord.Permissions(manage_channels=True)))
    assert server.invite_url(42).endswith("permissions=8")


def test_refuse_reason_and_codes():
    now = dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)
    new = NS(created_at=now - dt.timedelta(days=2))
    old = NS(created_at=now - dt.timedelta(days=400))
    assert "2 day(s) old" in server.refuse_reason(new, 7, False, now)
    assert server.refuse_reason(old, 7, False, now) is None
    assert "lockdown" in server.refuse_reason(old, 7, True, now)
    c = server.new_code()
    assert len(c) == 5 and all(ch in server.CODE_CHARS for ch in c) and not set(c) & set("O0I1L")


def test_verify_view_and_modal():
    async def make():
        return server.VerifyView(), server.CodeModal("ABCDE", None)
    view, modal = asyncio.run(make())
    assert view.children[0].custom_id == "gloop:verify" and view.timeout is None
    assert "ABCDE" in modal.children[0].label


def test_no_cleanup_or_lockout_when_roles_cannot_be_made(tmp_path):
    g = Guild()

    async def no_roles(name, **kw):
        raise discord.Forbidden(NS(status=403, reason="no"), "Manage Roles missing")
    g.create_role = no_roles
    k = kb_of(tmp_path)
    old = asyncio.run(Guild.create_category(g, "🧠 Research Chat"))
    g._add("ctf", "text", old, {})
    build(g, k)
    assert "ctf" in {c.name for c in g.channels}            # nothing deleted
    assert k.get_meta("layout_version") is None or k.get_meta("layout_version") in ("", "0")
