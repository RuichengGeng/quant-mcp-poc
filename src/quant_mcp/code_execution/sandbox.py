"""Places to run submitted code. Each launch yields a process speaking runner.py's protocol."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import anyio

RUNNER = Path(__file__).with_name("runner.py")
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
# The Docker client copies these from its own configuration into containers.
PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")


class SandboxUnavailable(Exception):
    """The sandbox could not be created; submitted code did not run."""


async def kill_group(process: asyncio.subprocess.Process) -> None:
    # Shielded: MCP cancellation would otherwise interrupt the cleanup itself.
    with anyio.CancelScope(shield=True):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()


async def _spawn(*command: str, **options) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=MAX_MESSAGE_BYTES, **options,
    )


@dataclass(frozen=True)
class LocalSandbox:
    """A separate process for development. NOT a security boundary."""

    @asynccontextmanager
    async def launch(self, timeout_seconds: float):
        with tempfile.TemporaryDirectory(prefix="mcp-code-") as directory:
            # Isolated mode ignores PYTHONPATH; the environment carries no secrets.
            process = await _spawn(
                sys.executable, "-I", "-u", str(RUNNER), cwd=directory,
                env={"PATH": os.defpath, "LANG": "C.UTF-8", "HOME": directory},
            )
            try:
                yield process
            finally:
                await kill_group(process)


@dataclass(frozen=True)
class DockerSandbox:
    """A disposable container without network, host files, credentials or privileges.

    The image needs python and timeout on its PATH. It is never pulled
    automatically. Libraries installed in the image are importable by the code.
    """

    image: str = "python:3.13-slim"
    memory_mb: int = 512
    cpus: float = 1.0

    def __post_init__(self):
        if not self.image or self.image.startswith("-"):
            raise ValueError("image must be a Docker image name")
        if self.memory_mb < 32 or self.cpus <= 0:
            raise ValueError("memory_mb must be at least 32 and cpus must be positive")

    def _create_command(self, name: str, lifetime: int) -> list[str]:
        proxies = [f"--env={key}=" for upper in PROXY_VARIABLES for key in (upper, upper.lower())]
        return [
            "docker", "create", "--interactive", "--rm", "--pull=never", f"--name={name}",
            "--label=quant-mcp.sandbox=1",
            "--network=none", "--ipc=none", "--read-only", "--workdir=/tmp",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            f"--memory={self.memory_mb}m", f"--memory-swap={self.memory_mb}m",
            f"--cpus={self.cpus}", "--pids-limit=64", "--ulimit=core=0",
            # Otherwise the daemon writes the whole protocol stream to host disk.
            "--log-driver=none", "--env=HOME=/tmp", *proxies,
            # As PID 1, timeout ends the container even if this server is killed.
            # The code runs as an unprivileged child and cannot stop it.
            "--entrypoint=timeout", self.image, "-s", "KILL", str(lifetime),
            "python", "-I", "-u", "-c", RUNNER.read_text(encoding="utf-8"),
        ]

    @staticmethod
    async def _docker(*command: str) -> tuple[int, str]:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        output, _ = await process.communicate()
        return process.returncode, output.decode("utf-8", errors="replace").strip()

    @asynccontextmanager
    async def launch(self, timeout_seconds: float):
        name = f"quant-mcp-{uuid.uuid4().hex}"
        # Creating and starting separately means there is always a known container
        # to remove, whenever a timeout or cancellation arrives.
        create = asyncio.create_task(self._docker(*self._create_command(name, int(timeout_seconds) + 30)))
        process = None
        try:
            try:
                code, output = await asyncio.shield(create)
            except OSError as exc:
                raise SandboxUnavailable(f"docker command unavailable ({type(exc).__name__})") from None
            if code != 0:
                raise SandboxUnavailable(output)
            process = await _spawn("docker", "start", "--attach", "--interactive", name)
            yield process
        finally:
            with anyio.CancelScope(shield=True):
                if process is not None:
                    await kill_group(process)
                await asyncio.wait([create], timeout=30)
                if create.done() and not create.cancelled() and create.exception() is None:
                    removal = asyncio.create_task(self._docker("docker", "rm", "--force", "--volumes", name))
                    await asyncio.wait([removal], timeout=30)


def resolve_sandbox(sandbox) -> LocalSandbox | DockerSandbox:
    if isinstance(sandbox, (LocalSandbox, DockerSandbox)):
        return sandbox
    options = {"local": LocalSandbox, "docker": DockerSandbox}
    if not isinstance(sandbox, str) or sandbox not in options:
        raise ValueError("sandbox must be 'docker', 'local' or a DockerSandbox instance")
    return options[sandbox]()


async def probe(sandbox: LocalSandbox | DockerSandbox, timeout_seconds: float) -> None:
    """Run a trivial program through the real sandbox; raise if it does not work."""
    async with asyncio.timeout(timeout_seconds):
        async with sandbox.launch(timeout_seconds) as process:
            try:
                process.stdin.write(json.dumps({"code": "6 * 7", "functions": []}).encode() + b"\n")
                await process.stdin.drain()
                reply = await process.stdout.readline()
            except ConnectionError:
                reply = b""
            if not reply:
                raise SandboxUnavailable((await process.stderr.read()).decode("utf-8", errors="replace"))
            if json.loads(reply) != {"type": "done", "ok": True, "value": 42}:
                raise SandboxUnavailable("The sandbox returned an unexpected reply")
