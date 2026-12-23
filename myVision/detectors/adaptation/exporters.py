"""Exporters that turn an original model into a backend's optimized artifact.

Every exporter writes only into the staging directory it is given, so nothing
is ever written next to the original model. Toolchain availability is checked
before an export starts, so a missing toolkit falls back instead of letting the
converter try to install dependencies at runtime.
"""

import logging
import os
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from myVision.detectors.adaptation.capabilities import BackendCapability
from myVision.detectors.adaptation.equivalence import ModelInputParams
from myVision.detectors.adaptation.probes import (
    installed_version,
    module_importable,
    path_exists,
    version_at_least,
)
from myVision.util.path import is_contained_in

logger = logging.getLogger(__name__)


class ExportError(RuntimeError):
    """Raised when an optimized artifact could not be produced."""


@dataclass(frozen=True)
class ExportResult:
    """The artifact an exporter produced inside its staging directory."""

    artifact_path: Path
    toolchain_versions: dict[str, str]
    seconds: float


def toolchain_versions(capability: BackendCapability) -> dict[str, str]:
    """The installed versions of everything the backend's toolchain needs."""
    versions: dict[str, str] = {}
    names = [spec.split("|")[0].strip() for spec in capability.toolchain.modules]
    names.extend(capability.toolchain.min_versions)

    for name in names:
        if not name or name in versions:
            continue

        version = installed_version(name)

        if version:
            versions[name] = version

    return versions


def toolchain_available(capability: BackendCapability) -> tuple[bool, str]:
    """Whether this system can export an artifact for the backend.

    Args:
        capability: The backend to check

    Returns:
        Whether the toolchain is usable and, when it is not, why
    """
    toolchain = capability.toolchain

    if not toolchain.modules and not toolchain.commands:
        return False, f"{capability.label} has no exporter in this build"

    for spec in toolchain.modules:
        if not module_importable(spec):
            return False, (
                f"exporting for {capability.label} needs {' or '.join(spec.split('|'))}, "
                "which is not importable"
            )

    for command in toolchain.commands:
        if not path_exists(command):
            return False, f"exporting for {capability.label} needs {command}"

    for name, minimum in toolchain.min_versions.items():
        installed = installed_version(name)

        if installed is None:
            continue

        if not version_at_least(installed, minimum):
            return False, (
                f"exporting for {capability.label} needs {name} {minimum} or newer, "
                f"found {installed}"
            )

    return True, ""


def _export_rknn(
    capability: BackendCapability,
    source: Path,
    target: Path,
    params: ModelInputParams,
    staging: Path,
) -> None:
    from myVision.util.rknn_converter import (
        MODEL_TYPE_CONFIGS,
        convert_onnx_to_rknn,
        get_rknn_model_type,
    )

    model_type = params.model_type or get_rknn_model_type(str(source))

    if model_type not in MODEL_TYPE_CONFIGS:
        raise ExportError(
            f"the RKNN toolkit has no conversion settings for model type "
            f"'{model_type or 'unknown'}'"
        )

    # the converter copies a file next to its input when the input does not
    # already end in .onnx, so it is always given a staged copy
    staged_source = staging / "source.onnx"
    shutil.copyfile(source, staged_source)

    quantization = capability.export_params.get("quantization", "false") == "true"

    if not convert_onnx_to_rknn(
        str(staged_source), str(target), str(model_type), quantization
    ):
        raise ExportError("the RKNN toolkit could not convert the model")

    staged_source.unlink(missing_ok=True)


def _export_openvino(
    capability: BackendCapability,
    source: Path,
    target: Path,
    params: ModelInputParams,
    staging: Path,
) -> None:
    import openvino as ov

    model = ov.convert_model(str(source))
    compress_to_fp16 = (
        capability.export_params.get("compress_to_fp16", "false") == "true"
    )
    ov.save_model(model, str(target), compress_to_fp16=compress_to_fp16)


_EXPORTERS: Mapping[str, Callable[..., None]] = {
    "rknn": _export_rknn,
    "openvino": _export_openvino,
}


def export(
    capability: BackendCapability,
    source_path: str | Path,
    target_path: str | Path,
    params: ModelInputParams,
    staging: Path,
) -> ExportResult:
    """Export an optimized artifact into a staging directory.

    Args:
        capability: The backend the artifact is built for
        source_path: The original model, which is only read
        target_path: Where the artifact must be written inside staging
        params: The model's declared input parameters
        staging: The staging directory the export may write into

    Returns:
        The exported artifact, the toolchain versions used and how long it took

    Raises:
        ExportError: If the backend has no exporter or the export failed
    """
    if not capability.exportable or capability.exporter is None:
        raise ExportError(f"{capability.label} has no exporter in this build")

    exporter = _EXPORTERS.get(capability.exporter)

    if exporter is None:
        raise ExportError(f"no exporter is registered for '{capability.exporter}'")

    source = Path(source_path)
    target = Path(target_path)

    if not source.is_file():
        raise ExportError(f"the original model {source} does not exist")

    # an exporter may only ever write inside the staging directory, which is
    # what keeps an artifact from landing next to the original model
    staging_root = os.path.realpath(staging)
    resolved_target = os.path.realpath(target)

    if resolved_target == staging_root or not is_contained_in(
        resolved_target, staging_root
    ):
        raise ExportError(f"the export target {target} is outside {staging}")

    target.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    try:
        exporter(capability, source, target, params, staging)
    except ExportError:
        raise
    except Exception as err:
        raise ExportError(
            f"exporting for {capability.label} failed: {type(err).__name__}: {err}"
        ) from err

    if not target.is_file():
        raise ExportError(
            f"the export for {capability.label} did not produce {target.name}"
        )

    return ExportResult(
        artifact_path=target,
        toolchain_versions=toolchain_versions(capability),
        seconds=time.monotonic() - started,
    )


def artifact_name_for(capability: BackendCapability, source_path: str | Path) -> str:
    """The file name an artifact of this backend gets."""
    stem = os.path.splitext(os.path.basename(str(source_path)))[0] or "model"
    return f"{stem}{capability.artifact_extension}"
