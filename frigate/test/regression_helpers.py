"""Shared deterministic fixtures for regression tests.

Use these helpers instead of reading user config, calling external networks,
or writing fake media into the repository. Every helper keeps its data in a
temporary directory or returns an in-memory fixture.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

# A minimal but valid PNG, shared with the web E2E fixtures.
TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000000020001e221bc330000000049454e44ae426082"
)

# Fixed timestamps keep reports and video state assertions stable.
FIXED_EVENT_START = 1780673409.365581
FIXED_EVENT_END = 1780673454.365581


def minimal_camera_config(
    name: str = "front_door",
    *,
    detect: dict[str, Any] | None = None,
    extra_inputs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return one camera config with deterministic detect settings."""
    camera: dict[str, Any] = {
        "ffmpeg": {
            "inputs": [
                {
                    "path": "rtsp://10.0.0.1:554/video",
                    "roles": ["detect"],
                },
                *(extra_inputs or []),
            ]
        },
        "detect": {"width": 1280, "height": 720, **(detect or {})},
    }
    return {name: camera}


def minimal_frigate_config(
    *,
    cameras: dict[str, Any] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Build the smallest config accepted by FrigateConfig in tests."""
    config: dict[str, Any] = {
        "mqtt": {"host": "mqtt"},
        "cameras": cameras or minimal_camera_config(),
    }
    config.update(overrides)
    return config


def deterministic_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an environment that does not inherit local proxy or config paths."""
    env = os.environ.copy()
    for key in ("FRIGATE_CONFIG_FILE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(key, None)
    env["PYTHONHASHSEED"] = "0"
    env["TZ"] = "UTC"
    env.update(extra or {})
    return env


def write_media_file(
    directory: Path, name: str = "demo.mp4", content: bytes = b"video"
) -> Path:
    """Write a deterministic media fixture inside a test temporary directory."""
    path = directory / name
    path.write_bytes(content)
    return path


def format_collected_errors(errors: list[dict[str, Any]]) -> str:
    """Format frontend/backend collected diagnostics consistently."""
    lines = []
    for error in errors:
        url = error.get("url")
        lines.append(
            f"[{error.get('kind', 'error')}] {error.get('message', '')}"
            f"{f' ({url})' if url else ''}"
        )
    return "\n".join(lines)
