"""Attempts to escape the real container. Skipped without Docker and its image."""
import asyncio
import json
import os
import subprocess
import time

import pytest

from quant_mcp.code_execution.sandbox import DockerSandbox
from quant_mcp.framework import MCPFramework

pytestmark = pytest.mark.usefixtures("docker")


def containers():
    return set(subprocess.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "label=quant-mcp.sandbox"],
                              capture_output=True, text=True, check=True).stdout.split())


@pytest.fixture
def run(tmp_path):
    def execute(code, sandbox=DockerSandbox(), **options):
        app = MCPFramework("docker", artifacts_dir=tmp_path / "artifacts")
        app.enable_code(sandbox=sandbox)
        return asyncio.run(app.mcp.call_tool("run_code", {"code": code, **options}))[1]
    return execute


def test_no_network(run):
    result = run('''
import os, socket
errors = []
for address in [("1.1.1.1", 443), ("172.17.0.1", 80), ("169.254.169.254", 80)]:
    try: socket.create_connection(address, timeout=2)
    except OSError as exc: errors.append(exc.strerror)
try: socket.getaddrinfo("example.com", 443)
except OSError: errors.append("dns")
[sorted(os.listdir("/sys/class/net")), errors]
''')
    interfaces, errors = result["result"]
    assert "eth0" not in interfaces and errors == ["Network is unreachable"] * 3 + ["dns"]


def test_no_host_files_credentials_or_framework(run, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PASSWORD", "SECRET_VALUE")
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET_VALUE")
    config = tmp_path / "docker-config"
    config.mkdir()
    (config / "config.json").write_text(json.dumps(
        {"proxies": {"default": {"httpsProxy": "http://user:SECRET_VALUE@proxy:1"}}}))
    monkeypatch.setenv("DOCKER_CONFIG", str(config))
    result = run(f'''
import importlib.util, os
from pathlib import Path
environments = [p.read_bytes().decode() for p in Path("/proc").glob("[0-9]*/environ") if os.access(p, os.R_OK)]
{{"env": dict(os.environ), "environments": environments,
  "visible": [p for p in {[str(secret), "/var/run/docker.sock", str(os.path.dirname(__file__))]!r} if os.path.exists(p)],
  "framework": importlib.util.find_spec("quant_mcp") is not None}}
''')
    assert result["status"] == "success", result
    assert "SECRET_VALUE" not in json.dumps(result)
    assert result["result"]["visible"] == [] and result["result"]["framework"] is False


def test_unprivileged_with_read_only_root(run):
    result = run('''
import os
status = dict(line.split(":\\t", 1) for line in open("/proc/self/status").read().splitlines() if ":\\t" in line)
denied = []
for path in ("/escape", "/etc/escape", "/usr/local/escape", "/dev/shm/escape", "/proc/sys/kernel/hostname"):
    try: open(path, "w").write("x")
    except OSError: denied.append(path)
try: os.setuid(0)
except PermissionError: denied.append("root")
open("/tmp/scratch", "w").write("allowed")
[os.getuid(), os.getgid(), int(status["CapEff"], 16), int(status["CapBnd"], 16), status["NoNewPrivs"], status["Seccomp"], len(denied)]
''')
    assert result["result"] == [65534, 65534, 0, 0, "1", "2", 6], result


def test_resource_limits(run):
    result = run("x = bytearray(400 * 1024 * 1024)", sandbox=DockerSandbox(memory_mb=64))
    assert result["status"] == "failed" and "memory limit" in result["error"]
    result = run('''
import os, time
count = 0
try:
    while count < 500:
        if os.fork() == 0:
            time.sleep(30); os._exit(0)
        count += 1
except OSError: pass
count
''')
    assert result["status"] == "success" and result["result"] < 64
    result = run("open('/tmp/big', 'wb').write(b'x' * (80 * 1024 * 1024))")
    assert "No space left" in result["error"]


def test_containers_are_removed_after_every_outcome(run, tmp_path):
    before = containers()
    assert run("1")["status"] == "success"
    assert run("raise ValueError")["status"] == "failed"
    assert run("while True: pass", timeout_seconds=1)["status"] == "timed_out"

    app = MCPFramework("cancel", artifacts_dir=tmp_path / "cancelled")
    app.enable_code(sandbox="docker")

    async def cancel(delay):
        import anyio
        with anyio.move_on_after(delay):  # includes cancellation while still creating
            await app.mcp.call_tool("run_code", {"code": "while True: pass"})
    for delay in (0.02, 0.1, 0.2, 1):
        asyncio.run(cancel(delay))
    assert containers() <= before


def test_orphaned_container_ends_even_if_code_resists(docker):
    """If the server is killed, nothing outside remains to enforce the deadline."""
    name = f"quant-mcp-test-orphan-{os.getpid()}"
    subprocess.run(DockerSandbox()._create_command(name, 3), check=True, capture_output=True)
    process = subprocess.Popen(["docker", "start", "-a", "-i", name], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        code = ("import os, signal\nfor s in (signal.SIGKILL, signal.SIGSTOP):\n    os.kill(1, s)\n"
                "if os.fork() == 0: os.setsid()\n"
                "print('resisting', flush=True)\nwhile True: pass")
        process.stdin.write(json.dumps({"code": code, "functions": []}).encode() + b"\n")
        process.stdin.flush()
        time.sleep(1.5)
        process.kill()  # the client dies with the server
        running = ["docker", "ps", "-q", "--filter", f"name={name}"]
        assert subprocess.run(running, capture_output=True, text=True).stdout.strip()
        deadline = time.monotonic() + 10
        while subprocess.run(running, capture_output=True, text=True).stdout.strip():
            assert time.monotonic() < deadline, "orphaned container is still running"
            time.sleep(0.3)
    finally:
        process.kill()
        process.wait()
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_missing_image_is_reported_without_host_details(run, caplog):
    result = run("1", sandbox=DockerSandbox(image="quant-mcp-missing-image:none"))
    assert result["status"] == "failed" and "pre-flight" in result["error"]
    assert "quant-mcp-missing-image" not in json.dumps(result)
    assert "quant-mcp-missing-image" in caplog.text


def test_artifacts_and_last_output_survive_the_container(run):
    result = run("write_artifact('a.txt', 'kept')\nprint('x' * 50_000)\nprint('last line')")
    assert result["artifacts"] and result["stdout"].endswith("last line\n")
