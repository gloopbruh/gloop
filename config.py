"""Settings from .env. Everything Gloop needs to run on one PC, 24/7."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

OWNER_NAME = "gloop"          # who built this bot; shown on every forum post and in /about
OWNER_HANDLE = "GLOOPBRUH"    # Discord handle
CREDIT = f"built by {OWNER_NAME} (@{OWNER_HANDLE})"


@dataclass
class Settings:
    token: str
    guild_id: int
    anthropic_key: str = ""
    claude_model: str = "claude-sonnet-5-5"
    whisper_model: str = "small.en"
    whisper_device: str = "cpu"
    chunk_minutes: float = 5
    data_dir: Path = Path("data")
    owner_id: int = 0                 # GLOOPBRUH's Discord user id (optional; found by handle if missing)
    admin_ids: set[int] = field(default_factory=set)
    ignore_channel_ids: set[int] = field(default_factory=set)
    voice_replies: bool = True
    voice_whisper_model: str = "tiny.en"
    voice_claude_model: str = "claude-haiku-4-5"
    vt_api_key: str = ""               # VirusTotal (free key) for file scanning; empty = local checks only
    vt_upload: bool = False            # deep scan: upload unknown files to VirusTotal (files become visible to VT researchers)
    verify_min_age_days: int = 7       # accounts younger than this can't pass #verify
    verify_kick_hours: int = 24        # unverified members are removed after this (0 = never)
    trusted_ids: set[int] = field(default_factory=set)   # anti-nuke never acts on these (plus owner); /trust edits it
    hwid_releases_repo: str = ""       # owner/repo holding HWID Checker latest.json; empty = release watcher off
    hwid_data_dir: Path = Path(os.environ.get("LOCALAPPDATA", "")) / "HWIDChecker"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "gloop.db"

    @property
    def notes_dir(self) -> Path:
        return self.data_dir / "knowledge"

    @property
    def voice_state_file(self) -> Path:
        return self.data_dir / "voice_state.json"


def _ids(raw: str) -> set[int]:
    return {int(x) for x in (raw or "").replace(" ", "").split(",") if x.isdigit()}


def load_settings() -> Settings:
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("DISCORD_TOKEN missing. Run: .venv\\Scripts\\python setup_keys.py")
    return Settings(
        token=token,
        guild_id=int(os.getenv("GUILD_ID", "0") or 0),
        anthropic_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        claude_model=os.getenv("CLAUDE_MODEL", "").strip() or "claude-sonnet-5-5",
        whisper_model=os.getenv("WHISPER_MODEL", "").strip() or "small.en",
        whisper_device=os.getenv("WHISPER_DEVICE", "").strip() or "cpu",
        chunk_minutes=float(os.getenv("CHUNK_MINUTES", "5") or 5),
        data_dir=Path(os.getenv("DATA_DIR", "").strip() or "data"),
        owner_id=int(os.getenv("OWNER_ID", "0") or 0),
        admin_ids=_ids(os.getenv("ADMIN_IDS", "")),
        ignore_channel_ids=_ids(os.getenv("IGNORE_CHANNEL_IDS", "")),
        voice_replies=os.getenv("VOICE_REPLIES", "on").strip().lower() not in ("off", "no", "false", "0"),
        voice_whisper_model=os.getenv("VOICE_WHISPER_MODEL", "").strip() or "tiny.en",
        voice_claude_model=os.getenv("VOICE_CLAUDE_MODEL", "").strip() or "claude-haiku-4-5",
        hwid_releases_repo=os.getenv("HWID_RELEASES_REPO", "").strip(),
        vt_api_key=os.getenv("VT_API_KEY", "").strip(),
        vt_upload=os.getenv("VT_UPLOAD", "off").strip().lower() in ("1", "on", "true", "yes"),
        trusted_ids=_ids(os.getenv("TRUSTED_IDS", "")),
        verify_min_age_days=int(os.getenv("VERIFY_MIN_AGE_DAYS", "7") or 7),
        verify_kick_hours=int(os.getenv("VERIFY_KICK_HOURS", "24") or 0),
    )
