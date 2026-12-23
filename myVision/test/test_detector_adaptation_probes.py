"""Tests for the three stage hardware probe chain and its fallback behavior."""

import threading
import unittest
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from unittest.mock import patch

from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    EquivalenceTolerance,
    ProbeMethod,
    ProbeStage,
    ProbeStageKind,
    SkipReason,
    ToolchainRequirement,
    capability_for,
    cpu_capability,
    ordered_capabilities,
)
from myVision.detectors.adaptation.probes import (
    CandidateProbe,
    HardwareProbeEngine,
    ProbeEnvironment,
    ProbeReport,
    ProbeUnavailableError,
    version_at_least,
)
from myVision.detectors.adaptation.timeout import OperationTimeout, call_with_timeout

SOURCE_FORMAT = "onnx"

# Small enough that a stage which hangs is abandoned quickly, large enough that
# an injected probe that only records a call always finishes in time.
STAGE_TIMEOUT = 0.5
HANGING_STAGE_TIMEOUT = 0.05


@dataclass(frozen=True)
class _FakeUnit:
    """One device a hardware probe reports."""

    device: str


@dataclass(frozen=True)
class _FakeHardware:
    """What a hardware probe returns when a device is present."""

    units: tuple[_FakeUnit, ...] = ()


def _hardware(*devices: str) -> _FakeHardware:
    return _FakeHardware(units=tuple(_FakeUnit(device) for device in devices))


@dataclass
class _FakeEnvironment:
    """Records every read of the injected environment so tests can count probes."""

    device: Callable[[str], Any] = lambda name: None
    module_importable: Callable[[str], bool] = lambda spec: True
    ort_providers: Callable[[], list[str]] = lambda: []
    ort_ep_devices: Callable[[str], list[Any]] = lambda ep: []
    openvino_devices: Callable[[], list[str]] = lambda: []
    path_exists: Callable[[str], bool] = lambda path: True
    installed_version: Callable[[str], str | None] = lambda name: "999.0.0"
    manifest_requirement: Callable[[tuple[str, str]], tuple[str, str] | None] = (
        lambda manifest: None
    )
    drm_drivers: Callable[[], dict[str, str]] = lambda: {}
    pci_vendors: Callable[[], dict[str, str]] = lambda: {}
    calls: list[tuple[str, Any]] = field(default_factory=list)

    @property
    def total_calls(self) -> int:
        return len(self.calls)

    def count(self, kind: str) -> int:
        return sum(1 for call_kind, _argument in self.calls if call_kind == kind)

    def build(self) -> ProbeEnvironment:
        return ProbeEnvironment(
            device=self._device,
            module_importable=self._module_importable,
            ort_providers=self._ort_providers,
            ort_ep_devices=self._ort_ep_devices,
            openvino_devices=self._openvino_devices,
            path_exists=self._path_exists,
            installed_version=self._installed_version,
            manifest_requirement=self._manifest_requirement,
            drm_drivers=self._drm_drivers,
            pci_vendors=self._pci_vendors,
        )

    def _device(self, name: str) -> Any:
        self.calls.append(("device", name))
        return self.device(name)

    def _module_importable(self, spec: str) -> bool:
        self.calls.append(("module", spec))
        return self.module_importable(spec)

    def _ort_providers(self) -> list[str]:
        self.calls.append(("providers", None))
        return self.ort_providers()

    def _ort_ep_devices(self, ep_name: str) -> list[Any]:
        self.calls.append(("ep_devices", ep_name))
        return self.ort_ep_devices(ep_name)

    def _openvino_devices(self) -> list[str]:
        self.calls.append(("openvino_devices", None))
        return self.openvino_devices()

    def _path_exists(self, path: str) -> bool:
        self.calls.append(("path", path))
        return self.path_exists(path)

    def _installed_version(self, name: str) -> str | None:
        self.calls.append(("version", name))
        return self.installed_version(name)

    def _manifest_requirement(
        self, manifest: tuple[str, str]
    ) -> tuple[str, str] | None:
        self.calls.append(("manifest", manifest))
        return self.manifest_requirement(manifest)

    def _drm_drivers(self) -> dict[str, str]:
        self.calls.append(("drm_drivers", None))
        return self.drm_drivers()

    def _pci_vendors(self) -> dict[str, str]:
        self.calls.append(("pci_vendors", None))
        return self.pci_vendors()


