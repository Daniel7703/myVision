"""Configuration models and raw YAML helpers for brand camera accounts.

An account names a registered provider and carries the credential fields that
provider declares. Every declared field is a credential: it is masked in every
response and export, and a validation error never echoes its value, so a
rejected configuration can be logged without leaking anything.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from io import StringIO
from typing import Annotated, Any

import ruamel.yaml
from pydantic import Field, PlainValidator, model_validator

from myVision.brand_camera.registry import (
    CredentialKind,
    credential_field_names,
    credential_fields,
    known_provider_ids,
)
from myVision.config.base import FrigateBaseModel
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.util.builtin import clean_camera_user_pass, is_masked_camera_path
from myVision.util.env import UnknownVariableError, validate_env_string

__all__ = [
    "ACCOUNT_ID_PATTERN",
    "BrandAccountConfig",
    "BrandCamerasConfig",
    "redact_brand_camera_credentials_yaml",
    "redact_brand_stream_sources_yaml",
    "restore_masked_brand_camera_credentials",
    "restore_masked_brand_stream_sources",
    "sanitize_brand_camera_input",
]

ACCOUNT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"

_ACCOUNT_ID_RE = re.compile(ACCOUNT_ID_PATTERN)
_HOST_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_HOST_FORBIDDEN = ("://", "/", "@", "?", "#", "\\")


class _MaskedInput:
    """Wrapper that keeps a credential value out of pydantic error payloads.

    Pydantic echoes the rejected input in its errors, and a rejected config is
    logged with the full error. The wrapper is unwrapped again by the
    credential validator, so a validated config holds the real values.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __repr__(self) -> str:
        return "<redacted credential>"


class _SanitizedMapping(dict):
    """Mapping whose repr never shows a value, so a model error stays clean."""

    _repr = "<brand camera account>"

    def __repr__(self) -> str:
        return self._repr


class _SanitizedConfig(_SanitizedMapping):
    """Sanitized root config mapping."""

    _repr = "<config>"


def _wrap(value: Any) -> Any:
    return value if isinstance(value, _MaskedInput) else _MaskedInput(value)


def _unwrap(value: Any) -> Any:
    return value.value if isinstance(value, _MaskedInput) else value


def _credential_value(value: Any) -> str | None:
    """Validate one credential value and resolve its environment placeholders.

    Args:
        value: Raw or wrapped value from the configuration.

    Returns:
        The resolved string value, or None when the field is unset.

    Raises:
        ValueError: The value is not a string or holds an undefined
            ``{FRIGATE_*}`` placeholder. The message never contains the value.
    """
    raw = _unwrap(value)

    if raw is None:
        return None

    if not isinstance(raw, str):
        raise ValueError("must be a string")

    if raw == REDACTED_CREDENTIAL_SENTINEL:
        raise ValueError(
            "holds the redacted placeholder but no saved value exists; "
            "enter the real value"
        )

    try:
        return validate_env_string(raw)
    except UnknownVariableError as error:
        # The message names the placeholder, never the value.
        raise ValueError(str(error)) from None
    except ValueError:
        # The shared substitution reports the text near a malformed
        # placeholder, which would echo a fragment of the credential.
        raise ValueError("contains a malformed {FRIGATE_*} placeholder") from None


BrandCredential = Annotated[str | None, PlainValidator(_credential_value)]


def _host_problem(value: str) -> str | None:
    """Return a readable problem for a host value, or None when it is usable."""
    text = value.strip()

    if not text:
        return "must not be empty"

    if any(character.isspace() for character in text):
        return "must not contain whitespace"

    for forbidden in _HOST_FORBIDDEN:
        if forbidden in text:
            return f"must not include '{forbidden}'"

    hostname = text
    port: int | None = None

    if text.startswith("[") and "]" in text:
        hostname, _, rest = text[1:].partition("]")

        if rest.startswith(":"):
            port = _port_problem(rest[1:])
        elif rest:
            return "must not include anything after the address"

        if isinstance(port, str):
            return port
    elif text.count(":") == 1:
        hostname, _, port_text = text.partition(":")
        port = _port_problem(port_text)

        if isinstance(port, str):
            return port

    if not hostname:
        return "must include a host name or address"

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        labels = hostname.rstrip(".").split(".")

        if not labels or any(not _HOST_LABEL_RE.fullmatch(label) for label in labels):
            return "must be a host name or an IP address"

    return None


