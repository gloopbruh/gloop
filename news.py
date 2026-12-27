"""Live news: reads RSS/Atom feeds and posts new items to the News channels. No extra libraries.
New feeds are added by editing FEEDS. Already-posted links are remembered so nothing posts twice."""
import hashlib
import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

log = logging.getLogger("gloop-news")


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    channel: str          # security-news | research-feed | tool-releases | ctf-calendar


# Verified working feeds. Channel keys match server.BLUEPRINT (emoji stripped).
FEEDS = [
    Feed("The Hacker News", "https://feeds.feedburner.com/TheHackersNews", "security-news"),
    Feed("BleepingComputer", "https://www.bleepingcomputer.com/feed/", "security-news"),
    Feed("Krebs on Security", "https://krebsonsecurity.com/feed/", "security-news"),
    Feed("SANS ISC", "https://isc.sans.edu/rssfeed.xml", "security-news"),
    Feed("CISA Advisories", "https://www.cisa.gov/cybersecurity-advisories/all.xml", "security-news"),
    Feed("Project Zero", "https://googleprojectzero.blogspot.com/feeds/posts/default", "research-feed"),
    Feed("Check Point Research", "https://research.checkpoint.com/feed/", "research-feed"),
    Feed("Talos", "https://blog.talosintelligence.com/rss/", "research-feed"),
    Feed("Zero Day Initiative", "https://www.zerodayinitiative.com/blog?format=rss", "research-feed"),
    Feed("Unit 42", "https://unit42.paloaltonetworks.com/feed/", "research-feed"),
    Feed("Trail of Bits", "https://blog.trailofbits.com/feed/", "research-feed"),
    Feed("Quarkslab", "https://blog.quarkslab.com/feeds/all.rss.xml", "research-feed"),
    Feed("RET2", "https://blog.ret2.io/feed.xml", "research-feed"),
    Feed("r/ReverseEngineering", "https://www.reddit.com/r/ReverseEngineering/top/.rss?t=day", "research-feed"),
    Feed("Lobsters reversing", "https://lobste.rs/t/reversing.rss", "research-feed"),
    Feed("Hex-Rays", "https://hex-rays.com/blog/rss.xml", "tool-releases"),
    Feed("Binary Ninja", "https://binary.ninja/feed.xml", "tool-releases"),
    Feed("Ghidra releases", "https://github.com/NationalSecurityAgency/ghidra/releases.atom", "tool-releases"),
    Feed("x64dbg releases", "https://github.com/x64dbg/x64dbg/releases.atom", "tool-releases"),
    Feed("CTFtime upcoming", "https://ctftime.org/event/list/upcoming/rss/", "ctf-calendar"),
    Feed("CTFtime write-ups", "https://ctftime.org/writeups/rss/", "ctf-calendar"),
]
PER_FEED_PER_RUN = 3     # newest few per feed each check, so a new feed never floods the channel
SEEN_KEEP = 2000

_A = "{http://www.w3.org/2005/Atom}"


def _text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def parse(xml: str) -> list[dict]:
    """RSS 2.0 or Atom -> [{title, link, summary}] newest first (as the feed lists them)."""
    root = ET.fromstring(xml)
    items = []
    if root.tag == f"{_A}feed":
        for e in root.findall(f"{_A}entry"):
            link = next((l.get("href") for l in e.findall(f"{_A}link") if l.get("rel", "alternate") == "alternate"), None) \
                or (e.find(f"{_A}link").get("href") if e.find(f"{_A}link") is not None else "")
            items.append({"title": _text(e.find(f"{_A}title")), "link": link or "",
                          "summary": _text(e.find(f"{_A}summary")) or _text(e.find(f"{_A}content"))})
    else:
        for i in root.iter("item"):
            items.append({"title": _text(i.find("title")), "link": _text(i.find("link")), "summary": _text(i.find("description"))})
    return [i for i in items if i["title"] and i["link"]]


def clean(text: str, n: int = 220) -> str:
    t = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def post_text(feed: Feed, item: dict) -> str:
    summary = clean(item.get("summary", ""))
    return f"📰 **{clean(item['title'], 200)}**\n{summary + chr(10) if summary else ''}{item['link']}\n-# {feed.name}"


def key(link: str) -> str:
    return hashlib.sha1(link.strip().encode()).hexdigest()[:16]


class Seen:
    """Posted-link memory, kept in the knowledge base's meta table."""

    def __init__(self, kb):
        self.kb = kb
        try:
            self.keys = json.loads(kb.get_meta("news_seen", "[]"))
        except ValueError:
            self.keys = []
        self._set = set(self.keys)

    def __contains__(self, link: str) -> bool:
        return key(link) in self._set

    def add(self, link: str):
        k = key(link)
        if k not in self._set:
            self.keys.append(k)
            self._set.add(k)
            self.keys = self.keys[-SEEN_KEEP:]
            self._set = set(self.keys)

    def save(self):
        self.kb.set_meta("news_seen", json.dumps(self.keys))


def fresh(items: list[dict], seen: Seen, limit: int = PER_FEED_PER_RUN) -> list[dict]:
    """New items, oldest first so the channel reads in order."""
    return list(reversed([i for i in items if i["link"] not in seen][:limit]))


async def run_once(http, kb, channels: dict, first_run: bool = False) -> int:
    """Check every feed once and post what's new. First run: post only the newest item per feed and remember the rest (no flood)."""
    seen, posted = Seen(kb), 0
    for f in FEEDS:
        ch = channels.get(f.channel)
        try:
            r = await http.get(f.url, headers={"User-Agent": "Mozilla/5.0 (Gloop news bot)"}, follow_redirects=True, timeout=20)
            r.raise_for_status()
            items = parse(r.text)
        except Exception as e:
            log.info("feed %s: %s", f.name, e)
            continue
        new = fresh(items, seen, limit=50 if first_run else PER_FEED_PER_RUN)
        for n, item in enumerate(new):
            if (not first_run or n == len(new) - 1) and ch is not None:
                try:
                    await ch.send(post_text(f, item))
                    posted += 1
                except Exception as e:
                    log.info("post %s: %s", f.name, e)
                    continue
            seen.add(item["link"])
    seen.save()
    return posted
