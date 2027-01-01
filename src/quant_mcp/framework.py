"""Public facade for wrapping an existing Python library as an MCP server."""
from __future__ import annotations

import functools
import asyncio
import importlib
import importlib.util
import inspect
import os
import keyword
import logging
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from opentelemetry.trace import SpanKind

from quant_mcp.artifacts import ArtifactStore
from quant_mcp.catalog import GENERAL
from quant_mcp.function_process import call_function
from quant_mcp.agent.model import load_model_factory
from quant_mcp.agent.registered import HELPER_NAMES
from quant_mcp.bridge import encode_reply
from quant_mcp.knowledge import BUILTIN_DIR, load_knowledge
from quant_mcp.progress import RunContext, current_run, emit_event, flush_progress_logs, logger, setup_progress_logging
from quant_mcp.scripts import load_scripts
from quant_mcp.tasks import CodingTasks
from quant_mcp.tracing import configure_telemetry, flush_telemetry, operation, set_outcome

class _TracedMCP(FastMCP):
    """Observe tools/call before SDK validation, including invalid tool calls."""

    def __init__(self, name, artifacts_root, modes, telemetry_setup, **options):
        self.artifacts_root = artifacts_root
        self.tool_modes = modes
        self.telemetry_setup = telemetry_setup
        super().__init__(name, **options)

    async def call_tool(self, name, arguments):
        with operation("mcp.tool.call", kind=SpanKind.SERVER, **{"mcp.tool.name": name,
                       "quant_mcp.mode": self.tool_modes.get(name, "unknown")}):
            return await self._call_traced_tool(name, arguments)

    async def _call_traced_tool(self, name, arguments):
        trace = RunContext(self.artifacts_root, uuid.uuid4().hex,
                         self.tool_modes.get(name, "unknown"), name,
                         telemetry_setup=self.telemetry_setup)
        token = current_run.set(trace)
        started = time.monotonic()
        error_type = None
        emit_event(trace, "request_started")
        try:
            result = await super().call_tool(name, arguments)
            trace.status = trace.status or "success"
            return result
        except asyncio.CancelledError:
            trace.status = "cancelled"
            raise
        except Exception as exc:
            trace.status = trace.status if trace.status in {"rejected", "timed_out"} else "failed"
            cause = exc
            while cause.__cause__ is not None:
                cause = cause.__cause__
            error_type = type(cause).__name__
            raise
        finally:
            set_outcome(trace.status or "failed")
            emit_event(trace, "request_finished", status=trace.status or "failed",
                       task_type=trace.task_type, error_type=error_type,
                       duration_ms=round((time.monotonic() - started) * 1000))
            current_run.reset(token)
            # Drain in a thread so disk I/O/locks cannot block other MCP calls.
            import anyio
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(flush_progress_logs)

    async def run_stdio_async(self) -> None:
        """Keep application stdout noise away from the stdio JSON-RPC stream."""
        import anyio
        from io import TextIOWrapper
        from mcp.server.stdio import stdio_server

        sys.stdout.flush()
        protocol_fd = os.dup(sys.stdout.fileno())
        saved_stdout_fd = os.dup(sys.stdout.fileno())
        stderr_fd = os.dup(sys.stderr.fileno())
        protocol_stdout = anyio.wrap_file(
            TextIOWrapper(os.fdopen(protocol_fd, "wb", buffering=0), encoding="utf-8")
        )
        try:
            # stdio_server gets its own copy of the original stdout pipe. Redirect
            # fd 1 for the lifetime of the server so print() and os.write(1, ...)
            # from in-process tools cannot corrupt MCP messages.
            os.dup2(stderr_fd, sys.stdout.fileno())
            async with stdio_server(stdout=protocol_stdout) as (read_stream, write_stream):
                await self._mcp_server.run(
                    read_stream,
                    write_stream,
                    self._mcp_server.create_initialization_options(),
                )
        finally:
            os.dup2(saved_stdout_fd, sys.stdout.fileno())
            os.close(saved_stdout_fd)
            os.close(stderr_fd)


def _return_type(function: Callable) -> str | None:
    """Describe the return annotation for the agent, for example "list[dict]"."""
    annotation = inspect.signature(function).return_annotation
    if annotation is inspect.Signature.empty:
        return None
    return annotation if isinstance(annotation, str) else inspect.formatannotation(annotation)


