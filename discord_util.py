"""Discord helpers shared by the agent and the bot: reading files on messages for Claude,
splitting long replies, posting tables as spreadsheet images, and keeping writing clean."""
import logging
import re
from io import BytesIO

import discord

from tables import column_groups, render_png, split_tables, to_csv

log = logging.getLogger("gloop-discord")

MAX_IMAGES = 10
IMG_MAX_BYTES = 5 * 1024 * 1024
IMG_MAX_SIDE = 2000
PDF_MAX_BYTES = 20 * 1024 * 1024
TEXT_MAX_BYTES = 200 * 1024
IMG_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
TEXT_EXT = (".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".ts", ".html", ".css", ".xml", ".yml", ".yaml", ".sql", ".tsv",
            ".c", ".h", ".cpp", ".hpp", ".cs", ".rs", ".asm", ".s", ".go", ".java", ".lua", ".ini", ".cfg", ".toml", ".idc")




def media_of(msg) -> list[dict]:
    """Files and embedded images on a Discord message: [{url, name, type}]."""
    out = []
    for a in getattr(msg, "attachments", None) or []:
        out.append({"url": a.url, "name": a.filename, "type": (a.content_type or "").split(";")[0].lower(), "size": a.size or 0})
    for e in getattr(msg, "embeds", None) or []:
        for part in (getattr(e, "image", None), getattr(e, "thumbnail", None)):
            url = getattr(part, "url", None) if part else None
            if url:
                out.append({"url": url, "name": "embedded image", "type": "image/*", "size": 0})
    return out


def _shrink(data: bytes) -> tuple[bytes, str] | None:
    """Re-encode an image as JPEG that fits the API limits. None if Pillow can't read it."""
    try:
        from io import BytesIO
        from PIL import Image
        im = Image.open(BytesIO(data))
        im.thumbnail((IMG_MAX_SIDE, IMG_MAX_SIDE))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        for q in (85, 70, 55):
            buf = BytesIO()
            im.save(buf, "JPEG", quality=q)
            if buf.tell() <= IMG_MAX_BYTES:
                return buf.getvalue(), "image/jpeg"
    except Exception as e:
        log.info("image shrink failed: %s", e)
    return None


def _sniff(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return ""


async def file_blocks(http, media: list[dict], budget: dict) -> list[dict]:
    """Download files and turn them into Claude content blocks (image / document / text).
    budget = {"images": n} shared across the whole request."""
    import base64
    blocks = []
    for m in media:
        name, ctype, url = m["name"], m["type"], m["url"]
        low = name.lower()
        is_img = ctype.startswith("image/")
        is_pdf = ctype == "application/pdf" or low.endswith(".pdf")
        is_text = ctype.startswith("text/") or low.endswith(TEXT_EXT)
        if not (is_img or is_pdf or is_text):
            blocks.append({"type": "text", "text": f"[attached file: {name} ({ctype or 'unknown type'}), can't be opened]"})
            continue
        if is_img and budget["images"] <= 0:
            blocks.append({"type": "text", "text": f"[image {name} not loaded: image limit reached for this message]"})
            continue
        if (is_pdf and m["size"] > PDF_MAX_BYTES) or (is_text and m["size"] > TEXT_MAX_BYTES):
            blocks.append({"type": "text", "text": f"[attached file: {name} is too large to read]"})
            continue
        try:
            r = await http.get(url, follow_redirects=True, timeout=30)
            r.raise_for_status()
            data = r.content
        except Exception as e:
            blocks.append({"type": "text", "text": f"[couldn't download {name}: {e}]"})
            continue
        if is_text:
            blocks.append({"type": "text", "text": f"[file {name}]\n{data[:TEXT_MAX_BYTES].decode('utf-8', 'replace')}"})
            continue
        real = _sniff(data) or ctype
        if is_pdf or real == "application/pdf":
            blocks.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(data).decode()}, "title": name})
            continue
        if real not in IMG_TYPES or len(data) > IMG_MAX_BYTES:
            fixed = _shrink(data)
            if not fixed:
                blocks.append({"type": "text", "text": f"[image {name} is in a format or size I can't read]"})
                continue
            data, real = fixed
        budget["images"] -= 1
        blocks.append({"type": "text", "text": f"[image: {name}]"})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": real, "data": base64.b64encode(data).decode()}})
    return blocks


