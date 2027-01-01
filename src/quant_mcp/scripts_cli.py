"""Review, approve and test the coding agent's reusable scripts.

These commands are for the person who owns the server. They are deliberately not
MCP tools, so neither a client assistant nor the agent can approve a script.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import runpy
import sys
import tempfile
from pathlib import Path

from quant_mcp import scripts
from quant_mcp.values import differences


def load_app(server: Path, attribute: str):
    from quant_mcp.framework import MCPFramework

    sys.path.insert(0, str(server.parent))
    app = runpy.run_path(str(server), run_name="__quant_mcp_scripts__").get(attribute)
    if not isinstance(app, MCPFramework):
        raise ValueError(f"{server} has no MCPFramework instance named {attribute!r}")
    if app.scripts_dir is None:
        raise ValueError("Set scripts_dir in MCPFramework(...) to the folder for approved scripts")
    return app


def callable_tools(app, host, log_dir: Path) -> dict:
    """Call the real registered functions, without an agent or an MCP client."""
    from quant_mcp.agent.registered import bind_arguments

    def wrap(spec):
        def call(*args, **kwargs):
            arguments = bind_arguments(spec, args, kwargs)
            if spec["execution"] == "in_process":
                reply = json.loads(asyncio.run(app._call_server_function(spec["name"], arguments)))
                return reply["value"]
            return host.call(spec["target"], arguments, log_path=log_dir / f"{spec['name']}.log",
                             timeout_seconds=spec["timeout_seconds"])
        return call

    return {spec["name"]: wrap(spec) for spec in app._functions}


def drafts(app) -> dict[str, Path]:
    """The newest draft of each name."""
    return {path.stem: path for path in sorted(app.artifacts.root.glob("task_*/outputs/scripts/*.py"))}


def approved(app) -> dict[str, Path]:
    return {path.stem: path for path in sorted(Path(app.scripts_dir).rglob("*.py"))}


def find(paths: dict[str, Path], name: str, kind: str) -> Path:
    if name not in paths:
        raise ValueError(f"No {kind} script named {name!r}; available: {', '.join(paths) or 'none'}")
    return paths[name]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="quant-mcp-scripts", description=__doc__.splitlines()[0])
    parser.add_argument("server", type=Path, help="your server file, for example office_server.py")
    parser.add_argument("--app", default="app", help="name of the MCPFramework variable")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show approved, withheld and draft scripts")
    approve = commands.add_parser("approve", help="test a draft again and copy it to scripts_dir")
    approve.add_argument("name")
    approve.add_argument("--replace", action="store_true", help="overwrite the approved script of this name")
    test = commands.add_parser("test", help="rerun the stored tests of approved scripts")
    test.add_argument("name", nargs="?")
    record = commands.add_parser("record", help="run an approved script and store the result as its new test")
    record.add_argument("name")
    record.add_argument("arguments", help='JSON object, for example \'{"as_of": "2026-12-31"}\'')
    options = parser.parse_args(argv)
    try:
        app = load_app(options.server.resolve(), options.app)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    from quant_mcp.function_host import FunctionHost

    host = FunctionHost(app._python_paths())
    try:
        with tempfile.TemporaryDirectory(prefix="quant-mcp-scripts-") as logs:
            return run(options, app, callable_tools(app, host, Path(logs)))
    except Exception as exc:
        print(f"Error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        host.close()
        app._close_managed_resources()


def run(options, app, tools) -> int:
    execution = {"tools": tools, "imports": app.agent_imports, "timeout_seconds": app.max_timeout_seconds}
    if options.command == "list":
        offered, withheld = app.load_scripts()
        for name, script in offered.items():
            print(f"approved  {name} [{script.category}]: {script.fields['description']}")
        for name, reason in withheld.items():
            print(f"withheld  {name}: {reason}")
        for name, path in drafts(app).items():
            print(f"draft     {name}: {path}")
        return 0

    if options.command == "approve":
        source = find(drafts(app), options.name, "draft")
        existing = approved(app).get(options.name)
        if existing and not options.replace:
            raise ValueError(f"{existing} already exists; use --replace to overwrite it")
        script, case = scripts.read(source)
        _, problems = scripts.check_case(script, case, **execution)
        if problems:
            print(f"FAIL {options.name}: not approved\n  " + "\n  ".join(problems))
            return 1
        target = existing or Path(app.scripts_dir) / script.category / f"{script.name}.py"
        scripts.save(target, script, case)
        print(f"Approved {options.name}: {target}\nReview the code and commit it with its .case.json file.")
        return 0

    if options.command == "record":
        path = find(approved(app), options.name, "approved")
        script, old = scripts.read(path)
        arguments = json.loads(options.arguments)
        result = scripts.execute(script, arguments, **execution)
        scripts.save(path, script, scripts.make_case(script, arguments, result, app._functions))
        print(json.dumps(result, indent=2))
        if old and old["arguments"] == arguments:
            changed = differences(old["expected"], result)
            print("Changed from the previous test:\n  " + "\n  ".join(changed) if changed else "Same as the previous test.")
        return 0

    failures = 0
    paths = approved(app)
    for name in [options.name] if options.name else paths:
        path, case = find(paths, name, "approved"), None
        try:
            script, case = scripts.read(path)
            if case is None:
                raise ValueError("no stored test; use the record command")
            _, problems = scripts.check_case(script, case, **execution)
        except Exception as exc:
            problems = [f"{type(exc).__name__}: {exc}"]
        print(f"{'FAIL' if problems else 'PASS'} {name}" + "".join(f"\n  {problem}" for problem in problems))
        failures += bool(problems)
        if case is not None:
            # A failing script is withheld from the agent until it passes again.
            updated = {key: value for key, value in case.items() if key != "failed"}
            if problems:
                updated["failed"] = problems[:10]
            else:
                updated = {**scripts.make_case(script, case["arguments"], case["expected"], app._functions),
                           **{key: value for key, value in updated.items() if key not in ("source", "tools")}}
            if updated != case:
                scripts.case_path(path).write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
