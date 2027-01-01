"""Unfinished work of a coding task, kept so that a stopped task is not a total loss."""
from __future__ import annotations

import json
from pathlib import Path

PARTIAL_FILE = "partial.json"
TIMED_OUT = "The task ran out of time before it had an answer."


def add_partial(result: dict, task_dir: Path) -> dict:
    """Add what the last steps printed, clearly marked as unchecked, and any saved files."""
    try:
        partial = json.loads((task_dir / PARTIAL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return result  # It stopped before its first step ended.
    result["artifacts"] = partial["artifacts"]
    if partial["partial_output"].strip():
        result["partial_output"] = partial["partial_output"]
        result["summary"] += (" partial_output has what its last steps printed. "
                              "It is unfinished and unchecked; do not report it as the answer.")
    return result
