"""Generate and deploy edge-agent bundles from the control plane."""

from __future__ import annotations

import io
import ipaddress
import logging
import os
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ruamel.yaml import YAML

from myVision.config import FrigateConfig
from myVision.config.scale import EdgeNodeConfig, EdgeNodeDeploymentConfig

logger = logging.getLogger(__name__)

_SSH_TIMEOUT_SECONDS = 120.0
_STEP_TIMEOUT_SECONDS = 30.0
# The first deploy pulls the edge agent image, which can take a long time on slow links.
# Deployments run in a background thread so HTTP requests are not blocked while pulling.
_COMPOSE_UP_TIMEOUT_SECONDS = 14400.0
_RUNTIME_BUILD_TIMEOUT_SECONDS = 14400.0
_DEFAULT_REMOTE_ROOT = "/opt/frigate-edge"
_STATUS_NOT_DEPLOYED = "not_deployed"
_STATUS_DEPLOYING = "deploying"
_STATUS_DEPLOYED = "deployed"
_STATUS_FAILED = "failed"
_RUNNER = Callable[[list[str], float, dict[str, str] | None], tuple[int, str, str]]
_CONTROL_CONFIG_ROOT = Path("/config")
_CONTROL_MEDIA_ROOT = Path("/media/frigate")
_MEDIA_UPLOAD_TIMEOUT_SECONDS = 3600.0
_FFCONCAT_FILE_PATTERN = re.compile(
    r"""^\s*file\s+(?:'([^']*)'|"([^"]*)"|(\S+))""",
    re.IGNORECASE,
)


