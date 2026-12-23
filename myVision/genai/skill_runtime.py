"""The Frigate-side runtime for process skills.

A process skill is a skill whose front matter declares runtime capabilities and
whose directory holds an executable `run` entry point. This module starts that
entry point as its own process, speaks a versioned line protocol with it over
the standard streams, and keeps every failure of one skill away from the other
skills and from the chat session.

The runtime grants a skill nothing but its own directory and the inputs it
stages for one request. It never hands over the run token, camera credentials,
the config root path or a database connection, and it offers no channel that
would let a skill change Frigate state: a skill that needs tools or write
access has to go through the existing harness contract.
"""

import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from myVision.const import CONFIG_DIR, DEFAULT_DB_PATH
from myVision.genai.agent_skills import (
    Skill,
    SkillParameterError,
    _inside,
    default_roots,
    validate_parameter_values,
)
from myVision.genai.skill_capabilities import CAPABILITY_CATALOG, FILE_INPUTS

logger = logging.getLogger(__name__)

# The protocol the runtime speaks. A skill declares the version it speaks in
# its ready event, and the runtime accepts the same major version with a minor
# version it already knows. Every message after the ready event has to carry
# the version that was agreed on.
PROTOCOL_MAJOR = 1
PROTOCOL_MINOR = 0

# The file a process skill is started with, relative to its directory.
ENTRY_POINT = "run"

# The only environment variables a skill process inherits.
ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "TZ")

# What the runtime sends to a skill.
EVENT_REQUEST = "request"
EVENT_INPUT_GRANTED = "input_granted"
EVENT_INPUT_DENIED = "input_denied"
EVENT_SHUTDOWN = "shutdown"

# What a skill sends to the runtime.
EVENT_READY = "ready"
EVENT_RESULT = "result"
EVENT_ERROR = "error"
EVENT_STATS = "stats"
EVENT_INPUT_REQUEST = "input_request"

MAX_REASON_LENGTH = 400
MAX_INPUT_NAME_LENGTH = 128
READ_CHUNK_BYTES = 65536

# How much longer than the message size limit a line may be before the runtime
# stops reading it as a whole. A line that long cannot be a protocol message,
# so it is treated as log output instead of being parsed.
OVERSIZED_LINE_FACTOR = 4

# The bootstrap sets the resource limits of a skill process and then replaces
# itself with the entry point, so the limits are in place before any skill code
# runs and no fork hook is needed in a threaded process.
_BOOTSTRAP = """
import os
import resource
import sys

entry, memory, cpu, file_size = sys.argv[1:5]

# The CPU limit keeps one second between the soft and the hard limit, so a
# process that runs out of CPU time is ended by the signal the runtime can
# name instead of by SIGKILL.
for which, value, grace in (
    (resource.RLIMIT_AS, int(memory), 0),
    (resource.RLIMIT_CPU, int(cpu), 1),
    (resource.RLIMIT_FSIZE, int(file_size), 0),
):
    _soft, hard = resource.getrlimit(which)
    soft = value

    if hard != resource.RLIM_INFINITY:
        soft = min(value, hard)

    limit = soft + grace

    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)

    resource.setrlimit(which, (soft, limit))

os.execv(entry, [entry])
"""


class SkillRuntimeError(Exception):
    """A process skill that cannot serve a request."""


class SkillUnavailableError(SkillRuntimeError):
    """A process skill that is not running or refused to start."""


class SkillRequestError(SkillRuntimeError):
    """A request that was refused, dropped or failed."""


class SkillPathError(SkillRuntimeError):
    """A path that leaves what the runtime grants to a skill."""


@dataclass(frozen=True)
class RuntimeLimits:
    """The limits the runtime applies to every process skill.

    Attributes:
        startup_timeout: Seconds a skill has to send its ready event.
        request_timeout: Seconds a skill has to answer one attempt.
        shutdown_grace: Seconds a skill has to exit after it is asked to stop.
        max_message_bytes: The largest protocol message read or written.
        max_log_bytes: The amount of skill log output the runtime keeps.
        max_log_line_bytes: The largest single log line the runtime keeps.
        max_stats_bytes: The amount of stats events the runtime keeps.
        max_retries: How often a retryable error is retried.
        max_pending_events: The events a skill may send without an answer.
        memory_bytes: The address space a skill process may use.
        cpu_seconds: The CPU time a skill process may use.
        max_file_bytes: The size of a file a skill process may write.
    """

    startup_timeout: float = 10.0
    request_timeout: float = 30.0
    shutdown_grace: float = 2.0
    max_message_bytes: int = 1024 * 1024
    max_log_bytes: int = 256 * 1024
    max_log_line_bytes: int = 4096
    max_stats_bytes: int = 64 * 1024
    max_retries: int = 1
    max_pending_events: int = 64
    memory_bytes: int = 2 * 1024 * 1024 * 1024
    cpu_seconds: int = 600
    max_file_bytes: int = 256 * 1024 * 1024


@dataclass(frozen=True)
class SkillInput:
    """One file the caller grants to a skill for a request.

    Attributes:
        name: The label the skill sees for the input.
        path: The file on the Frigate side the runtime copies.
    """

    name: str
    path: Path


@dataclass(frozen=True)
class SkillResult:
    """What a skill answered.

    Attributes:
        output: The output of the result event, unchanged.
        attempts: How many times the request was sent to the skill.
    """

    output: Any
    attempts: int


