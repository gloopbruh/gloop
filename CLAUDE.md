# Gloop: context for Claude Code

Discord research and notes bot for a computer science community (reverse engineering, AI-assisted reversing, hardware identification, programming, tools). Owner: **gloop**, Discord **@GLOOPBRUH**. Credit them everywhere the bot shows authorship (`config.CREDIT`). The owner is not a developer: explain in plain words, short numbered steps, no em dashes.

## How it works
- Single Python app (py-cord, DAVE build for voice receive), runs 24/7 on the owner's Windows PC via `start.bat` -> `updater.py` -> `bot.py`. No cloud parts.
- Calls: `recorder.ChunkSink` records per speaker in 5 min chunks; local faster-whisper transcribes; at call end `notes.extract_topics` (Claude) splits the transcript into topics; `library.write_topic` posts each as a forum thread (or an update reply if it `continues` an existing thread) and indexes it in `kb.KB`.
- Forum model follows UnknownCheats: sections = Discord forum channels (`forum.SECTIONS`), prefixes = forum tags (`forum.PREFIXES`), template with Summary / Key points / Code / Open questions / Action items / Resources / Credits, pinned "Useful Threads" index per section, rep via thanks reactions, /solved, search-first suggestions on new questions.
- `agent.Agent`: @Gloop tool loop (kb_search, kb_read, forum_post, hwid_*, discord_*, web search). Rate limited per member per hour; owner/admins exempt.
- `voice.VoiceChat`: "hey Gloop" in a call -> typed answer in the voice channel chat. Never speaks. 🔇 on the notice toggles it; recording for notes never stops.
- HWID Checker: `hwid.py` parses its exports (json/csv/txt), masks sensitive values with the same rule as the app, compares exports, polls `latest.json` from the releases repo.
- Data: `data/gloop.db` (threads + FTS5, rep, meta), `data/knowledge/<section>/*.md`, `data/transcripts/`.

## Rules
- Tests must pass before every push: `python -m pytest -q`.
- Never commit `.env`, `data/`, `.venv/`.
- `server.py`: BLUEPRINT is the single source of the server layout (lean, no emoji, plain wording). Builder only adds; the one-time LAYOUT_VERSION migration removes Gloop-created channels/roles nobody used. Everything except INFORMATION needs the Verified role. Posts are edited in place (meta `post:<key>`).
- Knowledge base: one forum (`forum.KB_FORUM`) with section + prefix tags. Members add to it via @Gloop (forum_post, Contribution prefix) or /teach.
- `security.py`: thresholds at the top. Anti-nuke never acts on owner, trusted IDs, or Gloop. `scanner.py`: files are held (deleted, re-posted when clean); risky files are allowed only in research channels; malware gets the poster timed out.
- `news.py`: FEEDS channel keys must match BLUEPRINT keys.
- Safety: the bot teaches and explains; it must not produce malware or working ban-evasion / anti-cheat bypass / HWID-spoofing tools (Anthropic usage policy). Keep that rule in `agent.SYSTEM_STATIC`.
- Never post unmasked hardware serials.
- Do every action yourself before asking the owner; only ask for what needs their hands (their PC, logins, Discord Developer Portal).
