import subprocess
import sys
import time

import pytest

from quant_mcp.interpreter import Interpreter


def run(code, **functions):
    interpreter = Interpreter(["numpy"], functions, timeout_seconds=5)
    interpreter.send_tools({})
    return interpreter(code).output


@pytest.mark.parametrize("code, expected", [
    ("row = {'a': 1}\n{**row, 'b': 2}", {"a": 1, "b": 2}),
    ("row = {'a': 1, 'b': 1}\n{'b': 3, **row, 'a': 9}", {"b": 1, "a": 9}),
    ("{**{'a': {**{'x': 1}, 'y': 2}}}", {"a": {"x": 1, "y": 2}}),
    ("[{**r, 't': t} for t, r in [('A', {'p': 1})]]", [{"p": 1, "t": "A"}]),
    ("t = {'a': {'rows': [1, 2]}}\nsum(x for r in t.values() for x in r['rows'])", 3),
    ("next(x for r in [[], [4]] for x in r)", 4),
    ("float(np.sqrt(4)) + math.floor(1.5)", 3.0),
    ("from __future__ import annotations\nfrom typing import Any\ndef f(x: Any) -> dict[str, Any]:\n    return x\nf(1)", 1),
    ("import json, calendar\njson.dumps(calendar.monthrange(2027, 2)[1])", "28"),
    ("repr('a') + format(1.5, '.2f')", "'a'1.50"),
    ("import numpy as np\nfloat(np.linalg.norm([3, 4]))", 5.0),
])
def test_common_python_works(code, expected):
    assert run(code) == expected


def test_dict_unpacking_keeps_evaluation_order():
    seen = []
    run("{'a': f(1), **g(2), 'b': f(3)}", f=lambda n: seen.append(n), g=lambda n: seen.append(n) or {})
    assert seen == [1, 2, 3]


def test_restrictions_and_syntax_errors_are_unchanged():
    with pytest.raises(Exception, match="not allowed"):
        run("import os")
    with pytest.raises(Exception, match="(?i)syntax|parsing"):
        run("x = (")


@pytest.mark.parametrize("code", [
    "total_pnl = 5\ntotal_pln", "def f():\n    var_start = 1\n    return var_star\nf()",
    "[rate for rates in [1]]", "p = [1]\npd.DataFrame(p)",
])
def test_undefined_name_is_an_error_not_a_similar_variable(code):
    with pytest.raises(Exception, match="is not defined"):
        run(code)


def test_framework_import_does_not_load_smolagents():
    """Every server and function worker imports the framework, so this keeps them fast."""
    code = "import sys, quant_mcp.framework; assert 'smolagents' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)


@pytest.mark.parametrize("slow", ["wait()", "while True:\n    done = 1", "for i in range(10**9):\n    try:\n        i\n    except Exception:\n        done"])
def test_slow_step_is_stopped_on_time_and_keeps_its_variables(slow):
    interpreter = Interpreter([], {"wait": lambda: time.sleep(5)}, timeout_seconds=1)
    interpreter.send_tools({})
    started = time.monotonic()
    with pytest.raises(Exception, match="Stopped after 1 seconds"):
        interpreter("first = 42\n" + slow)
    assert time.monotonic() - started < 2.5
    assert interpreter("first").output == 42
