"""pandas values, reusable function processes and the saved-script lifecycle."""
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_mcp.agent.registered import run_registered_task
from quant_mcp.framework import MCPFramework
from quant_mcp.function_host import FunctionHost
from quant_mcp.scripts import load_scripts, parse_script
from quant_mcp.scripts_cli import main as scripts_cli
from quant_mcp.values import differences, plain
from test_framework import scripted_model

CODE = '''import pandas as pd

def run(desk: str, scale: float = 1.0) -> dict:
    rows = pd.DataFrame(get_rows(desk))
    return {"total": rows["pnl"].sum() * scale}
'''
SAVE = f'''total = pd.DataFrame(get_rows("oil"))["pnl"].sum()
print(save_script_draft(name="desk_total", category="risk", description="Total P&L of one desk.",
    code={CODE!r}, arguments={{"desk": "oil"}}, expected={{"total": total}}, not_for="VaR"))
'''
ANSWER = 'final_answer({"task_type":"analysis", "summary":"Done", "metrics":{"total":total}})'


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """An application folder with a server file, like a real project."""
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("SMOLAGENTS_PLANNING_INTERVAL", "0")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "desk_tools.py").write_text('''import os
import time

calls = 0

def get_rows(desk: str) -> list[dict]:
    """Daily P&L rows of a desk."""
    return [{"date": "2026-12-30", "pnl": 1.5}, {"date": "2026-12-31", "pnl": 2.5}]

def whoami() -> dict:
    """Identify the process."""
    global calls
    calls += 1
    print("call", calls, flush=True)
    return {"pid": os.getpid(), "calls": calls}

def misbehave(how: str) -> str:
    """Crash or hang."""
    if how == "hang":
        time.sleep(60)
    if how == "raise":
        raise ValueError("bad input")
    os._exit(3)
''')
    (tmp_path / "desk_server.py").write_text('''from pathlib import Path
from desk_tools import get_rows
from quant_mcp.framework import MCPFramework
ROOT = Path(__file__).resolve().parent
app = MCPFramework("desk", artifacts_dir=ROOT / "artifacts", scripts_dir=ROOT / "scripts")
app.expose(get_rows, category="risk")
''')
    yield tmp_path
    for name in ("desk_tools", "desk_server"):
        sys.modules.pop(name, None)


def run_task(desk, scripts, prompt="Total P&L of the oil desk", **options):
    import desk_server

    model = scripted_model(scripts)
    response = run_registered_task(
        prompt, desk_server.app._functions, desk / "artifacts", 30, model=model,
        scripts_dir=str(desk / "scripts"), agent_imports=["numpy", "pandas"], **options)
    return response, model


def cli(desk, *arguments):
    return scripts_cli([str(desk / "desk_server.py"), *arguments])


def test_plain_converts_dataframes_and_numpy():
    frame = pd.DataFrame({"day": pd.to_datetime(["2026-01-02", None]), "n": np.array([1, 2]), "x": [0.5, 1.5]})
    assert plain(frame) == [{"day": "2026-01-02", "n": 1, "x": 0.5}, {"day": None, "n": 2, "x": 1.5}]
    grouped = pd.DataFrame({"desk": ["a", "a"], "v": [1, 2]}).groupby("desk").sum()
    assert plain(grouped) == [{"desk": "a", "v": 3}]
    assert plain({np.int64(1): grouped["v"], ("a", 2): (np.float64(1), np.array([[1, 2]]))}) == {
        1: {"a": 3}, "a/2": [1.0, [[1, 2]]]}
    assert plain([date(2026, 1, 2), pd.Timestamp("2026-01-02 10:00"), np.datetime64("2026-01-02")]) == [
        "2026-01-02", "2026-01-02T10:00:00", "2026-01-02"]
    json.dumps(plain({"bool": np.bool_(True), "index": pd.Index([1])}))


