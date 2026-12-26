"""Detect and normalize edge node capabilities for registration."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from myVision.scale.node_registry import NodeCapabilities, NodeRegistration

_GPU_DEVICE_HINTS = (
    "/dev/nvidia0",
    "/dev/nvidiactl",
    "/dev/dri/renderD128",
)
_NPU_DEVICE_HINTS = (
    "/dev/accel",
    "/dev/apex_0",
    "/dev/rknpu",
    "/dev/hailo0",
    "/dev/accel/accel0",
)


def _environment_value(environ: Mapping[str, str], key: str) -> str | None:
    value = environ.get(key)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _environment_float(
    environ: Mapping[str, str], key: str, default: float = 0.0
) -> float:
    raw = _environment_value(environ, key)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _environment_int(environ: Mapping[str, str], key: str, default: int = 0) -> int:
    raw = _environment_value(environ, key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _detect_memory_bytes() -> int:
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        page_count = os.sysconf("SC_PHYS_PAGES")
        if page_size > 0 and page_count > 0:
            return int(page_size * page_count)
    except (AttributeError, OSError, ValueError):
        pass
    meminfo = Path("/proc/meminfo")
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2:
                    return int(parts[1]) * 1024
    except OSError:
        pass
    return 0


def _detect_disk_bytes(path: Path) -> int:
    try:
        return int(shutil.disk_usage(path).total)
    except OSError:
        return 0


def detect_edge_capabilities(
    config: Any | None = None,
    *,
    node_id: str | None = None,
    root_dir: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    probe_hardware: bool = True,
) -> NodeCapabilities:
    """Detect runtime capabilities and merge optional configured hints.

    Detection is intentionally best effort and never raises when optional
    hardware or configuration is unavailable. Explicit environment variables
    can override detected capacity values for constrained test environments.
    """
    env = os.environ if environ is None else environ
    cpu_cores = float(os.cpu_count() or 0)
    memory_bytes = _detect_memory_bytes()
    disk_path = (
        Path(root_dir).expanduser().resolve() if root_dir is not None else Path.cwd()
    )
    disk_bytes = _detect_disk_bytes(disk_path)
    network_mbps = _environment_float(env, "FRIGATE_EDGE_NETWORK_MBPS", 0.0)

    gpu = False
    npu = False
    if probe_hardware:
        gpu = any(Path(path).exists() for path in _GPU_DEVICE_HINTS)
        npu = any(Path(path).exists() for path in _NPU_DEVICE_HINTS)
    if _environment_value(env, "CUDA_VISIBLE_DEVICES") not in (None, "-1", ""):
        gpu = True

    features: set[str] = {
        "edge_agent",
        "local_media",
        "local_recording",
        "recording_adoption",
        "stream_reconnect",
    }
    if shutil.which("ffmpeg") is not None:
        features.add("ffmpeg_capture")
        features.add("mp4_recording")

    embedding_models: set[str] = set()
    semantic_search = getattr(config, "semantic_search", None)
    if semantic_search is not None and bool(getattr(semantic_search, "enabled", False)):
        raw_model = getattr(semantic_search, "model", None)
        model = getattr(raw_model, "value", raw_model)
        if isinstance(model, str) and model.strip():
            embedding_models.add(model.strip())
        features.add("semantic_search")
        features.add("trigger_vectors")
    face_recognition = getattr(config, "face_recognition", None)
    if face_recognition is not None and bool(
        getattr(face_recognition, "enabled", False)
    ):
        embedding_models.add("face_recognition")
        features.add("face_recognition")

    configured_labels: set[str] = set()
    node_config = None
    edge_nodes = getattr(config, "edge_nodes", None)
    if node_id and isinstance(edge_nodes, Mapping):
        node_config = edge_nodes.get(node_id)
    if node_config is not None:
        raw_labels = getattr(node_config, "capabilities", ()) or ()
        configured_labels.update(str(item) for item in raw_labels)
        budget = getattr(node_config, "capacity_budget", None)
        if budget is not None:
            if getattr(budget, "max_cameras", None):
                features.add("capacity_budget")
    configured = NodeCapabilities.from_mapping(configured_labels)
    gpu = gpu or configured.gpu
    npu = npu or configured.npu
    features.update(item for item in configured.features if item not in ("gpu", "npu"))

    env_labels = _environment_value(env, "FRIGATE_EDGE_CAPABILITIES")
    if env_labels is not None:
        raw = [item.strip() for item in env_labels.split(",") if item.strip()]
        env_capabilities = NodeCapabilities.from_mapping(raw)
        gpu = gpu or env_capabilities.gpu
        npu = npu or env_capabilities.npu
        features.update(env_capabilities.features)
        embedding_models.update(env_capabilities.embedding_models)

    env_streams = _environment_int(env, "FRIGATE_EDGE_STREAM_CAPACITY", 0)
    if env_streams <= 0 and node_config is not None:
        budget = getattr(node_config, "capacity_budget", None)
        max_cameras = getattr(budget, "max_cameras", None) if budget else None
        if isinstance(max_cameras, int) and max_cameras > 0:
            env_streams = max_cameras
    if env_streams <= 0:
        env_streams = max(1, int(cpu_cores))

    return NodeCapabilities(
        gpu=gpu,
        npu=npu,
        embedding_models=tuple(sorted(embedding_models)),
        stream_capacity=env_streams,
        cpu_cores=cpu_cores,
        memory_bytes=memory_bytes,
        disk_bytes=disk_bytes,
        network_mbps=network_mbps,
        features=frozenset(features),
    )


def merge_edge_capabilities(
    configured: NodeCapabilities | Iterable[str] | Mapping[str, Any] | None,
    detected: NodeCapabilities,
) -> NodeCapabilities:
    """Merge configured capability labels into detected runtime capabilities."""
    if not isinstance(detected, NodeCapabilities):
        raise TypeError("detected must be a NodeCapabilities instance")
    if configured is None:
        base = NodeCapabilities()
    elif isinstance(configured, NodeCapabilities):
        base = configured
    else:
        base = NodeCapabilities.from_mapping(configured)
    return NodeCapabilities(
        gpu=detected.gpu or base.gpu,
        npu=detected.npu or base.npu,
        embedding_models=tuple(
            sorted({*detected.embedding_models, *base.embedding_models})
        ),
        stream_capacity=max(detected.stream_capacity, base.stream_capacity),
        cpu_cores=max(detected.cpu_cores, base.cpu_cores),
        memory_bytes=max(detected.memory_bytes, base.memory_bytes),
        disk_bytes=max(detected.disk_bytes, base.disk_bytes),
        network_mbps=max(detected.network_mbps, base.network_mbps),
        features=frozenset({*detected.features, *base.features}),
    )


def build_edge_registration(
    node_id: str,
    site_id: str | None,
    *,
    config: Any | None = None,
    configured_capabilities: (
        NodeCapabilities | Iterable[str] | Mapping[str, Any] | None
    ) = None,
    root_dir: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    probe_hardware: bool = True,
) -> NodeRegistration:
    """Build a node registration with detected and configured capabilities."""
    detected = detect_edge_capabilities(
        config,
        node_id=node_id,
        root_dir=root_dir,
        environ=environ,
        probe_hardware=probe_hardware,
    )
    capabilities = merge_edge_capabilities(configured_capabilities, detected)
    return NodeRegistration(
        node_id=node_id,
        site_id=site_id,
        capabilities=capabilities,
    )


__all__ = [
    "build_edge_registration",
    "detect_edge_capabilities",
    "merge_edge_capabilities",
]