@dataclass(frozen=True)
class SkillState:
    """What the runtime knows about one process skill.

    Attributes:
        name: The skill name.
        available: Whether the skill can serve a request right now.
        reason: Why the skill is not available, in readable words.
        protocol: The protocol version the skill and the runtime agreed on.
        declared_capabilities: The capabilities the manifest declares.
        ready_capabilities: The capabilities the skill declared when it started.
        capabilities: The capabilities the runtime enabled for the skill.
        busy: Whether a request is in flight.
        stats: The stats events the runtime kept, for diagnostics only.
        stats_dropped: How many stats events the runtime did not keep.
        log_lines: The log output the runtime kept, for diagnostics only.
        log_bytes: The amount of log output the runtime kept.
        log_dropped_bytes: The amount of log output the runtime dropped.
    """

    name: str
    available: bool
    reason: str | None
    protocol: str | None
    declared_capabilities: tuple[str, ...]
    ready_capabilities: tuple[str, ...]
    capabilities: tuple[str, ...]
    busy: bool
    stats: tuple[Mapping[str, Any], ...] = ()
    stats_dropped: int = 0
    log_lines: tuple[str, ...] = ()
    log_bytes: int = 0
    log_dropped_bytes: int = 0


@dataclass(frozen=True)
class _Event:
    """One validated protocol event of a skill.

    Attributes:
        type: The event type.
        payload: The whole message.
    """

    type: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class _Signal:
    """Why a skill stopped serving.

    Attributes:
        reason: The readable reason.
    """

    reason: str


class _OversizedLine(Exception):
    """A line that is longer than a reader keeps.

    Attributes:
        dropped: How many bytes of the line were dropped.
    """

    def __init__(self, dropped: int) -> None:
        super().__init__(dropped)
        self.dropped = dropped


class _LineReader:
    """Split a byte stream into lines without buffering an unbounded line.

    Attributes:
        _stream: The stream to read.
        _ceiling: The longest line the reader keeps whole.
        _buffer: The bytes of the line that is still incomplete.
        _oversized: Whether the current line already passed the ceiling.
        _dropped: How many bytes of the current line were dropped.
    """

    def __init__(self, stream: asyncio.StreamReader, ceiling: int) -> None:
        self._stream = stream
        self._ceiling = ceiling
        self._buffer = bytearray()
        self._oversized = False
        self._dropped = 0

    async def readline(self) -> bytes | None:
        """Return the next line without its newline, or None at the end.

        Returns:
            The line, or None once the stream has ended without a last line.

        Raises:
            _OversizedLine: If the line is longer than the ceiling. The rest of
                the line is dropped and the reader is ready for the next one.
        """
        while True:
            index = self._buffer.find(b"\n")
            if index >= 0:
                if self._oversized:
                    dropped = self._dropped + index + 1
                    del self._buffer[: index + 1]
                    self._start_next_line()
                    raise _OversizedLine(dropped)

                line = bytes(self._buffer[:index])
                del self._buffer[: index + 1]
                return line

            if not self._oversized and len(self._buffer) > self._ceiling:
                self._oversized = True
                self._dropped = len(self._buffer)
                self._buffer.clear()

            chunk = await self._stream.read(READ_CHUNK_BYTES)
            if not chunk:
                if self._oversized:
                    dropped = self._dropped
                    self._start_next_line()
                    raise _OversizedLine(dropped)

                if not self._buffer:
                    return None

                line = bytes(self._buffer)
                self._buffer.clear()
                return line

            if not self._oversized:
                self._buffer.extend(chunk)
                continue

            index = chunk.find(b"\n")
            if index < 0:
                self._dropped += len(chunk)
                continue

            self._buffer.extend(chunk[index + 1 :])
            dropped = self._dropped + index + 1
            self._start_next_line()
            raise _OversizedLine(dropped)

    def _start_next_line(self) -> None:
        """Forget the line that was dropped and read the next one."""
        self._oversized = False
        self._dropped = 0


def _readable(text: str) -> str:
    """Return a reason of bounded length on a single line.

    Args:
        text: The reason to make readable.

    Returns:
        The reason with its whitespace collapsed and its length bounded.
    """
    collapsed = " ".join(str(text).split())

    if len(collapsed) > MAX_REASON_LENGTH:
        return f"{collapsed[: MAX_REASON_LENGTH - 3]}..."

    return collapsed


def _parse_protocol(value: str) -> tuple[int, int] | None:
    """Return the major and minor version of a protocol version.

    Args:
        value: The version a skill declares, such as `1.0`.

    Returns:
        The major and minor version, or None when the version is unreadable.
    """
    parts = value.split(".")

    if len(parts) != 2 or not all(part.isascii() and part.isdigit() for part in parts):
        return None

    return int(parts[0]), int(parts[1])


def _names(values: Iterable[str]) -> str:
    """Return capability names for a readable reason.

    Args:
        values: The capability names.

    Returns:
        The names separated by commas, or a readable phrase when there is none.
    """
    return ", ".join(values) or "no capability"


def _contained(root: Path, path: Path) -> bool:
    """Return whether a path stays inside a root, following symlinks.

    Args:
        root: The directory the path has to stay inside.
        path: The path to check.

    Returns:
        Whether the resolved path is the root or below it. A path that cannot
        be resolved is never inside.
    """
    try:
        return _inside(root, path)
    except (OSError, ValueError):
        return False


def _safe_suffix(source: Path) -> str:
    """Return the file suffix of a source when it is safe to reuse.

    Args:
        source: The file the runtime copies.

    Returns:
        The suffix of the file, or an empty string when it is not a short
        alphanumeric suffix.
    """
    suffix = source.suffix

    if suffix.startswith(".") and suffix[1:].isascii() and suffix[1:].isalnum():
        return suffix if len(suffix) <= 16 else ""

    return ""


