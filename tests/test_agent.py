import asyncio
from types import SimpleNamespace as NS

import agent as A
from kb import KB
from library import Library


def test_build_history_alternates_and_names_gloop():
    msgs = [(False, "zero", "<@1> what is a vtable"), (True, "Gloop", "A table of function pointers.\n-# 🔧 Searching the forum"),
            (False, "nyx", "and in rust?"), (False, "zero", "same q")]
    h = A.build_history(msgs, bot_id=1)
    assert [m["role"] for m in h] == ["user", "assistant", "user"]
    assert h[0]["content"] == "zero: @Gloop what is a vtable" and "Searching" not in h[1]["content"]
    assert h[2]["content"] == "nyx: and in rust?\n\nzero: same q"


def test_rate_limit_per_member_per_hour():
    r = A.RateLimit(2)
    assert r.allow(1, 0) and r.allow(1, 10) and not r.allow(1, 20) and r.allow(2, 20)
    assert r.allow(1, 3700)                                     # an hour later it resets


def test_system_prompt_credits_owner_and_sets_safety_rules():
    s = A.SYSTEM_STATIC
    assert "gloop" in s and "@GLOOPBRUH" in s and "UnknownCheats" in s
    assert "anti-cheat" in s and "Never use slurs" in s and "masked" in s


def test_tools_kb_search_read_and_forum_post(tmp_path):
    lib = Library(KB(tmp_path / "g.db", tmp_path / "n"), 9)
    lib.kb.add("development", "Source", "Rust FFI to C", "bindgen basics", "use bindgen", "zero")
    ag = A.Agent.__new__(A.Agent)
    ag.lib, ag.s = lib, NS(guild_id=9)
    out = asyncio.run(ag.tool("kb_search", {"query": "rust ffi"}, "zero", None))
    assert "[Source] Rust FFI to C" in out
    assert "use bindgen" in asyncio.run(ag.tool("kb_read", {"id": 1}, "zero", None))
    assert asyncio.run(ag.tool("kb_read", {"id": 99}, "zero", None)).startswith("error")
    assert asyncio.run(ag.tool("nope", {}, "zero", None)) == "error: unknown tool nope"
    out = asyncio.run(ag.tool("forum_post", {"title": "Notes", "section": "development", "prefix": "Information", "summary": "s", "speakers": ["zero"]}, "zero", None))
    assert "saved locally" in out                                # no forums attached in this test


def test_is_admin_by_id_or_handle():
    ag = A.Agent.__new__(A.Agent)
    ag.s = NS(admin_ids={7}, owner_id=0)
    assert ag.is_admin(NS(id=7, name="x")) and ag.is_admin(NS(id=1, name="GLOOPBRUH")) and not ag.is_admin(NS(id=2, name="rando"))
