"""File scanner: every attachment posted in the server is checked before people open it.

1. Deep local inspection (no network): real file type from magic bytes vs. the name, double extensions,
   executables and scripts, Office macros, packed / high-entropy executables (UPX etc.), archives that
   hide executables, password-protected archives.
2. VirusTotal hash lookup (SHA-256, free API key): the verdicts of ~70 antivirus engines for files seen before.
3. Deep scan (optional, VT_UPLOAD=on): unknown files are uploaded to VirusTotal and analysed. Uploaded files
   become visible to VirusTotal's paying researchers, so this is off unless switched on.

Verdicts: malicious -> deleted everywhere. risky -> allowed with a warning in research channels (people here
reverse real binaries), deleted elsewhere. clean -> nothing happens.
"""
import asyncio
import hashlib
import io
import logging
import math
import re
import struct
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field

log = logging.getLogger("gloop-scanner")

VT = "https://www.virustotal.com/api/v3"
VT_MIN_MALICIOUS = 3          # engines that must say "malicious" before we call it malware (single hits are often false positives)
MAX_DOWNLOAD = 100 * 1024 * 1024
VT_UPLOAD_MAX = 32 * 1024 * 1024

EXEC_EXT = {"exe", "scr", "com", "pif", "msi", "msix", "msp", "dll", "sys", "cpl", "ocx", "drv", "efi", "elf", "so", "dylib", "apk", "app"}
SCRIPT_EXT = {"bat", "cmd", "ps1", "psm1", "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta", "jar", "lnk", "reg", "scf", "url", "inf", "sh", "py", "pyw"}
MACRO_EXT = {"docm", "dotm", "xlsm", "xltm", "xlam", "pptm", "potm", "ppam", "sldm"}
DISK_EXT = {"iso", "img", "vhd", "vhdx"}
BENIGN_LOOKING = {"pdf", "png", "jpg", "jpeg", "gif", "webp", "mp4", "mov", "mp3", "txt", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "zip", "csv", "json"}
ARCHIVE_EXT = {"zip", "rar", "7z", "gz", "tar", "tgz", "xz", "bz2", "cab"}


@dataclass
class Result:
    name: str
    sha256: str
    size: int
    kind: str                       # detected real type
    verdict: str = "clean"          # clean | risky | malicious
    reasons: list[str] = field(default_factory=list)
    vt: dict | None = None          # {"malicious": n, "suspicious": n, "total": n, "label": str, "link": str}

    def flag(self, level: str, reason: str):
        order = {"clean": 0, "risky": 1, "malicious": 2}
        if order[level] > order[self.verdict]:
            self.verdict = level
        self.reasons.append(reason)


