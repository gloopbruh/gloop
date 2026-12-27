import asyncio
from types import SimpleNamespace as NS

from kb import KB
from library import Library


class FakeThread:
    def __init__(self, tid, name, content):
        self.id, self.name, self.sent, self.archived = tid, name, [content], False
        self.applied_tags = []

    async def send(self, content, **kw):
        self.sent.append(content)

    async def edit(self, **kw):
        self.edited = kw

    async def fetch_message(self, mid):
        thread = self

        class Msg:
            async def edit(self, content):
                thread.sent[0] = content
        return Msg()


class FakeForum:
    def __init__(self, name):
        self.name, self.threads, self.guild = name, {}, NS()
        self.available_tags = [NS(name=n) for n in ("Development", "Tutorial", "Discussion", "Call Notes", "Information")]

    async def create_thread(self, name, content, applied_tags=(), **kw):
        t = FakeThread(100 + len(self.threads), name, content)
        t.tags = [x.name for x in applied_tags]
        self.threads[t.id] = t
        return t

    def get_thread(self, tid):
        return self.threads.get(tid)


TOPIC = {"title": "Ghidra + LLM renaming", "section": "development", "prefix": "Tutorial", "continues": None,
         "summary": "How to rename functions with a model.", "key_points": ["export C"], "speakers": ["zero"]}


def setup(tmp_path):
    lib = Library(KB(tmp_path / "g.db", tmp_path / "n"), guild_id=9)
    kbf = FakeForum("knowledge-base")
    lib.attach({**{s: kbf for s in ("reverse-engineering", "hardware", "development", "general")}, "hwid": NS(name="hwid-checker")})
    return lib


def test_new_topic_becomes_a_tagged_thread_indexed_and_searchable(tmp_path):
    lib = setup(tmp_path)
    link = asyncio.run(lib.write_topic(TOPIC, {"zero": 5}, "2026-12-27"))
    f = lib.forums["development"]
    post = next(t for t in f.threads.values() if t.name != "Index")
    assert post.name == "[Tutorial] Ghidra + LLM renaming" and post.tags == ["Development", "Tutorial", "Call Notes"]   # section tag + prefix
    assert link == f"https://discord.com/channels/9/{post.id}" and "<@5>" in post.sent[0]
    index = next(t for t in f.threads.values() if t.name == "Index")
    assert "Ghidra + LLM renaming" in index.sent[0] and index.edited == {"pinned": True}
    assert lib.kb.search("ghidra")[0].discord_id == post.id
    assert lib.hwid_channel.name == "hwid-checker"


def test_topic_that_continues_a_thread_is_posted_as_an_update(tmp_path):
    lib = setup(tmp_path)
    asyncio.run(lib.write_topic(TOPIC, {}, "2026-12-27"))
    rec = lib.kb.search("ghidra")[0]
    again = dict(TOPIC, continues=rec.id, summary="Now with batch mode.", speakers=["nyx"])
    asyncio.run(lib.write_topic(again, {}, "2026-12-28"))
    thread = lib.forums["development"].threads[rec.discord_id]
    assert any("## Update, 2026-12-28" in m for m in thread.sent)
    assert len([t for t in lib.forums["development"].threads.values() if t.name != "Index"]) == 1
    assert lib.kb.get(rec.id).speakers == "nyx, zero"


def test_unknown_section_falls_back_and_search_text(tmp_path):
    lib = setup(tmp_path)
    asyncio.run(lib.write_topic(dict(TOPIC, section="languages"), {}, "d"))   # no forum for it -> general
    assert any(t.name.startswith("[Tutorial]") for t in lib.forums["general"].threads.values())
    assert "No threads found." == lib.search_text("zzzz")
    assert "Ghidra" in lib.search_text("ghidra")
