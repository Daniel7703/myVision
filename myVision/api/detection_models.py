"""Detection model asset management APIs.

Imported model files live under ``MODEL_CACHE_DIR/imported/<model_id>/`` and
are validated with the runtimes Frigate already ships: onnxruntime for ONNX
files and OpenVINO for IR files. The API only owns the lifecycle of these
assets. Assigning a scene to a camera still goes through the existing
``/config/set`` flow.
"""

import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import requests
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from myVision.api.auth import allow_any_authenticated, require_role
from myVision.api.defs.request.detection_models_body import (
    DetectionModelArtifactBody,
    DetectionModelMetadata,
    DetectionModelPublishBody,
    DetectionModelUrlImportBody,
    ValidateDetectionModelBody,
)
from myVision.api.defs.tags import Tags
from myVision.const import MODEL_CACHE_DIR
from myVision.detectors.adaptation.artifacts import (
    OPTIMIZED_SUBDIR,
    STAGING_SUBDIR,
    ArtifactStore,
)
from myVision.detectors.adaptation.capabilities import BackendCapability, capability_for
from myVision.detectors.adaptation.chain import (
    AdaptationChain,
    AdaptationRequest,
    detector_adapts,
    device_is_locked,
)
from myVision.detectors.adaptation.equivalence import ModelInputParams
from myVision.detectors.adaptation.runtime import (
    DETECTOR_EXPORT_TIMEOUT_SECONDS,
    auto_optimize_enabled,
)
from myVision.detectors.adaptation.status import (
    OptimizationState,
    OptimizationStatus,
    unknown_optimization,
)
from myVision.detectors.detector_config import (
    DEFAULT_SCENE,
    InputDTypeEnum,
    InputTensorEnum,
    ModelTypeEnum,
    PixelFormatEnum,
)
from myVision.detectors.device import (
    DeviceParseError,
    build_detector_config,
    runner_names,
)
from myVision.object_detection.lifecycle import (
    ModelLifecycleError,
    ModelStateConflictError,
    UnknownModelError,
)
from myVision.util.path import is_contained_in, safe_join, sanitize_path_component

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.models])

IMPORTED_SUBDIR = "imported"
METADATA_FILE = "metadata.json"
LABELMAP_FILE = "labelmap.txt"

# A single detector model is normally a few megabytes. The limits are still
# generous enough for larger exported graph, but stop a client from filling the
# model cache or making the API read an unbounded stream into memory.
MAX_MODEL_FILE_BYTES = 512 * 1024 * 1024
MAX_LABELMAP_FILE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_IMPORT_BYTES = 1024 * 1024 * 1024

MAX_REDIRECTS = 5
URL_TIMEOUT = (10, 30)
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
REDIRECT_STATUSES = {301, 302, 303, 307, 308}

MODEL_EXTENSIONS = {".onnx", ".xml"}
BIN_EXTENSION = ".bin"
LABELMAP_EXTENSIONS = {".txt"}
ALLOWED_UPLOAD_EXTENSIONS = MODEL_EXTENSIONS | {BIN_EXTENSION} | LABELMAP_EXTENSIONS

MODEL_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
YOLO26N_PRESET = "yolo26n"

# Outputs from newer YOLO exports that already run their own NMS. The current
# post-processing would read them as rows of detections, so they are rejected
# with an explanation instead of loading a model that silently misdetects.
END_TO_END_DETECTION_SHAPE = (300, 6)


class DetectionModelError(ValueError):
    """A model import or validation error that can be shown to the user."""

    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class DetectionModelNotFound(DetectionModelError):
    status_code = 404


class DetectionModelConflict(DetectionModelError):
    status_code = 409


@dataclass(frozen=True)
class TensorSpec:
    """A model input or output tensor as reported by the runtime."""

    name: str
    shape: tuple[int | None, ...]
    dtype: str


@dataclass(frozen=True)
class ModelInspection:
    """Validated input and output metadata for a detection model."""

    format: str
    inputs: tuple[TensorSpec, ...]
    outputs: tuple[TensorSpec, ...]
    input_shape: tuple[int, ...]
    input_width: int
    input_height: int
    input_layout: InputTensorEnum
    input_pixel_format: PixelFormatEnum
    input_dtype: InputDTypeEnum
    output_shapes: tuple[tuple[int | None, ...], ...]
    model_type: ModelTypeEnum
    class_count: int | None


def imported_root() -> str:
    """Directory that holds administrator imported model assets."""
    return os.path.join(MODEL_CACHE_DIR, IMPORTED_SUBDIR)


def _clean_shape(shape: Sequence[Any]) -> tuple[int | None, ...]:
    """Normalize runtime dimensions, treating dynamic dimensions as None."""
    cleaned: list[int | None] = []

    for dimension in shape:
        if dimension is None:
            cleaned.append(None)
            continue

        if isinstance(dimension, str):
            try:
                dimension = int(dimension)
            except ValueError:
                cleaned.append(None)
                continue

        if isinstance(dimension, int) and not isinstance(dimension, bool):
            cleaned.append(dimension if dimension > 0 else None)
            continue

        cleaned.append(None)

    return tuple(cleaned)


def _dtype_category(dtype_name: str) -> str | None:
    """Map a runtime element type name onto Frigate's float/int input dtypes."""
    name = dtype_name.lower()

    if any(
        token in name
        for token in ("float", "f16", "f32", "f64", "bf16", "f8", "f4", "fp")
    ):
        return "float"

    if "int" in name or name in {
        "i1",
        "i2",
        "i4",
        "i8",
        "i16",
        "i32",
        "i64",
        "u1",
        "u2",
        "u4",
        "u8",
        "u16",
        "u32",
        "u64",
    }:
        return "int"

    return None


def _declared_dtype_category(dtype: InputDTypeEnum) -> str:
    return "int" if dtype == InputDTypeEnum.int else "float"


def _infer_layout(shape: tuple[int | None, ...]) -> InputTensorEnum | None:
    if len(shape) != 4:
        return None

    if shape[1] in (1, 3, 4):
        return InputTensorEnum.nchw

    if shape[3] in (1, 3, 4):
        return InputTensorEnum.nhwc

    return None


def _strip_leading_singletons(shape: tuple[int | None, ...]) -> tuple[int | None, ...]:
    stripped = shape
    while len(stripped) > 2 and stripped[0] == 1:
        stripped = stripped[1:]
    return stripped


def _is_end_to_end_detection(shape: tuple[int | None, ...]) -> bool:
    return _strip_leading_singletons(shape) == END_TO_END_DETECTION_SHAPE


def _infer_yolo_class_count(
    output_shapes: tuple[tuple[int | None, ...], ...],
) -> int | None:
    """Infer the class count from a yolo-generic style output.

    A single one-to-many output is laid out as either ``(1, 4 + classes,
    anchors)`` or its transpose. Multi-head YOLOv5 style exports use one 4D
    tensor per stride where the channel axis carries the four box values, an
    objectness score and the class scores.
    """
    if len(output_shapes) == 1:
        shape = _strip_leading_singletons(output_shapes[0])

        if len(shape) != 2:
            return None

        first, second = shape

        # A dynamic anchor dimension still leaves the channel dimension
        # readable, so infer from whichever side is fixed.
        if first is not None and second is None:
            return first - 4 if first >= 5 else None

        if second is not None and first is None:
            return second - 4 if second >= 5 else None

        if first is None or second is None:
            return None

        if second == 6 and first <= 1000:
            # Detection rows such as (N, 6) are not a one-to-many head.
            return None

        if first >= 5 and second > first:
            return first - 4

        if second >= 5 and first > second:
            return second - 4

        return None

    if all(len(shape) == 4 and shape[0] == 1 for shape in output_shapes):
        channels = [shape[1] for shape in output_shapes]

        if any(channel is None for channel in channels):
            return None

        if len(set(channels)) != 1:
            return None

        channel_count = channels[0]

        if channel_count is not None and channel_count > 5:
            return channel_count - 5

    return None


def _resolve_input_layout(
    shape: tuple[int | None, ...],
    declared_layout: InputTensorEnum | None,
) -> InputTensorEnum:
    inferred = _infer_layout(shape)

    if declared_layout is not None:
        if declared_layout not in (InputTensorEnum.nchw, InputTensorEnum.nhwc):
            raise DetectionModelError(
                "Imported detection models must use the 'nchw' or 'nhwc' input layout."
            )

        if inferred is not None and declared_layout != inferred:
            raise DetectionModelError(
                "The declared input layout does not match the model input shape "
                f"{list(shape)}."
            )
        return declared_layout

    if inferred is not None:
        return inferred

    raise DetectionModelError(
        "Unable to determine the input layout from shape "
        f"{list(shape)}. Provide input_layout as 'nchw' or 'nhwc'."
    )


