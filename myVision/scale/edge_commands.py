"""Control-plane broker for commands sent over edge WebSocket connections."""

from __future__ import annotations

import asyncio
import copy
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_COMMAND_RESULT_STATUSES = ("ok", "error")


class EdgeCommandError(RuntimeError):
    """Base error for edge command broker operations."""


class InvalidEdgeCommandError(EdgeCommandError, ValueError):
    """Raised when edge command input is invalid."""


class EdgeCommandClosedError(EdgeCommandError):
    """Raised when using a closed edge command broker."""


@dataclass(frozen=True, slots=True)
class EdgeCommandOutcome:
    """Final result of one command sent to one edge node."""

    node_id: str
    command_id: str
    status: str
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "command_id": self.command_id,
            "status": self.status,
            "result": copy.deepcopy(self.result),
            "error": self.error,
        }


@dataclass(slots=True)
class _NodeConnection:
    node_id: str
    websocket: Any
    loop: asyncio.AbstractEventLoop
    generation: int
    send_lock: asyncio.Lock | None = None


@dataclass(slots=True)
class _PendingCommand:
    node_id: str
    command_id: str
    name: str
    generation: int
    event: threading.Event = field(default_factory=threading.Event)
    status: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class EdgeCommandBroker:
    """Tracks online edge connections and correlates command results.

    The broker is safe to call from control-plane worker threads. Commands are
    scheduled onto the event loop that owns each edge WebSocket, and waiters
    are completed by matching ``command_result`` messages.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        command_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if not callable(clock):
            raise InvalidEdgeCommandError("clock must be callable")
        if command_id_factory is not None and not callable(command_id_factory):
            raise InvalidEdgeCommandError("command_id_factory must be callable")
        self._clock = clock
        self._command_id_factory = command_id_factory or (
            lambda: f"cmd-{uuid.uuid4().hex}"
        )
        self._lock = threading.RLock()
        self._connections: dict[str, _NodeConnection] = {}
        self._pending: dict[tuple[str, str], _PendingCommand] = {}
        self._generation = 0
        self._closed = False

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def register(
        self,
        node_id: str,
        websocket: Any,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> int:
        """Register or replace the active connection for an edge node."""
        node_id = _validate_node_id(node_id)
        if websocket is None or not hasattr(websocket, "send_json"):
            raise InvalidEdgeCommandError("websocket must provide send_json")
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError as exc:
                raise InvalidEdgeCommandError(
                    "an event loop is required outside async code"
                ) from exc
        with self._lock:
            self._ensure_open_locked()
            self._generation += 1
            generation = self._generation
            previous = self._connections.get(node_id)
            self._connections[node_id] = _NodeConnection(
                node_id=node_id,
                websocket=websocket,
                loop=loop,
                generation=generation,
                send_lock=asyncio.Lock(),
            )
            if previous is not None:
                self._fail_node_pending_locked(
                    node_id,
                    status="offline",
                    error="edge connection was replaced",
                )
        return generation

    def unregister(
        self,
        node_id: str,
        *,
        websocket: Any | None = None,
        generation: int | None = None,
    ) -> bool:
        """Remove a connection and fail commands waiting on it."""
        with self._lock:
            connection = self._connections.get(node_id)
            if connection is None:
                return False
            if generation is not None and connection.generation != generation:
                return False
            if websocket is not None and connection.websocket is not websocket:
                return False
            del self._connections[node_id]
            self._fail_node_pending_locked(
                node_id,
                status="offline",
                error="edge connection disconnected",
            )
            return True

    def is_online(self, node_id: str) -> bool:
        with self._lock:
            return node_id in self._connections and not self._closed

    def online_nodes(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._connections))

    def handle_result(
        self,
        node_id: str,
        message: Mapping[str, Any],
        *,
        websocket: Any | None = None,
        generation: int | None = None,
    ) -> bool:
        """Complete a waiting command when a matching result arrives.

        Returns True when a waiting command was completed. Unknown, duplicate,
        mismatched, or late results are ignored.
        """
        if not isinstance(message, Mapping):
            return False
        command_id = message.get("command_id")
        name = message.get("name")
        if not isinstance(command_id, str) or not command_id.strip():
            return False
        if not isinstance(name, str) or not name.strip():
            return False
        raw_status = message.get("status")
        status = (
            raw_status
            if isinstance(raw_status, str) and raw_status in _COMMAND_RESULT_STATUSES
            else "error"
        )
        raw_result = message.get("result")
        result = (
            copy.deepcopy(dict(raw_result)) if isinstance(raw_result, Mapping) else {}
        )
        raw_error = message.get("error")
        error = raw_error if isinstance(raw_error, str) and raw_error.strip() else None
        if status == "error" and error is None:
            error = "edge command failed"

        with self._lock:
            if self._closed:
                return False
            connection = self._connections.get(node_id)
            if connection is None:
                return False
            if generation is not None and connection.generation != generation:
                return False
            if websocket is not None and connection.websocket is not websocket:
                return False
            pending = self._pending.get((node_id, command_id))
            if pending is None:
                return False
            if pending.generation != connection.generation:
                return False
            if pending.name != name:
                return False
            self._pending.pop((node_id, command_id), None)
            pending.status = status
            pending.result = result
            pending.error = error
            pending.event.set()
            return True

    def send_and_wait(
        self,
        node_ids: Sequence[str],
        name: str,
        payload: Mapping[str, Any],
        *,
        timeout: float = 300.0,
    ) -> dict[str, EdgeCommandOutcome]:
        """Send one command to each node and wait up to one shared deadline."""
        name = _validate_command_name(name)
        if not isinstance(payload, Mapping):
            raise InvalidEdgeCommandError("payload must be a mapping")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise InvalidEdgeCommandError("timeout must be a positive finite number")
        ordered_nodes = _validate_node_ids(node_ids)
        payload_copy = copy.deepcopy(dict(payload))
        outcomes: dict[str, EdgeCommandOutcome] = {}
        pending_by_node: dict[str, _PendingCommand] = {}
        sends: list[tuple[_PendingCommand, asyncio.Future[Any]]] = []

        with self._lock:
            self._ensure_open_locked()
            for node_id in ordered_nodes:
                command_id = self._command_id_factory()
                if not isinstance(command_id, str) or not command_id.strip():
                    raise InvalidEdgeCommandError(
                        "command_id_factory must return a non-empty string"
                    )
                connection = self._connections.get(node_id)
                if connection is None:
                    outcomes[node_id] = EdgeCommandOutcome(
                        node_id=node_id,
                        command_id=command_id,
                        status="offline",
                        error="edge node is offline",
                    )
                    continue
                pending = _PendingCommand(
                    node_id=node_id,
                    command_id=command_id,
                    name=name,
                    generation=connection.generation,
                )
                self._pending[(node_id, command_id)] = pending
                pending_by_node[node_id] = pending
                message = {
                    "type": "command",
                    "command_id": command_id,
                    "name": name,
                    "payload": copy.deepcopy(payload_copy),
                    "issued_at": self._clock(),
                }
                try:
                    future = asyncio.run_coroutine_threadsafe(
                        self._send_command(connection, message),
                        connection.loop,
                    )
                except Exception as exc:  # noqa: BLE001 - connection became unusable
                    self._pending.pop((node_id, command_id), None)
                    pending_by_node.pop(node_id, None)
                    outcomes[node_id] = EdgeCommandOutcome(
                        node_id=node_id,
                        command_id=command_id,
                        status="offline",
                        error=f"failed to schedule command: {exc}",
                    )
                    continue
                sends.append((pending, future))

        deadline = time.monotonic() + float(timeout)
        for pending, future in sends:
            send_failure = self._resolve_send(future, pending, deadline)
            if send_failure is None:
                continue
            status, send_error = send_failure
            with self._lock:
                self._pending.pop((pending.node_id, pending.command_id), None)
                pending_by_node.pop(pending.node_id, None)
            outcomes[pending.node_id] = EdgeCommandOutcome(
                node_id=pending.node_id,
                command_id=pending.command_id,
                status=status,
                error=send_error,
            )

        for node_id, pending in pending_by_node.items():
            remaining = deadline - time.monotonic()
            if remaining > 0:
                pending.event.wait(timeout=remaining)
            with self._lock:
                self._pending.pop((node_id, pending.command_id), None)
                if pending.event.is_set() and pending.status is not None:
                    outcomes[node_id] = EdgeCommandOutcome(
                        node_id=node_id,
                        command_id=pending.command_id,
                        status=pending.status,
                        result=copy.deepcopy(pending.result),
                        error=pending.error,
                    )
                else:
                    outcomes[node_id] = EdgeCommandOutcome(
                        node_id=node_id,
                        command_id=pending.command_id,
                        status="timeout",
                        error="edge command timed out",
                    )

        return {node_id: outcomes[node_id] for node_id in ordered_nodes}

    def close(self) -> None:
        """Fail all pending commands and clear connection registrations."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for pending in list(self._pending.values()):
                pending.status = "offline"
                pending.error = "edge command broker closed"
                pending.event.set()
            self._pending.clear()
            self._connections.clear()

    async def _send_command(
        self, connection: _NodeConnection, message: dict[str, Any]
    ) -> None:
        lock = connection.send_lock
        if lock is None:
            await connection.websocket.send_json(message)
            return
        async with lock:
            await connection.websocket.send_json(message)

    def _resolve_send(
        self,
        future: asyncio.Future[Any],
        pending: _PendingCommand,
        deadline: float,
    ) -> tuple[str, str] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            future.cancel()
            return "timeout", "edge command timed out before send completed"
        try:
            future.result(timeout=remaining)
        except TimeoutError:
            if pending.event.is_set():
                return None
            future.cancel()
            return "timeout", "edge command timed out before send completed"
        except Exception as exc:  # noqa: BLE001 - send failures are offline states
            if pending.event.is_set():
                return None
            return "offline", f"failed to send command: {exc}"
        return None

    def _fail_node_pending_locked(
        self,
        node_id: str,
        *,
        status: str,
        error: str,
    ) -> None:
        for key, pending in list(self._pending.items()):
            if pending.node_id != node_id:
                continue
            self._pending.pop(key, None)
            pending.status = status
            pending.error = error
            pending.event.set()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise EdgeCommandClosedError("edge command broker is closed")


def _validate_node_id(node_id: str) -> str:
    if not isinstance(node_id, str) or not node_id.strip():
        raise InvalidEdgeCommandError("node_id must be a non-empty string")
    return node_id.strip()


def _validate_node_ids(node_ids: Sequence[str]) -> list[str]:
    if isinstance(node_ids, (str, bytes)) or not isinstance(node_ids, Sequence):
        raise InvalidEdgeCommandError("node_ids must be a sequence of node IDs")
    validated: list[str] = []
    seen: set[str] = set()
    for raw in node_ids:
        node_id = _validate_node_id(raw)
        if node_id in seen:
            continue
        seen.add(node_id)
        validated.append(node_id)
    return validated


def _validate_command_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise InvalidEdgeCommandError("name must be a non-empty string")
    return name.strip()


__all__ = [
    "EdgeCommandBroker",
    "EdgeCommandClosedError",
    "EdgeCommandError",
    "EdgeCommandOutcome",
    "InvalidEdgeCommandError",
]
