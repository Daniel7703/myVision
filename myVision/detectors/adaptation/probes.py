"""Three-stage hardware probing with a fixed-priority fallback chain.

Probing runs from cheapest to most expensive: read-only device presence,
a runtime capability query, and finally the actual trial load, which happens
while the model is exported or loaded so a failure falls back instead of
blocking startup. Every failure of any stage records a readable reason and the
chain continues with the next candidate; when no accelerated candidate is
usable the CPU backend is selected.
"""

import importlib
import importlib.metadata
import logging
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    ProbeMethod,
    ProbeStage,
    ProbeStageKind,
    SkipReason,
    cpu_capability,
    ordered_capabilities,
)
from myVision.detectors.adaptation.timeout import OperationTimeout, call_with_timeout

logger = logging.getLogger(__name__)


class ProbeUnavailableError(RuntimeError):
    """Raised when a probe itself cannot run in this environment."""


def _default_device(function_name: str) -> Any:
    from myVision.detectors import hardware

    probe = getattr(hardware, function_name, None)

    if probe is None:
        raise ProbeUnavailableError(f"this build has no {function_name} hardware probe")

    return probe()


def _default_module_importable(spec: str) -> bool:
    for alternative in spec.split("|"):
        name = alternative.strip()

        if not name:
            continue

        try:
            importlib.import_module(name)
            return True
        except Exception:
            logger.debug("Runtime module %s is not importable", name, exc_info=True)

    return False


def _default_ort_providers() -> list[str]:
    import onnxruntime as ort

    return list(ort.get_available_providers())


def _default_ort_ep_devices(ep_name: str) -> list[Any]:
    from myVision.detectors import detection_runners

    if ep_name == detection_runners.LIGHTER_ANE_EP_NAME:
        return list(detection_runners.get_lighter_ane_devices())

    if ep_name == detection_runners.MIGRAPHX_EP_NAME:
        return list(detection_runners.get_migraphx_devices())

    import onnxruntime as ort

    return [device for device in ort.get_ep_devices() if device.ep_name == ep_name]


def _default_openvino_devices() -> list[str]:
    import openvino as ov

    return list(ov.Core().available_devices)


def _default_path_exists(path: str) -> bool:
    return os.path.exists(path)


def _default_installed_version(name: str) -> str | None:
    """The installed version of a distribution or of a module's distribution."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        pass

    top_level = name.split(".")[0]

    try:
        distributions = importlib.metadata.packages_distributions().get(top_level, [])
    except Exception:
        distributions = []

    for distribution in distributions:
        try:
            return importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            continue

    try:
        module = importlib.import_module(name)
    except Exception:
        return None

    version = getattr(module, "__version__", None)
    return str(version) if version else None


def _default_manifest_requirement(manifest: tuple[str, str]) -> tuple[str, str] | None:
    """The (import check module, pinned version) a plugin's RuntimeManifest declares."""
    module_name, attribute = manifest

    try:
        module = importlib.import_module(module_name)
    except ImportError as err:
        raise ProbeUnavailableError(
            f"the {module_name} plugin that pins this runtime is not importable: {err}"
        ) from err

    declared = getattr(module, attribute, None)

    if declared is None:
        return None

    import_check = getattr(declared, "import_check", None)
    version = getattr(declared, "version", None)

    if not import_check or not version:
        return None

    return str(import_check), str(version)


def _default_drm_drivers() -> dict[str, str]:
    from myVision.util.services import enumerate_drm_devices

    return dict(enumerate_drm_devices())


def _default_pci_vendors() -> dict[str, str]:
    """Map each PCI device to its vendor id, whether or not a driver is bound."""
    vendors: dict[str, str] = {}

    try:
        entries = os.listdir("/sys/bus/pci/devices")
    except OSError:
        return vendors

    for entry in entries:
        try:
            with open(f"/sys/bus/pci/devices/{entry}/vendor") as vendor_file:
                vendors[entry] = vendor_file.read().strip().lower()
        except OSError:
            continue

    return vendors


