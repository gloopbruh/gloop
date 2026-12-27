"""Markdown tables in a reply become a spreadsheet image (PNG) plus a CSV. Discord can't show tables."""
import csv
import io
import re

from PIL import Image, ImageDraw, ImageFont

_SEP = re.compile(r"^:?-{2,}:?$")
SCALE = 2  # rendered at 2x so it stays sharp when Discord scales it or you zoom in
FONT_SIZE = 20 * SCALE
MAX_COL_PX = 320 * SCALE
PAD_X, PAD_Y, LINE_GAP = 12 * SCALE, 9 * SCALE, 4 * SCALE
MAX_COLS = 5  # wider tables are split into several images so Discord doesn't shrink them unreadable
BG, HEAD_BG, ZEBRA, GRID = (43, 45, 49), (30, 31, 34), (50, 52, 57), (70, 72, 78)
TEXT, HEAD_TEXT = (220, 222, 226), (255, 255, 255)
_FONTS = {False: ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"], True: ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]}


def _font(bold: bool):
    for name in _FONTS[bold]:
        try:
            return ImageFont.truetype(name, FONT_SIZE)
        except OSError:
            continue
    return ImageFont.load_default(size=FONT_SIZE)


def _cells(line: str) -> list[str]:
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _clean(c: str) -> str:
    return re.sub(r"\*\*|__|`", "", c).strip()


def _unfence(lines: list[str]) -> list[str]:
    """Drop ``` fences wrapped straight around a table (the model sometimes does that)."""
    fence = re.compile(r"^\s*```\w*\s*$")
    drop = set()
    for i, ln in enumerate(lines):
        if fence.match(ln):
            if i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
                drop.add(i)
            elif i > 0 and lines[i - 1].strip().startswith("|"):
                drop.add(i)
    return [ln for i, ln in enumerate(lines) if i not in drop]


def split_tables(text: str) -> list[tuple[str, object]]:
    """[("text", str) | ("table", rows)] in order. A table = header row, |---| row, then body rows."""
    lines = _unfence((text or "").split("\n"))
    out, buf, i = [], [], 0
    while i < len(lines):
        is_table = (
            lines[i].strip().startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|")
            and all(_SEP.match(c.replace(" ", "")) for c in _cells(lines[i + 1]) if c != "")
            and any(_cells(lines[i + 1]))
        )
        if not is_table:
            buf.append(lines[i])
            i += 1
            continue
        head = [_clean(c) for c in _cells(lines[i])]
        rows = [head]
        i += 2
        while i < len(lines) and lines[i].strip().startswith("|"):
            r = [_clean(c) for c in _cells(lines[i])]
            rows.append((r + [""] * len(head))[: len(head)])
            i += 1
        if "\n".join(buf).strip():
            out.append(("text", "\n".join(buf).strip("\n")))
        buf = []
        out.append(("table", rows))
    if "\n".join(buf).strip():
        out.append(("text", "\n".join(buf).strip("\n")))
    return out


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines = []
    for para in (text or "").split("\n"):
        cur = ""
        for word in para.split(" "):
            nxt = f"{cur} {word}" if cur else word
            if draw.textlength(nxt, font=font) <= width or not cur:
                cur = nxt
            else:
                lines.append(cur)
                cur = word
            while draw.textlength(cur, font=font) > width and len(cur) > 1:  # one very long word
                k = len(cur)
                while k > 1 and draw.textlength(cur[:k], font=font) > width:
                    k -= 1
                lines.append(cur[:k])
                cur = cur[k:]
        lines.append(cur)
    return lines or [""]


def render_png(rows: list[list[str]]) -> bytes:
    reg, bold = _font(False), _font(True)
    d = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    ncol = len(rows[0])
    widths = [min(MAX_COL_PX, max(d.textlength(r[c], font=bold if k == 0 else reg) for k, r in enumerate(rows)) or 10) for c in range(ncol)]
    widths = [int(w) + 1 for w in widths]
    line_h = FONT_SIZE + LINE_GAP
    wrapped = [[_wrap(d, r[c], bold if k == 0 else reg, widths[c]) for c in range(ncol)] for k, r in enumerate(rows)]
    heights = [max(len(cell) for cell in r) * line_h + 2 * PAD_Y for r in wrapped]
    W = sum(widths) + 2 * PAD_X * ncol + 1
    H = sum(heights) + 1
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    y = 0
    for k, r in enumerate(wrapped):
        fill = HEAD_BG if k == 0 else (ZEBRA if k % 2 == 0 else BG)
        draw.rectangle([0, y, W, y + heights[k]], fill=fill)
        x = 0
        for c, cell in enumerate(r):
            for j, ln in enumerate(cell):
                draw.text((x + PAD_X, y + PAD_Y + j * line_h), ln, font=bold if k == 0 else reg, fill=HEAD_TEXT if k == 0 else TEXT)
            x += widths[c] + 2 * PAD_X
            draw.line([x, 0, x, H], fill=GRID, width=SCALE)
        y += heights[k]
        draw.line([0, y, W, y], fill=GRID, width=SCALE)
    draw.rectangle([0, 0, W - 1, H - 1], outline=GRID)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def column_groups(rows: list[list[str]], max_cols: int = MAX_COLS) -> list[list[list[str]]]:
    """Split a wide table into narrower ones. Key columns (#, name) repeat in every piece so rows still line up."""
    ncol = len(rows[0])
    if ncol <= max_cols:
        return [rows]
    short_first = all(len(r[0]) <= 4 for r in rows[1:]) and ncol > 2
    key = 2 if short_first else 1
    rest = list(range(key, ncol))
    step = max_cols - key
    return [[[r[c] for c in [*range(key), *rest[i:i + step]]] for r in rows] for i in range(0, len(rest), step)]


def to_csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel opens it cleanly
