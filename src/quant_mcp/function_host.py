"""Keep one process alive for a coding task's isolated function calls.

Starting Python and importing a library can take longer than the calculation, so
a task reuses its process. Functions therefore share imports and module state
within one task, never between tasks. A timeout or crash only costs a restart.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from quant_mcp.bridge import MAX_FRAME_BYTES, Channel, encode_reply, frame
from quant_mcp.function_process import run_function
from quant_mcp.progress import current_run
from quant_mcp.tracing import flush_telemetry, inject_context

START_TIMEOUT_SECONDS = 30


class FunctionHost:
    """Worker side: call importable functions in a reusable child process."""

    def __init__(self, python_paths: tuple[Path, ...]):
        self._python_paths = python_paths
        self._lock = threading.Lock()
        self._closed = False
        self._process: subprocess.Popen | None = None
        self._socket: socket.socket | None = None

    def _start(self, log_path: Path) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([
            str(Path(__file__).resolve().parents[1]), *map(str, self._python_paths), env.get("PYTHONPATH", "")])
        ours, theirs = socket.socketpair()
        with theirs, log_path.open("a") as log:
            self._socket = ours
            self._process = subprocess.Popen(
                [sys.executable, "-m", "quant_mcp.function_host", str(theirs.fileno())],
                pass_fds=(theirs.fileno(),), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                env=env, start_new_session=True)
        # Python start-up does not count against the function's own timeout.
        self._receive(time.monotonic() + START_TIMEOUT_SECONDS)

    def warm_up(self, log_path: Path) -> None:
        """Start the process in the background, so that the first call need not wait."""
        def start():
            with self._lock:
                if self._process is None and not self._closed:
                    try:
                        self._start(log_path)
                    except Exception:
                        self._stop()  # The first call starts it again and reports the problem.

        threading.Thread(target=start, daemon=True, name="function-host-start").start()

    def _receive(self, deadline: float) -> dict:
        def read(size: int) -> bytes:
            data = bytearray()
            while len(data) < size:
                self._socket.settimeout(max(deadline - time.monotonic(), 0.001))
                chunk = self._socket.recv(min(size - len(data), 1024 * 1024))
                if not chunk:
                    raise EOFError
                data.extend(chunk)
            return bytes(data)

        return json.loads(read(int.from_bytes(read(4), "big")))

    def call(self, target: str, arguments: dict, *, log_path: Path, timeout_seconds: float) -> Any:
        run = current_run.get()
        payload = json.dumps({
            "target": target, "arguments": arguments, "log_path": str(log_path.resolve()),
            "run_context": run.payload() if run else None, "otel_context": inject_context()}).encode()
        if len(payload) > MAX_FRAME_BYTES:
            raise ValueError("Function arguments exceed 64 MiB")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # Code abandoned by the interpreter's own timeout may still hold the process.
        if not self._lock.acquire(timeout=timeout_seconds):
            raise TimeoutError("An earlier function call is still running")
        try:
            if self._process is None:
                self._start(log_path)
            deadline = time.monotonic() + timeout_seconds
            self._socket.settimeout(timeout_seconds)
            self._socket.sendall(frame(payload))
            reply = self._receive(deadline)
        except TimeoutError:
            self._stop()
            raise TimeoutError(f"Function exceeded its {timeout_seconds:.0f} second timeout") from None
        except (EOFError, OSError):
            self._stop()
            raise RuntimeError("The function's process ended unexpectedly; see the call's log") from None
        finally:
            self._lock.release()
        if reply["ok"]:
            return reply["value"]
        raise (TimeoutError if reply["timed_out"] else RuntimeError)(reply["error"])

    def _stop(self) -> None:
        if self._process is not None:
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self._process.wait()
        if self._socket is not None:
            self._socket.close()
        self._process = self._socket = None

    def close(self) -> None:
        self._closed = True
        self._stop()


def main() -> None:
    channel = Channel(int(sys.argv[1]))
    loop = asyncio.new_event_loop()
    tools: dict = {}
    idle = os.dup(1)
    channel.send(b"{}")
    while True:
        request = json.loads(channel.receive())
        # Keep one log per call, including output from native code.
        with open(request["log_path"], "a") as log:
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
        try:
            reply = encode_reply(loop.run_until_complete(run_function(request, tools)))
        except (Exception, SystemExit) as exc:
            reply = encode_reply(error=exc)
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(idle, 1)
        os.dup2(idle, 2)
        flush_telemetry()  # The task stops this process without notice.
        channel.send(reply)


if __name__ == "__main__":
    main()
