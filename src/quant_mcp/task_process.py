"""Run each coding task in its own process, away from the MCP server."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable

from quant_mcp.bridge import ServerBridge, encode_reply, serve_calls
from quant_mcp.partial import PARTIAL_FILE, TIMED_OUT, add_partial
from quant_mcp.progress import RunContext, current_run, emit_event, flush_progress_logs, new_task_id
from quant_mcp.tracing import configure_telemetry, extracted_context, flush_telemetry, inject_context, operation, set_outcome



class TaskWorker:
    """A process for one coding task. It loads its libraries, then waits for the task.

    Starting one before it is needed saves the user a second or two.
    """

    def __init__(self, python_paths: tuple[Path, ...] = (), agent_imports: list[str] | None = None):
        self._key = self._settings(python_paths, agent_imports)
        self._directory = tempfile.TemporaryDirectory(prefix="quant-mcp-")
        self.directory = Path(self._directory.name)
        self.result_path = self.directory / "result.json"
        self.early_log = self.directory / "worker.log"
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [str(Path(__file__).resolve().parents[1]),
                          *map(str, python_paths), env.get("PYTHONPATH")])
        )
        # Redirect OS file descriptors too: libraries and subprocesses may print
        # without going through Python's sys.stdout. MCP stdout stays JSON-RPC only.
        self.channel, worker_end = socket.socketpair()
        with worker_end, self.early_log.open("w", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "quant_mcp.task_process", str(worker_end.fileno()),
                 str(self.result_path), *(agent_imports or [])],
                pass_fds=(worker_end.fileno(),), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                cwd=self.directory, env=env, start_new_session=True)

    @staticmethod
    def _settings(python_paths, agent_imports) -> tuple:
        return tuple(map(str, python_paths)), tuple(agent_imports or ()), dict(os.environ)

    def suits(self, python_paths: tuple[Path, ...], agent_imports: list[str] | None) -> bool:
        return self.process.poll() is None and self._key == self._settings(python_paths, agent_imports)

    def stop(self) -> int:
        """End the process with everything it started, and return its exit code."""
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.channel.close()
        return self.process.wait()

    def close(self) -> None:
        self.stop()
        self._directory.cleanup()


async def run_task_process(
    prompt: str, timeout_seconds: int, *, artifacts_dir: Path,
    functions: list[dict], python_paths: tuple[Path, ...] = (),
    call: Callable[[str, dict], Awaitable[bytes]] | None = None,
    catalog: dict | None = None, worker: TaskWorker | None = None,
) -> dict:
    """Run one task; worker is an unused process that was started earlier."""
    with operation("task.worker"):
        result = await _run_task_process(prompt, timeout_seconds, artifacts_dir=artifacts_dir, functions=functions,
                                         python_paths=python_paths, call=call, catalog=catalog, worker=worker)
        set_outcome((current_run.get().status if current_run.get() else None) or result["status"])
        return result


async def _run_task_process(
    prompt: str, timeout_seconds: int, *, artifacts_dir: Path,
    functions: list[dict], python_paths: tuple[Path, ...],
    call: Callable[[str, dict], Awaitable[bytes]] | None,
    catalog: dict | None, worker: TaskWorker | None,
) -> dict:
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    deadline = time.time() + timeout_seconds
    artifacts_dir = artifacts_dir.resolve()
    trace = current_run.get() or RunContext(artifacts_dir, uuid.uuid4().hex, "coding_agent", "run_coding_task")
    trace.task_id = trace.task_id or new_task_id()
    emit_event(trace, "task_created")
    task_dir = artifacts_dir / trace.task_id
    log_path = task_dir / "worker.log"
    failure_message = None
    cancellation = None
    calls = None
    worker = worker or TaskWorker(python_paths, (catalog or {}).get("agent_imports"))
    try:
        try:
            await asyncio.to_thread(flush_progress_logs)
            task_dir.mkdir(parents=True, exist_ok=True)
            request = json.dumps({
                "prompt": prompt,
                "deadline": deadline,
                "timeout_seconds": timeout_seconds,
                "artifacts_dir": str(artifacts_dir),
                "log_path": str(log_path),
                "functions": functions,
                "catalog": catalog or {},
                "run_context": trace.payload(),
                "otel_context": inject_context(),
            }).encode()
            calls = asyncio.create_task(serve_calls(worker.channel, call or _no_server_functions, request))
            emit_event(trace, "task_worker_started", worker_pid=worker.process.pid, worker_log=str(log_path))
            # The worker closes its channel when it exits.
            await asyncio.wait_for(asyncio.shield(calls), timeout=max(deadline - time.time(), 0))
            await asyncio.to_thread(worker.process.wait, 5)
        except (TimeoutError, subprocess.TimeoutExpired):
            trace.status = "timed_out"
            failure_message = TIMED_OUT
        except asyncio.CancelledError as exc:
            trace.status = "cancelled"
            failure_message = "Task cancelled by the caller."
            cancellation = exc
        finally:
            # Also stop active function workers on timeout or cancellation.
            return_code = worker.stop()
            if calls is not None:
                calls.cancel()
                await asyncio.gather(calls, return_exceptions=True)
            emit_event(trace, "task_worker_finished", worker_pid=worker.process.pid, return_code=return_code,
                       status=trace.status or ("success" if return_code == 0 else "failed"))

        # Persist the terminal outcome only after the worker can no longer
        # overwrite it with a late result.
        if failure_message is not None:
            result = task_failure(failure_message, trace)
            if cancellation is not None:
                raise cancellation
            return result
        if return_code != 0:
            early = worker.early_log.read_text(encoding="utf-8", errors="replace")
            if early:
                with log_path.open("a", encoding="utf-8") as log:
                    log.write(early)
            return task_failure(f"Task worker exited with code {return_code}; read worker.log.", trace)
        try:
            result = json.loads(worker.result_path.read_text(encoding="utf-8"))
            if not isinstance(result, dict) or result.get("status") not in {"success", "failed"}:
                raise ValueError("invalid task result")
        except (OSError, ValueError) as exc:
            return task_failure(f"Task worker did not return a valid result: {exc}", trace)
        if result.get("stopped_by") == "time":
            trace.status = "timed_out"
        result["request_id"] = trace.request_id
        return result
    finally:
        worker.close()


async def _no_server_functions(name: str, arguments: dict) -> bytes:
    return encode_reply(error=ValueError(f"{name} is not available to this task"))


def task_failure(message: str, trace: RunContext) -> dict:
    trace.status = trace.status or "failed"
    result = {
        "status": "cancelled" if trace.status == "cancelled" else "failed",
        "task_type": "failed", "summary": message,
        "metrics": {}, "assumptions": [], "artifacts": [],
    }
    task_dir = trace.root / trace.task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    if trace.status == "timed_out":
        result["stopped_by"] = "time"
    add_partial(result, task_dir)
    (task_dir / PARTIAL_FILE).unlink(missing_ok=True)
    (task_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return {**result, "task_id": trace.task_id, "task_dir": str(task_dir),
            "request_id": trace.request_id}


def main() -> None:
    bridge = ServerBridge(int(sys.argv[1]))  # Also ends this worker if the server dies.
    from quant_mcp.agent.registered import run_registered_task
    from quant_mcp.function_host import FunctionHost

    host = FunctionHost(tuple(Path(p).resolve() for p in sys.path))
    host.warm_up(Path("function_host.log").resolve())
    for module in ("quant_mcp.interpreter", "rich.console", "openai.resources.chat.completions", *sys.argv[3:]):
        if bridge.request_waiting():
            break  # Load only what this task needs, when it needs it.
        try:
            importlib.import_module(module)
        except Exception:
            pass  # The task reports it if it really needs this module.
    request = bridge.receive_request()
    with open(request["log_path"], "a") as log:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
    run = RunContext.from_payload(request["run_context"])
    configure_telemetry(run.telemetry_setup)
    # Finish just before the server would stop this process.
    total = request["timeout_seconds"]
    seconds = max(request["deadline"] - time.time() - min(1, total * 0.1), 0.1)
    try:
        with extracted_context(request["otel_context"]):
            response = run_registered_task(
                request["prompt"], request["functions"], Path(request["artifacts_dir"]),
                seconds, trace=run, call_server=bridge.call, host=host,
                **request["catalog"],
            )
        Path(sys.argv[2]).write_text(json.dumps(response), encoding="utf-8")
    finally:
        flush_progress_logs()
        flush_telemetry()
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(0)  # Unloading the libraries would only delay the answer.


if __name__ == "__main__":
    main()
