"""Explicit ``genai`` only configuration loading and target selection.

The runner never discovers a configuration on its own: the caller passes a
file path, only the ``genai`` section of that file is read, and every entry is
validated with the production :class:`~myVision.config.camera.genai.GenAIConfig`
model. ``config/config.yml`` and ``FRIGATE_CONFIG_FILE`` are never consulted.
Targets are selected by configured provider entry name (optionally with the
model that entry configures); anything else is rejected before a client is
built, so a rejected target never reaches a provider.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from myVision.config.camera.genai import GenAIConfig
from myVision.util.env import reload_sources

if TYPE_CHECKING:
    from myVision.genai import GenAIClient

logger = logging.getLogger(__name__)

MAX_REPORTED_ERRORS = 5


class ConfigError(Exception):
    """The explicit configuration source could not be read or validated."""


class TargetSelectionError(Exception):
    """A requested target is not configured."""


class ClientUnavailable(Exception):
    """A provider client could not be created."""


@dataclass(frozen=True)
class ProviderEntry:
    """One validated ``genai`` entry."""

    name: str
    config: GenAIConfig

    @property
    def model(self) -> str:
        return self.config.model

    @property
    def provider(self) -> str:
        return self.config.provider.value


@dataclass(frozen=True)
class LoadedConfig:
    """The ``genai`` section of one explicit configuration file."""

    path: Path
    entries: Mapping[str, ProviderEntry]
    skipped: Mapping[str, str]
    has_genai_section: bool

    @property
    def usable(self) -> bool:
        """Whether at least one entry can be turned into a provider client."""
        return bool(self.entries)

    def unavailable_reason(self) -> str | None:
        """Return why no provider can be used, or None when one can."""
        if self.entries:
            return None

        if not self.has_genai_section:
            return (
                f"{self.path} has no genai section, so no GenAI provider is configured"
            )

        if not self.skipped:
            return f"the genai section of {self.path} declares no provider entry"

        details = "; ".join(
            f"{name}: {reason}" for name, reason in self.skipped.items()
        )
        return f"no usable GenAI provider is configured in {self.path} ({details})"


@dataclass(frozen=True)
class TargetSpec:
    """One selected target: a configured provider entry and its model."""

    entry: str
    model: str

    @property
    def target_id(self) -> str:
        return f"{self.entry}:{self.model}"


def _format_validation_errors(err: ValidationError) -> str:
    """Summarize validation errors without echoing any input value.

    Pydantic error payloads can quote the offending input, and an ``api_key``
    is an input like any other, so only the field location and the message are
    reported.
    """
    parts: list[str] = []

    for detail in err.errors()[:MAX_REPORTED_ERRORS]:
        location = ".".join(str(item) for item in detail.get("loc", ())) or "<entry>"
        parts.append(f"{location}: {detail.get('msg', 'invalid value')}")

    remaining = len(err.errors()) - MAX_REPORTED_ERRORS
    if remaining > 0:
        parts.append(f"and {remaining} more")

    return "; ".join(parts)


def load_genai_config(path: str | Path) -> LoadedConfig:
    """Read only the ``genai`` section of ``path`` and validate every entry.

    Args:
        path: Explicit configuration file. YAML and JSON are both accepted.

    Returns:
        The usable provider entries in declaration order.

    Raises:
        ConfigError: The file is unreadable, is not a mapping, or an entry does
            not validate against ``GenAIConfig``.
    """
    source = Path(path).expanduser()

    try:
        text = source.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise ConfigError(f"configuration file not found: {source}") from err
    except UnicodeDecodeError as err:
        raise ConfigError(f"{source} is not UTF-8 text") from err
    except OSError as err:
        raise ConfigError(f"unable to read {source}: {err.strerror}") from err

    try:
        raw: Any = YAML(typ="safe").load(text)
    except YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark is not None else ""
        raise ConfigError(f"{source} is not valid YAML{where}") from err

    if raw is None:
        raw = {}

    if not isinstance(raw, Mapping):
        raise ConfigError(f"{source} must contain a mapping at the top level")

    section = raw.get("genai")
    if section is None:
        return LoadedConfig(
            path=source, entries={}, skipped={}, has_genai_section=False
        )

    if not isinstance(section, Mapping):
        raise ConfigError(
            f"the genai section of {source} must be a mapping of provider entry names"
        )

    # ``EnvString`` placeholders resolve from the process environment, the
    # secrets file and the credentials directory, exactly as they do for the
    # running service. The configuration file itself is never re-read here.
    reload_sources()

    from myVision.genai import PROVIDERS, load_providers

    load_providers()

    entries: dict[str, ProviderEntry] = {}
    skipped: dict[str, str] = {}

    for key, value in section.items():
        name = str(key)

        if not isinstance(value, Mapping):
            raise ConfigError(f"genai entry {name!r} in {source} must be a mapping")

        try:
            config = GenAIConfig.model_validate(dict(value))
        except ValidationError as err:
            raise ConfigError(
                f"genai entry {name!r} in {source} is invalid: "
                f"{_format_validation_errors(err)}"
            ) from err

        if config.provider not in PROVIDERS:
            skipped[name] = (
                f"provider {config.provider.value} has no client in this build"
            )
            continue

        entries[name] = ProviderEntry(name=name, config=config)

    return LoadedConfig(
        path=source, entries=entries, skipped=skipped, has_genai_section=True
    )


def parse_target(raw: str) -> tuple[str, str | None]:
    """Split ``entry`` or ``entry:model`` into its parts.

    The entry name is everything before the first colon, so a model id that
    itself contains colons (``llama3:8b``) stays intact.
    """
    text = raw.strip()

    if not text:
        raise TargetSelectionError("a target must not be empty")

    entry, separator, model = text.partition(":")
    if not entry:
        raise TargetSelectionError(f"invalid target {raw!r}: the entry name is missing")

    return entry, (model if separator and model else None)


def select_targets(loaded: LoadedConfig, requested: Sequence[str]) -> list[TargetSpec]:
    """Resolve requested targets against the configured provider entries.

    Args:
        loaded: The parsed ``genai`` section.
        requested: ``entry`` or ``entry:model`` strings, in the order given.

    Returns:
        One target per requested entry, in request order.

    Raises:
        TargetSelectionError: An entry is not configured, the requested model is
            not the model that entry configures, an entry configures no model,
            or a target was requested twice.
    """
    selected: list[TargetSpec] = []
    seen: set[str] = set()

    for raw in requested:
        entry_name, model = parse_target(raw)
        entry = loaded.entries.get(entry_name)

        if entry is None:
            known = ", ".join(sorted(loaded.entries)) or "none"
            raise TargetSelectionError(
                f"provider entry {entry_name!r} is not configured in {loaded.path} "
                f"(configured entries: {known})"
            )

        configured = entry.model
        if not configured:
            raise TargetSelectionError(
                f"provider entry {entry_name!r} in {loaded.path} configures no model"
            )

        if model is not None and model != configured:
            raise TargetSelectionError(
                f"model {model!r} is not configured for provider entry {entry_name!r} "
                f"in {loaded.path} (configured model: {configured!r})"
            )

        spec = TargetSpec(entry=entry_name, model=configured)
        if spec.target_id in seen:
            raise TargetSelectionError(f"target {spec.target_id!r} was requested twice")

        seen.add(spec.target_id)
        selected.append(spec)

    return selected


def build_client(entry: ProviderEntry, timeout_seconds: float) -> GenAIClient:
    """Create the provider client for one configured entry.

    Args:
        entry: The validated provider entry.
        timeout_seconds: Per request bound handed to the provider client.

    Returns:
        The provider client.

    Raises:
        ClientUnavailable: The provider client could not be created.
    """
    from myVision.genai import PROVIDERS

    provider_cls = PROVIDERS.get(entry.config.provider)
    if provider_cls is None:
        raise ClientUnavailable(
            f"provider {entry.provider} has no client in this build"
        )

    timeout = max(1, math.ceil(timeout_seconds))

    try:
        client = provider_cls(entry.config, timeout=timeout)
    except Exception as err:
        # The message can quote a provider payload, so only the exception type
        # is reported.
        raise ClientUnavailable(
            f"{type(err).__name__} while creating the {entry.provider} client"
        ) from err

    if getattr(client, "provider", None) is None:
        raise ClientUnavailable(f"the {entry.provider} provider did not initialize")

    return client
