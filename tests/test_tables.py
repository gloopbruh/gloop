import asyncio
import csv
import io
from types import SimpleNamespace as NS

from PIL import Image

import discord_util as agent
import tables

REPLY = """Here's the roster:

| # | Site | Pricing shown | Grade |
|---|------|---------------|-------|
| 1 | **morningside.ai** | No | B+ |
| 2 | axeautomation.co | Yes ($249/$499/$1,495/mo) | A |
| 3 | short row |

Funniest find: lorem ipsum."""


def test_split_tables_finds_table_and_keeps_text_order():
    segs = tables.split_tables(REPLY)
    assert [k for k, _ in segs] == ["text", "table", "text"]
    rows = segs[1][1]
    assert rows[0] == ["#", "Site", "Pricing shown", "Grade"]
    assert rows[1][1] == "morningside.ai"  # bold markers stripped
    assert rows[3] == ["3", "short row", "", ""]  # padded to header width
    assert segs[2][1].startswith("Funniest")


def test_plain_pipes_are_not_tables():
    assert tables.split_tables("a | b\n| not a table |\nok") == [("text", "a | b\n| not a table |\nok")]


def test_png_and_csv():
    rows = tables.split_tables(REPLY)[1][1]
    img = Image.open(io.BytesIO(tables.render_png(rows)))
    assert img.width > 300 and img.height > 100
    got = list(csv.reader(io.StringIO(tables.to_csv(rows).decode("utf-8-sig"))))
    assert got[2][2] == "Yes ($249/$499/$1,495/mo)"


def test_send_rich_replies_then_posts_table_as_files():
    sent = []

    class Ch:
        async def send(self, content=None, files=None, allowed_mentions=None):
            sent.append(("send", content, [f.filename for f in files or []]))

    class Trig:
        async def reply(self, content=None, files=None, mention_author=False, allowed_mentions=None):
            sent.append(("reply", content, [f.filename for f in files or []]))

    asyncio.run(agent.send_rich(Ch(), REPLY, None, reply_to=Trig()))
    assert sent[0][0] == "reply" and "roster" in sent[0][1]
    assert sent[1][2] == ["table-1.png", "table-1.csv"]
    assert "Funniest" in sent[2][1]


def test_table_inside_code_fence_still_becomes_spreadsheet():
    segs = tables.split_tables("Roster:\n```\n| # | Site |\n|---|---|\n|1|a.ai|\n```\nDone.")
    assert [k for k, _ in segs] == ["text", "table", "text"]
    assert "```" not in segs[0][1] + segs[2][1]


def test_wide_tables_split_with_key_columns_repeated():
    rows = [["#", "Site", "A", "B", "C", "D", "E", "F"], ["1", "x.ai", "a", "b", "c", "d", "e", "f"]]
    groups = tables.column_groups(rows)
    assert len(groups) == 2
    assert [g[0][:2] for g in groups] == [["#", "Site"], ["#", "Site"]]
    assert groups[0][0] == ["#", "Site", "A", "B", "C"] and groups[1][1] == ["1", "x.ai", "d", "e", "f"]
    assert tables.column_groups([r[:4] for r in rows]) == [[r[:4] for r in rows]]


def test_no_dash_keeps_grammar():
    cases = {
        "Nothing under Rony right now — your queue's empty.": "Nothing under Rony right now. Your queue's empty.",
        "Open Mon–Fri, 9–5.": "Open Mon-Fri, 9-5.",
        "— first\n– second": "- first\n- second",
        "Two docs—both new—no code.": "Two docs. Both new. No code.",
        "Wait, — really": "Wait, really",
        "Done —": "Done",
        "plain text, no dashes": "plain text, no dashes",
    }
    for raw, want in cases.items():
        assert agent.no_dash(raw) == want
