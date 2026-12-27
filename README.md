# Gloop

Research and notes bot for a computer science community on Discord (reverse engineering, AI-assisted reversing, hardware identification, programming). Built by **gloop** (Discord **@GLOOPBRUH**).

- **Calls become a forum.** Gloop joins a voice call when someone joins, records with a consent notice, and turns what was discussed into forum threads, organized the way UnknownCheats organizes knowledge: narrow sections, a typed prefix on every thread ([Discussion], [Tutorial], [Source], [Question] ...), one living thread per topic (later calls add an update, not a duplicate), and a credits line naming who said it.
- **Ask anything.** Tag `@Gloop` (or say "hey Gloop" in a call). It searches the forum first, then the web, and links its sources.
- **Forum tools.** `/search`, `/solved`, thanks reactions (👍 🙏 ❤️ 🔥) give rep, `/rep`, `/leaderboard`, a pinned "Useful Threads" index per section, and "these threads may already cover it" on new questions.
- **HWID Checker.** Post an export (.json/.csv/.txt) and Gloop reads it: components, changes against the baseline, and a warning if serials were posted unmasked. New HWID Checker releases are announced in #hwid-checker. `/hwid latest`, `/hwid history` (owner, this PC).
- **Runs 24/7 on one PC.** `start.bat` keeps it running and auto-updates from git when nobody is in a call. Everything is stored locally in `data/` (SQLite knowledge base, Markdown copy of every thread, transcripts).

## Setup (Windows)
1. **Discord app:** discord.com/developers/applications > New Application > **Bot**: Reset Token (copy it), and turn ON **Server Members Intent** and **Message Content Intent**.
2. **Invite it** to your server (replace APP_ID with the Application ID from General Information):
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot+applications.commands&permissions=328566164560`
3. **Claude API key:** console.anthropic.com > API Keys.
4. Install Python 3.12 and Git, then in PowerShell:
   ```
   git clone <this repo> gloop; cd gloop; .\start.bat
   ```
   First run sets up Python and asks for the token, the Claude key and the server ID (typing is hidden).
5. `.\autostart.bat` once, so Gloop starts with Windows.

On first start Gloop creates the **📚 Knowledge** category: one forum per section with the prefix tags, plus **#hwid-checker**. Run `/setup` any time to repair it.

## Files
| File | What it does |
|---|---|
| `bot.py` | Discord events, voice recording, slash commands, HWID release watcher |
| `notes.py` | Call transcript -> forum topics (Claude) |
| `forum.py` | Sections, prefixes, thread template, credits, Useful Threads index |
| `library.py` | Keeps the knowledge base and the Discord forums in sync |
| `kb.py` | SQLite + FTS5 knowledge base, reputation |
| `agent.py` | @Gloop research loop and its tools |
| `hwid.py` | HWID Checker exports, compare, releases feed |
| `voice.py` | "hey Gloop" in calls |
| `recorder.py`, `transcriber.py` | Audio capture and local Whisper transcription |
| `updater.py`, `start.bat`, `autostart.bat` | 24/7 running and auto-update |
| `setup_keys.py`, `check_keys.py` | Create `.env` and check the keys work |

Tests: `.venv\Scripts\python -m pytest -q`
