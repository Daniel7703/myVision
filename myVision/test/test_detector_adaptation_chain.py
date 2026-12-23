"""Tests for the fixed load order, fallback, downgrade, adoption and reporting."""

import os
import tempfile
import time
import unittest
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np

from myVision.detectors.adaptation import chain as chain_module
from myVision.detectors.adaptation.artifacts import (
    METADATA_FILE,
    STAGING_SUBDIR,
    ArtifactStore,
)
from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    SkipReason,
    capability_for,
)
from myVision.detectors.adaptation.chain import (
    AdaptationChain,
    AdaptationError,
    AdaptationRequest,
    detector_adapts,
    device_is_locked,
    register_adapting_detector,
)
from myVision.detectors.adaptation.equivalence import (
    ModelInputParams,
    build_fixed_input,
)
from myVision.detectors.adaptation.exporters import ExportError, ExportResult
from myVision.detectors.adaptation.probes import CandidateProbe, ProbeReport
from myVision.detectors.adaptation.runtime import (
    AdaptationRuntime,
    install_runtime,
    reset_runtime,
)
from myVision.detectors.adaptation.status import (
    ArtifactSource,
    LoadLevel,
    OptimizationState,
    OptimizationStatus,
    StatusChannel,
    create_status_buffer,
    read_status,
)

MODEL_BYTES = b"original-model-bytes"
ARTIFACT_BYTES = b"optimized-artifact-bytes"
COMPANION_BYTES = b"optimized-artifact-weights"
TOOLCHAIN_VERSIONS = {"fake-toolchain": "1.2.3"}
ACCELERATED_KEY = "openvino:GPU"
CPU_KEY = "onnx:cpu"


def _capability(key: str) -> BackendCapability:
    capability = capability_for(key)

    if capability is None:
        raise RuntimeError(f"the capability table no longer declares the {key} backend")

    return capability


def _params() -> ModelInputParams:
    return ModelInputParams(
        width=8,
        height=6,
        input_tensor="nhwc",
        input_pixel_format="rgb",
        input_dtype="int",
        model_type="ssd",
    )


@dataclass
class FakeRunner:
    """A runner whose output only depends on the input it was given."""

    path: str
    device_name: str = "fake-device"
    offset: float = 0.0
    fail_runs: int = 0
    runs: int = 0
    inputs: list[np.ndarray] = field(default_factory=list)
    outputs: list[np.ndarray] = field(default_factory=list)

    def get_input_names(self) -> list[str]:
        return ["images"]

    def run(self, inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.runs += 1

        if self.runs <= self.fail_runs:
            raise RuntimeError("the fake runtime could not run the model")

        tensor = next(iter(inputs.values()))
        self.inputs.append(np.array(tensor, copy=True))
        output = np.array([float(tensor.mean()) + self.offset], dtype=np.float32)
        self.outputs.append(output)
        return [output]


@dataclass
class FakeRunnerFactory:
    """Builds fake runners and records which backend loaded which file."""

    original_path: str
    fail_build: set[tuple[str, str]] = field(default_factory=set)
    fail_runs: dict[tuple[str, str], int] = field(default_factory=dict)
    artifact_offset: float = 0.0
    calls: list[tuple[str, str]] = field(default_factory=list)
    runners: list[FakeRunner] = field(default_factory=list)

    def __call__(
        self,
        capability: BackendCapability,
        path: str,
        model_type: str | None,
        device: str | None,
    ) -> FakeRunner:
        kind = "original" if path == self.original_path else "artifact"
        self.calls.append((capability.key, kind))

        if (capability.key, kind) in self.fail_build:
            raise RuntimeError(f"the fake {capability.key} runner could not be built")

        runner = FakeRunner(
            path,
            offset=self.artifact_offset if kind == "artifact" else 0.0,
            fail_runs=self.fail_runs.get((capability.key, kind), 0),
        )
        self.runners.append(runner)
        return runner


class StubProbeEngine:
    """A probe engine whose outcomes are declared instead of measured."""

    def __init__(
        self,
        chain: Sequence[BackendCapability],
        available: set[str],
        reason: str = "not available in this test",
    ) -> None:
        self.chain = tuple(chain)
        self.available = set(available)
        self.reason = reason
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "source_format": source_format,
                "refresh": refresh,
                "candidates": None
                if candidates is None
                else tuple(capability.key for capability in candidates),
                "direct_only": direct_only,
                "model_path": model_path,
                "model_type": model_type,
                "require_runner": require_runner,
            }
        )
        chain = tuple(candidates) if candidates is not None else self.chain
        probes = tuple(
            CandidateProbe(
                key=capability.key,
                label=capability.label,
                detector=capability.detector,
                accelerated=capability.accelerated,
                available=capability.key in self.available,
                reason=(
                    capability.availability_basis
                    if capability.key in self.available
                    else self.reason
                ),
                reason_kind=None
                if capability.key in self.available
                else SkipReason.device_absent,
            )
            for capability in chain
        )
        selected = next(
            (
                capability
                for capability, probe in zip(chain, probes)
                if probe.available and capability.accelerated
            ),
            None,
        )

        if selected is None:
            selected = next(
                (
                    capability
                    for capability, probe in zip(chain, probes)
                    if probe.available
                ),
                None,
            )

        if selected is None:
            selection_reason = "no backend can run this model"
        elif selected.accelerated:
            selection_reason = f"{selected.label} is available"
        else:
            selection_reason = (
                "no accelerated backend is usable, running on the CPU backend"
            )

        return ProbeReport(
            source_format=source_format,
            candidates=probes,
            selected=selected,
            selection_reason=selection_reason,
        )


