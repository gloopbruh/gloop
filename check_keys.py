"""Check the keys in .env work. Prints OK/FAIL per key, never the keys themselves.
Run:  .venv\\Scripts\\python check_keys.py"""
import json
import os
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv()


def call(url: str, headers: dict):
    req = urllib.request.Request(url, headers={"User-Agent": "gloop-check", **headers})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def check(name: str, fn) -> bool:
    if not os.environ.get(name):
        print(f"MISSING {name}: not in .env")
        return False
    try:
        print(f"OK   {name}: {fn()}")
        return True
    except urllib.error.HTTPError as e:
        why = "wrong or expired key" if e.code in (401, 403) else "error"
        try:
            body = json.loads(e.read() or b"{}")
            err = body.get("error")
            msg = err.get("message") if isinstance(err, dict) else body.get("message") or err
            why = str(msg)[:160] if msg else why
        except Exception:
            pass
        print(f"FAIL {name}: HTTP {e.code} ({why})")
    except Exception as e:
        print(f"FAIL {name}: {e}")
    return False


def discord_token():
    return f"bot = {call('https://discord.com/api/v10/users/@me', {'Authorization': 'Bot ' + os.environ['DISCORD_TOKEN']}).get('username')}"


def anthropic_key():
    d = call("https://api.anthropic.com/v1/models", {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    return f"{len(d.get('data', []))} models visible"


def guild():
    gid = os.environ["GUILD_ID"]
    d = call(f"https://discord.com/api/v10/guilds/{gid}", {"Authorization": "Bot " + os.environ.get("DISCORD_TOKEN", "")})
    return f"server = {d.get('name')}"


def run_all() -> bool:
    return all([check("DISCORD_TOKEN", discord_token), check("ANTHROPIC_API_KEY", anthropic_key), check("GUILD_ID", guild)])


if __name__ == "__main__":
    print("\nAll good. Start Gloop with start.bat." if run_all() else "\nFix the FAIL/MISSING lines (run setup_keys.py), then run this again.")
