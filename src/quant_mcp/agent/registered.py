"""CodeAgent composes the explicitly exposed functions, with no source discovery."""
from __future__ import annotations

import base64
import inspect
import functools
from contextvars import copy_context
import json
import math
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

from quant_mcp.agent.model import build_model, env_int, limit_model_call, load_model_factory
from quant_mcp.artifacts import ArtifactStore
from quant_mcp.catalog import Catalog
from quant_mcp.function_host import FunctionHost
from quant_mcp.knowledge import load_knowledge
from quant_mcp.progress import RunContext, current_run, emit_event, flush_progress_logs, new_task_id, timestamp
from quant_mcp.claims import invented_numbers
from quant_mcp.partial import PARTIAL_FILE, TIMED_OUT, add_partial
from quant_mcp.scripts import case_path, execute, load_scripts, make_case, parse_script, save
from quant_mcp.tracing import operation, set_outcome
from quant_mcp.values import differences, plain
from quant_mcp.agent.model import instrument_model, restore_model


HELPER_NAMES = frozenset({"final_answer", "write_artifact", "read_written_artifact",
                          "search_tools", "describe_tool", "read_knowledge", "save_script_draft"})

INSTRUCTIONS = """Solve the request by composing the registered functions in Python.
First decide whether the request is complete. If a choice that changes the answer is
missing (an option's strike or expiry, a volume, the size of a shock, which portfolio,
what a hedge should achieve) and no tool, knowledge file or convention gives it, your
first reply is final_answer with 'needs_input', listing everything you need. Do not pick
a value, show a range of values or call it indicative: an assumption such as "strike was
not specified" means that you must ask. Do use documented defaults, and details that
tools can look up; state them in assumptions.
Answer a simple lookup (one or two numbers that tools return directly) in your first
reply: one <code> block that calls the tools, builds the summary from their results with
an f-string and calls final_answer. It needs no describe_tool or extra check.
For other requests, put calls that do not depend on each other in one step, and work in
this order:
1. Check the approved scripts, if any are listed. They are tested and reviewed: call
   one like a function when it fits the request, after reading its "Not for" note. Use
   it inside your own code when it covers part of the request. If a close one does not
   fit, say why in assumptions. Name the script and its arguments in the summary.
2. Follow every knowledge file below that fits the request; often more than one does,
   such as the commodity and the calculation. If a fitting file is only listed, print
   read_knowledge(name) first.
3. Choose tools from the tool list. Use search_tools(query, category) when the right
   one is not listed and describe_tool(name) when its arguments or units are unclear.
4. Call the tools, check the results, then answer.
Use their documented arguments and units. You may loop, branch, retain variables
between code actions, aggregate results and format reports. Call functions directly
by their tool names; do not import office libraries, inspect repositories, or invent
missing domain algorithms.
Function results are JSON-compatible values. Load rows into pandas to clean, join and
aggregate them, and convert nothing by hand: DataFrames and numpy values are accepted
as tool arguments and in final_answer. Print only small summaries such as shape, head()
or totals, never whole tables, because everything printed is read by the model. Repair
errors using tool observations. The interpreter has no yield, match, nonlocal or := and
cannot open files; df.to_csv(index=False) returns text for write_artifact.
Use write_artifact to save reports (UTF-8 text or base64 binary); inspect your saved
reports with read_written_artifact. Only these helpers write/read task output files.
Every reply needs one <code> block: text without code wastes a step, also at the end.
End with final_answer containing a dictionary:
{"task_type": "analysis", "summary": "...", "metrics": {}, "assumptions": []}.
In the summary, insert results from variables with an f-string; never type a number you
have not seen printed. Start the summary with the direct answer and keep it under about
100 words. Put in
metrics what was asked for, under the names the user gave. Use only these four keys.
Analysis requires at least one successful registered function call. Compute the
reported values from the actual results. Artifacts are attached automatically.
For greetings or conceptual questions use task_type='no_action', and base
explanations of domain concepts on the knowledge files where one fits. For essential
missing inputs use 'needs_input'; for missing capabilities use 'unsupported'.
Do not claim these types as completed calculations. Do not repeat side-effecting
calls blindly after errors. Keep planning brief and proportional to the request.
"""

