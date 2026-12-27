import forum
from config import CREDIT

TOPIC = {"title": "Reading the IAT with an AI agent", "section": "ai-reversing", "prefix": "Tutorial",
         "summary": "Zero showed how to have the model walk the import table.",
         "key_points": ["Dump imports first", "Ask per DLL"], "code": [{"lang": "python", "code": "for imp in pe.imports:\n    print(imp)", "note": "list imports"}],
         "open_questions": ["Does it work on packed files?"], "action_items": [{"task": "Try on UPX sample", "owner": "nyx"}],
         "resources": ["pefile"], "speakers": ["zero", "nyx"]}


def test_title_has_prefix_and_fits():
    assert forum.thread_title("tutorial", "Hello [world]") == "[Tutorial] Hello world"
    assert forum.thread_title("nonsense", "x") == "[Discussion] x"
    assert len(forum.thread_title("Source", "a" * 300)) == 100


def test_render_has_every_section_credits_and_owner_credit():
    msgs = forum.render_topic(TOPIC, "2026-12-27", {"zero": 42})
    text = "\n".join(msgs)
    for part in ("**Summary**", "**Key points**", "```python", "**Open questions**", "Try on UPX sample (nyx)", "**Resources**", "**Credits**"):
        assert part in text
    assert "Discussed by <@42>, nyx in the 2026-12-27 call." in text
    assert CREDIT in text and "GLOOPBRUH" in text
    assert all(len(m) <= 2000 for m in msgs)
    assert forum.render_topic(TOPIC, "2026-12-28", update=True)[0].startswith("## 🔁 Update · 2026-12-28")


def test_long_code_is_split_without_breaking_fences():
    big = dict(TOPIC, code=[{"lang": "c", "code": "\n".join(f"int v{i} = {i};" for i in range(600))}])
    msgs = forum.render_topic(big, "d")
    assert len(msgs) > 2 and all(len(m) <= 2000 for m in msgs)
    assert all(m.count("```") % 2 == 0 for m in msgs)           # every message's code blocks are closed


def test_index_lists_good_threads_by_prefix():
    from kb import Thread
    T = lambda i, p, t: Thread(i, 1000 + i, "ai-reversing", p, t, "", "", "", "Gloop", 0, 0, 0)
    text = forum.index_text(forum.section_of("ai-reversing"), [T(1, "Tutorial", "A"), T(2, "Question", "Q"), T(3, "Source", "S")], 9)
    assert "📌 Useful Threads" in text and "[A](https://discord.com/channels/9/1001)" in text
    assert "Q](" not in text and "**💾 Source**" in text and CREDIT in text


def test_sections_and_prefixes_follow_the_forum_model():
    assert {"ai-reversing", "hardware-id", "general-reversing"} <= set(forum.SECTION_SLUGS)
    assert {"Discussion", "Question", "Tutorial", "Source", "Release", "Solved", "Outdated", "Call Notes"} <= set(forum.PREFIXES)
    assert len(forum.PREFIXES) <= 20                             # Discord forum tag limit
