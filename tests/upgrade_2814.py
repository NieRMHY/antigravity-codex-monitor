"""Exercise the packaged 2.8.14 installer and the actual 2.8.13 runtime in temporary homes."""
from contextlib import closing
import json
import os
from pathlib import Path
import site
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

REPO = Path(__file__).resolve().parents[1]
BASE = "74306095a016231afc9f843202bf8e82a6ef2aa1"
NAME = "antigravity-codex-monitor"
PERSONAL = "\ufeff---\r\ntrigger: always_on\r\n---\r\n仅按点名派单。\r\n".encode()

# Run these probes from the installed copy. A local file or import from the
# checkout must not hide a missing module in the ZIP or an incomplete rollback.
COMMON = """
from pathlib import Path
import hashlib, json, os
import dsh_automation as automation
import event_followup
import routing

home = Path.home().resolve()
assert home == Path(os.environ["HOME"]).resolve()
assert Path(routing.__file__).resolve().parent == Path.cwd()
assert routing.database() == home / "codex/antigravity-monitor.sqlite"
assert automation.root() == home / "dsh/antigravity-monitor"
token = json.dumps(["old-attempt", "failed", {}])
key = hashlib.sha256(json.dumps(["owner", "legacy", token]).encode()).hexdigest()
prompt = f"Monitor event {key}. Dispatch legacy is failed. Read legacy.json in this conversation's artifacts."
"""

SEED = """
routing.save_global_defaults(default_executor="dsh", workspace_mode="auto", dispatch_policy="on-demand")
routing.save_workspace_mode("owner", "in-place")
with routing.connection(True) as db:
    event_followup.install_schema(db)
    for did, status in (("legacy", "failed"), ("sender", "completed"), ("recipient", "completed")):
        trace = json.dumps(dict(session_id="session-"+did, workdir=str(home), final_message="saved result"))
        db.execute('''INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,created,
            started,updated,ended_ms,trace,attempt_id)
            VALUES(?,'owner','previous prompt',?,'read-only','high','','dsh',?,1,2,3,4,?,'old-attempt')''',
            (did, str(home), status, trace))
    db.execute("INSERT INTO event_watches VALUES('legacy','owner',0,?)", (token,))
    db.execute("INSERT INTO event_outbox VALUES(?,'legacy',?,0)", (key, prompt))
    db.execute("INSERT INTO event_watches VALUES('recipient','owner',0,'')")
    db.execute("INSERT INTO event_outbox VALUES('claimed','recipient','pending verification',12345)")
    db.execute("INSERT INTO event_confirmations VALUES('confirmed','sender')")
with automation.ledger(True) as db:
    db.execute("INSERT INTO sessions(sid,owner,host,profile) VALUES('session-sender','owner','sdk',?)",
               (automation.profile(),))
    db.execute("INSERT INTO plans(id,sid,host,status) VALUES('paused','session-sender','sdk','paused')")
    stamp = automation.policy(db,"owner","session-sender")["stamp"]
    db.execute('''INSERT INTO notices(id,sid,owner,stamp,source,body,state,created,delivery)
        VALUES(?,'session-sender','owner',?,'original-call','retained reminder','queued',?,'wake')''',
        ("7"*32,stamp,routing.now_ms()))
"""

PROBE = """
assert routing.dispatch_policy() == "on-demand"
with routing.connection(True) as db:
    event_followup.install_schema(db)
    assert routing.global_defaults(db) == ("dsh","auto")
    assert routing.conversation_workspace_mode(db,"owner") == "in-place"
    assert tuple(db.execute("SELECT id,dispatch,prompt,attempted_ms FROM event_outbox WHERE id=?" ,(key,)).fetchone()) == (
        key, "legacy", prompt, 0)
    assert db.execute("SELECT attempted_ms FROM event_outbox WHERE id='claimed'").fetchone()[0]==12345
    assert db.execute("SELECT dispatch FROM event_confirmations WHERE id='confirmed'").fetchone()[0]=="sender"
    assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 3
    assert db.execute("SELECT json_extract(trace,'$.final_message') FROM jobs WHERE id='sender'").fetchone()[0] == "saved result"
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
with automation.ledger(True) as db:
    assert db.execute("SELECT status FROM plans WHERE id='paused'").fetchone()[0]=="paused"
    assert tuple(db.execute("SELECT owner,state,body FROM notices WHERE id=?", ("7"*32,)).fetchone()) == (
        "owner","queued","retained reminder")
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
"""