def _port_problem(text: str) -> int | str:
    """Return the port of a host suffix, or a readable problem for it."""
    if not text.isdigit():
        return "must use a numeric port"

    port = int(text)
    return port if 1 <= port <= 65535 else "must use a port between 1 and 65535"


def _sanitize_account_entry(entry: Any) -> Any:
    """Return an account entry whose credential values cannot be echoed."""
    if not isinstance(entry, Mapping):
        return _wrap(entry)

    account = _SanitizedMapping()

    for key, value in entry.items():
        account[key] = value if key == "provider" else _wrap(value)

    return account


def _validate_account(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one account mapping and return it with wrapped credentials.

    Args:
        data: Raw account mapping from the configuration.

    Returns:
        A sanitized mapping whose credential values are wrapped.

    Raises:
        ValueError: The provider is unknown, a declared field is missing or
            empty, an undeclared field is present, or a host is not usable.
            The message never contains a credential value.
    """
    provider = _unwrap(data.get("provider"))

    if not isinstance(provider, str) or not provider:
        raise ValueError("brand account must name a provider")

    if provider not in known_provider_ids():
        supported = ", ".join(known_provider_ids()) or "none"
        raise ValueError(
            f"brand provider '{provider}' is not supported; "
            f"supported providers: {supported}"
        )

    declared = {field.name: field for field in credential_fields(provider)}
    declared_names = ", ".join(declared) or "none"
    sanitized: dict[str, Any] = _SanitizedMapping({"provider": provider})

    for key, value in data.items():
        if key == "provider":
            continue

        if key not in declared:
            raise ValueError(
                f"brand account field '{key}' is not declared by provider "
                f"'{provider}'; declared fields: {declared_names}"
            )

        sanitized[key] = _wrap(value)

    for name, field in declared.items():
        raw = _unwrap(data.get(name))

        if field.required and (raw is None or raw == ""):
            raise ValueError(
                f"brand account field '{name}' is required by provider '{provider}'"
            )

        if raw is None:
            continue

        if not isinstance(raw, str):
            raise ValueError(f"brand account field '{name}' must be a string")

        if field.kind is CredentialKind.host:
            try:
                resolved = validate_env_string(raw)
            except ValueError:
                # the credential validator reports the undefined placeholder
                resolved = None

            problem = _host_problem(resolved) if resolved is not None else None

            if problem is not None:
                raise ValueError(f"brand account field '{name}' {problem}")

    return sanitized


class BrandAccountConfig(FrigateBaseModel):
    """One configured brand account with its declared credential fields."""

    provider: str = Field(
        title="Provider",
        description="Registered brand provider this account belongs to, such as reolink. An unregistered provider is rejected.",
    )
    host: BrandCredential = Field(
        default=None,
        title="Host",
        description="Host name or IP address of the device the account belongs to. Providers that declare a host require it.",
    )
    region: BrandCredential = Field(
        default=None,
        title="Region",
        description="Cloud region of the account, for providers that declare one.",
    )
    username: BrandCredential = Field(
        default=None,
        title="Username",
        description="Account user name. Saved values are redacted when the configuration is read.",
    )
    password: BrandCredential = Field(
        default=None,
        title="Password",
        description="Account password. Saved values are redacted when the configuration is read.",
    )
    token: BrandCredential = Field(
        default=None,
        title="Token",
        description="Account token, for providers that authenticate with a token. Saved values are redacted when the configuration is read.",
    )

    @model_validator(mode="before")
    @classmethod
    def validate_account(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data

        return _validate_account(data)

    def credential_values(self) -> dict[str, str]:
        """Return the declared credential values of this account."""
        values: dict[str, str] = {}

        for name in credential_field_names(self.provider):
            value = getattr(self, name, None)

            if isinstance(value, str) and value:
                values[name] = value

        return values


class BrandCamerasConfig(FrigateBaseModel):
    """The brand_cameras config section."""

    accounts: dict[str, BrandAccountConfig] = Field(
        default_factory=dict,
        title="Accounts",
        description="Brand accounts, keyed by account identifier. Each account names a registered provider and carries the credential fields that provider declares. Saved credentials are redacted when the configuration is read.",
    )

    @model_validator(mode="before")
    @classmethod
    def sanitize_accounts(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data

        accounts = data.get("accounts")

        if not isinstance(accounts, Mapping):
            return data

        sanitized = _SanitizedMapping(data)
        sanitized["accounts"] = {
            name: _sanitize_account_entry(entry) for name, entry in accounts.items()
        }

        for name in sanitized["accounts"]:
            if not isinstance(name, str) or not _ACCOUNT_ID_RE.fullmatch(name):
                raise ValueError(
                    "brand account identifiers must start with a letter or digit "
                    "and may contain letters, digits, '_', '.' and '-'"
                )

        return sanitized


def sanitize_brand_camera_input(data: Any) -> Any:
    """Return a config mapping whose brand account credentials cannot leak.

    Credential values are wrapped, so a field level error echoes a placeholder
    instead of the value, and the mapping repr is sanitized, so a model level
    error cannot print the whole config.

    Args:
        data: Raw config mapping handed to pydantic.

    Returns:
        The sanitized mapping, or the input unchanged when it holds no brand
        account.
    """
    if not isinstance(data, Mapping):
        return data

    section = data.get("brand_cameras")

    if not isinstance(section, Mapping):
        return data

    accounts = section.get("accounts")

    if not isinstance(accounts, Mapping):
        return data

    sanitized_section = _SanitizedMapping(section)
    sanitized_section["accounts"] = {
        name: _sanitize_account_entry(entry) for name, entry in accounts.items()
    }
    sanitized = _SanitizedConfig(data)
    sanitized["brand_cameras"] = sanitized_section

    return sanitized


def _round_trip_yaml() -> ruamel.yaml.YAML:
    yaml = ruamel.yaml.YAML()
    yaml.preserve_quotes = True
    return yaml


def _yaml_accounts(data: Any) -> dict[str, dict[str, Any]]:
    """Return the account mappings of a parsed config, keyed by account id."""
    if not isinstance(data, dict):
        return {}

    section = data.get("brand_cameras")

    if not isinstance(section, dict):
        return {}

    accounts = section.get("accounts")

    if not isinstance(accounts, dict):
        return {}

    return {
        str(name): account
        for name, account in accounts.items()
        if isinstance(account, dict)
    }


def _account_credential_keys(account: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the keys of an account that hold credentials."""
    declared = credential_field_names(account.get("provider"))

    if declared:
        return declared

    # an unregistered provider has no declarations, so every value except the
    # provider name is treated as a credential
    return tuple(key for key in account if key != "provider")


def _yaml_streams(data: Any) -> dict[str, Any]:
    """Return the go2rtc stream mapping of a parsed config."""
    if not isinstance(data, dict):
        return {}

    go2rtc = data.get("go2rtc")

    if not isinstance(go2rtc, dict):
        return {}

    streams = go2rtc.get("streams")

    return streams if isinstance(streams, dict) else {}


def _dump(yaml: ruamel.yaml.YAML, data: Any) -> str:
    buffer = StringIO()
    yaml.dump(data, buffer)
    return buffer.getvalue()


def redact_brand_camera_credentials_yaml(raw_config: str) -> str:
    """Return raw config YAML with every saved brand credential redacted.

    Args:
        raw_config: The saved config file text.

    Returns:
        The text with brand account credential values replaced by the redaction
        sentinel. The text is returned unchanged when it holds no saved brand
        credential.

    Raises:
        ruamel.yaml.YAMLError: The text is not valid YAML.
    """
    yaml = _round_trip_yaml()
    data = yaml.load(raw_config)
    accounts = _yaml_accounts(data)
    changed = False

    for account in accounts.values():
        for key in _account_credential_keys(account):
            if key in account and account[key] not in (None, ""):
                account[key] = REDACTED_CREDENTIAL_SENTINEL
                changed = True

    if not changed:
        return raw_config

    return _dump(yaml, data)


def restore_masked_brand_camera_credentials(
    new_config: str, saved_config: str
) -> tuple[str, str | None]:
    """Replace redacted brand credentials in submitted YAML with saved values.

    Args:
        new_config: The submitted config file text.
        saved_config: The saved config file text the redacted values came from.

    Returns:
        The submitted text with every redacted credential replaced by its saved
        value, and None. When a redacted credential has no saved value the
        submitted text is returned unchanged with a readable error message.

    Raises:
        ruamel.yaml.YAMLError: Either text is not valid YAML.
    """
    yaml = _round_trip_yaml()
    new_data = yaml.load(new_config)
    new_accounts = _yaml_accounts(new_data)
    masked = [
        (name, key)
        for name, account in new_accounts.items()
        for key in _account_credential_keys(account)
        if account.get(key) == REDACTED_CREDENTIAL_SENTINEL
    ]

    if not masked:
        return new_config, None

    saved_accounts = _yaml_accounts(yaml.load(saved_config or "{}"))

    for name, key in masked:
        saved_value = saved_accounts.get(name, {}).get(key)

        if saved_value is None or saved_value == REDACTED_CREDENTIAL_SENTINEL:
            return new_config, (
                f"Brand account '{name}' credential '{key}' holds the redacted "
                "placeholder but no saved value exists; enter the real value"
            )

        new_accounts[name][key] = saved_value

    return _dump(yaml, new_data), None


def _mask_stream(stream: Any) -> tuple[Any, bool]:
    """Return a stream value with its credentials masked, and whether it changed."""
    if isinstance(stream, str):
        masked = clean_camera_user_pass(stream)
        return masked, masked != stream

    if isinstance(stream, list):
        masked_list = []
        changed = False

        for entry in stream:
            if isinstance(entry, str):
                masked_entry = clean_camera_user_pass(entry)
                changed = changed or masked_entry != entry
                masked_list.append(masked_entry)
            else:
                masked_list.append(entry)

        return masked_list, changed

    return stream, False


def redact_brand_stream_sources_yaml(
    raw_config: str, stream_names: Iterable[str]
) -> str:
    """Return raw config YAML with brand owned go2rtc sources masked.

    A provider resolved stream source embeds the account credentials, so an
    export must not show it in clear text.

    Args:
        raw_config: The saved config file text.
        stream_names: go2rtc stream names that belong to brand cameras.

    Returns:
        The text with the credentials of the named streams masked. The text is
        returned unchanged when no named stream holds a credential.

    Raises:
        ruamel.yaml.YAMLError: The text is not valid YAML.
    """
    names = set(stream_names)

    if not names:
        return raw_config

    yaml = _round_trip_yaml()
    data = yaml.load(raw_config)
    streams = _yaml_streams(data)
    changed = False

    for name in names:
        if name not in streams:
            continue

        masked, stream_changed = _mask_stream(streams[name])

        if stream_changed:
            streams[name] = masked
            changed = True

    if not changed:
        return raw_config

    return _dump(yaml, data)


def _holds_masked_stream(stream: Any) -> bool:
    if isinstance(stream, str):
        return is_masked_camera_path(stream)

    if isinstance(stream, list):
        return any(
            isinstance(entry, str) and is_masked_camera_path(entry) for entry in stream
        )

    return False


def restore_masked_brand_stream_sources(
    new_config: str, saved_config: str, stream_names: Iterable[str]
) -> tuple[str, str | None]:
    """Replace masked brand owned go2rtc sources in submitted YAML.

    Args:
        new_config: The submitted config file text.
        saved_config: The saved config file text the masked values came from.
        stream_names: go2rtc stream names that belong to brand cameras.

    Returns:
        The submitted text with every masked brand stream source replaced by its
        saved value, and None. When a masked source has no saved value the
        submitted text is returned unchanged with a readable error message.

    Raises:
        ruamel.yaml.YAMLError: Either text is not valid YAML.
    """
    names = set(stream_names)

    if not names:
        return new_config, None

    yaml = _round_trip_yaml()
    new_data = yaml.load(new_config)
    new_streams = _yaml_streams(new_data)
    masked = [
        name
        for name in names
        if name in new_streams and _holds_masked_stream(new_streams[name])
    ]

    if not masked:
        return new_config, None

    saved_streams = _yaml_streams(yaml.load(saved_config or "{}"))

    for name in masked:
        saved_value = saved_streams.get(name)
        saved_masked, _ = _mask_stream(saved_value)

        if saved_value is None or saved_masked != new_streams[name]:
            return new_config, (
                f"go2rtc stream '{name}' holds masked credentials that could not "
                "be matched to a saved source; resend it with real credentials"
            )

        new_streams[name] = saved_value

    return _dump(yaml, new_data), None