def test_differences_tolerate_rounding_only():
    assert differences({"a": [1.0, None, "x"]}, {"a": [1 + 1e-9, None, "x"]}) == []
    assert differences({"a": 1, "b": 2}, {"a": 1.01}) == [
        "result.b is missing", "result.a is 1.01 instead of 1"]
    assert differences([1], [1, 2]) and differences(True, 1) and differences("1", 1)


def test_function_process_is_reused_and_recovers(desk, tmp_path):
    host = FunctionHost((desk,))

    def call(name, timeout=10, **arguments):
        return host.call(f"desk_tools:{name}", arguments, log_path=tmp_path / f"{name}.log", timeout_seconds=timeout)

    try:
        first, second = call("whoami"), call("whoami")
        assert first["pid"] == second["pid"] and second["calls"] == 2
        assert (tmp_path / "whoami.log").read_text().split("\n")[-3:-1] == ["call 1", "call 2"]
        with pytest.raises(RuntimeError, match="bad input"):
            call("misbehave", how="raise")
        assert call("whoami")["pid"] == first["pid"]
        with pytest.raises(TimeoutError, match="1 second"):
            call("misbehave", timeout=1, how="hang")
        with pytest.raises(RuntimeError, match="ended unexpectedly"):
            call("misbehave", how="exit")
        last = call("whoami")
        assert last["calls"] == 1 and last["pid"] != first["pid"]
    finally:
        host.close()
    with pytest.raises(ProcessLookupError):
        os.kill(last["pid"], 0)


def test_agent_cleans_data_with_pandas(desk):
    response, _ = run_task(desk, [
        "import numpy as np\nimport pandas as pd\n"
        'rows = pd.DataFrame(get_rows(desk=np.array(["oil"])[0]))\nrows["date"] = pd.to_datetime(rows["date"])\n'
        'weekly = rows.set_index("date").resample("W")["pnl"].sum()\n'
        'final_answer({"task_type":"analysis", "summary":"Done", "metrics":{"weekly":weekly, '
        '"rows":rows, "norm":np.linalg.norm([3, 4])}})'])
    assert response["status"] == "success", response
    assert response["metrics"] == {"weekly": {"2027-01-03": 4.0}, "norm": 5.0, "rows": [
        {"date": "2026-12-30", "pnl": 1.5}, {"date": "2026-12-31", "pnl": 2.5}]}


def test_draft_is_approved_then_reused(desk, capsys):
    response, model = run_task(desk, [
        "import pandas as pd\n" + SAVE.replace('"total": total}', '"total": total + 1}'),
        "total = 4.0\n" + ANSWER,  # Skipping the draft is rejected.
        SAVE + ANSWER,
    ], save_script=True)
    assert response["status"] == "success", response
    assert "does not return the expected result" in model.requests[1] and "save_script_draft successfully" in model.requests[2]
    assert [a["name"] for a in response["artifacts"]] == ["scripts/desk_total.py", "scripts/desk_total.case.json"]

    # A draft is not offered to other tasks until a person approves it.
    _, model = run_task(desk, ["total = 1\n" + ANSWER.replace("analysis", "unsupported").replace('"total":total', "")])
    assert "desk_total" not in model.requests[0]
    assert cli(desk, "approve", "desk_total") == 0
    approved = desk / "scripts/risk/desk_total.py"
    assert approved.exists() and "not_for: VaR" in approved.read_text()
    assert cli(desk, "approve", "desk_total") == 1  # Never overwritten by accident.
    assert cli(desk, "list") == 0
    output = capsys.readouterr()
    assert "--replace" in output.err and "approved  desk_total [risk]" in output.out

    response, model = run_task(desk, ['total = desk_total("oil", scale=10)["total"]\n' + ANSWER])
    assert response["status"] == "success", response
    assert response["metrics"] == {"total": 40.0} and response["scripts_used"] == ["desk_total"]
    assert "desk_total(desk: string, scale: number = 1.0) [risk]: Total P&L" in model.requests[0]
    assert "Closest to this request by keywords: desk_total" in model.requests[0]