def analyze_model(
    model_format: str,
    inputs: Sequence[TensorSpec],
    outputs: Sequence[TensorSpec],
    *,
    declared_layout: InputTensorEnum | None = None,
    declared_pixel_format: PixelFormatEnum | None = None,
    declared_dtype: InputDTypeEnum | None = None,
    declared_model_type: ModelTypeEnum | None = None,
    preset: str | None = None,
) -> ModelInspection:
    """Validate tensor shapes and infer the detector configuration."""
    if not inputs:
        raise DetectionModelError("The model has no inputs.")

    if not outputs:
        raise DetectionModelError("The model has no outputs.")

    if preset is not None and preset != YOLO26N_PRESET:
        raise DetectionModelError(f"Unknown model preset '{preset}'.")

    if preset == YOLO26N_PRESET:
        preset_values = {
            "input layout": (declared_layout, InputTensorEnum.nchw),
            "pixel format": (declared_pixel_format, PixelFormatEnum.rgb),
            "model type": (declared_model_type, ModelTypeEnum.yologeneric),
        }

        for label, (declared, expected) in preset_values.items():
            if declared is not None and declared != expected:
                raise DetectionModelError(
                    f"The {YOLO26N_PRESET} preset expects {expected.value} as the "
                    f"{label}, but {declared.value} was provided."
                )

        if declared_dtype is not None and declared_dtype == InputDTypeEnum.int:
            raise DetectionModelError(
                f"The {YOLO26N_PRESET} preset expects a float input dtype, not int."
            )

        declared_layout = InputTensorEnum.nchw
        declared_pixel_format = PixelFormatEnum.rgb
        declared_dtype = InputDTypeEnum.float
        declared_model_type = ModelTypeEnum.yologeneric

    primary_input = inputs[0]
    input_shape = primary_input.shape

    if len(input_shape) != 4:
        raise DetectionModelError(
            "Model input must be 4D in NCHW or NHWC layout, but got shape "
            f"{list(input_shape)}."
        )

    if any(dimension is None for dimension in input_shape):
        raise DetectionModelError(
            "Model input must have a fixed shape, but got "
            f"{list(input_shape)}. Export the model with fixed dimensions."
        )

    fixed_shape = tuple(dimension for dimension in input_shape if dimension is not None)
    layout = _resolve_input_layout(fixed_shape, declared_layout)

    if layout == InputTensorEnum.nchw:
        _batch, channels, height, width = fixed_shape
    else:
        _batch, height, width, channels = fixed_shape

    if channels not in (1, 3, 4):
        raise DetectionModelError(
            "Model input must have 1, 3 or 4 channels, but got "
            f"{channels} from shape {list(fixed_shape)}."
        )

    if height <= 0 or width <= 0:
        raise DetectionModelError(
            "Model input spatial dimensions must be positive, but got "
            f"{list(fixed_shape)}."
        )

    output_shapes = tuple(tuple(output.shape) for output in outputs)

    for shape in output_shapes:
        if _is_end_to_end_detection(shape):
            raise DetectionModelError(
                "Model output shape "
                f"{list(shape)} is an end-to-end detection head, which the "
                "current post-processing does not support. Export the model "
                "with the default one-to-many head."
            )

    inferred_dtype = _dtype_category(primary_input.dtype)

    if declared_dtype is not None:
        if (
            inferred_dtype is not None
            and _declared_dtype_category(declared_dtype) != inferred_dtype
        ):
            raise DetectionModelError(
                f"The declared input dtype {declared_dtype.value} does not match "
                f"the model input type {primary_input.dtype}."
            )
        input_dtype = declared_dtype
    elif inferred_dtype == "int":
        input_dtype = InputDTypeEnum.int
    else:
        input_dtype = InputDTypeEnum.float

    yolo_class_count = _infer_yolo_class_count(output_shapes)

    if declared_model_type is not None:
        model_type = declared_model_type
        class_count = (
            yolo_class_count if model_type == ModelTypeEnum.yologeneric else None
        )
    elif yolo_class_count is not None:
        model_type = ModelTypeEnum.yologeneric
        class_count = yolo_class_count
    else:
        model_type = ModelTypeEnum.ssd
        class_count = None

    if preset == YOLO26N_PRESET and fixed_shape != (1, 3, 640, 640):
        raise DetectionModelError(
            f"The {YOLO26N_PRESET} preset expects a 1x3x640x640 NCHW input, but "
            f"got {list(fixed_shape)}."
        )

    return ModelInspection(
        format=model_format,
        inputs=tuple(inputs),
        outputs=tuple(outputs),
        input_shape=fixed_shape,
        input_width=width,
        input_height=height,
        input_layout=layout,
        input_pixel_format=declared_pixel_format or PixelFormatEnum.rgb,
        input_dtype=input_dtype,
        output_shapes=output_shapes,
        model_type=model_type,
        class_count=class_count,
    )


def read_onnx_model(path: str) -> tuple[tuple[TensorSpec, ...], tuple[TensorSpec, ...]]:
    """Read ONNX tensor metadata without importing the onnx package."""
    try:
        import onnxruntime as ort

        session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
        inputs = tuple(
            TensorSpec(
                name=node.name,
                shape=_clean_shape(node.shape),
                dtype=str(node.type),
            )
            for node in session.get_inputs()
        )
        outputs = tuple(
            TensorSpec(
                name=node.name,
                shape=_clean_shape(node.shape),
                dtype=str(node.type),
            )
            for node in session.get_outputs()
        )
    except DetectionModelError:
        raise
    except Exception as err:
        raise DetectionModelError(f"Unable to read the ONNX model: {err}") from err

    return inputs, outputs


def _openvino_shape(node: Any) -> tuple[int | None, ...]:
    try:
        partial_shape = node.get_partial_shape()
        shape: list[int | None] = []

        for dimension in partial_shape:
            if getattr(dimension, "is_dynamic", False):
                shape.append(None)
            else:
                shape.append(int(dimension.get_length()))

        return tuple(shape)
    except Exception:
        return _clean_shape(node.get_shape())


def _openvino_dtype(node: Any) -> str:
    try:
        return str(node.get_element_type().get_type_name())
    except Exception:
        return ""


def read_openvino_model(
    path: str,
) -> tuple[tuple[TensorSpec, ...], tuple[TensorSpec, ...]]:
    """Read OpenVINO IR tensor metadata and verify the .bin companion exists."""
    if not path.lower().endswith(".xml"):
        raise DetectionModelError("OpenVINO model paths must end with .xml.")

    bin_path = f"{os.path.splitext(path)[0]}.bin"

    if not os.path.isfile(bin_path):
        raise DetectionModelError(
            "OpenVINO IR is missing its matching .bin file: "
            f"{os.path.basename(bin_path)}."
        )

    try:
        import openvino as ov

        model = ov.Core().read_model(path)
    except ImportError as err:
        raise DetectionModelError(
            "OpenVINO is not available in this myVision build, so OpenVINO IR "
            "models cannot be validated."
        ) from err
    except Exception as err:
        raise DetectionModelError(f"Unable to read the OpenVINO model: {err}") from err

    inputs = tuple(
        TensorSpec(
            name=_openvino_name(node, index),
            shape=_openvino_shape(node),
            dtype=_openvino_dtype(node),
        )
        for index, node in enumerate(model.inputs)
    )
    outputs = tuple(
        TensorSpec(
            name=_openvino_name(node, index),
            shape=_openvino_shape(node),
            dtype=_openvino_dtype(node),
        )
        for index, node in enumerate(model.outputs)
    )

    return inputs, outputs


def _openvino_name(node: Any, index: int) -> str:
    try:
        return str(node.get_any_name())
    except Exception:
        return f"tensor_{index}"


def inspect_model(
    path: str,
    model_format: str,
    metadata: DetectionModelMetadata | None = None,
) -> ModelInspection:
    """Read and validate a model file from disk.

    Args:
        path: Path to the model file
        model_format: Either 'onnx' or 'openvino'
        metadata: Optional declared metadata that overrides inference

    Returns:
        The validated inspection result
    """
    if model_format == "onnx":
        inputs, outputs = read_onnx_model(path)
    elif model_format == "openvino":
        inputs, outputs = read_openvino_model(path)
    else:
        raise DetectionModelError(f"Unsupported model format '{model_format}'.")

    return analyze_model(
        model_format,
        inputs,
        outputs,
        declared_layout=metadata.input_layout if metadata else None,
        declared_pixel_format=metadata.input_pixel_format if metadata else None,
        declared_dtype=metadata.input_dtype if metadata else None,
        declared_model_type=metadata.model_type if metadata else None,
        preset=metadata.preset if metadata else None,
    )


