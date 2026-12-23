"""Fingerprint of an optimized artifact.

The fingerprint identifies one artifact directory under
``MODEL_CACHE_DIR/optimized/``. It is derived from the original model content,
the source format, the target backend, the export parameters, the model input
parameters, the export toolchain versions and the device the artifact targets,
so any change to one of them produces a different directory and the previous
artifact is never reused.
"""

import hashlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Bumping this invalidates every cached artifact, which is what a change to the
# fingerprint inputs themselves needs.
FINGERPRINT_VERSION = 1

_CHUNK_SIZE = 1024 * 1024


def digest_file(path: str) -> str:
    """The SHA-256 digest of a file's contents.

    Args:
        path: The file to read

    Returns:
        The hex digest of the file
    """
    digest = hashlib.sha256()

    with open(path, "rb") as model_file:
        for chunk in iter(lambda: model_file.read(_CHUNK_SIZE), b""):
            digest.update(chunk)

    return digest.hexdigest()


def companion_paths(path: str, source_format: str) -> tuple[str, ...]:
    """Every file whose content belongs to the original model.

    An OpenVINO IR model is an ``.xml`` graph plus an ``.bin`` weight file, so
    both must be covered by the content digest.
    """
    if source_format != "openvino-ir" or not path.lower().endswith(".xml"):
        return ()

    companion = f"{path[: -len('.xml')]}.bin"

    if os.path.isfile(companion):
        return (companion,)

    return ()


def model_content_digest(path: str, source_format: str) -> str:
    """The digest of the original model, including companion weight files."""
    digest = hashlib.sha256()
    digest.update(digest_file(path).encode("ascii"))

    for companion in companion_paths(path, source_format):
        digest.update(b"|")
        digest.update(digest_file(companion).encode("ascii"))

    return digest.hexdigest()


@dataclass(frozen=True)
class FingerprintInputs:
    """Everything an artifact's identity depends on."""

    source_path: str
    source_digest: str
    source_format: str
    backend_key: str
    export_params: Mapping[str, str] = field(default_factory=dict)
    input_params: Mapping[str, Any] = field(default_factory=dict)
    toolchain_versions: Mapping[str, str] = field(default_factory=dict)
    device: str | None = None

    def payload(self) -> dict[str, Any]:
        """The canonical payload the fingerprint is hashed from."""
        return {
            "fingerprint_version": FINGERPRINT_VERSION,
            "source_digest": self.source_digest,
            "source_format": self.source_format,
            "backend": self.backend_key,
            "export_params": dict(sorted(self.export_params.items())),
            "input_params": dict(sorted(self.input_params.items())),
            "toolchain_versions": dict(sorted(self.toolchain_versions.items())),
            "device": self.device or "",
        }


def compute_fingerprint(inputs: FingerprintInputs) -> str:
    """The directory name of the artifact these inputs describe."""
    encoded = json.dumps(
        inputs.payload(), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
