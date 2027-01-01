"""Reusable analysis scripts: written by the agent, approved by a person.

A script is a Python file with a header in its module docstring and a ``run``
function. Beside it, ``<name>.case.json`` stores the arguments and result of its
last test. The agent is only offered scripts whose test still applies: an edited
script, or one whose tools changed, is withheld until it is tested again.
"""
from __future__ import annotations

import ast
import hashlib
import json
import keyword
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from quant_mcp.values import differences, plain

FIELDS = {"category", "description", "use_when", "not_for"}
TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean", "list": "array", "dict": "object"}


@dataclass(frozen=True)
class Script:
    name: str
    category: str
    fields: dict[str, str]
    source: str
    input_schema: dict
    names: frozenset[str]  # Every name the code mentions, to find the tools it uses.

    @property
    def spec(self) -> dict:
        """The same shape as a registered tool, for listing and searching."""
        lines = [self.fields["description"]]
        lines += [f"{label}: {self.fields[key]}" for key, label in
                  (("use_when", "Use when"), ("not_for", "Not for")) if self.fields.get(key)]
        return {"name": self.name, "category": self.category, "description": " ".join(lines),
                "input_schema": self.input_schema}


def parse_script(name: str, source: str) -> Script:
    if not name.isidentifier() or keyword.iskeyword(name):
        raise ValueError("The script name must be a valid Python identifier")
    tree = ast.parse(source)
    fields = {}
    for line in filter(str.strip, (ast.get_docstring(tree) or "").splitlines()):
        key, colon, value = line.partition(":")
        if not colon or key.strip() not in FIELDS:
            raise ValueError(f"Header lines must be one of {sorted(FIELDS)}, got {line!r}")
        fields[key.strip()] = value.strip()
    if not fields.get("description") or not fields.get("category"):
        raise ValueError("The header needs a category and a description")
    if not re.fullmatch(r"[a-z0-9_]+(/[a-z0-9_]+)*", fields["category"]):
        raise ValueError("The category must be lowercase words, for example risk or analytics/risk")
    run = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run"), None)
    if run is None:
        raise ValueError("The script must define a top-level function named run")
    return Script(name, fields["category"], fields, source, _schema(run),
                  frozenset(node.id for node in ast.walk(tree) if isinstance(node, ast.Name)))


def _schema(run: ast.FunctionDef) -> dict:
    arguments = run.args
    if arguments.posonlyargs or arguments.vararg or arguments.kwarg:
        raise ValueError("run needs ordinary named arguments")
    positional = arguments.args
    defaults = [None] * (len(positional) - len(arguments.defaults)) + list(arguments.defaults)
    properties, required = {}, []
    for argument, default in [*zip(positional, defaults), *zip(arguments.kwonlyargs, arguments.kw_defaults)]:
        if argument.annotation is None:
            raise ValueError(f"run argument {argument.arg} needs a type, for example {argument.arg}: str")
        annotation = ast.unparse(argument.annotation)
        properties[argument.arg] = {"type": TYPES.get(annotation.split("[")[0], "any")}
        if default is None:
            required.append(argument.arg)
        else:
            try:
                properties[argument.arg]["default"] = ast.literal_eval(default)
            except ValueError:
                raise ValueError(f"The default of {argument.arg} must be a simple constant") from None
    return {"properties": properties, "required": required}


def interpreter_imports(modules: list[str]) -> list[str]:
    """Allow submodules too, so np.random works after importing numpy."""
    return [entry for module in modules for entry in (module, f"{module}.*")]


def execute(script: Script, arguments: dict, tools: dict[str, Callable], imports: list[str],
            timeout_seconds: float) -> Any:
    """Run a script in a clean interpreter that shares no variables with the task."""
    from smolagents.local_python_executor import LocalPythonExecutor

    interpreter = LocalPythonExecutor(interpreter_imports(imports), additional_functions=dict(tools),
                                      timeout_seconds=max(1, int(timeout_seconds)))
    interpreter.send_tools({})
    interpreter(script.source)
    interpreter.send_variables({"script_arguments": json.loads(json.dumps(plain(arguments)))})
    return json.loads(json.dumps(plain(interpreter("run(**script_arguments)").output)))


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def make_case(script: Script, arguments: dict, result: Any, functions: list[dict], **origin) -> dict:
    return {"arguments": plain(arguments), "expected": result, "source": _hash(script.source),
            "tools": {spec["name"]: _hash(spec["input_schema"]) for spec in functions
                      if spec["name"] in script.names}, **origin}


def why_withheld(script: Script, case: dict | None, functions: list[dict]) -> str | None:
    """Explain why an approved script must not be offered, or return None."""
    current = {spec["name"]: _hash(spec["input_schema"]) for spec in functions}
    if script.name in current:
        return "a registered tool has the same name"
    if case is None:
        return "it has no recorded test"
    if case.get("failed"):
        return "its last test failed"
    if case["source"] != _hash(script.source):
        return "it was edited after its last test"
    for name, schema in case["tools"].items():
        if name not in current:
            return f"its tool {name} is no longer registered"
        if current[name] != schema:
            return f"the arguments of its tool {name} changed"
    return None


def case_path(path: Path) -> Path:
    return path.with_suffix(".case.json")


def save(path: Path, script: Script, case: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script.source, encoding="utf-8")
    case_path(path).write_text(json.dumps(case, indent=2) + "\n", encoding="utf-8")


def read(path: Path) -> tuple[Script, dict | None]:
    script = parse_script(path.stem, path.read_text(encoding="utf-8"))
    case = case_path(path)
    return script, json.loads(case.read_text(encoding="utf-8")) if case.exists() else None


def load_scripts(directory: Path | str | None, functions: list[dict],
                 reserved: frozenset[str] = frozenset()) -> tuple[dict[str, Script], dict[str, str]]:
    """Return the scripts to offer, and the reason for each one withheld."""
    offered: dict[str, Script] = {}
    withheld: dict[str, str] = {}
    for path in sorted(Path(directory).rglob("*.py")) if directory else []:
        try:
            script, case = read(path)
            reason = ("its name is reserved" if script.name in reserved else
                      "its name is used twice" if script.name in offered else
                      why_withheld(script, case, functions))
        except (ValueError, SyntaxError, KeyError, OSError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
        if reason:
            withheld[path.stem] = reason
        else:
            offered[script.name] = script
    return offered, withheld


def check_case(script: Script, case: dict, tools: dict[str, Callable], imports: list[str],
               timeout_seconds: float) -> tuple[Any, list[str]]:
    result = execute(script, case["arguments"], tools, imports, timeout_seconds)
    return result, differences(case["expected"], result)