def count_labelmap_classes(text: str) -> int:
    """Count classes in a labelmap that uses either indexed or plain lines."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    if not lines:
        raise DetectionModelError("The labelmap is empty.")

    first_token = lines[0].split(maxsplit=1)[0]

    if first_token.isdigit():
        indices: set[int] = set()

        for line_number, line in enumerate(lines, start=1):
            parts = line.split(maxsplit=1)

            if not parts[0].isdigit():
                raise DetectionModelError(
                    f"Invalid labelmap line {line_number}: expected an index "
                    "followed by a label."
                )

            indices.add(int(parts[0]))

        count = len(indices)
    else:
        count = len(lines)

    if count > 10000:
        raise DetectionModelError("The labelmap has too many classes.")

    return count


def validate_labelmap(
    inspection: ModelInspection,
    *,
    expected_classes: int | None = None,
    labelmap_class_count: int | None = None,
    labelmap_text: str | None = None,
) -> int | None:
    """Compare a labelmap against the class count inferred from the model."""
    model_classes = inspection.class_count

    if expected_classes is not None:
        if model_classes is None:
            model_classes = expected_classes
        elif model_classes != expected_classes:
            raise DetectionModelError(
                "The model class count does not match: expected "
                f"{expected_classes} classes, but the output has {model_classes}."
            )

    if labelmap_text is not None:
        actual_classes = count_labelmap_classes(labelmap_text)
    else:
        actual_classes = labelmap_class_count

    if actual_classes is None:
        return None

    if model_classes is None:
        raise DetectionModelError(
            "The model class count could not be inferred from its output. "
            "Provide expected_classes to validate the labelmap."
        )

    if actual_classes != model_classes:
        raise DetectionModelError(
            "Labelmap class count does not match the model: expected "
            f"{model_classes} classes, got {actual_classes}."
        )

    return actual_classes


def _validated_upload_name(
    filename: str | None,
    allowed_extensions: set[str],
) -> str:
    """Return a sanitized single-component filename with an allowed extension."""
    if not filename:
        raise DetectionModelError("A filename is required.")

    if "\x00" in filename:
        raise DetectionModelError("Invalid filename.")

    # Clients normally send only the basename. A separator or a relative
    # component means the request is trying to name a path, not a file.
    normalized = filename.replace("\\", "/")

    if "/" in normalized or ".." in normalized:
        raise DetectionModelError(
            "Invalid filename: path separators and relative paths are not allowed."
        )

    sanitized = sanitize_path_component(normalized)

    if sanitized is None:
        raise DetectionModelError("Invalid filename.")

    extension = os.path.splitext(sanitized)[1].lower()

    if extension not in allowed_extensions:
        allowed = ", ".join(sorted(allowed_extensions))
        raise DetectionModelError(
            f"Unsupported file extension '{extension}'. Allowed extensions are "
            f"{allowed}."
        )

    return sanitized


def _filename_from_url(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])

    if not name:
        raise DetectionModelError(
            "The model filename could not be derived from the URL. Provide "
            "model_filename."
        )

    return name


def _model_format_for_name(filename: str) -> str:
    extension = os.path.splitext(filename)[1].lower()

    if extension == ".onnx":
        return "onnx"

    if extension == ".xml":
        return "openvino"

    raise DetectionModelError(
        "Import a .onnx model or an OpenVINO .xml file with its .bin companion."
    )


def _read_labelmap(path: str) -> str:
    try:
        with open(path, encoding="utf-8-sig") as labelmap_file:
            return labelmap_file.read()
    except UnicodeDecodeError as err:
        raise DetectionModelError("The labelmap must be UTF-8 text.") from err
    except OSError as err:
        raise DetectionModelError("Unable to read the labelmap.") from err


def _copy_upload(upload: UploadFile, destination: str, max_bytes: int) -> int:
    """Stream an upload to disk while enforcing a size cap."""
    display_name = _validated_upload_name(upload.filename, ALLOWED_UPLOAD_EXTENSIONS)

    try:
        upload.file.seek(0)
    except (AttributeError, OSError):
        pass

    total = 0

    try:
        with open(destination, "wb") as output:
            while True:
                chunk = upload.file.read(DOWNLOAD_CHUNK_SIZE)

                if not chunk:
                    break

                total += len(chunk)

                if total > max_bytes:
                    raise DetectionModelError(
                        f"File '{display_name}' exceeds the maximum allowed size "
                        f"of {max_bytes} bytes."
                    )

                output.write(chunk)
    except DetectionModelError:
        raise
    except OSError as err:
        raise DetectionModelError("Unable to save the uploaded file.") from err

    if total == 0:
        raise DetectionModelError(f"File '{display_name}' is empty.")

    return total


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()

    with open(path, "rb") as model_file:
        while chunk := model_file.read(DOWNLOAD_CHUNK_SIZE):
            digest.update(chunk)

    return digest.hexdigest()


def _write_metadata(path: str, metadata: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as metadata_file:
        json.dump(metadata, metadata_file, indent=2, sort_keys=True)
        metadata_file.write("\n")


def _create_temp_import_dir() -> tuple[str, str, str]:
    """Create a hidden temporary import directory and its final name."""
    root = imported_root()

    try:
        os.makedirs(root, exist_ok=True)
    except OSError as err:
        raise DetectionModelError(
            "Unable to create the model cache import directory.", status_code=500
        ) from err

    for _ in range(10):
        model_id = uuid.uuid4().hex
        final_dir = safe_join(root, model_id)

        if final_dir is None or os.path.exists(final_dir):
            continue

        try:
            temp_dir = tempfile.mkdtemp(prefix=f".import-{model_id}-", dir=root)
        except OSError as err:
            raise DetectionModelError(
                "Unable to create the model cache import directory.",
                status_code=500,
            ) from err

        return model_id, temp_dir, final_dir

    raise DetectionModelError("Unable to allocate a model directory.", status_code=500)


def _resolve_license(metadata: DetectionModelMetadata | None) -> str:
    if metadata is not None and metadata.license:
        license_id = metadata.license.strip()

        if not license_id or any(ord(char) < 32 for char in license_id):
            raise DetectionModelError("Invalid license identifier.")

        return license_id

    if metadata is not None and metadata.preset == YOLO26N_PRESET:
        return "AGPL-3.0"

    return "unspecified"


def _build_metadata(
    *,
    model_id: str,
    original_filename: str,
    model_file: str,
    bin_file: str | None,
    labelmap_file: str | None,
    labelmap_original_filename: str | None,
    size: int,
    total_size: int,
    sha256: str,
    bin_sha256: str | None,
    source: str,
    url: str | None,
    resolved_url: str | None,
    labelmap_url: str | None,
    license_id: str,
    inspection: ModelInspection,
    labelmap_class_count: int | None,
    preset: str | None,
) -> dict[str, Any]:
    return {
        "model_id": model_id,
        "original_filename": original_filename,
        "model_file": model_file,
        "bin_file": bin_file,
        "labelmap_file": labelmap_file,
        "labelmap_original_filename": labelmap_original_filename,
        "size": size,
        "total_size": total_size,
        "sha256": sha256,
        "bin_sha256": bin_sha256,
        "source": source,
        "url": url,
        "resolved_url": resolved_url,
        "labelmap_url": labelmap_url,
        "imported_at": datetime.now(UTC).isoformat(),
        "license": license_id,
        "format": inspection.format,
        "input_shape": list(inspection.input_shape),
        "output_shapes": [list(shape) for shape in inspection.output_shapes],
        "input_layout": inspection.input_layout.value,
        "input_pixel_format": inspection.input_pixel_format.value,
        "input_dtype": inspection.input_dtype.value,
        "model_type": inspection.model_type.value,
        "class_count": inspection.class_count,
        "labelmap_class_count": labelmap_class_count,
        "preset": preset,
    }


def _publish_import(
    temp_dir: str,
    final_dir: str,
    metadata: dict[str, Any],
) -> None:
    _write_metadata(os.path.join(temp_dir, METADATA_FILE), metadata)

    try:
        os.replace(temp_dir, final_dir)
    except OSError as err:
        raise DetectionModelError(
            "Unable to publish the imported model.", status_code=500
        ) from err


def import_uploaded_model(
    model: UploadFile,
    model_bin: UploadFile | None,
    labelmap: UploadFile | None,
    metadata: DetectionModelMetadata | None,
) -> dict[str, Any]:
    """Validate uploads and store them as an atomic model asset."""
    original_filename = _validated_upload_name(model.filename, MODEL_EXTENSIONS)
    model_format = _model_format_for_name(original_filename)
    bin_filename: str | None = None
    labelmap_filename: str | None = None

    if model_format == "openvino":
        if model_bin is None:
            raise DetectionModelError(
                "OpenVINO imports require both the .xml file and its matching "
                ".bin file."
            )

        bin_filename = _validated_upload_name(model_bin.filename, {BIN_EXTENSION})

        if os.path.splitext(original_filename)[0] != os.path.splitext(bin_filename)[0]:
            raise DetectionModelError(
                "The OpenVINO .xml and .bin files must share the same name."
            )
    elif model_bin is not None:
        raise DetectionModelError(
            "A .bin companion is only valid for an OpenVINO .xml model."
        )

    if labelmap is not None:
        labelmap_filename = _validated_upload_name(
            labelmap.filename, LABELMAP_EXTENSIONS
        )

    model_id, temp_dir, final_dir = _create_temp_import_dir()
    model_file = "model.onnx" if model_format == "onnx" else "model.xml"
    bin_file = "model.bin" if model_format == "openvino" else None

    try:
        primary_path = os.path.join(temp_dir, model_file)
        size = _copy_upload(model, primary_path, MAX_MODEL_FILE_BYTES)
        total_size = size
        bin_sha256 = None

        if model_bin is not None and bin_file is not None:
            bin_path = os.path.join(temp_dir, bin_file)
            bin_size = _copy_upload(model_bin, bin_path, MAX_MODEL_FILE_BYTES)
            total_size += bin_size
            bin_sha256 = _sha256_file(bin_path)

        if total_size > MAX_TOTAL_IMPORT_BYTES:
            raise DetectionModelError(
                "The imported model files exceed the maximum total size of "
                f"{MAX_TOTAL_IMPORT_BYTES} bytes."
            )

        labelmap_text = None

        if labelmap is not None:
            labelmap_path = os.path.join(temp_dir, LABELMAP_FILE)
            _copy_upload(labelmap, labelmap_path, MAX_LABELMAP_FILE_BYTES)
            labelmap_text = _read_labelmap(labelmap_path)

        inspection = inspect_model(primary_path, model_format, metadata)
        labelmap_class_count = validate_labelmap(
            inspection,
            expected_classes=metadata.expected_classes if metadata else None,
            labelmap_text=labelmap_text,
        )

        metadata_doc = _build_metadata(
            model_id=model_id,
            original_filename=original_filename,
            model_file=model_file,
            bin_file=bin_file,
            labelmap_file=LABELMAP_FILE if labelmap is not None else None,
            labelmap_original_filename=labelmap_filename,
            size=size,
            total_size=total_size,
            sha256=_sha256_file(primary_path),
            bin_sha256=bin_sha256,
            source="upload",
            url=None,
            resolved_url=None,
            labelmap_url=None,
            license_id=_resolve_license(metadata),
            inspection=inspection,
            labelmap_class_count=labelmap_class_count,
            preset=metadata.preset if metadata else None,
        )
        _publish_import(temp_dir, final_dir, metadata_doc)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    logger.info(
        "Imported detection model %s (%s, %d bytes)",
        model_id,
        model_format,
        size,
    )
    return metadata_doc


def _validate_external_url(url: str) -> None:
    """Reject URLs that are not HTTPS or resolve to non-public addresses."""
    if not url or not url.strip():
        raise DetectionModelError("A model URL is required.")

    parsed = urlsplit(url)

    if parsed.scheme.lower() != "https":
        raise DetectionModelError("Only HTTPS model URLs are allowed.")

    if parsed.username is not None or parsed.password is not None:
        raise DetectionModelError("Model URLs must not contain embedded credentials.")

    host = parsed.hostname

    if not host:
        raise DetectionModelError("The model URL must include a host.")

    try:
        parsed_port = parsed.port
    except ValueError as err:
        raise DetectionModelError("The model URL has an invalid port.") from err

    port = 443 if parsed_port is None else parsed_port

    if port == 0:
        raise DetectionModelError("The model URL has an invalid port.")

    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as err:
        raise DetectionModelError("Unable to resolve the model URL host.") from err

    if not addresses:
        raise DetectionModelError("Unable to resolve the model URL host.")

    for _family, _type, _proto, _canonname, sockaddr in addresses:
        address_text = str(sockaddr[0]).split("%", maxsplit=1)[0]

        try:
            address = ipaddress.ip_address(address_text)
        except ValueError as err:
            raise DetectionModelError(
                "The model URL host resolved to an invalid address."
            ) from err

        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped

        if address.is_loopback:
            kind = "loopback"
        elif address.is_link_local:
            kind = "link-local"
        elif address.is_reserved or address.is_unspecified:
            kind = "reserved"
        elif address.is_private:
            kind = "private"
        elif address.is_multicast or not address.is_global:
            kind = "non-public"
        else:
            continue

        raise DetectionModelError(
            f"The model URL is not allowed because it resolves to a {kind} address."
        )


def _download_to_path(
    url: str,
    destination: str,
    *,
    max_bytes: int,
    session: requests.Session | None = None,
) -> str:
    """Download a URL to disk, validating every redirect hop.

    Returns the final URL after redirects.
    """
    owns_session = session is None
    active_session = session or requests.Session()

    if owns_session:
        # Proxy environment variables can resolve the host outside of the
        # address checks above, so model imports never use them.
        active_session.trust_env = False

    current_url = url

    try:
        for redirect_count in range(MAX_REDIRECTS + 1):
            _validate_external_url(current_url)

            try:
                response = active_session.get(
                    current_url,
                    stream=True,
                    allow_redirects=False,
                    timeout=URL_TIMEOUT,
                )
            except requests.RequestException as err:
                raise DetectionModelError(
                    "Unable to download the model from the provided URL."
                ) from err

            with response:
                if response.status_code in REDIRECT_STATUSES:
                    if redirect_count >= MAX_REDIRECTS:
                        raise DetectionModelError(
                            "The model URL redirected too many times."
                        )

                    location = response.headers.get("location")

                    if not location:
                        raise DetectionModelError(
                            "The model URL redirected without a location."
                        )

                    current_url = urljoin(current_url, location)
                    continue

                if response.status_code != 200:
                    raise DetectionModelError(
                        "The model URL returned HTTP "
                        f"{response.status_code} instead of a file."
                    )

                content_length = response.headers.get("content-length")

                if content_length is not None:
                    try:
                        announced = int(content_length)
                    except ValueError:
                        announced = None

                    if announced is not None and announced > max_bytes:
                        raise DetectionModelError(
                            "The model URL returned a file larger than the "
                            f"allowed maximum of {max_bytes} bytes."
                        )

                total = 0

                try:
                    with open(destination, "wb") as output:
                        for chunk in response.iter_content(
                            chunk_size=DOWNLOAD_CHUNK_SIZE
                        ):
                            if not chunk:
                                continue

                            total += len(chunk)

                            if total > max_bytes:
                                raise DetectionModelError(
                                    "The model URL returned a file larger than "
                                    f"the allowed maximum of {max_bytes} bytes."
                                )

                            output.write(chunk)
                except DetectionModelError:
                    raise
                except (OSError, requests.RequestException) as err:
                    raise DetectionModelError(
                        "Unable to download the model from the provided URL."
                    ) from err

                if total == 0:
                    raise DetectionModelError("The model URL returned an empty file.")

                return current_url

        raise DetectionModelError("The model URL redirected too many times.")
    except Exception:
        try:
            if os.path.exists(destination):
                os.unlink(destination)
        except OSError:
            pass
        raise
    finally:
        if owns_session:
            active_session.close()


def import_url_model(body: DetectionModelUrlImportBody) -> dict[str, Any]:
    """Download a model from HTTPS and store it as an atomic model asset."""
    original_filename = _validated_upload_name(
        body.model_filename or _filename_from_url(body.url),
        MODEL_EXTENSIONS,
    )
    model_format = _model_format_for_name(original_filename)
    bin_filename: str | None = None
    labelmap_filename: str | None = None

    if model_format == "openvino":
        if not body.model_bin_url:
            raise DetectionModelError(
                "OpenVINO imports require both a .xml URL and a .bin URL."
            )

        bin_filename = _validated_upload_name(
            _filename_from_url(body.model_bin_url), {BIN_EXTENSION}
        )

        if os.path.splitext(original_filename)[0] != os.path.splitext(bin_filename)[0]:
            raise DetectionModelError(
                "The OpenVINO .xml and .bin files must share the same name."
            )
    elif body.model_bin_url:
        raise DetectionModelError(
            "A .bin companion URL is only valid for an OpenVINO .xml model."
        )

    if body.labelmap_url:
        labelmap_filename = _validated_upload_name(
            body.labelmap_filename or _filename_from_url(body.labelmap_url),
            LABELMAP_EXTENSIONS,
        )

    model_id, temp_dir, final_dir = _create_temp_import_dir()
    model_file = "model.onnx" if model_format == "onnx" else "model.xml"
    bin_file = "model.bin" if model_format == "openvino" else None

    try:
        primary_path = os.path.join(temp_dir, model_file)
        resolved_url = _download_to_path(
            body.url,
            primary_path,
            max_bytes=MAX_MODEL_FILE_BYTES,
        )
        size = os.path.getsize(primary_path)
        total_size = size
        bin_sha256 = None

        if body.model_bin_url and bin_file is not None:
            bin_path = os.path.join(temp_dir, bin_file)
            _download_to_path(
                body.model_bin_url,
                bin_path,
                max_bytes=MAX_MODEL_FILE_BYTES,
            )
            total_size += os.path.getsize(bin_path)
            bin_sha256 = _sha256_file(bin_path)

        if total_size > MAX_TOTAL_IMPORT_BYTES:
            raise DetectionModelError(
                "The imported model files exceed the maximum total size of "
                f"{MAX_TOTAL_IMPORT_BYTES} bytes."
            )

        labelmap_text = None

        if body.labelmap_url:
            labelmap_path = os.path.join(temp_dir, LABELMAP_FILE)
            _download_to_path(
                body.labelmap_url,
                labelmap_path,
                max_bytes=MAX_LABELMAP_FILE_BYTES,
            )
            labelmap_text = _read_labelmap(labelmap_path)

        inspection = inspect_model(primary_path, model_format, body.metadata)
        labelmap_class_count = validate_labelmap(
            inspection,
            expected_classes=body.metadata.expected_classes if body.metadata else None,
            labelmap_text=labelmap_text,
        )

        metadata_doc = _build_metadata(
            model_id=model_id,
            original_filename=original_filename,
            model_file=model_file,
            bin_file=bin_file,
            labelmap_file=LABELMAP_FILE if body.labelmap_url else None,
            labelmap_original_filename=labelmap_filename,
            size=size,
            total_size=total_size,
            sha256=_sha256_file(primary_path),
            bin_sha256=bin_sha256,
            source="url",
            url=body.url,
            resolved_url=resolved_url,
            labelmap_url=body.labelmap_url,
            license_id=_resolve_license(body.metadata),
            inspection=inspection,
            labelmap_class_count=labelmap_class_count,
            preset=body.metadata.preset if body.metadata else None,
        )
        _publish_import(temp_dir, final_dir, metadata_doc)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    logger.info(
        "Imported detection model %s from URL (%s, %d bytes)",
        model_id,
        model_format,
        size,
    )
    return metadata_doc


def _read_imported_metadata(asset_dir: str) -> dict[str, Any] | None:
    metadata_path = os.path.join(asset_dir, METADATA_FILE)

    try:
        with open(metadata_path, encoding="utf-8") as metadata_file:
            metadata = json.load(metadata_file)
    except (OSError, ValueError):
        return None

    if not isinstance(metadata, dict):
        return None

    return metadata


def _asset_dir_for_id(model_id: str) -> str | None:
    if not MODEL_ID_PATTERN.fullmatch(model_id):
        return None

    return safe_join(imported_root(), model_id)


def _model_references_asset(model: Any, asset_dir: str) -> bool:
    asset_root = os.path.realpath(asset_dir)

    for candidate in (
        getattr(model, "path", None),
        getattr(model, "labelmap_path", None),
    ):
        if not candidate or str(candidate).startswith("plus://"):
            continue

        if is_contained_in(os.path.realpath(candidate), asset_root):
            return True

    return False


def _config_references(config: Any, asset_dir: str) -> tuple[list[str], list[str]]:
    """Return configured scenes and cameras that reference an asset."""
    configured_scenes: list[str] = []
    all_scenes: set[str] = set()

    for model in getattr(config, "models", []) or []:
        all_scenes.add(model.scene)

        if _model_references_asset(model, asset_dir):
            configured_scenes.append(model.scene)

    if not configured_scenes:
        return [], []

    referenced_cameras: list[str] = []
    scene_set = set(configured_scenes)

    for camera_name, camera in (getattr(config, "cameras", {}) or {}).items():
        detect = getattr(camera, "detect", None)
        selected_scene = getattr(detect, "scene", DEFAULT_SCENE) or DEFAULT_SCENE

        if selected_scene in scene_set:
            referenced_cameras.append(camera_name)
        elif DEFAULT_SCENE in scene_set and selected_scene not in all_scenes:
            # Cameras with an unknown scene fall back to the default model.
            referenced_cameras.append(camera_name)

    return configured_scenes, referenced_cameras


def _asset_file_path(asset_dir: str, filename: Any) -> str | None:
    if not isinstance(filename, str) or not filename:
        return None

    return safe_join(asset_dir, filename)


# Optimization states ranked so a model that runs on several detector processes
# shows the state an administrator has to act on. An unknown state is not
# ranked: it never wins over a status a detector actually reported.
_OPTIMIZATION_STATE_ORDER = {
    "optimizing": 4,
    "failed": 3,
    "optimized": 2,
    "not_optimized": 1,
}


def _detector_stats(request: Request) -> dict[str, Any]:
    """The detector entries of the latest stats snapshot, or an empty mapping."""
    emitter = getattr(request.app, "stats_emitter", None)

    if emitter is None:
        return {}

    try:
        latest = emitter.get_latest_stats()
    except (AttributeError, OSError, TypeError, ValueError):
        logger.debug("Unable to read the latest detector stats", exc_info=True)
        return {}

    detectors = latest.get("detectors") if isinstance(latest, dict) else None
    return detectors if isinstance(detectors, dict) else {}


def _scene_detector_names(config: Any) -> dict[str, list[str]]:
    """Detector process names per scene, matching the names stats reports."""
    devices_by_scene: list[tuple[str, list[Any]]] = []

    for model in getattr(config, "models", []) or []:
        try:
            specs = list(config.devices_for_model(model))
        except (AttributeError, KeyError, TypeError):
            # a model that was never parsed has no devices to name
            specs = []

        devices_by_scene.append((str(getattr(model, "scene", "")), specs))

    names = runner_names([spec for _scene, specs in devices_by_scene for spec in specs])
    by_scene: dict[str, list[str]] = {}
    cursor = 0

    for scene, specs in devices_by_scene:
        by_scene.setdefault(scene, []).extend(names[cursor : cursor + len(specs)])
        cursor += len(specs)

    return by_scene


def _aggregate_optimization(per_detector: dict[str, Any]) -> dict[str, Any]:
    """One optimization status for a model that may run on several processes."""
    if not per_detector:
        return unknown_optimization()

    ranked = sorted(
        per_detector.items(),
        key=lambda item: _OPTIMIZATION_STATE_ORDER.get(str(item[1].get("state")), 0),
        reverse=True,
    )
    representative = dict(ranked[0][1])
    representative["detectors"] = {
        name: dict(entry) for name, entry in per_detector.items()
    }
    return representative


def _optimization_for_scenes(
    config: Any,
    detectors: dict[str, Any],
    scenes: Sequence[str],
) -> dict[str, Any]:
    """The optimization status the detectors of these scenes reported."""
    names_by_scene = _scene_detector_names(config)
    per_detector: dict[str, Any] = {}

    for scene in scenes:
        for name in names_by_scene.get(str(scene), []):
            entry = detectors.get(name)

            if not isinstance(entry, dict):
                continue

            optimization = entry.get("optimization")

            if isinstance(optimization, dict):
                per_detector[name] = optimization

    return _aggregate_optimization(per_detector)


TRAINED_SOURCE = "trained"
IMPORTED_ORIGIN = "imported"
TRAINED_ORIGIN = "trained"
UNDECLARED_LICENSE = "unspecified"


def _training_entry(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Return the training provenance of an asset, unknown values included."""
    training = metadata.get("training")
    training = training if isinstance(training, Mapping) else {}
    base_model = training.get("base_model")
    base_model = base_model if isinstance(base_model, Mapping) else {}

    def text(value: Any) -> str | None:
        return value if isinstance(value, str) and value else None

    return {
        "job_id": text(training.get("job_id")),
        "base_model": text(base_model.get("name")) or text(base_model.get("id")),
        "base_model_id": text(base_model.get("id")),
        "dataset_id": text(training.get("dataset_id")),
        "dataset_version": text(training.get("version_name"))
        or text(training.get("version_id")),
        "version_id": text(training.get("version_id")),
        "artifact_digest": text(training.get("artifact_digest")),
        "evaluation_report_id": text(training.get("evaluation_report_id")),
        "published_at": text(training.get("published_at")),
        "published_by": text(training.get("published_by")),
    }


