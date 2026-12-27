"""Runs Gloop and keeps it up to date.

- Starts `python bot.py` and restarts it if it crashes.
- Every 5 minutes: git fetch. If main has new commits, waits until Gloop is idle
  (no call recording, no notes being written, no reply in progress), then pulls,
  installs new requirements if they changed, and restarts Gloop.
- Never touches .env or local data. Pull is fast-forward only; local edits block the update and get logged.
"""
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATUS = HERE / "status.json"
CHECK_EVERY = 300        # seconds between update checks
STATUS_FRESH = 60        # status older than this means Gloop isn't running
ALREADY_RUNNING = 3      # bot.py exit code when another Gloop is up

logging.basicConfig(level=logging.INFO, format="%(asctime)s UPDATER %(message)s")
log = logging.getLogger("updater")


def git(*args: str) -> tuple[int, str]:
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def is_repo() -> bool:
    return git("rev-parse", "--is-inside-work-tree")[0] == 0


def update_waiting() -> bool:
    code, out = git("fetch", "--quiet", "origin")
    if code:
        log.warning("git fetch failed: %s", out[:200])
        return False
    _, local = git("rev-parse", "HEAD")
    code, remote = git("rev-parse", "@{u}")
    # Only when GitHub is ahead (a local commit not pushed yet must not trigger endless "updates").
    return code == 0 and local != remote and git("merge-base", "--is-ancestor", "HEAD", "@{u}")[0] == 0


def listener_changed() -> bool:
    """True if the incoming commits touch this folder. Docs-only changes still restart; it is cheap."""
    return git("diff", "--quiet", "HEAD", "@{u}", "--", ".")[0] != 0


def busy() -> bool:
    try:
        st = json.loads(STATUS.read_text())
    except Exception:
        return False
    return bool(st.get("busy")) and time.time() - float(st.get("ts", 0)) < STATUS_FRESH


def start() -> subprocess.Popen:
    log.info("starting Gloop")
    return subprocess.Popen([sys.executable, "bot.py"], cwd=HERE)


def stop(p: subprocess.Popen):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()


def apply_update() -> bool:
    _, before = git("rev-parse", "HEAD")
    code, out = git("pull", "--ff-only", "--quiet")
    if code:
        log.warning("update skipped, git pull failed (local edits?): %s", out[:300])
        return False
    _, after = git("rev-parse", "HEAD")
    _, changed = git("diff", "--name-only", before, after)
    log.info("updated %s -> %s", before[:7], after[:7])
    if "requirements.txt" in changed.split():
        log.info("requirements changed, installing")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"], cwd=HERE)
    return True


def ensure_autostart():
    """Windows: put Gloop in the Startup folder once, so it starts with the PC (replaces running autostart.bat)."""
    if sys.platform != "win32":
        return
    import os
    startup = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    if not startup.is_dir() or (startup / "Gloop.lnk").exists() or (startup / "Gloop.cmd").exists():
        return
    try:
        (startup / "Gloop.cmd").write_text(f'@echo off\r\ncd /d "{HERE}"\r\nstart "Gloop" /min "{HERE / "start.bat"}"\r\n')
        log.info("added Gloop to Windows startup")
    except OSError as e:
        log.warning("could not add Gloop to startup: %s", e)


def main():
    ensure_autostart()
    repo = is_repo()
    if not repo:
        log.warning("not a git repo: auto-update off, just keeping Gloop running")
    proc = start()
    next_check = time.time() + 30
    pending = False
    while True:
        time.sleep(5)
        code = proc.poll()
        if code is not None:
            if code == ALREADY_RUNNING:
                log.info("another Gloop is already running, exiting")
                sys.exit(ALREADY_RUNNING)
            log.warning("Gloop exited (%s), restarting in 10s", code)
            time.sleep(10)
            proc = start()
            continue
        if repo and time.time() >= next_check:
            next_check = time.time() + CHECK_EVERY
            if update_waiting():
                if listener_changed():
                    pending = True
                    log.info("update available")
                elif not pending:
                    apply_update()  # only Worker/docs changed: sync files, no restart
        if pending and not busy():
            log.info("idle, updating")
            stop(proc)
            apply_update()
            pending = False
            proc = start()


if __name__ == "__main__":
    main()
