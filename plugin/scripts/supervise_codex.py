"""Stream one Codex CLI and record its terminal state, even if the launcher disappears."""
import json
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    import runpy
    runpy.run_path(str(Path(__file__).resolve().parents[1] / "monitor_source.py"))["use_source"]()
from monitor_language import localize
import dispatch_log as ledger
from executables import codex_command
from windows_job import protect_windows_children


def interrupt_flag():
    event = threading.Event()
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: event.set())
    return event


def process_group():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def relay(args):
    # Only the original launcher holds the write end. Even SIGKILL closes it.
    stop = interrupt_flag()
    prompt = sys.stdin.buffer.read()
    with subprocess.Popen([sys.executable, __file__, "--supervise", *args], stdin=subprocess.PIPE, **process_group()) as monitor:
        monitor.stdin.write(str(len(prompt)).encode("ascii") + b"\n" + prompt)
        monitor.stdin.flush()
        parents = [int(os.environ[k]) for k in ("AGCM_PS_PARENT", "AGCM_WORKER_PID") if os.environ.get(k)]
        if parents:
            import routing
        while monitor.poll() is None:
            if stop.is_set() or any(not routing.worker_alive(pid) for pid in parents):
                monitor.stdin.close()
                break
            time.sleep(.1)
        return monitor.wait()


def stop_child(child):
    if child.poll() is not None:
        return
    if os.name == "nt":
        # This PID comes directly from the live Popen handle, never from the panel.
        import dsh_control
        dsh_control.kill_windows_tree(child)
    else:
        try:
            os.killpg(child.pid, signal.SIGTERM)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                child.poll()
                os.killpg(child.pid, 0)
                time.sleep(.05)
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            # Darwin can report EPERM while the last process in a group is exiting.
            # Verify the owned child actually ended before accepting that result.
            if sys.platform != "darwin":
                raise
            try:
                child.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                raise exc from None
    child.wait()


def configure_exec_resume(cli_command, entry):
    sid = entry["session_id"]
    if not sid:
        return
    try:
        uuid.UUID(sid)
    except ValueError:
        return  # The standalone launcher also accepts names resolved only by codex exec.
    import asyncio
    from model_catalog import TIMEOUT, native_requests, project_tier
    cwd = Path(entry["target_root"])

    async def apply():
        async with native_requests(cli_command, cwd) as request:
            speed = entry["codex_speed"]
            tier = await project_tier(request, cwd) if speed == "inherit" else {"fast": "fast", "standard": "default"}[speed]
            # A CLI -c override alone does not replace the tier stored in an existing thread.
            result = await request(3, "thread/resume", {"threadId": sid, "serviceTier": tier})
            if result.get("thread", {}).get("id") != sid:
                raise ValueError(localize("Codex 返回的会话与续跑请求不符"))

    try:
        asyncio.run(asyncio.wait_for(apply(), TIMEOUT))
    except asyncio.TimeoutError as exc:
        raise ValueError(localize("读取 Codex 续跑速度配置超时，请重试")) from exc


def launch_spec(args, prompt):
    env = os.environ
    peer = []
    if env.get("AGCM_PEER_PORT") and env.get("AGCM_PEER_TOKEN") and env.get("AGCM_ATTEMPT_ID"):
        from dispatch_notices import codex_config
        peer = codex_config(env["AGCM_PEER_PORT"])
    if args == ["--powershell"]:
        spec = json.loads(env["AGCM_PS_SPEC"])
        if peer:
            spec["argv"][1:1] = peer
            env["AGCM_PS_SPEC"] = json.dumps(spec)
        cli_command = codex_command(spec["cli"], allow_custom=True)
        if cli_command != [spec["cli"]]:
            spec["cli"] = cli_command[0]
            spec["argv"] = [*cli_command[1:], *spec["argv"]]
            env["AGCM_PS_SPEC"] = json.dumps(spec)
        # Use the same PowerShell argument binding for native programs and npm shims.
        command = [spec["shell"], "-NoProfile", "-NonInteractive", "-Command",
                   "$OutputEncoding=[Console]::InputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
                   "$spec=ConvertFrom-Json $env:AGCM_PS_SPEC;$params=@($spec.argv);"
                   "[Console]::In.ReadToEnd() | & $spec.cli @params 2>&1 | ForEach-Object {[Console]::Out.WriteLine($_.ToString())};"
                   "exit $LASTEXITCODE"]
        prompt = prompt[:-2] if prompt.endswith(b"\r\n") else prompt.removesuffix(b"\n")
        entry, cli_args = spec["entry"], spec["argv"]
    else:
        if peer:
            args[3:3] = peer
        shell, cli, *cli_args = args
        entry = {k: env["AGCM_" + k.upper()] for k in (
            "dispatch_id", "session_id", "target_root", "mode", "sandbox", "model", "effort", "codex_speed")}
        cli_command = codex_command(cli, allow_custom=True)
        command = [shell, "-c", 'exec "$@"', "codex-monitor", cli, *cli_args]
    if entry["mode"] == "write" and "--skip-git-repo-check" in cli_args:
        from dispatch_workspace import require_plain_workspace, workspace_path
        require_plain_workspace(workspace_path(entry["target_root"]).resolve())
    return entry, command, prompt, cli_command


