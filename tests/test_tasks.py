"""Coding tasks run beside the server: non-blocking, collectable and killable."""
import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from quant_mcp.framework import MCPFramework

ANSWER = 'final_answer({"task_type":"analysis", "summary":"Done", "metrics":{"value":value}})'


@pytest.fixture
def app(tmp_path, monkeypatch, worker_model):
    (tmp_path / "task_office.py").write_text('''import time
from pathlib import Path

def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b

def linger(marker: str, seconds: int = 4) -> str:
    """Record that the function started, then that it survived."""
    Path(marker + ".started").touch()
    time.sleep(seconds)
    Path(marker).touch()
    return "done"
''')
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("task_office", None)
    import task_office

    framework = MCPFramework("office", artifacts_dir=tmp_path / "artifacts",
                             max_concurrent_calls=1, max_concurrent_tasks=1)
    framework.expose(task_office.add)
    framework.expose(task_office.linger)
    yield framework
    sys.modules.pop("task_office", None)


async def call(app, tool, **arguments):
    return (await app.mcp.call_tool(tool, arguments))[1]


async def until(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition was not reached"
        await asyncio.sleep(0.05)


def test_busy_task_does_not_block_direct_tools_and_is_collected_by_id(app, worker_model):
    # CPU-bound agent code: in the server process this would compete for the GIL.
    worker_model(["total = 0\nfor i in range(400000):\n    total += i\nvalue = add(a=1, b=2)\n" + ANSWER])

    async def exercise():
        started = await call(app, "run_coding_task", prompt="Burn CPU", wait_seconds=0)
        assert started["status"] == "running"
        task_id = started["task_id"]
        # The single direct-call slot is still free while the only task slot is used.
        assert await call(app, "add", a=2, b=3) == {"result": 5}
        assert (await call(app, "get_task_result", task_id=task_id))["status"] == "running"
        with pytest.raises(Exception, match="busy"):
            await call(app, "run_coding_task", prompt="Second")
        result = await call(app, "get_task_result", task_id=task_id, wait_seconds=30)
        assert result["status"] == "success", result
        assert result["metrics"] == {"value": 3}
        # Finished tasks release the slot and stay readable from disk.
        assert app.tasks.status(task_id) is None
        assert (await call(app, "get_task_result", task_id=task_id))["metrics"] == {"value": 3}

    asyncio.run(exercise())


def test_cancel_task_also_stops_its_running_function(app, worker_model, tmp_path):
    marker = tmp_path / "survived"
    worker_model([f"linger(marker={str(marker)!r})"])

    async def exercise():
        started = await call(app, "run_coding_task", prompt="Wait", wait_seconds=0)
        await until(Path(str(marker) + ".started").exists)
        assert (await call(app, "cancel_task", task_id=started["task_id"]))["status"] == "cancelling"
        result = await call(app, "get_task_result", task_id=started["task_id"], wait_seconds=10)
        assert result["status"] == "cancelled"
        assert not app.tasks.busy
        await asyncio.sleep(4.5)
        assert not marker.exists(), "function outlived its cancelled task"
        with pytest.raises(Exception, match="not running"):
            await call(app, "cancel_task", task_id=started["task_id"])

    asyncio.run(exercise())


def test_task_deadline_stops_code_that_never_yields(app, worker_model, tmp_path):
    marker = tmp_path / "survived"
    worker_model([f"linger(marker={str(marker)!r}, seconds=8)"])

    async def exercise():
        result = await call(app, "run_coding_task", prompt="Wait", timeout_seconds=5)
        assert Path(str(marker) + ".started").exists(), "function must start before the deadline"
        assert result["status"] == "failed" and "timed out after 5 seconds" in result["summary"]
        assert not app.tasks.busy
        await asyncio.sleep(8)
        assert not marker.exists(), "function outlived its task's deadline"

    asyncio.run(exercise())


def test_cancelled_request_stops_the_task_nobody_can_collect(app, worker_model, tmp_path):
    marker = tmp_path / "survived"
    worker_model([f"linger(marker={str(marker)!r})"])

    async def exercise():
        request = asyncio.create_task(call(app, "run_coding_task", prompt="Wait"))
        await until(Path(str(marker) + ".started").exists)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        await until(lambda: not app.tasks.busy)
        await asyncio.sleep(4.5)
        assert not marker.exists()

    asyncio.run(exercise())


def test_server_functions_validate_time_out_and_run_off_the_event_loop(app, worker_model):
    from pydantic import BaseModel

    class Trade(BaseModel):
        quantity: int

    release = threading.Event()
    seen = []

    class Desk:
        def book_value(self, trade: Trade, price: int = 7) -> dict:
            """Value one trade."""
            seen.append((type(trade), threading.current_thread() is threading.main_thread()))
            return {"value": trade.quantity * price}

        async def echo(self, value: int) -> int:
            """Return the input."""
            return value

        def stuck(self) -> int:
            """Wait for a slow database."""
            release.wait(10)
            return 1

    desk = Desk()
    app.expose(desk.book_value, execution="in_process")
    app.expose(desk.echo, execution="in_process")
    app.expose(desk.stuck, execution="in_process", timeout_seconds=1)
    worker_model([
        'book_value(trade={"quantity": "bad"})',
        "stuck()",
        'value = echo(value=book_value({"quantity": 6})["value"])\n' + ANSWER,
    ])

    async def exercise():
        try:
            result = await call(app, "run_coding_task", prompt="Value a trade", wait_seconds=40)
        finally:
            release.set()
        assert result["metrics"] == {"value": 42}, result
        calls = json.loads((Path(result["task_dir"]) / "function_calls.json").read_text())
        assert [c["status"] for c in calls] == ["failed", "timed_out", "success", "success"]
        assert seen == [(Trade, False)]

    asyncio.run(exercise())


def test_killed_server_leaves_no_worker_or_function_behind(app, worker_model, tmp_path):
    marker = tmp_path / "survived"
    worker_model([f"linger(marker={str(marker)!r})"])
    script = tmp_path / "server_probe.py"
    script.write_text(f'''import asyncio
from task_office import linger
from quant_mcp.framework import MCPFramework
app = MCPFramework("probe", artifacts_dir={str(tmp_path / "probe")!r})
app.expose(linger)
asyncio.run(app.mcp.call_tool("run_coding_task", {{"prompt": "Wait"}}))
''')
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(tmp_path), str(Path(__file__).resolve().parents[1] / "src")]))
    server = subprocess.Popen([sys.executable, str(script)], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        asyncio.run(until(Path(str(marker) + ".started").exists))
        events = (tmp_path / "probe/events.jsonl").read_text().splitlines()
        worker = next(e["worker_pid"] for e in map(json.loads, events) if e["event"] == "task_worker_started")
    finally:
        server.send_signal(signal.SIGKILL)
        server.wait()
    time.sleep(4.5)
    assert not marker.exists(), "function outlived the server"
    # An orphan may remain a zombie in containers without an init process.
    status = Path(f"/proc/{worker}/status")
    if sys.platform == "linux" and status.exists():
        assert "State:\tZ" in status.read_text()
