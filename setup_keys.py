"""Create or update .env, then check everything works.
Run:  .venv\\Scripts\\python setup_keys.py      (typing of secrets is hidden)"""
import getpass
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV, EXAMPLE = HERE / ".env", HERE / ".env.example"
ASK = [
    ("DISCORD_TOKEN", "Discord bot token (Developer Portal > Bot > Reset Token)", True),
    ("ANTHROPIC_API_KEY", "Claude API key (console.anthropic.com > API Keys)", True),
    ("GUILD_ID", "Server ID (Discord: right-click the server icon > Copy Server ID)", False),
    ("OWNER_ID", "Your own Discord user ID, optional (right-click your name > Copy User ID)", False),
]


def read_env(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def set_env(path: Path, values: dict) -> None:
    """Update KEY=value lines in place (keeps comments and other settings); add missing keys at the end."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    done = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and k in values:
            lines[i] = f"{k}={values[k]}"
            done.add(k)
    lines += [f"{k}={v}" for k, v in values.items() if k not in done]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    if not ENV.exists():
        shutil.copy(EXAMPLE, ENV)
        print("Created .env")
    current = read_env(ENV)
    new = {}
    for key, label, secret in ASK:
        keep = " [Enter = keep current]" if current.get(key) else ""
        val = (getpass.getpass if secret else input)(f"{label}{keep}: ").strip()
        if val:
            new[key] = val
    if new:
        set_env(ENV, new)
        print(f"Saved {', '.join(new)} to .env")
    print("\nChecking keys...")
    import check_keys
    check_keys.load_dotenv(ENV, override=True)
    print("\nAll good. Start Gloop with start.bat (or autostart.bat to start it with Windows)." if check_keys.run_all()
          else "\nRun this again to fix the FAIL lines.")


if __name__ == "__main__":
    main()
