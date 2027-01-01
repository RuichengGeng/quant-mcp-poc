"""Run each coding task in its own process, away from the MCP server."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Awaitable, Callable

from quant_mcp.bridge import ServerBridge, encode_reply, serve_calls
from quant_mcp.progress import RunContext, current_run, emit_event, flush_progress_logs, new_task_id
from quant_mcp.tracing import configure_telemetry, extracted_context, flush_telemetry, inject_context, operation, set_outcome

async def run_task_process(
    prompt: str, timeout_seconds: int, *, artifacts_dir: Path,
    functions: list[dict], python_paths: tuple[Path, ...] = (),
    call: Callable[[str, dict], Awaitable[bytes]] | None = None,
    catalog: dict | None = None,
) -> dict:
    with operation("task.worker"):
        result = await _run_task_process(prompt, timeout_seconds, artifacts_dir=artifacts_dir,
                                         functions=functions, python_paths=python_paths, call=call, catalog=catalog)
        set_outcome((current_run.get().status if current_run.get() else None) or result["status"])
        return result


async def _run_task_process(
    prompt: str, timeout_seconds: int, *, artifacts_dir: Path,
    functions: list[dict], python_paths: tuple[Path, ...] = (),
    call: Callable[[str, dict], Awaitable[bytes]] | None = None,
    catalog: dict | None = None,
) -> dict:
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    artifacts_dir = artifacts_dir.resolve()
    trace = current_run.get() or RunContext(artifacts_dir, uuid.uuid4().hex, "coding_agent", "run_coding_task")
    trace.task_id = trace.task_id or new_task_id()
    emit_event(trace, "task_created")
    await asyncio.to_thread(flush_progress_logs)
    task_dir = artifacts_dir / trace.task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    log_path = task_dir / "worker.log"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(Path(__file__).resolve().parents[1]),
                      *map(str, python_paths), env.get("PYTHONPATH")])
    )
    with tempfile.TemporaryDirectory(prefix="quant-mcp-") as temp_dir:
        request_path = Path(temp_dir) / "request.json"
        result_path = Path(temp_dir) / "result.json"
        request_path.write_text(json.dumps({
            "prompt": prompt,
            "timeout_seconds": timeout_seconds,
            "artifacts_dir": str(artifacts_dir),
            "functions": functions,
            "catalog": catalog or {},
            "run_context": trace.payload(),
            "otel_context": inject_context(),
        }), encoding="utf-8")
        # Redirect OS file descriptors too: libraries and subprocesses may print
        # without going through Python's sys.stdout. MCP stdout stays JSON-RPC only.
        server_end, worker_end = socket.socketpair()
        with server_end, worker_end, log_path.open("w", encoding="utf-8") as log:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "quant_mcp.task_process",
                str(request_path), str(result_path), str(worker_end.fileno()),
                pass_fds=(worker_end.fileno(),),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log, stderr=log,
                cwd=temp_dir, env=env,
                start_new_session=True,
            )
            worker_end.close()
            calls = asyncio.create_task(serve_calls(server_end, call or _no_server_functions))
            emit_event(trace, "task_worker_started", worker_pid=process.pid,
                       worker_log=str(log_path))
            failure_message = None
            cancellation = None
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
            except TimeoutError:
                trace.status = "timed_out"
                failure_message = f"Task timed out after {timeout_seconds} seconds (overall limit)."
            except asyncio.CancelledError as exc:
                trace.status = "cancelled"
                failure_message = "Task cancelled by the caller."
                cancellation = exc
            finally:
                # Also stop active function workers on timeout or cancellation.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
                calls.cancel()
                await asyncio.gather(calls, return_exceptions=True)
                emit_event(trace, "task_worker_finished", worker_pid=process.pid,
                           return_code=process.returncode,
                           status=trace.status or ("success" if process.returncode == 0 else "failed"))

        # Persist the terminal outcome only after the worker can no longer
        # overwrite it with a late result.
        if failure_message is not None:
            result = task_failure(failure_message, trace)
            if cancellation is not None:
                raise cancellation
            return result
        if process.returncode != 0:
            return task_failure(f"Task worker exited with code {process.returncode}; read worker.log.", trace)
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if not isinstance(result, dict) or result.get("status") not in {"success", "failed"}:
                raise ValueError("invalid task result")
        except (OSError, ValueError) as exc:
            return task_failure(f"Task worker did not return a valid result: {exc}", trace)
        result["request_id"] = trace.request_id
        return result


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
    (task_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return {**result, "task_id": trace.task_id, "task_dir": str(task_dir),
            "request_id": trace.request_id}


def main() -> None:
    bridge = ServerBridge(int(sys.argv[3]))  # Also ends this worker if the server dies.
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    run = RunContext.from_payload(request["run_context"])
    configure_telemetry(run.telemetry_setup)
    from quant_mcp.agent.registered import run_registered_task
    try:
        with extracted_context(request["otel_context"]):
            response = run_registered_task(
                request["prompt"], request["functions"], Path(request["artifacts_dir"]),
                request["timeout_seconds"], trace=run, call_server=bridge.call,
                **request["catalog"],
            )
        Path(sys.argv[2]).write_text(json.dumps(response), encoding="utf-8")
    finally:
        flush_progress_logs()
        flush_telemetry()


if __name__ == "__main__":
    main()
