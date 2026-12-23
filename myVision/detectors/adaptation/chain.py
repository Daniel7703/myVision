"""The fixed load order: cached artifact, export, original model format, CPU.

Every level records why it was taken or why it failed, and the outcome is
reported through the status channel. A failure at any level never blocks
detector startup: the chain falls back, and only a model that cannot run at all
raises, which is the existing detector startup failure.
"""

import logging
import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, NoReturn

import numpy as np

from myVision.detectors.adaptation import probes as probe_module
from myVision.detectors.adaptation.artifacts import (
    ArtifactError,
    ArtifactStore,
    StoredArtifact,
    model_id_for_path,
)
from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    ProbeMethod,
    capabilities_for_detector,
    capability_for,
    cpu_capability,
    source_format_for_path,
)
from myVision.detectors.adaptation.equivalence import (
    EquivalenceInputs,
    EquivalenceResult,
    ModelInputParams,
    build_fixed_input,
    verify,
)
from myVision.detectors.adaptation.exporters import (
    ExportError,
    export,
    toolchain_available,
    toolchain_versions,
)
from myVision.detectors.adaptation.fingerprint import (
    FingerprintInputs,
    compute_fingerprint,
    model_content_digest,
)
from myVision.detectors.adaptation.probes import HardwareProbeEngine, ProbeReport
from myVision.detectors.adaptation.runtime import get_runtime
from myVision.detectors.adaptation.runtime import report as report_status
from myVision.detectors.adaptation.status import (
    ArtifactSource,
    LoadLevel,
    OptimizationState,
    OptimizationStatus,
)
from myVision.detectors.adaptation.timeout import OperationTimeout, call_with_timeout

logger = logging.getLogger(__name__)

# (capability, model path, model type, device) -> runner
RunnerFactory = Callable[[BackendCapability, str, "str | None", "str | None"], Any]
Reporter = Callable[[OptimizationStatus], None]

# devices that leave the backend to the plugin's existing selection
UNLOCKED_DEVICES = ("", "AUTO")

# Detector plugins that load their model through this layer. A plugin registers
# itself when it is imported, so the model manager can tell which detectors
# take part in hardware adaptation without knowing plugin internals.
_ADAPTING_DETECTORS: set[str] = set()


def register_adapting_detector(detector_key: str) -> None:
    """Record that a detector plugin loads its model through the adapter."""
    _ADAPTING_DETECTORS.add(str(detector_key))


def detector_adapts(detector_key: str | None) -> bool:
    """Whether a detector plugin takes part in hardware adaptation."""
    return bool(detector_key) and str(detector_key) in _ADAPTING_DETECTORS


class AdaptationError(RuntimeError):
    """Raised when no level of the load order could run the model."""


@dataclass(frozen=True)
class AdaptationRequest:
    """What the adaptation layer needs to load one model.

    Attributes:
        model_path: The original model file, which is only ever read
        input_params: The model's declared input parameters
        model_type: The declared model type, used the way the plugins use it
        device: The configured device, or None when the backend is not locked
        model_id: The imported asset id, derived from the path when omitted
        source_format: The original model's format, derived from the path when
            omitted
        auto_optimize: Overrides the configured switch when set
        refresh_probes: Probe the system again instead of using the cache
    """

    model_path: str
    input_params: ModelInputParams
    model_type: str | None = None
    device: str | None = None
    model_id: str | None = None
    source_format: str | None = None
    auto_optimize: bool | None = None
    refresh_probes: bool = False


@dataclass(frozen=True)
class AdaptationResult:
    """The runner a model loaded on and everything that explains it."""

    runner: Any
    status: OptimizationStatus
    capability: BackendCapability
    level: LoadLevel
    report: ProbeReport


@dataclass
class _LoadContext:
    """State shared by the levels of one load."""

    request: AdaptationRequest
    source_format: str | None
    report: ProbeReport
    probes: tuple[dict[str, Any], ...]
    auto_optimize: bool
    export_timeout: float
    lock_timeout: int
    model_id: str | None
    reasons: list[str] = field(default_factory=list)
    fingerprint: str | None = None
    source_digest: str | None = None
    verification: dict[str, Any] | None = None


def _default_runner_factory(
    capability: BackendCapability,
    model_path: str,
    model_type: str | None,
    device: str | None,
) -> Any:
    from myVision.detectors.adaptation.runners import build_runner

    return build_runner(capability, model_path, model_type, device)