def _asset_entry(
    asset_dir: str,
    metadata: dict[str, Any],
    config: Any,
    detectors: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry = dict(metadata)
    model_path = _asset_file_path(asset_dir, metadata.get("model_file"))
    bin_path = _asset_file_path(asset_dir, metadata.get("bin_file"))
    labelmap_path = _asset_file_path(asset_dir, metadata.get("labelmap_file"))
    configured_scenes, referenced_cameras = _config_references(config, asset_dir)

    entry["path"] = model_path
    entry["bin_path"] = bin_path
    entry["labelmap_path"] = labelmap_path
    entry["exists"] = bool(model_path and os.path.isfile(model_path))
    entry["configured"] = bool(configured_scenes)
    entry["configured_scenes"] = configured_scenes
    entry["referenced_by"] = referenced_cameras
    entry["optimization"] = _optimization_for_scenes(
        config, detectors or {}, configured_scenes
    )
    entry["origin"] = (
        TRAINED_ORIGIN if metadata.get("source") == TRAINED_SOURCE else IMPORTED_ORIGIN
    )

    if entry["origin"] == TRAINED_ORIGIN:
        entry["training"] = _training_entry(metadata)

    return entry


def list_imported_models(
    config: Any, detectors: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """List imported assets, newest first, with their configuration references."""
    root = imported_root()

    if not os.path.isdir(root):
        return []

    entries: list[dict[str, Any]] = []

    try:
        names = os.listdir(root)
    except OSError:
        return []

    for name in names:
        if name.startswith(".") or not MODEL_ID_PATTERN.fullmatch(name):
            continue

        asset_dir = safe_join(root, name)

        if (
            asset_dir is None
            or not os.path.isdir(asset_dir)
            or os.path.islink(asset_dir)
        ):
            continue

        metadata = _read_imported_metadata(asset_dir)

        if metadata is None or metadata.get("model_id") != name:
            logger.warning("Ignoring an unreadable detection model asset: %s", name)
            continue

        entries.append(_asset_entry(asset_dir, metadata, config, detectors))

    entries.sort(key=lambda entry: str(entry.get("imported_at", "")), reverse=True)
    return entries


def _imported_metadata(model_id: str, config: Any) -> tuple[str, dict[str, Any]]:
    asset_dir = _asset_dir_for_id(model_id)

    if asset_dir is None:
        raise DetectionModelError("Invalid model id.")

    if os.path.islink(asset_dir):
        raise DetectionModelError("Invalid model id.")

    metadata = _read_imported_metadata(asset_dir)

    if metadata is None:
        raise DetectionModelNotFound(f"Imported model '{model_id}' was not found.")

    if metadata.get("model_id") != model_id:
        raise DetectionModelNotFound(f"Imported model '{model_id}' was not found.")

    return asset_dir, metadata


def _error_response(error: DetectionModelError) -> JSONResponse:
    content: dict[str, Any] = {"success": False, "message": str(error)}
    content.update(error.details)
    return JSONResponse(content=content, status_code=error.status_code)


@router.get(
    "/models",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List imported detection models",
    description="""Returns the detection models imported through the model manager.
    Each entry includes its recorded metadata, absolute paths, whether the
    current configuration or a camera references it, and the hardware
    optimization status its detectors reported. The optimization status is the
    explicit unknown state until a detector reports one.""",
)
def get_models(request: Request):
    return JSONResponse(
        content=list_imported_models(
            request.app.frigate_config, _detector_stats(request)
        ),
        status_code=200,
    )


@router.post(
    "/models/import/upload",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Import a detection model by upload",
    description="""Uploads and validates an ONNX model or an OpenVINO IR pair
    (.xml and .bin) with an optional labelmap. Files are written to a temporary
    directory and published atomically after validation.""",
)
def import_model_upload(
    request: Request,
    model: UploadFile = File(..., description="ONNX model or OpenVINO .xml"),
    model_bin: UploadFile | None = File(
        default=None, description="OpenVINO .bin companion"
    ),
    labelmap: UploadFile | None = File(
        default=None, description="Optional labelmap .txt"
    ),
    metadata: str | None = Form(
        default=None, description="Optional JSON metadata object"
    ),
    model_type: str | None = Form(default=None),
    preset: str | None = Form(default=None),
    license: str | None = Form(default=None),
    input_layout: str | None = Form(default=None),
    input_pixel_format: str | None = Form(default=None),
    input_dtype: str | None = Form(default=None),
    expected_classes: int | None = Form(default=None),
):
    try:
        metadata_data: dict[str, Any] = {}

        if metadata:
            try:
                parsed_metadata = json.loads(metadata)
            except ValueError as err:
                raise DetectionModelError("Invalid model metadata JSON.") from err

            if not isinstance(parsed_metadata, dict):
                raise DetectionModelError("Invalid model metadata JSON.")

            metadata_data.update(parsed_metadata)

        overrides = {
            "model_type": model_type,
            "preset": preset,
            "license": license,
            "input_layout": input_layout,
            "input_pixel_format": input_pixel_format,
            "input_dtype": input_dtype,
            "expected_classes": expected_classes,
        }
        metadata_data.update(
            {
                key: value
                for key, value in overrides.items()
                if value is not None and value != ""
            }
        )

        try:
            import_metadata = DetectionModelMetadata.model_validate(metadata_data)
        except ValidationError as err:
            messages = "; ".join(
                detail.get("msg", "invalid value") for detail in err.errors()
            )
            raise DetectionModelError(f"Invalid model metadata: {messages}") from err

        imported = import_uploaded_model(model, model_bin, labelmap, import_metadata)
        asset_dir = _asset_dir_for_id(imported["model_id"])

        if asset_dir is None:
            raise DetectionModelError("Unable to read the imported model.")

        return JSONResponse(
            content={
                "success": True,
                "model": _asset_entry(asset_dir, imported, request.app.frigate_config),
            },
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error importing a detection model")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to import the detection model.",
            },
            status_code=500,
        )


@router.post(
    "/models/import/url",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Import a detection model from a URL",
    description="""Downloads an ONNX model or OpenVINO IR pair from an HTTPS
    URL and validates it before publishing it atomically. Only public HTTPS
    hosts are allowed, redirects are checked at every hop, and downloads are
    capped by size and timeout.""",
)
def import_model_url(request: Request, body: DetectionModelUrlImportBody):
    try:
        imported = import_url_model(body)
        asset_dir = _asset_dir_for_id(imported["model_id"])

        if asset_dir is None:
            raise DetectionModelError("Unable to read the imported model.")

        return JSONResponse(
            content={
                "success": True,
                "model": _asset_entry(asset_dir, imported, request.app.frigate_config),
            },
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error importing a detection model from a URL")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to import the detection model.",
            },
            status_code=500,
        )


