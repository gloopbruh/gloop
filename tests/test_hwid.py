import json

import hwid

JSON_EXPORT = json.dumps({
    "exported": "2026-12-20T10:00:00", "app": "HWID Checker 1.3.0", "fingerprint": "••••••••A1B2",
    "identifiers": [
        {"component": "Storage", "group": "Disk 0", "name": "Serial number", "current": "••••••••9F3C", "baseline": "••••••••77AA", "status": "Changed"},
        {"component": "CPU", "group": "Processor", "name": "Name", "current": "AMD Ryzen 7", "baseline": "AMD Ryzen 7", "status": "Same"},
        {"component": "Network", "group": "Ethernet", "name": "MAC address", "current": "00:11:22:33:44:55", "baseline": None, "status": "New"},
    ]})
CSV_EXPORT = "Component,Group,Identifier,Current value,Baseline value,Status\r\nBIOS,Firmware,Serial number,ABCDEF123456,ABCDEF123456,Same\r\nGPU,Adapter 0,Name,RTX 4070,,New"
TXT_EXPORT = """HWID Checker: All hardware
Scanned: 2026-12-20 10:00:00   Baseline: 2026-12-01 09:00:00
Fingerprint: ••••••••A1B2

[Storage / Disk 0]
  Serial number: ••••••••9F3C   [CHANGED, baseline: ••••••••77AA]
  Model: Samsung 990
[CPU / Processor]
  Name: AMD Ryzen 7
"""


def test_reads_all_three_export_formats():
    j, c, t = hwid.parse(JSON_EXPORT, "hwid_all.json"), hwid.parse(CSV_EXPORT), hwid.parse(TXT_EXPORT)
    assert len(j.items) == 3 and [i.status for i in j.changes] == ["Changed", "New"]
    assert len(c.items) == 2 and c.items[0].component == "BIOS"
    assert len(t.items) == 3 and t.changes[0].name == "Serial number" and t.changes[0].baseline == "••••••••77AA"
    assert t.fingerprint == "••••••••A1B2" and t.exported.startswith("2026-12-20")


def test_summary_masks_values_and_warns_about_unmasked_serials():
    s = hwid.summary(hwid.parse(JSON_EXPORT))
    assert "2 change(s)" in s and "Serial number" in s
    assert "00:11:22:33:44:55" not in s and "••••••••4:55" in s      # MAC shown masked
    assert "not masked" in s                                           # the MAC was posted in full
    clean = hwid.summary(hwid.parse(TXT_EXPORT))
    assert "not masked" not in clean


def test_compare_two_exports():
    a = hwid.parse(TXT_EXPORT)
    b = hwid.parse(TXT_EXPORT.replace("Samsung 990", "WD SN850"))
    diff = hwid.compare(a, b)
    assert diff == [("Storage / Disk 0 / Model", "Samsung 990", "WD SN850")]
    assert "1 identifier(s) differ" in hwid.compare_text(a, b) and "match" in hwid.compare_text(a, a)


def test_detects_exports_and_release_feed():
    assert hwid.looks_like_export("hwid_all_20261220.json", "{}") and hwid.looks_like_export("x.txt", TXT_EXPORT)
    assert not hwid.looks_like_export("notes.txt", "just notes")
    assert hwid.version_tuple("1.10.0") > hwid.version_tuple("1.9.3") > hwid.version_tuple("")
    post = hwid.release_post({"version": "1.4.0", "notes": "New security page", "sha256": "ab"}, "o/r")
    assert "HWID Checker 1.4.0" in post and "github.com/o/r/releases/latest" in post


def test_local_history(tmp_path):
    (tmp_path / "history.json").write_text(json.dumps([{"Time": "2026-12-01T09:00:00", "Type": "Changed", "Component": "Storage", "Name": "Serial number", "Old": "AAAA1111", "New": "BBBB2222"}]))
    text = hwid.history_text(hwid.local_history(tmp_path))
    assert "Storage / Serial number" in text and "BBBB2222" not in text and "2222" in text
    assert "No HWID Checker history" in hwid.history_text(hwid.local_history(tmp_path / "missing"))