def _child_environment() -> dict[str, str]:
    """Return the environment a skill process gets.

    Returns:
        The allowlisted variables of the Frigate process and nothing else, so
        no secret, token or path of Frigate reaches a skill.
    """
    return {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}


def _exit_reason(code: int | None) -> str:
    """Return a readable reason for the end of a skill process.

    Args:
        code: The exit code of the process, negative for a signal.

    Returns:
        The reason the process is no longer serving.
    """
    if code is None:
        return "the skill process ended unexpectedly"

    if code >= 0:
        return f"the skill process ended unexpectedly (exit code {code})"

    number = -code

    try:
        name = signal.Signals(number).name
    except ValueError:
        return f"the skill process ended unexpectedly (signal {number})"

    if name == "SIGXCPU":
        return "the skill process exceeded its CPU time limit"

    if name == "SIGXFSZ":
        return "the skill process exceeded its file size limit"

    if name == "SIGKILL":
        return "the skill process was killed"

    return f"the skill process ended unexpectedly ({name})"


def _entry_point(skill: Skill) -> Path:
    """Return the entry point of a process skill.

    Args:
        skill: The skill to start.

    Returns:
        The resolved path of the entry point.

    Raises:
        SkillUnavailableError: If the entry point is missing, is not a regular
            executable script, or resolves outside the skill directory.
    """
    directory = skill.directory
    candidate = directory / ENTRY_POINT

    if not _contained(directory, candidate):
        raise SkillUnavailableError(
            "the run entry point resolves outside the skill directory"
        )

    if not candidate.is_file():
        raise SkillUnavailableError("the skill has no run entry point")

    if not os.access(candidate, os.X_OK):
        raise SkillUnavailableError("the run entry point is not executable")

    try:
        with candidate.open("rb") as handle:
            opening = handle.read(2)
    except OSError:
        raise SkillUnavailableError("the run entry point cannot be read") from None

    if opening != b"#!":
        raise SkillUnavailableError(
            "the run entry point is not a script with a shebang line"
        )

    return candidate.resolve()


def _ready_problem(payload: Mapping[str, Any]) -> str | None:
    """Return why a ready event is not valid, or None when it is.

    Args:
        payload: The ready event of a skill.

    Returns:
        The readable problem, or None when the event is valid.
    """
    capabilities = payload.get("capabilities")

    if not isinstance(capabilities, list) or not all(
        isinstance(name, str) and name.strip() for name in capabilities
    ):
        return "the ready event does not declare a list of capability names"

    return None


def _default_denied_roots() -> tuple[Path, ...]:
    """Return the directories the runtime never grants as input.

    Returns:
        The config root, the database and every skills root.
    """
    roots = [Path(CONFIG_DIR), Path(DEFAULT_DB_PATH)]
    roots.extend(root.path for root in default_roots())
    return tuple(roots)