@router.post(
    "/models/validate",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Validate an imported detection model",
    description="""Re-reads an imported model, compares its input and output
    shapes with the recorded metadata, and validates a submitted labelmap
    class count against the model.""",
)
def validate_model(request: Request, body: ValidateDetectionModelBody):
    try:
        asset_dir, stored = _imported_metadata(
            body.model_id, request.app.frigate_config
        )
        model_path = _asset_file_path(asset_dir, stored.get("model_file"))

        if model_path is None or not os.path.isfile(model_path):
            raise DetectionModelNotFound(
                f"Imported model '{body.model_id}' has no model file."
            )

        stored_model_type = stored.get("model_type")

        try:
            declared_model_type = body.model_type or (
                ModelTypeEnum(stored_model_type) if stored_model_type else None
            )
            declared_layout = (
                InputTensorEnum(stored["input_layout"])
                if stored.get("input_layout")
                else None
            )
            declared_pixel_format = (
                PixelFormatEnum(stored["input_pixel_format"])
                if stored.get("input_pixel_format")
                else None
            )
            declared_dtype = (
                InputDTypeEnum(stored["input_dtype"])
                if stored.get("input_dtype")
                else None
            )
        except ValueError as err:
            raise DetectionModelError(
                "The imported model metadata is invalid."
            ) from err

        try:
            metadata = DetectionModelMetadata(
                model_type=declared_model_type,
                preset=body.preset
                or (None if body.model_type is not None else stored.get("preset")),
                input_layout=declared_layout,
                input_pixel_format=declared_pixel_format,
                input_dtype=declared_dtype,
                expected_classes=body.expected_classes,
            )
        except ValidationError as err:
            raise DetectionModelError(
                "The imported model metadata is invalid."
            ) from err

        inspection = inspect_model(model_path, stored.get("format"), metadata)

        if list(inspection.input_shape) != stored.get("input_shape"):
            raise DetectionModelError(
                "The model input shape no longer matches its recorded metadata."
            )

        stored_outputs = stored.get("output_shapes")
        current_outputs = [list(shape) for shape in inspection.output_shapes]

        if stored_outputs is not None and current_outputs != stored_outputs:
            raise DetectionModelError(
                "The model output shapes no longer match its recorded metadata."
            )

        labelmap_text = body.labelmap_text
        labelmap_class_count = body.labelmap_class_count

        if labelmap_text is None and labelmap_class_count is None:
            labelmap_path = _asset_file_path(asset_dir, stored.get("labelmap_file"))

            if labelmap_path and os.path.isfile(labelmap_path):
                labelmap_text = _read_labelmap(labelmap_path)
            else:
                labelmap_class_count = stored.get("labelmap_class_count")

        actual_labelmap_count = validate_labelmap(
            inspection,
            expected_classes=body.expected_classes,
            labelmap_class_count=labelmap_class_count,
            labelmap_text=labelmap_text,
        )

        entry = _asset_entry(asset_dir, stored, request.app.frigate_config)

        return JSONResponse(
            content={
                "success": True,
                "model": entry,
                "validation": {
                    "format": inspection.format,
                    "input_shape": list(inspection.input_shape),
                    "output_shapes": [
                        list(shape) for shape in inspection.output_shapes
                    ],
                    "input_layout": inspection.input_layout.value,
                    "input_pixel_format": inspection.input_pixel_format.value,
                    "input_dtype": inspection.input_dtype.value,
                    "model_type": inspection.model_type.value,
                    "class_count": inspection.class_count,
                    "labelmap_class_count": actual_labelmap_count,
                },
            },
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error validating a detection model")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to validate the detection model.",
            },
            status_code=500,
        )