ADOPT = """
import terminal_events, dispatch_notices, dsh_control
with automation.ledger(True) as db:
    db.execute("INSERT INTO metadata VALUES ('stop-op/fixture',?)",
               (json.dumps(dict(sid="session-sender",result=dict(state="pending"))),))
try:
    automation.prepare_rollback()
except ValueError as exc:
    assert "pending schedule controls" in str(exc), exc
else:
    raise AssertionError("Rollback permitted a pending schedule operation")
with automation.ledger(True) as db:
    db.execute("DELETE FROM metadata WHERE key='stop-op/fixture'")
with routing.connection(True) as db:
    terminal_events.recover(db,"owner")
    terminal_events.recover(db,"owner")
    assert [tuple(x) for x in db.execute("SELECT id,attempt,status FROM event_terminals")] == [
        (key, "old-attempt", "failed")]
    assert db.execute("SELECT count(*) FROM event_archives").fetchone()[0] == 1
    # A synthetic sender is active only within this transaction. No worker
    # or sidecar is started. The queued item must survive a downgrade untouched.
    db.execute("UPDATE jobs SET status='running' WHERE id='sender'")
    result = dispatch_notices._enqueue(db,"sender","old-attempt","stable-call",
        dict(target_dispatch_id="recipient",message="new reminder",dedupe_key="review"))
    db.execute("UPDATE jobs SET status='completed' WHERE id='sender'")
    assert result["state"] == "queued"
    assert len(dispatch_notices.recent(db,"recipient")) == 1
    assert not db.execute("SELECT 1 FROM dispatch_steers").fetchone()
"""

ROLLBACK = """
# Use the previous release's write APIs as well as its readers.
routing.save_workspace_mode("old-runtime", "worktree")
with routing.connection(True) as db:
    assert routing.conversation_workspace_mode(db, "old-runtime") == "worktree"
    assert db.execute("SELECT count(*) FROM event_outbox").fetchone()[0] == 2
    assert tuple(db.execute("SELECT state,body FROM dispatch_notices").fetchone()) == ("queued","new reminder")
    db.execute("INSERT INTO event_outbox VALUES('rollback-call','recipient','legacy queue still writable',0)")
    db.execute("DELETE FROM event_outbox WHERE id='rollback-call'")
"""


class Profile:
    def __init__(self, home):
        self.home = home
        home.mkdir()
        self.target = home / ".gemini/config/plugins" / NAME
        self.env = {key: value for key, value in os.environ.items()
                    if not key.upper().startswith(("CODEX_", "DSH_", "ANTIGRAVITY_", "AGCM_", "GEMINI_", "XDG_"))}
        self.env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home/"codex"),
                        DSH_HOME=str(home/"dsh"), APPDATA=str(home/"AppData/Roaming"),
                        LOCALAPPDATA=str(home/"AppData/Local"), ANTIGRAVITY_EXECUTABLE_DATA_DIR=str(home/"app"),
                        PYTHONUSERBASE=str(home/"python"), PYTHONDONTWRITEBYTECODE="1",
                        PYTHONPATH=site.getusersitepackages() if site.ENABLE_USER_SITE else "",
                        PYTHONUTF8="1", GIT_CONFIG_COUNT="0")
        for key in ("CODEX_HOME", "DSH_HOME", "APPDATA", "LOCALAPPDATA", "ANTIGRAVITY_EXECUTABLE_DATA_DIR"):
            Path(self.env[key]).mkdir(parents=True)
        self.personal = self.target / "rules/AGENTS.local.md"

    def run(self, cwd, *args):
        result = subprocess.run([sys.executable, "-B", *args], env=self.env, cwd=cwd, capture_output=True,
                                encoding="utf8", errors="replace", timeout=120)
        if result.returncode:
            raise RuntimeError(f"{cwd.name} {args[0]} failed\n{result.stdout[-1200:]}\n{result.stderr[-1800:]}")
        return result.stdout

    def probe(self, code):
        self.run(self.target, "-c", COMMON + code)

    def install(self, source, version, *args):
        target = ["--target-dir", str(self.target), "--json", "--panel-only"]
        self.run(source, "install.py", "install", "--python", sys.executable, *target, *args)
        report = json.loads(self.run(source, "install.py", "verify", *target))
        assert report["panel_verified"] and report["state_verified"] and report["verified"]
        assert json.loads((self.target/"plugin.json").read_bytes())["version"] == version
        if version == "2.8.14":
            entry = json.loads((self.target/"mcp_config.json").read_bytes())["mcpServers"]["monitor"]
            for name in ("open_codex_monitor", "continue_monitor_dispatch", "get_dispatch_status", "notify_conversation",
                         "list_codex_models", "list_dsh_models", "list_dsh_sessions", "manage_dsh_workspace"):
                assert entry["tools"][name]["eager"] is True, name
        for path in ("scripts/dsh-stop.mjs", "scripts/dsh-schedule-control.mjs"):
            assert (self.target / path).is_file() == (version == "2.8.14"), path
        if args:
            assert self.personal.read_bytes() == PERSONAL
            managed = json.loads((self.target/".monitor-package-files.json").read_bytes())
            assert "rules/AGENTS.local.md" not in managed and "rules/monitor-on-demand.md" not in managed
        print("PASS install, MCP panel and state", version, *args, flush=True)

    def uninstall(self, source):
        self.run(source, "install.py", "uninstall", "--target-dir", str(self.target), "--json")
        assert not (self.target/"plugin.json").exists()
        print("PASS uninstall", self.home.name, flush=True)


