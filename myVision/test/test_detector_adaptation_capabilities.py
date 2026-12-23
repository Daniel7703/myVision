"""Tests for the declarative backend capability table."""

import unittest
from collections.abc import Mapping

from myVision.detectors.adaptation.capabilities import (
    CAPABILITIES,
    CAPABILITIES_BY_KEY,
    DEFAULT_SOURCE_FORMAT,
    REQUIRED_CAPABILITY_FIELDS,
    SOURCE_FORMATS_BY_EXTENSION,
    BackendCapability,
    EquivalenceTolerance,
    ProbeMethod,
    ProbeStage,
    ProbeStageKind,
    ToolchainRequirement,
    capabilities_for_detector,
    capability_for,
    cpu_capability,
    ordered_capabilities,
    source_format_for_path,
)

# Every detector type this project registers. The table has to describe each of
# them, so a new detector without a capability entry fails these tests.
KNOWN_DETECTOR_TYPES = frozenset(
    {
        "axelera",
        "axengine",
        "cpu",
        "deepx",
        "edgetpu",
        "hailo",
        "memryx",
        "onnx",
        "openvino",
        "rknn",
        "synaptics",
        "teflon_tfl",
        "tensorrt",
        "zmq",
    }
)

# The stage order the probe chain promises, cheapest first.
STAGE_ORDER = (
    ProbeStageKind.device_presence,
    ProbeStageKind.runtime_capability,
    ProbeStageKind.trial_load,
)


def _declared_detectors() -> set[str]:
    """Every detector type the capability table describes."""
    return {capability.detector for capability in CAPABILITIES}


class TestCapabilityTableCoverage(unittest.TestCase):
    def test_table_covers_every_known_detector_type(self) -> None:
        missing = sorted(KNOWN_DETECTOR_TYPES - _declared_detectors())
        self.assertEqual(
            missing,
            [],
            f"the capability table has no candidate for {', '.join(missing)}",
        )

    def test_table_covers_every_registered_detector_type(self) -> None:
        # the registry is built from the plugin classes, so it is imported here
        # instead of at module import time
        from myVision.detectors.detector_types import api_types, config_types

        registered = set(api_types) | set(config_types)
        missing = sorted(registered - _declared_detectors())
        self.assertEqual(
            missing,
            [],
            f"the capability table has no candidate for {', '.join(missing)}",
        )

    def test_table_declares_no_detector_type_that_is_not_registered(self) -> None:
        from myVision.detectors.detector_types import api_types, config_types

        registered = set(api_types) | set(config_types)
        unknown = sorted(
            _declared_detectors() - registered - KNOWN_DETECTOR_TYPES,
        )
        self.assertEqual(
            unknown,
            [],
            f"the capability table describes unknown detector types: {unknown}",
        )

    def test_every_registered_detector_type_has_a_candidate(self) -> None:
        for detector in sorted(KNOWN_DETECTOR_TYPES):
            with self.subTest(detector=detector):
                self.assertNotEqual(
                    capabilities_for_detector(detector),
                    (),
                    f"no capability declares the {detector} detector",
                )


