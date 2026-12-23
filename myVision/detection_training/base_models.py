"""Base models a fine-tune job may start from."""

from __future__ import annotations

import os
from typing import Any

from myVision.detection_training.errors import TrainingValidationError

MODEL_FORMATS = {".onnx": "onnx", ".xml": "openvino"}


def model_format_for_path(path: str) -> str | None:
    """Return the model format of a file name, or None when unsupported."""
    return MODEL_FORMATS.get(os.path.splitext(path)[1].lower())


def list_base_models(config: Any) -> list[dict[str, Any]]:
    """Return every local model that can be used as the base of a job.

    Args:
        config: The Frigate configuration

    Returns:
        One entry per usable model, imported assets first.
    """
    # Imported lazily so the runner subprocess never has to import the API.
    from myVision.api.detection_models import list_imported_models

    entries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for asset in list_imported_models(config):
        path = asset.get("path")

        if not isinstance(path, str) or not os.path.isfile(path):
            continue

        model_format = model_format_for_path(path)

        if model_format is None:
            continue

        seen_paths.add(os.path.realpath(path))
        entries.append(
            {
                "id": str(asset.get("model_id") or path),
                "name": str(asset.get("original_filename") or os.path.basename(path)),
                "format": model_format,
                "path": path,
                "source": "imported",
                "labelmap_path": asset.get("labelmap_path"),
                "class_count": asset.get("class_count"),
                "license": asset.get("license"),
            }
        )

    for model in getattr(config, "models", []) or []:
        path = getattr(model, "path", None)

        if not isinstance(path, str) or path.startswith("plus://"):
            continue

        if not os.path.isfile(path) or os.path.realpath(path) in seen_paths:
            continue

        model_format = model_format_for_path(path)

        if model_format is None:
            continue

        entries.append(
            {
                "id": path,
                "name": os.path.basename(path),
                "format": model_format,
                "path": path,
                "source": "configured",
                "labelmap_path": None,
                "class_count": None,
                "license": None,
            }
        )

    return entries


def resolve_base_model(models: list[dict[str, Any]], reference: Any) -> dict[str, Any]:
    """Return the base model a submission refers to.

    Args:
        models: The available base models
        reference: The submitted base model identifier

    Raises:
        TrainingValidationError: If the base model is not available.
    """
    if isinstance(reference, str) and reference:
        for model in models:
            if model["id"] == reference:
                return dict(model)

    available = ", ".join(model["id"] for model in models) or "none"

    raise TrainingValidationError(
        f"Base model {reference!r} is not available. Available base models: "
        f"{available}."
    )
