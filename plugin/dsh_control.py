"""Run-scoped panel cancellation for a single DSH headless process tree."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()
from monitor_language import localize
import dispatch_log


@contextmanager
def live_run():
    run = {"run_token": uuid.uuid4().hex, "run_host": socket.gethostname()}
    lease = dispatch_log.lease_path(dispatch_log.log_path(), run)
    lease.parent.mkdir(parents=True, exist_ok=True)
    flag = lease.with_suffix(".dsh-stop")
    try:
        with dispatch_log.locked(lease):
            flag.touch(exist_ok=False)
            yield run, flag
    finally:
        dispatch_log.cleanup_marker(flag)
        dispatch_log.cleanup_marker(lease)


def request_stop(token):
    run = {"run_token": token, "run_host": socket.gethostname()}
    path = dispatch_log.log_path()
    lease = dispatch_log.lease_path(path, run)
    if not lease or dispatch_log.active(path, run) is not True:
        raise ValueError(localize("这笔 DSH 任务已结束，请刷新面板"))
    # Open the owner's existing signal file. A late click cannot recreate it.
    with lease.with_suffix(".dsh-stop").open("r+b") as flag:
        flag.write(b"1")


def command(args, flag):
    return [sys._base_executable, "-I", __file__, str(os.getpid()), flag.stem, *args]


@contextmanager
def exit_probe(pid):
    """Observe an owned POSIX child's exit without releasing its process-group ID."""
    if hasattr(os, "waitid"):
        yield lambda: os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        return
    # CPython on macOS exposes kqueue instead of waitid.
    with closing(select.kqueue()) as queue:
        event = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                              fflags=select.KQ_NOTE_EXIT)
        try:
            queue.control([event], 0, 0)
        except ProcessLookupError:
            yield lambda: True  # The child exited before registration and is still waitable.
        else:
            yield lambda: queue.control(None, 1, 0)


def supervise(owner, token, args):
    if os.name == "nt":
        from windows_job import protect_windows_children
        try:
            protect_windows_children()
            protected = True
        except OSError:
            protected = False
        run = {"run_token": token, "run_host": socket.gethostname()}
        path = dispatch_log.log_path()
        if dispatch_log.active(path, run) is not True:
            return 130
        child = subprocess.Popen(args, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
        try:
            while dispatch_log.active(path, run) is True:
                try:
                    return child.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if not protected and child.poll() is None:
                kill_windows_tree(child)
        return 130  # Exiting closes the Job handle, terminating every descendant.

    # A stop signal can interrupt the polling thread or its previous handler.
    # Taking a Condition lock here can deadlock the supervisor before it reaps the CLI.
    stopping = False
    def request_exit(*_):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, request_exit)
    if os.getppid() != owner or stopping:
        return 130
    child = subprocess.Popen(args, start_new_session=True)
    completed = False
    try:
        with exit_probe(child.pid) as exited:
            while os.getppid() == owner and not stopping:
                if exited():
                    completed = True
                    break
                time.sleep(.15)
    finally:
        kill_posix_group(child)
    return child.returncode if completed else 130


def kill_posix_group(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        if sys.platform != "darwin":
            raise
        # Darwin can report EPERM while the last group member is exiting.
        try:
            child.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            raise exc from None
        return
    child.wait()


def taskkill_tree(pid, timeout=10):
    taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
    try:
        subprocess.run([str(taskkill), "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        pass  # The caller still owns the process handle and can terminate the supervisor.


def kill_windows_tree(child):
    if child.poll() is None:
        taskkill_tree(child.pid)
        if child.poll() is None:
            child.kill()


def stop_tree(child):
    try:
        if os.name == "nt":
            kill_windows_tree(child)
        else:
            child.terminate()  # The supervisor owns and reaps the CLI group.
    except ProcessLookupError:
        pass


@contextmanager
def watch(child, flag):
    finished = threading.Event()
    stopped = threading.Event()
    errors = []

    def monitor():
        try:
            while not finished.is_set():
                if flag.stat().st_size:
                    stop_tree(child)
                    stopped.set()
                    return
                finished.wait(0.2)
        except OSError as exc:
            errors.append(exc)
            stop_tree(child)

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        yield stopped
    except BaseException:
        stop_tree(child)
        raise
    finally:
        finished.set()
        watcher.join()
    if errors:
        raise errors[0]


if __name__ == "__main__":
    try:
        sys.exit(supervise(int(sys.argv[1]), sys.argv[2], sys.argv[3:]))
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