def _device_stage(
    function: str,
    *,
    drivers: tuple[str, ...] = (),
    vendors: tuple[str, ...] = (),
    timeout: float = STAGE_TIMEOUT,
) -> ProbeStage:
    params: dict[str, Any] = {"function": function}

    if drivers:
        params["drivers"] = drivers
        params["vendors"] = vendors

    return ProbeStage(
        kind=ProbeStageKind.device_presence,
        probe="device",
        params=params,
        timeout=timeout,
    )


def _runtime_stage(
    probe: str, *, timeout: float = STAGE_TIMEOUT, **params: Any
) -> ProbeStage:
    return ProbeStage(
        kind=ProbeStageKind.runtime_capability,
        probe=probe,
        params=params,
        timeout=timeout,
    )


def _modules_stage(timeout: float = STAGE_TIMEOUT) -> ProbeStage:
    return _runtime_stage("modules", timeout=timeout)


def _trial_load_stage() -> ProbeStage:
    return ProbeStage(kind=ProbeStageKind.trial_load, probe="trial_load", timeout=0.0)


def _base_capability() -> BackendCapability:
    """A real table entry, so a candidate inherits every field the table declares."""
    base = capability_for("rknn")

    if base is None:
        raise RuntimeError("the capability table no longer declares the rknn backend")

    return base


def _candidate(
    key: str,
    priority: int,
    *,
    probes: tuple[ProbeStage, ...],
    label: str | None = None,
    runtime_modules: tuple[str, ...] = ("fake_runtime",),
    runtime_min_versions: Mapping[str, str] | None = None,
    probe_method: ProbeMethod = ProbeMethod.device_and_runtime,
    accelerated: bool = True,
) -> BackendCapability:
    return replace(
        _base_capability(),
        key=key,
        detector="onnx",
        label=label or key,
        priority=priority,
        accelerated=accelerated,
        probe_method=probe_method,
        probes=probes,
        availability_basis=f"a fake {key} device and an importable runtime",
        source_formats=(SOURCE_FORMAT,),
        runtime_modules=runtime_modules,
        runtime_min_versions=dict(runtime_min_versions or {}),
        runtime_manifest=None,
        toolchain=ToolchainRequirement(description="no exporter is used in this test"),
        tolerance=EquivalenceTolerance(atol=0.01, rtol=0.01),
    )


def _chain(*accelerated: BackendCapability) -> tuple[BackendCapability, ...]:
    """The given accelerated candidates plus the CPU backend of this format."""
    cpu = cpu_capability(SOURCE_FORMAT)

    if cpu is None:
        raise RuntimeError(f"the table declares no CPU backend for {SOURCE_FORMAT}")

    return (*accelerated, cpu)


def _simple_candidate(key: str, priority: int, function: str) -> BackendCapability:
    return _candidate(
        key,
        priority,
        probes=(_device_stage(function), _modules_stage(), _trial_load_stage()),
    )


def _engine(
    environment: _FakeEnvironment, chain: Sequence[BackendCapability]
) -> HardwareProbeEngine:
    return HardwareProbeEngine(
        environment=environment.build(), capabilities=tuple(chain)
    )


def _assert_readable_skips(test: unittest.TestCase, report: ProbeReport) -> None:
    """Every skipped candidate records why it was skipped, in a form a UI can show."""
    for probe in report.skipped():
        with test.subTest(key=probe.key):
            test.assertFalse(probe.available)
            test.assertTrue(
                probe.reason.strip(),
                f"{probe.key} was skipped without a reason",
            )
            test.assertIsNotNone(
                probe.reason_kind,
                f"{probe.key} was skipped without a reason kind",
            )
            test.assertIsInstance(probe.reason_kind, SkipReason)


def _assert_selected(test: unittest.TestCase, report: ProbeReport, key: str) -> None:
    test.assertIsNotNone(report.selected)
    test.assertEqual(report.selected.key, key)

    selected = report.candidate(key)
    test.assertIsNotNone(selected)
    test.assertTrue(selected.available)


