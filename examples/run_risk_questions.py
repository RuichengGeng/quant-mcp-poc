"""Ask the coding agent common risk questions and check its answers.

  python examples/run_risk_questions.py                     all questions, prepared code, no API key
  python examples/run_risk_questions.py var_change --code   one question, showing the agent's code
  python examples/run_risk_questions.py --live              the same questions with your own model
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


async def ask(app, question) -> dict:
    """The same call an MCP client makes, including collecting a slow answer."""
    async def call(tool, **arguments):
        return (await app.mcp.call_tool(tool, arguments))[1]

    result = await call("run_coding_task", prompt=question.prompt, save_script=question.save_script)
    while result["status"] == "running":
        result = {**result, **await call("get_task_result", task_id=result["task_id"], wait_seconds=30)}
    return result


def show(value) -> str:
    return f"{value:,.4f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def main() -> int:
    from risk_desk.questions import QUESTIONS, check

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", metavar="ID", help="question IDs; default is all")
    parser.add_argument("--list", action="store_true", help="show the questions and stop")
    parser.add_argument("--code", action="store_true", help="show the Python the agent wrote")
    parser.add_argument("--live", action="store_true", help="use the model configured in .env")
    options = parser.parse_args()
    known = {question.id: question for question in QUESTIONS}
    unknown = [name for name in options.ids if name not in known]
    if unknown:
        parser.error(f"unknown question {unknown[0]!r}; choose from: {', '.join(known)}")
    if options.list:
        for question in QUESTIONS:
            print(f"{question.id:16} {question.title}\n{'':16} {question.prompt}\n")
        return 0

    if not options.live:
        os.environ["RISK_DESK_REPLAY"] = "1"
    from risk_desk_server import app
    logging.getLogger("quant_mcp.audit").propagate = False  # Progress still goes to events.jsonl.
    if options.live and not (os.getenv("SMOLAGENTS_API_KEY") or os.getenv("DEEPSEEK_API_KEY")):
        parser.error("--live needs SMOLAGENTS_API_KEY or DEEPSEEK_API_KEY in the environment or .env")

    questions = [known[name] for name in options.ids] or QUESTIONS
    correct = 0
    for question in questions:
        started = time.monotonic()
        result = asyncio.run(ask(app, question))
        problems = check(question, result)
        correct += not problems
        print(f"\n{'PASS' if not problems else 'FAIL'}  {question.title}  ({time.monotonic() - started:.1f} s)")
        print(f"  Question: {question.prompt}")
        if options.code:
            for path in sorted((Path(result["task_dir"]) / "agent_actions").glob("*.py")):
                print(f"  --- {path.name}\n    " + path.read_text().strip().replace("\n", "\n    "))
        print(f"  Answer: {result['summary']}")
        for name, value in result["metrics"].items():
            print(f"    {name}: {show(value)}")
        for label, key in (("Knowledge", "knowledge_used"), ("Scripts", "scripts_used")):
            if result.get(key):
                print(f"  {label} used: {', '.join(result[key])}")
        if result["artifacts"]:
            print(f"  Files: {', '.join(file['path'] for file in result['artifacts'])} in {result['task_dir']}")
        for problem in problems:
            print(f"  WRONG: {problem}")
    print(f"\n{correct} of {len(questions)} answers are correct "
          f"({'your model' if options.live else 'prepared code, not a real model'}).")
    return 0 if correct == len(questions) else 1


if __name__ == "__main__":
    raise SystemExit(main())
