"""Private parent/child channels for worker processes.

A coding-task worker calls server-owned functions over an inherited socket. End
of file on a channel also means the parent is gone, so children never outlive it.
"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import signal
import socket
import threading
from typing import Any, Awaitable, Callable

MAX_FRAME_BYTES = 64 * 1024 * 1024


def frame(payload: bytes) -> bytes:
    return len(payload).to_bytes(4, "big") + payload


def encode_reply(value: Any = None, error: Exception | None = None) -> bytes:
    if error is not None:
        return json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}",
                           "timed_out": isinstance(error, TimeoutError)}).encode()
    payload = json.dumps({"ok": True, "value": value}).encode()
    if len(payload) > MAX_FRAME_BYTES:
        raise ValueError("Function result exceeds 64 MiB; request less data")
    return payload


async def serve_calls(channel: socket.socket,
                      call: Callable[[str, dict], Awaitable[bytes]], request: bytes) -> None:
    """Send one worker its task, then answer its calls until it closes the channel."""
    channel.setblocking(False)
    reader, writer = await asyncio.open_connection(sock=channel)
    try:
        writer.write(frame(request))
        await writer.drain()
        while True:
            size = int.from_bytes(await reader.readexactly(4), "big")
            request = json.loads(await reader.readexactly(size))
            try:
                reply = await call(request["name"], request["arguments"])
            except Exception as exc:
                reply = encode_reply(error=exc)
            writer.write(frame(reply))
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


def _kill_own_group() -> None:
    os.killpg(os.getpgrp(), signal.SIGKILL)


def exit_with_parent(descriptor: int) -> None:
    """Kill this process group when the parent's end of a pipe closes.

    Call only from a process started in its own session.
    """
    def watch():
        os.read(descriptor, 1)
        _kill_own_group()

    threading.Thread(target=watch, daemon=True, name="parent-watch").start()


class Channel:
    """Child side of a socket pair; the process group ends when the parent does."""

    def __init__(self, descriptor: int):
        self._socket = socket.socket(fileno=descriptor)
        self._frames: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._receive, daemon=True, name="parent-channel").start()

    def _read(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = self._socket.recv(min(size - len(data), 1024 * 1024))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    def _receive(self) -> None:
        # Reading continuously notices a closed channel even during a long call.
        try:
            while True:
                self._frames.put(self._read(int.from_bytes(self._read(4), "big")))
        except (EOFError, OSError):
            _kill_own_group()

    def send(self, payload: bytes) -> None:
        self._socket.sendall(frame(payload))

    def receive(self) -> bytes:
        return self._frames.get()

    def waiting(self) -> bool:
        return not self._frames.empty()


class ServerBridge:
    """Worker side: blocking calls to functions that live in the server process."""

    def __init__(self, descriptor: int):
        self._channel = Channel(descriptor)
        self._lock = threading.Lock()
        self.request_waiting = self._channel.waiting

    def receive_request(self) -> dict:
        """Wait for the task; call once, before any call()."""
        return json.loads(self._channel.receive())

    def call(self, name: str, arguments: dict) -> Any:
        payload = json.dumps({"name": name, "arguments": arguments}).encode()
        if len(payload) > MAX_FRAME_BYTES:
            raise ValueError("Function arguments exceed 64 MiB")
        with self._lock:
            self._channel.send(payload)
            reply = json.loads(self._channel.receive())
        if reply["ok"]:
            return reply["value"]
        raise (TimeoutError if reply["timed_out"] else RuntimeError)(reply["error"])