class TestProbeChainScenarios(unittest.TestCase):
    """The four scenarios the fallback chain has to cover."""

    def test_first_choice_is_selected_when_it_is_available(self) -> None:
        first = _simple_candidate("fake:first", 10, "detect_first")
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
        )
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:first")
        self.assertEqual(report.selection_reason, f"{first.label} is available")

        probe = report.candidate("fake:first")
        self.assertEqual(probe.reason, first.availability_basis)
        self.assertIsNone(probe.reason_kind)
        self.assertIsNone(probe.stage)
        self.assertIn("devices", probe.details)
        self.assertIn("/dev/detect_first", str(probe.details["devices"]))
        self.assertIn("trial_load", probe.details)

    def test_chain_continues_when_the_first_choice_has_no_driver(self) -> None:
        first = _candidate(
            "fake:first",
            10,
            probes=(
                _device_stage(
                    "detect_first",
                    drivers=("fakegpu",),
                    vendors=("0x1234",),
                ),
                _modules_stage(),
                _trial_load_stage(),
            ),
        )
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(
            device=lambda name: None if name == "detect_first" else _hardware(name),
            pci_vendors=lambda: {"0000:01:00.0": "0x1234"},
            drm_drivers=lambda: {"0000:01:00.0": "simpledrm"},
        )
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.driver_missing)
        self.assertEqual(skipped.stage, ProbeStageKind.device_presence)
        self.assertIn("fakegpu", skipped.reason)
        self.assertIn("simpledrm", skipped.reason)
        _assert_readable_skips(self, report)

    def test_chain_continues_when_the_first_choice_has_no_toolchain(self) -> None:
        first = _candidate(
            "fake:first",
            10,
            probes=(
                _device_stage("detect_first"),
                _modules_stage(),
                _trial_load_stage(),
            ),
            runtime_modules=("fake_runtime", "fake_delegate"),
        )
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
            module_importable=lambda spec: spec != "fake_delegate",
        )
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.module_missing)
        self.assertEqual(skipped.stage, ProbeStageKind.runtime_capability)
        self.assertIn("fake_delegate", skipped.reason)
        _assert_readable_skips(self, report)

    def test_chain_continues_when_the_first_choice_needs_a_newer_version(self) -> None:
        first = _candidate(
            "fake:first",
            10,
            probes=(
                _device_stage("detect_first"),
                _modules_stage(),
                _trial_load_stage(),
            ),
            runtime_min_versions={"fake-runtime": "2.3.2"},
        )
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
            installed_version=lambda name: "2.0.0",
        )
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.version_mismatch)
        self.assertIn("fake-runtime", skipped.reason)
        self.assertIn("2.3.2", skipped.reason)
        self.assertIn("2.0.0", skipped.reason)
        _assert_readable_skips(self, report)

    def test_a_candidate_whose_probe_command_is_missing_is_skipped(self) -> None:
        first = _candidate(
            "fake:first",
            10,
            probes=(
                _device_stage("detect_first"),
                _runtime_stage("commands", commands=("/opt/fake/tool",)),
                _modules_stage(),
                _trial_load_stage(),
            ),
        )
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
            path_exists=lambda path: False,
        )

        # a missing probe tool must not raise out of the probe chain
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertEqual(skipped.stage, ProbeStageKind.runtime_capability)
        self.assertIn("/opt/fake/tool", skipped.reason)
        self.assertGreaterEqual(environment.count("path"), 1)
        _assert_readable_skips(self, report)

    def test_a_candidate_whose_hardware_probe_is_missing_is_skipped(self) -> None:
        first = _simple_candidate("fake:first", 10, "detect_first")
        second = _simple_candidate("fake:second", 20, "detect_second")

        def device(name: str) -> Any:
            if name == "detect_first":
                raise ProbeUnavailableError("this build has no detect_first probe")

            return _hardware(f"/dev/{name}")

        environment = _FakeEnvironment(device=device)
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertIn("detect_first", skipped.reason)
        _assert_readable_skips(self, report)

    def test_cpu_is_selected_when_no_accelerated_backend_is_usable(self) -> None:
        first = _simple_candidate("fake:first", 10, "detect_first")
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(device=lambda name: None)
        report = _engine(environment, _chain(first, second)).probe(SOURCE_FORMAT)

        cpu = cpu_capability(SOURCE_FORMAT)
        _assert_selected(self, report, cpu.key)
        self.assertFalse(report.selected.accelerated)
        self.assertIn("no accelerated backend is usable", report.selection_reason)
        self.assertIn(first.label, report.selection_reason)
        self.assertIn(second.label, report.selection_reason)

        for key in ("fake:first", "fake:second"):
            self.assertFalse(report.candidate(key).available)

        _assert_readable_skips(self, report)

    def test_an_explicit_only_candidate_is_never_selected(self) -> None:
        explicit = _candidate(
            "fake:explicit",
            10,
            probes=(_device_stage("detect_explicit"), _trial_load_stage()),
            probe_method=ProbeMethod.explicit_only,
        )
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        report = _engine(environment, _chain(explicit, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:explicit")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.explicit_only)
        self.assertIn("configured explicitly", skipped.reason)
        self.assertEqual(environment.count("device"), 1)

    def test_a_candidate_that_cannot_load_the_source_format_is_skipped(self) -> None:
        unusable = _candidate(
            "fake:unusable",
            10,
            probes=(_device_stage("detect_unusable"), _trial_load_stage()),
        )
        unusable = replace(unusable, source_formats=("tflite",))
        second = _simple_candidate("fake:second", 20, "detect_second")
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        report = _engine(environment, _chain(unusable, second)).probe(SOURCE_FORMAT)

        _assert_selected(self, report, "fake:second")

        skipped = report.candidate("fake:unusable")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.format_unsupported)
        self.assertIn(SOURCE_FORMAT, skipped.reason)
        self.assertEqual(environment.count("device"), 1)


class TestProbeChainOnTheRealTable(unittest.TestCase):
    """The same scenarios, evaluated against the capability table this project ships."""

    def _accelerated_candidates(self) -> list[BackendCapability]:
        return [
            capability
            for capability in ordered_capabilities()
            if capability.accelerated
            and capability.probe_method != ProbeMethod.explicit_only
            and capability.supports_source(SOURCE_FORMAT)
        ]

    def _everything_available(self) -> _FakeEnvironment:
        providers: set[str] = set()
        kinds: set[str] = set()

        for capability in ordered_capabilities():
            for stage in capability.probes:
                if stage.probe == "ort_provider":
                    providers.add(str(stage.params.get("provider", "")))
                if stage.probe == "openvino_devices":
                    kinds.update(str(kind) for kind in stage.params.get("kinds", ()))

        return _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
            module_importable=lambda spec: True,
            ort_providers=lambda: sorted(providers),
            ort_ep_devices=lambda ep: [object()],
            openvino_devices=lambda: sorted(kinds | {"CPU"}),
            path_exists=lambda path: True,
            installed_version=lambda name: "999.0.0",
        )

    def test_the_highest_priority_available_backend_is_selected(self) -> None:
        candidates = self._accelerated_candidates()
        self.assertNotEqual(candidates, [])

        environment = self._everything_available()
        report = HardwareProbeEngine(environment=environment.build()).probe(
            SOURCE_FORMAT
        )

        self.assertIsNotNone(report.selected)
        self.assertEqual(report.selected.key, candidates[0].key)
        self.assertTrue(report.candidate(candidates[0].key).available)
        self.assertEqual(report.selection_reason, f"{candidates[0].label} is available")

    def test_the_chain_continues_past_an_unavailable_first_choice(self) -> None:
        candidates = self._accelerated_candidates()
        self.assertGreaterEqual(
            len(candidates),
            2,
            "this scenario needs at least two accelerated candidates for the format",
        )

        first, second = candidates[0], candidates[1]
        first_functions = {
            str(stage.params.get("function", ""))
            for stage in first.probes
            if stage.kind == ProbeStageKind.device_presence
        }
        self.assertNotEqual(
            first_functions,
            set(),
            f"{first.key} declares no device stage to make unavailable",
        )

        available = self._everything_available()
        environment = replace(
            available,
            device=lambda name: (
                None if name in first_functions else _hardware(f"/dev/{name}")
            ),
        )
        report = HardwareProbeEngine(environment=environment.build()).probe(
            SOURCE_FORMAT
        )

        self.assertIsNotNone(report.selected)
        self.assertNotEqual(report.selected.key, first.key)
        self.assertTrue(report.selected.accelerated)

        skipped = report.candidate(first.key)
        self.assertFalse(skipped.available)
        self.assertTrue(skipped.reason.strip())
        self.assertIsNotNone(skipped.reason_kind)

        # nothing before the selected backend may be usable
        selected_index = [capability.key for capability in candidates].index(
            report.selected.key
        )
        for capability in candidates[:selected_index]:
            self.assertFalse(
                report.candidate(capability.key).available,
                f"{capability.key} is usable but was not selected",
            )

        if second.key == report.selected.key:
            self.assertTrue(report.candidate(second.key).available)

        _assert_readable_skips(self, report)

    def test_cpu_is_selected_when_no_accelerated_backend_is_usable(self) -> None:
        environment = _FakeEnvironment(
            device=lambda name: None,
            module_importable=lambda spec: True,
            ort_providers=lambda: [],
            ort_ep_devices=lambda ep: [],
            openvino_devices=lambda: [],
            path_exists=lambda path: False,
            installed_version=lambda name: None,
        )
        report = HardwareProbeEngine(environment=environment.build()).probe(
            SOURCE_FORMAT
        )

        cpu = cpu_capability(SOURCE_FORMAT)
        self.assertIsNotNone(cpu)
        _assert_selected(self, report, cpu.key)
        self.assertFalse(report.selected.accelerated)
        self.assertIn("no accelerated backend is usable", report.selection_reason)

        for probe in report.candidates:
            if probe.accelerated:
                self.assertFalse(
                    probe.available, f"{probe.key} was expected to be unusable"
                )

        _assert_readable_skips(self, report)

    def test_the_report_serializes_every_candidate(self) -> None:
        environment = self._everything_available()
        report = HardwareProbeEngine(environment=environment.build()).probe(
            SOURCE_FORMAT
        )
        payload = report.to_dict()

        self.assertEqual(payload["source_format"], SOURCE_FORMAT)
        self.assertEqual(
            payload["selected"], report.selected.key if report.selected else None
        )
        self.assertEqual(payload["selection_reason"], report.selection_reason)
        self.assertEqual(len(payload["candidates"]), len(report.candidates))

        for entry, probe in zip(payload["candidates"], report.candidates):
            self.assertEqual(entry["key"], probe.key)
            self.assertEqual(entry["available"], probe.available)
            self.assertEqual(entry["reason"], probe.reason)
            self.assertEqual(
                entry["reason_kind"],
                probe.reason_kind.value if probe.reason_kind else None,
            )

    def test_candidate_lookup_returns_none_for_an_unknown_key(self) -> None:
        environment = self._everything_available()
        report = HardwareProbeEngine(environment=environment.build()).probe(
            SOURCE_FORMAT
        )
        self.assertIsNone(report.candidate("does-not-exist"))


