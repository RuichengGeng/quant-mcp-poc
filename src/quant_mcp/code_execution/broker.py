"""Mediate between untrusted submitted code and the registered functions.

The sandbox process can only ask for two things: call a registered function or
save an artifact. The broker validates, budgets and records each request here,
in the server; functions run in the server or in a separate warm worker.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import json
import os
import signal
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import anyio
from mcp.server.fastmcp.utilities.func_metadata import func_metadata
from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from quant_mcp.artifacts import ArtifactStore
from quant_mcp.progress import RunContext, emit_event, new_task_id, timestamp
from quant_mcp.tracing import inject_context, operation, set_outcome

SANDBOXES = {"local"}
MAX_CODE_BYTES = 256 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_RESULT_BYTES = 128 * 1024
MAX_ARTIFACTS = 100


class CallRefused(Exception):
    """An error whose message is safe and useful to show to the submitted code."""


class SandboxFailure(Exception):
    """The sandbox exited or broke the protocol; its message is shown to the client."""


def _text(value: Any) -> str:
    """Bound untrusted text and make it encodable for the MCP response."""
    return str(value)[:MAX_OUTPUT_BYTES].encode("utf-8", errors="replace").decode("utf-8")


async def _kill(process: asyncio.subprocess.Process) -> None:
    # Shielded: MCP cancellation would otherwise interrupt the cleanup itself.
    with anyio.CancelScope(shield=True):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()


class FunctionWorker:
    """Start the trusted worker on first use and replace it after a crash or timeout."""

    def __init__(self, run: RunContext, python_paths: tuple[Path, ...], log_path: Path):
        self.run, self.python_paths, self.log_path = run, python_paths, log_path
        self.process: asyncio.subprocess.Process | None = None

    async def _start(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [
            str(Path(__file__).resolve().parents[2]), *map(str, self.python_paths), env.get("PYTHONPATH"),
        ]))
        self.directory = tempfile.TemporaryDirectory(prefix="mcp-worker-")
        try:
            with self.log_path.open("a") as log:
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "quant_mcp.code_execution.worker",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
                    env=env, cwd=self.directory.name, start_new_session=True, limit=MAX_MESSAGE_BYTES,
                )
        except BaseException:
            self.directory.cleanup()
            raise
        self.process.stdin.write(json.dumps(self.run.payload()).encode() + b"\n")

    async def call(self, target: str, arguments: dict) -> Any:
        if self.process is None:
            await self._start()
        try:
            self.process.stdin.write(json.dumps({
                "target": target, "arguments": arguments, "otel_context": inject_context(),
            }).encode() + b"\n")
            await self.process.stdin.drain()
            line = await self.process.stdout.readline()
            if not line:
                raise RuntimeError("Function worker exited")
            reply = json.loads(line)
        except BaseException:
            # A late reply must never be mistaken for the answer to the next call.
            await self.stop()
            raise
        if not reply["ok"]:
            raise RuntimeError("Library function failed")
        return reply["value"]

    async def close(self) -> None:
        """Let an idle worker flush telemetry and run exit handlers, then stop it."""
        if self.process is not None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                pass
            finally:
                await self.stop()

    async def stop(self) -> None:
        if self.process is not None:
            process, self.process = self.process, None
            await _kill(process)
            self.directory.cleanup()


class CodeRun:
    """State for one run_code request."""

    def __init__(self, run: RunContext, functions: list[dict], callables: dict[str, Callable],
                 python_paths: tuple[Path, ...], max_calls: int):
        self.run = run
        self.store = ArtifactStore(run.root)
        self.specs = {spec["name"]: spec for spec in functions}
        self.callables = callables
        self.max_calls = max_calls
        self.workspace = run.root / run.task_id
        self.worker = FunctionWorker(run, python_paths, self.workspace / "function_worker.log")
        self.calls: list[dict] = []
        self.outputs: dict[str, dict] = {}
        self.output = bytearray()
        self.output_truncated = False

    def _arguments(self, name: str, args: Any, kwargs: Any) -> tuple[dict, dict]:
        """Return raw arguments for the worker and validated ones for in-process use."""
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise CallRefused("Malformed function arguments")
        function = self.callables[name]
        try:
            raw = dict(inspect.signature(function).bind(*args, **kwargs).arguments)
            validated = func_metadata(function).arg_model.model_validate(raw)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise CallRefused(f"{name}: invalid arguments: {problems}") from None
        except TypeError as exc:
            raise CallRefused(f"{name}: {exc}") from None
        return raw, validated.model_dump_one_level()

    async def _in_process(self, function: Callable, arguments: dict) -> Any:
        if inspect.iscoroutinefunction(function):
            return to_jsonable_python(await function(**arguments))
        # The thread cannot be killed; abandoning it keeps the run's deadline.
        return to_jsonable_python(await anyio.to_thread.run_sync(
            functools.partial(function, **arguments), abandon_on_cancel=True))

    async def call(self, message: dict) -> Any:
        name = message.get("tool")
        if not isinstance(name, str) or name not in self.specs:
            raise CallRefused("Unknown function")
        if len(self.calls) >= self.max_calls:
            raise CallRefused(f"Function call budget of {self.max_calls} exhausted")
        spec = self.specs[name]
        entry = {"call_id": uuid.uuid4().hex, "tool": name, "status": "running", "started_at": timestamp()}
        self.calls.append(entry)
        started = time.monotonic()
        error_type = None
        with operation("function.call", **{"code.function.name": name}):
            emit_event(self.run, "function_call_started", function=name, call_id=entry["call_id"])
            try:
                raw, validated = self._arguments(name, message.get("args"), message.get("kwargs"))
                if spec["execution"] == "in_process":
                    work = self._in_process(self.callables[name], validated)
                else:
                    work = self.worker.call(spec["target"], raw)
                value = await asyncio.wait_for(work, spec["timeout_seconds"])
                entry["status"] = "success"
                return value
            except asyncio.CancelledError:
                entry["status"] = "cancelled"
                raise
            except CallRefused:
                entry["status"], error_type = "failed", "InvalidArguments"
                raise
            except Exception as exc:
                error_type = type(exc).__name__
                timed_out = isinstance(exc, TimeoutError)
                entry["status"] = "timed_out" if timed_out else "failed"
                # As for direct calls, library details stay in the server's logs.
                reason = f"timed out after {spec['timeout_seconds']} seconds" if timed_out else "failed"
                raise CallRefused(f"{name} {reason}; server call ID: {entry['call_id']}") from None
            finally:
                entry["finished_at"] = timestamp()
                entry["duration_ms"] = round((time.monotonic() - started) * 1000)
                set_outcome(entry["status"])
                emit_event(self.run, "function_call_finished", function=name, call_id=entry["call_id"],
                           status=entry["status"], error_type=error_type, duration_ms=entry["duration_ms"])

    async def artifact(self, message: dict) -> dict:
        filename, content, encoding = (message.get(k) for k in ("filename", "content", "encoding"))
        if not all(isinstance(value, str) for value in (filename, content, encoding)):
            raise CallRefused("Artifact filename, content and encoding must be strings; content may also be bytes")
        if len(self.outputs) >= MAX_ARTIFACTS:
            raise CallRefused(f"Artifact limit of {MAX_ARTIFACTS} files reached")
        try:
            filename.encode("utf-8")  # the name is returned over MCP
            name, size = await anyio.to_thread.run_sync(
                self.store.write_output, self.run.task_id, filename, content, encoding)
        except ValueError as exc:
            raise CallRefused(str(exc)) from None
        except OSError as exc:
            raise CallRefused(f"Could not save the artifact ({type(exc).__name__})") from None
        self.outputs[name] = {"name": filename, "path": name}
        emit_event(self.run, "artifact_written", filename=name, size_bytes=size)
        return {"filename": filename, "path": name, "size_bytes": size}

    async def _collect_output(self, stream: asyncio.StreamReader) -> None:
        # Always drain the pipe so a chatty program cannot block on a full buffer.
        while chunk := await stream.read(65536):
            room = MAX_OUTPUT_BYTES - len(self.output)
            self.output += chunk[:room]
            self.output_truncated |= len(chunk) > room

    async def _serve(self, process: asyncio.subprocess.Process) -> Any:
        """Answer sandbox requests until it reports an outcome."""
        while True:
            try:
                line = await process.stdout.readline()
            except ValueError:
                raise SandboxFailure("The code sent a message larger than 8 MiB") from None
            if not line:
                raise SandboxFailure("The code's process exited before finishing")
            try:
                message = json.loads(line)
                kind = message["type"]
            except (ValueError, KeyError, TypeError, RecursionError):
                raise SandboxFailure("The code corrupted its connection to the server") from None
            if kind == "done":
                if message.get("ok") is not True:
                    raise SandboxFailure(_text(message.get("error")))
                try:
                    size = len(json.dumps(message.get("value"), allow_nan=False, ensure_ascii=False).encode("utf-8"))
                except (ValueError, RecursionError):
                    raise SandboxFailure("The result is not valid JSON") from None
                if size > MAX_RESULT_BYTES:
                    raise SandboxFailure(f"The result exceeds {MAX_RESULT_BYTES // 1024} KiB; "
                                         "save it with write_artifact and return a summary")
                return message.get("value")
            handler = {"call": self.call, "artifact": self.artifact}.get(kind if isinstance(kind, str) else None)
            if handler is None:
                raise SandboxFailure("The code corrupted its connection to the server")
            try:
                reply = {"ok": True, "value": await handler(message)}
            except CallRefused as exc:
                reply = {"ok": False, "error": str(exc)}
            process.stdin.write(json.dumps(reply).encode() + b"\n")
            await process.stdin.drain()

    async def execute(self, code: str) -> Any:
        with tempfile.TemporaryDirectory(prefix="mcp-code-") as directory:
            # Local development mode: a separate process, NOT a security boundary.
            # Isolated mode ignores PYTHONPATH; the environment carries no secrets.
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-u", str(Path(__file__).with_name("runner.py")),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={"PATH": os.defpath, "LANG": "C.UTF-8", "HOME": directory}, cwd=directory,
                start_new_session=True, limit=MAX_MESSAGE_BYTES,
            )
            collector = asyncio.create_task(self._collect_output(process.stderr))
            try:
                process.stdin.write(json.dumps({"code": code, "functions": list(self.specs)}).encode() + b"\n")
                value = await self._serve(process)
                await self.worker.close()
                return value
            except ConnectionError:
                raise SandboxFailure("The code's process exited before finishing") from None
            finally:
                await _kill(process)
                await self.worker.stop()
                with anyio.CancelScope(shield=True):
                    # A descendant that escaped the process group may hold the pipe open.
                    await asyncio.wait([collector], timeout=1)
                collector.cancel()


async def run_code(code: str, timeout_seconds: int, *, run: RunContext, functions: list[dict],
                   callables: dict[str, Callable], python_paths: tuple[Path, ...], max_calls: int) -> dict:
    if not code.strip():
        raise ValueError("code must not be empty")
    try:
        size = len(code.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("code must be valid Unicode text") from None
    if size > MAX_CODE_BYTES:
        raise ValueError(f"code exceeds {MAX_CODE_BYTES // 1024} KiB")
    run.task_id = new_task_id()
    state = CodeRun(run, functions, callables, python_paths, max_calls)
    state.workspace.mkdir(parents=True)
    (state.workspace / "code.py").write_text(code, encoding="utf-8")
    (state.workspace / "registry.json").write_text(json.dumps(functions, indent=2), encoding="utf-8")
    emit_event(run, "code_started", registered_functions=list(state.specs))
    status, value, error = "failed", None, "The server could not complete the run"
    try:
        with operation("code.run"):
            try:
                async with asyncio.timeout(timeout_seconds):
                    value = await state.execute(code)
                status, error = "success", None
            except TimeoutError:
                status, error = "timed_out", f"Run timed out after {timeout_seconds} seconds"
            except SandboxFailure as exc:
                error = str(exc)
            except asyncio.CancelledError:
                status, error = "cancelled", "Run cancelled by the client"
                raise
            finally:
                set_outcome(status)
    finally:
        run.status = status
        response = {
            "status": status, "result": value, "error": error,
            "stdout": state.output.decode("utf-8", errors="replace"),
            "stdout_truncated": state.output_truncated,
            "calls": {"total": len(state.calls),
                      "failed": sum(c["status"] != "success" for c in state.calls),
                      "by_function": dict(Counter(c["tool"] for c in state.calls))},
            "artifacts": list(state.outputs.values()),
        }
        (state.workspace / "function_calls.json").write_text(json.dumps(state.calls, indent=2))
        (state.workspace / "result.json").write_text(json.dumps(response, indent=2))
        emit_event(run, "code_finished", status=status, function_calls=len(state.calls))
    return {"request_id": run.request_id, "task_id": run.task_id, **response}
