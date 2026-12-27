"""HWID Checker connection. Reads the exports HWID Checker saves (.json / .csv / .txt), compares two scans,
warns when serials are posted unmasked, and watches the public releases feed (latest.json)."""
import csv
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# Same rule HWID Checker uses to decide which identifiers are sensitive (Theme.cs).
SENSITIVE = re.compile(r"serial|\bid\b|uuid|guid|mac|hash|unique|signature|instance|asset|computer name|machineid|hardwareid|product id|code|fingerprint", re.I)
COMPONENTS = ["BIOS", "Motherboard", "CPU", "GPU", "Storage", "Network", "Displays", "System"]
MASK = "•"


@dataclass
class Item:
    component: str
    group: str
    name: str
    current: str | None
    baseline: str | None = None
    status: str = "Same"     # Same | Changed | New | Removed


@dataclass
class Report:
    app: str = "HWID Checker"
    exported: str = ""
    fingerprint: str = ""
    items: list[Item] = field(default_factory=list)

    @property
    def changes(self) -> list[Item]:
        return [i for i in self.items if i.status.lower() not in ("same", "")]


def mask(v: str | None) -> str | None:
    if not v or len(v) <= 4 or MASK in v or v in ("(empty)", "(unavailable)", "(removed)"):
        return v
    return MASK * min(8, len(v) - 4) + v[-4:]


def unmasked(report: Report) -> list[Item]:
    """Sensitive identifiers that were posted in full (should be masked before sharing)."""
    bad = []
    for i in report.items:
        if SENSITIVE.search(i.name) and any(v and len(v) > 4 and MASK not in v and v not in ("(empty)", "(unavailable)") for v in (i.current, i.baseline)):
            bad.append(i)
    return bad


def looks_like_export(name: str, text: str) -> bool:
    low = (name or "").lower()
    head = (text or "")[:400]
    return low.startswith("hwid_") or "HWID Checker" in head or head.startswith("Component,Group,Identifier")


def parse(text: str, name: str = "") -> Report:
    text = (text or "").lstrip("\ufeff")
    if text.lstrip().startswith("{"):
        return _parse_json(text)
    if text.startswith("Component,Group,Identifier"):
        return _parse_csv(text)
    return _parse_txt(text)


def _parse_json(text: str) -> Report:
    d = json.loads(text)
    r = Report(app=str(d.get("app") or "HWID Checker"), exported=str(d.get("exported") or ""), fingerprint=str(d.get("fingerprint") or ""))
    for x in d.get("identifiers") or []:
        r.items.append(Item(str(x.get("component") or ""), str(x.get("group") or ""), str(x.get("name") or ""),
                            x.get("current"), x.get("baseline"), str(x.get("status") or "Same")))
    return r


def _parse_csv(text: str) -> Report:
    r = Report()
    for row in csv.DictReader(io.StringIO(text)):
        r.items.append(Item(row.get("Component", ""), row.get("Group", ""), row.get("Identifier", ""),
                            row.get("Current value") or None, row.get("Baseline value") or None, row.get("Status") or "Same"))
    return r


_TXT_ROW = re.compile(r"^\s{2}(?P<name>[^:]+):\s(?P<val>.*?)(?:\s{3}\[(?P<status>[A-Z]+), baseline: (?P<base>.*)\])?\s*$")


def _parse_txt(text: str) -> Report:
    r = Report()
    comp = group = ""
    for line in text.splitlines():
        if line.startswith("HWID Checker"):
            r.app = line.split(":")[0].strip()
        elif line.startswith("Scanned:"):
            r.exported = line.split("Scanned:", 1)[1].split("Baseline:")[0].strip()
        elif line.startswith("Fingerprint:"):
            r.fingerprint = line.split(":", 1)[1].strip()
        elif re.match(r"^\[(.+?) / (.+)\]$", line.strip()):
            comp, group = re.match(r"^\[(.+?) / (.+)\]$", line.strip()).groups()
        elif (m := _TXT_ROW.match(line)) and comp:
            base = m.group("base")
            r.items.append(Item(comp, group, m.group("name").strip(), m.group("val"),
                                None if base in (None, "-") else base, (m.group("status") or "Same").title()))
    return r


