"""Route one DSH request. Once sent, never replay on a different transport."""

from functools import lru_cache
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

if __name__ == "__main__":
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()

ROOT = Path(__file__).resolve().parent
PROJECT_PROTOCOL = 7
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def connect(descriptor, *, timeout=3):
    sock = socket.create_connection(("127.0.0.1", descriptor["port"]), timeout=timeout)
    try:
        nonce = uuid.uuid4().hex
        sock.sendall((nonce + "\n").encode())
        response = sock.makefile("rb").readline(200).strip().decode()
        key = bytes.fromhex(descriptor["key"])
        proof = hmac.digest(key, ("host:" + nonce).encode(), "sha256").hex()
        if not hmac.compare_digest(proof, response):
            raise ValueError("DSH host identity changed")
        return sock, key, nonce
    except BaseException:
        sock.close()
        raise


def descriptor():
    import dsh_groups

    return dsh_groups.bridge_descriptor(dsh_groups.home())


def needs_restart(host):
    import dsh_groups

    revision = dsh_groups.installed_revision(ROOT)
    return host.get("projectProtocol") != PROJECT_PROTOCOL or bool(
        revision and host.get("bridgeRevision") != revision)


def models():
    host = descriptor()
    if not host:
        return None
    try:
        for row in desktop_rows(dict(action="models", host=host), timeout=12):
            if row.get("type") == "models" and isinstance(row.get("rows"), list):
                return row["rows"]
    except (ValueError, KeyError, OSError):
        pass
    return None


def desktop_rows(body, timeout=None, *, connected=None):
    sock, key, nonce = connect(body.pop("host"))
    with sock:
        if connected is not None:
            connected(sock)
        raw = json.dumps(body, ensure_ascii=False).encode()
        sig = hmac.digest(key, nonce.encode() + raw, "sha256").hex()
        sock.sendall(sig.encode() + raw + b"\n")
        sock.settimeout(timeout)
        for line in sock.makefile("rb"):
            row = json.loads(line)
            yield row
            if row.get("type") == "closed":
                return
        raise ValueError("Desktop disconnected. Check the session before retrying.")


class HostStream:
    """One authenticated socket owned by a single dispatch worker, with no CLI child.

    The resident host owns execution. Closing this socket only releases the client.
    The dispatch worker still requests and verifies native cancellation by attempt.
    """
    def __init__(self, body, withdrawn):
        self.body = body
        self.withdrawn = withdrawn
        self.lines = queue.Queue()
        self.lock = threading.Lock()
        self.sock = None
        self.stopped = False
        self.code = 1
        self.reader = threading.Thread(target=self._read, name="monitor-dsh-stream", daemon=True)

    def _connected(self, sock):
        with self.lock:
            if self.stopped or self.withdrawn():
                raise OSError("Stopped before native submission.")
            self.sock = sock

    def _read(self):
        try:
            for row in desktop_rows(json.loads(self.body), connected=self._connected):
                if row.get("type") == "closed":
                    self.code = 0 if row.get("ok") else 1
                    break
                self.lines.put(json.dumps(row))
        except (OSError, ValueError, KeyError, RuntimeError, TypeError, AttributeError, sqlite3.Error) as exc:
            self.lines.put(json.dumps(dict(type="error",message=str(exc))))
        finally:
            self.lines.put(None)

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.sock:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # Already closed by the native endpoint.

    def wait(self):
        self.reader.join()
        return self.code

    def __enter__(self):
        self.reader.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        self.reader.join(timeout=4)


