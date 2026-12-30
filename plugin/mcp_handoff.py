"""Keep the host's stdio session open during an interrupted MCP upgrade.

Only the recovery path uses a relay. A child serves the current installation
while jobs finish. After commit, drain outstanding calls, initialize a clean
interpreter and switch the stream. Tool calls are never replayed.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tempfile
import zipfile
from pathlib import Path


CHILD = '--monitor-recovery-worker'


def _read(stream, events, source):
    try:
        with stream:
            for line in stream:
                events.put((source, line))
    except (OSError, ValueError):
        pass
    finally:
        events.put((source, None))


def _start(root, events, waiting, *, view=None, live=None):
    args = [sys.executable, '-B', str(root / 'server.py'), *sys.argv[1:]]
    if waiting:
        args.append(CHILD)
    env = None
    if view:
        env = dict(os.environ, ANTIGRAVITY_MONITOR_RECOVERY_VIEW=view, ANTIGRAVITY_MONITOR_RECOVERY_ROOT=str(live),
                   ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="1", CODEX_MONITOR_ENABLE_HTTP="0")
        args = [arg for arg in args if arg != "--enable-http"]
    p = subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    threading.Thread(target=_read, args=(p.stdout, events, p), daemon=True).start()
    return p


def _stop(child):
    if child is None:
        return
    try:
        child.stdin.close()
    except OSError:
        pass
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.terminate()
        child.wait(timeout=5)


def _send(stream, line):
    stream.write(line)
    stream.flush()


def _message(line):
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _reject(token, code, reason):
    reply = dict(jsonrpc='2.0', id=token, error=dict(code=code, message=reason))
    _send(sys.stdout.buffer, json.dumps(reply).encode() + b'\n')


def _hold(held, packet):
    """Respect cancellation even while the next interpreter is starting."""
    message = _message(packet)
    if message.get('method') == 'notifications/cancelled':
        params = message.get('params')
        token = params.get('requestId') if isinstance(params, dict) else None
        if token is not None:
            for i, line in enumerate(held):
                if _message(line).get('id') == token:
                    del held[i]
                    _reject(token, -32800, 'Request cancelled before Monitor handoff')
                    return True
        return False
    token = message.get('id')
    if isinstance(token, (int, str)):
        if any(_message(line).get('id') == token for line in held):
            return True  # The original request still owns this response ID.
        if len(held) >= 128:
            _reject(token, -32000, 'Monitor upgrade queue is full')
            return True
    held.append(packet)
    return True


def serve(root, pending, *, conflict=False):
    # A Windows host can terminate both processes between writes. Never import
    # a half-published server tree into the waiting interpreter.
    with tempfile.TemporaryDirectory(prefix="monitor-reader-") as tmp:
        image = root / "_monitor_boot/reader.zip"
        view = None
        reader = root
        try:
            legacy = (root / "server.py").read_bytes().startswith(b"# Monitor upgrade entry v1")
            if not legacy or conflict:
                with zipfile.ZipFile(image) as bundle:
                    reader = Path(tmp)
                    bundle.extractall(reader)
                view = "conflict" if conflict else "recovering"
        except FileNotFoundError:
            if pending(root):
                raise
            reader = root
        _relay(root, pending, reader, view)


def _relay(root, pending, reader_root, view):
    events = queue.Queue(maxsize=256)
    incoming = object()
    reader = os.fdopen(os.dup(sys.stdin.fileno()), 'rb')
    threading.Thread(target=_read, args=(reader, events, incoming), daemon=True).start()
    child = _start(reader_root, events, True, view=view, live=root)
    init = ready = None
    requests, callbacks = set(), set()
    cancelled = {}
    waiting = True
    held = []
    try:
        while True:
            try:
                source, line = events.get(timeout=.15 if waiting else None)
            except queue.Empty:
                source = line = None
            if source is not None and source is not incoming and source is not child:
                continue
            if source is not None and line is None:
                return

            if waiting:
                # A cancelled request is allowed to finish without a response.
                # Give the old SDK time to acknowledge, then stop waiting for
                # that ID. Never replay an already delivered tool call.
                for token, deadline in list(cancelled.items()):
                    if time.monotonic() >= deadline:
                        requests.discard(token)
                        del cancelled[token]
                if source is incoming:
                    msg = _message(line)
                    token = msg.get('id')
                    params = msg.get("params")
                    params = params if isinstance(params, dict) else {}
                    arguments = params.get("arguments") or {}
                    # Legacy entry points can still handle their own reads
                    # before the first replacement. Never admit a new launch.
                    writes = {"control_session_access", "open_codex_monitor_batch", "continue_monitor_dispatch", "confirm_monitor_dispatch", "set_monitor_executor",
                              "steer_monitor_dispatch", "reply_to_monitor_question", "approve_dsh_action"}
                    if (pending(root) and msg.get("method") == "tools/call" and
                            (params.get("name") == "open_codex_monitor" and (not isinstance(arguments, dict) or any(
                                arguments.get(k) for k in ("prompt", "followup_mode")))
                             or params.get("name") in writes or view and params.get("name") not in {
                                "get_codex_state", "get_dispatch_status", "read_session", "get_monitor_events",
                                "get_monitor_text", "open_codex_monitor", "check_monitor_update"})):
                        _reject(token, -32000, "Monitor recovery in progress. History is read-only.")
                        continue
                    if isinstance(token, (str, int)) and token in requests and 'method' in msg:
                        continue
                    if msg.get('method') == 'notifications/cancelled':
                        params = msg.get('params')
                        token = params.get('requestId') if isinstance(params, dict) else None
                        if isinstance(token, (str, int)) and token in requests:
                            cancelled.setdefault(token, time.monotonic() + 5)

            if waiting and not pending(root):
                if source is incoming:
                    method = _message(line).get('method')
                    if (not requests and not callbacks or method == 'notifications/cancelled'
                            or isinstance(method, str) and method.startswith(('tools/', 'resources/'))):
                        if _hold(held, line):
                            source = None
                if not requests and not callbacks:
                    # The old server has no outstanding operations. Let it
                    # release the optional HTTP port before starting its successor.
                    _stop(child)
                    child = _start(root, events, False)
                    waiting = False
                    if init is not None:
                        _send(child.stdin, init)
                        deadline = time.monotonic() + 30
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise TimeoutError('Updated Monitor initialization timed out')
                            owner, packet = events.get(timeout=remaining)
                            if owner is incoming:
                                if packet is None:
                                    return
                                _hold(held, packet)
                            elif owner is child:
                                if packet is None:
                                    raise RuntimeError('Updated Monitor exited during initialization')
                                reply = _message(packet)
                                if reply.get('id') == _message(init)['id']:
                                    if 'error' in reply:
                                        raise RuntimeError('Updated Monitor rejected initialization')
                                    break
                        if ready is not None:
                            _send(child.stdin, ready)
                    for packet in held:
                        _send(child.stdin, packet)
                    held.clear()
                    continue

            if source is None:
                continue
            if waiting:
                msg = _message(line)
                if source is incoming:
                    if msg.get('method') == 'initialize' and 'id' in msg:
                        init = line
                    elif msg.get('method') == 'notifications/initialized':
                        ready = line
                token = msg.get('id')
                if isinstance(token, (str, int)):
                    sent, received = (requests, callbacks) if source is incoming else (callbacks, requests)
                    if 'method' in msg:
                        sent.add(token)
                    else:
                        received.discard(token)
                        if source is child:
                            cancelled.pop(token, None)
            _send(child.stdin if source is incoming else sys.stdout.buffer, line)
    finally:
        _stop(child)