class TestProbeCache(unittest.TestCase):
    def _engine(self, environment: _FakeEnvironment) -> HardwareProbeEngine:
        first = _simple_candidate("fake:first", 10, "detect_first")
        second = _simple_candidate("fake:second", 20, "detect_second")
        return _engine(environment, _chain(first, second))

    def test_probing_twice_does_not_run_the_environment_probes_again(self) -> None:
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        engine = self._engine(environment)

        first_report = engine.probe(SOURCE_FORMAT)
        calls_after_first = environment.total_calls
        self.assertGreater(calls_after_first, 0)
        self.assertFalse(first_report.cached)

        second_report = engine.probe(SOURCE_FORMAT)

        self.assertEqual(environment.total_calls, calls_after_first)
        self.assertTrue(second_report.cached)
        self.assertEqual(second_report.selected, first_report.selected)
        self.assertEqual(second_report.candidates, first_report.candidates)

    def test_refresh_probes_the_environment_again(self) -> None:
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        engine = self._engine(environment)

        engine.probe(SOURCE_FORMAT)
        calls_after_first = environment.total_calls
        refreshed = engine.probe(SOURCE_FORMAT, refresh=True)

        self.assertGreater(environment.total_calls, calls_after_first)
        self.assertFalse(refreshed.cached)

    def test_clear_cache_probes_the_environment_again(self) -> None:
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        engine = self._engine(environment)

        engine.probe(SOURCE_FORMAT)
        calls_after_first = environment.total_calls
        engine.clear_cache()
        again = engine.probe(SOURCE_FORMAT)

        self.assertGreater(environment.total_calls, calls_after_first)
        self.assertFalse(again.cached)

    def test_a_different_source_format_is_probed_separately(self) -> None:
        first = replace(
            _simple_candidate("fake:first", 10, "detect_first"),
            source_formats=("onnx", "tflite"),
        )
        second = replace(
            _simple_candidate("fake:second", 20, "detect_second"),
            source_formats=("onnx", "tflite"),
        )
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        engine = _engine(environment, _chain(first, second))

        engine.probe(SOURCE_FORMAT)
        calls_after_first = environment.total_calls
        other = engine.probe("tflite")

        self.assertGreater(environment.total_calls, calls_after_first)
        self.assertFalse(other.cached)
        self.assertEqual(other.source_format, "tflite")

    def test_a_different_candidate_chain_is_probed_separately(self) -> None:
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        first = _simple_candidate("fake:first", 10, "detect_first")
        second = _simple_candidate("fake:second", 20, "detect_second")
        engine = _engine(environment, _chain(first, second))

        engine.probe(SOURCE_FORMAT)
        calls_after_first = environment.total_calls
        restricted = engine.probe(SOURCE_FORMAT, candidates=(second,))

        self.assertGreater(environment.total_calls, calls_after_first)
        self.assertFalse(restricted.cached)
        self.assertEqual(len(restricted.candidates), 1)

    def test_a_cached_report_reflects_a_changed_environment_only_after_a_refresh(
        self,
    ) -> None:
        present = {"value": True}
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}") if present["value"] else None
        )
        engine = self._engine(environment)

        self.assertEqual(engine.probe(SOURCE_FORMAT).selected.key, "fake:first")

        present["value"] = False
        self.assertEqual(engine.probe(SOURCE_FORMAT).selected.key, "fake:first")

        refreshed = engine.probe(SOURCE_FORMAT, refresh=True)
        self.assertEqual(refreshed.selected.key, cpu_capability(SOURCE_FORMAT).key)


