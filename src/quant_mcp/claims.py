"""Find numbers that an agent typed into its summary before it could know them.

An agent that computes and answers in the same step may write the summary from
imagination. Numbers inserted from variables, as in f"{pnl:,.0f}", are always fine.
"""
from __future__ import annotations

import ast
import re

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_SCALES = (1, 100, 1e-3, 1e-6, 1e-9)  # 0.32 as 32%, 1,540,000 as 1.54 million.


def _numbers(text: str) -> list[tuple[str, float, int]]:
    found = []
    for match in _NUMBER.findall(text):
        digits = match.rstrip(",").replace(",", "")
        found.append((match.rstrip(","), float(digits), len(digits.partition(".")[2])))
    return found


def _typed_text(tree: ast.AST) -> list[str]:
    """String literals, without the format part of f-strings such as :,.2f."""
    if isinstance(tree, ast.FormattedValue):
        return _typed_text(tree.value)
    if isinstance(tree, ast.Constant):
        return [tree.value] if isinstance(tree.value, str) else []
    return [text for child in ast.iter_child_nodes(tree) for text in _typed_text(child)]


def _computes(tree: ast.AST) -> bool:
    return any(isinstance(inner, (ast.Call, ast.BinOp)) for node in ast.walk(tree)
               if isinstance(node, (ast.Assign, ast.AugAssign)) for inner in ast.walk(node.value))


def invented_numbers(code: str, summary: str, seen: str, called_tools: bool) -> list[str]:
    """Numbers typed in the summary that are in none of the text the agent has seen.

    Only a step that also produces new results is checked: afterwards the agent has
    seen them and may round or compare them in words.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    if not (called_tools or _computes(tree)):
        return []
    typed = [item for text in _typed_text(tree) if text.strip() and text in summary for item in _numbers(text)]
    if not typed:
        return []
    known = {value for _, value, _ in _numbers(seen)}
    return [text for text, value, decimals in typed
            if not any(abs(number * scale - value) <= 0.5000001 * 10 ** -decimals
                       for number in known for scale in _SCALES
                       # A scaled match needs some precision, or any small number would match.
                       if scale == 1 or len(text.replace(",", "").replace(".", "")) >= 2)]