def build_runner_inputs(
    input_names: Sequence[str], params: ModelInputParams, tensor: np.ndarray
) -> dict[str, np.ndarray]:
    """The input dictionary a runner must receive for the fixed input.

    The first input is the image tensor, exactly the way the detector plugins
    feed it. A second input is only supported for the detection models that
    declare an original target size, and anything else is reported as an input
    that cannot be constructed, which fails verification instead of guessing.

    Args:
        input_names: The input names the runner declares
        params: The model's declared input parameters
        tensor: The fixed input tensor

    Returns:
        The inputs to run the model with

    Raises:
        ValueError: If the model declares no input or an unsupported extra one
    """
    names = list(input_names)

    if not names:
        raise ValueError("the model declares no inputs")

    inputs: dict[str, np.ndarray] = {names[0]: tensor}

    for name in names[1:]:
        if "orig_target_sizes" not in name:
            raise ValueError(f"the model declares the unsupported extra input '{name}'")

        inputs[name] = np.array([[params.height, params.width]], dtype=np.int64)

    return inputs


def device_is_locked(device: str | None) -> bool:
    """Whether a configured device pins the backend and leaves nothing to adapt."""
    return str(device or "").strip().upper() not in UNLOCKED_DEVICES


class AdaptationChain:
    """Runs the fixed load order for one model and reports what happened."""

    def __init__(
        self,
        *,
        probe_engine: HardwareProbeEngine | None = None,
        store: ArtifactStore | None = None,
        runner_factory: RunnerFactory | None = None,
        reporter: Reporter | None = None,
        export_timeout: float | None = None,
        lock_timeout: int | None = None,
        record_devices: bool = True,
    ) -> None:
        self._probe_engine = probe_engine or probe_module.probe_engine
        self._store = store or ArtifactStore()
        self._runner_factory = runner_factory or _default_runner_factory
        self._reporter = reporter or report_status
        self._export_timeout = export_timeout
        self._lock_timeout = lock_timeout
        self._record_devices = record_devices

    # entry points

    def load(self, request: AdaptationRequest) -> AdaptationResult:
        """Load a model through the fixed order and return its runner.

        Args:
            request: What to load and how the backend may be chosen

        Returns:
            The runner, the status that was reported and the level that won

        Raises:
            AdaptationError: If no level could run the model
        """
        context = self._context(request)
        selected = context.report.selected

        if selected is None:
            self._fail(
                context,
                None,
                f"no backend can run this model: {context.report.selection_reason}",
            )

        if not selected.accelerated:
            return self._load_original(
                context,
                selected,
                OptimizationState.not_optimized,
                initial_reason=context.report.selection_reason,
            )

        if not context.auto_optimize:
            return self._load_original(
                context,
                selected,
                OptimizationState.not_optimized,
                initial_reason=(
                    "automatic optimization is disabled, so the original model "
                    "format is used"
                ),
            )

        if not selected.exportable:
            return self._load_original(
                context,
                selected,
                OptimizationState.not_optimized,
                initial_reason=(
                    f"{selected.label} runs the original model format and has no "
                    "optimized artifact"
                ),
            )

        return self._load_artifact(context, selected)

    def generate(self, request: AdaptationRequest) -> OptimizationStatus:
        """Export and verify an artifact without loading it into a detector.

        This is what an administrator triggers from the model manager. It never
        touches a detection queue and never changes a model's persisted state.

        Args:
            request: The model to build an artifact for

        Returns:
            The status of the artifact, which is also reported
        """
        context = self._context(request)
        selected = context.report.selected

        if selected is None:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    reason=(
                        "no backend can run this model: "
                        f"{context.report.selection_reason}"
                    ),
                    probes=context.probes,
                ),
            )

        if not context.auto_optimize:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    backend=selected.key,
                    backend_label=selected.label,
                    reason=(
                        "automatic optimization is disabled, so no artifact is exported"
                    ),
                    probes=context.probes,
                ),
            )

        if not selected.accelerated or not selected.exportable:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    backend=selected.key,
                    backend_label=selected.label,
                    reason=(
                        f"{selected.label} has no optimized artifact to export"
                        if selected.accelerated
                        else context.report.selection_reason
                    ),
                    probes=context.probes,
                ),
            )

        if not self._fingerprint(context, selected):
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    backend=selected.key,
                    backend_label=selected.label,
                    reason="; ".join(context.reasons),
                    probes=context.probes,
                ),
            )

        artifact, level = self._obtain_artifact(context, selected)

        if artifact is None or level is None:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    backend=selected.key,
                    backend_label=selected.label,
                    artifact_format=selected.artifact_format,
                    fingerprint=context.fingerprint,
                    reason="; ".join(context.reasons),
                    verification=context.verification,
                    probes=context.probes,
                ),
            )

        return self._report(
            context,
            OptimizationStatus(
                state=OptimizationState.optimized,
                backend=selected.key,
                backend_label=selected.label,
                artifact_format=selected.artifact_format,
                source=ArtifactSource.cache
                if level == LoadLevel.cache
                else ArtifactSource.auto_export,
                load_level=level,
                fingerprint=context.fingerprint,
                verification=context.verification,
                probes=context.probes,
            ),
        )

    def adopt(
        self,
        request: AdaptationRequest,
        capability: BackendCapability,
        source_path: str,
        *,
        origin: str | None = None,
    ) -> OptimizationStatus:
        """Verify an externally produced artifact and publish it for a model.

        The artifact file is only read. It is copied into a staging directory,
        proved equivalent to the original model with the same check an export
        goes through, and published under the fingerprint the load chain
        computes for this model and backend, so the next load reuses it without
        exporting anything.

        Args:
            request: The model the artifact must run
            capability: The backend the artifact targets
            source_path: The artifact file to adopt, which is only read
            origin: Where the artifact came from, recorded in its metadata

        Returns:
            The status of the adopted artifact, which is also reported
        """
        context = self._context(request)

        if not capability.exportable:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    backend=capability.key,
                    backend_label=capability.label,
                    reason=f"{capability.label} has no optimized artifact to adopt",
                    probes=context.probes,
                ),
            )

        if not capability.accelerated:
            # the load order runs the original model format on a CPU backend,
            # so an artifact for one would be published and never loaded
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    backend=capability.key,
                    backend_label=capability.label,
                    reason=(
                        f"{capability.label} is a CPU backend, so the load order "
                        "runs the original model format and never loads an artifact"
                    ),
                    probes=context.probes,
                ),
            )

        if not context.auto_optimize:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    backend=capability.key,
                    backend_label=capability.label,
                    reason=(
                        "automatic optimization is disabled, so no artifact is "
                        "registered"
                    ),
                    probes=context.probes,
                ),
            )

        probe = context.report.candidate(capability.key)

        if probe is None or not probe.available:
            if not capability.supports_source(context.source_format):
                why = (
                    "it cannot run a model in "
                    f"{context.source_format or 'an unknown'} format"
                )
            elif probe is not None:
                why = probe.reason
            else:
                why = "it was not evaluated for this model"

            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    backend=capability.key,
                    backend_label=capability.label,
                    reason=f"{capability.label} is not available on this host: {why}",
                    probes=context.probes,
                ),
            )

        if not self._fingerprint(context, capability):
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    backend=capability.key,
                    backend_label=capability.label,
                    reason="; ".join(context.reasons),
                    probes=context.probes,
                ),
            )

        fingerprint = context.fingerprint or ""
        digest = context.source_digest or ""
        lock = self._store.acquire(fingerprint, timeout=context.lock_timeout)

        if lock is None:
            return self._report(
                context,
                OptimizationStatus(
                    state=OptimizationState.failed,
                    backend=capability.key,
                    backend_label=capability.label,
                    artifact_format=capability.artifact_format,
                    fingerprint=fingerprint,
                    reason=(
                        "another process is publishing this artifact and the wait "
                        "timed out"
                    ),
                    probes=context.probes,
                ),
            )

        staging = self._store.new_staging_dir(fingerprint)

        try:
            try:
                target = self._stage_artifact(context, capability, source_path, staging)
            except OSError as err:
                context.reasons.append(f"the artifact could not be staged: {err}")
                return self._report(
                    context,
                    OptimizationStatus(
                        state=OptimizationState.failed,
                        backend=capability.key,
                        backend_label=capability.label,
                        artifact_format=capability.artifact_format,
                        fingerprint=fingerprint,
                        reason="; ".join(context.reasons),
                        probes=context.probes,
                    ),
                )

            verification = self._verify(context, capability, target)
            context.verification = verification.to_dict()

            if not verification.passed:
                context.reasons.append(
                    f"equivalence verification failed: {verification.reason}"
                )
                return self._report(
                    context,
                    OptimizationStatus(
                        state=OptimizationState.failed,
                        backend=capability.key,
                        backend_label=capability.label,
                        artifact_format=capability.artifact_format,
                        fingerprint=fingerprint,
                        reason="; ".join(context.reasons),
                        verification=context.verification,
                        probes=context.probes,
                    ),
                )

            metadata = {
                "fingerprint": fingerprint,
                "backend": capability.key,
                "backend_label": capability.label,
                "format": capability.artifact_format,
                "source": ArtifactSource.cache.value,
                "source_format": context.source_format,
                "source_model": {
                    "path": os.path.abspath(context.request.model_path),
                    "digest": digest,
                    "model_id": context.model_id,
                },
                "export_params": dict(capability.export_params),
                "input_params": asdict(context.request.input_params),
                "toolchain_versions": toolchain_versions(capability),
                "device": capability.runner_device,
                "tolerance": {
                    "atol": capability.tolerance.atol,
                    "rtol": capability.tolerance.rtol,
                },
                "verification": verification.to_dict(),
                "registered": True,
                "origin": origin,
            }

            try:
                self._store.publish(fingerprint, staging, target, metadata)
            except ArtifactError as err:
                context.reasons.append(f"the artifact could not be published: {err}")
                return self._report(
                    context,
                    OptimizationStatus(
                        state=OptimizationState.failed,
                        backend=capability.key,
                        backend_label=capability.label,
                        artifact_format=capability.artifact_format,
                        fingerprint=fingerprint,
                        reason="; ".join(context.reasons),
                        verification=context.verification,
                        probes=context.probes,
                    ),
                )
        finally:
            self._store.discard_staging(staging)
            lock.release()

        self._store.enforce_size_cap(protect=(fingerprint,))

        return self._report(
            context,
            OptimizationStatus(
                state=OptimizationState.optimized,
                backend=capability.key,
                backend_label=capability.label,
                artifact_format=capability.artifact_format,
                source=ArtifactSource.cache,
                fingerprint=fingerprint,
                verification=context.verification,
                reason=(
                    "an optimized artifact was registered and verified; it is "
                    "reused the next time the model is loaded"
                ),
                probes=context.probes,
            ),
        )

    def _stage_artifact(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        source_path: str,
        staging: Path,
    ) -> Path:
        """Copy an artifact and its companion files into a staging directory."""
        fingerprint = context.fingerprint or ""
        published = self._store.artifact_file(
            fingerprint, capability, context.request.model_path
        )
        relative = os.path.relpath(published, self._store.artifact_dir(fingerprint))
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)

        source = Path(source_path)
        shutil.copyfile(source, target)

        # an OpenVINO IR artifact is an .xml plus its .bin, which have to
        # travel together
        companion = source.with_suffix(".bin")

        if companion != source and companion.is_file():
            shutil.copyfile(companion, target.with_suffix(".bin"))

        return target

    def report_locked_device(
        self, request: AdaptationRequest, device: str | None
    ) -> OptimizationStatus:
        """Report that a configured device leaves nothing for the adapter to do.

        A configured device is not probed. The backend is already chosen, so
        querying runtimes here would only add startup cost and native runtime
        calls to a load path that never needed them.
        """
        return self._report(
            None,
            OptimizationStatus(
                state=OptimizationState.not_optimized,
                device=str(device) if device else None,
                reason=(
                    f"the detector device is configured explicitly ({device}), so "
                    "hardware adaptation does not intervene"
                ),
            ),
            model_path=request.model_path,
        )

    def report_unadapted(self, detector_config: Any) -> OptimizationStatus:
        """Report probe diagnostics for a detector that loads its model itself."""
        detector_type = str(getattr(detector_config, "type", "") or "")
        model = getattr(detector_config, "model", None)
        model_path = getattr(model, "path", None) or getattr(
            detector_config, "model_path", None
        )
        candidates = capabilities_for_detector(detector_type)

        if not candidates:
            # An unknown detector type has no candidates to probe, and probing
            # every other backend's candidates would be misleading and would
            # load runtimes this detector never uses.
            return self._report(
                None,
                OptimizationStatus(
                    state=OptimizationState.not_optimized,
                    reason=(
                        f"the {detector_type or 'unknown'} detector loads its model "
                        "directly and takes no part in hardware adaptation"
                    ),
                ),
                model_path=str(model_path) if model_path else None,
            )

        source_format = source_format_for_path(model_path)
        report = self._probe_engine.probe(
            source_format,
            candidates=candidates,
            model_path=str(model_path) if model_path else None,
            model_type=getattr(model, "model_type", None),
        )
        probes = tuple(candidate.to_dict() for candidate in report.candidates)
        selected = report.selected

        if all(
            capability.probe_method == ProbeMethod.explicit_only
            for capability in candidates
        ):
            reason = (
                f"the {detector_type} detector is only used when it is configured "
                "explicitly and takes no part in hardware adaptation"
            )
        else:
            reason = (
                f"the {detector_type} detector loads its model directly, so "
                f"hardware adaptation only reports diagnostics; "
                f"{report.selection_reason}"
            )

        return self._report(
            None,
            OptimizationStatus(
                state=OptimizationState.not_optimized,
                backend=selected.key if selected else None,
                backend_label=selected.label if selected else None,
                reason=reason,
                probes=probes,
            ),
            model_path=str(model_path) if model_path else None,
        )

    # levels

    def _load_artifact(
        self, context: _LoadContext, capability: BackendCapability
    ) -> AdaptationResult:
        """Cached artifact, then export, then the original format, then CPU."""
        if not self._fingerprint(context, capability):
            return self._load_original(context, capability, OptimizationState.failed)

        artifact, level = self._obtain_artifact(context, capability)

        if artifact is None or level is None:
            return self._load_original(context, capability, OptimizationState.failed)

        runner, error = self._try_load(context, capability, str(artifact.artifact_path))

        if runner is not None:
            self._store.touch(artifact.fingerprint)
            return self._finish(
                context,
                capability,
                runner,
                state=OptimizationState.optimized,
                level=level,
                source=ArtifactSource.cache
                if level == LoadLevel.cache
                else ArtifactSource.auto_export,
            )

        self._store.discard(
            artifact.fingerprint, "the optimized artifact could not be loaded"
        )
        context.reasons.append(f"the optimized artifact failed to load: {error}")
        return self._load_original(context, capability, OptimizationState.failed)

    def _load_original(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        state: OptimizationState,
        initial_reason: str = "",
    ) -> AdaptationResult:
        """The original model format on the selected backend, then CPU."""
        runner, error = self._try_load(context, capability, context.request.model_path)

        if runner is not None:
            return self._finish(
                context,
                capability,
                runner,
                state=state,
                level=LoadLevel.original,
                initial_reason=initial_reason,
            )

        context.reasons.append(
            f"the original model format failed on {capability.label}: {error}"
        )
        return self._downgrade_to_cpu(context, capability, state, initial_reason)

    def _downgrade_to_cpu(
        self,
        context: _LoadContext,
        failed: BackendCapability,
        state: OptimizationState,
        initial_reason: str = "",
    ) -> AdaptationResult:
        """The last resort: the same model on the CPU backend."""
        cpu = cpu_capability(context.source_format)

        if cpu is None:
            self._fail(
                context,
                failed,
                "no CPU backend in this build can run a "
                f"{context.source_format or 'model of unknown format'}",
            )

        if cpu.key == failed.key:
            self._fail(context, failed, "")

        runner, error = self._try_load(context, cpu, context.request.model_path)

        if runner is None:
            context.reasons.append(
                f"the CPU backend failed to run the original model format: {error}"
            )
            self._fail(context, failed, "")

        return self._finish(
            context,
            cpu,
            runner,
            state=state,
            level=LoadLevel.cpu,
            initial_reason=initial_reason,
            prefix="downgraded to the CPU backend because ",
        )

    # artifacts

    def _fingerprint(
        self, context: _LoadContext, capability: BackendCapability
    ) -> bool:
        """Compute the artifact fingerprint, recording why it could not be."""
        try:
            digest = model_content_digest(
                context.request.model_path, context.source_format or ""
            )
        except OSError as err:
            context.reasons.append(f"the original model could not be read: {err}")
            return False

        inputs = FingerprintInputs(
            source_path=os.path.abspath(context.request.model_path),
            source_digest=digest,
            source_format=context.source_format or "",
            backend_key=capability.key,
            export_params=dict(capability.export_params),
            input_params=asdict(context.request.input_params),
            toolchain_versions=toolchain_versions(capability),
            device=capability.runner_device,
        )
        context.fingerprint = compute_fingerprint(inputs)
        context.source_digest = digest
        return True

    def _obtain_artifact(
        self, context: _LoadContext, capability: BackendCapability
    ) -> tuple[StoredArtifact | None, LoadLevel | None]:
        """A published artifact for this model, exporting one when needed."""
        fingerprint = context.fingerprint or ""
        digest = context.source_digest or ""
        directory = self._store.artifact_dir(fingerprint)

        if directory.exists():
            artifact = self._use_cached(context, capability, fingerprint, digest)

            if artifact is not None:
                return artifact, LoadLevel.cache

            return None, None

        return self._export(context, capability, fingerprint, digest)

    def _use_cached(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        fingerprint: str,
        digest: str,
    ) -> StoredArtifact | None:
        """Validate a published artifact, discarding it when it cannot be used."""
        artifact, why = self._store.validate(fingerprint, capability, digest)

        if artifact is None:
            self._store.discard(fingerprint, why)
            context.reasons.append(f"the cached artifact was discarded: {why}")
            return None

        context.verification = artifact.metadata.get("verification")
        return artifact

    def _export(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        fingerprint: str,
        digest: str,
    ) -> tuple[StoredArtifact | None, LoadLevel | None]:
        """Export, verify and publish an artifact under the cross-process lock."""
        available, why = toolchain_available(capability)

        if not available:
            context.reasons.append(f"the export toolchain is unavailable: {why}")
            return None, None

        lock = self._store.acquire(fingerprint, timeout=context.lock_timeout)

        if lock is None:
            context.reasons.append(
                "another process is exporting this artifact and the wait timed out"
            )
            return None, None

        try:
            # another process may have published the artifact while this one
            # waited for the lock, so the cache is checked again
            if self._store.artifact_dir(fingerprint).exists():
                artifact = self._use_cached(context, capability, fingerprint, digest)

                if artifact is not None:
                    return artifact, LoadLevel.cache

                return None, None

            return self._export_locked(context, capability, fingerprint, digest)
        finally:
            lock.release()

    def _export_locked(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        fingerprint: str,
        digest: str,
    ) -> tuple[StoredArtifact | None, LoadLevel | None]:
        request = context.request
        self._report(
            context,
            OptimizationStatus(
                state=OptimizationState.optimizing,
                backend=capability.key,
                backend_label=capability.label,
                artifact_format=capability.artifact_format,
                fingerprint=fingerprint,
                probes=context.probes,
            ),
        )

        staging = self._store.new_staging_dir(fingerprint)
        published_path = self._store.artifact_file(
            fingerprint, capability, request.model_path
        )
        relative = os.path.relpath(
            published_path, self._store.artifact_dir(fingerprint)
        )
        target = staging / relative

        try:
            result = call_with_timeout(
                lambda: export(
                    capability,
                    request.model_path,
                    target,
                    request.input_params,
                    staging,
                ),
                context.export_timeout,
                f"the {capability.label} export",
            )
        except (ExportError, OperationTimeout, OSError) as err:
            self._store.discard_staging(staging)
            context.reasons.append(f"the export failed: {err}")
            return None, None

        verification = self._verify(context, capability, target)
        context.verification = verification.to_dict()

        if not verification.passed:
            self._store.discard_staging(staging)
            context.reasons.append(
                f"equivalence verification failed: {verification.reason}"
            )
            return None, None

        metadata = {
            "fingerprint": fingerprint,
            "backend": capability.key,
            "backend_label": capability.label,
            "format": capability.artifact_format,
            "source": ArtifactSource.auto_export.value,
            "source_format": context.source_format,
            "source_model": {
                "path": os.path.abspath(request.model_path),
                "digest": digest,
                "model_id": context.model_id,
            },
            "export_params": dict(capability.export_params),
            "input_params": asdict(request.input_params),
            "toolchain_versions": result.toolchain_versions,
            "export_seconds": round(result.seconds, 3),
            "device": capability.runner_device,
            "tolerance": {
                "atol": capability.tolerance.atol,
                "rtol": capability.tolerance.rtol,
            },
            "verification": verification.to_dict(),
        }

        try:
            published = self._store.publish(fingerprint, staging, target, metadata)
        except ArtifactError as err:
            self._store.discard_staging(staging)
            context.reasons.append(f"the artifact could not be published: {err}")
            return None, None

        self._store.enforce_size_cap(protect=(fingerprint,))
        return published, LoadLevel.export

    # runners and verification

    def _try_load(
        self, context: _LoadContext, capability: BackendCapability, path: str
    ) -> tuple[Any | None, str]:
        """Construct a runner and prove it can run the fixed input.

        Every runtime failure has to fall back rather than block startup, which
        is why any exception from a backend is caught and turned into a reason.
        """
        try:
            runner = self._runner_factory(
                capability,
                path,
                context.request.model_type,
                context.request.device,
            )
        except Exception as err:
            logger.debug(
                "Unable to construct a %s runner for %s",
                capability.key,
                path,
                exc_info=True,
            )
            return None, f"{type(err).__name__}: {err}"

        try:
            self._trial_inference(runner, context.request.input_params)
        except Exception as err:
            logger.debug(
                "Trial inference failed on %s for %s",
                capability.key,
                path,
                exc_info=True,
            )
            return None, f"trial inference failed with {type(err).__name__}: {err}"

        return runner, ""

    def _trial_inference(self, runner: Any, params: ModelInputParams) -> None:
        """Run the fixed input once, which is the third probe stage.

        A runner that returns nothing ran no inference at all: OpenVINO
        swallows an inference error and returns an empty list, so an empty or
        missing result has to count as a failure instead of a usable backend.
        """
        tensor = build_fixed_input(params)
        inputs = build_runner_inputs(runner.get_input_names(), params, tensor)
        outputs = runner.run(inputs)

        if outputs is None or (isinstance(outputs, (list, tuple)) and not outputs):
            raise RuntimeError("the runner returned no output tensors")

    def _verify(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        artifact_path: Any,
    ) -> EquivalenceResult:
        """Compare the artifact's raw outputs against the original model."""
        params = context.request.input_params

        try:
            tensor = build_fixed_input(params)
        except (TypeError, ValueError) as err:
            return EquivalenceResult(
                passed=False,
                completed=False,
                reason=f"the verification input could not be built: {err}",
            )

        reference = self._reference_capability(context, capability)

        if reference is None:
            return EquivalenceResult(
                passed=False,
                completed=False,
                reason=(
                    "no backend in this build can run the original model for "
                    "verification"
                ),
            )

        try:
            reference_runner = self._runner_factory(
                reference,
                context.request.model_path,
                context.request.model_type,
                context.request.device,
            )
            artifact_runner = self._runner_factory(
                capability,
                str(artifact_path),
                context.request.model_type,
                context.request.device,
            )
            inputs = EquivalenceInputs(
                reference=build_runner_inputs(
                    reference_runner.get_input_names(), params, tensor
                ),
                artifact=build_runner_inputs(
                    artifact_runner.get_input_names(), params, tensor
                ),
            )
        except Exception as err:
            logger.debug("Unable to prepare verification runners", exc_info=True)
            return EquivalenceResult(
                passed=False,
                completed=False,
                reason=(
                    "the verification runners could not be prepared: "
                    f"{type(err).__name__}: {err}"
                ),
            )

        return verify(
            lambda values: reference_runner.run(values),
            lambda values: artifact_runner.run(values),
            inputs,
            capability.tolerance,
        )

    def _reference_capability(
        self, context: _LoadContext, capability: BackendCapability
    ) -> BackendCapability | None:
        """The backend the original model is compared on.

        A backend that loads the original format itself is the closest
        reference. Otherwise the CPU backend is used, which is reproducible and
        always runs the model exactly as it was supplied.
        """
        if capability.loads_directly(context.source_format):
            return capability

        cpu = cpu_capability(context.source_format)

        if cpu is not None:
            probe = context.report.candidate(cpu.key)

            if probe is None or probe.available:
                return cpu

        for candidate in context.report.candidates:
            if not candidate.available:
                continue

            other = capability_for(candidate.key)

            if other is not None and other.loads_directly(context.source_format):
                return other

        return cpu

    # reporting

    def _context(self, request: AdaptationRequest) -> _LoadContext:
        runtime = get_runtime()
        auto_optimize = (
            request.auto_optimize
            if request.auto_optimize is not None
            else runtime.auto_optimize
        )
        source_format = request.source_format or source_format_for_path(
            request.model_path
        )
        report = self._probe_engine.probe(
            source_format,
            refresh=request.refresh_probes,
            direct_only=not auto_optimize,
            model_path=request.model_path,
            model_type=request.model_type,
            require_runner=True,
        )

        return _LoadContext(
            request=request,
            source_format=source_format,
            report=report,
            probes=tuple(candidate.to_dict() for candidate in report.candidates),
            auto_optimize=auto_optimize,
            export_timeout=(
                self._export_timeout
                if self._export_timeout is not None
                else runtime.export_timeout
            ),
            lock_timeout=(
                self._lock_timeout
                if self._lock_timeout is not None
                else runtime.lock_timeout
            ),
            model_id=request.model_id or model_id_for_path(request.model_path),
        )

    def _report(
        self,
        context: _LoadContext | None,
        status: OptimizationStatus,
        *,
        model_path: str | None = None,
    ) -> OptimizationStatus:
        """Report a status and record the path the load order took in the log."""
        logger.info(
            "Hardware adaptation for %s: %s on %s, level %s, source %s, reason %s",
            (context.request.model_path if context is not None else model_path)
            or "the model",
            status.state.value,
            status.backend or "none",
            status.load_level.value if status.load_level else "none",
            status.source.value if status.source else "none",
            status.reason or "none",
        )
        self._reporter(status)
        return status

    def _finish(
        self,
        context: _LoadContext,
        capability: BackendCapability,
        runner: Any,
        *,
        state: OptimizationState,
        level: LoadLevel,
        source: ArtifactSource | None = None,
        initial_reason: str = "",
        prefix: str = "",
    ) -> AdaptationResult:
        reason = initial_reason

        if context.reasons:
            failures = "; ".join(context.reasons)
            reason = f"{prefix}{failures}" if prefix else failures

            if initial_reason:
                reason = f"{initial_reason}; {reason}"

        artifact_level = level in (LoadLevel.cache, LoadLevel.export)
        status = self._report(
            context,
            OptimizationStatus(
                state=state,
                backend=capability.key,
                backend_label=capability.label,
                artifact_format=capability.artifact_format if artifact_level else None,
                source=source,
                reason=reason,
                load_level=level,
                device=getattr(runner, "device_name", None),
                fingerprint=context.fingerprint if artifact_level else None,
                # a failed verification explains a fallback, so it is kept on
                # the status even when the original format ended up running
                verification=context.verification,
                probes=context.probes,
            ),
        )

        if self._record_devices:
            from myVision.detectors.detection_runners import record_loaded_device

            record_loaded_device(
                context.request.model_path,
                context.request.model_type,  # type: ignore[arg-type]
                getattr(runner, "device_name", ""),
            )

        return AdaptationResult(
            runner=runner,
            status=status,
            capability=capability,
            level=level,
            report=context.report,
        )

    def _fail(
        self,
        context: _LoadContext,
        capability: BackendCapability | None,
        reason: str,
    ) -> NoReturn:
        """Report that no level could run the model and raise, as before."""
        if reason:
            context.reasons.append(reason)

        message = "; ".join(context.reasons)
        self._report(
            context,
            OptimizationStatus(
                state=OptimizationState.failed,
                backend=capability.key if capability else None,
                backend_label=capability.label if capability else None,
                reason=message,
                verification=context.verification,
                probes=context.probes,
            ),
        )
        raise AdaptationError(
            f"no level of the load order could run {context.request.model_path}: "
            f"{message}"
        )


def load_adapted_runner(
    model_path: str,
    device: str | None,
    model_type: str,
    request: AdaptationRequest,
    **kwargs: Any,
) -> Any:
    """The entry point ``get_optimized_runner`` uses when a plugin adapts.

    A configured device keeps priority, so the existing selection runs and only
    the probe diagnostics are reported.
    """
    chain = AdaptationChain()

    if device_is_locked(device):
        chain.report_locked_device(request, device)

        from myVision.detectors.detection_runners import get_optimized_runner

        return get_optimized_runner(model_path, device, model_type, **kwargs)

    return chain.load(request).runner


def report_unadapted_detector(detector_config: Any) -> None:
    """Report diagnostics for a detector that does not use the adapter."""
    if get_runtime().last_status is not None:
        return

    try:
        AdaptationChain().report_unadapted(detector_config)
    except Exception:
        logger.debug("Unable to report hardware adaptation diagnostics", exc_info=True)
