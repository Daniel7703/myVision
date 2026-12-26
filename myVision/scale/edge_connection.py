"""Edge-initiated outbound control-plane connection and message channels."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast
from urllib.parse import urlsplit, urlunsplit

from myVision.scale.desired_state import (
    EdgeApplyOutcome,
    EdgeDesiredStateApplier,
)
from myVision.scale.node_registry import NodeRegistration
from myVision.scale.reconciler import LocalReconciler

logger = logging.getLogger(__name__)

_PROTOCOL_VERSION = 1
_MAX_COMMAND_CACHE = 1024
_MAX_MESSAGE_SIZE = 8 * 1024 * 1024


class EdgeConnectionError(RuntimeError):
    """Base error for edge channel operations."""


class EdgeConnectionClosedError(EdgeConnectionError):
    """Raised when operating on a closed edge connection client."""


class InvalidEdgeConnectionError(EdgeConnectionError, ValueError):
    """Raised when edge connection configuration or input is invalid."""


class EdgeConnectionProtocolError(EdgeConnectionError):
    """Raised when a peer sends a malformed protocol message."""


@dataclass(frozen=True, slots=True)
class EdgeCommand:
    """Command delivered from the control plane over the active connection."""

    command_id: str
    name: str
    payload: dict[str, Any]
    issued_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "name": self.name,
            "payload": copy.deepcopy(self.payload),
            "issued_at": self.issued_at,
        }


@dataclass(frozen=True, slots=True)
class EdgeCommandResult:
    """Result reported back for one received command."""

    command_id: str
    name: str
    status: str
    result: dict[str, Any]
    error: str | None
    completed_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "name": self.name,
            "status": self.status,
            "result": copy.deepcopy(self.result),
            "error": self.error,
            "completed_at": self.completed_at,
        }


@dataclass(frozen=True, slots=True)
class EdgeConnectionStats:
    """Observable counters and connection state for one edge client."""

    connected: bool
    registered: bool
    connection_attempts: int
    reconnects: int
    registrations_sent: int
    heartbeats_sent: int
    commands_received: int
    commands_succeeded: int
    commands_failed: int
    desired_states_received: int
    desired_states_applied: int
    last_message_at: float | None
    last_heartbeat_at: float | None
    last_error: str | None
    server_session_id: str | None
    applied_desired_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "registered": self.registered,
            "connection_attempts": self.connection_attempts,
            "reconnects": self.reconnects,
            "registrations_sent": self.registrations_sent,
            "heartbeats_sent": self.heartbeats_sent,
            "commands_received": self.commands_received,
            "commands_succeeded": self.commands_succeeded,
            "commands_failed": self.commands_failed,
            "desired_states_received": self.desired_states_received,
            "desired_states_applied": self.desired_states_applied,
            "last_message_at": self.last_message_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_error": self.last_error,
            "server_session_id": self.server_session_id,
            "applied_desired_version": self.applied_desired_version,
        }


@dataclass(slots=True)
class _ConnectionCounters:
    connected: bool = False
    registered: bool = False
    connection_attempts: int = 0
    reconnects: int = 0
    registrations_sent: int = 0
    heartbeats_sent: int = 0
    commands_received: int = 0
    commands_succeeded: int = 0
    commands_failed: int = 0
    desired_states_received: int = 0
    desired_states_applied: int = 0
    last_message_at: float | None = None
    last_heartbeat_at: float | None = None
    last_error: str | None = None
    server_session_id: str | None = None


class EdgeChannelConnection(Protocol):
    """Duplex text channel abstraction used by the edge client."""

    async def send(self, message: str) -> None:
        """Send one encoded protocol message."""

    async def recv(self) -> str | bytes:
        """Receive the next encoded protocol message."""

    async def close(self) -> None:
        """Close the channel."""


class EdgeChannelTransport(Protocol):
    """Factory for new edge-initiated outbound channel connections."""

    async def connect(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        open_timeout: float,
    ) -> EdgeChannelConnection:
        """Open a connection from the edge to the control plane."""


class _WebSocketChannelConnection:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    async def send(self, message: str) -> None:
        await self._connection.send(message)

    async def recv(self) -> str | bytes:
        data = await self._connection.recv()
        return cast(str | bytes, data)

    async def close(self) -> None:
        await self._connection.close()


class WebSocketEdgeChannelTransport:
    """WebSocket transport that always dials out from the edge process."""

    async def connect(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        open_timeout: float,
    ) -> EdgeChannelConnection:
        from websockets.asyncio.client import connect as websocket_connect

        connection = await websocket_connect(
            url,
            additional_headers=dict(headers),
            open_timeout=open_timeout,
            max_size=_MAX_MESSAGE_SIZE,
        )
        return _WebSocketChannelConnection(connection)


CommandHandler = Callable[[EdgeCommand], Any]
DesiredStateHandler = Callable[[dict[str, Any]], Any]
MessageHandler = Callable[[dict[str, Any]], Any]
ConnectedHandler = Callable[[EdgeConnectionStats], Any]


def _normalize_control_plane_url(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidEdgeConnectionError("control_plane_url must be a string")
    normalized = value.strip()
    if not normalized:
        raise InvalidEdgeConnectionError("control_plane_url must not be empty")
    parsed = urlsplit(normalized)
    scheme_map = {
        "ws": "ws",
        "wss": "wss",
        "http": "ws",
        "https": "wss",
    }
    scheme = scheme_map.get(parsed.scheme.lower())
    if scheme is None:
        raise InvalidEdgeConnectionError(
            "control_plane_url must use ws, wss, http, or https"
        )
    if not parsed.netloc:
        raise InvalidEdgeConnectionError("control_plane_url must include a host")
    if parsed.fragment:
        raise InvalidEdgeConnectionError(
            "control_plane_url must not include a fragment"
        )
    return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _validate_positive_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdgeConnectionError(f"{name} must be a number")
    resolved = float(value)
    if not math.isfinite(resolved) or resolved <= 0.0:
        raise InvalidEdgeConnectionError(f"{name} must be finite and positive")
    return resolved


def _validate_non_negative_float(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdgeConnectionError(f"{name} must be a number")
    resolved = float(value)
    if not math.isfinite(resolved) or resolved < 0.0:
        raise InvalidEdgeConnectionError(f"{name} must be finite and non-negative")
    return resolved


def _validate_headers(value: Mapping[str, str] | None) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise InvalidEdgeConnectionError("headers must be a mapping")
    headers: dict[str, str] = {}
    for raw_name, raw_value in value.items():
        if (
            not isinstance(raw_name, str)
            or not raw_name.strip()
            or any(character.isspace() or character == ":" for character in raw_name)
        ):
            raise InvalidEdgeConnectionError(
                "header names must be valid non-empty tokens"
            )
        if (
            not isinstance(raw_value, str)
            or "\r" in raw_name
            or "\n" in raw_name
            or "\r" in raw_value
            or "\n" in raw_value
        ):
            raise InvalidEdgeConnectionError("headers must contain safe string values")
        headers[raw_name] = raw_value
    return headers


def _validate_non_empty_string(value: object, name: str, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise EdgeConnectionProtocolError(f"{name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise EdgeConnectionProtocolError(f"{name} must not be empty")
    if len(normalized) > max_length:
        raise EdgeConnectionProtocolError(f"{name} is too long")
    return normalized


def _optional_positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _validate_optional_timestamp(value: object, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EdgeConnectionProtocolError(f"{name} must be a number or null")
    timestamp = float(value)
    if not math.isfinite(timestamp) or timestamp < 0.0:
        raise EdgeConnectionProtocolError(f"{name} must be finite and non-negative")
    return timestamp


_OUTCOME_STATES = {
    EdgeApplyOutcome.APPLIED: "converged",
    EdgeApplyOutcome.STALE_REJECTED: "stale_rejected",
    EdgeApplyOutcome.CONFIG_REJECTED: "config_rejected",
    EdgeApplyOutcome.APPLY_FAILED: "apply_failed",
}


class EdgeControlPlaneClient:
    """Maintain an edge-initiated durable connection to the control plane.

    The client never opens a listening socket. It dials the configured control
    plane URL, registers the edge identity and capabilities, sends periodic
    heartbeats, applies desired state and reports the outcome, and receives
    commands whose results are sent back over the same outbound connection.
    """

    def __init__(
        self,
        control_plane_url: str,
        registration: NodeRegistration,
        *,
        applier: EdgeDesiredStateApplier | None = None,
        reconciler: LocalReconciler | None = None,
        command_handler: CommandHandler | None = None,
        desired_state_handler: DesiredStateHandler | None = None,
        desired_state_transform: Callable[[dict[str, Any]], Mapping[str, Any]]
        | None = None,
        message_handler: MessageHandler | None = None,
        on_connected: ConnectedHandler | None = None,
        heartbeat_interval: float = 15.0,
        reconnect_initial_delay: float = 0.5,
        reconnect_max_delay: float = 30.0,
        connect_timeout: float = 10.0,
        transport: EdgeChannelTransport | None = None,
        headers: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._url = _normalize_control_plane_url(control_plane_url)
        if not isinstance(registration, NodeRegistration):
            raise InvalidEdgeConnectionError("registration must be a NodeRegistration")
        if applier is not None and not isinstance(applier, EdgeDesiredStateApplier):
            raise InvalidEdgeConnectionError(
                "applier must be an EdgeDesiredStateApplier"
            )
        if applier is not None and applier.node_id != registration.node_id:
            raise InvalidEdgeConnectionError(
                "applier node_id must match the registered node_id"
            )
        if reconciler is not None and not isinstance(reconciler, LocalReconciler):
            raise InvalidEdgeConnectionError("reconciler must be a LocalReconciler")
        if command_handler is not None and not callable(command_handler):
            raise InvalidEdgeConnectionError("command_handler must be callable")
        if desired_state_handler is not None and not callable(desired_state_handler):
            raise InvalidEdgeConnectionError("desired_state_handler must be callable")
        if desired_state_transform is not None and not callable(
            desired_state_transform
        ):
            raise InvalidEdgeConnectionError("desired_state_transform must be callable")
        if message_handler is not None and not callable(message_handler):
            raise InvalidEdgeConnectionError("message_handler must be callable")
        if on_connected is not None and not callable(on_connected):
            raise InvalidEdgeConnectionError("on_connected must be callable")
        if transport is not None and not hasattr(transport, "connect"):
            raise InvalidEdgeConnectionError("transport must provide connect()")
        if not callable(clock):
            raise InvalidEdgeConnectionError("clock must be callable")

        self._registration = registration
        self._applier = applier
        self._reconciler = reconciler
        self._command_handler = command_handler
        self._desired_state_handler = desired_state_handler
        self._desired_state_transform = desired_state_transform
        self._message_handler = message_handler
        self._on_connected = on_connected
        self._heartbeat_interval = _validate_positive_float(
            heartbeat_interval, "heartbeat_interval"
        )
        self._reconnect_initial_delay = _validate_non_negative_float(
            reconnect_initial_delay, "reconnect_initial_delay"
        )
        self._reconnect_max_delay = _validate_positive_float(
            reconnect_max_delay, "reconnect_max_delay"
        )
        if self._reconnect_max_delay < self._reconnect_initial_delay:
            raise InvalidEdgeConnectionError(
                "reconnect_max_delay must be at least reconnect_initial_delay"
            )
        self._connect_timeout = _validate_positive_float(
            connect_timeout, "connect_timeout"
        )
        self._transport: EdgeChannelTransport = (
            WebSocketEdgeChannelTransport() if transport is None else transport
        )
        self._headers = _validate_headers(headers)
        self._clock = clock

        self._counters = _ConnectionCounters()
        self._closed = False
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._connection: EdgeChannelConnection | None = None
        self._stop_event: asyncio.Event | None = None
        self._connected_event: asyncio.Event | None = None
        self._heartbeat_sequence = 0
        self._connection_generation = 0
        self._latest_desired_state: dict[str, Any] | None = None
        self._last_applied_version: int | None = None
        self._processed_commands: OrderedDict[str, dict[str, Any]] = OrderedDict()

    @property
    def control_plane_url(self) -> str:
        return self._url

    @property
    def node_id(self) -> str:
        return self._registration.node_id

    @property
    def registration(self) -> NodeRegistration:
        return self._registration

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def running(self) -> bool:
        return self._running

    @property
    def connected(self) -> bool:
        return self._counters.connected

    @property
    def registered(self) -> bool:
        return self._counters.registered

    @property
    def latest_desired_state(self) -> dict[str, Any] | None:
        if self._latest_desired_state is None:
            return None
        return copy.deepcopy(self._latest_desired_state)

    @property
    def applied_desired_version(self) -> int | None:
        return self._applied_version()

    @property
    def stats(self) -> EdgeConnectionStats:
        counters = self._counters
        return EdgeConnectionStats(
            connected=counters.connected,
            registered=counters.registered,
            connection_attempts=counters.connection_attempts,
            reconnects=counters.reconnects,
            registrations_sent=counters.registrations_sent,
            heartbeats_sent=counters.heartbeats_sent,
            commands_received=counters.commands_received,
            commands_succeeded=counters.commands_succeeded,
            commands_failed=counters.commands_failed,
            desired_states_received=counters.desired_states_received,
            desired_states_applied=counters.desired_states_applied,
            last_message_at=counters.last_message_at,
            last_heartbeat_at=counters.last_heartbeat_at,
            last_error=counters.last_error,
            server_session_id=counters.server_session_id,
            applied_desired_version=self._applied_version(),
        )

    def start(self) -> asyncio.Task[None]:
        """Start the background connection loop and return its asyncio task."""
        if self._closed:
            raise EdgeConnectionClosedError("edge connection client is closed")
        if self._task is not None and not self._task.done():
            raise EdgeConnectionError("edge connection client is already running")
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._task = asyncio.create_task(
            self.run(), name=f"edge-control-plane-{self.node_id}"
        )
        return self._task

    async def run(self) -> None:
        """Run the connect/register/reconnect loop until stopped."""
        if self._closed:
            raise EdgeConnectionClosedError("edge connection client is closed")
        if self._running:
            raise EdgeConnectionError("edge connection client is already running")
        if self._stop_event is None:
            self._stop_event = asyncio.Event()
        if self._connected_event is None:
            self._connected_event = asyncio.Event()
        self._running = True
        attempt_delay = self._reconnect_initial_delay
        stop_event = self._stop_event
        connected_event = self._connected_event
        try:
            while not self._closed and not stop_event.is_set():
                self._counters.connection_attempts += 1
                if self._counters.connection_attempts > 1:
                    self._counters.reconnects += 1
                connection: EdgeChannelConnection | None = None
                try:
                    connection = await self._transport.connect(
                        self._url,
                        headers=self._headers,
                        open_timeout=self._connect_timeout,
                    )
                    self._connection = connection
                    self._connection_generation += 1
                    await self._send_json(
                        connection, self._build_registration_message()
                    )
                    self._counters.registrations_sent += 1
                    self._counters.connected = True
                    self._counters.registered = True
                    self._counters.last_error = None
                    connected_event.set()
                    if self._on_connected is not None:
                        try:
                            callback_result = self._on_connected(self.stats)
                            if inspect.isawaitable(callback_result):
                                await callback_result
                        except Exception:  # noqa: BLE001 - callback must not drop link
                            logger.warning(
                                "Edge connection callback failed for %s",
                                self.node_id,
                                exc_info=True,
                            )
                    attempt_delay = self._reconnect_initial_delay
                    await self._run_connection(connection)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001 - transport errors trigger retry
                    self._counters.last_error = str(err) or type(err).__name__
                    if not self._closed:
                        logger.warning(
                            "Edge control plane connection failed for %s: %s",
                            self.node_id,
                            self._counters.last_error,
                        )
                finally:
                    self._counters.connected = False
                    self._counters.registered = False
                    connected_event.clear()
                    if self._connection is connection:
                        self._connection = None
                    if connection is not None:
                        try:
                            await connection.close()
                        except Exception:  # noqa: BLE001 - best effort close
                            logger.debug(
                                "Ignoring close error for edge channel",
                                exc_info=True,
                            )
                if self._closed or stop_event.is_set():
                    break
                await self._wait_for_reconnect(attempt_delay)
                attempt_delay = min(
                    attempt_delay * 2.0 if attempt_delay > 0.0 else 0.0,
                    self._reconnect_max_delay,
                )
        finally:
            self._running = False
            self._counters.connected = False
            self._counters.registered = False
            connected_event.clear()

    async def wait_connected(self, timeout: float | None = 5.0) -> EdgeConnectionStats:
        """Wait until the outbound connection has sent its registration."""
        if self._closed:
            raise EdgeConnectionClosedError("edge connection client is closed")
        event = self._connected_event
        if event is None or self._task is None:
            raise InvalidEdgeConnectionError(
                "edge connection client has not been started"
            )
        resolved_timeout = (
            None if timeout is None else _validate_positive_float(timeout, "timeout")
        )
        try:
            await asyncio.wait_for(event.wait(), timeout=resolved_timeout)
        except TimeoutError as err:
            raise EdgeConnectionError(
                "timed out waiting for control plane connection"
            ) from err
        return self.stats

    wait_until_connected = wait_connected

    async def send_message(self, message: Mapping[str, Any]) -> None:
        """Send one application message over the current outbound connection."""
        if self._closed:
            raise EdgeConnectionClosedError("edge connection client is closed")
        connection = self._connection
        if connection is None or not self.connected:
            raise EdgeConnectionError("edge connection is not connected")
        if not isinstance(message, Mapping):
            raise InvalidEdgeConnectionError("message must be a mapping")
        await self._send_json(connection, dict(message))

    async def stop(self, timeout: float = 2.0) -> None:
        """Close the outbound connection and stop reconnect attempts."""
        resolved_timeout = _validate_positive_float(timeout, "timeout")
        self._closed = True
        if self._stop_event is not None:
            self._stop_event.set()
        connection = self._connection
        if connection is not None:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001 - best effort close
                logger.debug("Ignoring edge channel stop close error", exc_info=True)
        task = self._task
        if task is not None and not task.done() and task is not asyncio.current_task():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=resolved_timeout)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._counters.connected = False
        self._counters.registered = False
        if self._connected_event is not None:
            self._connected_event.clear()

    def close(self) -> None:
        """Synchronously request shutdown on the client event loop."""
        self._closed = True
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    async def __aenter__(self) -> EdgeControlPlaneClient:
        self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.stop()

    def _timestamp(self) -> float:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidEdgeConnectionError("clock must return a number")
        timestamp = float(value)
        if not math.isfinite(timestamp) or timestamp < 0.0:
            raise InvalidEdgeConnectionError(
                "clock must return a finite non-negative timestamp"
            )
        return timestamp

    def _applied_version(self) -> int | None:
        if self._applier is not None:
            return _optional_positive_int(self._applier.applied_version)
        return self._last_applied_version

    def _build_registration_message(self) -> dict[str, Any]:
        registration = self._registration
        return {
            "type": "register",
            "protocol": _PROTOCOL_VERSION,
            "node_id": registration.node_id,
            "site_id": registration.site_id,
            "version": registration.version,
            "capabilities": registration.capabilities.to_dict(),
            "applied_desired_version": self._applied_version(),
            "request_desired_state": True,
            "sent_at": self._timestamp(),
        }

    def _build_heartbeat_message(self) -> dict[str, Any]:
        self._heartbeat_sequence += 1
        return {
            "type": "heartbeat",
            "node_id": self.node_id,
            "sequence": self._heartbeat_sequence,
            "sent_at": self._timestamp(),
            "applied_desired_version": self._applied_version(),
        }

    async def _run_connection(self, connection: EdgeChannelConnection) -> None:
        receive_task = asyncio.create_task(self._receive_loop(connection))
        heartbeat_task = asyncio.create_task(self._heartbeat_loop(connection))
        try:
            done, pending = await asyncio.wait(
                {receive_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            first_error: BaseException | None = None
            for task in done:
                if task.cancelled():
                    continue
                error = task.exception()
                if error is not None and first_error is None:
                    first_error = error
            if first_error is not None:
                raise first_error
        except asyncio.CancelledError:
            for task in (receive_task, heartbeat_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(receive_task, heartbeat_task, return_exceptions=True)
            raise

    async def _heartbeat_loop(self, connection: EdgeChannelConnection) -> None:
        stop_event = self._stop_event
        while not self._closed and (stop_event is None or not stop_event.is_set()):
            message = self._build_heartbeat_message()
            await self._send_json(connection, message)
            self._counters.heartbeats_sent += 1
            self._counters.last_heartbeat_at = float(message["sent_at"])
            try:
                if stop_event is not None:
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=self._heartbeat_interval
                    )
                else:
                    await asyncio.sleep(self._heartbeat_interval)
            except TimeoutError:
                continue
            break

    async def _receive_loop(self, connection: EdgeChannelConnection) -> None:
        while not self._closed:
            raw = await connection.recv()
            if raw is None or raw == "" or raw == b"":
                raise EdgeConnectionClosedError("edge channel connection closed")
            self._counters.last_message_at = self._timestamp()
            message = self._decode_message(raw)
            await self._handle_message(connection, message)

    async def _handle_message(
        self, connection: EdgeChannelConnection, message: dict[str, Any]
    ) -> None:
        message_type = message.get("type")
        if not isinstance(message_type, str) or not message_type:
            raise EdgeConnectionProtocolError("message type must be a non-empty string")
        if message_type == "registered":
            session_id = message.get("session_id")
            if session_id is not None:
                if not isinstance(session_id, str):
                    raise EdgeConnectionProtocolError(
                        "registered session_id must be a string"
                    )
                self._counters.server_session_id = session_id
            if message.get("node_id") not in (None, self.node_id):
                raise EdgeConnectionProtocolError(
                    "registered acknowledgement targets another node"
                )
            return
        if message_type in ("heartbeat_ack", "pong"):
            return
        if message_type == "ping":
            echo = message.get("echo")
            await self._send_json(connection, {"type": "pong", "echo": echo})
            return
        if message_type == "desired_state":
            if "desired_state" not in message or not isinstance(
                message["desired_state"], Mapping
            ):
                raise EdgeConnectionProtocolError(
                    "desired_state message requires a desired_state mapping"
                )
            await self._handle_desired_state(connection, dict(message["desired_state"]))
            return
        if message_type == "command":
            command = self._parse_command(message)
            await self._handle_command(connection, command)
            return
        if self._message_handler is not None:
            try:
                handled = self._message_handler(copy.deepcopy(message))
                if inspect.isawaitable(handled):
                    await handled
            except Exception:  # noqa: BLE001 - application handler errors are logged
                logger.warning(
                    "Edge message handler failed for type %s on %s",
                    message_type,
                    self.node_id,
                    exc_info=True,
                )
            return
        logger.debug(
            "Ignoring unknown edge channel message type %s for %s",
            message_type,
            self.node_id,
        )

    def _parse_command(self, message: Mapping[str, Any]) -> EdgeCommand:
        command_id = _validate_non_empty_string(message.get("command_id"), "command_id")
        name = _validate_non_empty_string(message.get("name"), "name")
        raw_payload = message.get("payload", {})
        if raw_payload is None:
            raw_payload = {}
        if not isinstance(raw_payload, Mapping):
            raise EdgeConnectionProtocolError("command payload must be a mapping")
        issued_at = _validate_optional_timestamp(message.get("issued_at"), "issued_at")
        return EdgeCommand(
            command_id=command_id,
            name=name,
            payload=copy.deepcopy(dict(raw_payload)),
            issued_at=issued_at,
        )

    async def _handle_command(
        self, connection: EdgeChannelConnection, command: EdgeCommand
    ) -> None:
        self._counters.commands_received += 1
        cached = self._processed_commands.get(command.command_id)
        if cached is not None:
            await self._send_json(connection, copy.deepcopy(cached))
            return
        result_payload: dict[str, Any] = {}
        error: str | None = None
        status = "ok"
        if self._command_handler is None:
            status = "error"
            error = "no command handler configured"
            self._counters.commands_failed += 1
        else:
            try:
                raw_result = self._command_handler(command)
                if inspect.isawaitable(raw_result):
                    raw_result = await raw_result
                if raw_result is None:
                    result_payload = {}
                elif isinstance(raw_result, Mapping):
                    result_payload = copy.deepcopy(dict(raw_result))
                else:
                    raise InvalidEdgeConnectionError(
                        "command handler must return a mapping or null"
                    )
                self._counters.commands_succeeded += 1
            except Exception as err:  # noqa: BLE001 - handler failures become results
                status = "error"
                error = str(err) or type(err).__name__
                result_payload = {}
                self._counters.commands_failed += 1
        result = EdgeCommandResult(
            command_id=command.command_id,
            name=command.name,
            status=status,
            result=result_payload,
            error=error,
            completed_at=self._timestamp(),
        )
        message = {
            "type": "command_result",
            "node_id": self.node_id,
            **result.to_dict(),
        }
        self._processed_commands[command.command_id] = copy.deepcopy(message)
        while len(self._processed_commands) > _MAX_COMMAND_CACHE:
            self._processed_commands.popitem(last=False)
        await self._send_json(connection, message)

    async def _handle_desired_state(
        self, connection: EdgeChannelConnection, payload: dict[str, Any]
    ) -> None:
        self._counters.desired_states_received += 1
        timestamp = self._timestamp()
        desired_version = _optional_positive_int(payload.get("desired_version"))
        applied_version: int | None = self._applied_version()
        outcome = "received"
        state = "pending"
        error: str | None = None
        extra_result: dict[str, Any] | None = None

        if self._desired_state_transform is not None:
            try:
                transformed = self._desired_state_transform(copy.deepcopy(payload))
                if not isinstance(transformed, Mapping):
                    raise InvalidEdgeConnectionError(
                        "desired_state_transform must return a mapping"
                    )
                payload = copy.deepcopy(dict(transformed))
                desired_version = _optional_positive_int(payload.get("desired_version"))
            except Exception as err:  # noqa: BLE001 - report rejected desired state
                outcome = EdgeApplyOutcome.CONFIG_REJECTED.value
                state = "config_rejected"
                error = str(err) or type(err).__name__
                rejected_report = {
                    "type": "desired_state_report",
                    "node_id": self.node_id,
                    "desired_version": desired_version,
                    "applied_version": applied_version,
                    "outcome": outcome,
                    "state": state,
                    "error": error,
                    "reported_at": timestamp,
                }
                await self._send_json(connection, rejected_report)
                return

        self._latest_desired_state = copy.deepcopy(payload)

        if self._applier is not None:
            callback = None
            if self._reconciler is not None:
                reconciler = self._reconciler

                def _reconcile_applied(state_payload: dict[str, Any]) -> None:
                    reconciler.reconcile(state_payload)

                callback = _reconcile_applied
            try:
                result = self._applier.apply(
                    payload, apply_callback=callback, now=timestamp
                )
                desired_version = result.desired_version
                applied_version = result.applied_version
                outcome = result.outcome.value
                state = _OUTCOME_STATES.get(result.outcome, result.outcome.value)
                error = result.error
                if result.outcome is EdgeApplyOutcome.APPLIED:
                    self._counters.desired_states_applied += 1
                    self._last_applied_version = result.desired_version
            except Exception as err:  # noqa: BLE001 - report rejected desired state
                outcome = EdgeApplyOutcome.CONFIG_REJECTED.value
                state = "config_rejected"
                error = str(err) or type(err).__name__
                applied_version = self._applied_version()
        elif self._reconciler is not None:
            try:
                reconciled = self._reconciler.reconcile(payload)
                outcome = "applied"
                state = "converged"
                applied_version = _optional_positive_int(reconciled.applied_version)
                if applied_version is not None:
                    self._last_applied_version = applied_version
                self._counters.desired_states_applied += 1
            except Exception as err:  # noqa: BLE001 - report apply failure
                outcome = "apply_failed"
                state = "apply_failed"
                error = str(err) or type(err).__name__
                applied_version = self._applied_version()
        elif self._desired_state_handler is not None:
            try:
                raw_result = self._desired_state_handler(copy.deepcopy(payload))
                if inspect.isawaitable(raw_result):
                    raw_result = await raw_result
                if raw_result is None:
                    extra_result = None
                elif isinstance(raw_result, Mapping):
                    extra_result = copy.deepcopy(dict(raw_result))
                else:
                    raise InvalidEdgeConnectionError(
                        "desired_state_handler must return a mapping or null"
                    )
                outcome = "applied"
                state = "converged"
                applied_version = desired_version
                if desired_version is not None:
                    self._last_applied_version = desired_version
                self._counters.desired_states_applied += 1
            except Exception as err:  # noqa: BLE001 - report apply failure
                outcome = "apply_failed"
                state = "apply_failed"
                error = str(err) or type(err).__name__
                applied_version = self._applied_version()

        report: dict[str, Any] = {
            "type": "desired_state_report",
            "node_id": self.node_id,
            "desired_version": desired_version,
            "applied_version": applied_version,
            "outcome": outcome,
            "state": state,
            "error": error,
            "reported_at": timestamp,
        }
        if extra_result is not None:
            report["result"] = extra_result
        await self._send_json(connection, report)

    def _decode_message(self, raw: str | bytes) -> dict[str, Any]:
        if isinstance(raw, bytes):
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as err:
                raise EdgeConnectionProtocolError(
                    "edge channel message is not valid UTF-8"
                ) from err
        elif isinstance(raw, str):
            text = raw
        else:
            raise EdgeConnectionProtocolError(
                "edge channel message must be text or bytes"
            )
        try:
            decoded = json.loads(text)
        except (TypeError, ValueError) as err:
            raise EdgeConnectionProtocolError(
                "edge channel message is not valid JSON"
            ) from err
        if not isinstance(decoded, Mapping):
            raise EdgeConnectionProtocolError("edge channel message must be an object")
        if not all(isinstance(key, str) for key in decoded):
            raise EdgeConnectionProtocolError(
                "edge channel message keys must be strings"
            )
        return dict(decoded)

    async def _send_json(
        self, connection: EdgeChannelConnection, message: Mapping[str, Any]
    ) -> None:
        try:
            encoded = json.dumps(
                message,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
                ensure_ascii=False,
            )
        except (TypeError, ValueError) as err:
            raise InvalidEdgeConnectionError(
                "outbound edge channel message is not JSON serializable"
            ) from err
        await connection.send(encoded)

    async def _wait_for_reconnect(self, delay: float) -> None:
        if delay <= 0.0:
            await asyncio.sleep(0)
            return
        stop_event = self._stop_event
        if stop_event is None:
            await asyncio.sleep(delay)
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except TimeoutError:
            pass
