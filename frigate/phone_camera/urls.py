"""Resolve pairing links that a phone can actually reach."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit, urlunsplit

import psutil

LOOPBACK_HOSTNAMES = {"localhost", "localhost.localdomain"}
_VIRTUAL_INTERFACE_PREFIXES = ("docker", "veth", "virbr", "vmnet", "cni")


@dataclass(frozen=True)
class PairingUrlOption:
    """One candidate address for the phone pairing page."""

    url: str
    source: str
    interface: str | None
    secure: bool
    usable: bool

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "source": self.source,
            "interface": self.interface,
            "secure": self.secure,
            "usable": self.usable,
        }


@dataclass(frozen=True)
class PairingUrlResolution:
    """The preferred pairing link and all detected alternatives."""

    pairing_url: str | None
    status: str
    options: tuple[PairingUrlOption, ...]

    def to_response_fields(self) -> dict:
        return {
            "pairing_url": self.pairing_url,
            "pairing_url_status": self.status,
            "pairing_url_options": [option.to_dict() for option in self.options],
        }


def _first_header(value: str | None) -> str:
    """Return the first value from a comma separated proxy header."""
    if not value:
        return ""
    return value.split(",", 1)[0].strip()


def _host_is_loopback(hostname: str | None) -> bool:
    """Return whether a hostname points back at the browser's own machine."""
    if not hostname:
        return True

    normalized = hostname.strip("[]").lower().rstrip(".")
    if normalized in LOOPBACK_HOSTNAMES or normalized.endswith(".localhost"):
        return True

    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _address_is_usable(value: str) -> bool:
    """Return whether an interface address can be reached from another device."""
    address = value.split("%", 1)[0]
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False

    return not (
        parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_unspecified
    )


def _normalize_path(path: str) -> str:
    """Normalize a base path to either an empty string or a leading slash."""
    path = path.strip()
    if not path or path == "/":
        return ""
    if not path.startswith("/"):
        path = f"/{path}"
    return path.rstrip("/")


def _join_path(base_path: str, filename: str) -> str:
    if not base_path:
        return f"/{filename}"
    return f"{base_path}/{filename}"


def _netloc(host: str, port: int | None, scheme: str) -> str:
    """Build a URL authority and omit the scheme's default port."""
    hostname = host.strip()
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"

    if port is not None and not (
        (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    ):
        return f"{hostname}:{port}"

    return hostname


def _build_url(
    scheme: str,
    netloc: str,
    base_path: str,
    camera: str,
    code: str,
) -> str:
    return urlunsplit(
        (
            scheme,
            netloc,
            _join_path(base_path, "phone-camera.html"),
            urlencode({"camera": camera, "code": code}),
            "",
        )
    )


def _request_scheme(request: object) -> str:
    scheme = _first_header(
        getattr(request, "headers", {}).get("x-forwarded-proto")
    )
    if not scheme:
        scheme = getattr(getattr(request, "url", None), "scheme", "http")

    return scheme if scheme in ("http", "https") else "http"


def _request_host(request: object) -> str:
    headers = getattr(request, "headers", {})
    host = _first_header(headers.get("x-forwarded-host"))
    if host:
        return host

    host = _first_header(headers.get("host"))
    if host:
        return host

    return getattr(getattr(request, "url", None), "netloc", "")


def _ingress_path(request: object) -> str:
    headers = getattr(request, "headers", {})
    return _normalize_path(
        _first_header(headers.get("x-ingress-path"))
        or _first_header(headers.get("x-forwarded-prefix"))
    )


def _hostname_from_authority(authority: str) -> str | None:
    try:
        return urlsplit(f"//{authority}").hostname
    except ValueError:
        return None


def _default_route_interfaces() -> set[str]:
    """Return interfaces that carry the IPv4 default route."""
    interfaces: set[str] = set()
    try:
        with open("/proc/net/route") as route_file:
            next(route_file, None)
            for line in route_file:
                parts = line.split()
                if len(parts) > 1 and parts[1] == "00000000":
                    interfaces.add(parts[0])
    except OSError:
        pass
    return interfaces


def _interface_options(
    scheme: str,
    base_path: str,
    camera: str,
    code: str,
    interface_port: int,
) -> list[PairingUrlOption]:
    try:
        addresses = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except (AttributeError, OSError, psutil.Error):
        return []

    defaults = _default_route_interfaces()
    candidates: list[tuple[int, int, str, PairingUrlOption]] = []

    for interface, entries in addresses.items():
        if interface.startswith(_VIRTUAL_INTERFACE_PREFIXES):
            continue

        interface_stats = stats.get(interface)
        if interface_stats is not None and not interface_stats.isup:
            continue

        for entry in entries:
            if entry.family not in (socket.AF_INET, socket.AF_INET6):
                continue

            address = str(entry.address).split("%", 1)[0]
            if not _address_is_usable(address):
                continue

            netloc = _netloc(address, interface_port, scheme)
            option = PairingUrlOption(
                url=_build_url(scheme, netloc, base_path, camera, code),
                source="interface",
                interface=interface,
                secure=scheme == "https",
                usable=scheme == "https",
            )
            candidates.append(
                (
                    0 if interface in defaults else 1,
                    0 if entry.family == socket.AF_INET else 1,
                    interface,
                    option,
                )
            )

    candidates.sort(key=lambda item: item[:3])
    return [item[3] for item in candidates]


def resolve_pairing_url(
    request: object,
    public_url: str | None,
    camera: str,
    code: str,
    *,
    interface_port: int,
) -> PairingUrlResolution:
    """Resolve a phone-reachable URL for the generated pairing code.

    Candidates are ordered: explicitly configured public URL, the non-loopback
    address used to open the UI, then non-loopback server interface addresses.
    Loopback addresses are never offered because they resolve on the phone
    itself rather than the myVision server.
    """
    options: list[PairingUrlOption] = []
    seen: set[str] = set()

    def add(option: PairingUrlOption) -> None:
        if option.url in seen:
            return
        seen.add(option.url)
        options.append(option)

    if public_url:
        parsed = urlsplit(public_url)
        public_option = PairingUrlOption(
            url=_build_url(
                parsed.scheme,
                parsed.netloc,
                _normalize_path(parsed.path),
                camera,
                code,
            ),
            source="public_url",
            interface=None,
            secure=parsed.scheme == "https",
            usable=parsed.scheme == "https"
            and not _host_is_loopback(parsed.hostname),
        )
        add(public_option)

    scheme = _request_scheme(request)
    base_path = _ingress_path(request)
    host = _request_host(request)
    hostname = _hostname_from_authority(host)

    if host and not _host_is_loopback(hostname):
        add(
            PairingUrlOption(
                url=_build_url(scheme, host, base_path, camera, code),
                source="request",
                interface=None,
                secure=scheme == "https",
                usable=scheme == "https",
            )
        )

    for option in _interface_options(
        scheme,
        base_path,
        camera,
        code,
        interface_port,
    ):
        add(option)

    pairing_url = next(
        (option.url for option in options if option.usable),
        None,
    )
    if pairing_url is not None:
        status = "ready"
    elif options:
        status = "insecure"
    else:
        status = "unavailable"

    return PairingUrlResolution(
        pairing_url=pairing_url,
        status=status,
        options=tuple(options),
    )