class EdgeDeploymentError(RuntimeError):
    """Structured error raised while preparing or running an edge deployment."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        field_path: str | None = None,
        field_errors: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field_path = field_path
        self.field_errors = field_errors

    def to_response_payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field_path:
            error["field_path"] = self.field_path
        if self.field_errors:
            error["field_errors"] = self.field_errors
        return {
            "success": False,
            "message": self.message,
            "error": error,
        }


@dataclass(frozen=True, slots=True)
class EdgeDeploymentArtifacts:
    """Files and connection settings prepared for one edge node deployment."""

    node_id: str
    ssh_host: str
    ssh_port: int
    username: str
    identity_file: str | None
    remote_dir: str
    config_yaml: str
    compose_yaml: str
    control_plane_url: str
    public_base_url: str | None
    media_port: int
    image: str
    password: str | None = field(default=None, repr=False)
    media_uploads: tuple[tuple[str, str], ...] = ()


def _new_yaml() -> YAML:
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def _dump_yaml(data: dict[str, Any]) -> str:
    buffer = StringIO()
    _new_yaml().dump(data, buffer)
    return buffer.getvalue()


def _iso_timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, tz=UTC).isoformat().replace("+00:00", "Z")


def normalize_control_plane_url(value: str) -> str:
    """Normalize a control-plane URL to a WebSocket edge connection URL."""
    url = value.strip()
    if not url:
        raise EdgeDeploymentError(
            400,
            "validation_error",
            "control_plane_url is required",
            field_path="control_plane_url",
        )
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "http":
        scheme = "ws"
    elif scheme == "https":
        scheme = "wss"
    if scheme not in {"ws", "wss"} or not parts.netloc:
        raise EdgeDeploymentError(
            400,
            "validation_error",
            "control_plane_url must use ws, wss, http, or https with a host",
            field_path="control_plane_url",
        )
    path = parts.path or ""
    if path in {"", "/"}:
        path = "/edge/connect"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def _is_loopback_host(hostname: str) -> bool:
    value = hostname.strip().strip("[]").lower()
    if value == "localhost" or value.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _local_address_for_peer(host: str, port: int) -> str | None:
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    except OSError:
        return None
    for family, _socktype, _proto, _canonname, sockaddr in addresses:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect(sockaddr)
                return str(sock.getsockname()[0])
        except OSError:
            continue
    return None


def derive_control_plane_url(
    request_base_url: str,
    *,
    peer_host: str | None = None,
    peer_port: int = 9,
) -> str:
    """Derive the edge WebSocket URL from the control-plane request base URL."""
    parts = urlsplit(request_base_url)
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(
        parts.scheme.lower()
    )
    if scheme is None or not parts.netloc:
        raise EdgeDeploymentError(
            400,
            "validation_error",
            "Unable to derive a control plane URL from the request",
            field_path="control_plane_url",
        )
    netloc = parts.netloc
    if peer_host and parts.hostname and _is_loopback_host(parts.hostname):
        local_address = _local_address_for_peer(peer_host, peer_port)
        if local_address:
            if ":" in local_address:
                local_address = f"[{local_address}]"
            if parts.port:
                netloc = f"{local_address}:{parts.port}"
            else:
                netloc = local_address
    return urlunsplit((scheme, netloc, "/edge/connect", "", ""))


def _resolve_remote_dir(node_id: str, deployment: EdgeNodeDeploymentConfig) -> str:
    if deployment.remote_dir:
        return deployment.remote_dir
    safe_node = re.sub(r"[^A-Za-z0-9._-]+", "-", node_id).strip(".-") or node_id
    return f"{_DEFAULT_REMOTE_ROOT}/{safe_node}"


def _resolve_media_access(
    config: FrigateConfig,
    deployment: EdgeNodeDeploymentConfig,
    control_public_base_url: str | None,
) -> tuple[dict[str, Any], str | None]:
    media_access = config.deployment.media_access.model_dump(
        mode="json", exclude_none=True
    )
    mode = media_access.get("mode", "direct-signed")
    public_base_url: str | None
    if mode == "direct-signed":
        if not media_access.get("signing_key"):
            raise EdgeDeploymentError(
                400,
                "signing_key_required",
                "deployment.media_access.signing_key is required for direct-signed edge deployments",
                field_path="deployment.media_access.signing_key",
            )
        public_base_url = (
            deployment.public_base_url
            or control_public_base_url
            or f"http://{deployment.host}:{deployment.media_port}"
        ).rstrip("/")
        media_access["public_base_url"] = public_base_url
        return media_access, public_base_url
    if deployment.public_base_url:
        public_base_url = deployment.public_base_url.rstrip("/")
        media_access["public_base_url"] = public_base_url
        return media_access, public_base_url
    public_base_url = media_access.get("public_base_url") or None
    return media_access, public_base_url


def _edge_node_payload(node: EdgeNodeConfig) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "capabilities": list(node.capabilities),
    }
    if node.site is not None:
        payload["site"] = node.site
    if node.capacity_budget is not None:
        payload["capacity_budget"] = node.capacity_budget.model_dump(
            mode="json", exclude_none=True
        )
    return payload


def _site_payload(config: FrigateConfig, node: EdgeNodeConfig) -> dict[str, Any]:
    if node.site is None:
        return {}
    site = config.sites.get(node.site)
    payload = (
        site.model_dump(mode="json", exclude_none=True) if site is not None else {}
    )
    if "name" not in payload:
        payload["name"] = node.site
    return {node.site: payload}


def _local_media_reference(
    control_path: str,
    *,
    config_root: Path,
    media_root: Path,
) -> tuple[Path, str] | None:
    normalized = os.path.normpath(control_path.strip())
    for prefix, local_root, remote_prefix in (
        ("/config", config_root, "config"),
        ("/media/frigate", media_root, "media"),
    ):
        if normalized == prefix or normalized.startswith(prefix + "/"):
            relative = normalized[len(prefix) :].lstrip("/")
            if not relative:
                return None
            return local_root / relative, f"{remote_prefix}/{relative}"
    return None


def _collect_media_uploads(
    config: FrigateConfig,
    node_config: EdgeNodeConfig,
    *,
    config_root: Path | None = None,
    media_root: Path | None = None,
    owned_cameras: Collection[str] | None = None,
) -> tuple[tuple[str, str], ...]:
    config_root_path = config_root or _CONTROL_CONFIG_ROOT
    media_root_path = media_root or _CONTROL_MEDIA_ROOT
    site = getattr(node_config, "site", None)
    if not site:
        return ()
    allowed = set(owned_cameras) if owned_cameras is not None else None
    cameras = getattr(config, "cameras", {})
    camera_items = cameras.items() if hasattr(cameras, "items") else ()
    uploads: dict[str, str] = {}
    visited: set[str] = set()

    def add_control_path(control_path: str) -> None:
        normalized = os.path.normpath(control_path.strip())
        if not normalized or normalized in visited:
            return
        visited.add(normalized)
        mapped = _local_media_reference(
            normalized,
            config_root=config_root_path,
            media_root=media_root_path,
        )
        if mapped is None:
            return
        local_path, remote_relative = mapped
        try:
            if not local_path.is_file():
                return
        except OSError:
            return
        uploads[remote_relative] = str(local_path)
        if local_path.suffix.lower() != ".ffconcat":
            return
        try:
            content = local_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return
        for line in content.splitlines():
            match = _FFCONCAT_FILE_PATTERN.match(line)
            if match is None:
                continue
            raw_reference = next(
                (group for group in match.groups() if group is not None), ""
            )
            if not raw_reference:
                continue
            parsed = urlsplit(raw_reference)
            if parsed.scheme or raw_reference.startswith("//"):
                continue
            if raw_reference.startswith("/"):
                referenced = os.path.normpath(raw_reference)
            else:
                referenced = os.path.normpath(
                    os.path.join(os.path.dirname(normalized), raw_reference)
                )
            add_control_path(referenced)

    for camera_name, camera in camera_items:
        if allowed is not None and camera_name not in allowed:
            continue
        if getattr(camera, "enabled", True) is False:
            continue
        if getattr(camera, "site", None) != site:
            continue
        ffmpeg = getattr(camera, "ffmpeg", None)
        inputs = getattr(ffmpeg, "inputs", None) or []
        for input_config in inputs:
            raw_path = getattr(input_config, "path", None)
            if isinstance(raw_path, str):
                add_control_path(raw_path)

    return tuple((uploads[remote], remote) for remote in sorted(uploads))


def build_edge_deployment(
    config: FrigateConfig,
    node_id: str,
    node_config: EdgeNodeConfig,
    *,
    control_plane_url: str | None = None,
    public_base_url: str | None = None,
    owned_cameras: Collection[str] | None = None,
) -> EdgeDeploymentArtifacts:
    """Render the edge-agent config and Docker Compose bundle."""
    deployment = node_config.deployment
    if deployment is None:
        raise EdgeDeploymentError(
            400,
            "deployment_not_configured",
            f"Edge node '{node_id}' does not have deployment settings",
            field_path="deployment",
        )
    if deployment.control_plane_url:
        resolved_control_plane_url = normalize_control_plane_url(
            deployment.control_plane_url
        )
    elif control_plane_url:
        resolved_control_plane_url = normalize_control_plane_url(control_plane_url)
    else:
        raise EdgeDeploymentError(
            400,
            "control_plane_url_required",
            "A control plane URL is required to deploy an edge node",
            field_path="control_plane_url",
        )

    media_access, resolved_public_base_url = _resolve_media_access(
        config, deployment, public_base_url
    )
    edge_config: dict[str, Any] = {
        "mqtt": {"enabled": False},
        "deployment": {
            "mode": "edge-agent",
            "node_id": node_id,
            "control_plane_url": resolved_control_plane_url,
            "media_access": media_access,
        },
        "sites": _site_payload(config, node_config),
        "edge_nodes": {node_id: _edge_node_payload(node_config)},
        "cameras": {},
    }
    config_yaml = _dump_yaml(edge_config)
    try:
        FrigateConfig.parse(config_yaml)
    except Exception as exc:
        logger.warning("Generated edge deployment config failed validation: %s", exc)
        raise EdgeDeploymentError(
            400,
            "generated_config_invalid",
            "The generated edge agent configuration did not validate",
        ) from exc

    safe_node = re.sub(r"[^A-Za-z0-9_.-]+", "-", node_id).strip(".-") or "edge"
    container_name = f"frigate-edge-{safe_node}"[:63].rstrip("-")
    media_port = deployment.media_port
    compose: dict[str, Any] = {
        "services": {
            "frigate-edge-agent": {
                "image": deployment.image,
                "container_name": container_name,
                "restart": "unless-stopped",
                "shm_size": "256mb",
                "environment": {
                    "FRIGATE_DEPLOYMENT_MODE": "edge-agent",
                    "FRIGATE_NODE_ID": node_id,
                    "FRIGATE_CONTROL_PLANE_URL": resolved_control_plane_url,
                    "FRIGATE_EDGE_ROOT_DIR": "/config/edge",
                    "FRIGATE_EDGE_MEDIA_HOST": "0.0.0.0",
                    "FRIGATE_EDGE_MEDIA_PORT": str(media_port),
                },
                "ports": [f"{media_port}:{media_port}"],
                "healthcheck": {
                    "test": [
                        "CMD-SHELL",
                        f"curl --fail --silent --show-error http://127.0.0.1:{media_port}/healthz || exit 1",
                    ],
                    "interval": "15s",
                    "timeout": "5s",
                    "retries": 3,
                    "start_period": "300s",
                },
                "volumes": [
                    "./config:/config",
                    "./media:/media/frigate",
                    "/etc/localtime:/etc/localtime:ro",
                ],
            }
        }
    }
    compose_yaml = _dump_yaml(compose)
    media_uploads = _collect_media_uploads(
        config,
        node_config,
        owned_cameras=owned_cameras,
    )
    return EdgeDeploymentArtifacts(
        node_id=node_id,
        ssh_host=deployment.host,
        ssh_port=deployment.ssh_port,
        username=deployment.username,
        identity_file=deployment.identity_file,
        remote_dir=_resolve_remote_dir(node_id, deployment),
        config_yaml=config_yaml,
        compose_yaml=compose_yaml,
        control_plane_url=resolved_control_plane_url,
        public_base_url=resolved_public_base_url,
        media_port=media_port,
        image=deployment.image,
        password=deployment.password,
        media_uploads=media_uploads,
    )


def _default_runner(
    args: list[str],
    timeout: float,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    child_env = None
    if env is not None:
        child_env = os.environ.copy()
        child_env.update(env)
    completed = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=child_env,
        stdin=subprocess.DEVNULL,
    )
    return completed.returncode or 0, completed.stdout or "", completed.stderr or ""


@contextmanager
def _password_environment(password: str | None) -> Iterator[dict[str, str] | None]:
    if not password:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="frigate-edge-auth-") as auth_dir:
        auth_path = Path(auth_dir)
        os.chmod(auth_path, 0o700)
        password_file = auth_path / "password"
        password_file.write_text(f"{password}\n", encoding="utf-8")
        password_file.chmod(0o600)
        askpass_file = auth_path / "askpass.sh"
        askpass_file.write_text(
            f"#!/bin/sh\nexec /bin/cat {shlex.quote(str(password_file))}\n",
            encoding="utf-8",
        )
        askpass_file.chmod(0o700)
        yield {
            "SSH_ASKPASS": str(askpass_file),
            "SSH_ASKPASS_REQUIRE": "force",
            "DISPLAY": os.environ.get("DISPLAY") or "frigate-edge",
        }


def _default_runtime_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _overlay_web_root(runtime_root: Path) -> Path:
    dist_root = runtime_root / "web" / "dist"
    if (dist_root / "index.html").is_file():
        return dist_root
    web_root = runtime_root / "web"
    if (web_root / "index.html").is_file():
        return web_root
    raise EdgeDeploymentError(
        500,
        "runtime_overlay_unavailable",
        "Unable to locate built web assets for the edge runtime overlay",
    )


def _skip_overlay_directory(name: str) -> bool:
    return name in {"__pycache__", ".mypy_cache", ".pytest_cache"}


def _add_overlay_tree(
    archive: tarfile.TarFile,
    source_root: Path,
    tree_name: str,
    *,
    transform_web: bool = False,
) -> None:
    if not source_root.is_dir():
        raise EdgeDeploymentError(
            500,
            "runtime_overlay_unavailable",
            f"Runtime overlay source directory is missing: {source_root.name}",
        )
    for current_root, dirnames, filenames in os.walk(source_root):
        current_path = Path(current_root)
        dirnames[:] = sorted(
            name for name in dirnames if not _skip_overlay_directory(name)
        )
        if tree_name == "myVision" and current_path == source_root:
            dirnames[:] = [name for name in dirnames if name != "test"]
        for filename in sorted(filenames):
            if filename.endswith((".pyc", ".pyo")):
                continue
            source_file = current_path / filename
            relative = source_file.relative_to(source_root)
            if tree_name == "myVision" and relative.parts[0] == "test":
                continue
            if transform_web and relative.parts[0] == "BASE_PATH":
                if len(relative.parts) >= 3 and relative.parts[1] == "monacoeditorwork":
                    archive_name = Path("web") / "assets" / Path(*relative.parts[2:])
                else:
                    continue
            else:
                archive_name = Path(tree_name) / relative
            archive.add(str(source_file), arcname=archive_name.as_posix())


def _runtime_overlay_dockerfile(image: str) -> str:
    if not image or re.fullmatch(r"[A-Za-z0-9._/:@-]+", image) is None:
        raise EdgeDeploymentError(
            400,
            "invalid_image",
            "Invalid edge agent image reference",
        )
    return "\n".join(
        [
            f"FROM {image}",
            "RUN rm -rf /opt/frigate/myVision /opt/frigate/migrations /opt/frigate/web",
            "COPY myVision /opt/frigate/myVision",
            "COPY migrations /opt/frigate/migrations",
            "COPY web /opt/frigate/web",
            "",
        ]
    )


def _create_runtime_overlay_archive(
    runtime_root: Path,
    image: str,
    archive_path: Path,
) -> None:
    web_root = _overlay_web_root(runtime_root)
    dockerfile = _runtime_overlay_dockerfile(image)
    with tarfile.open(archive_path, "w:gz") as archive:
        _add_overlay_tree(archive, runtime_root / "myVision", "myVision")
        _add_overlay_tree(archive, runtime_root / "migrations", "migrations")
        _add_overlay_tree(
            archive,
            web_root,
            "web",
            transform_web=True,
        )
        data = dockerfile.encode("utf-8")
        info = tarfile.TarInfo("Dockerfile")
        info.size = len(data)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(data))
    os.chmod(archive_path, 0o600)


class EdgeDeploymentManager:
    """Run SSH deployments and track in-memory per-node deployment state."""

    def __init__(
        self,
        *,
        runner: _RUNNER | None = None,
        ssh_binary: str | None = None,
        scp_binary: str | None = None,
        timeout: float = _SSH_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.time,
        runtime_root: Path | str | None = None,
    ) -> None:
        self._runner = runner or _default_runner
        self._ssh_binary = ssh_binary or shutil.which("ssh") or "ssh"
        self._scp_binary = scp_binary or shutil.which("scp") or "scp"
        self._timeout = float(timeout)
        self._clock = clock
        self._runtime_root = (
            Path(runtime_root).resolve()
            if runtime_root is not None
            else _default_runtime_root()
        )
        self._lock = threading.Lock()
        self._node_locks: dict[str, threading.Lock] = {}
        self._statuses: dict[str, dict[str, Any]] = {}

    def _run_checked(
        self,
        args: list[str],
        description: str,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> None:
        try:
            returncode, stdout, stderr = self._runner(args, timeout, env)
        except subprocess.TimeoutExpired as exc:
            raise EdgeDeploymentError(
                504,
                "deployment_timeout",
                f"Edge deployment step timed out: {description}",
            ) from exc
        except OSError as exc:
            raise EdgeDeploymentError(
                502,
                "deployment_command_failed",
                f"Unable to run remote deployment command for {description}: {exc}",
            ) from exc
        if returncode != 0:
            detail = (stderr or stdout or "").strip()
            if len(detail) > 400:
                detail = detail[-400:]
            lowered = detail.lower()
            if any(
                marker in lowered
                for marker in (
                    "permission denied",
                    "authentication failed",
                    "too many authentication failures",
                )
            ):
                message = f"SSH authentication failed while trying to {description}"
                if detail:
                    message = f"{message}: {detail}"
                raise EdgeDeploymentError(502, "ssh_authentication_failed", message)
            message = f"{description} failed"
            if detail:
                message = f"{message}: {detail}"
            raise EdgeDeploymentError(502, "remote_command_failed", message)

    def _authentication_options(self, artifacts: EdgeDeploymentArtifacts) -> list[str]:
        if artifacts.password is not None:
            return [
                "-o",
                "BatchMode=no",
                "-o",
                "PasswordAuthentication=yes",
                "-o",
                "PubkeyAuthentication=no",
                "-o",
                "PreferredAuthentications=password,keyboard-interactive",
                "-o",
                "NumberOfPasswordPrompts=1",
            ]
        return ["-o", "BatchMode=yes"]

    def _identity_arguments(self, artifacts: EdgeDeploymentArtifacts) -> list[str]:
        if artifacts.password is None and artifacts.identity_file:
            return ["-i", os.path.expanduser(artifacts.identity_file)]
        return []

    def _ssh_command(
        self,
        artifacts: EdgeDeploymentArtifacts,
        remote_command: str,
        known_hosts_file: Path,
    ) -> list[str]:
        command = [
            self._ssh_binary,
            "-F",
            "/dev/null",
            "-p",
            str(artifacts.ssh_port),
            *self._authentication_options(artifacts),
            "-o",
            f"UserKnownHostsFile={known_hosts_file}",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=15",
            *self._identity_arguments(artifacts),
            f"{artifacts.username}@{artifacts.ssh_host}",
            remote_command,
        ]
        return command

    def _scp_command(
        self,
        artifacts: EdgeDeploymentArtifacts,
        local_path: Path,
        remote_path: str,
        known_hosts_file: Path,
    ) -> list[str]:
        command = [
            self._scp_binary,
            "-F",
            "/dev/null",
            "-P",
            str(artifacts.ssh_port),
            *self._authentication_options(artifacts),
            "-o",
            f"UserKnownHostsFile={known_hosts_file}",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=10",
            *self._identity_arguments(artifacts),
            str(local_path),
            f"{artifacts.username}@{artifacts.ssh_host}:{remote_path}",
        ]
        return command

    def _run_remote_deployment(self, artifacts: EdgeDeploymentArtifacts) -> None:
        remote_dir = shlex.quote(artifacts.remote_dir)
        config_dir = shlex.quote(f"{artifacts.remote_dir}/config")
        media_dir = shlex.quote(f"{artifacts.remote_dir}/media")
        runtime_build_dir = shlex.quote(f"{artifacts.remote_dir}/.runtime-build")
        runtime_tar_path = f"{artifacts.remote_dir}/.runtime-build.tar.gz"
        runtime_tar_remote = shlex.quote(runtime_tar_path)
        quoted_image = shlex.quote(artifacts.image)
        with (
            tempfile.TemporaryDirectory(prefix="frigate-edge-deploy-") as temp_dir,
            _password_environment(artifacts.password) as auth_env,
        ):
            staging = Path(temp_dir)
            known_hosts_file = staging / "known_hosts"
            known_hosts_file.write_text("", encoding="utf-8")
            os.chmod(known_hosts_file, 0o600)
            self._run_checked(
                self._ssh_command(
                    artifacts,
                    f"mkdir -p {config_dir} {media_dir} {runtime_build_dir}",
                    known_hosts_file,
                ),
                "create remote directories",
                self._timeout,
                env=auth_env,
            )
            runtime_archive = staging / "runtime-overlay.tar.gz"
            _create_runtime_overlay_archive(
                self._runtime_root,
                artifacts.image,
                runtime_archive,
            )
            self._run_checked(
                self._scp_command(
                    artifacts,
                    runtime_archive,
                    runtime_tar_path,
                    known_hosts_file,
                ),
                "upload edge runtime overlay",
                self._timeout,
                env=auth_env,
            )
            build_command = (
                "set -e; "
                f"cleanup() {{ rm -rf {runtime_build_dir} {runtime_tar_remote}; }}; "
                "trap cleanup EXIT; "
                f"tar -xzf {runtime_tar_remote} -C {runtime_build_dir}; "
                f"rm -f {runtime_tar_remote}; "
                f"if ! docker image inspect {quoted_image} >/dev/null 2>&1; then "
                f"docker pull {quoted_image}; fi; "
                f"docker build --pull=false -t {quoted_image} {runtime_build_dir}"
            )
            self._run_checked(
                self._ssh_command(artifacts, build_command, known_hosts_file),
                "build edge runtime image",
                _RUNTIME_BUILD_TIMEOUT_SECONDS,
                env=auth_env,
            )
            if artifacts.media_uploads:
                media_archive = staging / "media-uploads.tar"
                with tarfile.open(media_archive, "w") as archive:
                    for local_path, remote_relative in artifacts.media_uploads:
                        info = archive.gettarinfo(
                            local_path,
                            arcname=remote_relative,
                        )
                        info.mode = 0o644
                        with open(local_path, "rb") as source:
                            archive.addfile(info, source)
                media_tar_path = f"{artifacts.remote_dir}/.media-uploads.tar"
                media_tar_remote = shlex.quote(media_tar_path)
                self._run_checked(
                    self._scp_command(
                        artifacts,
                        media_archive,
                        media_tar_path,
                        known_hosts_file,
                    ),
                    "upload edge media files",
                    _MEDIA_UPLOAD_TIMEOUT_SECONDS,
                    env=auth_env,
                )
                extract_command = (
                    "set -e; "
                    f"tar -xf {media_tar_remote} -C {remote_dir}; "
                    f"rm -f {media_tar_remote}"
                )
                self._run_checked(
                    self._ssh_command(
                        artifacts,
                        extract_command,
                        known_hosts_file,
                    ),
                    "extract edge media files",
                    _MEDIA_UPLOAD_TIMEOUT_SECONDS,
                    env=auth_env,
                )
            config_file = staging / "config.yml"
            compose_file = staging / "docker-compose.yml"
            config_file.write_text(artifacts.config_yaml, encoding="utf-8")
            compose_file.write_text(artifacts.compose_yaml, encoding="utf-8")
            os.chmod(config_file, 0o600)
            os.chmod(compose_file, 0o600)
            self._run_checked(
                self._scp_command(
                    artifacts,
                    config_file,
                    f"{artifacts.remote_dir}/config/config.yml",
                    known_hosts_file,
                ),
                "upload edge agent configuration",
                self._timeout,
                env=auth_env,
            )
            self._run_checked(
                self._scp_command(
                    artifacts,
                    compose_file,
                    f"{artifacts.remote_dir}/docker-compose.yml",
                    known_hosts_file,
                ),
                "upload edge agent compose file",
                self._timeout,
                env=auth_env,
            )
            config_path = shlex.quote(f"{artifacts.remote_dir}/config/config.yml")
            self._run_checked(
                self._ssh_command(
                    artifacts,
                    f"chmod 600 {config_path}",
                    known_hosts_file,
                ),
                "protect remote edge configuration",
                _STEP_TIMEOUT_SECONDS,
                env=auth_env,
            )
            self._run_checked(
                self._ssh_command(
                    artifacts,
                    f"cd {remote_dir} && docker compose up -d --remove-orphans",
                    known_hosts_file,
                ),
                "start edge agent containers",
                _COMPOSE_UP_TIMEOUT_SECONDS,
                env=auth_env,
            )

    def _status_base(
        self,
        node_id: str,
        node_config: EdgeNodeConfig | None,
        artifacts: EdgeDeploymentArtifacts | None = None,
    ) -> dict[str, Any]:
        deployment = node_config.deployment if node_config is not None else None
        host: str | None
        remote_dir: str | None
        media_port: int | None
        public_base_url: str | None
        control_plane_url: str | None
        image: str | None
        if artifacts is not None:
            host = artifacts.ssh_host
            remote_dir = artifacts.remote_dir
            media_port = artifacts.media_port
            public_base_url = artifacts.public_base_url
            control_plane_url = artifacts.control_plane_url
            image = artifacts.image
        elif deployment is not None:
            host = deployment.host
            remote_dir = _resolve_remote_dir(node_id, deployment)
            media_port = deployment.media_port
            public_base_url = deployment.public_base_url
            control_plane_url = deployment.control_plane_url
            image = deployment.image
        else:
            host = None
            remote_dir = None
            media_port = None
            public_base_url = None
            control_plane_url = None
            image = None
        return {
            "node_id": node_id,
            "state": _STATUS_NOT_DEPLOYED,
            "host": host,
            "remote_dir": remote_dir,
            "media_port": media_port,
            "public_base_url": public_base_url,
            "control_plane_url": control_plane_url,
            "image": image,
            "message": None,
            "error": None,
            "started_at": None,
            "updated_at": None,
            "deployed_at": None,
        }

    def status_snapshot(
        self,
        node_id: str,
        node_config: EdgeNodeConfig | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            existing = self._statuses.get(node_id)
            if existing is not None:
                snapshot = dict(existing)
                if node_config is not None and node_config.deployment is not None:
                    deployment = node_config.deployment
                    snapshot.setdefault("host", deployment.host)
                    snapshot.setdefault(
                        "remote_dir", _resolve_remote_dir(node_id, deployment)
                    )
                    snapshot.setdefault("media_port", deployment.media_port)
                    snapshot.setdefault("public_base_url", deployment.public_base_url)
                    snapshot.setdefault(
                        "control_plane_url", deployment.control_plane_url
                    )
                    snapshot.setdefault("image", deployment.image)
                return snapshot
        return self._status_base(node_id, node_config)

    def all_statuses(
        self, node_configs: dict[str, EdgeNodeConfig]
    ) -> list[dict[str, Any]]:
        with self._lock:
            status_ids = set(self._statuses)
        node_ids = sorted(set(node_configs) | status_ids)
        return [
            self.status_snapshot(node_id, node_configs.get(node_id))
            for node_id in node_ids
        ]

    def _begin_deployment(
        self,
        config: FrigateConfig,
        node_id: str,
        *,
        control_plane_url: str,
        public_base_url: str | None,
        owned_cameras: Collection[str] | None = None,
    ) -> tuple[dict[str, Any], threading.Lock, EdgeDeploymentArtifacts]:
        node_config = config.edge_nodes.get(node_id)
        if node_config is None:
            raise EdgeDeploymentError(
                404,
                "not_found",
                f"Unknown edge node configuration: {node_id}",
            )
        artifacts = build_edge_deployment(
            config,
            node_id,
            node_config,
            control_plane_url=control_plane_url,
            public_base_url=public_base_url,
            owned_cameras=owned_cameras,
        )
        with self._lock:
            node_lock = self._node_locks.setdefault(node_id, threading.Lock())
            if not node_lock.acquire(blocking=False):
                raise EdgeDeploymentError(
                    409,
                    "deployment_in_progress",
                    f"Edge node '{node_id}' is already being deployed",
                )
            try:
                now = self._clock()
                status = self._status_base(node_id, node_config, artifacts)
                status.update(
                    {
                        "state": _STATUS_DEPLOYING,
                        "message": "Deployment started",
                        "started_at": _iso_timestamp(now),
                        "updated_at": _iso_timestamp(now),
                    }
                )
                self._statuses[node_id] = status
            except Exception:
                node_lock.release()
                raise
            return dict(status), node_lock, artifacts

    def _execute_deployment(
        self,
        node_id: str,
        artifacts: EdgeDeploymentArtifacts,
        node_lock: threading.Lock,
        initial_status: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            try:
                self._run_remote_deployment(artifacts)
            except Exception as exc:
                error_message = (
                    exc.message if isinstance(exc, EdgeDeploymentError) else str(exc)
                )
                logger.warning(
                    "Edge deployment failed for %s: %s", node_id, error_message
                )
                failed_at = _iso_timestamp(self._clock())
                with self._lock:
                    status = dict(self._statuses.get(node_id, initial_status))
                    status.update(
                        {
                            "state": _STATUS_FAILED,
                            "error": error_message,
                            "message": "Deployment failed",
                            "updated_at": failed_at,
                        }
                    )
                    self._statuses[node_id] = status
                raise
            completed_at = _iso_timestamp(self._clock())
            with self._lock:
                status = dict(self._statuses.get(node_id, initial_status))
                status.update(
                    {
                        "state": _STATUS_DEPLOYED,
                        "error": None,
                        "message": "Edge agent deployed",
                        "updated_at": completed_at,
                        "deployed_at": completed_at,
                    }
                )
                self._statuses[node_id] = status
                return dict(status)
        finally:
            node_lock.release()

    def _run_background_deployment(
        self,
        node_id: str,
        artifacts: EdgeDeploymentArtifacts,
        node_lock: threading.Lock,
        initial_status: dict[str, Any],
    ) -> None:
        try:
            self._execute_deployment(node_id, artifacts, node_lock, initial_status)
        except Exception:
            # _execute_deployment already records the failed status and logs the error.
            pass

    def start_deploy(
        self,
        config: FrigateConfig,
        node_id: str,
        *,
        control_plane_url: str,
        public_base_url: str | None = None,
        owned_cameras: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Start an edge deployment in the background and return initial status."""
        initial_status, node_lock, artifacts = self._begin_deployment(
            config,
            node_id,
            control_plane_url=control_plane_url,
            public_base_url=public_base_url,
            owned_cameras=owned_cameras,
        )
        thread = threading.Thread(
            target=self._run_background_deployment,
            args=(node_id, artifacts, node_lock, initial_status),
            name=f"edge-deployment-{node_id}",
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError as exc:
            node_lock.release()
            failed_at = _iso_timestamp(self._clock())
            with self._lock:
                status = dict(self._statuses.get(node_id, initial_status))
                status.update(
                    {
                        "state": _STATUS_FAILED,
                        "error": str(exc),
                        "message": "Deployment failed",
                        "updated_at": failed_at,
                    }
                )
                self._statuses[node_id] = status
            raise EdgeDeploymentError(
                500,
                "deployment_start_failed",
                f"Unable to start edge deployment: {exc}",
            ) from exc
        return initial_status

    def deploy(
        self,
        config: FrigateConfig,
        node_id: str,
        *,
        control_plane_url: str,
        public_base_url: str | None = None,
        owned_cameras: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Run an edge deployment synchronously and return the final status."""
        initial_status, node_lock, artifacts = self._begin_deployment(
            config,
            node_id,
            control_plane_url=control_plane_url,
            public_base_url=public_base_url,
            owned_cameras=owned_cameras,
        )
        return self._execute_deployment(
            node_id,
            artifacts,
            node_lock,
            initial_status,
        )


__all__ = [
    "EdgeDeploymentArtifacts",
    "EdgeDeploymentError",
    "EdgeDeploymentManager",
    "build_edge_deployment",
    "derive_control_plane_url",
    "normalize_control_plane_url",
]
