"""Sandbox entry point: execute submitted code and proxy function calls to the broker.

Standard library only. This file is launched by path, so it must work in an
environment containing neither this framework nor the application's libraries.

Protocol: JSON lines on the original stdin/stdout. Printed output goes to stderr.
Nothing here is a security control; the broker treats every message as untrusted.
"""
import ast
import base64
import json
import linecache
import os
import sys
import threading
import traceback
import types

FILENAME = "<run_code>"


class ToolError(RuntimeError):
    """A registered function call was refused or failed."""


def _plain(value):
    """Convert common numeric/table/date objects without importing their libraries."""
    for method in ("model_dump", "to_dict", "tolist", "isoformat"):
        convert = getattr(value, method, None)
        if callable(convert) and not isinstance(value, type):
            return convert()
    if isinstance(value, (set, frozenset)):
        return list(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _execute(code, namespace):
    """Return the final expression's value, or the variable named `result`."""
    tree = ast.parse(code, FILENAME)
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(tree.body.pop().value)
    exec(compile(tree, FILENAME, "exec"), namespace)
    value = eval(compile(last, FILENAME, "eval"), namespace) if last else None
    return namespace.get("result") if value is None else value


def _describe(exc):
    """Format the error with only the submitted code's stack frames."""
    report = traceback.TracebackException.from_exception(exc)
    report.stack = traceback.StackSummary.from_list([f for f in report.stack if f.filename == FILENAME])
    report.__cause__ = report.__context__ = None
    return "".join(report.format()).strip()


def main():
    incoming = os.fdopen(os.dup(0), "rb")
    outgoing = os.fdopen(os.dup(1), "wb")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.dup2(2, 1)
    lock = threading.Lock()

    def send(message):
        outgoing.write(json.dumps(message, default=_plain).encode() + b"\n")
        outgoing.flush()

    def request(message):
        with lock:
            send(message)
            line = incoming.readline()
        if not line:
            raise ToolError("The server closed the connection")
        reply = json.loads(line)
        if not reply["ok"]:
            raise ToolError(reply["error"])
        return reply["value"]

    def stub(name):
        def call(*args, **kwargs):
            return request({"type": "call", "tool": name, "args": args, "kwargs": kwargs})
        call.__name__ = call.__qualname__ = name
        return call

    def write_artifact(filename, content, encoding="utf-8"):
        """Save a text, bytes or base64 report with this task (maximum 1 MiB)."""
        if isinstance(content, (bytes, bytearray)):
            content, encoding = base64.b64encode(content).decode("ascii"), "base64"
        return request({"type": "artifact", "filename": filename, "content": content, "encoding": encoding})

    start = json.loads(incoming.readline())
    module = types.ModuleType("__main__")
    module.__dict__.update({name: stub(name) for name in start["functions"]},
                           write_artifact=write_artifact, ToolError=ToolError)
    sys.modules["__main__"] = module
    linecache.cache[FILENAME] = (len(start["code"]), None, start["code"].splitlines(True), FILENAME)
    try:
        value = _execute(start["code"], module.__dict__)
        # Serialize here so an unsupported value is reported like any code error.
        value = json.loads(json.dumps(value, default=_plain, allow_nan=False))
        done = {"type": "done", "ok": True, "value": value}
    except BaseException as exc:  # includes SystemExit and KeyboardInterrupt
        done = {"type": "done", "ok": False, "error": _describe(exc)}
    sys.stdout.flush()
    sys.stderr.flush()
    with lock:
        send(done)


if __name__ == "__main__":
    main()