def _embed_text(embeds) -> list[str]:
    out = []
    for e in embeds or []:
        bits = [getattr(e, "title", None) or "", getattr(e, "description", None) or ""]
        for f in getattr(e, "fields", None) or []:
            bits.append(f"{f.name}: {f.value}")
        if getattr(e, "footer", None) and getattr(e.footer, "text", None):
            bits.append(e.footer.text)
        t = "\n".join(b for b in bits if b).strip()
        if t:
            out.append(f"[card] {t}")
    return out



def msg_text(m) -> str:
    """Everything readable on a message: text, embed cards and forwarded messages."""
    parts = [getattr(m, "content", "") or ""]
    parts += _embed_text(getattr(m, "embeds", None))
    for snap in getattr(m, "message_snapshots", None) or []:
        inner = [getattr(snap, "content", "") or ""] + _embed_text(getattr(snap, "embeds", None))
        t = "\n".join(x for x in inner if x).strip()
        if t:
            parts.append(f"(forwarded)\n{t}")
    return "\n".join(x for x in parts if x).strip()


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def no_dash(text: str) -> str:
    """Remove em/en dashes without breaking grammar: ranges keep a hyphen, bullets stay bullets,
    and a dash between two thoughts becomes a full stop (never a comma splice)."""
    t = text or ""
    t = re.sub(r"(?m)^(\s*)[\u2014\u2013]\s+", r"\1- ", t)                       # dash bullet
    t = re.sub(r"(?<=\w)\s*\u2013\s*(?=\w)", "-", t)                              # 9–5, Mon–Fri
    t = re.sub(r"(?<=\d)\s*\u2014\s*(?=\d)", "-", t)                              # 9—5
    t = re.sub(r"\s*[\u2014\u2013]\s*$", "", t, flags=re.M)                         # trailing dash
    t = re.sub(r"([,;:.!?])\s*[\u2014\u2013]+\s*", r"\1 ", t)                          # dash after punctuation
    t = re.sub(r"\s*[\u2014\u2013]+\s*(\S?)", lambda m: (". " + m.group(1).upper()) if m.group(1).isalpha() else (": " + m.group(1)).rstrip(), t)  # between thoughts ($500 etc. get a colon)
    return re.sub(r"([.!?:;,])\.\s", r"\1 ", t)                                       # no doubled stops


def split_message(text: str, limit: int = 1900) -> list[str]:
    """Split on paragraph/line boundaries so each chunk fits one Discord message. Strips em/en dashes."""
    text = no_dash(text).strip() or "(no reply)"
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


async def send_rich(channel, text: str, mentions, reply_to=None):
    """Post text; markdown tables go out as a spreadsheet image + CSV. First message replies to reply_to."""
    first = [reply_to]

    async def post(content=None, files=None):
        if first[0] is not None:
            m, first[0] = first[0], None
            try:
                return await m.reply(content, files=files, mention_author=False, allowed_mentions=mentions)
            except discord.DiscordException:
                pass  # the tagged message was deleted
        return await channel.send(content, files=files, allowed_mentions=mentions)

    n = 0
    for kind, part in split_tables(text):
        if kind == "text":
            for chunk in split_message(part):
                await post(chunk)
            continue
        n += 1
        try:
            groups = column_groups(part)
            for g, cols in enumerate(groups, 1):
                files = [discord.File(BytesIO(render_png(cols)), filename=f"table-{n}{'abcdefghij'[g - 1] if len(groups) > 1 else ''}.png")]
                last = g == len(groups)
                if last:
                    files.append(discord.File(BytesIO(to_csv(part)), filename=f"table-{n}.csv"))
                label = f"📊 {len(part) - 1} rows" + (f" · part {g}/{len(groups)}" if len(groups) > 1 else "") + (" · full CSV attached for Sheets/Excel" if last else "")
                await post(label, files=files)
        except Exception as e:
            log.warning("table render failed: %s", e)
            for chunk in split_message("\n".join(" | ".join(r) for r in part)):
                await post(chunk)
    if first[0] is not None:  # nothing was sent
        await post("(no reply)")

