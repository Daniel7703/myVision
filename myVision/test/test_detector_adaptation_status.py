"""Tests for the optimization status channel, the process runtime and the switch."""

import json
import unittest
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.detector_optimization import DetectorOptimizationConfig
from myVision.detectors.adaptation.capabilities import DEFAULT_EXPORT_TIMEOUT_SECONDS
from myVision.detectors.adaptation.runtime import (
    DETECTOR_EXPORT_TIMEOUT_SECONDS,
    AdaptationRuntime,
    auto_optimize_enabled,
    get_runtime,
    install_process_runtime,
    install_runtime,
    report,
    reset_runtime,
)
from myVision.detectors.adaptation.status import (
    STATUS_CAPACITY,
    UNKNOWN_STATE,
    ArtifactSource,
    LoadLevel,
    OptimizationState,
    OptimizationStatus,
    StatusChannel,
    clear_status,
    create_status_buffer,
    read_status,
    unknown_optimization,
)


def _status(**changes: Any) -> OptimizationStatus:
    fields: dict[str, Any] = {
        "state": OptimizationState.optimized,
        "backend": "openvino:GPU",
        "backend_label": "OpenVINO GPU",
        "artifact_format": "openvino-ir",
        "source": ArtifactSource.auto_export,
        "reason": "an optimized artifact was exported and verified",
        "load_level": LoadLevel.export,
        "device": "GPU",
        "fingerprint": "a" * 64,
        "verification": {
            "passed": True,
            "completed": True,
            "max_abs_diff": 0.0,
            "max_rel_diff": 0.0,
            "reason": "every output matched",
        },
        "probes": (
            {
                "key": "openvino:GPU",
                "label": "OpenVINO GPU",
                "available": True,
                "reason": "the device is present and the runtime can run it",
                "reason_kind": None,
                "details": {"stage": "runtime"},
            },
            {
                "key": "onnx:cpu",
                "label": "ONNX Runtime CPU",
                "available": False,
                "reason": "no accelerated device was found",
                "reason_kind": "device_absent",
                "details": {"stage": "device"},
            },
        ),
    }
    fields.update(changes)
    return OptimizationStatus(**fields)


class TestStatusRoundTrip(unittest.TestCase):
    def test_a_status_survives_the_shared_buffer(self) -> None:
        buffer = create_status_buffer()
        channel = StatusChannel(buffer)
        status = _status()

        channel.write(status)
        reported = channel.read()

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.optimized)
        self.assertEqual(reported.backend, "openvino:GPU")
        self.assertEqual(reported.backend_label, "OpenVINO GPU")
        self.assertEqual(reported.artifact_format, "openvino-ir")
        self.assertEqual(reported.source, ArtifactSource.auto_export)
        self.assertEqual(reported.reason, status.reason)
        self.assertEqual(reported.load_level, LoadLevel.export)
        self.assertEqual(reported.device, "GPU")
        self.assertEqual(reported.fingerprint, "a" * 64)
        self.assertEqual(reported.verification, status.verification)
        self.assertEqual(reported.probes, status.probes)
        self.assertEqual(reported.updated_at, status.updated_at)

    def test_an_empty_buffer_reads_as_nothing_reported(self) -> None:
        self.assertIsNone(StatusChannel(create_status_buffer()).read())

    def test_an_unreadable_buffer_is_ignored(self) -> None:
        buffer = create_status_buffer()
        buffer.value = b"\xff\xfe not json"

        self.assertIsNone(StatusChannel(buffer).read())

    def test_a_payload_that_is_not_an_object_is_ignored(self) -> None:
        buffer = create_status_buffer()
        buffer.value = b"[1, 2, 3]"

        self.assertIsNone(StatusChannel(buffer).read())

    def test_an_unknown_state_is_ignored(self) -> None:
        self.assertIsNone(OptimizationStatus.from_dict({"state": "bogus"}))
        self.assertIsNone(OptimizationStatus.from_dict({}))

    def test_unknown_enum_values_are_dropped_but_the_state_is_kept(self) -> None:
        reported = OptimizationStatus.from_dict(
            {
                "state": "failed",
                "backend": "rknn",
                "source": "bogus",
                "load_level": "bogus",
                "reason": "the export failed",
            }
        )

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.failed)
        self.assertEqual(reported.backend, "rknn")
        self.assertIsNone(reported.source)
        self.assertIsNone(reported.load_level)
        self.assertEqual(reported.reason, "the export failed")

    def test_probes_that_are_not_objects_are_dropped(self) -> None:
        reported = OptimizationStatus.from_dict(
            {"state": "not_optimized", "probes": ["openvino:GPU", 3]}
        )

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.probes, ())

    def test_a_missing_reason_reads_as_an_empty_reason(self) -> None:
        reported = OptimizationStatus.from_dict({"state": "not_optimized"})

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.reason, "")

    def test_to_dict_is_json_friendly(self) -> None:
        payload = _status().to_dict()

        self.assertEqual(payload["state"], "optimized")
        self.assertEqual(payload["source"], "auto_export")
        self.assertEqual(payload["load_level"], "export")
        self.assertEqual(len(payload["probes"]), 2)
        json.dumps(payload)

    def test_changed_replaces_only_the_given_fields(self) -> None:
        status = _status()
        changed = status.changed(
            state=OptimizationState.failed, reason="the export failed"
        )

        self.assertEqual(changed.state, OptimizationState.failed)
        self.assertEqual(changed.reason, "the export failed")
        self.assertEqual(changed.backend, status.backend)
        self.assertEqual(changed.probes, status.probes)
        self.assertEqual(changed.verification, status.verification)
        self.assertEqual(status.state, OptimizationState.optimized)

    def test_unknown_optimization_is_explicit(self) -> None:
        payload = unknown_optimization()

        self.assertEqual(payload["state"], UNKNOWN_STATE)
        self.assertNotIn(payload["state"], {state.value for state in OptimizationState})
        self.assertIsNone(payload["backend"])
        self.assertIsNone(payload["artifact_format"])
        self.assertIsNone(payload["source"])
        self.assertEqual(payload["reason"], "")
        self.assertEqual(payload["probes"], [])


