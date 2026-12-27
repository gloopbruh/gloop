# Gloop

Research and notes bot for a computer science community on Discord (reverse engineering, AI-assisted reversing, hardware identification, programming). Built by **gloop** (Discord **@GLOOPBRUH**).

- **Calls become a forum.** Gloop joins a voice call when someone joins, records with a consent notice, and turns what was discussed into forum threads, organized the way UnknownCheats organizes knowledge: narrow sections, a typed prefix on every thread ([Discussion], [Tutorial], [Source], [Question] ...), one living thread per topic (later calls add an update, not a duplicate), and a credits line naming who said it.
- **Ask anything.** Tag `@Gloop` (or say "hey Gloop" in a call). It searches the forum first, then the web, and links its sources.
- **Forum tools.** `/search`, `/solved`, thanks reactions (👍 🙏 ❤️ 🔥) give rep, `/rep`, `/leaderboard`, a pinned "Useful Threads" index per section, and "these threads may already cover it" on new questions.
- **HWID Checker.** Post an export (.json/.csv/.txt) and Gloop reads it: components, changes against the baseline, and a warning if serials were posted unmasked. New HWID Checker releases are announced in #hwid-checker. `/hwid latest`, `/hwid history` (owner, this PC).
- **Builds the server.** A lean layout like long-running developer communities: INFORMATION (rules, announcements, verify), COMMUNITY (general, off-topic, projects forum, news), DEVELOPMENT (reverse-engineering, windows-internals, hardware, ai-development, programming, help forum, hwid-checker), KNOWLEDGE (one knowledge-base forum), VOICE, STAFF. Roles: Admin, Moderator, Trusted, Verified.
- **Verification.** New members only see the rules and #verify. Gloop checks account age (7 days by default), then a code; unverified members are removed after 24 hours. Paused during raids.
- **Community knowledge base.** Members feed it: tag @Gloop with something you know ("remember this") or use `/teach`. Calls are written up into it too. Every entry is credited.
- **News.** Research-grade feeds only (Project Zero, Talos, Check Point, ZDI, Trail of Bits, Quarkslab, RET2, Hex-Rays, Binary Ninja, Ghidra and x64dbg releases) into #news.
- **Security.** Every uploaded file is held, scanned (real file type vs. name, double extensions, packed executables, macros, archives hiding programs, password-protected archives, plus VirusTotal's ~70 engines) and only re-posted once it's safe; malware never comes back and the poster is timed out. Scam links (40k+ live phishing domains, lookalike and punycode domains, other servers' invites) are deleted. Hacked-account spam across channels, raids (auto-lockdown), and nukes by rogue admins or bots (audit log watch: roles stripped, bots kicked, webhooks deleted, owner DM'd) are stopped. Native AutoMod rules, a full mod-log and audit-log. `/security audit`, `/security lockdown`, `/security unlock`, `/security trust`.
- **Runs 24/7 on one PC.** `start.bat` keeps it running and auto-updates from git when nobody is in a call. Everything is stored locally in `data/` (SQLite knowledge base, Markdown copy of every thread, transcripts).

## Setup (Windows)
1. **Discord app:** discord.com/developers/applications > New Application > **Bot**: Reset Token (copy it), and turn ON **Server Members Intent** and **Message Content Intent**.
2. **Invite it** to your server (replace APP_ID with the Application ID from General Information):
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot+applications.commands&permissions=8`
   (Administrator: Gloop builds the server, manages roles and runs anti-nuke. Keep Gloop's role at the top of the role list.)
3. **Claude API key:** console.anthropic.com > API Keys.
4. Install Python 3.12 and Git, then in PowerShell:
   ```
   git clone <this repo> gloop; cd gloop; .\start.bat
   ```
   First run sets up Python and asks for the token, the Claude key and the server ID (typing is hidden).
5. `.\autostart.bat` once, so Gloop starts with Windows.

6. Optional: a free VirusTotal API key in `.env` as `VT_API_KEY=` for engine scans (`VT_UPLOAD=on` for deep scans of never-seen files).

On first start Gloop builds the whole server (layout, roles, posts, AutoMod) and the **📚 Knowledge** forums. Run `/setup` any time to repair it.
Turn on **2FA for moderation** yourself (Server Settings > Safety Setup); bots can't.

## Files
| File | What it does |
|---|---|
| `bot.py` | Discord events, voice recording, slash commands, HWID release watcher |
| `notes.py` | Call transcript -> forum topics (Claude) |
| `forum.py` | Sections, prefixes, thread template, credits, Useful Threads index |
| `library.py` | Keeps the knowledge base and the Discord forums in sync |
| `kb.py` | SQLite + FTS5 knowledge base, reputation |
| `agent.py` | @Gloop research loop and its tools |
| `server.py` | Server blueprint and builder: roles, channels, permissions, role picker, welcome posts |
| `news.py` | RSS/Atom news feeds |
| `security.py` | AutoMod, scam links, spam, raids, anti-nuke, audit checks |
| `scanner.py` | File malware scanner (local deep inspection + VirusTotal) |
| `hwid.py` | HWID Checker exports, compare, releases feed |
| `voice.py` | "hey Gloop" in calls |
| `recorder.py`, `transcriber.py` | Audio capture and local Whisper transcription |
| `updater.py`, `start.bat`, `autostart.bat` | 24/7 running and auto-update |
| `setup_keys.py`, `check_keys.py` | Create `.env` and check the keys work |

Tests: `.venv\Scripts\python -m pytest -q`