@router.delete(
    "/models/{model_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete an imported detection model",
    description="""Deletes an imported model asset after checking that no
    configured model or camera still references it. Frigate+ models and paths
    outside the imported model cache cannot be deleted through this API.""",
)
def delete_model(request: Request, model_id: str):
    try:
        config = request.app.frigate_config
        plus_ids = {
            model.plus_id
            for model in getattr(config, "models", []) or []
            if getattr(model, "plus_id", None)
        }

        if model_id in plus_ids:
            raise DetectionModelConflict(
                "myVision+ models cannot be deleted from the model manager."
            )

        asset_dir, metadata = _imported_metadata(model_id, config)
        configured_scenes, referenced_cameras = _config_references(config, asset_dir)

        if configured_scenes or referenced_cameras:
            raise DetectionModelConflict(
                "Model is in use and cannot be deleted. Reassign cameras to the "
                "default model first.",
                details={
                    "configured_scenes": configured_scenes,
                    "referenced_by": referenced_cameras,
                },
            )

        model_path = _asset_file_path(asset_dir, metadata.get("model_file"))

        try:
            shutil.rmtree(asset_dir)
        except OSError as err:
            logger.error("Unable to delete detection model %s: %s", model_id, err)
            return JSONResponse(
                content={
                    "success": False,
                    "message": "Unable to delete the model files.",
                },
                status_code=500,
            )

        removed_artifacts = _remove_model_artifacts(model_id, model_path)

        logger.info("Deleted imported detection model %s", model_id)
        return JSONResponse(
            content={"success": True, "removed_artifacts": removed_artifacts},
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error deleting a detection model")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to delete the detection model.",
            },
            status_code=500,
        )


# optimized artifacts


def _artifact_store() -> ArtifactStore:
    """The optimized artifact store of the current model cache directory."""
    return ArtifactStore(root=os.path.join(MODEL_CACHE_DIR, OPTIMIZED_SUBDIR))


def _remove_model_artifacts(model_id: str, model_path: str | None) -> list[str]:
    """Delete every optimized artifact that was built from an imported model."""
    try:
        return _artifact_store().remove_for_source(
            model_id=model_id,
            source_path=os.path.abspath(model_path) if model_path else None,
        )
    except OSError:
        logger.exception("Unable to delete optimized artifacts of model %s", model_id)
        return []


def _artifact_staging_dir() -> str:
    """A private directory inside the model cache a registration writes to."""
    root = os.path.join(MODEL_CACHE_DIR, OPTIMIZED_SUBDIR, STAGING_SUBDIR)

    try:
        os.makedirs(root, exist_ok=True)
        return tempfile.mkdtemp(prefix="register-", dir=root)
    except OSError as err:
        raise DetectionModelError(
            "Unable to create a staging directory for the artifact.",
            status_code=500,
        ) from err


def _resolve_artifact_path(path: str) -> str:
    """Resolve an administrator supplied artifact path inside the model cache.

    The path is rejected before anything is read when it names a relative
    component, and after resolving symbolic links when it leaves the model
    cache or points at an imported original model.
    """
    if not path or "\x00" in path:
        raise DetectionModelError("Invalid artifact path.")

    if not os.path.isabs(path):
        raise DetectionModelError("The artifact path must be absolute.")

    if ".." in path.replace("\\", "/").split("/"):
        raise DetectionModelError("The artifact path must not contain '..'.")

    resolved = os.path.realpath(path)

    if not is_contained_in(resolved, os.path.realpath(MODEL_CACHE_DIR)):
        raise DetectionModelError(
            "The artifact path must be inside the model cache directory."
        )

    if is_contained_in(resolved, os.path.realpath(imported_root())):
        raise DetectionModelError(
            "An optimized artifact must not be an imported original model."
        )

    if not os.path.isfile(resolved):
        raise DetectionModelNotFound("The artifact file does not exist.")

    return resolved


def _validate_artifact_extension(name: str, capability: BackendCapability) -> None:
    """Reject a file whose extension is not the artifact extension of a backend."""
    extension = os.path.splitext(name)[1].lower()

    if extension != capability.artifact_extension.lower():
        raise DetectionModelError(
            f"A {capability.label} artifact must be a "
            f"{capability.artifact_extension} file."
        )


def _needs_bin(name: str) -> bool:
    """Whether an artifact file is an OpenVINO IR .xml that needs its .bin."""
    return os.path.splitext(name)[1].lower() == ".xml"


def _stage_artifact_source(
    body: DetectionModelArtifactBody,
    capability: BackendCapability,
    staging_dir: str,
) -> str:
    """Copy or download an artifact into a staging directory and return its path."""
    if body.path is not None:
        if body.url is not None:
            raise DetectionModelError("Provide exactly one of path or url.")

        source = _resolve_artifact_path(body.path)
        name = os.path.basename(source)
        _validate_artifact_extension(name, capability)
        staged = os.path.join(staging_dir, name)

        try:
            shutil.copyfile(source, staged)
        except OSError as err:
            raise DetectionModelError("Unable to read the artifact file.") from err

        if _needs_bin(name):
            companion = _resolve_artifact_path(
                body.companion_path or f"{os.path.splitext(source)[0]}{BIN_EXTENSION}"
            )

            try:
                shutil.copyfile(
                    companion,
                    os.path.join(
                        staging_dir, f"{os.path.splitext(name)[0]}{BIN_EXTENSION}"
                    ),
                )
            except OSError as err:
                raise DetectionModelError(
                    "Unable to read the .bin companion of the artifact."
                ) from err

        return staged

    if body.url is None:
        raise DetectionModelError("Provide exactly one of path or url.")

    _validate_external_url(body.url)
    name = _validated_upload_name(
        body.filename or _filename_from_url(body.url),
        {capability.artifact_extension},
    )
    _validate_artifact_extension(name, capability)
    staged = os.path.join(staging_dir, name)
    _download_to_path(body.url, staged, max_bytes=MAX_MODEL_FILE_BYTES)

    if _needs_bin(name):
        if not body.companion_url:
            raise DetectionModelError(
                "An OpenVINO IR artifact needs the URL of its .bin companion."
            )

        _validate_external_url(body.companion_url)
        _download_to_path(
            body.companion_url,
            os.path.join(staging_dir, f"{os.path.splitext(name)[0]}{BIN_EXTENSION}"),
            max_bytes=MAX_MODEL_FILE_BYTES,
        )

    return staged


def _validate_artifact(
    asset_dir: str,
    stored: dict[str, Any],
    artifact_path: str,
) -> ModelInspection:
    """Validate a staged artifact with the rules a model import goes through."""
    extension = os.path.splitext(artifact_path)[1].lower()
    model_format = {".onnx": "onnx", ".xml": "openvino"}.get(extension)

    if model_format is None:
        raise DetectionModelError(
            f"The import validation cannot read {extension} artifacts, so this "
            "artifact cannot be registered."
        )

    try:
        metadata = DetectionModelMetadata(
            model_type=(
                ModelTypeEnum(stored["model_type"])
                if stored.get("model_type")
                else None
            ),
            preset=stored.get("preset"),
            input_layout=(
                InputTensorEnum(stored["input_layout"])
                if stored.get("input_layout")
                else None
            ),
            input_pixel_format=(
                PixelFormatEnum(stored["input_pixel_format"])
                if stored.get("input_pixel_format")
                else None
            ),
            input_dtype=(
                InputDTypeEnum(stored["input_dtype"])
                if stored.get("input_dtype")
                else None
            ),
            expected_classes=stored.get("class_count"),
        )
    except (ValidationError, ValueError) as err:
        raise DetectionModelError("The imported model metadata is invalid.") from err

    try:
        inspection = inspect_model(artifact_path, model_format, metadata)
    except DetectionModelError:
        raise
    except Exception as err:
        raise DetectionModelError(f"The artifact could not be read: {err}") from err

    if list(inspection.input_shape) != stored.get("input_shape"):
        raise DetectionModelError(
            "The artifact input shape does not match the original model."
        )

    stored_outputs = stored.get("output_shapes")
    current_outputs = [list(shape) for shape in inspection.output_shapes]

    if stored_outputs is not None and current_outputs != stored_outputs:
        raise DetectionModelError(
            "The artifact output shapes do not match the original model."
        )

    labelmap_path = _asset_file_path(asset_dir, stored.get("labelmap_file"))
    labelmap_text = (
        _read_labelmap(labelmap_path)
        if labelmap_path and os.path.isfile(labelmap_path)
        else None
    )

    validate_labelmap(
        inspection,
        expected_classes=stored.get("class_count"),
        labelmap_class_count=(
            None if labelmap_text is not None else stored.get("labelmap_class_count")
        ),
        labelmap_text=labelmap_text,
    )

    return inspection


