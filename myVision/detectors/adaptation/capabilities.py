"""Declarative backend capability table for detector hardware adaptation.

Every candidate backend this project can run a detection model on is described
as data: how to probe it, what decides availability, which original model
formats it can consume, which optimized artifact it loads, the precision and
extra export parameters, the toolchain an export needs, the tolerance used to
verify an artifact, and the cache subdirectory its artifacts live in.

The table only describes how to probe and how to export. Whether a backend is
available always comes from probing this system with the runtimes this project
actually ships, never from conclusions another project drew for its own
versions.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)

# Seconds a single probe stage may run before it is abandoned. Probing runs on
# the detector load path, so a stage that hangs must not hold startup.
DEFAULT_PROBE_TIMEOUT = 20.0

# Seconds an export may run before the load chain gives up and falls back to
# the original model format. Converting a large model for an NPU can take
# minutes, so this is generous, but it still bounds detector startup.
DEFAULT_EXPORT_TIMEOUT_SECONDS = 600.0

# Extension to source format for every model file this project can load. A
# path without an extension is treated as ONNX, which is what the RKNN
# converter already assumes for extension-less model files.
SOURCE_FORMATS_BY_EXTENSION: Mapping[str, str] = {
    ".onnx": "onnx",
    ".xml": "openvino-ir",
    ".bin": "openvino-ir",
    ".tflite": "tflite",
    ".rknn": "rknn",
    ".hef": "hef",
    ".dfp": "dfp",
    ".dxnn": "dxnn",
    ".axmodel": "axmodel",
    ".synap": "synap",
    ".engine": "tensorrt-engine",
    ".zip": "axelera-zip",
}

DEFAULT_SOURCE_FORMAT = "onnx"


class ProbeStageKind(StrEnum):
    """The three probe stages, ordered from cheapest to most expensive."""

    device_presence = "device_presence"
    runtime_capability = "runtime_capability"
    trial_load = "trial_load"


class ProbeMethod(StrEnum):
    """How a candidate's availability is decided."""

    # read-only device presence plus a runtime capability query
    device_and_runtime = "device_and_runtime"
    # only a runtime capability query, for backends without a device node
    runtime_only = "runtime_only"
    # never selected automatically, the backend is only used when configured
    explicit_only = "explicit_only"


class SkipReason(StrEnum):
    """Why a candidate was not selected, in a form the UI can render."""

    device_absent = "device_absent"
    probe_unavailable = "probe_unavailable"
    driver_missing = "driver_missing"
    version_mismatch = "version_mismatch"
    module_missing = "module_missing"
    capability_missing = "capability_missing"
    format_unsupported = "format_unsupported"
    model_unsupported = "model_unsupported"
    optimization_disabled = "optimization_disabled"
    explicit_only = "explicit_only"
    timeout = "timeout"
    error = "error"


@dataclass(frozen=True)
class ProbeStage:
    """One probe stage of a candidate backend."""

    kind: ProbeStageKind
    probe: str
    params: Mapping[str, Any] = field(default_factory=dict)
    timeout: float = DEFAULT_PROBE_TIMEOUT


@dataclass(frozen=True)
class ToolchainRequirement:
    """What an export of this backend's artifact needs on the system.

    A module entry may list alternatives separated by "|", for example
    "tflite_runtime.interpreter|ai_edge_litert.interpreter", and the first
    importable alternative satisfies the requirement. Version entries name
    distributions, not modules, and are compared against installed metadata.
    """

    modules: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    min_versions: Mapping[str, str] = field(default_factory=dict)
    description: str = ""


@dataclass(frozen=True)
class EquivalenceTolerance:
    """How closely an artifact's raw outputs must match the original model."""

    atol: float
    rtol: float


@dataclass(frozen=True)
class BackendCapability:
    """One candidate backend and everything the adaptation layer needs to know."""

    key: str
    detector: str
    label: str
    priority: int
    accelerated: bool
    probe_method: ProbeMethod
    probes: tuple[ProbeStage, ...]
    availability_basis: str
    source_formats: tuple[str, ...]
    artifact_format: str
    artifact_extension: str
    exportable: bool
    precision: str
    export_params: Mapping[str, str]
    toolchain: ToolchainRequirement
    runtime_modules: tuple[str, ...]
    tolerance: EquivalenceTolerance
    artifact_subdir: str
    # name of the exporter in myVision.detectors.adaptation.exporters
    exporter: str | None = None
    # (module path, attribute) of the RuntimeManifest that pins this runtime
    runtime_manifest: tuple[str, str] | None = None
    # distribution name -> minimum version, compared against installed metadata
    runtime_min_versions: Mapping[str, str] = field(default_factory=dict)
    # device string handed to the existing runner classes for this backend
    runner_device: str | None = None
    # source formats this backend loads without an exported artifact. Empty
    # means every format in source_formats is loaded directly, which is the
    # case for backends that only ever run a model as it was supplied.
    direct_source_formats: tuple[str, ...] = ()

    def supports_source(self, source_format: str | None) -> bool:
        """Whether this backend can consume a model in the given format."""
        if source_format is None:
            return False

        return source_format in self.source_formats

    def loads_directly(self, source_format: str | None) -> bool:
        """Whether this backend runs the given format without an export."""
        if source_format is None:
            return False

        formats = self.direct_source_formats or self.source_formats
        return source_format in formats


