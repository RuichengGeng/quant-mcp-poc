import os

import pytest


@pytest.fixture(autouse=True)
def isolated_model_and_telemetry_environment(monkeypatch):
    """Keep tests offline and prevent model/config tests leaking environment state."""
    prefixes = ("SMOLAGENTS_", "DEEPSEEK_", "OTEL_", "QUANT_MCP_TRACE_")
    for key in tuple(os.environ):
        if key.startswith(prefixes):
            monkeypatch.delenv(key)
    yield
    # load_env_file also adds keys directly, outside monkeypatch's bookkeeping.
    for key in tuple(os.environ):
        if key.startswith(prefixes):
            os.environ.pop(key, None)


@pytest.fixture
def otel_spans(monkeypatch):
    """An isolated SDK provider; do not replace the process-global app provider."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from quant_mcp import tracing

    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "tracer", provider.get_tracer("quant_mcp"))
    yield exporter
    provider.shutdown()


@pytest.fixture
def worker_model(tmp_path, monkeypatch):
    """Script the model inside task workers, which do not share test monkeypatches."""
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("SMOLAGENTS_PLANNING_INTERVAL", "0")

    def install(scripts):
        (tmp_path / "sitecustomize.py").write_text(f'''import sys
if "quant_mcp.task_process" in sys.orig_argv:
    from smolagents.models import ChatMessage, Model
    from quant_mcp.agent import registered

    class ScriptModel(Model):
        scripts = iter({list(scripts)!r})
        def __init__(self):
            super().__init__(model_id="test-model")
        def generate(self, messages, **kwargs):
            return ChatMessage(role="assistant", content="<code>\\n" + next(self.scripts) + "\\n</code>")

    registered.build_model = lambda timeout: ScriptModel()
''')

    return install