def exercise(archive):
    assert archive.name == NAME+"-v2.8.14.zip"
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        with zipfile.ZipFile(archive) as package:
            assert not package.testzip()
            package.extractall(root)
        candidate = root / archive.stem
        assert not (candidate/"plugin/rules/AGENTS.local.md").exists()
        old = root / "stable"
        subprocess.run(["git", "archive", "--format=zip", "--prefix=stable/", "-o", str(root/"stable.zip"),
                        BASE, "--", "install.py", "plugin", "requirements.txt"], cwd=REPO, check=True)
        with zipfile.ZipFile(root/"stable.zip") as package:
            package.extractall(root)

        fresh = Profile(root/"fresh")
        fresh.install(candidate, "2.8.14")
        fresh.probe("import dispatch_notices, terminal_events\nassert routing.dispatch_policy()=='proactive'\n")
        fresh.uninstall(candidate)

        profile = Profile(root/"upgrade")
        profile.install(old, "2.8.13")
        profile.personal.write_bytes(PERSONAL)
        profile.probe(SEED + PROBE)
        profile.install(candidate, "2.8.14", "--force", "--update-from", "2.8.13")
        backups = list((profile.home/"codex/antigravity-monitor-backups").glob("before-2.8.14-*.sqlite"))
        assert len(backups) == 1
        with closing(sqlite3.connect(backups[0])) as db:
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 3
        profile.probe(PROBE + ADOPT)
        print("PASS backup, preferences, personal rules and v2.8.13 queue adoption", flush=True)
        profile.install(old, "2.8.13", "--force")
        profile.probe(PROBE + ROLLBACK)
        print("PASS previous runtime reads and writes without consuming new reminders", flush=True)
        profile.install(candidate, "2.8.14", "--force", "--update-from", "2.8.13")
        profile.probe(PROBE + ADOPT + """
assert result.get("replayed") is True
with routing.connection() as db:
    assert routing.conversation_workspace_mode(db,"old-runtime") == "worktree"
""")
        profile.install(candidate, "2.8.14", "--force")
        profile.probe(PROBE + ADOPT + "assert result.get('replayed') is True\n")
        print("PASS re-upgrade and same-version reinstall preserve both queues without duplicates", flush=True)
        profile.uninstall(candidate)
        for path, table in (("codex/antigravity-monitor.sqlite","dispatch_notices"),
                            ("dsh/antigravity-monitor/automation.sqlite","notices")):
            ledger = profile.home / path
            assert ledger.is_file()
            with closing(sqlite3.connect(ledger)) as db:
                assert db.execute(f"SELECT count(*) FROM {table} WHERE state='queued'").fetchone()[0] == 1
        print("PASS uninstall retains separate dispatch and DSH ledgers", flush=True)


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
