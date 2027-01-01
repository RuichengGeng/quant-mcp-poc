import asyncio
import importlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

from quant_mcp.framework import MCPFramework


@pytest.fixture
def library(tmp_path, monkeypatch):
    (tmp_path / "code_fixture.py").write_text('''
import os, subprocess, sys, time
from pathlib import Path
from pydantic import BaseModel

class Position(BaseModel):
    quantity: float
    price: float

def add(a: float, b: float = 1.0) -> float:
    """Add."""
    print("library noise", flush=True)
    os.write(1, b"native noise\\n")
    return a + b

def value(position: Position) -> dict:
    """Value."""
    return {"value": position.quantity * position.price}

async def worker_pid() -> int:
    """Process ID."""
    return os.getpid()

def fail() -> str:
    """Fail."""
    raise ValueError("private details")

def crash() -> str:
    """Kill the worker."""
    os._exit(3)

def stall(seconds: float) -> str:
    """Wait."""
    time.sleep(seconds)
    return "late"

def descendant(filename: str) -> str:
    """Leave a child running and wait."""
    subprocess.Popen([sys.executable, "-S", "-c",
        "import time; from pathlib import Path; time.sleep(3); Path(" + repr(filename) + ").touch()"])
    Path(filename + ".ready").touch()
    time.sleep(60)
    return "done"
''')
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("code_fixture", None)
    yield importlib.import_module("code_fixture")
    sys.modules.pop("code_fixture", None)


@pytest.fixture(params=["local", "docker"])
def app(tmp_path, library, request):
    if request.param == "docker":
        request.getfixturevalue("docker")
    app = MCPFramework("code", artifacts_dir=tmp_path / "artifacts")
    for name in ("add", "value", "worker_pid", "fail", "crash", "descendant"):
        app.expose(getattr(library, name))
    app.expose(library.stall, timeout_seconds=1)
    app.enable_code(sandbox=request.param, max_calls=20)
    return app


def run(app, code, **options):
    _, result = asyncio.run(app.mcp.call_tool("run_code", {"code": code, **options}))
    return result


def test_composes_functions_and_saves_the_run(app):
    result = run(app, '''
print("working")
rows = [add(n, b=10) for n in range(3)]
total = value({"quantity": 2, "price": 3.5})["value"]
write_artifact("rows.csv", "x\\n" + "\\n".join(map(str, rows)))
write_artifact("raw.bin", b"\\x00\\xff")
{"rows": rows, "total": total}
''')
    assert result["status"] == "success", result
    assert result["result"] == {"rows": [10, 11, 12], "total": 7}
    assert result["stdout"] == "working\n" and result["error"] is None
    assert result["calls"] == {"total": 4, "failed": 0, "by_function": {"add": 3, "value": 1}}
    store, task = app.artifacts, result["task_id"]
    assert [a["path"] for a in result["artifacts"]] == ["outputs/rows.csv", "outputs/raw.bin"]
    assert store.read(task, "outputs/raw.bin", encoding="base64")["content"] == "AP8="
    assert store.result(task)["result"] == result["result"]
    assert "rows = [add" in store.read(task, "code.py")["content"]
    assert len(json.loads(store.read(task, "function_calls.json")["content"])) == 4
    assert "native noise" in store.read(task, "function_worker.log")["content"]
    events = [json.loads(line)["event"] for line in store.read(task, "events.jsonl")["content"].splitlines()]
    assert events[0] == "code_started" and "code_finished" in events
    assert events.count("function_call_finished") == 4


@pytest.mark.parametrize("code, expected", [
    ("result = 5", 5), ("result = 5\nprint('x')", 5), ("1 + 1", 2), ("x = 1", None),
    ("from dataclasses import dataclass\n@dataclass\nclass A:\n    x: int = 1\nA().x", 1),
    ("def f(n):\n    return 1 if n < 2 else n * f(n - 1)\n[f(n) for n in {4}]", [24]),
])
def test_result_conventions(app, code, expected):
    result = run(app, code)
    assert result["status"] == "success" and result["result"] == expected


def test_worker_is_warm_within_a_run_only(app):
    first = run(app, "[worker_pid(), worker_pid()]")["result"]
    second = run(app, "worker_pid()")["result"]
    assert first[0] == first[1] and second != first[0] and os.getpid() not in first