def _fake_export(
    capability: BackendCapability,
    source_path: str | Path,
    target_path: str | Path,
    params: ModelInputParams,
    staging: Path,
) -> ExportResult:
    """Write an artifact where the chain asked for it and nothing else."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(ARTIFACT_BYTES)

    return ExportResult(
        artifact_path=target,
        toolchain_versions=dict(TOOLCHAIN_VERSIONS),
        seconds=0.25,
    )


class _ChainTestCase(unittest.TestCase):
    def setUp(self) -> None:
        reset_runtime()
        self.addCleanup(reset_runtime)

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.model_path = str(self.root / "model.onnx")
        Path(self.model_path).write_bytes(MODEL_BYTES)

        self.incoming_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.incoming_directory.cleanup)
        self.incoming = Path(self.incoming_directory.name)

        self.store = ArtifactStore(root=self.root / "optimized")
        self.statuses: list[OptimizationStatus] = []
        self.factory = FakeRunnerFactory(original_path=self.model_path)
        self.engine = StubProbeEngine(
            (_capability(ACCELERATED_KEY), _capability(CPU_KEY)),
            available={ACCELERATED_KEY, CPU_KEY},
        )
        self.export_calls: list[tuple[str, str]] = []

    def chain(self, **kwargs: Any) -> AdaptationChain:
        kwargs.setdefault("reporter", self.statuses.append)
        kwargs.setdefault("record_devices", False)
        kwargs.setdefault("export_timeout", 5.0)
        kwargs.setdefault("lock_timeout", 1)
        kwargs.setdefault("store", self.store)
        return AdaptationChain(
            probe_engine=self.engine,
            runner_factory=self.factory,
            **kwargs,
        )

    def request(self, **kwargs: Any) -> AdaptationRequest:
        kwargs.setdefault("model_path", self.model_path)
        kwargs.setdefault("input_params", _params())
        kwargs.setdefault("model_type", "ssd")
        return AdaptationRequest(**kwargs)

    def _counting_export(
        self, export: Callable[..., ExportResult] = _fake_export
    ) -> Callable[..., ExportResult]:
        def counted(*args: Any, **kwargs: Any) -> ExportResult:
            self.export_calls.append((str(args[0]), str(args[1])))
            return export(*args, **kwargs)

        return counted

    @contextmanager
    def patched(
        self,
        *,
        export: Callable[..., ExportResult] | None = None,
        toolchain: tuple[bool, str] = (True, ""),
        versions: dict[str, str] | None = None,
    ) -> Iterator[None]:
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(chain_module, "export", export or self._counting_export())
            )
            stack.enter_context(
                patch.object(
                    chain_module, "toolchain_available", lambda capability: toolchain
                )
            )
            stack.enter_context(
                patch.object(
                    chain_module,
                    "toolchain_versions",
                    lambda capability: dict(versions or TOOLCHAIN_VERSIONS),
                )
            )
            yield

    def staging_leftovers(self) -> list[str]:
        staging = self.store.root / STAGING_SUBDIR

        if not staging.is_dir():
            return []

        return sorted(os.listdir(staging))

    def assert_original_model_untouched(self, *allowed: str) -> None:
        entries = set(os.listdir(self.root))
        self.assertEqual(Path(self.model_path).read_bytes(), MODEL_BYTES)
        self.assertTrue(
            entries <= {"model.onnx", "optimized", *allowed},
            f"unexpected entries next to the original model: {sorted(entries)}",
        )

    def assert_nothing_published(self) -> None:
        self.assertEqual(self.store.list_fingerprints(), [])
        self.assertEqual(self.staging_leftovers(), [])


class TestLoadOrder(_ChainTestCase):
    def test_a_published_artifact_is_loaded_from_the_cache_without_exporting(
        self,
    ) -> None:
        with self.patched():
            first = self.chain().load(self.request())
            second = self.chain().load(self.request())

        self.assertEqual(first.level, LoadLevel.export)
        self.assertEqual(first.status.source, ArtifactSource.auto_export)
        self.assertEqual(second.level, LoadLevel.cache)
        self.assertEqual(second.status.state, OptimizationState.optimized)
        self.assertEqual(second.status.source, ArtifactSource.cache)
        self.assertEqual(second.status.artifact_format, "openvino-ir")
        self.assertEqual(second.status.backend, ACCELERATED_KEY)
        self.assertEqual(second.status.fingerprint, first.status.fingerprint)
        self.assertEqual(len(self.export_calls), 1)
        self.assertEqual(len(self.store.list_fingerprints()), 1)

    def test_an_export_is_published_with_the_metadata_of_the_artifact(self) -> None:
        with self.patched():
            result = self.chain().load(self.request())

        fingerprint = result.status.fingerprint
        self.assertIsNotNone(fingerprint)
        metadata = self.store.read_metadata(str(fingerprint))
        self.assertIsNotNone(metadata)
        assert metadata is not None
        self.assertEqual(metadata["fingerprint"], fingerprint)
        self.assertEqual(metadata["backend"], ACCELERATED_KEY)
        self.assertEqual(metadata["format"], "openvino-ir")
        self.assertEqual(metadata["source"], ArtifactSource.auto_export.value)
        self.assertEqual(metadata["source_format"], "onnx")
        self.assertEqual(metadata["source_model"]["path"], self.model_path)
        self.assertEqual(metadata["toolchain_versions"], TOOLCHAIN_VERSIONS)
        self.assertEqual(metadata["export_seconds"], 0.25)
        self.assertEqual(metadata["device"], "GPU")
        self.assertTrue(metadata["verification"]["passed"])
        self.assertEqual(metadata["verification"]["max_abs_diff"], 0.0)
        self.assertEqual(metadata["tolerance"]["atol"], 0.005)
        artifact = self.store.artifact_dir(str(fingerprint)) / metadata["artifact_file"]
        self.assertTrue(artifact.is_file())
        self.assertEqual(artifact.read_bytes(), ARTIFACT_BYTES)
        self.assert_original_model_untouched()
        self.assertEqual(self.staging_leftovers(), [])

    def test_a_missing_toolchain_falls_back_to_the_original_format(self) -> None:
        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertEqual(result.status.backend, ACCELERATED_KEY)
        self.assertIn("the export toolchain is unavailable", result.status.reason)
        self.assertIn("the fake toolkit is not importable", result.status.reason)
        self.assertEqual(self.export_calls, [])
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_a_lock_held_by_another_process_falls_back_to_the_original_format(
        self,
    ) -> None:
        def failing_export(*args: Any, **kwargs: Any) -> ExportResult:
            raise ExportError("the fake converter refused the model")

        # the first load learns the fingerprint of this model and backend
        # without publishing anything
        with self.patched(export=failing_export):
            self.chain().load(self.request())

        fingerprint = next(
            status.fingerprint for status in self.statuses if status.fingerprint
        )
        holder = self.store.acquire(fingerprint, timeout=5)
        self.assertIsNotNone(holder)
        assert holder is not None
        self.addCleanup(holder.release)
        self.statuses.clear()

        with self.patched():
            result = self.chain(lock_timeout=0).load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertEqual(result.status.backend, ACCELERATED_KEY)
        self.assertIn(
            "another process is exporting this artifact and the wait timed out",
            result.status.reason,
        )
        self.assertEqual(self.export_calls, [])
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_a_failed_export_falls_back_and_leaves_nothing_behind(self) -> None:
        def failing_export(*args: Any, **kwargs: Any) -> ExportResult:
            raise ExportError("the fake converter refused the model")

        with self.patched(export=failing_export):
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertIn(
            "the export failed: the fake converter refused the model",
            result.status.reason,
        )
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_an_export_that_runs_out_of_time_falls_back(self) -> None:
        def slow_export(*args: Any, **kwargs: Any) -> ExportResult:
            time.sleep(1.0)
            return _fake_export(*args, **kwargs)

        with self.patched(export=slow_export):
            result = self.chain(export_timeout=0.05).load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertIn("did not finish within 0.05 seconds", result.status.reason)
        self.assert_nothing_published()

    def test_an_artifact_that_is_not_equivalent_is_never_adopted(self) -> None:
        self.factory.artifact_offset = 1.0

        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertIn("equivalence verification failed", result.status.reason)
        self.assertIsNotNone(result.status.verification)
        assert result.status.verification is not None
        self.assertFalse(result.status.verification["passed"])
        self.assertTrue(result.status.verification["completed"])
        self.assertEqual(result.status.verification["max_abs_diff"], 1.0)
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_a_verification_that_cannot_complete_falls_back(self) -> None:
        self.factory.fail_runs[(ACCELERATED_KEY, "artifact")] = 1

        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertIsNotNone(result.status.verification)
        assert result.status.verification is not None
        self.assertFalse(result.status.verification["passed"])
        self.assertFalse(result.status.verification["completed"])
        self.assert_nothing_published()

    def test_an_unloadable_cached_artifact_is_discarded_without_re_exporting(
        self,
    ) -> None:
        with self.patched():
            first = self.chain().load(self.request())

        self.factory.fail_build.add((ACCELERATED_KEY, "artifact"))

        with self.patched():
            second = self.chain().load(self.request())

        self.assertEqual(first.level, LoadLevel.export)
        self.assertEqual(second.level, LoadLevel.original)
        self.assertEqual(second.status.state, OptimizationState.failed)
        self.assertIn("the optimized artifact failed to load", second.status.reason)
        self.assertEqual(len(self.export_calls), 1)
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_a_corrupt_cached_artifact_is_discarded_and_the_original_runs(self) -> None:
        with self.patched():
            first = self.chain().load(self.request())

        fingerprint = str(first.status.fingerprint)
        metadata_path = self.store.artifact_dir(fingerprint) / METADATA_FILE
        metadata_path.write_text("{not json", encoding="utf-8")

        with self.patched():
            second = self.chain().load(self.request())

        self.assertEqual(second.level, LoadLevel.original)
        self.assertEqual(second.status.state, OptimizationState.failed)
        self.assertIn("the cached artifact was discarded", second.status.reason)
        self.assertEqual(len(self.export_calls), 1)
        self.assert_nothing_published()

    def test_changed_model_content_never_reuses_the_previous_artifact(self) -> None:
        with self.patched():
            first = self.chain().load(self.request())

        Path(self.model_path).write_bytes(b"a different model")

        with self.patched():
            second = self.chain().load(self.request())

        self.assertEqual(first.level, LoadLevel.export)
        self.assertEqual(second.level, LoadLevel.export)
        self.assertNotEqual(first.status.fingerprint, second.status.fingerprint)
        self.assertEqual(len(self.export_calls), 2)
        self.assertEqual(len(self.store.list_fingerprints()), 2)

    def test_a_failing_accelerated_backend_downgrades_to_the_cpu_backend(self) -> None:
        self.factory.fail_runs[(ACCELERATED_KEY, "original")] = 1

        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.cpu)
        self.assertEqual(result.status.state, OptimizationState.failed)
        self.assertEqual(result.status.backend, CPU_KEY)
        self.assertEqual(result.capability.key, CPU_KEY)
        self.assertTrue(
            result.status.reason.startswith("downgraded to the CPU backend because ")
        )
        self.assertIn("the export toolchain is unavailable", result.status.reason)
        self.assertIn(
            f"the original model format failed on {_capability(ACCELERATED_KEY).label}",
            result.status.reason,
        )

    def test_the_cpu_backend_is_not_used_while_the_accelerated_backend_runs(
        self,
    ) -> None:
        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.export)
        self.assertEqual(result.capability.key, ACCELERATED_KEY)
        self.assertNotIn(CPU_KEY, [key for key, _kind in self.factory.calls])

    def test_a_model_no_level_can_run_raises_the_startup_failure(self) -> None:
        self.factory.fail_build.add((ACCELERATED_KEY, "original"))
        self.factory.fail_build.add((CPU_KEY, "original"))

        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            with self.assertRaises(AdaptationError) as raised:
                self.chain().load(self.request())

        self.assertIn(self.model_path, str(raised.exception))
        self.assertEqual(self.statuses[-1].state, OptimizationState.failed)
        self.assertIn("the CPU backend failed", self.statuses[-1].reason)
        self.assert_nothing_published()

    def test_a_backend_without_an_artifact_runs_the_original_format(self) -> None:
        self.engine = StubProbeEngine(
            (_capability("onnx:cuda"), _capability(CPU_KEY)),
            available={"onnx:cuda", CPU_KEY},
        )

        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.not_optimized)
        self.assertEqual(result.status.backend, "onnx:cuda")
        self.assertIn("has no optimized artifact", result.status.reason)
        self.assertEqual(self.export_calls, [])
        self.assert_nothing_published()

    def test_a_cpu_selection_reports_why_no_accelerated_backend_was_chosen(
        self,
    ) -> None:
        self.engine = StubProbeEngine(
            (_capability(ACCELERATED_KEY), _capability(CPU_KEY)),
            available={CPU_KEY},
        )

        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.not_optimized)
        self.assertEqual(result.status.backend, CPU_KEY)
        self.assertIn("no accelerated backend is usable", result.status.reason)
        self.assertEqual(self.export_calls, [])

    def test_the_load_order_never_writes_next_to_the_original_model(self) -> None:
        with self.patched():
            self.chain().load(self.request())

        self.assert_original_model_untouched()


class TestAutoOptimizeSwitch(_ChainTestCase):
    def test_a_disabled_switch_loads_the_original_format_and_exports_nothing(
        self,
    ) -> None:
        with self.patched():
            result = self.chain().load(self.request(auto_optimize=False))

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.not_optimized)
        self.assertEqual(result.status.backend, ACCELERATED_KEY)
        self.assertIn("automatic optimization is disabled", result.status.reason)
        self.assertEqual(self.export_calls, [])
        self.assert_nothing_published()
        self.assertTrue(self.engine.calls[-1]["direct_only"])

    def test_a_disabled_switch_never_loads_a_published_artifact(self) -> None:
        with self.patched():
            self.chain().load(self.request())

        before = len(self.factory.calls)

        with self.patched():
            result = self.chain().load(self.request(auto_optimize=False))

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.not_optimized)
        self.assertEqual(self.factory.calls[before:], [(ACCELERATED_KEY, "original")])

    def test_the_switch_defaults_to_enabled(self) -> None:
        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.export)
        self.assertEqual(result.status.state, OptimizationState.optimized)

    def test_the_process_runtime_switch_is_honored(self) -> None:
        install_runtime(AdaptationRuntime(auto_optimize=False))

        with self.patched():
            result = self.chain().load(self.request())

        self.assertEqual(result.level, LoadLevel.original)
        self.assertEqual(result.status.state, OptimizationState.not_optimized)
        self.assertEqual(self.export_calls, [])

    def test_a_request_overrides_the_process_runtime_switch(self) -> None:
        install_runtime(AdaptationRuntime(auto_optimize=False))

        with self.patched():
            result = self.chain().load(self.request(auto_optimize=True))

        self.assertEqual(result.level, LoadLevel.export)
        self.assertEqual(result.status.state, OptimizationState.optimized)


class TestStatusReporting(_ChainTestCase):
    def test_the_optimizing_state_is_reported_before_the_export(self) -> None:
        with self.patched():
            self.chain().load(self.request())

        self.assertEqual(
            [status.state for status in self.statuses],
            [OptimizationState.optimizing, OptimizationState.optimized],
        )
        self.assertEqual(self.statuses[0].fingerprint, self.statuses[1].fingerprint)

    def test_the_final_status_explains_the_backend_format_source_and_level(
        self,
    ) -> None:
        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            self.chain().load(self.request())

        status = self.statuses[-1]
        self.assertEqual(status.state, OptimizationState.failed)
        self.assertEqual(status.backend, ACCELERATED_KEY)
        self.assertEqual(status.backend_label, _capability(ACCELERATED_KEY).label)
        self.assertIsNone(status.artifact_format)
        self.assertIsNone(status.source)
        self.assertEqual(status.load_level, LoadLevel.original)
        self.assertEqual(status.device, "fake-device")
        self.assertIn("the export toolchain is unavailable", status.reason)

    def test_probe_diagnostics_are_reported_for_every_candidate(self) -> None:
        self.engine = StubProbeEngine(
            (_capability(ACCELERATED_KEY), _capability(CPU_KEY)),
            available={CPU_KEY},
        )

        with self.patched():
            self.chain().load(self.request())

        probes = self.statuses[-1].probes
        self.assertEqual([probe["key"] for probe in probes], [ACCELERATED_KEY, CPU_KEY])
        self.assertFalse(probes[0]["available"])
        self.assertEqual(probes[0]["reason"], self.engine.reason)
        self.assertEqual(probes[0]["reason_kind"], SkipReason.device_absent.value)
        self.assertTrue(probes[1]["available"])

    def test_the_status_reaches_the_cross_process_channel(self) -> None:
        buffer = create_status_buffer()
        install_runtime(AdaptationRuntime(channel=StatusChannel(buffer)))

        with self.patched():
            self.chain(reporter=None).load(self.request())

        reported = read_status(buffer)
        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.optimized)
        self.assertEqual(reported.backend, ACCELERATED_KEY)
        self.assertEqual(reported.source, ArtifactSource.auto_export)
        self.assertEqual(reported.load_level, LoadLevel.export)
        self.assertEqual(len(reported.probes), 2)

    def test_a_fallback_status_reaches_the_cross_process_channel(self) -> None:
        buffer = create_status_buffer()
        install_runtime(AdaptationRuntime(channel=StatusChannel(buffer)))

        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            self.chain(reporter=None).load(self.request())

        reported = read_status(buffer)
        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.failed)
        self.assertIn("the fake toolkit is not importable", reported.reason)

    def test_a_configured_device_is_reported_without_probing(self) -> None:
        status = self.chain().report_locked_device(self.request(), "GPU")

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertEqual(status.device, "GPU")
        self.assertIn("configured explicitly", status.reason)
        self.assertEqual(status.probes, ())
        self.assertEqual(self.engine.calls, [])

    def test_a_detector_that_loads_its_own_model_reports_diagnostics(self) -> None:
        detector_config = SimpleNamespace(
            type="openvino",
            model=SimpleNamespace(path=self.model_path, model_type="ssd"),
        )
        status = self.chain().report_unadapted(detector_config)

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("loads its model directly", status.reason)
        self.assertEqual(
            self.engine.calls[-1]["candidates"],
            ("openvino:GPU", "openvino:NPU", "openvino:CPU"),
        )
        self.assertEqual(len(status.probes), 3)

    def test_an_unknown_detector_type_is_reported_without_probing(self) -> None:
        status = self.chain().report_unadapted(SimpleNamespace(type="", model=None))

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("takes no part in hardware adaptation", status.reason)
        self.assertEqual(status.probes, ())
        self.assertEqual(self.engine.calls, [])


class TestGenerate(_ChainTestCase):
    def test_generate_exports_and_verifies_without_loading_a_detector(self) -> None:
        with self.patched():
            status = self.chain().generate(self.request())

        self.assertEqual(status.state, OptimizationState.optimized)
        self.assertEqual(status.source, ArtifactSource.auto_export)
        self.assertEqual(status.load_level, LoadLevel.export)
        self.assertEqual(status.artifact_format, "openvino-ir")
        self.assertEqual(
            self.factory.calls,
            [(ACCELERATED_KEY, "original"), (ACCELERATED_KEY, "artifact")],
        )
        self.assertEqual(len(self.store.list_fingerprints()), 1)
        self.assert_original_model_untouched()

    def test_generate_reuses_a_published_artifact(self) -> None:
        with self.patched():
            self.chain().generate(self.request())
            status = self.chain().generate(self.request())

        self.assertEqual(status.state, OptimizationState.optimized)
        self.assertEqual(status.source, ArtifactSource.cache)
        self.assertEqual(status.load_level, LoadLevel.cache)
        self.assertEqual(len(self.export_calls), 1)
        # the second call only read the published artifact, so no runner was built
        self.assertEqual(
            self.factory.calls,
            [(ACCELERATED_KEY, "original"), (ACCELERATED_KEY, "artifact")],
        )

    def test_generate_publishes_nothing_when_the_switch_is_disabled(self) -> None:
        with self.patched():
            status = self.chain().generate(self.request(auto_optimize=False))

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("automatic optimization is disabled", status.reason)
        self.assertEqual(self.export_calls, [])
        self.assert_nothing_published()

    def test_generate_publishes_nothing_for_a_backend_without_an_artifact(self) -> None:
        self.engine = StubProbeEngine(
            (_capability("onnx:cuda"), _capability(CPU_KEY)),
            available={"onnx:cuda", CPU_KEY},
        )

        with self.patched():
            status = self.chain().generate(self.request())

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("has no optimized artifact to export", status.reason)
        self.assert_nothing_published()

    def test_generate_reports_a_missing_toolchain_as_a_failure(self) -> None:
        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            status = self.chain().generate(self.request())

        self.assertEqual(status.state, OptimizationState.failed)
        self.assertIn("the export toolchain is unavailable", status.reason)
        self.assert_nothing_published()

    def test_generate_reports_a_model_no_backend_can_run(self) -> None:
        self.engine = StubProbeEngine(
            (_capability(ACCELERATED_KEY), _capability(CPU_KEY)), available=set()
        )

        with self.patched():
            status = self.chain().generate(self.request())

        self.assertEqual(status.state, OptimizationState.failed)
        self.assertIn("no backend can run this model", status.reason)
        self.assert_nothing_published()


class TestAdopt(_ChainTestCase):
    def _incoming_artifact(self, name: str = "incoming.xml") -> Path:
        artifact = self.incoming / name
        artifact.write_bytes(ARTIFACT_BYTES)

        if artifact.suffix == ".xml":
            artifact.with_suffix(".bin").write_bytes(COMPANION_BYTES)

        return artifact

    def test_a_verified_artifact_is_published_and_reused_by_the_next_load(self) -> None:
        artifact = self._incoming_artifact()

        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability(ACCELERATED_KEY),
                str(artifact),
                origin="path",
            )
            result = self.chain().load(self.request())

        self.assertEqual(status.state, OptimizationState.optimized)
        self.assertEqual(status.source, ArtifactSource.cache)
        self.assertEqual(status.fingerprint, result.status.fingerprint)
        self.assertEqual(result.level, LoadLevel.cache)
        self.assertEqual(result.status.source, ArtifactSource.cache)
        self.assertEqual(self.export_calls, [])

        fingerprint = str(status.fingerprint)
        metadata = self.store.read_metadata(fingerprint)
        self.assertIsNotNone(metadata)
        assert metadata is not None
        self.assertTrue(metadata["registered"])
        self.assertEqual(metadata["origin"], "path")
        self.assertEqual(metadata["backend"], ACCELERATED_KEY)
        self.assertTrue(metadata["verification"]["passed"])
        published = self.store.artifact_dir(fingerprint) / metadata["artifact_file"]
        self.assertEqual(published.read_bytes(), ARTIFACT_BYTES)
        self.assertEqual(published.with_suffix(".bin").read_bytes(), COMPANION_BYTES)
        self.assertEqual(artifact.read_bytes(), ARTIFACT_BYTES)
        self.assert_original_model_untouched()
        self.assertEqual(self.staging_leftovers(), [])

    def test_an_artifact_that_is_not_equivalent_is_not_published(self) -> None:
        self.factory.artifact_offset = 1.0

        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability(ACCELERATED_KEY),
                str(self._incoming_artifact()),
            )

        self.assertEqual(status.state, OptimizationState.failed)
        self.assertIn("equivalence verification failed", status.reason)
        self.assertIsNotNone(status.verification)
        assert status.verification is not None
        self.assertFalse(status.verification["passed"])
        self.assert_nothing_published()
        self.assert_original_model_untouched()

    def test_an_artifact_that_cannot_be_staged_is_reported(self) -> None:
        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability(ACCELERATED_KEY),
                str(self.incoming / "missing.xml"),
            )

        self.assertEqual(status.state, OptimizationState.failed)
        self.assertIn("the artifact could not be staged", status.reason)
        self.assert_nothing_published()

    def test_a_backend_that_is_not_available_publishes_nothing(self) -> None:
        self.engine.available = {CPU_KEY}

        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability(ACCELERATED_KEY),
                str(self._incoming_artifact()),
            )

        self.assertEqual(status.state, OptimizationState.failed)
        self.assertIn("is not available on this host", status.reason)
        self.assertIn(self.engine.reason, status.reason)
        self.assert_nothing_published()

    def test_a_cpu_backend_publishes_nothing(self) -> None:
        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability("openvino:CPU"),
                str(self._incoming_artifact()),
            )

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("is a CPU backend", status.reason)
        self.assert_nothing_published()

    def test_a_backend_without_an_artifact_publishes_nothing(self) -> None:
        with self.patched():
            status = self.chain().adopt(
                self.request(),
                _capability("onnx:cuda"),
                str(self._incoming_artifact("incoming.onnx")),
            )

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("has no optimized artifact to adopt", status.reason)
        self.assert_nothing_published()

    def test_a_disabled_switch_publishes_nothing(self) -> None:
        with self.patched():
            status = self.chain().adopt(
                self.request(auto_optimize=False),
                _capability(ACCELERATED_KEY),
                str(self._incoming_artifact()),
            )

        self.assertEqual(status.state, OptimizationState.not_optimized)
        self.assertIn("automatic optimization is disabled", status.reason)
        self.assert_nothing_published()


class TestDetectionSemantics(_ChainTestCase):
    def test_every_path_runs_the_same_input_and_keeps_the_request_unchanged(
        self,
    ) -> None:
        request = self.request()
        empty_store = ArtifactStore(root=self.root / "optimized-empty")

        with self.patched():
            self.chain().load(request)
            cached = self.chain().load(request)

        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            original = self.chain(store=empty_store).load(request)

        self.factory.fail_runs[(ACCELERATED_KEY, "original")] = 1

        with self.patched(toolchain=(False, "the fake toolkit is not importable")):
            cpu = self.chain(store=empty_store).load(request)

        self.assertEqual(
            [cached.level, original.level, cpu.level],
            [LoadLevel.cache, LoadLevel.original, LoadLevel.cpu],
        )
        self.assertEqual(request.input_params, _params())

        expected = build_fixed_input(_params())
        seen = [tensor for runner in self.factory.runners for tensor in runner.inputs]
        self.assertGreaterEqual(len(seen), 3)

        for tensor in seen:
            self.assertTrue(np.array_equal(tensor, expected))

        # every path runs the same model, so the raw outputs are identical
        outputs = {
            float(runner.outputs[-1][0])
            for runner in self.factory.runners
            if runner.outputs
        }
        self.assertEqual(len(outputs), 1)
        self.assert_original_model_untouched("optimized-empty")


class TestHelpers(unittest.TestCase):
    def test_a_configured_device_locks_the_backend(self) -> None:
        self.assertFalse(device_is_locked(None))
        self.assertFalse(device_is_locked(""))
        self.assertFalse(device_is_locked("AUTO"))
        self.assertFalse(device_is_locked(" auto "))
        self.assertTrue(device_is_locked("GPU"))
        self.assertTrue(device_is_locked("CPU"))
        self.assertTrue(device_is_locked("pci:0"))

    def test_a_detector_registers_itself_as_adapting(self) -> None:
        self.assertFalse(detector_adapts("a-detector-nobody-registered"))
        self.assertFalse(detector_adapts(None))
        self.assertFalse(detector_adapts(""))
        register_adapting_detector("a-detector-nobody-registered")
        self.addCleanup(
            chain_module._ADAPTING_DETECTORS.discard, "a-detector-nobody-registered"
        )
        self.assertTrue(detector_adapts("a-detector-nobody-registered"))


if __name__ == "__main__":
    unittest.main()
