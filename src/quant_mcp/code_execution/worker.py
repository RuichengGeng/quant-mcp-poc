"""A trusted function worker that stays warm for the calls of one code run."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import traceback

from pydantic_core import to_jsonable_python

from quant_mcp.progress import RunContext, current_run
from quant_mcp.tracing import configure_telemetry, extracted_context, flush_telemetry, operation, set_outcome

MAX_RESULT_BYTES = 1024 * 1024


async def _call(request: dict, tools: dict) -> dict:
    from mcp.server.fastmcp.tools import Tool

    target = request["target"]
    with extracted_context(request["otel_context"]):
        with operation("library.function", **{"code.function.name": target}) as span:
            span.set_attribute("quant_mcp.request_id", current_run.get().request_id)
            try:
                if target not in tools:
                    module, name = target.split(":", 1)
                    tools[target] = Tool.from_function(getattr(importlib.import_module(module), name))
                value = to_jsonable_python(await tools[target].run(request["arguments"]))
                if len(json.dumps(value)) > MAX_RESULT_BYTES:
                    raise ValueError("Function result exceeds 1 MiB")
                set_outcome("success")
                return {"ok": True, "value": value}
            except Exception as exc:
                traceback.print_exc()  # stderr is this run's private worker log
                span.set_attribute("error.type", type(exc).__name__)
                set_outcome("failed")
                return {"ok": False}


async def main() -> None:
    # Keep the protocol on private descriptors; library prints go to stderr.
    incoming = os.fdopen(os.dup(0), "rb")
    outgoing = os.fdopen(os.dup(1), "wb")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)
    run = RunContext.from_payload(json.loads(incoming.readline()))
    current_run.set(run)
    configure_telemetry(run.telemetry_setup)
    tools: dict = {}
    try:
        # Read in a thread so library-owned background tasks can keep running.
        while line := await asyncio.to_thread(incoming.readline):
            reply = await _call(json.loads(line), tools)
            outgoing.write(json.dumps(reply).encode() + b"\n")
            outgoing.flush()
    finally:
        flush_telemetry()


if __name__ == "__main__":
    asyncio.run(main())