@pytest.mark.parametrize("code, message", [
    ("x = 1\nraise ValueError('bad input')", 'line 2, in <module>\n    raise ValueError'),
    ("x = (", "SyntaxError"), ("import sys; sys.exit(0)", "SystemExit"),
    ("object()", "object is not JSON serializable"), ("float('nan')", "not JSON compliant"),
    ("'x' * 200_000", "save it with write_artifact"),
    ("'\\ud800'", "not valid JSON"), ("raise ValueError('\\ud800')", "ValueError"),
])
def test_code_errors_are_reported_for_repair(app, code, message):
    result = run(app, code)
    assert result["status"] == "failed" and result["result"] is None
    assert message in result["error"], result["error"]
    assert "runner.py" not in result["error"]


def test_function_errors_are_catchable_and_hide_library_details(app):
    result = run(app, '''
messages = []
for call in (lambda: fail(), lambda: crash(), lambda: stall(30),
             lambda: add("x"), lambda: add(1, c=2), lambda: value({"quantity": 1})):
    try:
        call()
    except ToolError as exc:
        messages.append(str(exc))
messages + [add(1)]
''')
    assert result["status"] == "success", result
    failed, crashed, stalled, invalid, unknown, nested, recovered = result["result"]
    assert "private details" not in json.dumps(result)
    assert "server call ID" in failed and "server call ID" in crashed
    assert "timed out after 1 seconds" in stalled
    assert "a: Input should be a valid number" in invalid
    assert "unexpected keyword argument 'c'" in unknown and "position.price: Field required" in nested
    assert recovered == 2  # not a late reply from the stalled worker
    assert result["calls"]["failed"] == 6
    log = app.artifacts.read(result["task_id"], "function_worker.log")["content"]
    assert "private details" in log


def test_call_budget_counts_failed_attempts(app):
    result = run(app, '''
for _ in range(20):
    try: add("bad")
    except ToolError: pass
add(1)
''')
    assert result["status"] == "failed" and "budget of 20 exhausted" in result["error"]
    assert result["calls"]["total"] == 20


def test_artifacts_are_confined_and_limited(app, tmp_path):
    result = run(app, f'''
errors = []
for name, content in [("../x", "a"), ({str(tmp_path / "escape")!r}, "a"), ("big", "x" * 1_100_000), ("a", 5), ("\\udc80", "a")]:
    try: write_artifact(name, content)
    except ToolError as exc: errors.append(str(exc))
errors
''')
    assert result["status"] == "success" and len(result["result"]) == 5
    assert result["artifacts"] == [] and not (tmp_path / "escape").exists()


# Find the runner's private protocol stream and write directly to it.
FORGE = '''
import gc, io, json
out = next(o for o in gc.get_objects() if isinstance(o, io.BufferedWriter) and o.name > 2)
back = next(o for o in gc.get_objects() if isinstance(o, io.BufferedReader) and isinstance(o.name, int) and o.name > 2)
def forge(data):
    out.write(data + b"\\n"); out.flush()
'''


@pytest.mark.parametrize("data", [
    b"not json", b"[]", b"{}", b'{"type": "shutdown"}', b'{"type": ["call"]}', b"[" * 100_000,
    b"x" * (9 * 1024 * 1024),
], ids=["text", "list", "empty", "unknown", "unhashable", "nested", "oversized"])
def test_forged_protocol_messages_fail_the_run(app, data):
    literal = repr(data) if len(data) < 100 else f"{data[:1]!r} * {len(data)}"
    result = run(app, FORGE + f"forge({literal})\nimport time; time.sleep(30)", timeout_seconds=20)
    assert result["status"] == "failed"
    assert "corrupted" in result["error"] or "larger than" in result["error"]


def test_forged_calls_cannot_reach_unregistered_functions(app):
    result = run(app, FORGE + '''
replies = []
for message in [
    {"type": "call", "tool": "os:getcwd", "args": [], "kwargs": {}},
    {"type": "call", "tool": ["add"], "args": [], "kwargs": {}},
    {"type": "call", "tool": "add", "target": "os:getcwd", "args": {}, "kwargs": []},
]:
    forge(json.dumps(message).encode())
    replies.append(json.loads(back.readline()))
replies
''')
    assert result["status"] == "success", result
    assert [r["ok"] for r in result["result"]] == [False] * 3