@lru_cache(maxsize=16)
def supports_sdk(command, home, stamp):
    """Share a successful capability check across the workers in a cold burst."""
    import dispatch_log
    import dsh_groups
    import routing
    from dispatch_worker import dsh_command

    env = routing.codex_environment()
    args = dsh_command(ROOT, env)
    folder = routing.database().parent
    if not folder.is_dir():
        return _check_sdk(args, env)
    # A Windows npm shim can stay unchanged when Node or the JS entry changes.
    files = []
    for arg in [command, *args]:
        path = Path(arg)
        if path.is_absolute() and path.is_file():
            stat = path.stat()
            files.append((str(path.resolve()), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
    key = hashlib.sha256(json.dumps([home, stamp, files, [str(a) for a in args]]).encode()).hexdigest()
    marker = folder / ".monitor-dsh-sdk-check"
    lock = marker.with_suffix(".lock")
    if lock.is_symlink() or lock.resolve() != lock or marker.is_symlink() or marker.resolve() != marker:
        return _check_sdk(args, env)
    with dispatch_log.locked(lock, timeout=40):
        try:
            info = marker.stat()
            if (info.st_size == 64 and 0 <= time.time()-info.st_mtime < 60
                    and (os.name == "nt" or not info.st_mode & 0o077)
                    and marker.read_bytes() == key.encode()):
                return True
        except OSError:
            pass
        supported = _check_sdk(args, env)
        if supported:
            try:
                dsh_groups.atomic_write(marker, key.encode())
            except OSError:
                pass  # A cache write cannot invalidate the launcher's own response.
        return supported


def _check_sdk(args, env):
    try:
        # Custom wrappers may treat all arguments other than --version as prompts.
        # Probe profiles only on native DSH launchers with a recognized version.
        info = subprocess.run(
            [*args, "--version"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            creationflags=FLAGS,
        )
        if info.returncode or not re.fullmatch(rb"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", info.stdout.strip()):
            return False
        p = subprocess.run(
            [*args, "sdk-preset", "--dump-default-config"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            creationflags=FLAGS,
        )
        return (
            p.returncode == 0 and b"agent-preset-registry" in p.stdout and b"sdk-jsonrpc-server" in p.stdout
        )
    except ValueError:
        return False


def available():
    import routing
    import dsh_groups

    path = routing.executable("dsh")
    if not path:
        return False
    try:
        return supports_sdk(path, str(dsh_groups.home()), Path(path).stat().st_mtime_ns)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def sdk_args(env, cwd):
    from dispatch_worker import dsh_command

    args = [*dsh_command(cwd, env), "sdk-preset", "--patch", str(ROOT / "dsh-native.yml")]
    if env.get("ANTIGRAVITY_MONITOR_DSH_STORED_AUTH") == "1":
        args += ["--patch", str(ROOT / "dsh-stored-auth.yml")]
    return args


def _checkout_switch(job, trace, cwd, saved):
    """Authorize only the worker's planned first write into its linked checkout."""
    import dispatch_workspace as ws
    import routing

    if (job.get("mode") != "write" or not job.get("resume") or
            trace.get("workspace_kind") != "worktree" or not job.get("workspace_checkout")):
        return None
    old = trace.get("source_workdir")
    if not old and saved.get("dir") and Path(saved["dir"]) != cwd:
        # An older bridge could reject the switch before opening the session.
        # Its failed turn already names the new checkout as its working directory.
        with routing.connection() as db:
            previous = db.execute("""SELECT json_extract(trace,'$.source_workdir') FROM jobs
                WHERE conversation=? AND executor='dsh' AND resume=? AND id<>?
                AND workspace_checkout=? AND status='failed' AND mode='write'
                AND json_extract(trace,'$.dsh_delivery')='prepared'
                AND json_extract(trace,'$.workdir')=?
                ORDER BY started DESC,rowid DESC LIMIT 1""",
                (job["conversation"], job["resume"], job["id"], job["workspace_checkout"], str(cwd))
            ).fetchone() if db is not None else None
        if previous and previous[0] and Path(previous[0]) == Path(saved["dir"]):
            old = previous[0]
    if not old:
        return None
    source = Path(old)
    repo = Path(job.get("workspace_source") or "")
    target = Path(job["workspace_checkout"])
    with routing.connection() as db:
        external = ws.checkout_path(ws.external_root(), job["conversation"], repo, db=db)
        registered = bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_registry'").fetchone()
                          and ws._registered(db, target, job["conversation"], repo))
    if (not source.is_absolute() or not repo.is_absolute() or not target.is_absolute()
            or not source.is_relative_to(repo) or ws.checkout_parent(repo)
            or (target != ws.checkout_path(ws.scratch_root(), job["conversation"], repo)
                and not (registered and target == external))
            or cwd != target / source.relative_to(repo)
            or source.resolve(strict=True) != source or target.resolve(strict=True) != target
            or ws.git_root(source) != repo or ws.git_root(cwd) != target):
        raise ValueError("Cannot verify the original DSH directory and planned worktree.")

    def common(path):
        value = ws.git(path, "rev-parse", "--git-common-dir").stdout.rstrip(b"\r\n")
        return (path / os.fsdecode(value)).resolve(strict=True)

    gitfile = target / ".git"
    listing = ws.git(repo, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0")
    if (not gitfile.is_file() or gitfile.is_symlink() or common(repo) != common(target)
            or not any(ws.physical_path(os.fsdecode(line[9:])) == target
                       for line in listing if line.startswith(b"worktree "))):
        raise ValueError("DSH checkout does not belong to the original repository.")
    return dict(source=str(source), repo=str(repo), target=str(target),
                git=gitfile.read_text(encoding="utf-8").strip())


def prepare(job, trace, private, env, *, action="run"):
    import dsh_options
    import routing
    import dispatch_workspace as ws

    host = descriptor()
    opts = job.get("dsh_options") if job.get("dsh_options") is not None else {}
    cwd = Path(job["cwd"]).resolve(strict=True)
    source = job.get("workspace_source")
    projects = dsh_options.source_projects(job["conversation"], cwd, source)
    project = projects[0] if len(projects) == 1 else None
    if not job.get("resume"):
        with routing.connection() as db:
            if project:
                choice = dsh_options.project_choice(db, project)
                opts.update(choice)
                opts["project_bound"] = bool(choice)
            elif ws.scratch_session(cwd, ws.scratch_root()):
                # A multi-root chat may have opted all of its folders into
                # the same workspace. Never pick a repository arbitrarily.
                choices = [dsh_options.project_choice(db, p) for p in projects]
                destinations = {}
                if projects:
                    for workspace in dsh_options.groups():
                        directory = Path(workspace["path"]).resolve()
                        # A shared primary directory is ambiguous unless the
                        # project preference names an explicit workspace ID.
                        destinations[directory] = None if directory in destinations else workspace["id"]
                targets = {c.get("target") or (destinations.get(p) if c.get("group") == "project" else None)
                           for c, p in zip(choices, projects)}
                if len(targets) == 1 and None not in targets:
                    opts.update(group="existing", target=targets.pop(), name="", project_bound=True,
                                skip_local=any(c.get("skip_local") for c in choices))
                else:
                    opts.update(group="project", target="", name="", scratch=True)
        if opts.get("group") in ("original", "named"):
            opts.update(group="project", target="", name="")
    if host:
        try:
            probe, _, _ = connect(host)
            probe.close()
        except ConnectionRefusedError:
            # No request body was sent. A stale descriptor can survive a host crash.
            host = None
    saved = {}
    origin = opts.get("native_origin") if job.get("resume") else None
    if job.get("resume") and re.fullmatch(r"session-[a-zA-Z0-9_-]{1,128}", job["resume"]):
        # A completed move is authoritative even if the host disconnected
        # before the ledger could be refreshed, or this is a frozen retry.
        import dsh_groups
        root = dsh_groups.home() / "antigravity-monitor"
        name = job["resume"] + ".json"
        if (root / "moving" / name).exists():
            import dsh_project
            dsh_project.recover_pending(job["resume"])
            if (root / "moving" / name).exists():
                raise ValueError("DSH migration incomplete. Reopen DSH to recover before continuing.")
        try:
            saved = json.loads((root / "bindings" / name).read_bytes())
        except FileNotFoundError:
            saved = {}
        # Older in-place sessions may only have a queued desktop registration.
        for folder in ("bindings", "origins", "pending"):
            try:
                marker = saved if folder == "bindings" else json.loads((root / folder / name).read_bytes())
            except FileNotFoundError:
                continue
            if isinstance(marker.get("skipLocal"), bool):
                opts["skip_local"] = marker["skipLocal"]
                break
        else:
            with routing.connection() as db:
                choices = [dsh_options.project_choice(db, p) for p in projects]
            opts["skip_local"] = any(c.get("skip_local") for c in choices) or not any(choices)
        if saved.get("nativeOrigin"):
            origin = saved["nativeOrigin"]
            if saved.get("workspaceId"):
                opts.update(group="existing", target=saved["workspaceId"])
    if not host and not available():
        if (
            saved
            or opts.get("agent")
            # Headless already receives this exact sandbox via --permission-mode.
            or (opts.get("permission") and not (
                opts["permission"] in ("read-only", "workspace-write")
                and opts["permission"] == routing.dispatch_sandbox(job["mode"])))
            or opts.get("imported")
            or opts.get("group") == "existing"
            or action == "compact"
            or trace.get("source_workdir")
            and job.get("resume")
        ):
            raise ValueError("DSH SDK-Preset unavailable. Check the DSH path and version.")
        return None
    if not origin and not job.get("resume") and opts.get("group") == "existing":
        selected = next((item for item in dsh_options.groups() if item["id"] == opts.get("target")), None)
        if not selected or not Path(selected["path"]).is_absolute():
            raise ValueError("DSH workspace is no longer available")
        origin = selected["path"]
    if not origin and (opts.get("group") == "project" or trace.get("source_workdir")):
        origin = project
    if not origin and not project and not job.get("resume") and ws.scratch_session(cwd, ws.scratch_root()):
        origin = ws.scratch_root() / "Scratch"
        origin.mkdir(parents=True, exist_ok=True)
        opts.update(group="project", scratch=True)
    # On resume the DSH host reports the current header. A previous workspace
    # may have moved or disappeared, while the checkout still exists.
    if job.get("resume") and origin and not Path(origin).is_dir():
        origin = cwd
    origin = Path(origin or cwd).resolve(strict=True)
    if not origin.is_dir():
        raise ValueError("Missing DSH project directory")
    if origin != cwd and not (source or trace.get("source_workdir") or cwd.is_relative_to(origin)
            or opts.get("native_origin") or opts.get("group") in ("existing", "project")):
        raise ValueError("Cannot verify the DSH worktree source")
    request = trace.setdefault("dsh_request", "monitor-" + uuid.uuid4().hex)
    body = dict(
        action=action,
        request=request,
        session=job.get("resume") or "",
        cwd=str(cwd),
        origin=str(origin),
        worktree=origin != cwd,
        shared=origin != cwd and opts.get("group") in ("existing", "project") and not opts.get("scratch")
               and not opts.get("imported") and not opts.get("native_imported"),
        monitorResume=bool(job.get("resume") and not (opts.get("imported") or opts.get("native_imported"))),
        scratch=bool(opts.get("scratch") or origin == ws.scratch_root() / "Scratch"),
        localFiles=not opts.get("skip_local", False),
        agent=opts.get("agent", ""),
        permission=opts.get("permission", ""),
        sandbox=routing.dispatch_sandbox(job["mode"]).replace("full-access", "danger-full-access"),
        model=job.get("dsh_model"),
        effort=job["effort"],
        effortOverride=job.get("dsh_effort"),
        private=str(private),
        attempt=job.get("attempt_id"),
        prompt=job["prompt"],
        noSubagents=job.get("dsh_allow_subagents") == 0,
    )
    switch = _checkout_switch(job, trace, cwd, saved) if action == "run" else None
    if host and needs_restart(host):
        raise ValueError("Restart DSH to load the updated workspace bridge.")
    if switch:
        body["checkoutSwitch"] = switch
    if opts.get("mode") == "goal" and action == "run":
        body["goal"] = dict(rounds=opts["rounds"], dir=str(private), resume_goal=opts.get("resume_goal"), ownerTicket=opts.get("owner_ticket"))
        if host and (opts.get("owner_ticket") or {}).get("enabled") and host.get("goalReports")!=1:
            raise ValueError("Reload the Monitor desktop bridge before using Goal reports.")
        if host and opts.get("owner_ticket") and host.get("sessionOwnership")!=1:
            raise ValueError("Reload the Monitor desktop bridge before transferring the goal.")
    if action=="run" and not body.get("goal"):
        import dsh_automation
        host=dsh_automation.prepare(job,body,host)
    import dsh_subagent_models
    if host:
        if host.get("role") == "sdk" and action == "run" and not body["noSubagents"]:
            body["childModels"] = dsh_subagent_models.inherited("sdk-preset", env)
        if action == "run" and job.get("attempt_id") and job.get("conversation") and job.get("id"):
            if host.get("dispatchStop") != 1 or not host.get("instance"):
                raise ValueError("Reload the DSH bridge for verified cancellation. No prompt submitted.")
            body.update(owner=job["conversation"], dispatch=job["id"])
            trace["dsh_host"] = dict(role=host.get("role","desktop"), instance=host.get("instance"),
                                     stop=host.get("dispatchStop") == 1)
        body["host"] = host
        args = [sys._base_executable, "-I", __file__]
    else:
        args = sdk_args(env, cwd)
        if action == "run" and not body["noSubagents"]:
            dsh_subagent_models.apply(args, "sdk-preset", private, env)
    trace.update(transport_kind="dsh_desktop" if host and host.get('role')!='sdk' else "dsh_sdk_preset", dsh_delivery="prepared")
    return args, json.dumps(body, ensure_ascii=False).encode()


def project(trace, row, now):
    if row.get("sessionId") and row["sessionId"] != trace.get("session_id"):
        return False
    if row.get("type") == "checkout_unchanged":
        source = trace.get("source_workdir")
        if (not source or source != row.get("cwd") or trace.get("dsh_delivery") != "prepared"
                or not trace.get("dsh_request") or row.get("request") != trace["dsh_request"]):
            return False
        trace["workdir"] = trace.pop("source_workdir")
        trace["workspace_kind"] = "in-place"
        return True
    if row.get("type") == "accepted" and row.get("request") == trace.get("dsh_request"):
        trace.update(
            dsh_delivery="accepted", prompt_received=True, _ack_forwarded=True, dsh_user_seq=row.get("seq")
        )
        return True
    if row.get("type") == "rejected":
        if (
            not trace.get("dsh_request")
            or row.get("request") != trace["dsh_request"]
            or not row.get("sessionId")
            or trace.get("dsh_delivery") != "opened"
            or trace.get("prompt_received")
        ):
            return False
        trace["dsh_delivery"] = "rejected"
        return True
    if row.get("type") == "context":
        used = row.get("projectedTokens", row.get("pressureTokens"))
        window = row.get("contextWindow")
        context = dict(updated_ms=now, estimated="projectedTokens" in row)
        if type(used) is int and used >= 0:
            context["used"] = used
        if type(window) is int and window > 0:
            context["window"] = window
        trace["dsh_context"] = context
        return True
    return False


@lru_cache(maxsize=4)
def _catalog(path, home, bucket):
    import routing

    env = routing.codex_environment()
    if not available():
        return {}
    try:
        result = subprocess.run(
            sdk_args(env, ROOT),
            input=b'{"action":"capabilities"}',
            capture_output=True,
            env=env,
            timeout=12,
            creationflags=FLAGS,
        )
        return json.loads(result.stdout.splitlines()[-1]) if result.returncode == 0 else {}
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return {}


def query(action, **params):
    """Issue one local control request, never a prompt. Mutations require the desktop registry."""
    import routing

    body = dict(action=action, **params)
    host = descriptor()
    if action == "workspace" and ((host and needs_restart(host)) or (
            not host and params.get("operation") in ("transfer", "settle"))):
        raise ValueError("Restart DSH to load the updated workspace bridge.")
    if host:
        try:
            rows = list(desktop_rows(dict(body, host=host), timeout=30))
        except (OSError, ValueError):
            if action == "workspace":
                raise
            host = None  # Only reads can fall back after a desktop disconnect.
    if not host:
        if action == "workspace":
            raise ValueError("Open DSH Desktop and load the Monitor integration first.")
        if not available():
            raise ValueError("DSH SDK-Preset unavailable. Check the DSH path and version.")
        env = routing.codex_environment()
        try:
            child = subprocess.run(sdk_args(env, ROOT), input=json.dumps(body).encode(),
                                   cwd=ROOT, capture_output=True, env=env, timeout=30, creationflags=FLAGS)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("DSH session query timed out") from exc
        rows = [json.loads(line) for line in child.stdout.splitlines() if line.startswith(b"{")]
    result = None
    for row in rows:
        if row.get("type") == "error":
            raise ValueError(str(row.get("message", "DSH request failed"))[:500])
        if row.get("type") == "result":
            result = row["data"]
    if not isinstance(result, dict):
        raise ValueError("DSH did not return the requested data. Reload the DSH desktop integration.")
    return result


def catalog():
    import dsh_groups
    import routing

    host = descriptor()
    if host:
        return {k: host.get(k, []) for k in ("agents", "permissions")}
    return _catalog(routing.executable("dsh"), str(dsh_groups.home()), int(time.time() / 300))


if __name__ == "__main__":
    try:
        for row in desktop_rows(json.load(sys.stdin.buffer)):
            if row.get("type") == "closed":
                sys.exit(0 if row.get("ok") else 1)
            print(json.dumps(row), flush=True)
        sys.exit(1)
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps(dict(type="error", message=str(exc))))
        sys.exit(1)