def stream_child(child, stop, cancel, entry, path):
    lines = queue.Queue(maxsize=128)
    def consume():
        try:
            for line in child.stdout:
                lines.put(line)
        finally:
            lines.put(None)
    threading.Thread(target=consume, daemon=True).start()
    eof = False
    while True:
        if stop.is_set() or cancel.exists():
            stop.set()
            stop_child(child)
            return 130
        if eof:
            try:
                return child.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                continue
        try:
            line = lines.get(timeout=.15)
        except queue.Empty:
            if child.poll() is not None:
                return child.returncode
            continue
        if line is None:
            eof = True
            continue
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
        if b"thread.started" in line:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("type") == "thread.started" and rec.get("thread_id"):
                entry["session_id"] = rec["thread_id"]
                ledger.publish(path, entry)


def supervise(args):
    stop = interrupt_flag()
    if os.name == "nt":
        try:
            protect_windows_children()
        except OSError:
            pass  # The dispatch supervisor also has an explicit tree termination fallback.
    length = int(sys.stdin.buffer.readline())
    prompt = sys.stdin.buffer.read(length)
    if len(prompt) != length:
        return 130
    def watch_launcher():
        os.read(0, 1)
        stop.set()
    threading.Thread(target=watch_launcher, daemon=True).start()
    entry, command, prompt, cli_command = launch_spec(args, prompt)
    attempt = os.environ.pop("AGCM_ATTEMPT_ID", "")
    entry.update(direction="ag_to_codex", status="running", prompt_preview=prompt.decode("utf-8", "replace")[:4000],
                 started_at=ledger.stamp(), run_token=uuid.uuid4().hex, run_host=socket.gethostname(),
                 launcher_pid=os.getpid())
    entry["attempt_id"] = attempt or entry["run_token"]
    path = ledger.log_path()
    lease = ledger.lease_path(path, entry)
    lease.parent.mkdir(parents=True, exist_ok=True)
    cancel = lease.with_suffix(".cancel")
    def summary(code=None):
        print(f"DISPATCH_ID: {entry['dispatch_id']}\nSESSION_ID: {entry['session_id']}\nWORKDIR: {entry['target_root']}", flush=True)
        if code is not None:
            print(f"EXIT_CODE: {code}", flush=True)
        print(f"MODEL: {entry['model'] or 'config default'}\nEFFORT: {entry['effort']}", flush=True)
    try:
        with ledger.locked(lease) as guard, tempfile.TemporaryFile() as task, tempfile.TemporaryDirectory() as private:
            child_env = dict(os.environ)
            if os.name == "nt" and args != ["--powershell"]:
                arguments = Path(private) / "argv"
                arguments.write_bytes(b"".join(value.encode("utf-8") + bytes(1) for value in args[1:]))
                child_env["AGCM_ARGV_FILE"] = arguments.as_posix()
                command = [args[0], Path(__file__).with_name("run-codex.sh").as_posix(), "--run-prepared"]
            ledger.publish(path, entry, first=True)
            child = None
            code = 1
            try:
                summary()
                task.write(prompt)
                task.seek(0)
                options = process_group()
                if os.name != "nt":
                    options["pass_fds"] = (guard.fileno(),)
                # A stop may have been committed while the shell prepared this launcher.
                if attempt:
                    import routing
                    if routing.attempt_cancelled(entry["dispatch_id"], attempt):
                        stop.set()
                if not stop.is_set() and not cancel.exists():
                    configure_exec_resume(cli_command, entry)
                if not stop.is_set() and not cancel.exists():
                    child = subprocess.Popen(command, stdin=task, stdout=subprocess.PIPE, env=child_env, **options)
                    if attempt and entry["session_id"]:
                        print("MONITOR_CLI_STARTED: " + attempt, flush=True)
                    entry["cli_pid"] = child.pid
                    ledger.publish(path, entry)
                    code = stream_child(child, stop, cancel, entry, path)
                else:
                    code = 130
            finally:
                if child is not None and child.poll() is None:
                    stop.set()
                    stop_child(child)
                aborted = stop.is_set() or code in (130, 137, 143, -1073741510, 3221225786) or code < 0
                code = 130 if stop.is_set() else 128 - code if code < 0 else code
                entry.update(status="aborted" if aborted else "failed" if code else "completed",
                             exit_code=code, ended_at=ledger.stamp())
                ledger.publish(path, entry)
            summary(code)
    finally:
        ledger.cleanup_marker(cancel)
        ledger.cleanup_marker(lease)
    return code


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        result = supervise(sys.argv[2:]) if sys.argv[1:2] == ["--supervise"] else relay(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        result = 1
    sys.exit(result)