def _scene_model(config: Any, scene: str) -> Any:
    """The configured model of a scene."""
    for model in getattr(config, "models", []) or []:
        if str(getattr(model, "scene", "")) == scene:
            return model

    raise DetectionModelNotFound(f"Unknown detection model scene '{scene}'.")


def _imported_model_id(path: str) -> str | None:
    """The id of the imported asset a model file belongs to, if it is one."""
    try:
        relative = os.path.relpath(
            os.path.realpath(path), os.path.realpath(imported_root())
        )
    except (OSError, ValueError):
        return None

    parts = relative.split(os.sep)

    if len(parts) < 2 or parts[0] in (".", ".."):
        return None

    return parts[0] if MODEL_ID_PATTERN.fullmatch(parts[0]) else None


def _adaptation_request(
    config: Any,
    model: Any,
    model_path: str,
    model_id: str | None,
) -> AdaptationRequest:
    """What the adaptation layer needs to export or adopt an artifact."""
    return AdaptationRequest(
        model_path=model_path,
        input_params=ModelInputParams.from_model_config(model),
        model_type=getattr(model, "model_type", None),
        device=None,
        model_id=model_id,
        auto_optimize=auto_optimize_enabled(config),
        refresh_probes=True,
    )


def _adaptation_chain() -> AdaptationChain:
    """A chain for an administrator triggered export or registration.

    An export runs inside the API request, so it gets the budget the detector
    load path gives an export: an artifact that cannot be exported within that
    time would never be adopted by a detector anyway.
    """
    return AdaptationChain(export_timeout=DETECTOR_EXPORT_TIMEOUT_SECONDS)


def _optimization_error(
    scene: str,
    status: OptimizationStatus,
    model_id: str | None = None,
) -> DetectionModelError:
    """The error of a request that published no artifact, carrying its status.

    An artifact that was proved not equivalent to the original model is
    rejected as unprocessable. Every other outcome that published nothing is a
    conflict with the state of this host, such as a disabled switch or a
    backend that is not available.
    """
    verification = status.verification or {}
    rejected = (
        status.state is OptimizationState.failed
        and verification.get("completed") is True
        and verification.get("passed") is False
    )
    details: dict[str, Any] = {"scene": scene, "optimization": status.to_dict()}

    if model_id is not None:
        details["model_id"] = model_id

    return DetectionModelError(
        f"No optimized artifact was published: {status.reason}",
        status_code=422 if rejected else 409,
        details=details,
    )


@router.post(
    "/models/{scene}/artifacts",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Register an optimized artifact for a detection model",
    description="""Validates an optimized artifact with the same rules a model
    import goes through, proves it equivalent to the original model, and
    publishes it in the model cache so the next load of the scene reuses it.
    The artifact path must be inside the model cache directory and must not be
    an imported original model. Only formats the import validation can read are
    accepted, and an artifact that fails validation is never published.""",
)
def register_model_artifact(
    request: Request, scene: str, body: DetectionModelArtifactBody
):
    try:
        config = request.app.frigate_config
        model = _scene_model(config, scene)
        model_path = getattr(model, "path", None)
        model_id = _imported_model_id(str(model_path)) if model_path else None

        if not model_path or model_id is None:
            raise DetectionModelConflict(
                "Only imported models can have an optimized artifact registered."
            )

        if not os.path.isfile(str(model_path)):
            raise DetectionModelNotFound("The model file of this scene does not exist.")

        capability = capability_for(body.backend)

        if capability is None:
            raise DetectionModelError(f"Unknown backend '{body.backend}'.")

        if not capability.exportable:
            raise DetectionModelError(
                f"{capability.label} has no optimized artifact to register."
            )

        staging = _artifact_staging_dir()

        try:
            artifact_path = _stage_artifact_source(body, capability, staging)
            asset_dir, stored = _imported_metadata(model_id, config)
            _validate_artifact(asset_dir, stored, artifact_path)
            status = _adaptation_chain().adopt(
                _adaptation_request(config, model, str(model_path), model_id),
                capability,
                artifact_path,
                origin="path" if body.path is not None else "url",
            )

            if status.state is not OptimizationState.optimized:
                raise _optimization_error(scene, status, model_id)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        return JSONResponse(
            content={
                "success": True,
                "scene": scene,
                "model_id": model_id,
                "optimization": status.to_dict(),
            },
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error registering an optimized artifact")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to register the optimized artifact.",
            },
            status_code=500,
        )


@router.delete(
    "/models/{model_id}/artifacts",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete the optimized artifacts of an imported detection model",
    description="""Deletes every optimized artifact that was built from an
    imported model. A model that a configured scene or a camera still uses
    cannot have its artifacts deleted, and myVision+ models and ids outside the
    imported model cache are refused.""",
)
def delete_model_artifacts(request: Request, model_id: str):
    try:
        config = request.app.frigate_config
        plus_ids = {
            model.plus_id
            for model in getattr(config, "models", []) or []
            if getattr(model, "plus_id", None)
        }

        if model_id in plus_ids:
            raise DetectionModelConflict(
                "myVision+ models cannot be deleted from the model manager."
            )

        asset_dir, stored = _imported_metadata(model_id, config)
        configured_scenes, referenced_cameras = _config_references(config, asset_dir)

        if configured_scenes or referenced_cameras:
            raise DetectionModelConflict(
                "Model is in use and its optimized artifacts cannot be deleted. "
                "Reassign cameras to the default model first.",
                details={
                    "configured_scenes": configured_scenes,
                    "referenced_by": referenced_cameras,
                },
            )

        removed = _remove_model_artifacts(
            model_id, _asset_file_path(asset_dir, stored.get("model_file"))
        )

        logger.info(
            "Deleted %d optimized artifacts of detection model %s",
            len(removed),
            model_id,
        )
        return JSONResponse(
            content={"success": True, "removed": removed}, status_code=200
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error deleting optimized artifacts")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to delete the optimized artifacts.",
            },
            status_code=500,
        )


@router.post(
    "/models/{scene}/optimize",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Generate an optimized artifact for a detection model",
    description="""Exports and verifies an optimized artifact for the backend
    hardware adaptation selects for the scene. The export runs in the API
    process: it never submits an inference request to a detection queue, never
    changes a model's persisted state, and is refused while the model is
    stopped or stopping.""",
)
def optimize_detection_model(request: Request, scene: str):
    lifecycle = getattr(request.app, "model_lifecycle", None)

    if lifecycle is None:
        return JSONResponse(
            content={
                "success": False,
                "message": "Detection model lifecycle control is unavailable.",
            },
            status_code=503,
        )

    try:
        state = lifecycle.get_state(scene)
    except ModelLifecycleError as err:
        return _lifecycle_error_response(err)
    except Exception:
        logger.exception("Unexpected error reading the detection model state")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to change the detection model state.",
            },
            status_code=500,
        )

    if str(getattr(state, "value", state)) in ("stopped", "stopping"):
        return JSONResponse(
            content={
                "success": False,
                "message": "A stopped detection model is not optimized. Start the "
                "model first.",
            },
            status_code=409,
        )

    try:
        config = request.app.frigate_config
        model = _scene_model(config, scene)
        model_path = getattr(model, "path", None)

        if not model_path or not os.path.isfile(str(model_path)):
            raise DetectionModelNotFound("The model file of this scene does not exist.")

        try:
            specs = list(config.devices_for_model(model))
        except (AttributeError, KeyError, TypeError) as err:
            raise DetectionModelError(
                "The detection hardware of this scene could not be read."
            ) from err

        if not specs:
            raise DetectionModelError(
                "This scene has no detection hardware configured."
            )

        try:
            detector_config = build_detector_config(specs[0], model)
        except DeviceParseError as err:
            raise DetectionModelError(str(err)) from err

        chain = _adaptation_chain()
        adaptation_request = _adaptation_request(
            config, model, str(model_path), _imported_model_id(str(model_path))
        )

        if not detector_adapts(getattr(detector_config, "type", None)):
            status = chain.report_unadapted(detector_config)
        elif device_is_locked(getattr(detector_config, "device", None)):
            status = chain.report_locked_device(
                adaptation_request, getattr(detector_config, "device", None)
            )
        else:
            status = chain.generate(adaptation_request)

        if status.state is not OptimizationState.optimized:
            raise _optimization_error(scene, status)

        return JSONResponse(
            content={
                "success": True,
                "scene": scene,
                "optimization": status.to_dict(),
            },
            status_code=200,
        )
    except DetectionModelError as err:
        return _error_response(err)
    except Exception:
        logger.exception("Unexpected error generating an optimized artifact")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to generate the optimized artifact.",
            },
            status_code=500,
        )


def _lifecycle_error_response(error: ModelLifecycleError) -> JSONResponse:
    if isinstance(error, UnknownModelError):
        return JSONResponse(
            content={
                "success": False,
                "message": "Unknown detection model scene.",
            },
            status_code=error.status_code,
        )

    if isinstance(error, ModelStateConflictError):
        return JSONResponse(
            content={
                "success": False,
                "message": "Detection model is changing state. Try again shortly.",
            },
            status_code=error.status_code,
        )

    logger.exception("Detection model lifecycle request failed", exc_info=error)
    return JSONResponse(
        content={
            "success": False,
            "message": "Unable to change the detection model state.",
        },
        status_code=500,
    )


def _run_lifecycle_action(request: Request, scene: str, action: str):
    lifecycle = getattr(request.app, "model_lifecycle", None)

    if lifecycle is None:
        return JSONResponse(
            content={
                "success": False,
                "message": "Detection model lifecycle control is unavailable.",
            },
            status_code=503,
        )

    try:
        if action == "start":
            result = lifecycle.start_model(scene)
        else:
            result = lifecycle.stop_model(scene)
    except ModelLifecycleError as err:
        return _lifecycle_error_response(err)
    except Exception:
        logger.exception("Unexpected error changing detection model state")
        return JSONResponse(
            content={
                "success": False,
                "message": "Unable to change the detection model state.",
            },
            status_code=500,
        )

    return JSONResponse(content=result, status_code=200)


@router.post(
    "/models/{scene}/start",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Start a configured detection model",
    description="""Starts every detector process configured for the model
    scene. The request returns as soon as startup begins; poll the stats
    endpoint for the model state to change from starting to running.""",
)
def start_detection_model(request: Request, scene: str):
    return _run_lifecycle_action(request, scene, "start")


