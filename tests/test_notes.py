from kb import Thread
from notes import build_prompt, parse_topics


def test_parse_topics_cleans_bad_fields_and_unknown_threads():
    reply = '''Here you go:
```json
{"topics": [
 {"title": "  Ghidra   scripting  ", "section": "nope", "prefix": "release", "continues": "7", "summary": "s",
  "key_points": ["a", ""], "code": [{"lang": "py", "code": "print(1)"}, {"code": ""}], "speakers": ["zero"]},
 {"title": "", "section": "general"},
 {"title": "HWID basics", "section": "hardware-id", "prefix": "Information", "continues": 99}
]}
```'''
    t = parse_topics(reply, valid_ids={7})
    assert len(t) == 2
    assert t[0]["title"] == "Ghidra scripting" and t[0]["section"] == "general" and t[0]["prefix"] == "Discussion"
    assert t[0]["continues"] == 7 and t[0]["key_points"] == ["a"] and len(t[0]["code"]) == 1
    assert t[1]["continues"] is None and t[1]["section"] == "hardware-id"   # 99 is not a real thread


def test_prompt_lists_sections_existing_threads_and_rules():
    ex = [Thread(3, 1, "general", "Tutorial", "x64dbg basics", "", "", "", "G", 0, 0, 0)]
    p = build_prompt("[00:00:01] **zero**: hi", ["zero"], ex)
    assert "ai-reversing" in p and "3: [Tutorial] x64dbg basics" in p and "Never invent" in p and "UnknownCheats" in p
