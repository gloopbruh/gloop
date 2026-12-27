import asyncio
import io
import struct
import zipfile
from types import SimpleNamespace as NS

import scanner


def pe(sections=(("UPX0", b"\x00" * 600),)):
    """Tiny but valid-enough PE with named sections."""
    head = bytearray(b"MZ" + b"\x00" * 0x3A + struct.pack("<I", 0x40))
    head += b"PE\x00\x00" + struct.pack("<HHIIIHH", 0x14C, len(sections), 0, 0, 0, 0, 0)
    table, body, off = b"", b"", 0x200
    for name, data in sections:
        table += name.encode().ljust(8, b"\x00") + struct.pack("<IIIIIIHHI", len(data), 0, len(data), off + len(body), 0, 0, 0, 0, 0)
        body += data
    out = bytes(head) + table
    return out + b"\x00" * (off - len(out)) + body


def zipped(files, encrypt=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    b = bytearray(buf.getvalue())
    if encrypt:  # set the "encrypted" flag bit on every entry (local + central headers)
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            i = b.find(sig)
            while i != -1:
                b[i + off] |= 1
                i = b.find(sig, i + 4)
    return bytes(b)


def test_clean_files():
    assert scanner.inspect("notes.txt", b"hello world").verdict == "clean"
    assert scanner.inspect("pic.png", b"\x89PNG\r\n\x1a\n" + b"0" * 50).verdict == "clean"
    assert scanner.inspect("src.zip", zipped({"main.c": "int main(){}"})).verdict == "clean"


def test_disguises_are_malicious():
    assert scanner.inspect("invoice.pdf.exe", pe()).verdict == "malicious"
    assert scanner.inspect("cat.png", pe()).verdict == "malicious"                 # MZ bytes in a .png
    assert scanner.inspect("gnp.\u202eexe", b"MZ").verdict == "malicious"
    r = scanner.inspect("pics.zip", zipped({"photo.jpg.scr": "MZ"}))
    assert r.verdict == "malicious" and any("disguised" in x for x in r.reasons)


def test_risky_files():
    r = scanner.inspect("tool.exe", pe())
    assert r.verdict == "risky" and any("packed" in x for x in r.reasons)
    assert scanner.inspect("run.bat", b"@echo off").verdict == "risky"
    assert scanner.inspect("report.docm", b"PK\x03\x04").verdict == "risky"
    assert any("password" in x for x in scanner.inspect("x.zip", zipped({"a.txt": "x"}, encrypt=True)).reasons)
    assert any("executables" in x for x in scanner.inspect("x.zip", zipped({"setup.exe": "MZ"})).reasons)
    assert scanner.inspect("a.rar", b"Rar!\x1a\x07\x00").verdict == "risky"
    assert scanner.inspect("disk.iso", b"\x00" * 10).verdict == "risky"


def test_entropy_and_sniff():
    assert scanner.entropy(b"\x00" * 100) == 0 and scanner.entropy(bytes(range(256))) == 8
    assert scanner.sniff(b"\x7fELF....") == "linux-executable" and scanner.sniff(b"%PDF-1.7") == "pdf"


class Resp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("headers")))
        for key, resp in self.routes.items():
            if key in url and (method != "POST" or "files" in kw):
                return resp
        return Resp(404, {"error": {"code": "NotFoundError"}})


def stats(m, s=0, u=60):
    return {"data": {"attributes": {"last_analysis_stats": {"malicious": m, "suspicious": s, "undetected": u, "harmless": 0},
                                    "popular_threat_classification": {"suggested_threat_label": "trojan.agent"}}}}


def test_virustotal_known_malware_is_malicious():
    http = FakeHttp({"/files/": Resp(200, stats(40))})
    vt = scanner.VirusTotal(http, "k", per_minute=6000)
    r = asyncio.run(scanner.scan("notes.txt", b"plain", vt=vt))
    assert r.verdict == "malicious" and "40/100" in r.reasons[0] and "trojan.agent" in r.reasons[0]
    assert http.calls[0][2] == {"x-apikey": "k"} and http.calls[0][1].endswith(r.sha256)
    assert "virustotal.com/gui/file/" in scanner.report(r, "@a", True)


def test_virustotal_one_engine_is_only_risky_and_unknown_not_uploaded_by_default():
    vt = scanner.VirusTotal(FakeHttp({"/files/": Resp(200, stats(1))}), "k", per_minute=6000)
    assert asyncio.run(scanner.scan("a.txt", b"x", vt=vt)).verdict == "risky"
    http = FakeHttp({})
    r = asyncio.run(scanner.scan("a.txt", b"x", vt=scanner.VirusTotal(http, "k", per_minute=6000)))
    assert r.verdict == "clean" and "never seen by VirusTotal" in r.reasons and all(m == "GET" for m, *_ in http.calls)


def test_deep_scan_uploads_unknown_files(monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(scanner.asyncio, "sleep", lambda s: real_sleep(0))
    http = FakeHttp({})

    async def request(method, url, **kw):
        http.calls.append((method, url))
        if method == "GET" and "/files/" in url:
            return Resp(404, {})
        if method == "POST":
            return Resp(200, {"data": {"id": "an1", "type": "analysis"}})
        return Resp(200, {"data": {"attributes": {"status": "completed", "stats": {"malicious": 9, "undetected": 50}}}})
    http.request = request
    r = asyncio.run(scanner.scan("tool.exe", pe(), vt=scanner.VirusTotal(http, "k", per_minute=6000), deep=True))
    assert r.verdict == "malicious" and any(m == "POST" for m, _ in http.calls)