def _default_model_supported(
    key: str, model_path: str | None, model_type: str | None
) -> tuple[bool, str]:
    """Whether a backend's own loader accepts this model, and why it does not.

    These are the gates this project's runners and converters already apply,
    so the chain only selects a backend that can actually load the model. A
    backend that cannot is recorded as unavailable and the chain continues
    with the next candidate instead of failing later and downgrading to CPU.

    Args:
        key: The backend capability key
        model_path: The original model file
        model_type: The declared model type, when the plugin knows one

    Returns:
        Whether the backend accepts the model and, when it does not, why
    """
    from myVision.detectors import detection_runners

    if key == "rknn":
        from myVision.util.rknn_converter import is_rknn_compatible

        if not is_rknn_compatible(model_path or ""):
            return False, (
                "the RKNN converter has no settings for this model, which is "
                "the same check the existing RKNN selection applies"
            )

        return True, ""

    if key == "onnx:migraphx" and model_type:
        if detection_runners.ONNXModelRunner.is_migraphx_complex_model(model_type):
            return False, f"MIGraphX cannot run {model_type} models"

        return True, ""

    if key == "openvino:NPU" and model_type:
        if not detection_runners.OpenVINOModelRunner.is_model_npu_supported(model_type):
            return False, f"the OpenVINO NPU cannot run {model_type} models"

        return True, ""

    return True, ""


def _has_runner(capability: BackendCapability) -> bool:
    """Whether this build can construct a runner for a backend."""
    from myVision.detectors.adaptation.runners import has_builder

    return has_builder(capability)


def _plain(value: Any) -> str:
    """The plain string of a value that may be an enum member."""
    return str(getattr(value, "value", value) or "")


@dataclass
class ProbeEnvironment:
    """The outside world a probe reads, injectable so tests never touch hardware."""

    device: Callable[[str], Any] = _default_device
    module_importable: Callable[[str], bool] = _default_module_importable
    ort_providers: Callable[[], list[str]] = _default_ort_providers
    ort_ep_devices: Callable[[str], list[Any]] = _default_ort_ep_devices
    openvino_devices: Callable[[], list[str]] = _default_openvino_devices
    path_exists: Callable[[str], bool] = _default_path_exists
    installed_version: Callable[[str], str | None] = _default_installed_version
    manifest_requirement: Callable[[tuple[str, str]], tuple[str, str] | None] = (
        _default_manifest_requirement
    )
    drm_drivers: Callable[[], dict[str, str]] = _default_drm_drivers
    pci_vendors: Callable[[], dict[str, str]] = _default_pci_vendors
    model_supported: Callable[[str, str | None, str | None], tuple[bool, str]] = (
        _default_model_supported
    )


@dataclass(frozen=True)
class CandidateProbe:
    """The probe outcome of one candidate backend."""

    key: str
    label: str
    detector: str
    accelerated: bool
    available: bool
    reason: str
    reason_kind: SkipReason | None = None
    stage: ProbeStageKind | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "detector": self.detector,
            "accelerated": self.accelerated,
            "available": self.available,
            "reason": self.reason,
            "reason_kind": self.reason_kind.value if self.reason_kind else None,
            "stage": self.stage.value if self.stage else None,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class ProbeReport:
    """Every candidate's outcome plus the backend the chain selected."""

    source_format: str | None
    candidates: tuple[CandidateProbe, ...]
    selected: BackendCapability | None
    selection_reason: str
    cached: bool = False

    def candidate(self, key: str) -> CandidateProbe | None:
        for probe in self.candidates:
            if probe.key == key:
                return probe

        return None

    def skipped(self) -> tuple[CandidateProbe, ...]:
        return tuple(probe for probe in self.candidates if not probe.available)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_format": self.source_format,
            "selected": self.selected.key if self.selected else None,
            "selection_reason": self.selection_reason,
            "candidates": [probe.to_dict() for probe in self.candidates],
        }


def _version_key(version: str) -> tuple[Any, ...]:
    """A comparable key for a version string, tolerant of suffixes."""
    parts: list[Any] = []

    for chunk in version.replace("-", ".").split("."):
        digits = ""

        for character in chunk:
            if character.isdigit():
                digits += character
            else:
                break

        if digits:
            parts.append((1, int(digits), chunk))
        else:
            parts.append((0, 0, chunk))

    return tuple(parts)


def version_at_least(installed: str, minimum: str) -> bool:
    """Whether an installed version satisfies a declared minimum."""
    try:
        from packaging.version import InvalidVersion, Version

        try:
            return Version(installed) >= Version(minimum)
        except InvalidVersion:
            return _version_key(installed) >= _version_key(minimum)
    except ImportError:
        return _version_key(installed) >= _version_key(minimum)