def test_exit_without_a_result_is_a_failure(app):
    assert "exited before finishing" in run(app, "import os; os._exit(0)")["error"]


def test_output_is_bounded_and_environment_is_not_inherited(app, monkeypatch):
    monkeypatch.setenv("DATABASE_PASSWORD", "secret")
    result = run(app, "import os\nprint('x' * 3_000_000)\n'DATABASE_PASSWORD' in os.environ")
    assert result["status"] == "success" and result["result"] is False
    assert len(result["stdout"]) == 64 * 1024 and result["stdout_truncated"]


def test_deadline_stops_code_worker_and_descendants(app, library, tmp_path):
    started = time.monotonic()
    result = run(app, "print('before')\nwhile True: pass", timeout_seconds=1)
    assert result["status"] == "timed_out" and result["stdout"] == "before\n"
    marker = tmp_path / "descendant"
    result = run(app, f"descendant({str(marker)!r})", timeout_seconds=3)
    assert result["status"] == "timed_out" and result["calls"]["failed"] == 1
    assert Path(f"{marker}.ready").exists()
    assert time.monotonic() - started < 15
    time.sleep(3.5)
    assert not marker.exists()


def test_cancellation_is_recorded_and_releases_the_slot(app):
    async def scenario():
        import anyio
        with anyio.move_on_after(2):  # MCP cancels requests through an anyio scope
            await app.mcp.call_tool("run_code", {"code": "while True: pass"})
        assert app._active == 0
    asyncio.run(scenario())
    task = app.artifacts.list_tasks()[0]["task_id"]
    assert app.artifacts.result(task)["status"] == "cancelled"


def test_in_process_service_is_shared_and_validated(tmp_path):
    class Service:
        def __init__(self): self.seen = []
        def close(self): pass
        def record(self, quantity: int) -> int:
            """Record."""
            self.seen.append(quantity)
            return len(self.seen)
        async def count(self) -> int:
            """Count."""
            return len(self.seen)

    service = Service()
    app = MCPFramework("service", artifacts_dir=tmp_path / "artifacts")
    app.enable_code(sandbox="local")  # functions exposed afterwards are available too
    app.expose(service.record, execution="in_process")
    app.expose(service.count, execution="in_process")
    assert run(app, "record('7'); record(8); count()")["result"] == 2
    assert service.seen == [7, 8]


def test_run_code_is_opt_in_and_validates_settings(tmp_path):
    app = MCPFramework("off", artifacts_dir=tmp_path / "artifacts")
    assert "run_code" not in {t.name for t in asyncio.run(app.mcp.list_tools())}
    with pytest.raises(ValueError, match="sandbox"):
        app.enable_code(sandbox="podman")
    with pytest.raises(ValueError, match="max_calls"):
        app.enable_code(sandbox="local", max_calls=0)
    app.enable_code(sandbox="local")
    with pytest.raises(ValueError, match="Duplicate"):
        app.enable_code(sandbox="local")
    for arguments in ({"code": " "}, {"code": "1", "timeout_seconds": 301}, {"code": "#" * 300_000}):
        with pytest.raises(Exception, match="must|exceeds"):
            asyncio.run(app.mcp.call_tool("run_code", arguments))


def test_spans_connect_the_run_to_its_calls(app, otel_spans):
    run(app, "add(1)")
    spans = {span.name: span for span in otel_spans.get_finished_spans()}
    assert spans["function.call"].parent.span_id == spans["code.run"].context.span_id
    assert spans["code.run"].parent.span_id == spans["mcp.tool.call"].context.span_id


@pytest.mark.parametrize("options", [{"image": ""}, {"image": "--privileged"}, {"memory_mb": 1}, {"cpus": 0}])
def test_docker_settings_are_validated(options):
    from quant_mcp.code_execution.sandbox import DockerSandbox
    with pytest.raises(ValueError):
        DockerSandbox(**options)


def test_missing_docker_command_is_a_failed_run(tmp_path, monkeypatch):
    app = MCPFramework("no-docker", artifacts_dir=tmp_path / "artifacts")
    app.enable_code(sandbox="docker")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "could not start" in run(app, "1")["error"]
