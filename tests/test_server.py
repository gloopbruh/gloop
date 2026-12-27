import asyncio
from types import SimpleNamespace as NS

import discord

import server
from kb import KB


class O:
    """Hashable stand-in for Discord roles/members (overwrites are keyed by them)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


class Ch:
    def __init__(self, name, kind, category=None, overwrites=None, topic=None):
        self.name, self.kind, self.category, self.overwrites, self.topic = name, kind, category, overwrites or {}, topic
        self.id = abs(hash((name, kind))) % 10**9
        self.sent, self.channels = [], []

    async def send(self, content, view=None, **kw):
        m = Msg(len(self.sent) + 1, content, self)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid):
        return next(m for m in self.sent if m.id == mid)

    async def edit(self, **kw):
        if "type" in kw:
            self.kind = "news"


class Msg:
    def __init__(self, mid, content, ch):
        self.id, self.content, self.ch, self.pinned = mid, content, ch, False

    async def edit(self, content=None, view=None):
        self.content = content

    async def pin(self):
        self.pinned = True


class Guild:
    def __init__(self, community=True, can=True, community_allowed=False):
        self.community_allowed = community_allowed
        self.roles, self.categories, self.channels = [], [], []
        self.default_role, self.me = O(name="@everyone"), O(name="Gloop", guild_permissions=discord.Permissions(administrator=can))
        self.afk_channel, self.system_channel, self.community, self.can, self.edited = None, None, community, can, {}
        self.features, self.verification_level, self.explicit_content_filter = ["COMMUNITY"] if community else [], None, None

    def _check(self):
        if not self.can:
            raise discord.Forbidden(NS(status=403, reason="no"), "missing")

    async def create_role(self, name, **kw):
        self._check()
        r = O(name=name, **kw)
        self.roles.append(r)
        return r

    async def create_category(self, name, overwrites=None, reason=None):
        self._check()
        c = Ch(name, "category", overwrites=overwrites)
        self.categories.append(c)
        return c

    def _add(self, name, kind, category, overwrites, topic=None):
        self._check()
        ch = Ch(name, kind, category, overwrites, topic)
        category.channels.append(ch)
        self.channels.append(ch)
        return ch

    async def create_text_channel(self, name, category=None, overwrites=None, slowmode_delay=0, reason=None, topic=None):
        return self._add(name, "text", category, overwrites, topic)

    async def create_voice_channel(self, name, category=None, overwrites=None, reason=None, user_limit=0):
        ch = self._add(name, "voice", category, overwrites)
        ch.limit = user_limit
        return ch

    async def create_forum_channel(self, name, category=None, topic=None, overwrites=None, available_tags=None, reason=None):
        if not self.community:
            raise discord.HTTPException(NS(status=400, reason="community"), "needs community")
        ch = self._add(name, "forum", category, overwrites, topic)
        ch.tags = [t.name for t in available_tags or []]
        return ch

    async def create_stage_channel(self, name, category=None, topic=None, overwrites=None, reason=None):
        if not self.community:
            raise discord.HTTPException(NS(status=400, reason="community"), "needs community")
        return self._add(name, "stage", category, overwrites, topic)

    async def edit(self, **kw):
        self.edited.update(kw)
        if kw.get("community") and self.community_allowed:
            self.community = True
            self.features.append("COMMUNITY")


def run(guild, tmp_path):
    k = KB(tmp_path / "g.db", tmp_path / "n")
    b = server.Builder(guild, k)
    chans = asyncio.run(b.build())
    return b, chans, k


def test_builds_every_role_category_and_channel(tmp_path):
    g = Guild()
    b, chans, _ = run(g, tmp_path)
    assert [r.name for r in g.roles] == [r.name for r in server.ROLES]
    assert [c.name for c in g.categories] == [c.name for c in server.BLUEPRINT]
    assert sorted(chans) == sorted(server.BY_KEY)
    assert len(chans) >= 45
    assert chans["talks"].kind == "stage" and chans["study-hall"].kind == "voice"
    assert chans["announcements"].kind == "news" and chans["security-news"].kind == "news"
    assert chans["re-help"].kind == "forum" and "Solved" in chans["re-help"].tags and "Ghidra" in chans["re-help"].tags
    assert chans["pair-reversing-1"].limit == 4
    assert g.edited["afk_channel"] is chans["afk"]
    assert g.edited["verification_level"] == discord.VerificationLevel.high
    assert g.edited["explicit_content_filter"] == discord.ContentFilter.all_members
    assert not b.failed


def test_keys_strip_emoji():
    assert server.Chan("🗞️-security-news").key == "security-news"
    assert server.Chan("👥 Pair Reversing 1", "voice").key == "pair-reversing-1"
    assert server.Chan("mod-log").key == "mod-log"


def test_readonly_staff_and_role_locked_permissions(tmp_path):
    g = Guild()
    _, chans, _ = run(g, tmp_path)
    rules_ow = chans["rules"].overwrites[g.default_role]
    assert rules_ow.send_messages is False and rules_ow.view_channel is True
    assert chans["general"].overwrites.get(g.default_role) is None
    assert chans["mod-chat"].overwrites[g.default_role].view_channel is False
    mod = next(r for r in g.roles if r.name == "Moderator")
    ctf = next(r for r in g.roles if r.name == "CTF-Team")
    assert chans["mod-chat"].overwrites[mod].view_channel is True
    room = chans["ctf-war-room"].overwrites
    assert room[g.default_role].view_channel is False and room[ctf].connect is True


def test_second_run_adds_nothing_and_edits_posts_in_place(tmp_path):
    g = Guild()
    _, chans, k = run(g, tmp_path)
    n_roles, n_chans = len(g.roles), len(g.channels)
    welcome = chans["welcome"].sent[0]
    assert welcome.pinned and "**reverse engineering**" in welcome.content and "@GLOOPBRUH" in welcome.content
    assert f"<#{chans['rules'].id}>" in welcome.content and f"<#{chans['re-help'].id}>" in welcome.content
    assert "Server guide" in chans["server-guide"].sent[0].content and "Study Hall" in chans["schedule"].sent[0].content
    b2 = server.Builder(g, k)
    asyncio.run(b2.build())
    assert (len(g.roles), len(g.channels)) == (n_roles, n_chans)
    assert len(chans["welcome"].sent) == 1 and len(chans["rules"].sent) == 1
    assert "category" not in " ".join(b2.made) and "#" not in " ".join(b2.made)


def test_without_community_falls_back_then_enables_it(tmp_path):
    g = Guild(community=False)
    b, chans, _ = run(g, tmp_path)
    assert chans["talks"].kind == "voice" and chans["re-help"].kind == "text" and not b.failed
    assert g.edited["community"] is True and g.edited["rules_channel"] is chans["rules"]


def test_without_permissions_reports_what_to_do(tmp_path):
    g = Guild(can=False)
    b, chans, _ = run(g, tmp_path)
    assert chans == {} and b.failed and "Administrator" in b.report()
    me = NS(guild_permissions=discord.Permissions(manage_channels=True))
    assert "Manage Roles" in server.missing_permissions(me)
    assert server.missing_permissions(NS(guild_permissions=discord.Permissions(administrator=True))) == []
    assert server.invite_url(42).endswith("client_id=42&scope=bot+applications.commands&permissions=8")


def test_role_picker_and_texts():
    names = [r.name for r in server.TOPIC_ROLES]
    assert {"Reverse Engineering", "AI Reversing", "Hardware", "Call Pings", "CTF Pings"} <= set(names)
    view = asyncio.run(_view())
    assert [c.custom_id for c in view.children] == [f"role:{n}" for n in names]
    assert len(view.children) <= 25
    assert "Pick your topics" in server.roles_text()
    assert "No malware distribution" in server.RULES and "unmasked hardware serials" in server.RULES
    assert all(n in {ch.name for ch in server.BY_KEY.values()} for n in server.NO_RECORD)


async def _view():
    return server.RolePicker()
