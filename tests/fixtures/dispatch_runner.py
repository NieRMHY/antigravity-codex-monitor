"""Substitute only the native Codex peer when running the real worker/continuation lifecycle."""
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugin"))
import codex_app_server
import dispatch_worker
import routing


if __name__ == "__main__":
    routing.executable = lambda name: sys.executable
    codex_app_server.codex_command = lambda cli: [cli, "-X", "utf8", "-u", str(Path(__file__).with_name("app_server_peer.py"))]
    native_popen = subprocess.Popen

    def launch(args, **kwargs):
        if len(args) > 1 and args[1] == str(routing.ROOT / "dispatch_worker.py"):
            args = [args[0], __file__, *args[2:]]
        return native_popen(args, **kwargs)

    subprocess.Popen = launch
    # Emit the worker stacks before the parent loses diagnostics on timeout.
    import faulthandler
    faulthandler.dump_traceback_later(15)
    try:
        dispatch_worker.main(*sys.argv[1:])
    finally:
        faulthandler.cancel_dump_traceback_later()
