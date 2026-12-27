import json, subprocess, time
import updater as U


def test_busy_reads_fresh_status(tmp_path, monkeypatch):
    f = tmp_path / "status.json"
    monkeypatch.setattr(U, "STATUS", f)
    assert U.busy() is False  # no file = listener not running
    f.write_text(json.dumps({"busy": True, "ts": time.time()}))
    assert U.busy() is True
    f.write_text(json.dumps({"busy": True, "ts": time.time() - 600}))
    assert U.busy() is False  # stale = listener dead, safe to update
    f.write_text(json.dumps({"busy": False, "ts": time.time()}))
    assert U.busy() is False


def test_update_detection_and_pull(tmp_path, monkeypatch):
    run = lambda *a, cwd: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    origin, local = tmp_path / "origin", tmp_path / "local"
    origin.mkdir()
    run("init", "-q", "-b", "main", cwd=origin)
    run("config", "user.email", "t@t", cwd=origin); run("config", "user.name", "t", cwd=origin)
    (origin / "a.txt").write_text("1"); run("add", ".", cwd=origin); run("commit", "-qm", "1", cwd=origin)
    run("clone", "-q", str(origin), str(local), cwd=tmp_path)
    monkeypatch.setattr(U, "HERE", local)
    assert U.is_repo() and U.update_waiting() is False
    (origin / "a.txt").write_text("2"); run("commit", "-qam", "2", cwd=origin)
    assert U.update_waiting() is True
    assert U.apply_update() is True
    assert (local / "a.txt").read_text() == "2" and U.update_waiting() is False
    run("config", "user.email", "t@t", cwd=local); run("config", "user.name", "t", cwd=local)
    (local / "b.txt").write_text("local"); run("add", ".", cwd=local); run("commit", "-qm", "local only", cwd=local)
    assert U.update_waiting() is False      # ahead of GitHub (not pushed yet): no update loop


def test_change_outside_the_bot_folder_does_not_restart(tmp_path, monkeypatch):
    run = lambda *a, cwd: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    origin, local = tmp_path / "origin", tmp_path / "local"
    (origin / "listener").mkdir(parents=True)
    run("init", "-q", "-b", "main", cwd=origin)
    run("config", "user.email", "t@t", cwd=origin); run("config", "user.name", "t", cwd=origin)
    (origin / "listener" / "bot.py").write_text("1"); (origin / "src.js").write_text("1")
    run("add", ".", cwd=origin); run("commit", "-qm", "1", cwd=origin)
    run("clone", "-q", str(origin), str(local), cwd=tmp_path)
    monkeypatch.setattr(U, "HERE", local / "listener")
    (origin / "src.js").write_text("2"); run("commit", "-qam", "worker", cwd=origin)
    assert U.update_waiting() and not U.listener_changed()
    (origin / "listener" / "bot.py").write_text("2"); run("commit", "-qam", "listener", cwd=origin)
    assert U.update_waiting() and U.listener_changed()


def test_autostart_writes_startup_entry_once(tmp_path, monkeypatch):
    startup = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    monkeypatch.setattr(U.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    U.ensure_autostart()
    cmd = (startup / "Gloop.cmd").read_text()
    assert "start.bat" in cmd and str(U.HERE) in cmd
    (startup / "Gloop.cmd").write_text("custom")
    U.ensure_autostart()
    assert (startup / "Gloop.cmd").read_text() == "custom"       # never overwritten
