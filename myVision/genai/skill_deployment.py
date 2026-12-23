"""Deploy a skill that declares runtime capabilities.

A deployment takes a skill from "a manifest that declares what it needs" to "a
skill the executable skill runtime can start". It runs six phases in order:
plan, probe, install, smoke, register and, when something goes wrong, rollback.
Every phase emits an event that names the phase, its result and a readable
reason, the events of one deployment are capped, and an operator can cancel a
running deployment.

The deployment never changes the running Frigate environment. Dependencies are
installed into a directory of the skill itself, never into the interpreter or
its site-packages, the installer and the smoke test get an environment of four
variables and no credential, and nothing outside the skill directory is read or
written. A dependency is only installed from a source the skill declares and
the configuration allows, and a source that is not allowed is refused before
any request is made.

The deployment never changes the manifest. It writes one server-generated
registry file through the existing skill store, which validates the name and
the content and replaces the file atomically, so a skill that was deployed is
still loaded by the existing discovery. A skill that declares no runtime
capability stays a prompt skill and is refused, and a skill is only registered
when the executable skill runtime is available and enabled, so the contract of
a process skill is never bypassed. A deployment never touches the enabled
skill list: enabling stays an explicit step of the operator.

Boundary with `executable-skill-contract`: that change is implemented (30 of 30
tasks) but not archived yet, and its runtime is what carries a process skill.
The registry and manifest layer of this module does not depend on it, while a
target that declares runtime capabilities is refused with a readable reason
whenever the runtime cannot be imported or is not enabled.
"""

import asyncio
import json
import logging
import os
import platform
import re
import shutil
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

from myVision.genai.agent_skill_store import (
    DEPLOYMENT_DIRNAME,
    REGISTRY_FILENAME,
    SKILL_BODY_MAX_BYTES,
    SkillStoreError,
    log_skill_action,
    read_skill_registry,
    validate_skill_name,
    write_skill_registry,
)
from myVision.genai.agent_skills import (
    Skill,
    SkillRoot,
    _inside,
    builtin_skills_dir,
    default_roots,
    discover_skills,
)
from myVision.genai.skill_capabilities import capability_hints

logger = logging.getLogger(__name__)

# The chat tool that deploys a skill and cancels a running deployment.
DEPLOYMENT_TOOL_NAME = "deploy_skill"
DEPLOYMENT_TOOL_ARGUMENTS = frozenset({"name", "action"})
DEPLOYMENT_ACTIONS = ("deploy", "cancel")

# The file a skill declares its dependencies and platform requirements in. It
# is a file of its own, because a deployment never adds a manifest field.
DECLARATION_FILENAME = "deploy.json"
DECLARATION_FORMAT = 1

# The registry document this module writes.
REGISTRY_FORMAT = 1

# Where the artifacts of a deployment live inside the skill directory.
SITE_DIRNAME = "site"
PREVIOUS_SITE_DIRNAME = "site.previous"

# The command the runtime starts a process skill with, relative to the skill
# directory.
START_COMMAND = "./run"

# The only environment variables an installer process inherits.
ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "TZ")

MAX_REASON_LENGTH = 400
MAX_DECLARATION_BYTES = 65536
MAX_INSTALL_OUTPUT_BYTES = 64 * 1024
MAX_READ_CHUNK_BYTES = 65536
MAX_TRACKED_STATUSES = 256

# How much longer than the smoke timeout the deployment waits before it ends a
# start the runtime itself did not end. The runtime enforces the smoke timeout,
# so this only bounds a start that hangs outside the handshake.
SMOKE_STARTUP_MARGIN = 30.0

PHASE_PLAN = "plan"
PHASE_PROBE = "probe"
PHASE_INSTALL = "install"
PHASE_SMOKE = "smoke"
PHASE_REGISTER = "register"
PHASE_ROLLBACK = "rollback"
PHASES = (
    PHASE_PLAN,
    PHASE_PROBE,
    PHASE_INSTALL,
    PHASE_SMOKE,
    PHASE_REGISTER,
    PHASE_ROLLBACK,
)

RESULT_SUCCESS = "success"
RESULT_FAILURE = "failure"
RESULT_CANCELLED = "cancelled"
RESULT_NOT_DEPLOYED = "not_deployed"

EVENT_STARTED = "started"

DEPLOYMENT_DISABLED_REASON = (
    "Skill deployment is not enabled. Enable chat.skills.deployment.enabled "
    "to deploy a skill."
)
RUNTIME_UNAVAILABLE_REASON = (
    "The executable skill runtime is not available, so a skill that declares "
    "runtime capabilities cannot be deployed."
)
RUNTIME_OFF_REASON = (
    "The executable skill runtime is not enabled, so the skill cannot be "
    "deployed. Enable chat.skills.runtime.enabled first."
)

# A source or a name that could carry something private.
_CREDENTIALS = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_SECRETS = re.compile(
    r"(?i)(api[_-]?key|authorization|bearer|token|secret|password)(\s*[:=]\s*)\S+"
)
_DEPENDENCY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DEPENDENCY_VERSION = re.compile(r"^[<>=!~,\s0-9A-Za-z.*_-]{1,64}$")
_PYTHON_VERSION = re.compile(r"^(\d+)\.(\d+)$")

# Failure output that means a retry cannot help.
_UNRECOVERABLE_MARKERS = (
    "no matching distribution",
    "could not find a version",
    "invalid requirement",
    "requires-python",
    "not a valid wheel",
    "hash mismatch",
    "permission denied",
    "no space left",
    "no module named pip",
    "unknown command",
    "resolutionimpossible",
    "is not a valid",
)
# Failure output that means the same attempt may succeed later.
_RECOVERABLE_MARKERS = (
    "connection",
    "timed out",
    "timeout",
    "temporary",
    "temporarily",
    "reset by peer",
    "incomplete read",
    "too many requests",
    "unreachable",
    "network",
    "retry",
    " 429",
    " 502",
    " 503",
    " 504",
)

__all__ = [
    "DEPLOYMENT_TOOL_NAME",
    "DEPLOYMENT_DISABLED_REASON",
    "DeploymentSettings",
    "DeploymentStatus",
    "PHASES",
    "PhaseEvent",
    "cancel_deployment",
    "deploy_skill",
    "deployment_enabled",
    "deployment_settings",
    "deployment_status",
]


class DeploymentError(Exception):
    """A deployment that cannot continue.

    Attributes:
        phase: The phase the deployment stopped in, or None for the current one.
    """

    def __init__(self, reason: str, *, phase: str | None = None) -> None:
        super().__init__(reason)
        self.phase = phase


