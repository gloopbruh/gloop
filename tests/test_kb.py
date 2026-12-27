from kb import KB, fts_query


def kb(tmp_path):
    return KB(tmp_path / "g.db", tmp_path / "notes")


def test_add_search_and_markdown_copy(tmp_path):
    k = kb(tmp_path)
    a = k.add("ai-reversing", "Tutorial", "Using an LLM to rename functions in Ghidra", "Feed decompiled output to the model.", "Export the decompiled C, prompt per function, apply names with a script.", "gloop, zero")
    k.add("hardware-id", "Information", "Where SMBIOS serials come from", "Firmware tables.", "The BIOS writes SMBIOS type 1 and 2 records.")
    hits = k.search("ghidra rename")
    assert [h.id for h in hits] == [a.id]
    assert k.search("smbios", section="hardware-id")[0].title.startswith("Where SMBIOS")
    assert k.search("smbios", section="ai-reversing") == []
    assert k.search("", prefix="tutorial")[0].id == a.id          # no query: newest in that prefix
    files = list((tmp_path / "notes" / "ai-reversing").glob("*.md"))
    assert len(files) == 1 and "[Tutorial] Using an LLM" in files[0].read_text(encoding="utf-8")


def test_search_falls_back_to_any_word_and_handles_junk(tmp_path):
    k = kb(tmp_path)
    k.add("general", "Discussion", "x64dbg breakpoints", "", "conditional breakpoints")
    assert k.search("x64dbg nonexistentword")              # all-words miss -> any-word hit
    assert k.search('"); DROP TABLE threads; --') == []    # quoted safely, no crash
    assert fts_query("a b ok c++") == '"ok"*'                  # 1-letter words are skipped


def test_append_keeps_one_living_thread(tmp_path):
    k = kb(tmp_path)
    t = k.add("general-reversing", "Discussion", "PE headers", "first", "body one", "zero")
    k.set_discord_id(t.id, 555)
    k.append(t.id, "body two", "nyx, zero")
    t2 = k.by_discord(555)
    assert t2.body == "body one\n\nbody two" and t2.speakers == "nyx, zero"
    assert k.search("two")[0].id == t.id                     # FTS index follows updates
    assert k.set_solved(555) and k.by_discord(555).solved == 1


def test_reputation_one_thanks_per_person_per_post(tmp_path):
    k = kb(tmp_path)
    assert k.thank(1, giver=10, receiver=20, receiver_name="zero")
    assert not k.thank(1, giver=10, receiver=20, receiver_name="zero")   # no double thanks
    assert not k.thank(2, giver=20, receiver=20, receiver_name="zero")   # no self thanks
    k.thank(3, giver=11, receiver=20, receiver_name="zero")
    assert k.rep_of(20) == 2 and k.leaderboard() == [("zero", 20, 2)]


def test_meta(tmp_path):
    k = kb(tmp_path)
    assert k.get_meta("x", "d") == "d"
    k.set_meta("x", "1"); k.set_meta("x", "2")
    assert k.get_meta("x") == "2"