# The fields every candidate must declare. Tests assert that each entry of the
# table carries all of them so a new backend cannot skip a decision.
REQUIRED_CAPABILITY_FIELDS = (
    "probe_method",
    "probes",
    "availability_basis",
    "source_formats",
    "artifact_format",
    "artifact_extension",
    "exportable",
    "precision",
    "export_params",
    "toolchain",
    "runtime_modules",
    "tolerance",
    "artifact_subdir",
)


def _device_stage(
    detector_function: str,
    drivers: tuple[str, ...] | None = None,
    vendors: tuple[str, ...] = (),
) -> ProbeStage:
    """A read-only device presence stage.

    Args:
        detector_function: The myVision.detectors.hardware probe to call
        drivers: Kernel drivers a GPU of this kind must be bound to, used to
            tell a missing driver apart from missing hardware
        vendors: PCI vendor ids of that hardware, read from sysfs
    """
    params: dict[str, Any] = {"function": detector_function}

    if drivers:
        params["drivers"] = tuple(drivers)
        params["vendors"] = tuple(vendors)

    return ProbeStage(
        kind=ProbeStageKind.device_presence,
        probe="device",
        params=params,
    )


def _runtime_stage(probe: str, **params: Any) -> ProbeStage:
    return ProbeStage(
        kind=ProbeStageKind.runtime_capability, probe=probe, params=params
    )


def _modules_stage() -> ProbeStage:
    return ProbeStage(kind=ProbeStageKind.runtime_capability, probe="modules")


def _model_support_stage(requires_export: bool = False) -> ProbeStage:
    """A runtime capability query asking whether the backend accepts this model.

    The answer comes from the gates the project's own runners and converters
    already apply, so a backend that cannot load a given model is recorded as
    unavailable and the chain continues with the next candidate instead of
    selecting a backend that would only fail later.

    Args:
        requires_export: Only ask when the backend needs an exported artifact
            for this model, which is the case for a converter that has no
            settings for a model it would have to convert
    """
    params: dict[str, Any] = {}

    if requires_export:
        params["requires_export"] = True

    return ProbeStage(
        kind=ProbeStageKind.runtime_capability, probe="model_support", params=params
    )


_TRIAL_LOAD_STAGE = ProbeStage(
    kind=ProbeStageKind.trial_load,
    probe="trial_load",
    # the trial load runs while the model is exported or loaded, where a
    # failure falls back instead of blocking the probe chain
    timeout=0.0,
)

_NO_EXPORT_TOOLCHAIN = ToolchainRequirement(
    description="This backend loads a compiled artifact and has no exporter here"
)

_TFLITE_MODULES = ("tflite_runtime.interpreter|ai_edge_litert.interpreter",)

_OPENVINO_TOOLCHAIN = ToolchainRequirement(
    modules=("openvino",),
    description="the OpenVINO runtime converts an ONNX model to IR",
)