class TestStatusSizeGuard(unittest.TestCase):
    def test_a_status_that_fits_is_written_unchanged(self) -> None:
        buffer = create_status_buffer(capacity=8192)
        channel = StatusChannel(buffer)
        status = _status()

        channel.write(status)
        reported = channel.read()

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.verification, status.verification)
        self.assertEqual(reported.probes, status.probes)

    def test_diagnostics_are_reduced_before_anything_else(self) -> None:
        probes = tuple(
            {
                "key": f"backend-{index}",
                "label": f"Backend {index}",
                "available": False,
                "reason": "the device is absent",
                "reason_kind": "device_absent",
                "details": {"trace": "d" * 500},
            }
            for index in range(5)
        )
        buffer = create_status_buffer(capacity=2048)
        channel = StatusChannel(buffer)

        channel.write(_status(probes=probes))
        reported = channel.read()

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.optimized)
        self.assertEqual(reported.backend, "openvino:GPU")
        self.assertEqual(reported.artifact_format, "openvino-ir")
        self.assertEqual(reported.source, ArtifactSource.auto_export)
        self.assertIsNone(reported.verification)
        self.assertEqual(
            [probe["key"] for probe in reported.probes],
            [f"backend-{index}" for index in range(5)],
        )
        self.assertEqual(reported.probes[0]["reason"], "the device is absent")

        for probe in reported.probes:
            self.assertNotIn("details", probe)

    def test_probe_diagnostics_are_dropped_when_they_still_do_not_fit(self) -> None:
        probes = tuple(
            {
                "key": f"backend-{index}",
                "label": f"Backend {index}",
                "available": False,
                "reason": "r" * 200,
                "reason_kind": "device_absent",
                "details": {"trace": "d" * 500},
            }
            for index in range(50)
        )
        buffer = create_status_buffer(capacity=1024)
        channel = StatusChannel(buffer)

        channel.write(_status(probes=probes))
        reported = channel.read()

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.optimized)
        self.assertEqual(reported.backend, "openvino:GPU")
        self.assertEqual(reported.probes, ())
        self.assertIn("did not fit in the status channel", reported.reason)
        self.assertIn("50 candidates", reported.reason)

    def test_a_status_that_cannot_fit_keeps_its_state_and_backend(self) -> None:
        probes = tuple(
            {
                "key": f"backend-{index}",
                "label": f"Backend {index}",
                "available": False,
                "reason": "r" * 200,
                "reason_kind": "device_absent",
                "details": {"trace": "d" * 500},
            }
            for index in range(50)
        )
        buffer = create_status_buffer(capacity=1024)
        channel = StatusChannel(buffer)

        channel.write(
            _status(
                state=OptimizationState.failed,
                source=None,
                load_level=LoadLevel.original,
                reason="x" * 4000,
                probes=probes,
            )
        )
        reported = channel.read()

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.failed)
        self.assertEqual(reported.backend, "openvino:GPU")
        self.assertEqual(len(reported.reason), 512)
        self.assertEqual(reported.probes, ())


class TestStatusHelpers(unittest.TestCase):
    def test_read_status_without_a_buffer_is_none(self) -> None:
        self.assertIsNone(read_status(None))

    def test_read_status_of_a_broken_buffer_is_none(self) -> None:
        self.assertIsNone(read_status(SimpleNamespace()))

    def test_clear_status_forgets_the_status(self) -> None:
        buffer = create_status_buffer()
        StatusChannel(buffer).write(_status())

        self.assertIsNotNone(read_status(buffer))

        clear_status(buffer)

        self.assertIsNone(read_status(buffer))

    def test_clear_status_tolerates_a_missing_or_broken_buffer(self) -> None:
        clear_status(None)
        clear_status(SimpleNamespace())

    def test_a_status_buffer_uses_the_documented_capacity(self) -> None:
        self.assertEqual(len(create_status_buffer()), STATUS_CAPACITY)