class _StageFailure(Exception):
    """A probe stage decided the candidate is not available."""

    def __init__(
        self, reason: str, kind: SkipReason, stage: ProbeStageKind, **details: Any
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.kind = kind
        self.stage = stage
        self.details = details


class HardwareProbeEngine:
    """Evaluates the capability table against this system, with a process cache."""

    def __init__(
        self,
        environment: ProbeEnvironment | None = None,
        capabilities: Sequence[BackendCapability] | None = None,
    ) -> None:
        self._environment = environment or ProbeEnvironment()
        self._capabilities = tuple(capabilities or ordered_capabilities())
        self._cache: dict[tuple[Any, ...], ProbeReport] = {}
        self._lock = threading.Lock()

    def clear_cache(self) -> None:
        """Forget every cached report so the next probe reads the system again."""
        with self._lock:
            self._cache.clear()

    def probe(
        self,
        source_format: str | None,
        *,
        refresh: bool = False,
        candidates: Sequence[BackendCapability] | None = None,
        direct_only: bool = False,
        model_path: str | None = None,
        model_type: str | None = None,
        require_runner: bool = False,
    ) -> ProbeReport:
        """Probe every candidate for a model in the given source format.

        Args:
            source_format: The original model's format, used to skip candidates
                that cannot consume it
            refresh: Probe again instead of using the cached report
            candidates: Restrict the chain to these candidates, for example the
                backends of one detector type
            direct_only: Skip candidates that would need an exported artifact
                to run this format, which is what a disabled auto-optimization
                switch requires
            model_path: The original model file, for backends whose loader
                decides per model whether it can run it
            model_type: The declared model type, for the same reason
            require_runner: Skip candidates this build cannot construct a
                runner for, which is what a chain that loads the model needs

        Returns:
            The report with every candidate's outcome and the selected backend
        """
        chain = tuple(candidates) if candidates is not None else self._capabilities
        cache_key = (
            source_format or "",
            direct_only,
            model_path or "",
            _plain(model_type),
            require_runner,
        ) + tuple(capability.key for capability in chain)

        if not refresh:
            with self._lock:
                cached = self._cache.get(cache_key)

            if cached is not None:
                return ProbeReport(
                    source_format=cached.source_format,
                    candidates=cached.candidates,
                    selected=cached.selected,
                    selection_reason=cached.selection_reason,
                    cached=True,
                )

        probes = tuple(
            self._probe_candidate(
                capability,
                source_format,
                direct_only,
                model_path,
                model_type,
                require_runner,
            )
            for capability in chain
        )
        selected, selection_reason = self._select(chain, probes, source_format)
        report = ProbeReport(
            source_format=source_format,
            candidates=probes,
            selected=selected,
            selection_reason=selection_reason,
        )

        with self._lock:
            self._cache[cache_key] = report

        return report

    def _select(
        self,
        chain: Sequence[BackendCapability],
        probes: Sequence[CandidateProbe],
        source_format: str | None,
    ) -> tuple[BackendCapability | None, str]:
        by_key = {capability.key: capability for capability in chain}

        for probe in probes:
            capability = by_key[probe.key]

            if probe.available and capability.accelerated:
                return capability, f"{capability.label} is available"

        cpu = cpu_capability(source_format)
        cpu_probe = next(
            (probe for probe in probes if cpu is not None and probe.key == cpu.key),
            None,
        )

        if cpu is not None and cpu_probe is not None and cpu_probe.available:
            skipped = [
                probe.label
                for probe in probes
                if not probe.available
                and probe.accelerated
                and probe.reason_kind
                not in (SkipReason.format_unsupported, SkipReason.explicit_only)
            ]
            reason = "no accelerated backend is usable, running on the CPU backend"

            if skipped:
                reason = f"{reason}; skipped {', '.join(skipped)}"

            return cpu, reason

        if cpu is None:
            return None, (
                f"no backend in this build can run a {source_format or 'unknown'} model"
            )

        return None, f"the CPU backend for {source_format} is not usable"

    def _probe_candidate(
        self,
        capability: BackendCapability,
        source_format: str | None,
        direct_only: bool = False,
        model_path: str | None = None,
        model_type: str | None = None,
        require_runner: bool = False,
    ) -> CandidateProbe:
        if capability.probe_method == ProbeMethod.explicit_only:
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=(
                    f"{capability.label} is only used when it is configured explicitly"
                ),
                reason_kind=SkipReason.explicit_only,
            )

        if not capability.supports_source(source_format):
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=(
                    f"{capability.label} cannot load a "
                    f"{source_format or 'model of unknown format'}"
                ),
                reason_kind=SkipReason.format_unsupported,
            )

        if direct_only and not capability.loads_directly(source_format):
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=(
                    f"{capability.label} needs an optimized artifact to run a "
                    f"{source_format} model and automatic optimization is disabled"
                ),
                reason_kind=SkipReason.optimization_disabled,
            )

        if require_runner and not _has_runner(capability):
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=(
                    f"this build cannot construct a runner for {capability.label}, "
                    "so the adaptation layer cannot load a model on it"
                ),
                reason_kind=SkipReason.capability_missing,
            )

        details: dict[str, Any] = {}

        try:
            self._check_versions(capability, details)

            for stage in capability.probes:
                if stage.kind == ProbeStageKind.trial_load:
                    details["trial_load"] = (
                        "deferred to export or load, where a failure falls back"
                    )
                    continue

                if stage.kind == ProbeStageKind.device_presence:
                    self._run_device_stage(capability, stage, details)
                elif stage.probe == "model_support":
                    self._run_model_stage(
                        capability,
                        stage,
                        details,
                        source_format,
                        model_path,
                        model_type,
                    )
                else:
                    self._run_runtime_stage(capability, stage, details)
        except _StageFailure as failure:
            details.update(failure.details)
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=failure.reason,
                reason_kind=failure.kind,
                stage=failure.stage,
                details=details,
            )
        except OperationTimeout as err:
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=str(err),
                reason_kind=SkipReason.timeout,
                details=details,
            )
        except ProbeUnavailableError as err:
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=str(err),
                reason_kind=SkipReason.probe_unavailable,
                details=details,
            )
        except Exception as err:
            logger.debug(
                "Probing %s failed unexpectedly", capability.key, exc_info=True
            )
            return CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=False,
                reason=f"probing {capability.label} raised {type(err).__name__}: {err}",
                reason_kind=SkipReason.error,
                details=details,
            )

        return CandidateProbe(
            key=capability.key,
            label=capability.label,
            detector=capability.detector,
            accelerated=capability.accelerated,
            available=True,
            reason=capability.availability_basis,
            details=details,
        )

    def _check_versions(
        self, capability: BackendCapability, details: dict[str, Any]
    ) -> None:
        required = dict(capability.runtime_min_versions)

        if capability.runtime_manifest is not None:
            requirement = self._environment.manifest_requirement(
                capability.runtime_manifest
            )

            if requirement is not None:
                import_check, pinned = requirement
                required[import_check] = pinned

        for name, minimum in required.items():
            installed = self._environment.installed_version(name)

            if installed is None:
                details.setdefault("versions", {})[name] = {
                    "required": minimum,
                    "installed": None,
                }
                continue

            details.setdefault("versions", {})[name] = {
                "required": minimum,
                "installed": installed,
            }

            if not version_at_least(installed, minimum):
                raise _StageFailure(
                    f"{capability.label} needs {name} {minimum} or newer, "
                    f"found {installed}",
                    SkipReason.version_mismatch,
                    ProbeStageKind.runtime_capability,
                )

    def _run_device_stage(
        self,
        capability: BackendCapability,
        stage: ProbeStage,
        details: dict[str, Any],
    ) -> None:
        function_name = str(stage.params.get("function", ""))
        drivers = tuple(stage.params.get("drivers", ()) or ())
        vendors = tuple(
            str(vendor).lower() for vendor in stage.params.get("vendors", ())
        )

        try:
            hardware = call_with_timeout(
                lambda: self._environment.device(function_name),
                stage.timeout,
                f"the {function_name} device probe",
            )
        except ProbeUnavailableError:
            raise
        except OperationTimeout:
            raise
        except FileNotFoundError as err:
            raise _StageFailure(
                f"the {function_name} device probe is unavailable: {err}",
                SkipReason.probe_unavailable,
                stage.kind,
            ) from err

        if hardware is not None:
            details.setdefault("devices", []).append(
                {
                    "probe": function_name,
                    "units": [unit.device for unit in getattr(hardware, "units", [])],
                }
            )
            return

        if drivers and vendors:
            present = [
                address
                for address, vendor in self._environment.pci_vendors().items()
                if vendor in vendors
            ]

            if present:
                bound = self._environment.drm_drivers()
                found = sorted(
                    {bound.get(address) or "no driver" for address in present}
                )
                raise _StageFailure(
                    f"{capability.label} hardware is present but no device is bound "
                    f"to {' or '.join(drivers)} (found {', '.join(found)})",
                    SkipReason.driver_missing,
                    stage.kind,
                )

        raise _StageFailure(
            f"no {capability.label} device was found by {function_name}",
            SkipReason.device_absent,
            stage.kind,
        )

    def _run_model_stage(
        self,
        capability: BackendCapability,
        stage: ProbeStage,
        details: dict[str, Any],
        source_format: str | None,
        model_path: str | None,
        model_type: str | None,
    ) -> None:
        if stage.params.get("requires_export") and capability.loads_directly(
            source_format
        ):
            # the backend runs this format as it was supplied, so the gate that
            # guards a conversion does not apply to it
            return

        if not model_path and not model_type:
            details["model_support"] = "not evaluated without a model"
            return

        supported, why = call_with_timeout(
            lambda: self._environment.model_supported(
                capability.key, model_path, model_type
            ),
            stage.timeout,
            f"the {capability.label} model support check",
        )

        if not supported:
            raise _StageFailure(
                why or f"{capability.label} cannot run this model",
                SkipReason.model_unsupported,
                stage.kind,
            )

        details["model_support"] = f"{capability.label} accepts this model"

    def _run_runtime_stage(
        self,
        capability: BackendCapability,
        stage: ProbeStage,
        details: dict[str, Any],
    ) -> None:
        probe = stage.probe

        if probe == "modules":
            missing = [
                spec
                for spec in capability.runtime_modules
                if not call_with_timeout(
                    lambda spec=spec: self._environment.module_importable(spec),
                    stage.timeout,
                    f"the {spec} import check",
                )
            ]

            if missing:
                raise _StageFailure(
                    f"{capability.label} needs the {' or '.join(missing)} runtime, "
                    "which is not importable",
                    SkipReason.module_missing,
                    stage.kind,
                )

            return

        if probe == "always":
            return

        if probe == "commands":
            commands = tuple(stage.params.get("commands", ()))
            missing = [
                command
                for command in commands
                if not call_with_timeout(
                    lambda command=command: self._environment.path_exists(command),
                    stage.timeout,
                    f"the {command} check",
                )
            ]

            if missing:
                raise _StageFailure(
                    f"{capability.label} needs {', '.join(missing)}, which is not "
                    "installed",
                    SkipReason.probe_unavailable,
                    stage.kind,
                )

            return

        if probe == "ort_provider":
            provider = str(stage.params.get("provider", ""))
            providers = call_with_timeout(
                self._environment.ort_providers,
                stage.timeout,
                "the ONNX Runtime provider query",
            )

            if provider not in providers:
                raise _StageFailure(
                    f"ONNX Runtime does not offer {provider}",
                    SkipReason.capability_missing,
                    stage.kind,
                )

            details.setdefault("providers", []).append(provider)
            return

        if probe == "ort_ep_devices":
            ep_name = str(stage.params.get("ep", ""))
            devices = call_with_timeout(
                lambda: self._environment.ort_ep_devices(ep_name),
                stage.timeout,
                f"the {ep_name} device query",
            )

            if not devices:
                raise _StageFailure(
                    f"ONNX Runtime lists no device for {ep_name}",
                    SkipReason.capability_missing,
                    stage.kind,
                )

            details.setdefault("ep_devices", []).append(ep_name)
            return

        if probe == "openvino_devices":
            kinds = tuple(stage.params.get("kinds", ()))
            devices = call_with_timeout(
                self._environment.openvino_devices,
                stage.timeout,
                "the OpenVINO device query",
            )
            matched = [
                device
                for device in devices
                if any(
                    device == kind or device.startswith(f"{kind}.") for kind in kinds
                )
            ]

            if not matched:
                raise _StageFailure(
                    f"OpenVINO lists no {' or '.join(kinds)} device "
                    f"(available: {', '.join(devices) or 'none'})",
                    SkipReason.capability_missing,
                    stage.kind,
                )

            details.setdefault("openvino_devices", []).extend(matched)
            return

        raise _StageFailure(
            f"{capability.label} declares the unknown probe '{probe}'",
            SkipReason.probe_unavailable,
            stage.kind,
        )


probe_engine = HardwareProbeEngine()

# The default reads of the environment, shared with the exporters so both
# decide toolchain availability the same way.
module_importable = _default_module_importable
path_exists = _default_path_exists
installed_version = _default_installed_version
