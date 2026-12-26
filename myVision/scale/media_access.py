"""Signed direct and controlled tunnel media access adapters."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Protocol, cast
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from myVision.scale.media import (
    MediaAccessDeniedError,
    MediaLocation,
    MediaLocatorError,
    MediaNotFoundError,
    MediaUnavailableError,
)

logger = logging.getLogger(__name__)


class MediaAccessError(MediaLocatorError):
    """Base error for media access adapters and gateways."""


class InvalidMediaAccessError(MediaAccessError, ValueError):
    """Raised when adapter configuration or request parameters are invalid."""


class MediaSignatureError(MediaAccessDeniedError):
    """Raised when a media access signature is missing or invalid."""


class MediaSignatureExpiredError(MediaSignatureError):
    """Raised when a media access grant has expired."""


class MediaGatewayUnavailableError(MediaAccessError):
    """Raised when no edge tunnel is connected for a media gateway request."""


class MediaGatewayError(MediaAccessError):
    """Raised when a tunnel fetch fails with an invalid response."""


class MediaAccessMode(str, Enum):
    direct_signed = "direct-signed"
    tunnel_gateway = "tunnel-gateway"


class MediaAccessAdapter(Protocol):
    mode: MediaAccessMode

    def build_url(
        self,
        location: MediaLocation,
        subject: str,
        expires_at: float,
    ) -> str: ...


def _secret_bytes(secret: str | bytes) -> bytes:
    if isinstance(secret, str):
        value = secret.encode("utf-8")
    elif isinstance(secret, bytes):
        value = secret
    else:
        raise InvalidMediaAccessError("media access signing key must be str or bytes")
    if not value:
        raise InvalidMediaAccessError("media access signing key must not be empty")
    return value


def _expiry_text(expires_at: float) -> str:
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        raise InvalidMediaAccessError("expires_at must be a finite number")
    value = float(expires_at)
    if not math.isfinite(value) or value < 0:
        raise InvalidMediaAccessError("expires_at must be finite and non-negative")
    if value.is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _signature(
    secret: str | bytes,
    *,
    scope: str,
    resource: str,
    subject: str,
    expires: str,
) -> str:
    key = _secret_bytes(secret)
    if not isinstance(scope, str) or not scope:
        raise InvalidMediaAccessError("signature scope must not be empty")
    if not isinstance(resource, str) or not resource:
        raise InvalidMediaAccessError("signature resource must not be empty")
    if not isinstance(subject, str) or not subject.strip():
        raise InvalidMediaAccessError("signature subject must not be empty")
    payload = "\n".join(("v1", scope, resource, subject, expires)).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _single_query_value(
    query: Mapping[str, list[str] | str],
    name: str,
) -> str:
    raw = query.get(name)
    if raw is None:
        raise MediaSignatureError(f"missing media access parameter: {name}")
    if isinstance(raw, str):
        values = [raw]
    else:
        values = list(raw)
    if len(values) != 1:
        raise MediaSignatureError(f"media access parameter must appear once: {name}")
    value = values[0]
    if not isinstance(value, str) or not value:
        raise MediaSignatureError(f"invalid media access parameter: {name}")
    return value


def _verify_signature(
    secret: str | bytes,
    *,
    scope: str,
    resource: str,
    query: Mapping[str, list[str] | str],
    now: float,
) -> tuple[str, float]:
    subject = _single_query_value(query, "subject")
    expires_raw = _single_query_value(query, "expires")
    signature = _single_query_value(query, "signature")
    try:
        expires_at = float(expires_raw)
    except ValueError as exc:
        raise MediaSignatureError("invalid media access expiry") from exc
    if not math.isfinite(expires_at) or expires_at < 0:
        raise MediaSignatureError("invalid media access expiry")
    if not math.isfinite(now):
        raise InvalidMediaAccessError("verification time must be finite")
    expected = _signature(
        secret,
        scope=scope,
        resource=resource,
        subject=subject,
        expires=expires_raw,
    )
    if not hmac.compare_digest(expected, signature):
        raise MediaSignatureError("invalid media access signature")
    if expires_at <= now:
        raise MediaSignatureExpiredError("media access grant has expired")
    return subject, expires_at


def sign_media_access(
    signing_key: str | bytes,
    path: str,
    subject: str,
    expires_at: float,
) -> str:
    """Return the HMAC signature for a direct edge media path."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise InvalidMediaAccessError("media access path must be absolute")
    return _signature(
        signing_key,
        scope="direct",
        resource=path,
        subject=subject,
        expires=_expiry_text(expires_at),
    )


@dataclass(frozen=True, slots=True)
class VerifiedMediaAccess:
    subject: str
    expires_at: float


