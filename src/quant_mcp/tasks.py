"""Track coding tasks that outlive the MCP request which started them."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Awaitable, Callable

from quant_mcp.progress import RunContext, current_run, new_task_id
from quant_mcp.task_process import run_task_process, task_failure


@dataclass
class _Job:
    trace: RunContext
    started: float
    task: asyncio.Task


class CodingTasks:
    """Active jobs only; finished results are read back from the artifact store."""

    def __init__(self, artifacts_root: Path, max_active: int):
        self.root = artifacts_root
        self.max_active = max_active
        self._jobs: dict[str, _Job] = {}

    @property
    def busy(self) -> bool:
        return len(self._jobs) >= self.max_active

    def start(self, request: RunContext, prompt: str, timeout_seconds: int, *,
              functions: list[dict], python_paths: tuple[Path, ...],
              call: Callable[[str, dict], Awaitable[bytes]], catalog: dict) -> str:
        task_id = request.task_id = new_task_id()
        # The job keeps its own context: the request may finish long before it.
        trace = replace(request)

        async def run():
            current_run.set(trace)
            try:
                return await run_task_process(
                    prompt, timeout_seconds, artifacts_dir=self.root, functions=functions,
                    python_paths=python_paths, call=call, catalog=catalog)
            except asyncio.CancelledError:
                trace.status = "cancelled"
                return task_failure("Task cancelled by the caller.", trace)

        task = asyncio.create_task(run(), name=task_id)
        self._jobs[task_id] = _Job(trace, time.monotonic(), task)

        def finished(done: asyncio.Task):
            self._jobs.pop(task_id, None)
            if not done.cancelled():
                done.exception()  # Mark retrieved when no request is waiting.

        task.add_done_callback(finished)
        return task_id

    def status(self, task_id: str) -> dict | None:
        job = self._jobs.get(task_id)
        if job is None:
            return None
        return {
            "request_id": job.trace.request_id, "task_id": task_id,
            "task_dir": str(self.root / task_id), "status": "running",
            "elapsed_seconds": round(time.monotonic() - job.started, 1),
            "summary": "Still running. Call get_task_result with this task_id and "
                       "wait_seconds to wait for it, or cancel_task to stop it.",
        }

    async def wait(self, task_id: str, seconds: float) -> dict | None:
        """Return the result, or None when it is unfinished or no longer tracked."""
        job = self._jobs.get(task_id)
        if job is None:
            return None
        await asyncio.wait({job.task}, timeout=seconds)
        return job.task.result() if job.task.done() and not job.task.cancelled() else None

    def cancel(self, task_id: str) -> bool:
        job = self._jobs.get(task_id)
        return job is not None and job.task.cancel()