class _SkillProcess:
    """One running process skill.

    Attributes:
        skill: The skill the process was started for.
        name: The skill name.
    """

    def __init__(
        self,
        skill: Skill,
        staging: Path,
        limits: RuntimeLimits,
        supported: frozenset[str],
        denied_roots: tuple[Path, ...],
    ) -> None:
        self.skill = skill
        self.name = skill.name
        self._staging = staging
        self._limits = limits
        self._supported = supported
        self._denied_roots = denied_roots
        self._process: asyncio.subprocess.Process | None = None
        # One slot more than the runtime accepts, so the reason a skill stops
        # serving always fits.
        self._events: asyncio.Queue[_Event | _Signal] = asyncio.Queue(
            maxsize=limits.max_pending_events + 1
        )
        self._tasks: list[asyncio.Task[None]] = []
        self._supervisor: asyncio.Task[None] | None = None
        self._protocol: str | None = None
        self._ready_capabilities: tuple[str, ...] = ()
        self._capabilities: tuple[str, ...] = ()
        self._available = False
        self._reason: str | None = None
        self._stopped = False
        self._busy = False
        # A request is open from the moment it is sent until the skill answers
        # it with a result or an error, so an event that arrives outside that
        # window is never part of a request.
        self._open = False
        self._input_dir: Path | None = None
        self._request_capabilities: frozenset[str] = frozenset()
        self._stats: deque[tuple[dict[str, Any], int]] = deque()
        self._stats_bytes = 0
        self._stats_dropped = 0
        self._log_lines: deque[str] = deque()
        self._log_bytes = 0
        self._log_dropped_bytes = 0
        self._log_hint_logged = False

    async def start(self) -> None:
        """Start the process and wait until it can serve a request.

        Raises:
            SkillUnavailableError: If the entry point is not usable, the process
                cannot be started, it does not become ready in time, it speaks
                an unsupported protocol version, or it leaves no capability the
                runtime can enable.
        """
        try:
            entry = _entry_point(self.skill)
        except SkillUnavailableError as err:
            self._signal(str(err), category="entry_point")
            raise

        if not sys.executable:
            self._signal(
                "the runtime has no interpreter to start the skill with",
                category="start",
            )
            raise SkillUnavailableError(self._reason or "the runtime cannot start")

        try:
            self._process = await self._spawn(entry)
        except OSError as err:
            self._signal(
                f"the skill could not be started: {err.strerror or 'the entry point could not be run'}",
                category="start",
            )
            raise SkillUnavailableError(
                self._reason or "the skill could not be started"
            ) from None

        self._tasks.append(
            asyncio.create_task(self._read_stdout(), name=f"skill-{self.name}-stdout")
        )
        self._tasks.append(
            asyncio.create_task(self._read_stderr(), name=f"skill-{self.name}-stderr")
        )
        self._supervisor = asyncio.create_task(
            self._supervise(), name=f"skill-{self.name}-supervisor"
        )

        try:
            item = await asyncio.wait_for(
                self._events.get(), self._limits.startup_timeout
            )
        except TimeoutError:
            self._signal(
                f"the skill did not become ready within {self._limits.startup_timeout:g} seconds",
                category="timeout",
            )
            await self._shutdown_process()
            raise SkillUnavailableError(
                self._reason or "the skill did not become ready"
            ) from None

        if isinstance(item, _Signal):
            await self._shutdown_process()
            raise SkillUnavailableError(item.reason)

        if item.type != EVENT_READY:
            self._stop_serving(
                "protocol error: the skill did not send a ready event", "handshake"
            )
            await self._shutdown_process()
            raise SkillUnavailableError(
                self._reason or "the skill did not send a ready event"
            )

        ready = tuple(
            dict.fromkeys(name.strip() for name in item.payload["capabilities"])
        )
        enabled = tuple(
            name
            for name in self.skill.capabilities
            if name in self._supported and name in ready
        )

        if not enabled:
            self._signal(
                f"the skill declares {_names(self.skill.capabilities)} and supports "
                f"{_names(ready)}, which leaves no capability this runtime can enable",
                category="handshake",
            )
            await self._shutdown_process()
            raise SkillUnavailableError(self._reason or "no capability can be enabled")

        self._ready_capabilities = ready
        self._capabilities = enabled
        self._available = True
        logger.info(
            "The process skill %s is ready with protocol %s and capabilities %s",
            self.name,
            self._protocol,
            _names(enabled),
        )

    async def stop(self) -> None:
        """Stop the process and everything it started."""
        if self._stopped:
            return

        self._signal("the skill was stopped", stopped=True)
        await self._shutdown_process()

    async def request(
        self,
        *,
        payload: Any = None,
        inputs: Sequence[SkillInput] = (),
        capabilities: Sequence[str] = (),
        parameters: Mapping[str, Any] | None = None,
    ) -> SkillResult:
        """Send one request to the skill and wait for its result.

        Args:
            payload: The request payload the skill receives.
            inputs: The files the runtime stages for this request.
            capabilities: The capabilities this request asks for.
            parameters: The saved parameter values, checked against the manifest.

        Returns:
            The output of the skill.

        Raises:
            SkillUnavailableError: If the skill is not available, or stops while
                the request is in flight.
            SkillRequestError: If the request is refused, dropped or fails.
        """
        if not self._available:
            raise SkillUnavailableError(self._reason or "the skill is not running")

        if self._busy:
            raise SkillRequestError(
                "the skill is busy with another request, so this request was dropped"
            )

        self._busy = True

        try:
            return await self._run_request(payload, inputs, capabilities, parameters)
        except asyncio.CancelledError:
            self._stop_serving("the request was cancelled", "cancelled")
            raise
        finally:
            self._busy = False
            self._open = False
            self._input_dir = None
            self._request_capabilities = frozenset()

    def state(self) -> SkillState:
        """Return what the runtime knows about the skill."""
        return SkillState(
            name=self.name,
            available=self._available,
            reason=self._reason,
            protocol=self._protocol,
            declared_capabilities=self.skill.capabilities,
            ready_capabilities=self._ready_capabilities,
            capabilities=self._capabilities,
            busy=self._busy,
            stats=tuple(dict(event) for event, _size in self._stats),
            stats_dropped=self._stats_dropped,
            log_lines=tuple(self._log_lines),
            log_bytes=self._log_bytes,
            log_dropped_bytes=self._log_dropped_bytes,
        )

    async def _spawn(self, entry: Path) -> asyncio.subprocess.Process:
        """Start the entry point with the limits and environment of a skill.

        Args:
            entry: The entry point to run.

        Returns:
            The started process.
        """
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _BOOTSTRAP,
            str(entry),
            str(self._limits.memory_bytes),
            str(self._limits.cpu_seconds),
            str(self._limits.max_file_bytes),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.skill.directory),
            env=_child_environment(),
            start_new_session=True,
        )

    async def _run_request(
        self,
        payload: Any,
        inputs: Sequence[SkillInput],
        capabilities: Sequence[str],
        parameters: Mapping[str, Any] | None,
    ) -> SkillResult:
        """Drive one request from the first attempt to its result.

        Args:
            payload: The request payload the skill receives.
            inputs: The files the runtime stages for this request.
            capabilities: The capabilities this request asks for.
            parameters: The saved parameter values, checked against the manifest.

        Returns:
            The output of the skill.
        """
        wanted = tuple(dict.fromkeys(capabilities))

        for name in wanted:
            if name not in self._capabilities:
                raise SkillRequestError(
                    f"the skill does not provide the {name} capability"
                )

        if inputs and FILE_INPUTS not in wanted:
            raise SkillRequestError(
                "the request grants input files without asking for the "
                f"{FILE_INPUTS} capability"
            )

        try:
            values = validate_parameter_values(self.skill, parameters or {})
        except SkillParameterError as err:
            raise SkillRequestError(_readable(str(err))) from None

        input_dir: Path | None = None
        staged: list[dict[str, str]] = []

        if inputs:
            try:
                input_dir = Path(
                    tempfile.mkdtemp(prefix=f"{self.name}-", dir=self._staging)
                )
            except OSError:
                raise SkillRequestError(
                    "the runtime could not stage the inputs of the request"
                ) from None

            for index, item in enumerate(inputs):
                staged.append(
                    {
                        "name": item.name,
                        "path": str(self._stage(item, index, input_dir)),
                    }
                )

        self._input_dir = input_dir
        self._request_capabilities = frozenset(wanted)

        try:
            attempt = 0

            while True:
                attempt += 1
                identifier = uuid4().hex
                self._open = True
                await self._send(
                    {
                        "protocol": self._protocol,
                        "type": EVENT_REQUEST,
                        "id": identifier,
                        "capabilities": list(wanted),
                        "parameters": values,
                        "input": payload,
                        "inputs": staged,
                    }
                )
                deadline = (
                    asyncio.get_running_loop().time() + self._limits.request_timeout
                )

                while True:
                    event = await self._next_event(deadline)

                    if event.type == EVENT_INPUT_REQUEST:
                        await self._answer_input_request(identifier, event.payload)
                        continue

                    if event.type == EVENT_RESULT:
                        if event.payload["id"] != identifier:
                            raise self._give_up(
                                "protocol error: the result event answers a "
                                "request the runtime did not send",
                                "protocol",
                            )

                        return SkillResult(
                            output=event.payload["output"], attempts=attempt
                        )

                    named = event.payload.get("id")
                    if named is not None and named != identifier:
                        raise self._give_up(
                            "protocol error: the error event names a request the "
                            "runtime did not send",
                            "protocol",
                        )

                    message = _readable(event.payload["message"])

                    if event.payload.get("retryable") is not True:
                        raise self._give_up(
                            f"the skill reported a fatal error: {message}",
                            "skill_error",
                        )

                    if attempt > self._limits.max_retries:
                        raise SkillRequestError(
                            f"the skill still failed after {attempt} attempts: {message}"
                        )

                    break
        finally:
            if input_dir is not None:
                shutil.rmtree(input_dir, ignore_errors=True)

    async def _next_event(self, deadline: float) -> _Event:
        """Return the next protocol event of the skill before the deadline.

        Args:
            deadline: The loop time the attempt runs out at.

        Returns:
            The next event of the skill.

        Raises:
            SkillUnavailableError: If the skill stops serving or runs out of time.
        """
        remaining = deadline - asyncio.get_running_loop().time()

        if remaining <= 0:
            raise self._give_up(self._timeout_reason(), "timeout")

        try:
            item = await asyncio.wait_for(self._events.get(), remaining)
        except TimeoutError:
            raise self._give_up(self._timeout_reason(), "timeout") from None

        if isinstance(item, _Signal):
            raise SkillUnavailableError(item.reason)

        return item

    def _timeout_reason(self) -> str:
        """Return why an attempt ran out of time."""
        return (
            f"the skill did not answer within {self._limits.request_timeout:g} seconds"
        )

    async def _answer_input_request(
        self, identifier: str, payload: Mapping[str, Any]
    ) -> None:
        """Grant or deny a path the skill asks to read.

        Args:
            identifier: The request the skill is answering.
            payload: The input request event.

        Raises:
            SkillUnavailableError: If the request cannot be answered or names a
                request the runtime did not send.
        """
        if payload["id"] != identifier:
            raise self._give_up(
                "protocol error: the input request names a request the runtime "
                "did not send",
                "protocol",
            )

        requested = payload["path"]
        reason: str | None = None
        granted: Path | None = None

        try:
            resolved = self._resolve_granted_path(requested)
        except SkillPathError as err:
            reason = str(err)
        else:
            input_dir = self._input_dir

            if (
                input_dir is not None
                and _contained(input_dir, resolved)
                and FILE_INPUTS not in self._request_capabilities
            ):
                reason = "this request does not grant input files"
            else:
                granted = resolved

        if granted is not None:
            await self._send(
                {
                    "protocol": self._protocol,
                    "type": EVENT_INPUT_GRANTED,
                    "id": identifier,
                    "path": str(granted),
                }
            )
            return

        logger.debug("The process skill %s was denied a path: %s", self.name, reason)
        await self._send(
            {
                "protocol": self._protocol,
                "type": EVENT_INPUT_DENIED,
                "id": identifier,
                "path": requested,
                "reason": reason or "the path is not allowed",
            }
        )

    def _resolve_granted_path(self, requested: str) -> Path:
        """Return the path a skill may read, or refuse it.

        Args:
            requested: The path the skill asked for.

        Returns:
            The resolved path the skill may read.

        Raises:
            SkillPathError: If the path leaves the skill directory or the input
                directory the runtime staged for this request.
        """
        if "\x00" in requested:
            raise SkillPathError("the path is not a valid path")

        if ".." in PurePosixPath(requested).parts:
            raise SkillPathError(
                "a path that walks out of the skill directory is not allowed"
            )

        candidate = Path(requested)

        try:
            resolved = (
                candidate.resolve()
                if candidate.is_absolute()
                else (self.skill.directory / candidate).resolve()
            )
        except OSError:
            raise SkillPathError("the path cannot be resolved") from None

        allowed = [self.skill.directory]

        if self._input_dir is not None:
            allowed.append(self._input_dir)

        if not any(_contained(root, resolved) for root in allowed):
            if candidate.is_absolute():
                raise SkillPathError(
                    "an absolute path outside the skill directory and the "
                    "granted input directory is not allowed"
                )

            raise SkillPathError("the path resolves outside the skill directory")

        if not resolved.exists():
            raise SkillPathError("the path does not exist")

        return resolved

    def _stage(self, item: SkillInput, index: int, destination: Path) -> Path:
        """Copy one granted input into the input directory of the request.

        Args:
            item: The input the caller granted.
            index: The position of the input in the request.
            destination: The input directory of the request.

        Returns:
            The staged copy the skill may read.

        Raises:
            SkillRequestError: If the input cannot be granted.
        """
        if (
            not isinstance(item.name, str)
            or not item.name
            or len(item.name) > MAX_INPUT_NAME_LENGTH
        ):
            raise SkillRequestError("an input of the request has no usable name")

        try:
            source = Path(item.path).resolve()
        except (OSError, ValueError):
            raise SkillRequestError(f"the input {item.name} cannot be read") from None

        if not source.is_file():
            raise SkillRequestError(f"the input {item.name} is not a file")

        for root in self._denied_roots:
            if _contained(root, source):
                raise SkillRequestError(
                    f"the input {item.name} is inside a directory the runtime "
                    "never grants"
                )

        target = destination / f"input-{index}{_safe_suffix(source)}"

        try:
            shutil.copyfile(source, target)
        except OSError:
            raise SkillRequestError(
                f"the input {item.name} could not be staged"
            ) from None

        return target

    async def _send(self, payload: Mapping[str, Any]) -> None:
        """Send one protocol event to the skill.

        Args:
            payload: The event to send.

        Raises:
            SkillRequestError: If the event cannot be encoded or is too large.
            SkillUnavailableError: If the skill process is gone.
        """
        process = self._process

        if process is None or process.stdin is None or process.stdin.is_closing():
            raise SkillUnavailableError(
                self._reason or "the skill process is not running"
            )

        try:
            encoded = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError):
            raise SkillRequestError(
                "the request cannot be encoded as a protocol message"
            ) from None

        if len(encoded) > self._limits.max_message_bytes:
            raise SkillRequestError("the request is larger than the message size limit")

        try:
            process.stdin.write(encoded + b"\n")
            await process.stdin.drain()
        except OSError:
            raise SkillUnavailableError(
                self._reason or "the skill process ended before the event was sent"
            ) from None

    async def _read_stdout(self) -> None:
        """Read the protocol events of the skill until it stops sending them."""
        process = self._process

        if process is None or process.stdout is None:
            return

        reader = _LineReader(process.stdout, self._line_ceiling())

        try:
            while self._reason is None:
                try:
                    line = await reader.readline()
                except _OversizedLine as err:
                    self._drop_log_bytes(err.dropped)
                    continue

                if line is None:
                    return

                self._handle_line(line)
        except OSError:
            return

    async def _read_stderr(self) -> None:
        """Collect the log output of the skill until it stops writing it."""
        process = self._process

        if process is None or process.stderr is None:
            return

        reader = _LineReader(process.stderr, self._limits.max_log_line_bytes)

        try:
            while True:
                try:
                    line = await reader.readline()
                except _OversizedLine as err:
                    self._drop_log_bytes(err.dropped)
                    continue

                if line is None:
                    return

                self._log(line.decode("utf-8", "replace"))
        except OSError:
            return

    def _line_ceiling(self) -> int:
        """Return how long a line of standard output may be to be read whole."""
        return self._limits.max_message_bytes * OVERSIZED_LINE_FACTOR + READ_CHUNK_BYTES

    def _handle_line(self, line: bytes) -> None:
        """Route one line of standard output to the protocol or to the log.

        Args:
            line: The line without its newline.
        """
        text = line.strip()

        if not text:
            return

        try:
            decoded = text.decode("utf-8")
        except UnicodeDecodeError:
            self._drop_log_bytes(len(line))
            return

        try:
            payload = json.loads(decoded)
        except (ValueError, RecursionError):
            self._log(decoded)
            return

        if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
            self._log(decoded)
            return

        event_type = payload["type"]

        if event_type == EVENT_STATS:
            self._record_stats(payload)
            return

        if len(line) > self._limits.max_message_bytes:
            self._protocol_error(
                f"the {event_type} event is larger than the message size limit"
            )
            return

        problem = self._problem(payload)

        if problem is not None:
            self._protocol_error(problem)
            return

        if self._events.qsize() >= self._limits.max_pending_events:
            self._protocol_error(
                "the skill sent more events than the runtime accepts without an answer"
            )
            return

        if self._protocol is not None and not self._open:
            if event_type == EVENT_ERROR:
                self._stop_serving(
                    "the skill reported an error while no request was in flight: "
                    f"{_readable(payload['message'])}",
                    "skill_error",
                )
                return

            self._protocol_error(
                f"the skill sent a {event_type} event while no request was in flight"
            )
            return

        if event_type in (EVENT_RESULT, EVENT_ERROR):
            self._open = False

        if event_type == EVENT_READY:
            self._protocol = payload["protocol"]

        self._events.put_nowait(_Event(event_type, payload))

    def _problem(self, payload: Mapping[str, Any]) -> str | None:
        """Return why a protocol message is not valid, or None when it is.

        Args:
            payload: The message of the skill.

        Returns:
            The readable problem, or None when the message is valid.
        """
        event_type = payload["type"]
        declared = payload.get("protocol")

        if not isinstance(declared, str):
            return f"the {event_type} event carries no protocol version"

        if event_type not in (
            EVENT_READY,
            EVENT_RESULT,
            EVENT_ERROR,
            EVENT_INPUT_REQUEST,
        ):
            return f"the skill sent an unknown event type {event_type}"

        if self._protocol is None:
            if event_type != EVENT_READY:
                return f"the skill sent a {event_type} event before its ready event"

            version = _parse_protocol(declared)

            if version is None:
                return f"the ready event declares an unreadable protocol version {declared}"

            if version[0] != PROTOCOL_MAJOR or version[1] > PROTOCOL_MINOR:
                return (
                    f"the skill speaks protocol version {declared}, which this "
                    "runtime does not support"
                )

            return _ready_problem(payload)

        if declared != self._protocol:
            return (
                f"the {event_type} event declares protocol version {declared} "
                f"instead of {self._protocol}"
            )

        if event_type == EVENT_READY:
            return "the skill sent a second ready event"

        if event_type == EVENT_RESULT:
            if not isinstance(payload.get("id"), str) or not payload["id"]:
                return "the result event carries no request id"

            if "output" not in payload:
                return "the result event carries no output"

            return None

        if event_type == EVENT_ERROR:
            message = payload.get("message")

            if not isinstance(message, str) or not message.strip():
                return "the error event carries no message"

            identifier = payload.get("id")

            if identifier is not None and not isinstance(identifier, str):
                return "the error event carries a request id that is not text"

            retryable = payload.get("retryable")

            if retryable is not None and not isinstance(retryable, bool):
                return (
                    "the error event marks retryable with a value that is not "
                    "true or false"
                )

            return None

        if not isinstance(payload.get("id"), str) or not payload["id"]:
            return "the input request carries no request id"

        if not isinstance(payload.get("path"), str) or not payload["path"]:
            return "the input request carries no path"

        return None

    def _record_stats(self, payload: Mapping[str, Any]) -> None:
        """Keep a bounded copy of a stats event for diagnostics.

        Args:
            payload: The stats event, which is never validated beyond its type.
        """
        try:
            size = len(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
        except (TypeError, ValueError):
            self._stats_dropped += 1
            logger.debug(
                "The process skill %s sent a stats event that was not kept",
                self.name,
            )
            return

        if size > self._limits.max_stats_bytes:
            self._stats_dropped += 1
            logger.debug(
                "The process skill %s sent a stats event of %d bytes that was not kept",
                self.name,
                size,
            )
            return

        self._stats.append((dict(payload), size))
        self._stats_bytes += size

        while self._stats_bytes > self._limits.max_stats_bytes and len(self._stats) > 1:
            _oldest, oldest_size = self._stats.popleft()
            self._stats_bytes -= oldest_size

    def _log(self, text: str) -> None:
        """Collect one line of skill output that is not a protocol event.

        Args:
            text: The line the skill wrote.
        """
        if not text:
            return

        line = text[: self._limits.max_log_line_bytes]
        size = len(line.encode("utf-8", "replace"))

        if self._log_bytes + size > self._limits.max_log_bytes:
            self._drop_log_bytes(len(text.encode("utf-8", "replace")))
            return

        self._log_lines.append(line)
        self._log_bytes += size

    def _drop_log_bytes(self, count: int) -> None:
        """Record log output the runtime does not keep.

        Args:
            count: How many bytes were dropped.
        """
        if count <= 0:
            return

        self._log_dropped_bytes += count

        if not self._log_hint_logged:
            self._log_hint_logged = True
            logger.warning(
                "The process skill %s wrote more than %d bytes of log output, "
                "the rest is dropped",
                self.name,
                self._limits.max_log_bytes,
            )

    def _signal(
        self, reason: str, *, category: str = "runtime", stopped: bool = False
    ) -> None:
        """Record the first reason the skill stopped serving and wake the caller.

        A reason may carry words a skill wrote, so it stays in the state the
        caller reads and only the kind of failure reaches the log.

        Args:
            reason: The readable reason.
            category: The kind of failure, which is all the log records.
            stopped: Whether the runtime stopped the skill on purpose.
        """
        if self._reason is not None:
            return

        self._reason = _readable(reason)
        self._available = False
        self._stopped = self._stopped or stopped

        try:
            self._events.put_nowait(_Signal(self._reason))
        except asyncio.QueueFull:
            pass

        if stopped:
            logger.debug("The process skill %s was stopped", self.name)
        else:
            logger.warning(
                "The process skill %s stopped serving (%s)", self.name, category
            )

    def _stop_serving(self, reason: str, category: str = "runtime") -> None:
        """Record why the skill can no longer serve and stop its process.

        Args:
            reason: The readable reason.
            category: The kind of failure, which is all the log records.
        """
        self._signal(reason, category=category)
        self._kill_group(signal.SIGKILL)

    def _give_up(self, reason: str, category: str = "runtime") -> SkillUnavailableError:
        """Stop serving the skill and return the error to raise.

        Args:
            reason: The readable reason.
            category: The kind of failure, which is all the log records.

        Returns:
            The error the caller sees.
        """
        self._stop_serving(reason, category)
        return SkillUnavailableError(self._reason or reason)

    def _protocol_error(self, reason: str) -> None:
        """Record a protocol error and stop the process.

        Args:
            reason: The readable reason.
        """
        self._stop_serving(f"protocol error: {reason}", "protocol")

    def _kill_group(self, signum: int) -> None:
        """Send a signal to the process group of the skill.

        Args:
            signum: The signal to send.
        """
        process = self._process

        if process is None or process.pid is None:
            return

        try:
            os.killpg(process.pid, signum)
        except (ProcessLookupError, PermissionError):
            pass

    async def _supervise(self) -> None:
        """Settle the state once the skill process has ended."""
        process = self._process

        if process is None:
            return

        code = await process.wait()
        # Anything the skill started is in its process group and goes with it.
        self._kill_group(signal.SIGKILL)

        # The readers still hold what the process wrote before it ended, so the
        # runtime lets them drain before it settles on a reason.
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=self._limits.shutdown_grace)

        for task in self._tasks:
            task.cancel()

        if self._reason is None:
            self._signal(_exit_reason(code), category="exit")

    async def _send_shutdown(self) -> None:
        """Tell the skill to stop, ignoring a process that is already gone."""
        if self._protocol is None:
            return

        try:
            await self._send({"protocol": self._protocol, "type": EVENT_SHUTDOWN})
        except SkillRuntimeError:
            pass

    async def _shutdown_process(self) -> None:
        """Ask the process to stop and make sure nothing it started is left."""
        process = self._process

        if process is None:
            await self._close_streams()
            return

        if process.returncode is None:
            await self._send_shutdown()
            self._kill_group(signal.SIGTERM)

            try:
                await asyncio.wait_for(process.wait(), self._limits.shutdown_grace)
            except TimeoutError:
                pass

        self._kill_group(signal.SIGKILL)

        if process.returncode is None:
            await process.wait()

        await self._close_streams()

    async def _close_streams(self) -> None:
        """Stop reading from the process and close what is left of its streams."""
        current = asyncio.current_task()
        tasks = [
            task
            for task in (*self._tasks, self._supervisor)
            if task is not None and task is not current and not task.done()
        ]

        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._tasks.clear()
        self._supervisor = None

        process = self._process

        if process is None or process.stdin is None or process.stdin.is_closing():
            return

        try:
            process.stdin.close()
        except OSError:
            pass