SAVE_SCRIPT = """The user wants to reuse this analysis. After you have checked the results, call
save_script_draft once, then final_answer. Write one clean script: a run function that
takes everything that can change (dates, names, confidence) as typed arguments, calls
the registered tools and returns a dictionary. Do not copy data or results into it."""


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_type: Literal["analysis", "no_action", "needs_input", "unsupported"]
    summary: str = Field(min_length=1)
    metrics: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)


def _input_type(schema: dict, definitions: dict) -> str | list[str]:
    if "$ref" in schema:
        return _input_type(definitions.get(schema["$ref"].split("/")[-1], {}), definitions)
    if "anyOf" in schema:
        types = []
        for branch in schema["anyOf"]:
            value = _input_type(branch, definitions)
            types.extend(value if isinstance(value, list) else [value])
        return list(dict.fromkeys(types))
    return schema.get("type", "any")


def bind_arguments(spec: dict, args: tuple, kwargs: dict) -> dict:
    """Match a call to the schema, without importing the domain module."""
    schema = spec["input_schema"]
    required = schema.get("required", [])
    fields = sorted(schema["properties"], key=lambda name: name not in required)
    signature = inspect.Signature([
        inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                          default=inspect.Parameter.empty if name in required else None)
        for name in fields
    ])
    return to_jsonable_python(plain(dict(signature.bind(*args, **kwargs).arguments)))


def run_registered_task(prompt: str, functions: list[dict], artifacts_dir: Path,
                        timeout_seconds: int, *, model=None, trace: RunContext | None = None,
                        call_server: Callable[[str, dict], Any] | None = None,
                        categories: dict[str, str] | None = None,
                        knowledge_dirs: list[str] | None = None,
                        scripts_dir: str | None = None, agent_imports: list[str] | None = None,
                        save_script: bool = False, model_factory: str | None = None,
                        host: FunctionHost | None = None) -> dict:
    """Run CodeAgent over the registry, normally inside a task worker process.

    call_server(name, arguments) reaches functions that must stay in the server.
    """
    trace = trace or RunContext(artifacts_dir.resolve(), uuid.uuid4().hex, "coding_agent", "run_coding_task")
    token = current_run.set(trace)
    try:
        with operation("agent.run", **{"quant_mcp.request_id": trace.request_id}):
            result = _run_registered_task(prompt, functions, artifacts_dir, timeout_seconds,
                                          model=model, trace=trace,
                                          call_server=call_server, categories=categories or {},
                                          knowledge_dirs=knowledge_dirs or [], scripts_dir=scripts_dir,
                                          agent_imports=agent_imports or [], save_script=save_script,
                                          model_factory=model_factory, host=host)
            set_outcome(result["status"])
            return result
    finally:
        current_run.reset(token)
        flush_progress_logs()