CAPABILITIES: tuple[BackendCapability, ...] = (
    BackendCapability(
        key="rknn",
        detector="rknn",
        label="Rockchip NPU",
        priority=10,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_rockchip"),
            _modules_stage(),
            # the existing RKNN selection only converts a model the converter
            # has settings for, which is the same gate get_optimized_runner uses
            _model_support_stage(requires_export=True),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "a supported Rockchip SoC in the device tree and an importable "
            "rknnlite runtime"
        ),
        source_formats=("onnx", "rknn"),
        artifact_format="rknn",
        artifact_extension=".rknn",
        exportable=True,
        precision="fp16",
        export_params={"quantization": "false"},
        toolchain=ToolchainRequirement(
            modules=("rknn.api", "torch"),
            min_versions={"rknn-toolkit2": "2.3.2"},
            description="the RKNN toolkit and PyTorch convert an ONNX model to RKNN",
        ),
        runtime_modules=("rknnlite.api",),
        runtime_min_versions={"rknn-toolkit-lite2": "2.3.2"},
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="rknn",
        exporter="rknn",
        runner_device=None,
        # an ONNX model only runs on the NPU after the toolkit converted it
        direct_source_formats=("rknn",),
    ),
    BackendCapability(
        key="onnx:ane",
        detector="onnx",
        label="Apple Neural Engine",
        priority=20,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_lighter_ane"),
            _runtime_stage("ort_ep_devices", ep="LighterANE"),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "lighter's Neural Engine provider library and the devices ONNX "
            "Runtime lists for it"
        ),
        source_formats=("onnx",),
        artifact_format="onnx",
        artifact_extension=".onnx",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("onnxruntime",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="onnx",
        runner_device="AUTO",
    ),
    BackendCapability(
        key="onnx:migraphx",
        detector="onnx",
        label="AMD GPU (MIGraphX)",
        priority=30,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage(
                "detect_amd_gpu",
                drivers=("amdgpu",),
                vendors=("0x1002", "0x1022"),
            ),
            _runtime_stage("ort_ep_devices", ep="MIGraphXExecutionProvider"),
            # MIGraphX cannot run the models get_optimized_runner already
            # keeps away from it
            _model_support_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an AMD GPU bound to amdgpu and the MIGraphX execution provider "
            "ONNX Runtime can register"
        ),
        source_formats=("onnx",),
        artifact_format="onnx",
        artifact_extension=".onnx",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("onnxruntime", "onnxruntime_ep_migraphx"),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="onnx",
        runner_device="AUTO",
    ),
    BackendCapability(
        key="onnx:cuda",
        detector="onnx",
        label="NVIDIA GPU (CUDA)",
        priority=40,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_nvidia_gpu"),
            _runtime_stage("ort_provider", provider="CUDAExecutionProvider"),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an NVIDIA GPU in the driver proc entries and the CUDA execution "
            "provider offered by ONNX Runtime"
        ),
        source_formats=("onnx",),
        artifact_format="onnx",
        artifact_extension=".onnx",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("onnxruntime",),
        tolerance=EquivalenceTolerance(atol=0.01, rtol=0.01),
        artifact_subdir="onnx",
        runner_device="AUTO",
    ),
    BackendCapability(
        key="openvino:NPU",
        detector="openvino",
        label="Intel NPU (OpenVINO)",
        priority=60,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_intel_npu"),
            _runtime_stage("openvino_devices", kinds=("NPU",)),
            # the NPU runner silently switches to the GPU for model types it
            # cannot run, so those are reported as unavailable here instead
            _model_support_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an Intel NPU bound to intel_vpu and an NPU device listed by the "
            "OpenVINO runtime"
        ),
        source_formats=("onnx", "openvino-ir"),
        artifact_format="openvino-ir",
        artifact_extension=".xml",
        exportable=True,
        precision="fp32",
        export_params={"compress_to_fp16": "false"},
        toolchain=_OPENVINO_TOOLCHAIN,
        runtime_modules=("openvino",),
        tolerance=EquivalenceTolerance(atol=0.005, rtol=0.005),
        artifact_subdir="openvino-ir",
        exporter="openvino",
        runner_device="NPU",
        # the OpenVINO runtime compiles an ONNX graph itself, so an IR artifact
        # is an optimization rather than a requirement
        direct_source_formats=("openvino-ir", "onnx"),
    ),
    BackendCapability(
        key="openvino:GPU",
        detector="openvino",
        label="Intel GPU (OpenVINO)",
        priority=50,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage(
                "detect_intel_gpu",
                drivers=("i915", "xe"),
                vendors=("0x8086",),
            ),
            _runtime_stage("openvino_devices", kinds=("GPU",)),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an Intel GPU bound to i915 or xe and a GPU device listed by the "
            "OpenVINO runtime"
        ),
        source_formats=("onnx", "openvino-ir"),
        artifact_format="openvino-ir",
        artifact_extension=".xml",
        exportable=True,
        precision="fp32",
        export_params={"compress_to_fp16": "false"},
        toolchain=_OPENVINO_TOOLCHAIN,
        runtime_modules=("openvino",),
        tolerance=EquivalenceTolerance(atol=0.005, rtol=0.005),
        artifact_subdir="openvino-ir",
        exporter="openvino",
        runner_device="GPU",
        # the OpenVINO runtime compiles an ONNX graph itself, so an IR artifact
        # is an optimization rather than a requirement
        direct_source_formats=("openvino-ir", "onnx"),
    ),
    BackendCapability(
        key="tensorrt",
        detector="tensorrt",
        label="NVIDIA Jetson (TensorRT)",
        priority=70,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_jetson"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an NVIDIA Jetson device tree entry and an importable TensorRT "
            "runtime with the CUDA bindings"
        ),
        source_formats=("tensorrt-engine",),
        artifact_format="tensorrt-engine",
        artifact_extension=".engine",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("tensorrt", "cuda"),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="tensorrt-engine",
    ),
    BackendCapability(
        key="edgetpu",
        detector="edgetpu",
        label="Coral EdgeTPU",
        priority=80,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_coral_pci"),
            _device_stage("detect_coral_usb"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "a Coral accelerator on PCIe or USB and a TFLite runtime with the "
            "EdgeTPU delegate"
        ),
        source_formats=("tflite",),
        artifact_format="edgetpu-tflite",
        artifact_extension=".tflite",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=_TFLITE_MODULES,
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="edgetpu-tflite",
    ),
    BackendCapability(
        key="hailo",
        detector="hailo",
        label="Hailo",
        priority=90,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_hailo"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="a Hailo device node and an importable HailoRT runtime",
        source_formats=("hef",),
        artifact_format="hef",
        artifact_extension=".hef",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("hailo_platform",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="hef",
        runtime_manifest=("myVision.detectors.plugins.hailo", "HAILORT_MANIFEST"),
    ),
    BackendCapability(
        key="memryx",
        detector="memryx",
        label="MemryX MX3",
        priority=100,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_memryx"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="a MemryX device node and an importable MemryX runtime",
        source_formats=("dfp",),
        artifact_format="dfp",
        artifact_extension=".dfp",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("memryx",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="dfp",
        runtime_manifest=("myVision.detectors.plugins.memryx", "MEMRYX_MANIFEST"),
    ),
    BackendCapability(
        key="deepx",
        detector="deepx",
        label="DEEPX NPU",
        priority=110,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_deepx"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="a DEEPX device node and an importable DX-RT runtime",
        source_formats=("dxnn",),
        artifact_format="dxnn",
        artifact_extension=".dxnn",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("dx_engine",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="dxnn",
        runtime_manifest=("myVision.detectors.plugins.deepx", "DEEPX_MANIFEST"),
    ),
    BackendCapability(
        key="axelera",
        detector="axelera",
        label="Axelera Metis",
        priority=120,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_axelera"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an Axelera Metis device node and an importable Axelera runtime"
        ),
        source_formats=("axelera-zip",),
        artifact_format="axelera-zip",
        artifact_extension=".zip",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("axelera.runtime",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="axelera",
        runtime_manifest=("myVision.detectors.plugins.axelera", "AXELERA_MANIFEST"),
    ),
    BackendCapability(
        key="axengine",
        detector="axengine",
        label="AXERA NPU",
        priority=130,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_axengine"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "the AXERA control device node and an importable AXEngine runtime"
        ),
        source_formats=("axmodel",),
        artifact_format="axmodel",
        artifact_extension=".axmodel",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("axengine",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="axmodel",
        runtime_manifest=("myVision.detectors.plugins.axengine", "AXENGINE_MANIFEST"),
    ),
    BackendCapability(
        key="synaptics",
        detector="synaptics",
        label="Synaptics NPU",
        priority=140,
        accelerated=True,
        probe_method=ProbeMethod.device_and_runtime,
        probes=(
            _device_stage("detect_synaptics"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="a Synaptics device node and an importable Synap SDK",
        source_formats=("synap",),
        artifact_format="synap",
        artifact_extension=".synap",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("synap",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="synap",
    ),
    BackendCapability(
        key="teflon_tfl",
        detector="teflon_tfl",
        label="Mesa Teflon GPU",
        priority=150,
        accelerated=True,
        probe_method=ProbeMethod.runtime_only,
        probes=(
            _runtime_stage("commands", commands=("/usr/lib/teflon/libteflon.so",)),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "the Mesa Teflon delegate library and a TFLite runtime that can load it"
        ),
        source_formats=("tflite",),
        artifact_format="tflite",
        artifact_extension=".tflite",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=_TFLITE_MODULES,
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="tflite",
    ),
    BackendCapability(
        key="onnx:tensorrt",
        detector="onnx",
        label="NVIDIA GPU (TensorRT execution provider)",
        priority=160,
        accelerated=True,
        probe_method=ProbeMethod.explicit_only,
        probes=(
            _device_stage("detect_nvidia_gpu"),
            _runtime_stage("ort_provider", provider="TensorrtExecutionProvider"),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis=(
            "an explicit device of 'Tensorrt'; the execution provider uses too "
            "much memory to be selected automatically"
        ),
        source_formats=("onnx",),
        artifact_format="onnx",
        artifact_extension=".onnx",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("onnxruntime",),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="onnx",
        runner_device="Tensorrt",
    ),
    BackendCapability(
        key="onnx:cpu",
        detector="onnx",
        label="CPU (ONNX Runtime)",
        priority=900,
        accelerated=False,
        probe_method=ProbeMethod.runtime_only,
        probes=(
            _runtime_stage("always"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="ONNX Runtime is installed, which is always the case here",
        source_formats=("onnx",),
        artifact_format="onnx",
        artifact_extension=".onnx",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=("onnxruntime",),
        tolerance=EquivalenceTolerance(atol=0.001, rtol=0.001),
        artifact_subdir="onnx",
        runner_device="CPU",
    ),
    BackendCapability(
        key="cpu",
        detector="cpu",
        label="CPU (TFLite)",
        priority=910,
        accelerated=False,
        probe_method=ProbeMethod.runtime_only,
        probes=(
            _runtime_stage("always"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="a TFLite runtime is installed, which is always the case here",
        source_formats=("tflite",),
        artifact_format="tflite",
        artifact_extension=".tflite",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=_TFLITE_MODULES,
        tolerance=EquivalenceTolerance(atol=0.001, rtol=0.001),
        artifact_subdir="tflite",
    ),
    BackendCapability(
        key="openvino:CPU",
        detector="openvino",
        label="CPU (OpenVINO)",
        priority=920,
        accelerated=False,
        probe_method=ProbeMethod.runtime_only,
        probes=(
            _runtime_stage("always"),
            _modules_stage(),
            _TRIAL_LOAD_STAGE,
        ),
        availability_basis="the OpenVINO runtime is installed and always offers CPU",
        source_formats=("onnx", "openvino-ir"),
        artifact_format="openvino-ir",
        artifact_extension=".xml",
        exportable=True,
        precision="fp32",
        export_params={"compress_to_fp16": "false"},
        toolchain=_OPENVINO_TOOLCHAIN,
        runtime_modules=("openvino",),
        tolerance=EquivalenceTolerance(atol=0.005, rtol=0.005),
        artifact_subdir="openvino-ir",
        exporter="openvino",
        runner_device="CPU",
        direct_source_formats=("openvino-ir", "onnx"),
    ),
    BackendCapability(
        key="zmq",
        detector="zmq",
        label="External ZMQ detector",
        priority=990,
        accelerated=False,
        probe_method=ProbeMethod.explicit_only,
        probes=(),
        availability_basis=(
            "an explicitly configured endpoint; the external process owns the "
            "model and the hardware"
        ),
        source_formats=(),
        artifact_format="remote",
        artifact_extension="",
        exportable=False,
        precision="as-imported",
        export_params={},
        toolchain=_NO_EXPORT_TOOLCHAIN,
        runtime_modules=(),
        tolerance=EquivalenceTolerance(atol=0.05, rtol=0.05),
        artifact_subdir="remote",
    ),
)

CAPABILITIES_BY_KEY: dict[str, BackendCapability] = {
    capability.key: capability for capability in CAPABILITIES
}


def ordered_capabilities() -> tuple[BackendCapability, ...]:
    """Every candidate in the fixed priority order the probe chain evaluates."""
    return tuple(sorted(CAPABILITIES, key=lambda capability: capability.priority))


def capability_for(key: str) -> BackendCapability | None:
    """Look up one candidate by its key."""
    return CAPABILITIES_BY_KEY.get(key)


def capabilities_for_detector(detector: str) -> tuple[BackendCapability, ...]:
    """Every candidate that belongs to a registered detector type."""
    return tuple(
        capability
        for capability in ordered_capabilities()
        if capability.detector == detector
    )


def cpu_capability(source_format: str | None) -> BackendCapability | None:
    """The CPU backend that can run a model in the given format."""
    for capability in ordered_capabilities():
        if not capability.accelerated and capability.supports_source(source_format):
            return capability

    return None


def source_format_for_path(path: str | None) -> str | None:
    """The source format of a model file, or None when it cannot be told."""
    if not path:
        return None

    lowered = path.lower()

    for extension, source_format in SOURCE_FORMATS_BY_EXTENSION.items():
        if lowered.endswith(extension):
            return source_format

    if "." not in path.rsplit("/", 1)[-1]:
        # the RKNN converter already treats extension-less files as ONNX
        return DEFAULT_SOURCE_FORMAT

    return None