class TestCapabilityTableFields(unittest.TestCase):
    def test_every_entry_declares_every_required_field(self) -> None:
        for capability in CAPABILITIES:
            for field in REQUIRED_CAPABILITY_FIELDS:
                with self.subTest(key=capability.key, field=field):
                    self.assertTrue(
                        hasattr(capability, field),
                        f"{capability.key} does not declare {field}",
                    )
                    self.assertIsNotNone(
                        getattr(capability, field),
                        f"{capability.key} declares {field} as None",
                    )

    def test_every_entry_declares_usable_values(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                self.assertIsInstance(capability.probe_method, ProbeMethod)
                self.assertIsInstance(capability.probes, tuple)
                for stage in capability.probes:
                    self.assertIsInstance(stage, ProbeStage)
                self.assertTrue(capability.availability_basis.strip())
                self.assertTrue(capability.artifact_format.strip())
                self.assertTrue(capability.precision.strip())
                self.assertTrue(capability.artifact_subdir.strip())
                self.assertIsInstance(capability.artifact_extension, str)
                self.assertIsInstance(capability.exportable, bool)
                self.assertIsInstance(capability.export_params, Mapping)
                self.assertIsInstance(capability.toolchain, ToolchainRequirement)
                self.assertIsInstance(capability.runtime_modules, tuple)
                self.assertIsInstance(capability.tolerance, EquivalenceTolerance)

    def test_every_entry_declares_a_positive_tolerance(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                self.assertGreater(capability.tolerance.atol, 0.0)
                self.assertGreater(capability.tolerance.rtol, 0.0)

    def test_every_backend_that_loads_a_model_declares_source_formats(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                if capability.source_formats:
                    continue

                # an empty list is only usable for a backend that never loads a
                # model file itself, and such a backend must never be selected
                # automatically
                self.assertEqual(capability.artifact_format, "remote")
                self.assertEqual(capability.probe_method, ProbeMethod.explicit_only)

    def test_every_entry_declares_an_exportable_backend_with_an_exporter(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                if capability.exportable:
                    self.assertIsNotNone(capability.exporter)
                else:
                    self.assertIsNone(capability.exporter)

    def test_keys_are_unique(self) -> None:
        keys = [capability.key for capability in CAPABILITIES]
        self.assertEqual(len(keys), len(set(keys)))

    def test_priorities_are_unique(self) -> None:
        priorities = [capability.priority for capability in CAPABILITIES]
        self.assertEqual(len(priorities), len(set(priorities)))

    def test_capabilities_by_key_matches_the_table(self) -> None:
        self.assertEqual(
            CAPABILITIES_BY_KEY,
            {capability.key: capability for capability in CAPABILITIES},
        )


class TestCapabilityProbeStages(unittest.TestCase):
    def test_every_accelerated_candidate_ends_with_a_trial_load_stage(self) -> None:
        accelerated = [
            capability for capability in CAPABILITIES if capability.accelerated
        ]
        self.assertNotEqual(accelerated, [])

        for capability in accelerated:
            with self.subTest(key=capability.key):
                self.assertNotEqual(
                    capability.probes,
                    (),
                    f"{capability.key} declares no probe stage",
                )
                self.assertEqual(
                    capability.probes[-1].kind,
                    ProbeStageKind.trial_load,
                    f"{capability.key} does not end with a trial load",
                )
                self.assertEqual(
                    [stage.kind for stage in capability.probes].count(
                        ProbeStageKind.trial_load
                    ),
                    1,
                    f"{capability.key} declares more than one trial load",
                )

    def test_every_accelerated_candidate_runs_cheaper_stages_first(self) -> None:
        for capability in CAPABILITIES:
            if not capability.accelerated:
                continue

            with self.subTest(key=capability.key):
                kinds = [stage.kind for stage in capability.probes]
                positions = [STAGE_ORDER.index(kind) for kind in kinds]
                self.assertEqual(
                    positions,
                    sorted(positions),
                    f"{capability.key} runs an expensive stage before a cheap one",
                )

    def test_every_device_stage_names_a_hardware_probe(self) -> None:
        for capability in CAPABILITIES:
            for stage in capability.probes:
                if stage.kind != ProbeStageKind.device_presence:
                    continue

                with self.subTest(key=capability.key, probe=stage.probe):
                    self.assertEqual(stage.probe, "device")
                    self.assertTrue(str(stage.params.get("function", "")).strip())

    def test_no_probe_stage_blocks_startup(self) -> None:
        for capability in CAPABILITIES:
            for stage in capability.probes:
                with self.subTest(key=capability.key, kind=stage.kind):
                    self.assertGreaterEqual(stage.timeout, 0.0)
                    if stage.kind != ProbeStageKind.trial_load:
                        self.assertGreater(
                            stage.timeout,
                            0.0,
                            f"{capability.key} declares an unbounded probe stage",
                        )


class TestCapabilityLookups(unittest.TestCase):
    def test_ordered_capabilities_is_sorted_by_priority(self) -> None:
        priorities = [capability.priority for capability in ordered_capabilities()]
        self.assertEqual(priorities, sorted(priorities))
        self.assertEqual(len(priorities), len(CAPABILITIES))

    def test_capability_for_returns_the_declared_entry(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                self.assertIs(capability_for(capability.key), capability)

    def test_capability_for_returns_none_for_an_unknown_key(self) -> None:
        self.assertIsNone(capability_for("does-not-exist"))

    def test_capabilities_for_detector_returns_every_candidate_in_priority_order(
        self,
    ) -> None:
        for detector in sorted(_declared_detectors()):
            with self.subTest(detector=detector):
                candidates = capabilities_for_detector(detector)
                self.assertNotEqual(candidates, ())
                self.assertEqual(
                    {capability.detector for capability in candidates},
                    {detector},
                )
                priorities = [capability.priority for capability in candidates]
                self.assertEqual(priorities, sorted(priorities))

    def test_capabilities_for_detector_returns_nothing_for_an_unknown_detector(
        self,
    ) -> None:
        self.assertEqual(capabilities_for_detector("does-not-exist"), ())

    def test_cpu_capability_returns_a_cpu_backend_that_supports_the_format(
        self,
    ) -> None:
        for source_format in ("onnx", "tflite", "openvino-ir"):
            with self.subTest(source_format=source_format):
                capability = cpu_capability(source_format)
                self.assertIsInstance(capability, BackendCapability)
                self.assertFalse(capability.accelerated)
                self.assertTrue(capability.supports_source(source_format))

    def test_cpu_capability_returns_none_for_an_unknown_format(self) -> None:
        self.assertIsNone(cpu_capability(None))
        self.assertIsNone(cpu_capability("does-not-exist"))

    def test_cpu_capability_never_returns_an_accelerated_backend(self) -> None:
        formats = {
            source_format
            for capability in CAPABILITIES
            for source_format in capability.source_formats
        }

        for source_format in sorted(formats):
            with self.subTest(source_format=source_format):
                capability = cpu_capability(source_format)

                if capability is not None:
                    self.assertFalse(capability.accelerated)
                    self.assertTrue(capability.supports_source(source_format))

    def test_supports_source_rejects_an_unknown_format(self) -> None:
        for capability in CAPABILITIES:
            with self.subTest(key=capability.key):
                self.assertFalse(capability.supports_source(None))
                self.assertFalse(capability.supports_source("does-not-exist"))


class TestSourceFormatForPath(unittest.TestCase):
    def test_every_known_extension_maps_to_its_source_format(self) -> None:
        for extension, source_format in SOURCE_FORMATS_BY_EXTENSION.items():
            with self.subTest(extension=extension):
                self.assertEqual(
                    source_format_for_path(f"/models/detector{extension}"),
                    source_format,
                )

    def test_an_uppercase_extension_maps_to_the_same_source_format(self) -> None:
        self.assertEqual(
            source_format_for_path("/models/DETECTOR.ONNX"),
            SOURCE_FORMATS_BY_EXTENSION[".onnx"],
        )

    def test_an_extension_less_model_is_treated_as_onnx(self) -> None:
        self.assertEqual(
            source_format_for_path("/models/detector"), DEFAULT_SOURCE_FORMAT
        )

    def test_an_unknown_extension_has_no_source_format(self) -> None:
        self.assertIsNone(source_format_for_path("/models/detector.pt"))

    def test_a_missing_path_has_no_source_format(self) -> None:
        self.assertIsNone(source_format_for_path(None))
        self.assertIsNone(source_format_for_path(""))