@router.post(
    "/models/{scene}/stop",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Stop a configured detection model",
    description="""Stops every detector process configured for the model scene
    and pauses target detection on cameras that use it. The stop is persisted
    across restarts until the model is started again.""",
)
def stop_detection_model(request: Request, scene: str):
    return _run_lifecycle_action(request, scene, "stop")


# training artifacts


def _copy_artifact_file(source: str, destination: str, max_bytes: int) -> int:
    """Copy one artifact file while enforcing the import size cap."""
    display_name = os.path.basename(destination)
    total = 0

    try:
        with open(source, "rb") as reader, open(destination, "wb") as writer:
            while True:
                chunk = reader.read(DOWNLOAD_CHUNK_SIZE)

                if not chunk:
                    break

                total += len(chunk)

                if total > max_bytes:
                    raise DetectionModelError(
                        f"File '{display_name}' exceeds the maximum allowed size "
                        f"of {max_bytes} bytes."
                    )

                writer.write(chunk)
    except DetectionModelError:
        raise
    except OSError as err:
        raise DetectionModelError("Unable to copy the training artifact file.") from err

    if total == 0:
        raise DetectionModelError(f"File '{display_name}' is empty.")

    return total


def _artifact_file_names(artifact: Mapping[str, Any]) -> tuple[str, str | None, str]:
    """Return the validated model, companion and labelmap names of an artifact."""
    model_file = _validated_upload_name(artifact.get("model_file"), MODEL_EXTENSIONS)
    labelmap_file = _validated_upload_name(
        artifact.get("labelmap_file"), LABELMAP_EXTENSIONS
    )
    bin_file = artifact.get("bin_file")
    bin_name = (
        _validated_upload_name(bin_file, {BIN_EXTENSION})
        if isinstance(bin_file, str)
        else None
    )

    if _model_format_for_name(model_file) == "openvino":
        if bin_name is None:
            raise DetectionModelError(
                "The training artifact is missing the .bin companion of its .xml model."
            )

        if os.path.splitext(bin_name)[0] != os.path.splitext(model_file)[0]:
            raise DetectionModelError(
                "The OpenVINO .xml and .bin files of the artifact must share the "
                "same name."
            )

    return model_file, bin_name, labelmap_file


def _base_model_license(base_model: Mapping[str, Any]) -> str:
    """Return the license recorded with the base model of a training job."""
    model_id = base_model.get("id")
    asset_dir = _asset_dir_for_id(model_id) if isinstance(model_id, str) else None

    if asset_dir is None:
        return UNDECLARED_LICENSE

    metadata = _read_imported_metadata(asset_dir)
    license_id = metadata.get("license") if metadata else None

    return (
        license_id if isinstance(license_id, str) and license_id else UNDECLARED_LICENSE
    )


def _published_model_id(job_id: str) -> str | None:
    """Return the id of the asset a training job was already published as."""
    root = imported_root()

    if not os.path.isdir(root):
        return None

    try:
        names = os.listdir(root)
    except OSError:
        return None

    for name in names:
        if not MODEL_ID_PATTERN.fullmatch(name):
            continue

        asset_dir = safe_join(root, name)

        if asset_dir is None or not os.path.isdir(asset_dir):
            continue

        metadata = _read_imported_metadata(asset_dir)

        if not isinstance(metadata, dict):
            continue

        training = metadata.get("training")

        if isinstance(training, dict) and training.get("job_id") == job_id:
            return name

    return None


def publish_training_artifact(
    job: Mapping[str, Any],
    evaluation: Mapping[str, Any],
    *,
    published_by: str | None = None,
) -> dict[str, Any]:
    """Publish the exported artifact of a training job as a model asset.

    The artifact goes through the same inspection, labelmap and post-processing
    compatibility checks as an uploaded model and is published with the same
    temporary directory and atomic replace. An artifact that fails a check
    leaves no file behind in the model cache.

    Args:
        job: The stored record of the training job
        evaluation: The evaluation report that accepts the artifact
        published_by: Name of the administrator who published the artifact

    Returns:
        The metadata of the published asset.

    Raises:
        DetectionModelError: If the artifact cannot be published.
    """
    # Imported lazily so the training package never imports the API at import time.
    from myVision.detection_training import storage as training_storage

    job_id = job.get("job_id")
    artifact = job.get("artifact")

    if not isinstance(job_id, str) or not job_id:
        raise DetectionModelError("The training job record is incomplete.")

    if job.get("state") != "completed" or not isinstance(artifact, Mapping):
        raise DetectionModelConflict(
            f"Training job '{job_id}' has no exported artifact to publish."
        )

    existing = _published_model_id(job_id)

    if existing is not None:
        raise DetectionModelConflict(
            f"Training job '{job_id}' was already published as model '{existing}'."
        )

    model_file, bin_file, labelmap_file = _artifact_file_names(artifact)
    model_format = _model_format_for_name(model_file)
    model_path = training_storage.artifact_file(job_id, model_file)
    labelmap_path = training_storage.artifact_file(job_id, labelmap_file)
    bin_path = (
        training_storage.artifact_file(job_id, bin_file)
        if bin_file is not None
        else None
    )

    for path in (model_path, labelmap_path, bin_path):
        if path is not None and (not os.path.isfile(path) or os.path.islink(path)):
            raise DetectionModelError("The training artifact is no longer complete.")

    digest = training_storage.artifact_digest(job_id, model_file)

    if digest != artifact.get("digest"):
        raise DetectionModelError(
            "The training artifact changed after it was exported, so it cannot be "
            "published."
        )

    if (
        evaluation.get("job_id") != job_id
        or evaluation.get("artifact_digest") != digest
    ):
        raise DetectionModelConflict(
            "The evaluation report does not match the artifact of training job "
            f"'{job_id}'. Run an evaluation of this artifact before publishing it."
        )

    model_id, temp_dir, final_dir = _create_temp_import_dir()

    try:
        published_model_path = os.path.join(temp_dir, model_file)
        size = _copy_artifact_file(
            model_path, published_model_path, MAX_MODEL_FILE_BYTES
        )
        total_size = size
        bin_sha256 = None

        if bin_file is not None and bin_path is not None:
            published_bin_path = os.path.join(temp_dir, bin_file)
            total_size += _copy_artifact_file(
                bin_path, published_bin_path, MAX_MODEL_FILE_BYTES
            )
            bin_sha256 = _sha256_file(published_bin_path)

        if total_size > MAX_TOTAL_IMPORT_BYTES:
            raise DetectionModelError(
                "The training artifact files exceed the maximum total size of "
                f"{MAX_TOTAL_IMPORT_BYTES} bytes."
            )

        published_labelmap_path = os.path.join(temp_dir, LABELMAP_FILE)
        _copy_artifact_file(
            labelmap_path, published_labelmap_path, MAX_LABELMAP_FILE_BYTES
        )
        labelmap_text = _read_labelmap(published_labelmap_path)

        inspection = inspect_model(published_model_path, model_format)
        labelmap_class_count = validate_labelmap(
            inspection, labelmap_text=labelmap_text
        )

        base_model = job.get("base_model")
        base_model = dict(base_model) if isinstance(base_model, Mapping) else {}
        params = job.get("params")

        metadata_doc = _build_metadata(
            model_id=model_id,
            original_filename=model_file,
            model_file=model_file,
            bin_file=bin_file,
            labelmap_file=LABELMAP_FILE,
            labelmap_original_filename=labelmap_file,
            size=size,
            total_size=total_size,
            sha256=_sha256_file(published_model_path),
            bin_sha256=bin_sha256,
            source=TRAINED_SOURCE,
            url=None,
            resolved_url=None,
            labelmap_url=None,
            license_id=_base_model_license(base_model),
            inspection=inspection,
            labelmap_class_count=labelmap_class_count,
            preset=None,
        )
        metadata_doc["training"] = {
            "job_id": job_id,
            "base_model": base_model,
            "dataset_id": job.get("dataset_id"),
            "version_id": job.get("version_id"),
            "version_name": job.get("version_name"),
            "params": dict(params) if isinstance(params, Mapping) else {},
            "artifact_digest": digest,
            "evaluation_report_id": evaluation.get("report_id"),
            "published_at": datetime.now(UTC).isoformat(),
            "published_by": published_by,
        }
        _publish_import(temp_dir, final_dir, metadata_doc)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    logger.info(
        "Published the artifact of training job %s as model %s", job_id, model_id
    )
    return metadata_doc


@router.post(
    "/models/training-artifacts/{job_id}/publish",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Publish the artifact of a detection training job",
    description="""Publishes the exported artifact of a finished training job as a
    model asset after the same validation an uploaded model goes through. The
    request must reference an evaluation report whose artifact digest matches
    the artifact. Publishing never replaces a running model.""",
)
def publish_trained_model(
    request: Request, job_id: str, body: DetectionModelPublishBody
):
    # Imported lazily to keep the model manager importable on its own.
    from myVision.api.detection_training import get_training_manager
    from myVision.detection_training.errors import TrainingError

    if not body.report_id:
        return JSONResponse(
            content={
                "success": False,
                "message": (
                    "An evaluation report is required before publishing. Run an "
                    "evaluation of this artifact first."
                ),
            },
            status_code=400,
        )

    try:
        manager = get_training_manager(request)
        job = manager.get(job_id).to_dict()

        if job.get("state") != "completed" or not job.get("artifact"):
            return JSONResponse(
                content={
                    "success": False,
                    "message": (
                        f"Training job '{job_id}' has no exported artifact to publish."
                    ),
                },
                status_code=409,
            )

        try:
            evaluation = manager.evaluation(job_id, body.report_id)
        except TrainingError as err:
            return JSONResponse(
                content={
                    "success": False,
                    "message": (
                        f"An evaluation report is required before publishing: {err}"
                    ),
                },
                status_code=err.status_code,
            )

        metadata = publish_training_artifact(
            job, evaluation, published_by=request.headers.get("remote-user")
        )
    except DetectionModelError as err:
        return _error_response(err)
    except TrainingError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=err.status_code,
        )

    asset_dir = os.path.join(imported_root(), metadata["model_id"])
    entry = _asset_entry(
        asset_dir, metadata, request.app.frigate_config, _detector_stats(request)
    )

    return JSONResponse(content={"success": True, "model": entry}, status_code=201)
