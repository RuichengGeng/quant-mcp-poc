import os
import subprocess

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


@pytest.fixture(scope="session")
def docker():
    """Require a usable daemon and the default image; CI can forbid skipping."""
    from quant_mcp.code_execution.sandbox import DockerSandbox
    try:
        ready = subprocess.run(["docker", "image", "inspect", DockerSandbox().image],
                               capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ready = False
    if not ready:
        reason = f"Docker with {DockerSandbox().image} is unavailable"
        if os.getenv("QUANT_MCP_REQUIRE_DOCKER"):
            pytest.fail(reason)
        pytest.skip(reason)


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