class TestProbeDiagnostics(unittest.TestCase):
    """Every injected failure records a readable reason and never aborts probing."""

    def _chain(self) -> tuple[BackendCapability, ...]:
        first = _candidate(
            "fake:first",
            10,
            probes=(
                _device_stage("detect_first"),
                _runtime_stage("commands", commands=("/opt/fake/tool",)),
                _modules_stage(),
                _trial_load_stage(),
            ),
            runtime_modules=("fake_runtime",),
            runtime_min_versions={"fake-runtime": "2.0.0"},
            label="Fake First",
        )
        # the second candidate needs a runtime of its own, so a failure that
        # only concerns the first one cannot take it down as well
        second = _candidate(
            "fake:second",
            20,
            probes=(
                _device_stage("detect_second"),
                _modules_stage(),
                _trial_load_stage(),
            ),
            runtime_modules=("fake_second_runtime",),
        )
        return _chain(first, second)

    def _probe(self, environment: _FakeEnvironment) -> ProbeReport:
        return _engine(environment, self._chain()).probe(SOURCE_FORMAT)

    def test_an_exception_from_a_device_probe_is_recorded(self) -> None:
        def device(name: str) -> Any:
            if name == "detect_first":
                raise RuntimeError("the device probe exploded")

            return _hardware(f"/dev/{name}")

        report = self._probe(_FakeEnvironment(device=device))

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.error)
        self.assertIn("RuntimeError", skipped.reason)
        self.assertIn("the device probe exploded", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_a_device_probe_that_cannot_read_the_system_is_recorded(self) -> None:
        def device(name: str) -> Any:
            if name == "detect_first":
                raise FileNotFoundError("/sys/class/fake does not exist")

            return _hardware(f"/dev/{name}")

        report = self._probe(_FakeEnvironment(device=device))

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertIn("detect_first", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_a_missing_command_is_recorded(self) -> None:
        report = self._probe(
            _FakeEnvironment(
                device=lambda name: _hardware(f"/dev/{name}"),
                path_exists=lambda path: False,
            )
        )

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertIn("/opt/fake/tool", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_a_missing_module_is_recorded(self) -> None:
        report = self._probe(
            _FakeEnvironment(
                device=lambda name: _hardware(f"/dev/{name}"),
                module_importable=lambda spec: spec != "fake_runtime",
            )
        )

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.module_missing)
        self.assertIn("fake_runtime", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_an_unsatisfied_version_is_recorded(self) -> None:
        report = self._probe(
            _FakeEnvironment(
                device=lambda name: _hardware(f"/dev/{name}"),
                installed_version=lambda name: "1.0.0",
            )
        )

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.version_mismatch)
        self.assertIn("2.0.0", skipped.reason)
        self.assertIn("1.0.0", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_a_hanging_probe_is_abandoned_and_recorded(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def device(name: str) -> Any:
            if name == "detect_first":
                # the stage gives up long before this returns
                release.wait(30)
                return None

            return _hardware(f"/dev/{name}")

        chain = (
            _candidate(
                "fake:first",
                10,
                probes=(
                    _device_stage("detect_first", timeout=HANGING_STAGE_TIMEOUT),
                    _modules_stage(),
                    _trial_load_stage(),
                ),
            ),
            _simple_candidate("fake:second", 20, "detect_second"),
        )
        report = _engine(_FakeEnvironment(device=device), _chain(*chain)).probe(
            SOURCE_FORMAT
        )

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.timeout)
        self.assertIn("detect_first", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_a_timeout_raised_by_the_bounded_call_is_recorded(self) -> None:
        def fake_call_with_timeout(
            func: Callable[[], Any], timeout: float | None, description: str
        ) -> Any:
            if "detect_first" in description:
                raise OperationTimeout(f"{description} did not finish in time")

            return func()

        with patch(
            "myVision.detectors.adaptation.probes.call_with_timeout",
            side_effect=fake_call_with_timeout,
        ):
            report = self._probe(
                _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
            )

        skipped = report.candidate("fake:first")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.timeout)
        self.assertIn("detect_first", skipped.reason)
        _assert_selected(self, report, "fake:second")
        _assert_readable_skips(self, report)

    def test_an_unknown_probe_is_recorded(self) -> None:
        unknown = _candidate(
            "fake:unknown",
            10,
            probes=(_runtime_stage("does-not-exist"), _trial_load_stage()),
        )
        report = _engine(
            _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}")),
            _chain(unknown, _simple_candidate("fake:second", 20, "detect_second")),
        ).probe(SOURCE_FORMAT)

        skipped = report.candidate("fake:unknown")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertIn("does-not-exist", skipped.reason)
        _assert_selected(self, report, "fake:second")

    def test_a_plugin_manifest_that_cannot_be_read_is_recorded(self) -> None:
        pinned = _candidate(
            "fake:pinned",
            10,
            probes=(
                _device_stage("detect_pinned"),
                _modules_stage(),
                _trial_load_stage(),
            ),
        )
        pinned = replace(
            pinned,
            runtime_manifest=("myVision.detectors.plugins.fake", "FAKE_MANIFEST"),
        )

        def manifest_requirement(manifest: tuple[str, str]) -> tuple[str, str] | None:
            raise ProbeUnavailableError("the fake plugin is not importable")

        report = _engine(
            _FakeEnvironment(
                device=lambda name: _hardware(f"/dev/{name}"),
                manifest_requirement=manifest_requirement,
            ),
            _chain(pinned, _simple_candidate("fake:second", 20, "detect_second")),
        ).probe(SOURCE_FORMAT)

        skipped = report.candidate("fake:pinned")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.probe_unavailable)
        self.assertIn("fake plugin", skipped.reason)
        _assert_selected(self, report, "fake:second")

    def test_a_pinned_manifest_version_is_enforced(self) -> None:
        pinned = _candidate(
            "fake:pinned",
            10,
            probes=(
                _device_stage("detect_pinned"),
                _modules_stage(),
                _trial_load_stage(),
            ),
        )
        pinned = replace(
            pinned,
            runtime_manifest=("myVision.detectors.plugins.fake", "FAKE_MANIFEST"),
        )
        environment = _FakeEnvironment(
            device=lambda name: _hardware(f"/dev/{name}"),
            manifest_requirement=lambda manifest: ("fake_runtime", "3.0.0"),
            installed_version=lambda name: "2.0.0",
        )
        report = _engine(
            environment,
            _chain(pinned, _simple_candidate("fake:second", 20, "detect_second")),
        ).probe(SOURCE_FORMAT)

        skipped = report.candidate("fake:pinned")
        self.assertFalse(skipped.available)
        self.assertEqual(skipped.reason_kind, SkipReason.version_mismatch)
        self.assertIn("fake_runtime", skipped.reason)
        _assert_selected(self, report, "fake:second")

    def test_probing_an_unknown_source_format_selects_nothing_but_does_not_raise(
        self,
    ) -> None:
        environment = _FakeEnvironment(device=lambda name: _hardware(f"/dev/{name}"))
        report = _engine(environment, self._chain()).probe(None)

        self.assertIsNone(report.selected)
        self.assertTrue(report.selection_reason.strip())
        self.assertEqual(
            {probe.reason_kind for probe in report.candidates},
            {SkipReason.format_unsupported},
        )

    def test_a_candidate_probe_never_raises_out_of_the_chain(self) -> None:
        def device(name: str) -> Any:
            raise OSError("every probe fails")

        report = self._probe(_FakeEnvironment(device=device))

        self.assertIsNotNone(report.selected)
        for probe in report.candidates:
            self.assertIsInstance(probe, CandidateProbe)
        _assert_readable_skips(self, report)


class TestVersionComparison(unittest.TestCase):
    def test_release_versions_are_compared_numerically(self) -> None:
        self.assertTrue(version_at_least("2.3.2", "2.3.2"))
        self.assertTrue(version_at_least("2.4.0", "2.3.2"))
        self.assertTrue(version_at_least("10.0.0", "9.0.0"))
        self.assertTrue(version_at_least("2.10.0", "2.9.0"))
        self.assertFalse(version_at_least("2.3.1", "2.3.2"))
        self.assertFalse(version_at_least("1.99.99", "2.0.0"))


class TestCallWithTimeout(unittest.TestCase):
    def test_returns_the_value_of_a_fast_callable(self) -> None:
        self.assertEqual(call_with_timeout(lambda: 42, 5.0, "the fast call"), 42)

    def test_raises_operation_timeout_for_a_slow_callable(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def slow() -> str:
            release.wait(30)
            return "never observed"

        with self.assertRaises(OperationTimeout) as raised:
            call_with_timeout(slow, HANGING_STAGE_TIMEOUT, "the slow call")

        self.assertIn("the slow call", str(raised.exception))
        self.assertIsInstance(raised.exception, TimeoutError)

    def test_runs_without_a_deadline_when_the_timeout_is_none(self) -> None:
        def slow() -> str:
            # longer than any stage timeout this test uses
            threading.Event().wait(0.2)
            return "finished"

        self.assertEqual(
            call_with_timeout(slow, None, "the unbounded call"), "finished"
        )

    def test_runs_without_a_deadline_when_the_timeout_is_not_positive(self) -> None:
        def slow() -> str:
            threading.Event().wait(0.2)
            return "finished"

        self.assertEqual(call_with_timeout(slow, 0, "the unbounded call"), "finished")
        self.assertEqual(
            call_with_timeout(slow, -1.0, "the unbounded call"), "finished"
        )

    def test_propagates_the_exception_of_the_callable(self) -> None:
        def broken() -> str:
            raise ValueError("the callable failed")

        with self.assertRaises(ValueError):
            call_with_timeout(broken, 5.0, "the broken call")

        with self.assertRaises(ValueError):
            call_with_timeout(broken, None, "the broken call")