class TestRuntime(unittest.TestCase):
    def setUp(self) -> None:
        reset_runtime()
        self.addCleanup(reset_runtime)

    def test_the_default_runtime_has_no_channel_and_allows_optimization(self) -> None:
        runtime = get_runtime()

        self.assertTrue(runtime.auto_optimize)
        self.assertIsNone(runtime.channel)
        self.assertEqual(runtime.export_timeout, DEFAULT_EXPORT_TIMEOUT_SECONDS)
        self.assertIsNone(runtime.last_status)

    def test_report_records_the_status_without_a_channel(self) -> None:
        status = _status()

        report(status)

        self.assertIs(get_runtime().last_status, status)

    def test_report_writes_the_status_to_the_channel(self) -> None:
        buffer = create_status_buffer()
        install_runtime(AdaptationRuntime(channel=StatusChannel(buffer)))

        report(_status(state=OptimizationState.failed, reason="the export failed"))
        reported = read_status(buffer)

        self.assertIsNotNone(reported)
        assert reported is not None
        self.assertEqual(reported.state, OptimizationState.failed)
        self.assertEqual(reported.reason, "the export failed")

    def test_report_never_raises_on_a_broken_channel(self) -> None:
        def broken(status: OptimizationStatus) -> None:
            raise OSError("the shared buffer is gone")

        install_runtime(AdaptationRuntime(channel=SimpleNamespace(write=broken)))
        status = _status()

        report(status)

        self.assertIs(get_runtime().last_status, status)

    def test_install_process_runtime_reads_the_switch_from_the_config(self) -> None:
        enabled = install_process_runtime(SimpleNamespace(), None)
        self.assertTrue(enabled.auto_optimize)

        disabled = install_process_runtime(
            SimpleNamespace(detector_optimization=SimpleNamespace(auto_optimize=False)),
            None,
        )
        self.assertFalse(disabled.auto_optimize)
        self.assertIs(get_runtime(), disabled)

    def test_install_process_runtime_installs_the_status_channel(self) -> None:
        buffer = create_status_buffer()

        runtime = install_process_runtime(SimpleNamespace(), buffer)

        self.assertIsNotNone(runtime.channel)
        self.assertEqual(runtime.export_timeout, DETECTOR_EXPORT_TIMEOUT_SECONDS)

        report(_status())
        self.assertIsNotNone(read_status(buffer))

    def test_install_process_runtime_accepts_an_export_budget(self) -> None:
        runtime = install_process_runtime(SimpleNamespace(), None, export_timeout=5.0)

        self.assertEqual(runtime.export_timeout, 5.0)

    def test_auto_optimize_enabled_defaults_to_true(self) -> None:
        self.assertTrue(auto_optimize_enabled(SimpleNamespace()))
        self.assertTrue(
            auto_optimize_enabled(SimpleNamespace(detector_optimization=None))
        )
        self.assertTrue(
            auto_optimize_enabled(
                SimpleNamespace(detector_optimization=SimpleNamespace())
            )
        )
        self.assertTrue(
            auto_optimize_enabled(
                SimpleNamespace(
                    detector_optimization=SimpleNamespace(auto_optimize=True)
                )
            )
        )
        self.assertFalse(
            auto_optimize_enabled(
                SimpleNamespace(
                    detector_optimization=SimpleNamespace(auto_optimize=False)
                )
            )
        )

    def test_reset_runtime_forgets_the_installed_runtime(self) -> None:
        install_runtime(AdaptationRuntime(auto_optimize=False))

        reset_runtime()

        self.assertTrue(get_runtime().auto_optimize)


class TestConfigSwitch(unittest.TestCase):
    def test_the_switch_is_enabled_by_default(self) -> None:
        self.assertTrue(DetectorOptimizationConfig().auto_optimize)

    def test_the_switch_can_be_disabled(self) -> None:
        self.assertFalse(DetectorOptimizationConfig(auto_optimize=False).auto_optimize)
        self.assertFalse(
            DetectorOptimizationConfig.model_validate(
                {"auto_optimize": False}
            ).auto_optimize
        )

    def test_an_unknown_option_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            DetectorOptimizationConfig(auto_optimise=False)

    def test_the_top_level_config_exposes_the_section(self) -> None:
        field = FrigateConfig.model_fields["detector_optimization"]

        self.assertIsNotNone(field.default_factory)
        assert field.default_factory is not None
        section = field.default_factory()

        self.assertIsInstance(section, DetectorOptimizationConfig)
        self.assertTrue(section.auto_optimize)
