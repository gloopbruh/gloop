import asyncio
from types import SimpleNamespace as NS

import news
from kb import KB

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>New bug class in parsers</title><link>https://ex.com/a</link><description>&lt;p&gt;A long &lt;b&gt;write-up&lt;/b&gt; about parsers.&lt;/p&gt;</description></item>
<item><title>Older post</title><link>https://ex.com/b</link></item>
</channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Atom one</title><link rel="alternate" href="https://ex.com/atom1"/><summary>sum</summary></entry>
<entry><title>No link</title></entry>
</feed>"""


def test_parse_rss_and_atom():
    r = news.parse(RSS)
    assert [i["link"] for i in r] == ["https://ex.com/a", "https://ex.com/b"]
    a = news.parse(ATOM)
    assert a == [{"title": "Atom one", "link": "https://ex.com/atom1", "summary": "sum"}]


def test_post_text_is_clean():
    t = news.post_text(news.Feed("Ex", "u", "security-news"), news.parse(RSS)[0])
    assert t.startswith("📰 **New bug class in parsers**") and "A long write-up about parsers." in t and "<p>" not in t
    assert "https://ex.com/a" in t and t.endswith("-# Ex")


def test_seen_and_fresh_order(tmp_path):
    kb = KB(tmp_path / "g.db", tmp_path / "n")
    seen = news.Seen(kb)
    items = news.parse(RSS)
    assert [i["link"] for i in news.fresh(items, seen)] == ["https://ex.com/b", "https://ex.com/a"]   # oldest first
    seen.add("https://ex.com/a"); seen.save()
    assert [i["link"] for i in news.fresh(items, news.Seen(kb))] == ["https://ex.com/b"]


class Http:
    def __init__(self, body):
        self.body = body

    async def get(self, url, **kw):
        return NS(text=self.body, raise_for_status=lambda: None)


class Chan:
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


def test_first_run_posts_one_per_feed_then_only_new(tmp_path, monkeypatch):
    monkeypatch.setattr(news, "FEEDS", [news.Feed("Ex", "https://ex.com/rss", "security-news")])
    kb = KB(tmp_path / "g.db", tmp_path / "n")
    ch = Chan()
    assert asyncio.run(news.run_once(Http(RSS), kb, {"security-news": ch}, first_run=True)) == 1
    assert "New bug class" in ch.sent[0]                      # newest only on the first run
    assert asyncio.run(news.run_once(Http(RSS), kb, {"security-news": ch})) == 0   # nothing new
    more = RSS.replace("<channel>", "<channel><item><title>Fresh</title><link>https://ex.com/c</link></item>")
    assert asyncio.run(news.run_once(Http(more), kb, {"security-news": ch})) == 1 and "Fresh" in ch.sent[-1]