class _Cancelled(Exception):
    """A deployment the operator cancelled."""


@dataclass(frozen=True)
class PhaseEvent:
    """One observable event of a deployment phase.

    Attributes:
        phase: One of `PHASES`.
        result: `started`, `success`, `failure` or `cancelled`.
        reason: The readable reason, on a single line.
        attempt: Which attempt of the phase the event belongs to.
    """

    phase: str
    result: str
    reason: str
    attempt: int = 1

    def as_dict(self) -> dict[str, Any]:
        """Return the event in the shape the tool result carries."""
        return {
            "phase": self.phase,
            "result": self.result,
            "reason": self.reason,
            "attempt": self.attempt,
        }


@dataclass(frozen=True)
class DeploymentStatus:
    """The latest deployment status of one skill.

    Attributes:
        name: The skill name.
        phase: The phase the status was decided in, or None when the skill was
            never deployed.
        result: `success`, `failure`, `cancelled` or `not_deployed`.
        reason: The readable reason.
        start_command: The command the runtime starts the skill with, only for
            a deployment that succeeded.
        updated_at: When the status was recorded, in seconds since the epoch.
    """

    name: str
    phase: str | None
    result: str
    reason: str
    start_command: str | None
    updated_at: float

    def as_dict(self) -> dict[str, Any]:
        """Return the status in the shape the admin API returns."""
        return {
            "phase": self.phase,
            "result": self.result,
            "reason": self.reason,
            "start_command": self.start_command,
        }


@dataclass(frozen=True)
class DeploymentSettings:
    """The limits of a deployment, from the configuration.

    Attributes:
        allowed_sources: The dependency sources a skill may install from.
        install_timeout: Seconds one install attempt may take.
        smoke_timeout: Seconds the smoke test may take.
        retries: How often a recoverable install failure is retried.
        max_phase_events: How many phase events one deployment may emit.
    """

    allowed_sources: tuple[str, ...] = ()
    install_timeout: float = 300.0
    smoke_timeout: float = 30.0
    retries: int = 1
    max_phase_events: int = 64


@dataclass(frozen=True)
class Dependency:
    """One dependency a skill declares.

    Attributes:
        name: The package name.
        version: The version specifier, or None for the latest the source
            offers.
        source: The index URL the package is installed from.
    """

    name: str
    version: str | None
    source: str

    @property
    def requirement(self) -> str:
        """Return the requirement the installer receives."""
        return f"{self.name}{self.version or ''}"


@dataclass(frozen=True)
class Requirements:
    """What a skill declares it needs to run.

    Attributes:
        dependencies: The dependencies to install.
        os: The operating systems the skill supports, empty for any.
        machine: The machine types the skill supports, empty for any.
        python: The lowest Python version the skill supports.
        memory_mb: The memory the skill needs, in megabytes.
        cpu_count: The CPU cores the skill needs.
    """

    dependencies: tuple[Dependency, ...] = ()
    os: tuple[str, ...] = ()
    machine: tuple[str, ...] = ()
    python: str | None = None
    memory_mb: int | None = None
    cpu_count: int | None = None


@dataclass(frozen=True)
class ProbeReport:
    """What the probe found.

    Attributes:
        lines: The readable diagnostics, one per requirement.
        satisfied: Whether every declared requirement is met.
        reason: Why the deployment is refused, when it is.
    """

    lines: tuple[str, ...]
    satisfied: bool
    reason: str | None = None


@dataclass(frozen=True)
class InstallRequest:
    """One isolated installation of the declared dependencies.

    Attributes:
        name: The skill name.
        dependencies: The dependencies to install.
        target: The directory every artifact has to stay inside.
        timeout: Seconds the installation may take.
        cancel: Set when the operator cancelled the deployment.
    """

    name: str
    dependencies: tuple[Dependency, ...]
    target: Path
    timeout: float
    cancel: asyncio.Event


@dataclass(frozen=True)
class InstallOutcome:
    """What an installation attempt produced.

    Attributes:
        ok: Whether every dependency was installed.
        output: The failure output of the installer, bounded.
        timed_out: Whether the attempt ran into its timeout.
        cancelled: Whether the operator cancelled the attempt.
    """

    ok: bool
    output: str = ""
    timed_out: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class SmokeOutcome:
    """What the smoke test produced.

    Attributes:
        ok: Whether the entry point became ready and stopped cleanly.
        reason: The readable reason of a failed smoke test.
        timed_out: Whether the smoke test ran into its timeout.
        cancelled: Whether the operator cancelled the smoke test.
    """

    ok: bool
    reason: str = ""
    timed_out: bool = False
    cancelled: bool = False


Installer = Callable[[InstallRequest], Awaitable[InstallOutcome]]
EventSink = Callable[[PhaseEvent], None]

# The deployments that are running right now, by skill name.
_ACTIVE: dict[str, asyncio.Event] = {}

# The latest attempt of every skill this process deployed, by skill name.
_LATEST: dict[str, DeploymentStatus] = {}


def deployment_enabled(config: Any) -> bool:
    """Return whether the deployment tool is enabled.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        True when a deployment may run.
    """
    chat = getattr(config, "chat", None)
    skills = getattr(chat, "skills", None)
    deployment = getattr(skills, "deployment", None)

    return bool(getattr(deployment, "enabled", False))


def deployment_settings(config: Any) -> DeploymentSettings:
    """Return the limits of a deployment.

    Args:
        config: The Frigate config, or None when it is not available.

    Returns:
        The configured limits, or the defaults of `DeploymentSettings` for a
        configuration that does not carry them.
    """
    chat = getattr(config, "chat", None)
    skills = getattr(chat, "skills", None)
    deployment = getattr(skills, "deployment", None)

    if deployment is None:
        return DeploymentSettings()

    return DeploymentSettings(
        allowed_sources=tuple(
            str(source).strip()
            for source in getattr(deployment, "allowed_sources", ()) or ()
        ),
        install_timeout=float(getattr(deployment, "install_timeout_seconds", 300.0)),
        smoke_timeout=float(getattr(deployment, "smoke_timeout_seconds", 30.0)),
        retries=int(getattr(deployment, "retries", 1)),
        max_phase_events=int(getattr(deployment, "max_phase_events", 64)),
    )


def _runtime_modules() -> tuple[ModuleType, ModuleType] | None:
    """Return the skill tools and the skill runtime, or None when missing."""
    try:
        from myVision.genai import skill_runtime, skill_tools
    except ImportError:
        logger.debug("The executable skill runtime cannot be imported")
        return None

    return skill_tools, skill_runtime


