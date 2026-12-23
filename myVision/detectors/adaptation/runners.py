"""Runner construction for the backends the adaptation layer can load.

The adaptation layer only decides which backend runs a model and which file it
loads. The runners stay the existing classes, constructed the same way
``get_optimized_runner`` constructs them today, so inference and
post-processing are untouched.
"""

import logging
import os
from collections.abc import Callable
from typing import Any

from myVision.const import MODEL_CACHE_DIR
from myVision.detectors.adaptation.capabilities import BackendCapability
from myVision.util.model import get_ort_providers

logger = logging.getLogger(__name__)

# (capability, model path, model type, device) -> runner
RunnerFactory = Callable[[BackendCapability, str, "str | None", "str | None"], Any]


class UnsupportedBackendError(RuntimeError):
    """Raised when this build cannot construct a runner for a backend."""


def _build_rknn(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    from myVision.detectors.detection_runners import RKNNModelRunner

    return RKNNModelRunner(model_path)


def _build_ane(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    import onnxruntime as ort

    from myVision.detectors import detection_runners

    ane_devices = detection_runners.get_lighter_ane_devices()

    if not ane_devices:
        raise UnsupportedBackendError("the Neural Engine provider offers no device")

    sess_options = detection_runners.get_ort_session_options(model_type)
    sess_options = sess_options or ort.SessionOptions()
    sess_options.add_provider_for_devices(ane_devices, {})
    session = ort.InferenceSession(model_path, sess_options=sess_options)
    return detection_runners.ONNXModelRunner(session, model_type=model_type)


def _build_migraphx(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    import onnxruntime as ort

    from myVision.detectors import detection_runners

    migraphx_devices = detection_runners.get_migraphx_devices()

    if not migraphx_devices:
        raise UnsupportedBackendError("the MIGraphX provider offers no device")

    migraphx_cache_dir = os.path.join(MODEL_CACHE_DIR, "migraphx/ort")
    os.makedirs(migraphx_cache_dir, exist_ok=True)
    sess_options = detection_runners.get_ort_session_options(model_type)
    sess_options = sess_options or ort.SessionOptions()
    # only the first AMD GPU is used, matching detect_amd_gpu
    sess_options.add_provider_for_devices(
        migraphx_devices[:1], {"cache_dir": migraphx_cache_dir}
    )
    session = ort.InferenceSession(model_path, sess_options=sess_options)
    return detection_runners.ONNXModelRunner(session, model_type=model_type)


def _build_ort(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    import onnxruntime as ort

    from myVision.detectors import detection_runners

    force_cpu = capability.runner_device == "CPU"
    providers, options = get_ort_providers(
        force_cpu, device or capability.runner_device or "AUTO"
    )
    cpu_session = providers[0] == "CPUExecutionProvider"

    if (
        not force_cpu
        and detection_runners.CudaGraphRunner.is_model_supported(model_type)
        and providers[0] == "CUDAExecutionProvider"
    ):
        options[0] = {
            **options[0],
            "enable_cuda_graph": True,
        }
        return detection_runners.CudaGraphRunner(
            ort.InferenceSession(
                model_path,
                providers=providers,
                provider_options=options,
            ),
            options[0]["device_id"],
        )

    return detection_runners.ONNXModelRunner(
        ort.InferenceSession(
            model_path,
            sess_options=detection_runners.get_ort_session_options(
                model_type, cpu=cpu_session
            ),
            providers=providers,
            provider_options=options,
        ),
        model_type=model_type,
    )


def _build_openvino(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    from myVision.detectors.detection_runners import OpenVINOModelRunner

    return OpenVINOModelRunner(
        model_path, capability.runner_device or "AUTO", model_type or ""
    )


_BUILDERS: dict[str, RunnerFactory] = {
    "rknn": _build_rknn,
    "onnx:ane": _build_ane,
    "onnx:migraphx": _build_migraphx,
    "onnx:cuda": _build_ort,
    "onnx:tensorrt": _build_ort,
    "onnx:cpu": _build_ort,
    "openvino:NPU": _build_openvino,
    "openvino:GPU": _build_openvino,
    "openvino:CPU": _build_openvino,
}


def has_builder(capability: BackendCapability) -> bool:
    """Whether this build can construct a runner for the backend."""
    return capability.key in _BUILDERS


def build_runner(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None = None,
    device: str | None = None,
) -> Any:
    """Construct the existing runner class that runs a model on a backend.

    Args:
        capability: The backend the model must run on
        model_path: The model or artifact file to load
        model_type: The declared model type, used the way the plugins use it
        device: The device string the backend should use, when it takes one

    Returns:
        The runner, ready for inference

    Raises:
        UnsupportedBackendError: If this build has no runner for the backend
    """
    builder = _BUILDERS.get(capability.key)

    if builder is None:
        raise UnsupportedBackendError(
            f"this build cannot construct a runner for {capability.label}"
        )

    return builder(capability, model_path, model_type, device)
