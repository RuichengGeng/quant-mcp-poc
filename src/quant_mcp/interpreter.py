"""The Python interpreter used for agent code and saved scripts.

It is smolagents' interpreter with two changes: an undefined name is always an
error, and common Python that it lacks works instead of failing confusingly.
Import this module only where code runs: smolagents is slow to load.
"""
from __future__ import annotations

import ast
from typing import Any, Callable

from smolagents import local_python_executor
from smolagents.local_python_executor import InterpreterError, LocalPythonExecutor

ALIASES = {"np": "numpy", "pd": "pandas", "math": "math", "json": "json"}
STANDARD_IMPORTS = ["json", "calendar", "typing", "__future__"]  # Besides smolagents' own list.

_evaluate_name = local_python_executor.evaluate_name


def _strict_evaluate_name(name, state, static_tools, custom_tools, authorized_imports):
    """Refuse undefined names.

    smolagents returns the variable with the most similar name instead: after
    total_pnl = 5, the typo total_pln gives 5. A risk number must never depend on that.
    """
    if not any(name.id in known for known in (state, static_tools, custom_tools, local_python_executor.ERRORS)):
        raise InterpreterError(f"The variable `{name.id}` is not defined.")
    return _evaluate_name(name, state, static_tools, custom_tools, authorized_imports)


# The interpreter looks this function up by name on every use and offers no hook for it.
local_python_executor.evaluate_name = _strict_evaluate_name


def _merge_dicts(*parts: dict) -> dict:
    return {key: value for part in parts for key, value in dict(part).items()}


class _Rewriter(ast.NodeTransformer):
    """Replace valid Python that smolagents cannot run with an equivalent that it can."""

    changed = False

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> ast.AST:
        """sum(x for r in rows for x in r) fails, but the same list comprehension works."""
        self.generic_visit(node)
        if len(node.generators) == 1:
            return node
        self.changed = True
        return ast.Call(func=ast.Name(id="iter", ctx=ast.Load()), keywords=[],
                        args=[ast.ListComp(elt=node.elt, generators=node.generators)])

    def visit_Dict(self, node: ast.Dict) -> ast.AST:
        """{**row, "x": 1} becomes _merge_dicts(row, {"x": 1})."""
        self.generic_visit(node)
        if None not in node.keys:
            return node
        self.changed = True
        parts: list[ast.expr] = []
        for key, value in zip(node.keys, node.values):
            if key is None:
                parts.append(value)
            else:
                parts.append(ast.Dict(keys=[key], values=[value]))
        return ast.Call(func=ast.Name(id="_merge_dicts", ctx=ast.Load()), args=parts, keywords=[])


class Interpreter(LocalPythonExecutor):
    def __init__(self, imports: list[str], functions: dict[str, Callable], timeout_seconds: int,
                 max_print_outputs_length: int | None = None):
        extras = {"repr": repr, "format": format, "iter": iter, "_merge_dicts": _merge_dicts}
        # Submodules are allowed too, so np.random works after importing numpy.
        super().__init__([*STANDARD_IMPORTS, *(entry for module in imports for entry in (module, f"{module}.*"))],
                         additional_functions={**extras, **functions}, timeout_seconds=timeout_seconds,
                         max_print_outputs_length=max_print_outputs_length)

    def __call__(self, code_action: str) -> Any:
        try:
            tree = ast.parse(code_action)
        except SyntaxError:
            return super().__call__(code_action)  # Let smolagents report it in its usual form.
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        for alias, module in ALIASES.items():
            if alias in used and alias not in self.state and module in self.authorized_imports:
                super().__call__(f"import {module} as {alias}")
        rewriter = _Rewriter()
        tree = rewriter.visit(tree)
        return super().__call__(ast.unparse(ast.fix_missing_locations(tree)) if rewriter.changed else code_action)