def _run_registered_task(prompt, functions, artifacts_dir, timeout_seconds, *, model, trace,
                         call_server, categories, knowledge_dirs, scripts_dir, agent_imports, save_script,
                         model_factory, host):
    # smolagents executes generated code in its own thread. Capture the agent
    # span and run metadata here, then enter a fresh context for each tool call.
    execution_context = copy_context()

    def in_agent_context(function):
        @functools.wraps(function)
        def invoke(*args, **kwargs):
            return execution_context.copy().run(function, *args, **kwargs)
        return invoke

    task_id = trace.task_id = trace.task_id or new_task_id()
    workspace = artifacts_dir.resolve() / task_id
    workspace.mkdir(parents=True, exist_ok=True)
    emit_event(trace, "agent_started", registered_functions=[spec["name"] for spec in functions])
    (workspace / "prompt.txt").write_text(prompt, encoding="utf-8")
    (workspace / "registry.json").write_text(json.dumps(functions, indent=2), encoding="utf-8")
    deadline = time.monotonic() + timeout_seconds
    # Keep time back to write an answer from whatever is ready.
    work_deadline = deadline - max(min(30, timeout_seconds * 0.2), min(10, timeout_seconds * 0.4))
    calls: list[dict] = []
    outputs: dict[str, dict] = {}
    knowledge_used: list[str] = []
    scripts_used: list[str] = []
    drafts: list[str] = []
    printed: list[str] = []
    seen: list[str] = []
    calls_before_step = 0
    action_count = 0
    stopped_by = None
    agent = None
    active_model = None
    response = {"status": "failed", "task_type": "failed", "summary": "Agent did not complete",
                "metrics": {}, "assumptions": [], "artifacts": [], "knowledge_used": knowledge_used,
                "scripts_used": scripts_used}
    host = host or FunctionHost(tuple(Path(p).resolve() for p in sys.path))

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Task deadline reached")
        return seconds

    def work_left() -> float:
        seconds = work_deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("No time is left for more calls. Call final_answer with the results you have")
        return seconds

    def step_limit() -> float:
        left = work_deadline - time.monotonic()
        if left <= 0:
            return deadline - time.monotonic()  # Enough to answer; work_left refuses more calls.
        return max(left * 0.6, min(left, 10))  # One slow step must not use up the task.

    def validate_answer(value):
        answer = Answer.model_validate(plain(value))
        for name, metric in answer.metrics.items():
            # A breakdown such as {"ALICE": 1.5} is fine; a tool's whole record is not an answer.
            if isinstance(metric, dict) and any(isinstance(item, str) for item in metric.values()):
                raise ValueError(f"Metric {name!r} is a record with the keys {', '.join(metric)}. Report only the "
                                 "value that was asked for, in metrics and in the summary")
        if not answer.summary.strip():
            raise ValueError("summary must not be blank")
        if answer.task_type == "analysis" and not any(c["status"] == "success" for c in calls):
            raise ValueError("Call a registered function successfully before claiming analysis completion")
        if answer.task_type == "analysis" and not answer.metrics and not outputs:
            raise ValueError("The answer has no results. Put the requested values in metrics; if you have not "
                             "seen them yet, call final_answer in the next step")
        if answer.task_type == "no_action" and calls:
            raise ValueError("Use an analysis, needs_input or unsupported answer after executing functions")
        if answer.task_type != "analysis":
            answer.metrics = {}  # Only an analysis reports calculated metrics.
        if save_script and answer.task_type == "analysis" and not drafts:
            raise ValueError("Call save_script_draft successfully before the final answer")
        json.dumps(answer.model_dump(mode="json"), allow_nan=False)
        return answer

    try:
        from rich.console import Console
        from smolagents import CodeAgent, Tool, tool
        from smolagents.memory import ActionStep
        from smolagents.monitoring import AgentLogger
        from quant_mcp.interpreter import STANDARD_IMPORTS, Interpreter, step_time_left

        knowledge = load_knowledge(knowledge_dirs)
        scripts, withheld = load_scripts(scripts_dir, functions, HELPER_NAMES)
        if withheld:
            emit_event(trace, "scripts_withheld", scripts=withheld)
        catalog = Catalog(functions, categories, knowledge, scripts)

        class RegisteredTool(Tool):
            skip_forward_signature_validation = True
            output_type = "any"

            def __init__(self, spec):
                self.spec = spec
                self.name = spec["name"]
                schema = spec["input_schema"]
                self.description = spec["description"] + "\nArgument JSON schema: " + json.dumps(schema)
                self.inputs = {
                    name: {"type": _input_type(field, schema.get("$defs", {})),
                           "description": field.get("description", name),
                           **({"nullable": True} if name not in schema.get("required", []) else {})}
                    for name, field in schema["properties"].items()
                }
                super().__init__()

            @in_agent_context
            def forward(self, *args, **kwargs):
                with operation("function.call", **{"code.function.name": self.name}):
                    if len(calls) >= env_int("SMOLAGENTS_MAX_TOOL_CALLS", 1000):
                        raise ValueError("Registered function call budget exhausted")
                    budget = max(min(work_left(), step_time_left(), self.spec["timeout_seconds"]), 0.1)
                    entry = {"call_id": uuid.uuid4().hex, "tool": self.name, "status": "running",
                             "request_id": trace.request_id, "started_at": timestamp()}
                    calls.append(entry)
                    started = time.monotonic()
                    error_type = None
                    emit_event(trace, "function_call_started", function=self.name, call_id=entry["call_id"])
                    (workspace / "function_calls.json").write_text(json.dumps(calls, indent=2))
                    try:
                        arguments = bind_arguments(self.spec, args, kwargs)
                        if self.spec.get("execution") == "in_process":
                            if call_server is None:
                                raise RuntimeError("This function is only available through the server")
                            value = call_server(self.name, arguments)
                        else:
                            value = host.call(
                                self.spec["target"], arguments, timeout_seconds=budget,
                                log_path=workspace / "function_logs" / f"{entry['call_id']}.log")
                        entry["status"] = "success"
                        return value
                    except Exception as exc:
                        error_type = type(exc).__name__
                        entry["status"] = "timed_out" if isinstance(exc, TimeoutError) else "failed"
                        raise
                    finally:
                        entry["finished_at"] = timestamp()
                        entry["duration_ms"] = round((time.monotonic() - started) * 1000)
                        (workspace / "function_calls.json").write_text(json.dumps(calls, indent=2))
                        set_outcome(entry["status"])
                        emit_event(trace, "function_call_finished", function=self.name, call_id=entry["call_id"],
                                   status=entry["status"], error_type=error_type, duration_ms=entry["duration_ms"])

        @tool
        def write_artifact(filename: str, content: str, encoding: str = "utf-8") -> dict:
            """Save a report in this task's outputs directory (maximum 1 MiB per file).

            Args:
                filename: Relative filename, e.g. scenarios.csv. No absolute paths or parent traversal.
                content: Text content or base64-encoded binary data.
                encoding: Either utf-8 or base64.
            """
            remaining()
            relative = Path(filename)
            if not filename or relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Use a relative output filename without parent traversal")
            path = workspace / "outputs" / relative
            if any(p.is_symlink() for p in (path, *path.parents)):
                raise ValueError("Artifact symlinks are not supported")
            if encoding not in {"utf-8", "base64"}:
                raise ValueError("encoding must be utf-8 or base64")
            if len(content) > 2 * 1024 * 1024:
                raise ValueError("Artifact exceeds 1 MiB")
            data = content.encode("utf-8") if encoding == "utf-8" else base64.b64decode(content, validate=True)
            if len(data) > 1024 * 1024:
                raise ValueError("Artifact exceeds 1 MiB")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            name = path.relative_to(workspace).as_posix()
            outputs[name] = {"name": filename, "path": name}
            emit_event(trace, "artifact_written", filename=name, size_bytes=len(data))
            return {"filename": filename, "path": name, "size_bytes": len(data)}

        @tool
        def read_written_artifact(filename: str, offset: int = 0,
                                  max_bytes: int = 65536, encoding: str = "utf-8") -> dict:
            """Read back a report saved by write_artifact, in bounded chunks.

            Args:
                filename: The relative filename originally passed to write_artifact.
                offset: Byte offset; continue at next_offset returned by an earlier read.
                max_bytes: Chunk length, between 1 and 262144 bytes.
                encoding: Either utf-8 or base64.
            """
            remaining()
            name = "outputs/" + filename
            if name not in outputs:
                raise ValueError("Only reports written by this task can be read")
            return ArtifactStore(artifacts_dir).read(task_id, name, offset, max_bytes, encoding)

        @tool
        def search_tools(query: str = "", category: str = "", limit: int = 15) -> dict:
            """Find approved scripts, registered tools and knowledge files by keywords and/or category.

            Args:
                query: Keywords such as "term structure". Empty lists the whole category.
                category: A category such as analytics, including its subcategories. Empty searches all.
                limit: Maximum number of tools, between 1 and 50.
            """
            return catalog.search(query, category, limit)

        @tool
        def describe_tool(name: str) -> str:
            """Return a tool's full documentation, units and argument schema, or a script's source.

            Args:
                name: The name of the tool or approved script.
            """
            return catalog.describe(name)

        @tool
        def read_knowledge(name: str) -> str:
            """Return a knowledge file with domain definitions, conventions and procedures.

            Args:
                name: The file's name from the knowledge list.
            """
            content = knowledge.read(name)
            if name not in knowledge_used:
                knowledge_used.append(name)
                emit_event(trace, "knowledge_read", knowledge=name)
            return content

        @tool
        def save_script_draft(name: str, category: str, description: str, code: str, arguments: dict,
                              expected: Any, use_when: str = "", not_for: str = "") -> dict:
            """Save a reusable script for a person to review. Only use it when asked to save a script.

            The script runs in a clean interpreter and must reproduce your result.

            Args:
                name: A valid Python identifier, e.g. var_change_by_desk.
                category: Lowercase category, e.g. risk or analytics/pricing.
                description: One sentence on what the script calculates.
                code: Python source with a function such as run(trader: str, as_of: str) -> dict.
                    Every argument needs a type.
                arguments: The run arguments that describe the current request.
                expected: The numbers you already checked, under the keys that run returns. Leave
                    out notes and labels; run may return more than this.
                use_when: Typical questions it answers.
                not_for: Similar questions it must not be used for.
            """
            header = {"category": category, "description": description, "use_when": use_when, "not_for": not_for}
            lines = [f"{key}: " + " ".join(text.replace("\\", "/").replace('"""', "'").split())
                     for key, text in header.items() if text.strip()]
            script = parse_script(name, '"""\n' + "\n".join(lines) + '\n"""\n' + code.strip() + "\n")
            if name in registry or name in HELPER_NAMES:
                raise ValueError(f"{name} is the name of a tool; choose another name")
            result = execute(script, arguments, registry, agent_imports, remaining())
            problems = [line for line in differences(plain(expected), result) if not line.endswith(" is new")]
            if problems:
                raise ValueError("run does not return the expected result: " + "; ".join(problems[:10]))
            path = workspace / "outputs/scripts" / f"{name}.py"
            save(path, script, make_case(script, arguments, result, functions, task_id=task_id))
            for file in (path, case_path(path)):
                relative = file.relative_to(workspace).as_posix()
                outputs[relative] = {"name": file.relative_to(workspace / "outputs").as_posix(), "path": relative}
            drafts.append(name)
            emit_event(trace, "script_drafted", script=name)
            return {"saved": name, "status": "draft, waiting for a person to approve it"}

        def script_callable(script):
            def run_script(*args, **kwargs):
                arguments = bind_arguments(script.spec, args, kwargs)
                if script.name not in scripts_used:
                    scripts_used.append(script.name)
                emit_event(trace, "script_started", script=script.name)
                return execute(script, arguments, registry, agent_imports, remaining())
            return in_agent_context(run_script)

        helpers = [write_artifact, read_written_artifact, search_tools, describe_tool, read_knowledge,
                   save_script_draft]
        for helper in helpers:
            helper.forward = in_agent_context(helper.forward)

        def check_answer(value, memory, agent):
            remaining()
            answer = validate_answer(value)
            # What the agent knew when it wrote this step, plus the results it reports.
            known = "\n".join([instructions, prompt, *seen, json.dumps(answer.metrics)])
            invented = invented_numbers(interpreter.current_code, answer.summary, known, len(calls) > calls_before_step)
            if invented:
                raise ValueError(
                    f"The summary contains numbers you typed before seeing the results: {', '.join(invented[:8])}. "
                    'Insert every result from its variable, as in f"{pnl:,.0f} USD", or answer in the next step')
            return True

        max_steps = env_int("SMOLAGENTS_MAX_STEPS", 12)

        def save_partial():
            """Keep unfinished work where the server finds it if this process is stopped."""
            (workspace / PARTIAL_FILE).write_text(json.dumps({
                "partial_output": "\n".join(printed[-3:])[-4000:], "artifacts": list(outputs.values())}))

        def record_action(step, agent):
            nonlocal action_count, calls_before_step
            action_count += 1
            calls_before_step = len(calls)
            seen.extend([step.code_action or "", str(step.observations or "")])
            left = max_steps - action_count
            if 1 <= left <= 3:
                step.observations = (step.observations or "") + (
                    f"\nOnly {left} step(s) left. Unless a requested result is still missing, reply now with a "
                    "<code> block that calls final_answer; without it the user gets nothing.")
            seconds_left = work_deadline - time.monotonic()
            if seconds_left < timeout_seconds * 0.15:
                step.observations = (step.observations or "") + (
                    f"\nTime is nearly up ({max(seconds_left, 0):.0f} seconds for more work). Reply now with a <code> "
                    "block that calls final_answer. Report what is finished and say first what is missing.")
            if step.observations:
                printed.append(step.observations)
            save_partial()
            directory = workspace / "agent_actions"
            directory.mkdir(exist_ok=True)
            if step.code_action:
                (directory / f"action_{action_count:03d}.py").write_text(step.code_action + "\n")
            emit_event(trace, "agent_step_finished", step=action_count,
                       status="failed" if step.error else "success",
                       error_type=type(step.error).__name__ if step.error else None,
                       code_file=f"agent_actions/action_{action_count:03d}.py" if step.code_action else None)
            remaining()

        instructions = "\n\n".join(filter(None, [
            INSTRUCTIONS, SAVE_SCRIPT if save_script else "", knowledge.always,
            "# Approved scripts\n" + catalog.scripts_overview(prompt) if scripts else "",
            "# Knowledge files\n" + catalog.knowledge_overview(prompt) if knowledge.topics else "",
            "# Registered tools\n" + catalog.overview(),
        ]))
        # Registered tools go straight to the interpreter, not to the agent's tool
        # list, because smolagents would print every one in full in its prompts.
        registry = {spec["name"]: RegisteredTool(spec) for spec in functions}
        own_model = model is None and not model_factory
        if model is None:
            model = (build_model if own_model else load_model_factory(model_factory))(math.ceil(timeout_seconds))

        def before_model_call():
            seconds = remaining()
            if own_model:
                limit_model_call(model, seconds)

        active_model = instrument_model(model, trace, before_call=before_model_call)
        interpreter = Interpreter(agent_imports,
                                  {**registry, **{name: script_callable(s) for name, s in scripts.items()}},
                                  timeout_seconds=step_limit)
        agent = CodeAgent(
            tools=helpers,
            model=active_model,
            instructions=instructions, add_base_tools=False,
            max_steps=max_steps,
            planning_interval=env_int("SMOLAGENTS_PLANNING_INTERVAL", 0, minimum=0) or None,
            additional_authorized_imports=[*STANDARD_IMPORTS[:2], *agent_imports],  # Shown in the prompt.
            executor=interpreter,
            final_answer_checks=[check_answer], return_full_result=True,
            step_callbacks={ActionStep: record_action},
            logger=AgentLogger(console=Console(stderr=True)),
        )
        for key in ("initial_plan", "update_plan_post_messages"):
            # These are Jinja templates; quote our text so braces in it stay literal.
            agent.prompt_templates["planning"][key] += (
                "\n\n{{ " + json.dumps(instructions, ensure_ascii=False) + " }}")
        (workspace / "agent_instruction.md").write_text(agent.system_prompt + "\n\n" + prompt)
        result = agent.run(prompt)
        if result.state != "success":
            stopped_by = "steps" if "max_steps" in result.state else None
            raise RuntimeError(f"The agent used all {max_steps} steps without an answer" if stopped_by
                               else f"smolagents stopped: {result.state}")
        answer = validate_answer(result.output)
        response = {"status": "failed" if answer.task_type == "unsupported" else "success",
                    **answer.model_dump(mode="json"), "artifacts": list(outputs.values()),
                    "knowledge_used": knowledge_used, "scripts_used": scripts_used}
    except ImportError as exc:
        response["summary"] = f"Dependency unavailable: {exc}. Install the framework's required dependencies and your function packages."
    except Exception as exc:
        response["summary"] = f"{type(exc).__name__}: {exc}"
        if time.monotonic() >= deadline - 0.5:
            stopped_by = "time"
            response["summary"] = TIMED_OUT
        if stopped_by:
            response["stopped_by"] = stopped_by
    finally:
        host.close()
        if active_model is not None:
            restore_model(active_model)
        if agent is not None:
            (workspace / "smolagents_result.json").write_text(json.dumps({
                "status": response["status"], "actions": action_count,
                "steps": agent.memory.get_full_steps(),
            }, indent=2, default=str))
            agent.cleanup()
        response["artifacts"] = list(outputs.values())
        if response["status"] == "failed" and response["task_type"] == "failed":
            add_partial(response, workspace)
        (workspace / PARTIAL_FILE).unlink(missing_ok=True)
        (workspace / "function_calls.json").write_text(json.dumps(calls, indent=2))
        (workspace / "result.json").write_text(json.dumps(response, indent=2))
        emit_event(trace, "agent_finished", status=response["status"], task_type=response["task_type"],
                   actions=action_count, function_calls=len(calls))
    return {"task_id": task_id, "task_dir": str(workspace), "request_id": trace.request_id, **response}