def _audit_name(name: Any) -> str:
    """Return a skill name that is safe to write into a log line."""
    cleaned = "".join(char for char in str(name) if char.isprintable())

    return cleaned[:64]


def _sanitize(text: Any, *private: str) -> str:
    """Return a readable reason without a credential, a secret or a path.

    Args:
        text: The reason to clean.
        private: Paths that are replaced by a placeholder.

    Returns:
        The reason on a single line, of bounded length.
    """
    cleaned = str(text or "")

    for value in private:
        if value:
            cleaned = cleaned.replace(value, "<skills root>")

    cleaned = _CREDENTIALS.sub("://***@", cleaned)
    cleaned = _SECRETS.sub(r"\1\2***", cleaned)
    cleaned = " ".join(cleaned.split())

    if len(cleaned) > MAX_REASON_LENGTH:
        return f"{cleaned[: MAX_REASON_LENGTH - 3]}..."

    return cleaned


def _text_list(value: Any, label: str) -> tuple[str, ...]:
    """Return a list of non-empty strings, or raise a readable error."""
    if not isinstance(value, list) or not all(
        isinstance(entry, str) and entry.strip() for entry in value
    ):
        raise DeploymentError(f"The {label} field must be a list of non-empty names")

    return tuple(entry.strip() for entry in value)


