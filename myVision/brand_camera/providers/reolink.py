"""Reolink adapter built on the documented CGI API and RTSP main stream.

The adapter logs in with the documented ``Login`` command, reads the device
and channel state with ``GetDevInfo`` and ``GetChannelStatus`` and resolves the
main stream encoding with ``GetEnc``. The live stream source is the documented
RTSP main stream path. Nothing else is called: event clips are not declared for
this provider, so the clip operations refuse with a readable reason instead of
guessing an interface.

Every request carries a timeout, every failure is classified and every message
is scrubbed before it leaves the adapter.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import requests

from myVision.brand_camera.errors import (
    BrandCameraError,
    BrandCameraFailure,
    provider_error,
)
from myVision.brand_camera.providers.base import (
    BrandAccountCredentials,
    BrandCameraAdapter,
    BrandDevice,
    BrandStream,
)

logger = logging.getLogger(__name__)

CGI_PATH = "/cgi-bin/api.cgi"
RTSP_PORT = 554
REQUEST_TIMEOUT_SECONDS = 10.0

# Encodings the documented main stream path can be built for.
_MAIN_STREAM_CODECS = ("h264", "h265")


def _split_host(host: str) -> tuple[str, int | None]:
    """Return the hostname and the optional HTTP port of a configured host."""
    text = host.strip()

    if text.startswith("[") and "]" in text:
        hostname, _, rest = text[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
        return hostname, int(port) if port.isdigit() else None

    if text.count(":") == 1:
        hostname, _, port = text.partition(":")
        return hostname, int(port) if port.isdigit() else None

    return text, None


def _authority(host: str) -> str:
    """Return a URL authority for a configured host, keeping an explicit port."""
    hostname, port = _split_host(host)
    authority = f"[{hostname}]" if ":" in hostname else hostname
    return f"{authority}:{port}" if port is not None else authority


def _rtsp_authority(host: str) -> str:
    """Return the RTSP authority, which always uses the documented port."""
    hostname, _ = _split_host(host)
    authority = f"[{hostname}]" if ":" in hostname else hostname
    return f"{authority}:{RTSP_PORT}"


class ReolinkAdapter(BrandCameraAdapter):
    """Adapter for Reolink cameras and NVRs reached over the local network."""

    provider_id = "reolink"

    def __init__(
        self,
        session: requests.Session | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout

    def _error(
        self,
        account: BrandAccountCredentials,
        failure: BrandCameraFailure,
        message: str,
        device_id: str | None = None,
    ) -> BrandCameraError:
        return provider_error(
            failure,
            message,
            secrets=account.secrets(),
            provider=self.provider_id,
            account=account.account_id,
            device_id=device_id,
        )

    def _cgi_url(
        self, account: BrandAccountCredentials, command: str, token: str | None
    ) -> str:
        host = account.get("host")
        url = f"http://{_authority(host)}{CGI_PATH}?cmd={command}"

        if token:
            url = f"{url}&token={quote(token, safe='')}"

        return url

    def _call(
        self,
        account: BrandAccountCredentials,
        command: str,
        params: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        """Run one CGI command and return its ``value`` mapping."""
        url = self._cgi_url(account, command, token)
        body = [{"cmd": command, "action": 0, "param": params or {}}]

        try:
            response = self._session.post(url, json=body, timeout=self._timeout)
        except requests.RequestException as error:
            raise self._error(
                account,
                BrandCameraFailure.network_unreachable,
                f"The Reolink device could not be reached for {command}: {error}",
            ) from error

        if response.status_code in (401, 403):
            raise self._error(
                account,
                BrandCameraFailure.authentication_failed,
                "The Reolink device rejected the account credentials",
            )

        if response.status_code != 200:
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                f"The Reolink device answered HTTP {response.status_code} for {command}",
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                f"The Reolink device returned a non JSON answer for {command}",
            ) from error

        entries = payload if isinstance(payload, list) else [payload]
        entry = next(
            (
                item
                for item in entries
                if isinstance(item, dict) and item.get("cmd") == command
            ),
            None,
        )

        if entry is None and entries and isinstance(entries[0], dict):
            entry = entries[0]

        if not isinstance(entry, dict):
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                f"The Reolink device returned an unexpected answer for {command}",
            )

        code = entry.get("code")

        if code not in (0, None):
            detail = entry.get("error")
            reason = detail.get("detail") if isinstance(detail, dict) else None

            if command == "Login":
                raise self._error(
                    account,
                    BrandCameraFailure.authentication_failed,
                    "The Reolink device rejected the account credentials"
                    + (f": {reason}" if isinstance(reason, str) else ""),
                )

            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                f"The Reolink device refused {command}"
                + (f": {reason}" if isinstance(reason, str) else ""),
            )

        value = entry.get("value")

        if not isinstance(value, dict):
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                f"The Reolink device returned no value for {command}",
            )

        return value

    def _login(self, account: BrandAccountCredentials) -> str:
        """Return a session token for the account."""
        host = account.get("host")
        username = account.get("username")
        password = account.get("password")

        if not host or not username or not password:
            raise self._error(
                account,
                BrandCameraFailure.invalid_request,
                "The account is missing the host, username or password field",
            )

        value = self._call(
            account,
            "Login",
            {"User": {"userName": username, "password": password}},
        )
        token = value.get("Token")
        name = token.get("name") if isinstance(token, dict) else None

        if not isinstance(name, str) or not name:
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                "The Reolink device returned no session token",
            )

        return name

    def _device_info(
        self, account: BrandAccountCredentials, token: str
    ) -> dict[str, Any]:
        """Return the documented device information mapping."""
        value = self._call(account, "GetDevInfo", token=token)
        info = value.get("DevInfo")

        if not isinstance(info, dict):
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                "The Reolink device returned no device information",
            )

        return info

    def _channel_status(
        self, account: BrandAccountCredentials, token: str
    ) -> list[dict[str, Any]] | None:
        """Return the channel status entries, or None when unsupported.

        A firmware that does not answer the documented channel status command
        is not an error: the device information still names how many channels
        the host has.
        """
        try:
            value = self._call(account, "GetChannelStatus", token=token)
        except BrandCameraError as error:
            if error.failure is BrandCameraFailure.interface_unavailable:
                logger.debug(
                    "Reolink channel status is unavailable for account %s",
                    account.account_id,
                )
                return None
            raise

        status = value.get("status")

        if status is None:
            return None

        if not isinstance(status, list) or any(
            not isinstance(item, dict) for item in status
        ):
            raise self._error(
                account,
                BrandCameraFailure.interface_unavailable,
                "The Reolink device returned an unexpected channel status",
            )

        return status

    def _channels(
        self, account: BrandAccountCredentials, token: str
    ) -> list[BrandDevice]:
        """Return the channels of the host, from status or device information."""
        info = self._device_info(account, token)
        device_name = info.get("name")
        channel_count = info.get("channelNum")
        status = self._channel_status(account, token)

        if status is None:
            if isinstance(channel_count, bool) or not isinstance(channel_count, int):
                raise self._error(
                    account,
                    BrandCameraFailure.interface_unavailable,
                    "The Reolink device does not report its channel count",
                )

            if channel_count < 1:
                raise self._error(
                    account,
                    BrandCameraFailure.no_devices,
                    "The account has no cameras",
                )

            name = (
                device_name
                if isinstance(device_name, str) and device_name
                else "Camera"
            )
            # the login and the device information call both succeeded on this
            # host, so the channel is reachable even without a status entry
            return [
                BrandDevice(
                    device_id=str(index),
                    name=f"{name} {index + 1}" if channel_count > 1 else name,
                    online=True,
                    available=True,
                )
                for index in range(channel_count)
            ]

        if not status:
            raise self._error(
                account,
                BrandCameraFailure.no_devices,
                "The account has no cameras",
            )

        devices: list[BrandDevice] = []

        for item in status:
            channel = item.get("channel")
            online = item.get("online")
            entry_name = item.get("name")

            if isinstance(channel, bool) or not isinstance(channel, int):
                raise self._error(
                    account,
                    BrandCameraFailure.interface_unavailable,
                    "The Reolink device returned a channel without an index",
                )

            if isinstance(entry_name, str) and entry_name:
                name = entry_name
            elif isinstance(device_name, str) and device_name:
                name = f"{device_name} {channel + 1}"
            else:
                name = f"Camera {channel + 1}"

            is_online = bool(online)
            devices.append(
                BrandDevice(
                    device_id=str(channel),
                    name=name,
                    online=is_online,
                    available=is_online,
                )
            )

        return devices

    def discover(self, account: BrandAccountCredentials) -> list[BrandDevice]:
        """Return every channel the account host exposes."""
        token = self._login(account)
        return self._channels(account, token)

    def resolve_stream(
        self, account: BrandAccountCredentials, device_id: str
    ) -> BrandStream:
        """Return the documented RTSP main stream source of one channel."""
        token = self._login(account)

        try:
            channel = int(device_id)
        except (TypeError, ValueError) as error:
            raise self._error(
                account,
                BrandCameraFailure.invalid_request,
                f"Device '{device_id}' is not a valid Reolink channel",
                device_id=device_id,
            ) from error

        if channel < 0:
            raise self._error(
                account,
                BrandCameraFailure.invalid_request,
                f"Device '{device_id}' is not a valid Reolink channel",
                device_id=device_id,
            )

        devices = self._channels(account, token)
        device = next(
            (item for item in devices if item.device_id == str(channel)), None
        )

        if device is None:
            raise self._error(
                account,
                BrandCameraFailure.invalid_request,
                f"Device '{device_id}' is not part of this account",
                device_id=device_id,
            )

        value = self._call(account, "GetEnc", {"channel": channel}, token=token)
        encoding = value.get("Enc")
        main_stream = encoding.get("mainStream") if isinstance(encoding, dict) else None
        codec = main_stream.get("vType") if isinstance(main_stream, dict) else None
        width = main_stream.get("width") if isinstance(main_stream, dict) else None
        height = main_stream.get("height") if isinstance(main_stream, dict) else None

        if not isinstance(codec, str) or codec.lower() not in _MAIN_STREAM_CODECS:
            raise self._error(
                account,
                BrandCameraFailure.constraint_unmet,
                f"Device '{device.name}' does not expose a documented main stream encoding",
                device_id=device_id,
            )

        source = (
            f"rtsp://{quote(account.get('username'), safe='')}"
            f":{quote(account.get('password'), safe='')}"
            f"@{_rtsp_authority(account.get('host'))}"
            f"/{codec.lower()}Preview_{channel + 1:02d}_main"
        )

        return BrandStream(
            source=source,
            device_id=str(channel),
            device_name=device.name,
            codec=codec.lower(),
            width=width
            if isinstance(width, int) and not isinstance(width, bool)
            else None,
            height=height
            if isinstance(height, int) and not isinstance(height, bool)
            else None,
        )


def create_adapter() -> ReolinkAdapter:
    """Return a new Reolink adapter."""
    return ReolinkAdapter()


__all__ = [
    "CGI_PATH",
    "REQUEST_TIMEOUT_SECONDS",
    "RTSP_PORT",
    "ReolinkAdapter",
    "create_adapter",
]