class MCPFramework:
    """Explicit direct tools plus a built-in smolagents coding-task tool.

    Use one instance per application. expose() registers functions for both MCP
    and the coding agent. Selected in-process functions can share managed
    application resources; isolated functions run in child processes.
    """

    def __init__(self, name: str, *, artifacts_dir: str | Path,
                 max_concurrent_calls: int = 2, max_concurrent_tasks: int = 2,
                 max_timeout_seconds: int = 300, telemetry_setup: str | None = None,
                 categories: dict[str, str] | None = None,
                 knowledge_dir: str | Path | None = None, builtin_knowledge: bool = True,
                 scripts_dir: str | Path | None = None,
                 agent_imports: tuple[str, ...] = ("numpy", "pandas"),
                 model_factory: str | None = None,
                 **mcp_options):
        """categories maps the allowed tool categories to descriptions; omit it to
        allow any. knowledge_dir adds your Markdown files to the built-in ones and
        replaces those with the same name. scripts_dir holds approved scripts.
        agent_imports are the packages that generated code may import. model_factory
        is a 'module:function' that builds the agent's smolagents Model, instead of
        the SMOLAGENTS_*/DEEPSEEK_* settings.
        """
        if max_concurrent_calls < 1 or max_concurrent_tasks < 1 or max_timeout_seconds < 1:
            raise ValueError("Concurrency and timeout limits must be positive")
        self.categories = dict(categories) if categories else None
        self.knowledge_dirs = [str(Path(path).expanduser().resolve()) for path in
                               ([BUILTIN_DIR] if builtin_knowledge else []) + ([knowledge_dir] if knowledge_dir else [])]
        self.scripts_dir = Path(scripts_dir).expanduser().resolve() if scripts_dir else None
        if self.scripts_dir is not None and not self.scripts_dir.is_dir():
            raise ValueError(f"scripts_dir does not exist: {self.scripts_dir}")
        self.agent_imports = list(agent_imports)
        for package in self.agent_imports:
            if importlib.util.find_spec(package) is None:
                raise ValueError(f"agent_imports package is not installed: {package}")
        if model_factory is not None:
            load_model_factory(model_factory)
        self.model_factory = model_factory
        load_knowledge(self.knowledge_dirs)  # Report mistakes at startup, not in a task.
        configure_telemetry(telemetry_setup)
        setup_progress_logging()
        self._functions: list[dict] = []
        self._server_functions: dict[str, tuple[Callable, Any, int]] = {}
        self._managed_resources: list[Any] = []
        self.artifacts = ArtifactStore(Path(artifacts_dir))
        self.max_timeout_seconds = max_timeout_seconds
        self.max_concurrent_calls = max_concurrent_calls
        self.telemetry_setup = telemetry_setup
        self._active = 0
        self.tasks = CodingTasks(self.artifacts.root, max_concurrent_tasks)
        self._names: set[str] = set()
        self._modes: dict[str, str] = {}
        self.mcp = _TracedMCP(name, self.artifacts.root, self._modes, telemetry_setup, **mcp_options)

        async def run_coding_task(prompt: str, timeout_seconds: int = min(300, self.max_timeout_seconds),
                                  wait_seconds: int = 45, save_script: bool = False) -> dict:
            """Use smolagents to compose the exposed functions in Python.

            Returns task_id, status, summary, metrics and artifacts. If the task
            needs longer than wait_seconds, status is "running": keep the task_id
            and call get_task_result until it finishes. Do not start it again.
            Read saved files with list_artifacts/read_artifact afterwards.
            Set save_script when the user wants to repeat this analysis later: the
            agent also drafts a reusable script for the server's owner to approve.
            Code runs in a separate process with the server's permissions.
            """
            if not prompt.strip():
                raise ValueError("prompt must not be empty")
            self._check_timeout(timeout_seconds)
            self._check_wait(wait_seconds)
            trace = current_run.get()
            if trace is None:
                raise RuntimeError("Coding task requires an active MCP request context")
            if self.tasks.busy:
                trace.status = "rejected"
                emit_event(trace, "request_rejected", reason="server_busy")
                raise RuntimeError("Server busy with other coding tasks; retry later")
            task_id = self.tasks.start(
                trace, prompt, timeout_seconds, functions=list(self._functions),
                python_paths=self._python_paths(), call=self._call_server_function,
                catalog={"categories": self.categories or {}, "knowledge_dirs": self.knowledge_dirs,
                         "scripts_dir": str(self.scripts_dir) if self.scripts_dir else None,
                         "agent_imports": self.agent_imports, "save_script": save_script,
                         "model_factory": self.model_factory})
            try:
                return await self.tasks.wait(task_id, wait_seconds) or self.tasks.status(task_id)
            except asyncio.CancelledError:
                # The caller never received the ID, so nobody could collect this.
                self.tasks.cancel(task_id)
                raise

        def list_tasks(limit: int = 20) -> list[dict]:
            """List recent task IDs; use get_task_result for their status and summary."""
            return self.artifacts.list_tasks(limit)

        async def get_task_result(task_id: str, wait_seconds: int = 0) -> dict:
            """Read a task's structured result, metrics and artifact references.

            An unfinished task returns status "running". Set wait_seconds (for
            example 30) to wait for it instead of calling repeatedly.
            """
            self._check_wait(wait_seconds)
            await self.tasks.wait(task_id, wait_seconds)
            return self.tasks.status(task_id) or await asyncio.to_thread(self.artifacts.result, task_id)

        async def cancel_task(task_id: str) -> dict:
            """Stop a running coding task. Finished tasks are left unchanged."""
            if not self.tasks.cancel(task_id):
                raise ValueError("Task is not running on this server")
            return {"task_id": task_id, "status": "cancelling"}

        def list_artifacts(task_id: str, offset: int = 0, limit: int = 100) -> dict:
            """List a task's files, relative filenames, sizes and MIME types."""
            return self.artifacts.list_files(task_id, offset, limit)

        def read_artifact(task_id: str, filename: str, offset: int = 0,
                          max_bytes: int = 65536, encoding: str = "utf-8") -> dict:
            """Read artifact bytes through MCP, including remote clients.

            Use utf-8 for text and base64 for binary files. Offsets are bytes.
            Continue using next_offset until null. Maximum chunk: 262144 bytes.
            """
            return self.artifacts.read(task_id, filename, offset, max_bytes, encoding)

        for function in (run_coding_task, cancel_task, list_tasks, get_task_result,
                         list_artifacts, read_artifact):
            self._register(function, read_only=function not in (run_coding_task, cancel_task),
                           mode="coding_agent" if function is run_coding_task else "artifact")

    def _check_timeout(self, timeout_seconds: int) -> None:
        if not 1 <= timeout_seconds <= self.max_timeout_seconds:
            raise ValueError(f"timeout_seconds must be 1..{self.max_timeout_seconds}")

    def _check_wait(self, wait_seconds: int) -> None:
        if not 0 <= wait_seconds <= self.max_timeout_seconds:
            raise ValueError(f"wait_seconds must be 0..{self.max_timeout_seconds}")

    async def _call_server_function(self, name: str, arguments: dict) -> bytes:
        """Run an in-process function for a task worker, off the event loop."""
        import anyio
        from pydantic_core import to_jsonable_python

        if name not in self._server_functions:
            raise ValueError(f"Unknown in-process function: {name}")
        function, metadata, timeout_seconds = self._server_functions[name]
        # Validate like a direct MCP call, including nested Pydantic arguments.
        kwargs = metadata.arg_model.model_validate(arguments).model_dump_one_level()

        def encode(value):
            return encode_reply(to_jsonable_python(value))

        # Large results are encoded in the thread too. A timed-out sync function
        # cannot be killed; its thread finishes in the background.
        with anyio.fail_after(timeout_seconds):
            if inspect.iscoroutinefunction(function):
                value = await function(**kwargs)
                return await anyio.to_thread.run_sync(encode, value, abandon_on_cancel=True)
            return await anyio.to_thread.run_sync(
                lambda: encode(function(**kwargs)), abandon_on_cancel=True)

    def load_scripts(self):
        """Return approved scripts that are offered, and the reason others are withheld."""
        return load_scripts(self.scripts_dir, self._functions, HELPER_NAMES)

    def manage(self, resource: Any) -> Any:
        """Register an app-owned service for cleanup when the server stops.

        The resource must provide close() or dispose(). Expose bound
        service methods with execution="in_process" so MCP and smolagents share it.
        """
        if not any(callable(getattr(resource, method, None)) for method in ("close", "dispose")):
            raise TypeError("Managed resources must provide close() or dispose()")
        if any(item is resource for item in self._managed_resources):
            raise ValueError("Resource is already managed")
        self._managed_resources.append(resource)
        return resource

    def _close_managed_resources(self) -> None:
        errors = []
        for resource in reversed(self._managed_resources):
            close = getattr(resource, "close", None) or getattr(resource, "dispose")
            try:
                close()
            except Exception as exc:
                errors.append(exc)
                logger.exception("Failed to close managed application resource")
        self._managed_resources.clear()
        if errors:
            raise RuntimeError(f"Failed to close {len(errors)} managed application resource(s)") from errors[0]

    @staticmethod
    def _python_paths() -> tuple[Path, ...]:
        # Inherit ordinary Python imports, including an application's local modules.
        # No repository scanning or source-path configuration is involved.
        return tuple(dict.fromkeys(Path(p).resolve() for p in sys.path))

    def _register(self, function: Callable, *, name: str | None = None,
                  read_only: bool = False, limited: bool = False, mode: str = "direct") -> None:
        tool_name = name or function.__name__
        if tool_name in self._names:
            raise ValueError(f"Duplicate or reserved tool name: {tool_name}")

        @functools.wraps(function)
        async def invoke(*args, **kwargs):
            trace = current_run.get()
            admitted = False
            result = None
            try:
                if limited:
                    if self._active >= self.max_concurrent_calls:
                        trace.status = "rejected"
                        emit_event(trace, "request_rejected", reason="server_busy")
                        raise RuntimeError("Server busy; retry later")
                    self._active += 1
                    admitted = True
                if inspect.iscoroutinefunction(function):
                    result = await function(*args, **kwargs)
                else:
                    # Artifact operations are bounded; avoid blocking the event loop on disk I/O.
                    import anyio
                    result = await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs))
                if mode == "coding_agent" and isinstance(result, dict):
                    trace.status = trace.status or result.get("status")
                    trace.task_type = result.get("task_type")
                return result
            finally:
                if admitted:
                    self._active -= 1

        signature = inspect.signature(function, eval_str=True)
        # FastMCP cannot infer structured output for a bare `dict` annotation.
        if signature.return_annotation is dict:
            signature = signature.replace(return_annotation=dict[str, Any])
        invoke.__signature__ = signature
        self.mcp.add_tool(invoke, name=tool_name, annotations=ToolAnnotations(readOnlyHint=read_only))
        self._names.add(tool_name)
        self._modes[tool_name] = mode

    def expose(self, function: Callable, *, name: str | None = None,
               read_only: bool = False, timeout_seconds: int = 60,
               execution: str = "isolated", category: str | None = None) -> Callable:
        """Expose a typed function or service method to MCP and smolagents.

        Functions should return JSON-compatible values (or Pydantic models).
        The same callable, name, documentation and schema are used by both MCP
        and CodeAgent. The default isolated mode starts a fresh process per call.
        Use execution="in_process" for functions that should share app resources.
        category groups tools for the coding agent; "analytics/pricing" is a
        subcategory of "analytics".
        """
        self._check_timeout(timeout_seconds)
        if execution not in {"isolated", "in_process"}:
            raise ValueError("execution must be 'isolated' or 'in_process'")
        if not (inspect.isfunction(function) or inspect.ismethod(function)):
            raise ValueError("Expose a Python function or bound service method")
        module = function.__module__
        tool_name = name or function.__name__
        if not tool_name.isidentifier() or keyword.iskeyword(tool_name):
            raise ValueError("Tool name must be a valid Python identifier")
        if tool_name in HELPER_NAMES:
            raise ValueError(f"Reserved agent tool name: {tool_name}")
        if category is None:
            category = GENERAL
        elif self.categories is not None and category not in self.categories:
            raise ValueError(f"Unknown category {category!r}; declared: {', '.join(self.categories)}")
        import_target = None
        if execution == "isolated":
            if (not inspect.isfunction(function) or function.__qualname__ != function.__name__
                    or function.__module__ == "__main__"):
                raise ValueError("Isolated functions must be importable top-level functions")
            if getattr(importlib.import_module(module), function.__name__, None) is not function:
                raise ValueError("Function must be importable by its original name")
            import_target = f"{module}:{function.__name__}"
        signature = inspect.signature(function, eval_str=True)
        if any(p.kind in {p.POSITIONAL_ONLY, p.VAR_POSITIONAL, p.VAR_KEYWORD} for p in signature.parameters.values()):
            raise ValueError("MCP functions need named parameters; wrap positional-only or variadic functions")
        if any(p.annotation is inspect.Parameter.empty for p in signature.parameters.values()) or signature.return_annotation is inspect.Signature.empty:
            raise ValueError("Exposed functions require parameter and return type hints")

        @functools.wraps(function)
        async def invoke(**kwargs):
            with operation("function.call", **{"code.function.name": tool_name}):
                trace = current_run.get()
                call_id = trace.request_id
                started = time.monotonic()
                status, error_type = "failed", None
                emit_event(trace, "function_call_started", function=tool_name, call_id=call_id)
                try:
                    if execution == "in_process":
                        if inspect.iscoroutinefunction(function):
                            result = await asyncio.wait_for(function(**kwargs), timeout=timeout_seconds)
                        else:
                            import anyio
                            result = await anyio.to_thread.run_sync(
                                functools.partial(function, **kwargs), abandon_on_cancel=False,
                            )
                            if time.monotonic() - started > timeout_seconds:
                                raise TimeoutError("In-process function exceeded its timeout")
                        from pydantic_core import to_jsonable_python
                        result = to_jsonable_python(result)
                    else:
                        result = await call_function(
                            import_target, kwargs,
                            python_paths=self._python_paths(),
                            log_path=self.artifacts.root / "function_logs" / f"{call_id}.log",
                            timeout_seconds=timeout_seconds,
                        )
                    status = "success"
                    return result
                except asyncio.CancelledError:
                    status = "cancelled"
                    raise
                except Exception as exc:
                    error_type = type(exc).__name__
                    if isinstance(exc, TimeoutError):
                        status = trace.status = "timed_out"
                    # Do not return library tracebacks, secrets or filesystem paths to clients.
                    raise RuntimeError(f"Tool execution failed; server call ID: {call_id}") from None
                finally:
                    set_outcome(status)
                    emit_event(trace, "function_call_finished", function=tool_name, call_id=call_id,
                               status=status, error_type=error_type,
                               duration_ms=round((time.monotonic() - started) * 1000))

        invoke.__signature__ = signature
        self._register(invoke, name=name, read_only=read_only, limited=True)
        from mcp.server.fastmcp.utilities.func_metadata import func_metadata
        metadata = func_metadata(function)
        self._functions.append({
            "name": tool_name, "target": import_target, "category": category,
            "description": inspect.getdoc(function) or f"Call {tool_name}.",
            "input_schema": metadata.arg_model.model_json_schema(),
            "returns": _return_type(function),
            "timeout_seconds": timeout_seconds,
            "execution": execution,
        })
        if execution == "in_process":
            self._server_functions[tool_name] = (function, metadata, timeout_seconds)
        return function

    def run(self, transport: str = "stdio") -> None:
        """Run the server; the default stdio transport needs no network listener."""
        if transport == "stdio" and sys.stdin.isatty():
            print(
                "Starting MCP server over stdio. Waiting for an MCP client.\n"
                "This terminal accepts MCP JSON-RPC messages, not chat or blank lines.\n"
                "Let your MCP client launch this server; see the README client configuration.",
                file=sys.stderr,
                flush=True,
            )
        if not any(isinstance(handler, logging.StreamHandler) for handler in logger.handlers):
            handler = logging.StreamHandler()  # stderr; stdout belongs to MCP
            handler.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        try:
            self.tasks.keep_ready(self._python_paths(), self.agent_imports)
            self.mcp.run(transport=transport)
        finally:
            self.tasks.close()
            try:
                self._close_managed_resources()
            finally:
                flush_progress_logs()
                flush_telemetry()