def sniff(data: bytes) -> str:
    """Real file type from its first bytes."""
    if data[:2] == b"MZ":
        return "windows-executable"
    if data[:4] == b"\x7fELF":
        return "linux-executable"
    if data[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf"):
        return "mac-executable"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    if data[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if data[:4] == b"Rar!":
        return "rar"
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "ole-office"
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff" or data[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    if data[:4] == b"L\x00\x00\x00":
        return "windows-shortcut"
    return "data"


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in Counter(data).values())


def pe_info(data: bytes) -> dict:
    """Section names and entropy of a Windows executable (enough to spot packers like UPX)."""
    try:
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\x00\x00":
            return {}
        nsec = struct.unpack_from("<H", data, pe + 6)[0]
        opt = struct.unpack_from("<H", data, pe + 20)[0]
        base = pe + 24 + opt
        secs = []
        for i in range(min(nsec, 40)):
            off = base + i * 40
            name = data[off:off + 8].rstrip(b"\x00").decode("latin-1", "replace")
            raw_size, raw_ptr = struct.unpack_from("<II", data, off + 16)
            chunk = data[raw_ptr:raw_ptr + min(raw_size, 4 * 1024 * 1024)]
            secs.append({"name": name, "entropy": round(entropy(chunk), 2), "size": raw_size})
        return {"sections": secs}
    except (struct.error, IndexError):
        return {}


PACKER_SECTIONS = re.compile(r"^(upx\d?|\.aspack|\.adata|\.mpress\d?|\.petite|\.nsp\d|\.themida|\.vmp\d|\.enigma\d?|pec\d?|\.packed)$", re.I)


def ext_of(name: str) -> tuple[str, str]:
    parts = name.lower().rsplit(".", 2)
    last = parts[-1] if len(parts) > 1 else ""
    prev = parts[-2] if len(parts) > 2 else ""
    return last, prev


def inspect_zip(data: bytes, r: Result, depth: int = 0):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        r.flag("risky", "broken zip archive")
        return
    infos = z.infolist()
    if any(i.flag_bits & 0x1 for i in infos):
        r.flag("risky", "password-protected archive (contents can't be scanned)")
    names = [i.filename for i in infos]
    if any(n.lower().endswith(("word/vbaproject.bin", "xl/vbaproject.bin", "ppt/vbaproject.bin")) for n in names):
        r.flag("risky", "Office document with macros")
    inner_exec = [n for n in names if ext_of(n)[0] in EXEC_EXT | SCRIPT_EXT]
    if inner_exec:
        r.flag("risky", f"archive contains executables/scripts: {', '.join(inner_exec[:3])}{'…' if len(inner_exec) > 3 else ''}")
    for i in infos:
        last, prev = ext_of(i.filename)
        if last in EXEC_EXT | SCRIPT_EXT and prev in BENIGN_LOOKING:
            r.flag("malicious", f"disguised file inside archive: {i.filename}")
    if len(infos) and sum(i.file_size for i in infos) > 2 * 1024**3:
        r.flag("risky", "archive expands to over 2 GB (zip bomb?)")
    if depth == 0:
        for i in infos[:20]:
            if not (i.flag_bits & 0x1) and i.file_size < 20 * 1024 * 1024 and ext_of(i.filename)[0] == "zip":
                try:
                    inspect_zip(z.read(i), r, depth + 1)
                except Exception:
                    pass


def inspect(name: str, data: bytes) -> Result:
    """Deep local inspection. No network."""
    r = Result(name=name, sha256=hashlib.sha256(data).hexdigest(), size=len(data), kind=sniff(data))
    last, prev = ext_of(name)
    is_exec_bytes = r.kind in ("windows-executable", "linux-executable", "mac-executable")
    if prev in BENIGN_LOOKING and last in EXEC_EXT | SCRIPT_EXT:
        r.flag("malicious", f"double extension (.{prev}.{last}): looks like a .{prev} but runs as a program")
    if is_exec_bytes and last not in EXEC_EXT:
        r.flag("malicious", f"executable disguised as .{last or 'no extension'}")
    if "\u202e" in name:
        r.flag("malicious", "right-to-left override character hides the real extension")
    if is_exec_bytes or last in EXEC_EXT:
        r.flag("risky", "executable program")
    elif last in SCRIPT_EXT or r.kind == "windows-shortcut":
        r.flag("risky", "script or shortcut that runs code")
    if last in MACRO_EXT:
        r.flag("risky", "macro-enabled Office file")
    if last in DISK_EXT:
        r.flag("risky", "disk image (often used to smuggle executables past Windows protections)")
    if r.kind == "ole-office" and (b"VBA" in data or b"Macros" in data or b"_VBA_PROJECT" in data):
        r.flag("risky", "old-format Office file with macros")
    if r.kind == "zip":
        inspect_zip(data, r)
    if r.kind in ("rar", "7z") or (last in ARCHIVE_EXT and r.kind not in ("zip",)):
        r.flag("risky", f"{r.kind if r.kind != 'data' else last} archive (contents can't be inspected locally)")
    if r.kind == "windows-executable":
        secs = pe_info(data).get("sections", [])
        packed = [s["name"] for s in secs if PACKER_SECTIONS.match(s["name"] or "")]
        if packed:
            r.flag("risky", f"packed executable ({', '.join(packed)})")
        elif any(s["entropy"] > 7.4 and s["size"] > 4096 for s in secs):
            r.flag("risky", "high-entropy sections (packed or encrypted code)")
    return r


class VirusTotal:
    """VirusTotal API v3. Free key: 4 requests/minute, 500/day. Calls are spaced to stay under that."""

    def __init__(self, http, api_key: str, per_minute: int = 4):
        self.http, self.key = http, api_key
        self.gap = 60.0 / max(1, per_minute)
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def _call(self, method: str, url: str, **kw):
        async with self._lock:
            wait = self._last + self.gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
            return await self.http.request(method, url, headers={"x-apikey": self.key}, timeout=60, **kw)

    @staticmethod
    def summary(attrs: dict, sha256: str) -> dict:
        stats = attrs.get("last_analysis_stats") or attrs.get("stats") or {}
        label = ((attrs.get("popular_threat_classification") or {}).get("suggested_threat_label")) or ""
        return {"malicious": int(stats.get("malicious", 0)), "suspicious": int(stats.get("suspicious", 0)),
                "total": sum(int(v) for v in stats.values() if isinstance(v, int)), "label": label,
                "link": f"https://www.virustotal.com/gui/file/{sha256}"}

    async def lookup(self, sha256: str) -> dict | None:
        """Known file -> verdict summary. Unknown -> None."""
        r = await self._call("GET", f"{VT}/files/{sha256}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return self.summary(r.json()["data"]["attributes"], sha256)

    async def upload(self, name: str, data: bytes, sha256: str, wait_s: int = 180) -> dict | None:
        """Deep scan: upload and wait for the analysis (up to wait_s)."""
        url = f"{VT}/files"
        if len(data) > VT_UPLOAD_MAX:
            r = await self._call("GET", f"{VT}/files/upload_url")
            r.raise_for_status()
            url = r.json()["data"]
        r = await self._call("POST", url, files={"file": (name, data)})
        r.raise_for_status()
        aid = r.json()["data"]["id"]
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            await asyncio.sleep(20)
            a = await self._call("GET", f"{VT}/analyses/{aid}")
            a.raise_for_status()
            attrs = a.json()["data"]["attributes"]
            if attrs.get("status") == "completed":
                return self.summary(attrs, sha256)
        return None


def apply_vt(r: Result, vt: dict | None):
    r.vt = vt
    if not vt:
        return
    if vt["malicious"] >= VT_MIN_MALICIOUS:
        r.flag("malicious", f"VirusTotal: {vt['malicious']}/{vt['total']} engines detect it" + (f" ({vt['label']})" if vt["label"] else ""))
    elif vt["malicious"] or vt["suspicious"]:
        r.flag("risky", f"VirusTotal: {vt['malicious'] + vt['suspicious']}/{vt['total']} engines flag it")


async def scan(name: str, data: bytes, vt: VirusTotal | None = None, deep: bool = False) -> Result:
    r = inspect(name, data)
    if vt is not None:
        try:
            known = await vt.lookup(r.sha256)
            if known is None and deep and (r.verdict != "clean" or r.kind not in ("image", "pdf")):
                r.reasons.append("unknown to VirusTotal: uploaded for a deep scan")
                known = await vt.upload(name, data, r.sha256)
            elif known is None:
                r.reasons.append("never seen by VirusTotal")
            apply_vt(r, known)
        except Exception as e:
            log.warning("VirusTotal check failed for %s: %s", name, e)
            r.reasons.append("VirusTotal check failed")
    return r


def report(r: Result, author_mention: str, deleted: bool) -> str:
    head = {"malicious": "🛑 **Malicious file removed**", "risky": "⚠️ **Risky file**", "clean": "✅ File looks clean"}[r.verdict]
    if r.verdict == "risky" and deleted:
        head = "⚠️ **Risky file removed** (only allowed in research channels)"
    lines = [f"{head}: `{r.name}` from {author_mention}"]
    lines += [f"- {x}" for x in r.reasons[:6]]
    if r.vt:
        lines.append(f"- Report: <{r.vt['link']}>")
    lines.append(f"-# SHA-256 `{r.sha256}`")
    return "\n".join(lines)