def approve_directly(desk):
    path = desk / "scripts/risk/desk_total.py"
    path.parent.mkdir()
    path.write_text('"""\ncategory: risk\ndescription: Total.\n"""\n' + CODE)
    assert cli(desk, "record", "desk_total", '{"desk": "oil"}') == 0
    return path


def test_outdated_scripts_are_withheld_until_tested_again(desk):
    import desk_server

    path = approve_directly(desk)
    functions = desk_server.app._functions

    def state(functions=functions):
        offered, withheld = load_scripts(desk / "scripts", functions)
        return withheld.get("desk_total", "offered" if offered else None)

    assert state() == "offered"
    assert "no longer registered" in state([])
    changed = json.loads(json.dumps(functions))
    changed[0]["input_schema"]["properties"]["book"] = {"type": "string"}
    assert "arguments of its tool get_rows changed" in state(changed)

    original = path.read_text()
    path.write_text(original.replace("* scale", "* scale + 1"))
    assert "edited" in state()
    assert cli(desk, "test") == 1
    assert "failed" in state()
    path.write_text(original)
    assert cli(desk, "test") == 0
    assert state() == "offered"
    path.write_text("def broken(")
    assert "SyntaxError" in state()


@pytest.mark.parametrize("source, message", [
    ("def run(a: int): pass", "category and a description"),
    ('"""\ncategory: risk\ndescription: x\nowner: me\n"""\ndef run(): pass', "must be one of"),
    ('"""\ncategory: ../etc\ndescription: x\n"""\ndef run(): pass', "lowercase"),
    ('"""\ncategory: risk\ndescription: x\n"""\ndef other(): pass', "named run"),
    ('"""\ncategory: risk\ndescription: x\n"""\ndef run(a): pass', "needs a type"),
])
def test_script_format_errors_are_explained(source, message):
    with pytest.raises(ValueError, match=message):
        parse_script("example", source)


def test_save_script_reaches_the_worker_through_mcp(desk, worker_model):
    import desk_server

    worker_model(["import pandas as pd\n" + SAVE + ANSWER])

    async def exercise():
        call = desk_server.app.mcp.call_tool
        result = (await call("run_coding_task", {"prompt": "Total", "save_script": True}))[1]
        assert result["status"] == "success", result
        source = (await call("read_artifact", {"task_id": result["task_id"],
                                               "filename": "outputs/scripts/desk_total.py"}))[1]
        assert "def run(desk: str" in source["content"]

    asyncio.run(exercise())


def test_server_rejects_missing_setup(tmp_path):
    with pytest.raises(ValueError, match="scripts_dir does not exist"):
        MCPFramework("x", artifacts_dir=tmp_path, scripts_dir=tmp_path / "typo")
    with pytest.raises(ValueError, match="not installed: no_such_package"):
        MCPFramework("x", artifacts_dir=tmp_path, agent_imports=("no_such_package",))


def test_custom_model_factory_is_used_and_checked_at_startup(desk, monkeypatch):
    (desk / "desk_model.py").write_text('''from smolagents.models import ChatMessage, Model

class Custom(Model):
    def __init__(self, timeout):
        super().__init__(model_id="custom")
        self.timeout = timeout
    def generate(self, messages, **kwargs):
        return ChatMessage(role="assistant", content=f"""<code>
final_answer({{"task_type": "no_action", "summary": "timeout {self.timeout}"}})
</code>""")
''')
    app = MCPFramework("x", artifacts_dir=desk / "artifacts", model_factory="desk_model:Custom")
    result = asyncio.run(app.mcp.call_tool("run_coding_task", {"prompt": "Hi", "timeout_seconds": 20}))[1]
    assert result["summary"] in ("timeout 19", "timeout 20")
    with pytest.raises(ValueError, match="module:function"):
        MCPFramework("x", artifacts_dir=desk, model_factory="desk_model")