class SkillRuntime:
    """Starts, drives and stops the process skills of one Frigate instance.

    Attributes:
        limits: The limits applied to every process skill.
    """

    def __init__(
        self,
        *,
        denied_roots: Sequence[Path] | None = None,
        staging_root: Path | None = None,
        limits: RuntimeLimits | None = None,
        supported_capabilities: Iterable[str] | None = None,
    ) -> None:
        """Create a runtime that starts no process until a skill is started.

        Args:
            denied_roots: The directories an input is never granted from.
                Defaults to the config root, the database and the skills roots.
            staging_root: The directory inputs are staged in. A directory of
                its own is created when none is given.
            limits: The limits applied to every process skill.
            supported_capabilities: The capabilities the runtime can enable.
                Defaults to the capabilities of the Frigate-side catalog.
        """
        self.limits = limits or RuntimeLimits()
        self._supported = frozenset(
            supported_capabilities
            if supported_capabilities is not None
            else CAPABILITY_CATALOG
        )
        roots = tuple(
            Path(root)
            for root in (
                denied_roots if denied_roots is not None else _default_denied_roots()
            )
        )
        self._owns_staging = staging_root is None
        self._staging_root = Path(staging_root) if staging_root is not None else None
        self._denied_roots = (
            (*roots, self._staging_root) if self._staging_root is not None else roots
        )
        self._processes: dict[str, _SkillProcess] = {}

    async def start_skill(self, skill: Skill) -> None:
        """Start one process skill and wait until it can serve a request.

        A skill that is already running is left alone, and a skill that failed
        before is started again.

        Args:
            skill: The process skill to start.

        Raises:
            SkillUnavailableError: If the skill is not a process skill or its
                process cannot serve a request.
        """
        if skill.kind != "process":
            raise SkillUnavailableError(
                f"the skill {skill.name} is not a process skill"
            )

        running = self._processes.get(skill.name)

        if running is not None:
            if running.state().available:
                return

            await running.stop()

        staging = self._staging_dir()
        process = _SkillProcess(
            skill,
            staging,
            self.limits,
            self._supported,
            self._denied_roots,
        )
        self._processes[skill.name] = process
        await process.start()

    async def stop_skill(self, name: str) -> None:
        """Stop one process skill and everything it started.

        Args:
            name: The skill name.
        """
        process = self._processes.get(name)

        if process is not None:
            await process.stop()

    async def stop(self) -> None:
        """Stop every process skill and remove what the runtime created."""
        for process in list(self._processes.values()):
            try:
                await process.stop()
            except SkillRuntimeError:
                logger.exception("The process skill %s did not stop", process.name)

        if self._owns_staging and self._staging_root is not None:
            shutil.rmtree(self._staging_root, ignore_errors=True)
            self._staging_root = None

    async def request(
        self,
        name: str,
        *,
        payload: Any = None,
        inputs: Sequence[SkillInput] = (),
        capabilities: Sequence[str] = (),
        parameters: Mapping[str, Any] | None = None,
    ) -> SkillResult:
        """Send one request to a process skill and wait for its result.

        Args:
            name: The skill name.
            payload: The request payload the skill receives.
            inputs: The files the runtime stages for this request.
            capabilities: The capabilities this request asks for.
            parameters: The saved parameter values, checked against the manifest.

        Returns:
            The output of the skill.

        Raises:
            SkillUnavailableError: If the skill is not running or stops while
                the request is in flight.
            SkillRequestError: If the request is refused, dropped or fails.
        """
        process = self._processes.get(name)

        if process is None:
            raise SkillUnavailableError(f"the skill {name} is not running")

        return await process.request(
            payload=payload,
            inputs=inputs,
            capabilities=capabilities,
            parameters=parameters,
        )

    def state(self, name: str) -> SkillState | None:
        """Return what the runtime knows about one process skill.

        Args:
            name: The skill name.

        Returns:
            The state of the skill, or None when the runtime never started it.
        """
        process = self._processes.get(name)
        return process.state() if process is not None else None

    def states(self) -> dict[str, SkillState]:
        """Return what the runtime knows about every process skill it started."""
        return {name: process.state() for name, process in self._processes.items()}

    def _staging_dir(self) -> Path:
        """Return the directory inputs are staged in, creating it once."""
        if self._staging_root is None:
            self._staging_root = Path(tempfile.mkdtemp(prefix="frigate-skill-"))
            self._denied_roots = (*self._denied_roots, self._staging_root)

        return self._staging_root