def _positive_int(value: Any, label: str) -> int:
    """Return a positive whole number, or raise a readable error."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DeploymentError(f"The {label} field must be a positive whole number")

    return value


def _source_problem(source: str) -> str | None:
    """Return why a dependency source cannot be used, or None when it can."""
    if source.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", source):
        return "is an absolute path, which a deployment never reads"

    if ".." in re.split(r"[\\/]", source):
        return "contains '..', which leaves the skill directory"

    parts = urlsplit(source)

    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "must be an http or https index URL"

    if parts.username is not None or parts.password is not None:
        return "must not carry credentials"

    return None


def _source_allowed(source: str, allowed: Sequence[str]) -> bool:
    """Return whether a declared source is in the allowed set."""
    candidate = source.strip()

    return any(
        candidate == entry or candidate.startswith(f"{entry}/") for entry in allowed
    )


def _source_reason(dependency: Dependency, allowed: Sequence[str]) -> str:
    """Return the readable reason a source is refused."""
    problem = _source_problem(dependency.source)

    if problem is not None:
        return f"The source of the dependency {dependency.name} {problem}."

    if not allowed:
        return (
            f"No dependency source is allowed, so the dependency {dependency.name} "
            "cannot be installed. Declare the sources a skill may install from in "
            "chat.skills.deployment.allowed_sources."
        )

    return (
        f"The source {_sanitize(dependency.source)} of the dependency "
        f"{dependency.name} is not in chat.skills.deployment.allowed_sources."
    )


def read_requirements(skill: Skill) -> Requirements:
    """Read the deployment declaration of a skill.

    Args:
        skill: The validated skill.

    Returns:
        What the skill declares. A skill without a declaration needs nothing.

    Raises:
        DeploymentError: If the declaration is outside the skill directory, is
            too large, is not a document this version reads, holds an unknown
            field, declares runtime capabilities, or points a dependency at a
            source that is an absolute path, holds `..` or carries credentials.
    """
    path = skill.directory / DECLARATION_FILENAME

    if not _inside(skill.directory, path):
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} resolves "
            "outside the skill directory"
        )

    if not path.is_file():
        return Requirements()

    try:
        size = path.stat().st_size
    except OSError as err:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} could not be read"
        ) from err

    if size > MAX_DECLARATION_BYTES:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} must be at "
            f"most {MAX_DECLARATION_BYTES} bytes"
        )

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} could not be read"
        ) from err

    try:
        document = json.loads(text)
    except (ValueError, RecursionError) as err:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} is not valid JSON"
        ) from err

    if not isinstance(document, dict):
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} must be a JSON object"
        )

    if "capabilities" in document:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} must not declare "
            "capabilities, because a deployment never changes the capability "
            "declaration of a skill"
        )

    unknown = sorted(
        set(document) - {"version", "dependencies", "platform"} - {"capabilities"}
    )

    if unknown:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} declares "
            f"unknown fields: {', '.join(unknown)}"
        )

    version = document.get("version", DECLARATION_FORMAT)

    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != DECLARATION_FORMAT
    ):
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} declares a "
            "version this version does not read"
        )

    dependencies: list[Dependency] = []

    for entry in document.get("dependencies", []):
        if not isinstance(entry, dict):
            raise DeploymentError(
                f"The {DECLARATION_FILENAME} of the skill {skill.name} must only "
                "contain dependency declarations"
            )

        extra = sorted(set(entry) - {"name", "version", "source"})

        if extra:
            raise DeploymentError(
                f"The {DECLARATION_FILENAME} of the skill {skill.name} declares "
                f"unknown dependency fields: {', '.join(extra)}"
            )

        name = entry.get("name")
        source = entry.get("source")
        requirement = entry.get("version")

        if not isinstance(name, str) or not _DEPENDENCY_NAME.fullmatch(name):
            raise DeploymentError(
                f"The {DECLARATION_FILENAME} of the skill {skill.name} declares a "
                "dependency without a usable name"
            )

        if not isinstance(source, str) or not source.strip():
            raise DeploymentError(
                f"The dependency {name} of the skill {skill.name} declares no source"
            )

        if requirement is not None and (
            not isinstance(requirement, str)
            or not _DEPENDENCY_VERSION.fullmatch(requirement)
        ):
            raise DeploymentError(
                f"The dependency {name} of the skill {skill.name} declares a "
                "version specifier that is not supported"
            )

        problem = _source_problem(source.strip())

        if problem is not None:
            raise DeploymentError(f"The source of the dependency {name} {problem}.")

        dependencies.append(
            Dependency(
                name=name,
                version=requirement.strip() if isinstance(requirement, str) else None,
                source=source.strip(),
            )
        )

    platform_requirements = document.get("platform", {})

    if not isinstance(platform_requirements, dict):
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} must declare "
            "platform as an object"
        )

    extra = sorted(
        set(platform_requirements)
        - {"os", "machine", "python", "memory_mb", "cpu_count"}
    )

    if extra:
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} declares "
            f"unknown platform fields: {', '.join(extra)}"
        )

    python_requirement = platform_requirements.get("python")

    if python_requirement is not None and (
        not isinstance(python_requirement, str)
        or not _PYTHON_VERSION.fullmatch(python_requirement.strip())
    ):
        raise DeploymentError(
            f"The {DECLARATION_FILENAME} of the skill {skill.name} must declare "
            "python as a version like '3.11'"
        )

    return Requirements(
        dependencies=tuple(dependencies),
        os=_text_list(platform_requirements.get("os", []), "platform.os"),
        machine=_text_list(
            platform_requirements.get("machine", []), "platform.machine"
        ),
        python=python_requirement.strip() if python_requirement is not None else None,
        memory_mb=(
            _positive_int(platform_requirements["memory_mb"], "platform.memory_mb")
            if "memory_mb" in platform_requirements
            else None
        ),
        cpu_count=(
            _positive_int(platform_requirements["cpu_count"], "platform.cpu_count")
            if "cpu_count" in platform_requirements
            else None
        ),
    )


def _memory_mb() -> int | None:
    """Return the memory of the host in megabytes, or None when unknown.

    The value comes from the C library, so the probe reads no path outside the
    skill directory.
    """
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        logger.debug("The memory of the host is not available")
        return None

    if pages < 0 or page_size < 0:
        return None

    return int(pages) * int(page_size) // (1024 * 1024)


def probe_environment(skill: Skill, requirements: Requirements) -> ProbeReport:
    """Read the environment and say whether it meets what a skill declares.

    The probe only reads: the platform, the interpreter version, the memory and
    the CPU count of the host. It starts nothing, writes nothing and changes no
    configuration.

    Args:
        skill: The validated skill.
        requirements: What the skill declares it needs.

    Returns:
        The readable diagnostics, and why the deployment is refused when a
        requirement is not met.
    """
    lines: list[str] = []
    unmet: list[str] = []

    system = sys.platform
    lines.append(f"os: {system}")
    if requirements.os and system not in requirements.os:
        unmet.append(
            f"the os is {system} and the skill needs {', '.join(requirements.os)}"
        )

    machine = platform.machine()
    lines.append(f"machine: {machine}")
    if requirements.machine and machine not in requirements.machine:
        unmet.append(
            f"the machine is {machine} and the skill needs "
            f"{', '.join(requirements.machine)}"
        )

    running = f"{sys.version_info[0]}.{sys.version_info[1]}"
    lines.append(f"python: {running}")
    if requirements.python is not None:
        wanted = _PYTHON_VERSION.fullmatch(requirements.python)

        if wanted is not None and (int(wanted[1]), int(wanted[2])) > (
            sys.version_info[0],
            sys.version_info[1],
        ):
            unmet.append(
                f"the interpreter is Python {running} and the skill needs "
                f"{requirements.python} or newer"
            )

    memory = _memory_mb()
    lines.append(f"memory: {memory} MB" if memory is not None else "memory: unknown")
    if (
        requirements.memory_mb is not None
        and memory is not None
        and memory < requirements.memory_mb
    ):
        unmet.append(
            f"the host has {memory} MB of memory and the skill needs "
            f"{requirements.memory_mb} MB"
        )

    cpus = os.cpu_count() or 0
    lines.append(f"cpu count: {cpus}")
    if requirements.cpu_count is not None and cpus < requirements.cpu_count:
        unmet.append(
            f"the host has {cpus} CPU cores and the skill needs "
            f"{requirements.cpu_count}"
        )

    hints = capability_hints(skill.capabilities)
    known = [name for name in skill.capabilities if name not in hints.unknown]
    lines.append(
        "declared capabilities: "
        + (", ".join(skill.capabilities) or "none")
        + (
            f" (unknown to Frigate: {', '.join(hints.unknown)})"
            if hints.unknown
            else ""
        )
    )
    if not known:
        unmet.append(
            "none of the declared capabilities is known to Frigate"
            if skill.capabilities
            else "the skill declares no runtime capability"
        )

    satisfied = not unmet

    return ProbeReport(
        lines=tuple(lines),
        satisfied=satisfied,
        reason=(
            None
            if satisfied
            else f"The environment does not meet what the skill declares: {'; '.join(unmet)}."
        ),
    )


def _child_environment() -> dict[str, str]:
    """Return the environment an installer process gets.

    Returns:
        The allowlisted variables of the Frigate process and nothing else, so
        no token, credential or path of Frigate reaches an installer.
    """
    return {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}


def _recoverable(output: str) -> bool:
    """Return whether failure output says the same attempt may succeed later."""
    lowered = output.lower()

    if any(marker in lowered for marker in _UNRECOVERABLE_MARKERS):
        return False

    return any(marker in lowered for marker in _RECOVERABLE_MARKERS)


def _install_reason(outcome: InstallOutcome, skill: Skill) -> str:
    """Return the readable reason an install attempt failed."""
    if outcome.timed_out:
        return "The dependency installation timed out."

    lines = [line.strip() for line in outcome.output.splitlines() if line.strip()]
    detail = next(
        (line for line in reversed(lines) if line.upper().startswith("ERROR")), ""
    )
    detail = detail or (lines[-1] if lines else "the installer reported no reason")

    return f"The dependency installation failed: {_sanitize(detail, str(skill.directory), str(skill.root))}"


async def _read_output(process: asyncio.subprocess.Process) -> str:
    """Return the output of a process, keeping only its last bytes."""
    stream = process.stdout

    if stream is None:
        return ""

    kept = bytearray()

    while True:
        chunk = await stream.read(MAX_READ_CHUNK_BYTES)

        if not chunk:
            break

        kept.extend(chunk)

        if len(kept) > MAX_INSTALL_OUTPUT_BYTES:
            del kept[: len(kept) - MAX_INSTALL_OUTPUT_BYTES]

    return kept.decode("utf-8", errors="replace")


def _kill_group(process: asyncio.subprocess.Process) -> None:
    """Kill a process and everything it started, without raising."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        logger.debug("The installer process group could not be killed")


