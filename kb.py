"""The knowledge base: every forum thread Gloop writes (and every one members start) is indexed here for search.

SQLite + FTS5 in data/gloop.db, plus a readable Markdown copy of each thread in data/knowledge/<section>/.
Also holds reputation (thanks) and small key/value state.
"""
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
  id INTEGER PRIMARY KEY,
  discord_id INTEGER UNIQUE,        -- Discord forum thread id (NULL until posted)
  section TEXT NOT NULL,            -- forum section slug, e.g. ai-reversing
  prefix TEXT NOT NULL,             -- Discussion, Tutorial, Question, ...
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  speakers TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT 'Gloop',
  created REAL NOT NULL,
  updated REAL NOT NULL,
  solved INTEGER NOT NULL DEFAULT 0
);
CREATE VIRTUAL TABLE IF NOT EXISTS threads_fts USING fts5(title, summary, body, content='threads', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS threads_ai AFTER INSERT ON threads BEGIN
  INSERT INTO threads_fts(rowid, title, summary, body) VALUES (new.id, new.title, new.summary, new.body);
END;
CREATE TRIGGER IF NOT EXISTS threads_au AFTER UPDATE ON threads BEGIN
  INSERT INTO threads_fts(threads_fts, rowid, title, summary, body) VALUES ('delete', old.id, old.title, old.summary, old.body);
  INSERT INTO threads_fts(rowid, title, summary, body) VALUES (new.id, new.title, new.summary, new.body);
END;
CREATE TABLE IF NOT EXISTS rep (user_id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', points INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS thanks (msg_id INTEGER, giver INTEGER, PRIMARY KEY (msg_id, giver));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass
class Thread:
    id: int
    discord_id: int | None
    section: str
    prefix: str
    title: str
    summary: str
    body: str
    speakers: str
    author: str
    created: float
    updated: float
    solved: int

    @property
    def label(self) -> str:
        return f"[{self.prefix}] {self.title}"


def slug(s: str, n: int = 60) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:n].rstrip("-") or "note"


def fts_query(q: str) -> str:
    """Turn free text into a safe FTS5 query: every word must match (as a prefix)."""
    words = re.findall(r"[\w.]{2,}", q or "")
    return " ".join(f'"{w}"*' for w in words[:12])


class KB:
    def __init__(self, db_path: Path, notes_dir: Path):
        self.notes_dir = Path(notes_dir)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        from forum import OLD_SECTIONS  # first layout's section slugs -> current ones
        for old, new in OLD_SECTIONS.items():
            self.db.execute("UPDATE threads SET section = ? WHERE section = ?", (new, old))
        self.db.commit()

    # ---------- threads ----------
    def add(self, section: str, prefix: str, title: str, summary: str, body: str, speakers: str = "",
            author: str = "Gloop", discord_id: int | None = None) -> Thread:
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO threads (discord_id, section, prefix, title, summary, body, speakers, author, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (discord_id, section, prefix, title, summary, body, speakers, author, now, now))
        self.db.commit()
        t = self.get(cur.lastrowid)
        self.export(t)
        return t

    def append(self, thread_id: int, extra_body: str, extra_speakers: str = "", summary: str | None = None) -> Thread:
        """A topic came up again: add the new material to the same thread (UC style: one topic, one living thread)."""
        t = self.get(thread_id)
        speakers = ", ".join(sorted({s.strip() for s in f"{t.speakers},{extra_speakers}".split(",") if s.strip()}))
        self.db.execute("UPDATE threads SET body = ?, speakers = ?, summary = ?, updated = ? WHERE id = ?",
                        (f"{t.body}\n\n{extra_body}".strip(), speakers, summary if summary is not None else t.summary, time.time(), thread_id))
        self.db.commit()
        t = self.get(thread_id)
        self.export(t)
        return t

    def set_discord_id(self, thread_id: int, discord_id: int):
        self.db.execute("UPDATE threads SET discord_id = ? WHERE id = ?", (discord_id, thread_id))
        self.db.commit()

    def set_solved(self, discord_id: int, solved: bool = True) -> bool:
        cur = self.db.execute("UPDATE threads SET solved = ?, updated = ? WHERE discord_id = ?", (int(solved), time.time(), discord_id))
        self.db.commit()
        return cur.rowcount > 0

    def get(self, thread_id: int) -> Thread | None:
        r = self.db.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return Thread(**dict(r)) if r else None

    def by_discord(self, discord_id: int) -> Thread | None:
        r = self.db.execute("SELECT * FROM threads WHERE discord_id = ?", (discord_id,)).fetchone()
        return Thread(**dict(r)) if r else None

    def search(self, query: str, section: str | None = None, prefix: str | None = None, limit: int = 8) -> list[Thread]:
        q = fts_query(query)
        where, args = [], []
        if section:
            where.append("t.section = ?")
            args.append(section)
        if prefix:
            where.append("lower(t.prefix) = lower(?)")
            args.append(prefix)
        if q:
            sql = ("SELECT t.* FROM threads_fts f JOIN threads t ON t.id = f.rowid WHERE threads_fts MATCH ?"
                   + "".join(f" AND {w}" for w in where) + " ORDER BY bm25(threads_fts, 5.0, 2.0, 1.0) LIMIT ?")
            rows = self.db.execute(sql, [q, *args, limit]).fetchall()
            if not rows and len(q.split()) > 1:  # nothing matched every word: fall back to any word
                rows = self.db.execute(sql, [" OR ".join(q.split()), *args, limit]).fetchall()
        else:
            rows = self.db.execute("SELECT t.* FROM threads t" + (" WHERE " + " AND ".join(where) if where else "")
                                   + " ORDER BY t.updated DESC LIMIT ?", [*args, limit]).fetchall()
        return [Thread(**dict(r)) for r in rows]

    def recent(self, limit: int = 40) -> list[Thread]:
        return [Thread(**dict(r)) for r in self.db.execute("SELECT * FROM threads ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()]

    def in_section(self, section: str, limit: int = 200) -> list[Thread]:
        return [Thread(**dict(r)) for r in self.db.execute(
            "SELECT * FROM threads WHERE section = ? ORDER BY updated DESC LIMIT ?", (section, limit)).fetchall()]

    def export(self, t: Thread):
        """Readable Markdown copy, so the knowledge survives even without Discord."""
        try:
            d = self.notes_dir / t.section
            d.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y-%m-%d", time.localtime(t.created))
            path = d / f"{day}-{t.id}-{slug(t.title)}.md"
            path.write_text(f"# [{t.prefix}] {t.title}\n\n{t.summary}\n\n{t.body}\n\nSpeakers: {t.speakers or '-'}\n", encoding="utf-8")
        except OSError:
            pass

    # ---------- reputation ----------
    def thank(self, msg_id: int, giver: int, receiver: int, receiver_name: str) -> bool:
        """One thanks per person per post. Returns False if already thanked (or thanking yourself)."""
        if giver == receiver:
            return False
        try:
            self.db.execute("INSERT INTO thanks (msg_id, giver) VALUES (?, ?)", (msg_id, giver))
        except sqlite3.IntegrityError:
            return False
        self.add_rep(receiver, receiver_name, 1)
        return True

    def add_rep(self, user_id: int, name: str, points: int):
        self.db.execute("INSERT INTO rep (user_id, name, points) VALUES (?, ?, ?) "
                        "ON CONFLICT(user_id) DO UPDATE SET points = points + excluded.points, name = excluded.name",
                        (user_id, name, points))
        self.db.commit()

    def rep_of(self, user_id: int) -> int:
        r = self.db.execute("SELECT points FROM rep WHERE user_id = ?", (user_id,)).fetchone()
        return r["points"] if r else 0

    def leaderboard(self, limit: int = 10) -> list[tuple[str, int, int]]:
        return [(r["name"], r["user_id"], r["points"]) for r in self.db.execute(
            "SELECT * FROM rep WHERE points > 0 ORDER BY points DESC LIMIT ?", (limit,)).fetchall()]

    # ---------- key/value ----------
    def get_meta(self, key: str, default: str = "") -> str:
        r = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def set_meta(self, key: str, value: str):
        self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.db.commit()