def summary(report: Report, max_changes: int = 15) -> str:
    """Discord-ready summary. Values are always shown masked."""
    by = {}
    for i in report.items:
        by.setdefault(i.component, 0)
        by[i.component] += 1
    lines = [f"🖥️ **{report.app} export**" + (f" · scanned {report.exported}" if report.exported else ""),
             f"{len(report.items)} identifiers across {len(by)} components: " + ", ".join(f"{c} {n}" for c, n in sorted(by.items(), key=lambda kv: COMPONENTS.index(kv[0]) if kv[0] in COMPONENTS else 99))]
    if report.fingerprint:
        lines.append(f"Fingerprint: `{mask(report.fingerprint)}`")
    ch = report.changes
    if not ch:
        lines.append("✅ No changes against the saved baseline.")
    else:
        lines.append(f"⚠️ **{len(ch)} change(s) against the baseline:**")
        for i in ch[:max_changes]:
            lines.append(f"- {i.component} / {i.group} / **{i.name}**: {i.status.lower()} (`{mask(i.baseline) or '-'}` → `{mask(i.current) or '-'}`)")
        if len(ch) > max_changes:
            lines.append(f"- …and {len(ch) - max_changes} more")
    bad = unmasked(report)
    if bad:
        lines.append(f"🔒 Heads up: {len(bad)} serial-type value(s) in this file are not masked. Delete the post and re-export with "
                     "**Mask exports** on (HWID Checker > Settings) before sharing hardware IDs publicly.")
    return "\n".join(lines)


def compare(a: Report, b: Report) -> list[tuple[str, str | None, str | None]]:
    """What differs between two exports: [(component/group/name, value in a, value in b)]."""
    ka = {(i.component, i.group, i.name): i.current for i in a.items}
    kb = {(i.component, i.group, i.name): i.current for i in b.items}
    out = []
    for k in sorted(set(ka) | set(kb), key=lambda k: (COMPONENTS.index(k[0]) if k[0] in COMPONENTS else 99, k)):
        if ka.get(k) != kb.get(k):
            out.append((" / ".join(k), ka.get(k), kb.get(k)))
    return out


def compare_text(a: Report, b: Report, max_rows: int = 25) -> str:
    diff = compare(a, b)
    if not diff:
        return "✅ The two exports match: no identifier differs."
    lines = [f"🔍 **{len(diff)} identifier(s) differ** between the two exports:"]
    lines += [f"- {k}: `{mask(x) or '(none)'}` → `{mask(y) or '(none)'}`" for k, x, y in diff[:max_rows]]
    if len(diff) > max_rows:
        lines.append(f"- …and {len(diff) - max_rows} more")
    return "\n".join(lines)


# ---------- releases feed ----------
def manifest_url(repo: str) -> str:
    return f"https://raw.githubusercontent.com/{repo}/main/latest.json"


def release_post(m: dict, repo: str) -> str:
    notes = str(m.get("notes") or "").strip()
    return (f"📦 **HWID Checker {m.get('version')}** is out.\n"
            + (f"{notes[:1500]}\n" if notes else "")
            + f"Download: <https://github.com/{repo}/releases/latest>\n"
            + (f"-# SHA-256 `{m['sha256']}`" if m.get("sha256") else ""))


def version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:4])


# ---------- this PC's own HWID Checker data (owner only) ----------
def local_history(data_dir: Path, limit: int = 15) -> list[dict]:
    """Newest change events from HWID Checker on this PC (%LOCALAPPDATA%\\HWIDChecker\\history.json)."""
    p = Path(data_dir) / "history.json"
    try:
        events = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(reversed(events))[:limit]


def history_text(events: list[dict]) -> str:
    if not events:
        return "No HWID Checker history on this PC (open HWID Checker and save a baseline first)."
    lines = ["🕘 **HWID Checker history on this PC** (newest first):"]
    for e in events:
        lines.append(f"- {str(e.get('Time', ''))[:16].replace('T', ' ')} · {e.get('Type')}: {e.get('Component')} / {e.get('Name')}"
                     + (f" (`{mask(e.get('Old')) or '-'}` → `{mask(e.get('New')) or '-'}`)" if e.get("Old") or e.get("New") else ""))
    return "\n".join(lines)