def verify_signed_media_query(
    signing_key: str | bytes,
    path: str,
    query: Mapping[str, list[str] | str],
    *,
    now: float,
) -> VerifiedMediaAccess:
    """Verify a direct signed media URL query against its request path."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise MediaSignatureError("invalid media access path")
    subject, expires_at = _verify_signature(
        signing_key,
        scope="direct",
        resource=path,
        query=query,
        now=now,
    )
    return VerifiedMediaAccess(subject=subject, expires_at=expires_at)


def _rewrite_direct_base(uri: str, public_base_url: str | None) -> str:
    parsed = urlsplit(uri)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidMediaAccessError("direct media location has an invalid URI")
    if not parsed.path:
        raise InvalidMediaAccessError("direct media location must include a path")
    if public_base_url is None:
        base_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    else:
        if not isinstance(public_base_url, str) or not public_base_url.strip():
            raise InvalidMediaAccessError("public_base_url must not be empty")
        base = urlsplit(public_base_url)
        if base.scheme not in ("http", "https") or not base.netloc:
            raise InvalidMediaAccessError("public_base_url must be an HTTP URL")
        prefix = base.path.rstrip("/")
        base_uri = f"{base.scheme}://{base.netloc}{prefix}{parsed.path}"
    return base_uri


def build_signed_media_url(
    location: MediaLocation,
    subject: str,
    expires_at: float,
    *,
    signing_key: str | bytes,
    public_base_url: str | None = None,
) -> str:
    """Build a short-lived HMAC-signed direct edge media URL."""
    if not isinstance(subject, str) or not subject.strip():
        raise InvalidMediaAccessError("subject must not be empty")
    if not isinstance(location.uri, str) or not location.uri:
        raise InvalidMediaAccessError("media location URI must not be empty")
    base_uri = _rewrite_direct_base(location.uri, public_base_url)
    path = urlsplit(location.uri).path
    expiry = _expiry_text(expires_at)
    signature = _signature(
        signing_key,
        scope="direct",
        resource=path,
        subject=subject,
        expires=expiry,
    )
    existing = [
        (key, value)
        for key, value in parse_qsl(
            urlsplit(base_uri).query,
            keep_blank_values=True,
        )
        if key not in ("subject", "expires", "signature")
    ]
    existing.extend(
        (
            ("subject", subject),
            ("expires", expiry),
            ("signature", signature),
        )
    )
    return f"{base_uri}?{urlencode(existing)}" if existing else base_uri


class SignedMediaAccessAdapter:
    """Direct edge signed URL adapter for reachable edge networks."""

    mode = MediaAccessMode.direct_signed

    def __init__(
        self,
        signing_key: str | bytes,
        *,
        public_base_url: str | None = None,
    ) -> None:
        self._signing_key = _secret_bytes(signing_key)
        if public_base_url is not None:
            if not isinstance(public_base_url, str) or not public_base_url.strip():
                raise InvalidMediaAccessError("public_base_url must not be empty")
            parsed = urlsplit(public_base_url.strip())
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise InvalidMediaAccessError("public_base_url must be an HTTP URL")
            self._public_base_url: str | None = public_base_url.strip()
        else:
            self._public_base_url = None

    @property
    def public_base_url(self) -> str | None:
        return self._public_base_url

    def build_url(
        self,
        location: MediaLocation,
        subject: str,
        expires_at: float,
    ) -> str:
        return build_signed_media_url(
            location,
            subject,
            expires_at,
            signing_key=self._signing_key,
            public_base_url=self._public_base_url,
        )


def _media_parts(media_id: str) -> tuple[str, str]:
    if not isinstance(media_id, str) or not media_id:
        raise InvalidMediaAccessError("media_id must not be empty")
    if media_id.startswith("recording:"):
        local_id = media_id[len("recording:") :]
        kind = "recording"
    elif media_id.startswith("snapshot:"):
        local_id = media_id[len("snapshot:") :]
        kind = "snapshot"
    else:
        raise InvalidMediaAccessError(
            "gateway media_id must start with recording: or snapshot:"
        )
    if not local_id:
        raise InvalidMediaAccessError("gateway media_id must include a local id")
    return kind, local_id


def build_gateway_media_url(
    gateway_url: str,
    location: MediaLocation,
    subject: str,
    expires_at: float,
    *,
    signing_key: str | bytes,
) -> str:
    """Build a controlled gateway URL for one edge media item."""
    if not isinstance(gateway_url, str) or not gateway_url.strip():
        raise InvalidMediaAccessError("gateway_url must not be empty")
    parsed = urlsplit(gateway_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidMediaAccessError("gateway_url must be an HTTP URL")
    if not isinstance(subject, str) or not subject.strip():
        raise InvalidMediaAccessError("subject must not be empty")
    node_id = location.node_id
    if not isinstance(node_id, str) or not node_id.strip():
        raise InvalidMediaAccessError("gateway media location requires node_id")
    _media_parts(location.media_id)
    expiry = _expiry_text(expires_at)
    signature = _signature(
        signing_key,
        scope="gateway",
        resource=f"{node_id}\n{location.media_id}",
        subject=subject,
        expires=expiry,
    )
    existing = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key not in ("node_id", "media_id", "subject", "expires", "signature")
    ]
    existing.extend(
        (
            ("node_id", node_id),
            ("media_id", location.media_id),
            ("subject", subject),
            ("expires", expiry),
            ("signature", signature),
        )
    )
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return f"{base}?{urlencode(existing)}"


@dataclass(frozen=True, slots=True)
class VerifiedGatewayAccess:
    node_id: str
    media_id: str
    kind: str
    local_media_id: str
    subject: str
    expires_at: float


def verify_gateway_media_query(
    signing_key: str | bytes,
    query: Mapping[str, list[str] | str],
    *,
    now: float,
) -> VerifiedGatewayAccess:
    """Verify signed gateway query parameters."""
    node_id = _single_query_value(query, "node_id")
    media_id = _single_query_value(query, "media_id")
    kind, local_media_id = _media_parts(media_id)
    subject, expires_at = _verify_signature(
        signing_key,
        scope="gateway",
        resource=f"{node_id}\n{media_id}",
        query=query,
        now=now,
    )
    return VerifiedGatewayAccess(
        node_id=node_id,
        media_id=media_id,
        kind=kind,
        local_media_id=local_media_id,
        subject=subject,
        expires_at=expires_at,
    )


class TunnelGatewayAccessAdapter:
    """Gateway URL adapter for edge nodes behind NAT or firewalls."""

    mode = MediaAccessMode.tunnel_gateway

    def __init__(self, gateway_url: str, signing_key: str | bytes) -> None:
        if not isinstance(gateway_url, str) or not gateway_url.strip():
            raise InvalidMediaAccessError("gateway_url must not be empty")
        parsed = urlsplit(gateway_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise InvalidMediaAccessError("gateway_url must be an HTTP URL")
        self._gateway_url = gateway_url.strip()
        self._signing_key = _secret_bytes(signing_key)

    @property
    def gateway_url(self) -> str:
        return self._gateway_url

    def build_url(
        self,
        location: MediaLocation,
        subject: str,
        expires_at: float,
    ) -> str:
        return build_gateway_media_url(
            self._gateway_url,
            location,
            subject,
            expires_at,
            signing_key=self._signing_key,
        )


def build_media_access_adapter(
    mode: MediaAccessMode | str,
    *,
    signing_key: str | bytes | None = None,
    public_base_url: str | None = None,
    gateway_url: str | None = None,
    gateway_token: str | bytes | None = None,
) -> MediaAccessAdapter | None:
    """Select a media access adapter from deployment network settings.

    Direct signed mode without a signing key returns None so callers can keep
    the legacy placeholder URL behavior for existing local deployments.
    """
    try:
        if isinstance(mode, MediaAccessMode):
            selected = mode
        elif hasattr(mode, "value") and isinstance(mode.value, str):
            selected = MediaAccessMode(mode.value)
        else:
            selected = MediaAccessMode(str(mode))
    except ValueError as exc:
        raise InvalidMediaAccessError(f"unsupported media access mode: {mode}") from exc
    if selected is MediaAccessMode.direct_signed:
        if signing_key is None:
            return None
        return SignedMediaAccessAdapter(
            signing_key,
            public_base_url=public_base_url,
        )
    secret = gateway_token if gateway_token is not None else signing_key
    if not isinstance(gateway_url, str) or not gateway_url.strip():
        raise InvalidMediaAccessError(
            "gateway_url is required for tunnel-gateway media access"
        )
    if secret is None:
        raise InvalidMediaAccessError(
            "gateway_token or signing_key is required for tunnel-gateway media access"
        )
    return TunnelGatewayAccessAdapter(gateway_url, secret)


TunnelFetcher = Callable[[str, str, str], tuple[bytes, str]]


class ControlledMediaGateway:
    """Center-controlled gateway that fetches edge media over registered tunnels.

    Edge nodes initiate the tunnel and register a fetcher for authorized media.
    The gateway validates short-lived signed URLs and never requires inbound
    network access to the edge private network.
    """

    def __init__(
        self,
        signing_key: str | bytes,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not isinstance(host, str) or not host.strip():
            raise InvalidMediaAccessError("host must not be empty")
        if (
            isinstance(port, bool)
            or not isinstance(port, int)
            or port < 0
            or port > 65535
        ):
            raise InvalidMediaAccessError("port must be between 0 and 65535")
        if not callable(clock):
            raise InvalidMediaAccessError("clock must be callable")
        self._signing_key = _secret_bytes(signing_key)
        self._host = host
        self._requested_port = port
        self._clock = clock
        self._lock = threading.RLock()
        self._tunnels: dict[str, TunnelFetcher] = {}
        self._httpd: _GatewayHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        httpd = self._httpd
        if httpd is None:
            return self._requested_port
        return int(httpd.server_address[1])

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            raise MediaAccessError("media gateway is not started")
        host = self._host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    @property
    def started(self) -> bool:
        return self._httpd is not None

    def start(self) -> str:
        with self._lock:
            if self._httpd is not None:
                return self.base_url
            httpd = _GatewayHTTPServer(
                (self._host, self._requested_port),
                _GatewayRequestHandler,
                self,
            )
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="media-gateway",
                daemon=True,
            )
            self._httpd = httpd
            self._thread = thread
            thread.start()
        return self.base_url

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> ControlledMediaGateway:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def register_tunnel(self, node_id: str, fetcher: TunnelFetcher) -> None:
        if not isinstance(node_id, str) or not node_id.strip():
            raise InvalidMediaAccessError("node_id must not be empty")
        if not callable(fetcher):
            raise InvalidMediaAccessError("tunnel fetcher must be callable")
        with self._lock:
            self._tunnels[node_id] = fetcher

    def unregister_tunnel(self, node_id: str) -> bool:
        if not isinstance(node_id, str) or not node_id.strip():
            raise InvalidMediaAccessError("node_id must not be empty")
        with self._lock:
            return self._tunnels.pop(node_id, None) is not None

    def registered_nodes(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._tunnels))

    def resolve_query(
        self,
        query: Mapping[str, list[str] | str],
    ) -> tuple[bytes, str]:
        verified = verify_gateway_media_query(
            self._signing_key,
            query,
            now=self._clock(),
        )
        with self._lock:
            fetcher = self._tunnels.get(verified.node_id)
        if fetcher is None:
            raise MediaGatewayUnavailableError(
                f"no media tunnel registered for node {verified.node_id!r}"
            )
        try:
            result = fetcher(
                verified.kind,
                verified.local_media_id,
                verified.subject,
            )
        except (
            MediaNotFoundError,
            MediaAccessDeniedError,
            MediaUnavailableError,
            MediaAccessError,
        ):
            raise
        except Exception as exc:
            raise MediaGatewayError("edge media tunnel fetch failed") from exc
        if not isinstance(result, tuple) or len(result) != 2:
            raise MediaGatewayError(
                "edge media tunnel fetch must return (bytes, content_type)"
            )
        data, content_type = result
        if not isinstance(data, bytes):
            raise MediaGatewayError("edge media tunnel data must be bytes")
        if not isinstance(content_type, str) or not content_type.strip():
            raise MediaGatewayError("edge media tunnel content type must not be empty")
        return data, content_type


class _GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        gateway: ControlledMediaGateway,
    ) -> None:
        self.gateway = gateway
        super().__init__(server_address, handler)


class _GatewayRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ControlledMediaGateway/1.0"

    def do_GET(self) -> None:
        self._handle_request(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_request(send_body=False)

    def log_message(self, format: str, *args: object) -> None:
        logger.debug(
            "Media gateway request from %s: %s",
            self.client_address[0],
            format % args,
        )

    def _handle_request(self, *, send_body: bool) -> None:
        gateway = cast(_GatewayHTTPServer, self.server).gateway
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        try:
            data, content_type = gateway.resolve_query(query)
        except InvalidMediaAccessError as exc:
            self._send_error(400, "invalid_request", str(exc), send_body)
        except MediaSignatureExpiredError as exc:
            self._send_error(403, "forbidden", str(exc), send_body)
        except MediaSignatureError as exc:
            self._send_error(403, "forbidden", str(exc), send_body)
        except MediaAccessDeniedError as exc:
            self._send_error(403, "forbidden", str(exc), send_body)
        except MediaNotFoundError as exc:
            self._send_error(404, "not_found", str(exc), send_body)
        except MediaUnavailableError as exc:
            self._send_error(410, "unavailable", exc.reason, send_body)
        except MediaGatewayUnavailableError as exc:
            self._send_error(503, "node_unavailable", str(exc), send_body)
        except MediaAccessError as exc:
            self._send_error(502, "tunnel_error", str(exc), send_body)
        except Exception:
            logger.exception("Unexpected media gateway failure")
            self._send_error(500, "internal_error", "internal gateway error", send_body)
        else:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if send_body and data:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    def _send_error(
        self,
        status: int,
        error: str,
        message: str,
        send_body: bool,
    ) -> None:
        body = json.dumps(
            {"error": error, "message": message},
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