async def _run_installer(
    argv: Sequence[str], *, cwd: Path, timeout: float, cancel: asyncio.Event
) -> InstallOutcome | None:
    """Run one installer process and return None when it succeeded."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(cwd),
            env=_child_environment(),
            start_new_session=True,
        )
    except OSError as err:
        return InstallOutcome(
            False,
            f"the installer could not be started: {err.strerror or 'unknown error'}",
        )

    reader = asyncio.create_task(_read_output(process))
    waiter = asyncio.create_task(process.wait())
    canceller = asyncio.create_task(cancel.wait())

    try:
        done, _pending = await asyncio.wait(
            {waiter, canceller}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        canceller.cancel()

    if not done or waiter not in done:
        _kill_group(process)
        await asyncio.gather(waiter, return_exceptions=True)
        await asyncio.gather(reader, return_exceptions=True)

        if not done:
            return InstallOutcome(False, "the installation timed out", timed_out=True)

        return InstallOutcome(False, "the installation was cancelled", cancelled=True)

    output = await reader
    code = waiter.result()

    if code == 0:
        return None

    return InstallOutcome(False, output)


async def _pip_installer(request: InstallRequest) -> InstallOutcome:
    """Install the declared dependencies into the target directory with pip.

    The installation never touches the running interpreter or its packages:
    pip writes into the target directory only, reads no configuration file and
    no environment variable beyond the four allowlisted ones, and keeps no
    cache.

    Args:
        request: What to install and where.

    Returns:
        The outcome of the installation.
    """
    if not sys.executable:
        return InstallOutcome(
            False, "the running interpreter cannot start an installer"
        )

    for dependency in request.dependencies:
        outcome = await _run_installer(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--isolated",
                "--no-input",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--no-warn-script-location",
                "--ignore-installed",
                "--upgrade",
                "--target",
                str(request.target),
                "--index-url",
                dependency.source,
                dependency.requirement,
            ],
            cwd=request.target,
            timeout=request.timeout,
            cancel=request.cancel,
        )

        if outcome is not None:
            return outcome

    return InstallOutcome(True)


async def _settle(task: asyncio.Task[Any]) -> None:
    """Wait for a cancelled task without raising its cancellation."""
    await asyncio.gather(task, return_exceptions=True)


async def _smoke_test(
    skill: Skill, *, timeout: float, cancel: asyncio.Event, runtime: ModuleType
) -> SmokeOutcome:
    """Start the entry point of a skill the way the runtime does and stop it.

    The smoke test sends no request and grants no input, so a skill that
    becomes ready has changed nothing in Frigate.

    Args:
        skill: The validated process skill.
        timeout: Seconds the smoke test may take.
        cancel: Set when the operator cancelled the deployment.
        runtime: The executable skill runtime module.

    Returns:
        The outcome of the smoke test.
    """
    limits = runtime.RuntimeLimits(startup_timeout=timeout)
    engine = runtime.SkillRuntime(limits=limits)
    start = asyncio.create_task(engine.start_skill(skill))
    canceller = asyncio.create_task(cancel.wait())
    backstop = timeout + SMOKE_STARTUP_MARGIN

    try:
        done, _pending = await asyncio.wait(
            {start, canceller}, timeout=backstop, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        canceller.cancel()

    if not done or start not in done:
        start.cancel()
        await _settle(start)
        await engine.stop()

        if not done:
            return SmokeOutcome(
                False,
                f"the entry point did not become ready within {timeout:g} seconds",
                timed_out=True,
            )

        return SmokeOutcome(False, "the smoke test was cancelled", cancelled=True)

    error = start.exception() if not start.cancelled() else None
    state = engine.state(skill.name)
    await engine.stop()

    if error is None:
        return SmokeOutcome(True)

    if isinstance(error, runtime.SkillUnavailableError):
        reason = (state.reason if state is not None else None) or str(error)
        return SmokeOutcome(
            False,
            _sanitize(reason, str(skill.directory), str(skill.root)),
            timed_out="did not become ready within" in reason,
        )

    logger.exception(
        "The smoke test of the skill %s failed unexpectedly", skill.name, exc_info=error
    )

    return SmokeOutcome(False, "the entry point could not be started")


class _EventLog:
    """The capped, ordered phase events of one deployment.

    Attributes:
        events: The events that were kept.
        truncated: Whether an event was dropped.
    """

    def __init__(self, limit: int, sink: EventSink | None) -> None:
        self._limit = max(1, limit)
        self._sink = sink
        self.events: list[PhaseEvent] = []
        self.truncated = False

    def emit(self, phase: str, result: str, reason: str, attempt: int = 1) -> None:
        """Record one phase event, or drop it once the limit is reached."""
        if len(self.events) >= self._limit:
            if not self.truncated:
                logger.warning(
                    "The phase event limit of %d was reached, so later events of "
                    "the deployment are dropped",
                    self._limit,
                )

            self.truncated = True
            return

        event = PhaseEvent(phase=phase, result=result, reason=reason, attempt=attempt)
        self.events.append(event)
        logger.info(
            "Deployment event: phase=%s result=%s attempt=%d reason=%s",
            phase,
            result,
            attempt,
            reason,
        )

        if self._sink is not None:
            self._sink(event)

    @property
    def notice(self) -> str | None:
        """Return the readable notice of dropped events, or None."""
        if not self.truncated:
            return None

        return (
            f"The phase event limit of {self._limit} was reached, so later events "
            "of this deployment were dropped."
        )


@dataclass
class _Snapshot:
    """What a deployment found before it wrote anything.

    Attributes:
        directory_existed: Whether the deployment directory already existed.
        registry_bytes: The registry that was there, or None when there was
            none.
        site_moved: Whether a previous installation was moved aside.
    """

    directory_existed: bool
    registry_bytes: bytes | None
    site_moved: bool


def _snapshot(directory: Path, *, move_site: bool) -> _Snapshot:
    """Record what a deployment directory holds and move a previous site aside."""
    existed = directory.is_dir()
    registry = directory / REGISTRY_FILENAME
    previous_bytes: bytes | None = None

    if registry.is_file():
        try:
            if registry.stat().st_size <= SKILL_BODY_MAX_BYTES:
                previous_bytes = registry.read_bytes()
        except OSError as err:
            logger.warning(
                "The previous deployment registry could not be read: %s", err
            )

    site = directory / SITE_DIRNAME
    backup = directory / PREVIOUS_SITE_DIRNAME
    moved = False

    if move_site and site.is_dir():
        if backup.exists():
            shutil.rmtree(backup)

        os.replace(site, backup)
        moved = True

    return _Snapshot(existed, previous_bytes, moved)


def _restore(directory: Path, snapshot: _Snapshot) -> None:
    """Remove what a deployment produced and bring the previous state back."""
    site = directory / SITE_DIRNAME
    backup = directory / PREVIOUS_SITE_DIRNAME
    registry = directory / REGISTRY_FILENAME

    if site.exists():
        shutil.rmtree(site)

    if snapshot.site_moved and backup.is_dir():
        os.replace(backup, site)
    elif backup.exists():
        shutil.rmtree(backup)

    if snapshot.registry_bytes is None:
        if registry.is_file():
            registry.unlink()
    elif not registry.is_file() or registry.read_bytes() != snapshot.registry_bytes:
        _restore_registry(directory, registry, snapshot.registry_bytes)

    if not snapshot.directory_existed:
        try:
            directory.rmdir()
        except OSError:
            logger.debug("The deployment directory of the skill is not empty")


def _restore_registry(directory: Path, registry: Path, content: bytes) -> None:
    """Bring the previous registry back through a temporary file.

    Args:
        directory: The deployment directory of the skill.
        registry: The registry file to replace.
        content: The registry content the deployment found.

    Raises:
        OSError: If the previous registry cannot be written back. The temporary
            file is removed, so a failed rollback leaves no file behind.
    """
    temporary = directory / f".{REGISTRY_FILENAME}.rollback-{os.getpid()}"

    try:
        temporary.write_bytes(content)
        os.replace(temporary, registry)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            logger.debug("The temporary file of the rollback could not be removed")

        raise


def _remember(status: DeploymentStatus) -> None:
    """Record the latest attempt of a skill, keeping the map bounded."""
    _LATEST[status.name] = status

    while len(_LATEST) > MAX_TRACKED_STATUSES:
        oldest = min(_LATEST, key=lambda name: _LATEST[name].updated_at)
        _LATEST.pop(oldest, None)


def _unreadable_status(name: str) -> DeploymentStatus:
    """Return the status of a registry document Frigate does not read.

    Args:
        name: The skill name.

    Returns:
        A failure in the register phase with a readable reason.
    """
    return DeploymentStatus(
        name=name,
        phase=PHASE_REGISTER,
        result=RESULT_FAILURE,
        reason="The deployment registry holds a status Frigate does not read.",
        start_command=None,
        updated_at=0.0,
    )


def _status_from_document(name: str, document: dict[str, Any]) -> DeploymentStatus:
    """Return the status a registry document holds."""
    phase = document.get("phase")
    result = document.get("result")
    reason = document.get("reason")
    command = document.get("start_command")
    updated_at = document.get("updated_at")

    if not isinstance(result, str) or not isinstance(reason, str):
        return _unreadable_status(name)

    if phase is not None and not isinstance(phase, str):
        return _unreadable_status(name)

    if result not in (RESULT_SUCCESS, RESULT_FAILURE, RESULT_CANCELLED):
        return _unreadable_status(name)

    deployed = result == RESULT_SUCCESS and isinstance(command, str) and command

    return DeploymentStatus(
        name=name,
        phase=phase,
        result=result,
        reason=_sanitize(reason),
        start_command=str(command) if deployed else None,
        updated_at=float(updated_at) if isinstance(updated_at, (int, float)) else 0.0,
    )


def _has_deployment_files(skill: Skill) -> bool:
    """Return whether the skill directory holds deployed files.

    Args:
        skill: The validated skill.

    Returns:
        True when the deployment directory of the skill exists. The existing
        delete path refuses a skill directory that holds anything besides
        `SKILL.md`, so an operator has to remove those files by hand.
    """
    return skill.source == "user" and (skill.directory / DEPLOYMENT_DIRNAME).exists()


def deployment_status(skill: Skill) -> dict[str, Any]:
    """Return the latest deployment status of a skill.

    The status of a deployment that failed or was cancelled is kept in this
    process, because such a deployment leaves nothing on disk. The status of a
    deployment that succeeded is also written to the registry of the skill.

    Args:
        skill: The validated skill.

    Returns:
        The phase, the result, the readable reason, the start command and
        whether deployed files are present in the skill directory. A skill
        that was never deployed is reported as not deployed, and only a
        deployment that succeeded carries a start command.
    """
    recorded: DeploymentStatus | None = None

    if skill.source == "user":
        try:
            document = read_skill_registry(skill.name, user_root=skill.root)
        except SkillStoreError as err:
            logger.warning(
                "The deployment registry of the skill %s could not be read: %s",
                skill.name,
                err,
            )
            document = None
            recorded = DeploymentStatus(
                name=skill.name,
                phase=PHASE_REGISTER,
                result=RESULT_FAILURE,
                reason="The deployment registry of the skill could not be read.",
                start_command=None,
                updated_at=time.time(),
            )

        if document is not None:
            recorded = _status_from_document(skill.name, document)

    latest = _LATEST.get(skill.name)

    if latest is not None and (
        recorded is None or latest.updated_at >= recorded.updated_at
    ):
        status = latest.as_dict()
    elif recorded is not None:
        status = recorded.as_dict()
    else:
        status = DeploymentStatus(
            name=skill.name,
            phase=None,
            result=RESULT_NOT_DEPLOYED,
            reason="This skill has not been deployed.",
            start_command=None,
            updated_at=0.0,
        ).as_dict()

    return {**status, "deployed_files": _has_deployment_files(skill)}


def cancel_deployment(name: str) -> bool:
    """Ask the running deployment of a skill to stop.

    Args:
        name: The skill name.

    Returns:
        True when a deployment of the skill was running, False otherwise. A
        cancelled deployment stops before its next write and rolls back what it
        produced.
    """
    token = _ACTIVE.get(name)

    if token is None:
        return False

    token.set()

    return True


@dataclass
class _Deployment:
    """One deployment, from its plan to its rollback.

    Attributes:
        name: The requested skill name.
        config: The Frigate config.
        operator: The authenticated user.
        roots: The skill roots to resolve the target in.
        installer: The dependency installer, or None for the pip installer.
        events: The phase events of the deployment.
        settings: The limits of the deployment.
        phase: The phase the deployment is in.
        start_command: The start command, once the skill is registered.
    """

    name: Any
    config: Any
    operator: str
    roots: Sequence[SkillRoot] | None
    installer: Installer | None
    events: _EventLog
    settings: DeploymentSettings = field(default_factory=DeploymentSettings)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    phase: str = PHASE_PLAN
    start_command: str | None = None
    skill: Skill | None = None
    requirements: Requirements = field(default_factory=Requirements)
    snapshot: _Snapshot | None = None
    written_bytes: int = 0
    user_root: Path | None = None
    builtin_root: Path | None = None

    @property
    def label(self) -> str:
        """Return the skill name for a log line or a tool result."""
        return _audit_name(self.name)

    def _begin(self, phase: str, attempt: int = 1) -> None:
        """Enter a phase and emit its started event."""
        if self.cancel.is_set():
            raise _Cancelled()

        self.phase = phase
        self.events.emit(phase, EVENT_STARTED, f"The {phase} phase started.", attempt)

    def _check_cancel(self) -> None:
        """Stop before a write when the operator cancelled the deployment."""
        if self.cancel.is_set():
            raise _Cancelled()

    def _audit(self, action: str, *, success: bool, phase: str, **fields: Any) -> None:
        """Record one audit line of the deployment."""
        log_skill_action(
            action,
            operator=self.operator,
            name=self.label,
            success=success,
            phase=phase,
            **fields,
        )

    def refused(self, reason: str) -> dict[str, Any]:
        """Return the tool result of a deployment that never started.

        Args:
            reason: The readable reason the deployment was refused.

        Returns:
            The tool result. No phase event is emitted, because no phase ran.
        """
        clean = _sanitize(reason)
        self._audit("deploy", success=False, phase=PHASE_PLAN, reason=clean)

        return {
            "success": False,
            "action": "deploy",
            "name": self.label,
            "phase": PHASE_PLAN,
            "result": RESULT_FAILURE,
            "reason": clean,
            "start_command": None,
            "events": [],
            "events_truncated": False,
            "notice": None,
        }

    def _plan(self) -> None:
        """Resolve the target and read what it declares."""
        self._begin(PHASE_PLAN)

        if not deployment_enabled(self.config):
            raise DeploymentError(DEPLOYMENT_DISABLED_REASON)

        try:
            skill_name = validate_skill_name(self.name)
        except SkillStoreError as err:
            raise DeploymentError(str(err)) from err

        self.name = skill_name
        roots = self.roots if self.roots is not None else default_roots()
        found = discover_skills(roots)
        skill = next(
            (entry for entry in found.skills if entry.name == skill_name), None
        )

        if skill is None:
            raise DeploymentError(f"No valid skill named {skill_name} is installed.")

        if skill.source != "user":
            raise DeploymentError(
                f"The skill {skill_name} ships with the application. The builtin "
                "skills root is read-only, so it cannot be deployed."
            )

        if skill.kind != "process":
            raise DeploymentError(
                f"The skill {skill_name} declares no runtime capability, so it stays "
                "a prompt skill and cannot be deployed as a process skill."
            )

        modules = _runtime_modules()

        if modules is None:
            raise DeploymentError(RUNTIME_UNAVAILABLE_REASON)

        if not modules[0].runtime_enabled(self.config):
            raise DeploymentError(RUNTIME_OFF_REASON)

        self.user_root = skill.root
        self.builtin_root = next(
            (
                root.path
                for root in roots
                if root.source == "builtin" and root.path != skill.root
            ),
            builtin_skills_dir(),
        )
        self.requirements = read_requirements(skill)
        self.skill = skill
        count = len(self.requirements.dependencies)
        self.events.emit(
            PHASE_PLAN,
            RESULT_SUCCESS,
            f"The plan of {skill_name} has {count} dependencies.",
        )

    def _probe(self) -> None:
        """Read the environment and refuse a target it cannot run."""
        self._begin(PHASE_PROBE)

        if self.skill is None:
            raise DeploymentError("The deployment has no target to probe.")

        report = probe_environment(self.skill, self.requirements)
        diagnostics = "; ".join(report.lines)

        if not report.satisfied:
            raise DeploymentError(f"{report.reason} {diagnostics}")

        self.events.emit(PHASE_PROBE, RESULT_SUCCESS, diagnostics)

    async def _install(self) -> None:
        """Install the declared dependencies into the skill directory."""
        self._begin(PHASE_INSTALL)

        if self.skill is None or self.user_root is None:
            raise DeploymentError("The deployment has no target to install for.")

        for dependency in self.requirements.dependencies:
            if _source_problem(dependency.source) is not None or not _source_allowed(
                dependency.source, self.settings.allowed_sources
            ):
                reason = _source_reason(dependency, self.settings.allowed_sources)
                self._audit("deploy", success=False, phase=PHASE_INSTALL, reason=reason)
                raise DeploymentError(reason)

        directory = self.skill.directory / DEPLOYMENT_DIRNAME
        has_dependencies = bool(self.requirements.dependencies)

        # A symbolic link must not move the artifacts of a deployment out of
        # the user skills root, so the deployment directory is resolved before
        # anything reads or writes it.
        if not _inside(self.user_root, directory):
            raise DeploymentError(
                f"The {DEPLOYMENT_DIRNAME} directory of the skill "
                f"{self.skill.name} resolves outside the user skills root"
            )

        self._check_cancel()

        try:
            self.snapshot = await asyncio.to_thread(
                _snapshot, directory, move_site=has_dependencies
            )
        except OSError as err:
            raise DeploymentError(
                "The previous deployment of the skill could not be moved aside."
            ) from err

        if not has_dependencies:
            self.events.emit(
                PHASE_INSTALL, RESULT_SUCCESS, "The skill declares no dependency."
            )
            return

        target = directory / SITE_DIRNAME
        installer = self.installer or _pip_installer
        attempts = self.settings.retries + 1

        for attempt in range(1, attempts + 1):
            self._check_cancel()

            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                raise DeploymentError(
                    "The deployment directory of the skill could not be created."
                ) from err

            outcome = await installer(
                InstallRequest(
                    name=self.skill.name,
                    dependencies=self.requirements.dependencies,
                    target=target,
                    timeout=self.settings.install_timeout,
                    cancel=self.cancel,
                )
            )

            self._check_cancel()

            if outcome.cancelled:
                raise _Cancelled()

            if outcome.ok:
                self.events.emit(
                    PHASE_INSTALL,
                    RESULT_SUCCESS,
                    f"Installed {len(self.requirements.dependencies)} dependencies "
                    "into the skill directory.",
                    attempt,
                )
                return

            reason = _install_reason(outcome, self.skill)
            self._audit(
                "deploy",
                success=False,
                phase=PHASE_INSTALL,
                reason=f"attempt {attempt}: {reason}",
            )

            if not (outcome.timed_out or _recoverable(outcome.output)):
                raise DeploymentError(f"{reason} The failure is not recoverable.")

            if attempt >= attempts:
                raise DeploymentError(
                    f"{reason} The retry limit of {self.settings.retries} was reached."
                )

            self.events.emit(
                PHASE_INSTALL,
                RESULT_FAILURE,
                f"{reason} Retrying ({attempt + 1} of {attempts}).",
                attempt,
            )

    async def _smoke(self) -> None:
        """Start the entry point of the skill and stop it again."""
        self._begin(PHASE_SMOKE)

        if self.skill is None:
            raise DeploymentError("The deployment has no target to smoke test.")

        modules = _runtime_modules()

        if modules is None:
            raise DeploymentError(RUNTIME_UNAVAILABLE_REASON)

        outcome = await _smoke_test(
            self.skill,
            timeout=self.settings.smoke_timeout,
            cancel=self.cancel,
            runtime=modules[1],
        )

        if outcome.cancelled:
            raise _Cancelled()

        if not outcome.ok:
            raise DeploymentError(f"The smoke test failed: {outcome.reason}")

        self.events.emit(
            PHASE_SMOKE,
            RESULT_SUCCESS,
            "The entry point became ready and stopped cleanly.",
        )

    async def _register(self) -> None:
        """Write the start command and the deployment status to the registry."""
        self._begin(PHASE_REGISTER)

        if self.skill is None or self.user_root is None:
            raise DeploymentError("The deployment has no target to register.")

        self._check_cancel()
        reason = (
            f"The skill {self.skill.name} passed its smoke test and its start "
            "command is registered."
        )
        document = (
            json.dumps(
                {
                    "version": REGISTRY_FORMAT,
                    "name": self.skill.name,
                    "start_command": START_COMMAND,
                    "phase": PHASE_REGISTER,
                    "result": RESULT_SUCCESS,
                    "reason": reason,
                    "updated_at": time.time(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )

        try:
            written = await asyncio.to_thread(
                write_skill_registry,
                self.skill.name,
                document,
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )
        except SkillStoreError as err:
            message = f"The deployment registry could not be written: {err}"
            self._audit(
                "deploy_write_back", success=False, phase=PHASE_REGISTER, reason=message
            )
            raise DeploymentError(message) from err

        self.written_bytes = written.size
        self._audit(
            "deploy_write_back",
            success=True,
            phase=PHASE_REGISTER,
            body_bytes=written.size,
        )
        self.start_command = START_COMMAND
        self.events.emit(
            PHASE_REGISTER,
            RESULT_SUCCESS,
            "The start command and the deployment status were written to the "
            "skill registry.",
        )

    async def _rollback(self) -> None:
        """Remove what the deployment produced and emit the rollback events."""
        self.events.emit(
            PHASE_ROLLBACK,
            EVENT_STARTED,
            f"Rolling back the deployment of {self.label}.",
        )

        if self.skill is None or self.snapshot is None:
            self.events.emit(
                PHASE_ROLLBACK, RESULT_SUCCESS, "The deployment wrote nothing."
            )
            return

        try:
            await asyncio.to_thread(
                _restore, self.skill.directory / DEPLOYMENT_DIRNAME, self.snapshot
            )
        except OSError:
            logger.exception(
                "The rollback of the deployment of %s could not remove every artifact",
                self.label,
            )
            self.events.emit(
                PHASE_ROLLBACK,
                RESULT_FAILURE,
                "The rollback could not remove every artifact of the deployment.",
            )
            return

        self.events.emit(
            PHASE_ROLLBACK,
            RESULT_SUCCESS,
            "The deployment left no artifact behind.",
        )

    def _remove_backup(self) -> None:
        """Remove the previous installation a successful deployment replaced."""
        if self.skill is None or self.snapshot is None or not self.snapshot.site_moved:
            return

        backup = self.skill.directory / DEPLOYMENT_DIRNAME / PREVIOUS_SITE_DIRNAME

        try:
            shutil.rmtree(backup)
        except OSError:
            logger.warning(
                "The previous installation of the skill %s could not be removed",
                self.skill.name,
            )

    async def run(self) -> dict[str, Any]:
        """Run the deployment and return its tool result."""
        phase = PHASE_PLAN
        result = RESULT_FAILURE
        reason = ""

        try:
            # The plan and the probe read the disk, so they run in a thread.
            await asyncio.to_thread(self._plan)
            await asyncio.to_thread(self._probe)
            await self._install()
            await self._smoke()
            await self._register()
            phase = PHASE_REGISTER
            result = RESULT_SUCCESS
            reason = (
                f"The skill {self.label} was deployed. It is not enabled yet: "
                "enable it in the enabled skill list to use it."
            )
        except _Cancelled:
            phase = self.phase
            result = RESULT_CANCELLED
            reason = "The deployment was cancelled and rolled back."
            self.events.emit(phase, RESULT_CANCELLED, "The deployment was cancelled.")
        except DeploymentError as err:
            phase = err.phase or self.phase
            reason = _sanitize(err)
            self.events.emit(phase, RESULT_FAILURE, reason)
        except Exception:
            logger.exception("The deployment of %s failed unexpectedly", self.label)
            phase = self.phase
            reason = "The deployment failed unexpectedly and was rolled back."
            self.events.emit(phase, RESULT_FAILURE, reason)

        if result == RESULT_SUCCESS:
            await asyncio.to_thread(self._remove_backup)
        else:
            await self._rollback()

        _remember(
            DeploymentStatus(
                name=self.label,
                phase=phase,
                result=result,
                reason=reason,
                start_command=self.start_command,
                updated_at=time.time(),
            )
        )
        self._audit(
            "deploy",
            success=result == RESULT_SUCCESS,
            phase=phase,
            result=result,
            body_bytes=self.written_bytes,
            reason=None if result == RESULT_SUCCESS else reason,
        )

        return {
            "success": result == RESULT_SUCCESS,
            "action": "deploy",
            "name": self.label,
            "phase": phase,
            "result": result,
            "reason": reason,
            "start_command": self.start_command,
            "events": [event.as_dict() for event in self.events.events],
            "events_truncated": self.events.truncated,
            "notice": self.events.notice,
        }


async def deploy_skill(
    name: Any,
    *,
    config: Any,
    operator: str = "unknown",
    roots: Sequence[SkillRoot] | None = None,
    installer: Installer | None = None,
    sink: EventSink | None = None,
) -> dict[str, Any]:
    """Deploy one skill and return the result of the deployment.

    Args:
        name: The skill to deploy.
        config: The Frigate config. A deployment is refused when it does not
            enable the deployment tool.
        operator: The authenticated user, for the audit log.
        roots: The skill roots to resolve the target in. Defaults to
            `default_roots`.
        installer: The dependency installer, or None for the pip installer.
        sink: Called with every phase event that was not dropped.

    Returns:
        The tool result: the success flag, the phase and result the deployment
        ended with, the readable reason, the start command of a registered
        skill, the ordered phase events and whether events were dropped.
    """
    settings = deployment_settings(config)
    deployment = _Deployment(
        name=name,
        config=config,
        operator=operator,
        roots=roots,
        installer=installer,
        events=_EventLog(settings.max_phase_events, sink),
        settings=settings,
    )

    try:
        key = validate_skill_name(name)
    except SkillStoreError:
        key = None

    if key is not None:
        if key in _ACTIVE:
            return deployment.refused(
                f"A deployment of {key} is already running. Cancel it or wait "
                "for it to finish."
            )

        _ACTIVE[key] = deployment.cancel

    try:
        return await deployment.run()
    finally:
        if key is not None:
            _ACTIVE.pop(key, None)
