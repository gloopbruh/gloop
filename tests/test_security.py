import datetime as dt
from types import SimpleNamespace as NS

import discord

import security as sec


def phish(*domains):
    p = sec.PhishList()
    p.add_text("\n".join(domains))
    return p


def test_urls_and_hosts():
    assert sec.host_of("https://www.Discord.com/x") == "discord.com"
    assert sec.urls_in("see https://a.com/x, and steamcommunity.com/id/me.") == ["https://a.com/x", "steamcommunity.com/id/me"]


def test_known_scam_domain_and_subdomain():
    p = phish("free-nitro.ru", "# comment")
    assert sec.check_links("grab it https://free-nitro.ru/claim", p)[0].startswith("known scam domain")
    assert sec.check_links("http://gift.free-nitro.ru", p)
    assert sec.check_links("legit https://github.com/x64dbg/x64dbg", p) == []


def test_lookalikes():
    assert sec.lookalike("dlscord.com") == "discord.com"
    assert sec.lookalike("steamcommunlty.com") == "steamcommunity.com"
    assert sec.lookalike("disc0rd-gift.xyz") == "discord (fake)"
    assert sec.lookalike("xn--dscord-3ya.com")
    for ok in ("discord.com", "cdn.discordapp.com", "github.com", "ghidra-sre.org", "hex-rays.com"):
        assert sec.lookalike(ok) is None, ok


def test_invites_and_scam_wording():
    p = sec.PhishList()
    assert "invite to another server" in sec.check_links("join discord.gg/abc123", p)[0]
    assert sec.check_links("join discord.gg/ours", p, {"ours"}) == []
    assert any("scam wording" in r for r in sec.check_links("free nitro for everyone https://example.org", p))


def test_spam_tracker_cross_channel():
    t = sec.SpamTracker()
    assert t.add(1, 10, 100, "check this out http://x", now=0) is None
    assert t.add(1, 11, 101, "check this out http://x", now=2) is None
    hits = t.add(1, 12, 102, "Check  this out http://x", now=4)
    assert hits == [(10, 100), (11, 101), (12, 102)]
    assert t.add(2, 10, 200, "hi", now=5) is None                 # too short to judge


def test_raid_watch():
    r = sec.RaidWatch()
    assert not any(r.join(now=i * 0.5) for i in range(9))
    assert r.join(now=5)                                          # 10th join within 10 s
    r.locked_until = 100
    assert not r.join(now=6) and r.active(now=50) and not r.active(now=101)


def test_nuke_watch_and_grants():
    n = sec.NukeWatch()
    assert not n.hit(1, "channel_delete", now=0) and not n.hit(1, "channel_delete", now=1)
    assert n.hit(1, "channel_delete", now=2)
    assert not n.hit(2, "channel_delete", now=1000)               # old ones expire per user
    assert n.hit(3, "bot_add") and n.hit(3, "webhook_create") and not n.hit(3, "message_delete")
    admin = discord.Permissions(administrator=True).value
    assert sec.dangerous_grant([{"key": "permissions", "old_value": "0", "new_value": str(admin)}]) == ["administrator"]
    assert sec.dangerous_grant([{"key": "name", "old_value": "a", "new_value": "b"}]) == []


def test_risk_score():
    now = dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)
    fresh = NS(created_at=now - dt.timedelta(hours=3), avatar=None, name="nitrosupport2024")
    score, why = sec.risk(fresh, now)
    assert score >= 5 and "default avatar" in why and "impersonation-style name" in why
    old = NS(created_at=now - dt.timedelta(days=900), avatar="x", name="zero")
    assert sec.risk(old, now) == (0, [])


def test_audit_report_flags_problems():
    roles = [NS(name="@everyone", permissions=discord.Permissions(mention_everyone=True), managed=False, position=0),
             NS(name="Admin", permissions=discord.Permissions(administrator=True), managed=False, position=2)]
    me_role = NS(position=1)
    g = NS(verification_level=discord.VerificationLevel.low, mfa_level=0, explicit_content_filter=discord.ContentFilter.disabled,
           roles=roles, default_role=roles[0], me=NS(top_role=me_role))
    out = "\n".join(sec.audit_report(g))
    assert "⚠️ Verification level: low" in out and "2FA" in out and "🛑 @everyone dangerous permissions: mention_everyone" in out
