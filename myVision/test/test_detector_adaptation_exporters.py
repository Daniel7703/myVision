"""Tests for the artifact exporters and the toolchain checks they run first."""

import importlib.util
import os
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from myVision.detectors.adaptation.artifacts import ArtifactStore
from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    ToolchainRequirement,
    capability_for,
)
from myVision.detectors.adaptation.equivalence import ModelInputParams
from myVision.detectors.adaptation.exporters import (
    ExportError,
    ExportResult,
    artifact_name_for,
    export,
    toolchain_available,
    toolchain_versions,
)

MODEL_BYTES = b"original-model-bytes"
ARTIFACT_BYTES = b"optimized-artifact-bytes"
FAKE_MODEL_TYPE = "fake-model-type"
FAKE_MODEL_TYPE_CONFIGS: dict[str, dict[str, Any]] = {
    FAKE_MODEL_TYPE: {"mean_values": [[0, 0, 0]], "std_values": [[1, 1, 1]]}
}

OPENVINO_INSTALLED = importlib.util.find_spec("openvino") is not None


def _capability(key: str) -> BackendCapability:
    capability = capability_for(key)

    if capability is None:
        raise RuntimeError(f"the capability table no longer declares the {key} backend")

    return capability


def _params(model_type: str | None = None) -> ModelInputParams:
    return ModelInputParams(
        width=320,
        height=320,
        input_tensor="nhwc",
        input_pixel_format="rgb",
        input_dtype="int",
        model_type=model_type,
    )


def _target_for(capability: BackendCapability, staging: Path, stem: str) -> Path:
    return (
        staging / capability.artifact_subdir / f"{stem}{capability.artifact_extension}"
    )


@dataclass
class _RknnToolkit:
    """A stand-in for the RKNN toolkit that records what the exporter asked for."""

    convert_calls: list[dict[str, Any]] = field(default_factory=list)
    detect_calls: list[str] = field(default_factory=list)
    detected_model_type: str | None = FAKE_MODEL_TYPE
    result: bool = True
    error: Exception | None = None
    write_artifact: bool = True

    def convert(
        self,
        onnx_path: str,
        output_path: str,
        model_type: str,
        quantization: bool,
    ) -> bool:
        staged = Path(onnx_path)
        self.convert_calls.append(
            {
                "onnx_path": onnx_path,
                "output_path": output_path,
                "model_type": model_type,
                "quantization": quantization,
                "source_exists": staged.is_file(),
                "source_bytes": staged.read_bytes() if staged.is_file() else None,
            }
        )

        if self.error is not None:
            raise self.error

        if self.write_artifact:
            Path(output_path).write_bytes(ARTIFACT_BYTES)

        return self.result

    def detect(self, model_path: str) -> str | None:
        self.detect_calls.append(model_path)
        return self.detected_model_type


@dataclass
class _OpenvinoToolkit:
    """A stand-in for the OpenVINO converter that records what it was asked to do."""

    convert_calls: list[str] = field(default_factory=list)
    save_calls: list[dict[str, Any]] = field(default_factory=list)
    error: Exception | None = None
    write_artifact: bool = True

    def convert_model(self, source: str) -> str:
        self.convert_calls.append(source)

        if self.error is not None:
            raise self.error

        return "the-converted-model"

    def save_model(self, model: Any, path: str, compress_to_fp16: bool = False) -> None:
        self.save_calls.append(
            {"model": model, "path": path, "compress_to_fp16": compress_to_fp16}
        )

        if self.write_artifact:
            Path(path).write_bytes(ARTIFACT_BYTES)


@contextmanager
def _rknn_toolkit(toolkit: _RknnToolkit) -> Iterator[_RknnToolkit]:
    """Replace the real RKNN toolkit, so no conversion and no toolkit install runs."""
    with (
        patch(
            "myVision.util.rknn_converter.convert_onnx_to_rknn",
            side_effect=toolkit.convert,
        ),
        patch(
            "myVision.util.rknn_converter.get_rknn_model_type",
            side_effect=toolkit.detect,
        ),
        patch(
            "myVision.util.rknn_converter.MODEL_TYPE_CONFIGS", FAKE_MODEL_TYPE_CONFIGS
        ),
    ):
        yield toolkit


@contextmanager
def _openvino_toolkit(toolkit: _OpenvinoToolkit) -> Iterator[_OpenvinoToolkit]:
    """Replace the real OpenVINO conversion, so nothing is converted for real."""
    with (
        patch("openvino.convert_model", side_effect=toolkit.convert_model),
        patch("openvino.save_model", side_effect=toolkit.save_model),
    ):
        yield toolkit


class _ExporterTestCase(unittest.TestCase):
    """Gives every test a private model directory and a private staging directory."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.models = self.base / "models"
        self.models.mkdir()
        self.staging = self.base / "staging"
        self.staging.mkdir()
        self.model_contents: dict[str, bytes] = {}
        self.model = self.write_model("detector.onnx")

    def write_model(self, name: str, content: bytes = MODEL_BYTES) -> Path:
        path = self.models / name
        path.write_bytes(content)
        self.model_contents[name] = content
        return path

    def assert_original_models_untouched(self) -> None:
        self.assertEqual(sorted(os.listdir(self.models)), sorted(self.model_contents))

        for name, content in self.model_contents.items():
            self.assertEqual((self.models / name).read_bytes(), content)

    def assert_staging_holds_only_the_artifact(self, target: Path) -> None:
        self.assertEqual(os.listdir(self.staging), [target.parent.name])
        self.assertEqual(sorted(os.listdir(target.parent)), [target.name])


class TestArtifactName(unittest.TestCase):
    def test_the_name_uses_the_source_stem_and_the_backend_extension(self) -> None:
        capability = _capability("rknn")

        self.assertEqual(
            artifact_name_for(capability, "/models/detector.onnx"),
            f"detector{capability.artifact_extension}",
        )

    def test_the_name_ignores_the_directories_of_the_source(self) -> None:
        capability = _capability("openvino:CPU")

        self.assertEqual(
            artifact_name_for(capability, "/srv/models/nested/detector.onnx"),
            artifact_name_for(capability, "detector.onnx"),
        )

    def test_a_source_without_a_usable_stem_falls_back_to_model(self) -> None:
        capability = _capability("rknn")

        self.assertEqual(
            artifact_name_for(capability, "/models/"),
            f"model{capability.artifact_extension}",
        )

    def test_the_name_matches_where_the_artifact_store_puts_the_file(self) -> None:
        capability = _capability("rknn")
        fingerprint = "a" * 64

        with tempfile.TemporaryDirectory() as directory:
            store = ArtifactStore(Path(directory) / "optimized")
            stored = store.artifact_file(
                fingerprint, capability, "/models/detector.onnx"
            )

        self.assertEqual(
            stored.name, artifact_name_for(capability, "/models/detector.onnx")
        )


class TestToolchainAvailable(_ExporterTestCase):
    def _capability_with(self, toolchain: ToolchainRequirement) -> BackendCapability:
        return replace(_capability("rknn"), toolchain=toolchain)

    def test_a_backend_without_an_export_toolchain_is_not_available(self) -> None:
        capability = _capability("onnx:cuda")

        available, reason = toolchain_available(capability)

        self.assertFalse(available)
        self.assertIn("no exporter in this build", reason)

    def test_a_missing_export_module_is_reported(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(modules=("fake_runtime",))
        )

        with patch(
            "myVision.detectors.adaptation.exporters.module_importable",
            return_value=False,
        ):
            available, reason = toolchain_available(capability)

        self.assertFalse(available)
        self.assertIn("fake_runtime", reason)
        self.assertIn(capability.label, reason)

    def test_the_first_importable_alternative_satisfies_a_module_requirement(
        self,
    ) -> None:
        capability = self._capability_with(
            ToolchainRequirement(modules=("fake_first|fake_second",))
        )
        asked: list[str] = []

        def module_importable(spec: str) -> bool:
            # the helper the exporters call is the one that knows about
            # alternatives, so the stand-in resolves them the same way
            asked.append(spec)
            return any(
                alternative.strip() == "fake_second" for alternative in spec.split("|")
            )

        with patch(
            "myVision.detectors.adaptation.exporters.module_importable",
            side_effect=module_importable,
        ):
            available, reason = toolchain_available(capability)

        self.assertTrue(available)
        self.assertEqual(reason, "")
        self.assertEqual(asked, ["fake_first|fake_second"])

    def test_a_missing_export_command_is_reported(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(commands=("/opt/fake/tool",))
        )

        with patch(
            "myVision.detectors.adaptation.exporters.path_exists", return_value=False
        ):
            available, reason = toolchain_available(capability)

        self.assertFalse(available)
        self.assertIn("/opt/fake/tool", reason)

    def test_an_installed_version_below_the_minimum_is_reported(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(
                modules=("fake_runtime",),
                min_versions={"fake-dist": "2.3.2"},
            )
        )

        with (
            patch(
                "myVision.detectors.adaptation.exporters.module_importable",
                return_value=True,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                return_value="2.0.0",
            ),
        ):
            available, reason = toolchain_available(capability)

        self.assertFalse(available)
        self.assertIn("fake-dist", reason)
        self.assertIn("2.3.2", reason)
        self.assertIn("2.0.0", reason)

    def test_an_installed_version_that_meets_the_minimum_is_accepted(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(
                modules=("fake_runtime",),
                min_versions={"fake-dist": "2.3.2"},
            )
        )

        with (
            patch(
                "myVision.detectors.adaptation.exporters.module_importable",
                return_value=True,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                return_value="2.3.2",
            ),
        ):
            available, reason = toolchain_available(capability)

        self.assertTrue(available)
        self.assertEqual(reason, "")

    def test_an_unknown_installed_version_does_not_block_the_export(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(
                modules=("fake_runtime",),
                min_versions={"fake-dist": "2.3.2"},
            )
        )

        with (
            patch(
                "myVision.detectors.adaptation.exporters.module_importable",
                return_value=True,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                return_value=None,
            ),
        ):
            available, reason = toolchain_available(capability)

        self.assertTrue(available)
        self.assertEqual(reason, "")

    def test_a_satisfied_toolchain_is_available(self) -> None:
        capability = self._capability_with(
            ToolchainRequirement(
                modules=("fake_runtime",),
                commands=("/opt/fake/tool",),
                min_versions={"fake-dist": "2.3.2"},
            )
        )

        with (
            patch(
                "myVision.detectors.adaptation.exporters.module_importable",
                return_value=True,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.path_exists", return_value=True
            ),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                return_value="2.3.2",
            ),
        ):
            available, reason = toolchain_available(capability)

        self.assertTrue(available)
        self.assertEqual(reason, "")

    def test_the_check_reads_this_system_through_the_injected_helpers_only(
        self,
    ) -> None:
        capability = self._capability_with(
            ToolchainRequirement(
                modules=("fake_runtime",),
                commands=("/opt/fake/tool",),
                min_versions={"fake-dist": "2.3.2"},
            )
        )
        modules: list[str] = []
        commands: list[str] = []
        distributions: list[str] = []

        def module_importable(spec: str) -> bool:
            modules.append(spec)
            return True

        def path_exists(path: str) -> bool:
            commands.append(path)
            return True

        def installed_version(name: str) -> str:
            distributions.append(name)
            return "2.3.2"

        with (
            patch(
                "myVision.detectors.adaptation.exporters.module_importable",
                side_effect=module_importable,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.path_exists",
                side_effect=path_exists,
            ),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                side_effect=installed_version,
            ),
        ):
            toolchain_available(capability)

        self.assertEqual(modules, ["fake_runtime"])
        self.assertEqual(commands, ["/opt/fake/tool"])
        self.assertEqual(distributions, ["fake-dist"])


class TestToolchainVersions(_ExporterTestCase):
    def test_versions_are_collected_for_modules_and_pinned_distributions(self) -> None:
        capability = replace(
            _capability("rknn"),
            toolchain=ToolchainRequirement(
                modules=("fake_runtime",),
                min_versions={"fake-dist": "2.3.2"},
            ),
        )

        with patch(
            "myVision.detectors.adaptation.exporters.installed_version",
            side_effect=lambda name: f"{name}-installed",
        ):
            versions = toolchain_versions(capability)

        self.assertEqual(
            versions,
            {
                "fake_runtime": "fake_runtime-installed",
                "fake-dist": "fake-dist-installed",
            },
        )

    def test_a_module_requirement_with_alternatives_records_the_first_name(
        self,
    ) -> None:
        capability = replace(
            _capability("rknn"),
            toolchain=ToolchainRequirement(modules=("fake_first|fake_second",)),
        )
        asked: list[str] = []

        def installed_version(name: str) -> str:
            asked.append(name)
            return "1.0.0"

        with patch(
            "myVision.detectors.adaptation.exporters.installed_version",
            side_effect=installed_version,
        ):
            versions = toolchain_versions(capability)

        self.assertEqual(asked, ["fake_first"])
        self.assertEqual(versions, {"fake_first": "1.0.0"})

    def test_a_distribution_without_an_installed_version_is_skipped(self) -> None:
        capability = replace(
            _capability("rknn"),
            toolchain=ToolchainRequirement(
                modules=("fake_runtime",),
                min_versions={"fake-dist": "2.3.2"},
            ),
        )

        with patch(
            "myVision.detectors.adaptation.exporters.installed_version",
            side_effect=lambda name: "1.0.0" if name == "fake_runtime" else None,
        ):
            versions = toolchain_versions(capability)

        self.assertEqual(versions, {"fake_runtime": "1.0.0"})

    def test_a_backend_without_an_export_toolchain_records_nothing(self) -> None:
        capability = _capability("onnx:cuda")

        with patch(
            "myVision.detectors.adaptation.exporters.installed_version",
            side_effect=AssertionError("no version lookup is expected"),
        ):
            versions = toolchain_versions(capability)

        self.assertEqual(versions, {})


class TestRknnExport(_ExporterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.capability = _capability("rknn")
        self.target = _target_for(self.capability, self.staging, "detector")

    def _export(
        self, source: Path | None = None, params: ModelInputParams | None = None
    ) -> ExportResult:
        return export(
            self.capability,
            source or self.model,
            self.target,
            params or _params(FAKE_MODEL_TYPE),
            self.staging,
        )

    def test_the_toolkit_is_given_a_staged_onnx_copy_of_the_model(self) -> None:
        toolkit = _RknnToolkit()

        with _rknn_toolkit(toolkit):
            self._export()

        self.assertEqual(len(toolkit.convert_calls), 1)
        call = toolkit.convert_calls[0]

        staged = Path(call["onnx_path"])
        self.assertEqual(staged, self.staging / "source.onnx")
        self.assertTrue(call["source_exists"])
        self.assertEqual(call["source_bytes"], MODEL_BYTES)
        self.assertEqual(call["output_path"], str(self.target))

    def test_the_export_writes_nothing_next_to_the_original_model(self) -> None:
        with _rknn_toolkit(_RknnToolkit()):
            self._export()

        self.assert_original_models_untouched()
        self.assert_staging_holds_only_the_artifact(self.target)
        self.assertEqual(self.target.read_bytes(), ARTIFACT_BYTES)

    def test_an_extension_less_model_is_never_copied_next_to_itself(self) -> None:
        # the converter copies "<input>.onnx" next to its input when the input
        # does not already end in .onnx, so it must only ever see the staged copy
        source = self.write_model("extensionless")
        toolkit = _RknnToolkit()

        with _rknn_toolkit(toolkit):
            self._export(source=source)

        self.assertEqual(len(toolkit.convert_calls), 1)
        self.assertTrue(toolkit.convert_calls[0]["onnx_path"].endswith(".onnx"))
        self.assertEqual(
            Path(toolkit.convert_calls[0]["onnx_path"]).parent, self.staging
        )
        self.assertFalse((self.models / "extensionless.onnx").exists())
        self.assert_original_models_untouched()

    def test_the_staged_copy_is_removed_after_a_successful_export(self) -> None:
        with _rknn_toolkit(_RknnToolkit()):
            self._export()

        self.assertFalse((self.staging / "source.onnx").exists())
        self.assert_staging_holds_only_the_artifact(self.target)

    def test_a_declared_model_type_is_used_without_detection(self) -> None:
        toolkit = _RknnToolkit()

        with _rknn_toolkit(toolkit):
            self._export(params=_params(FAKE_MODEL_TYPE))

        self.assertEqual(toolkit.detect_calls, [])
        self.assertEqual(toolkit.convert_calls[0]["model_type"], FAKE_MODEL_TYPE)

    def test_the_model_type_is_detected_when_the_model_declares_none(self) -> None:
        toolkit = _RknnToolkit(detected_model_type=FAKE_MODEL_TYPE)

        with _rknn_toolkit(toolkit):
            self._export(params=_params(None))

        self.assertEqual(toolkit.detect_calls, [str(self.model)])
        self.assertEqual(toolkit.convert_calls[0]["model_type"], FAKE_MODEL_TYPE)

    def test_the_declared_quantization_is_passed_to_the_toolkit(self) -> None:
        for declared, expected in (("true", True), ("false", False)):
            with self.subTest(quantization=declared):
                capability = replace(
                    self.capability, export_params={"quantization": declared}
                )
                toolkit = _RknnToolkit()

                with _rknn_toolkit(toolkit):
                    export(
                        capability,
                        self.model,
                        self.target,
                        _params(FAKE_MODEL_TYPE),
                        self.staging,
                    )

                self.assertEqual(toolkit.convert_calls[0]["quantization"], expected)

    def test_a_model_type_without_conversion_settings_fails_the_export(self) -> None:
        toolkit = _RknnToolkit()

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export(params=_params("unsupported-model-type"))

        self.assertIn("unsupported-model-type", str(raised.exception))
        self.assertEqual(toolkit.convert_calls, [])
        self.assertFalse(self.target.exists())
        self.assertEqual(os.listdir(self.staging), [self.target.parent.name])
        self.assertEqual(os.listdir(self.target.parent), [])
        self.assert_original_models_untouched()

    def test_an_undetectable_model_type_fails_the_export(self) -> None:
        toolkit = _RknnToolkit(detected_model_type=None)

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export(params=_params(None))

        self.assertIn("unknown", str(raised.exception))
        self.assertEqual(toolkit.convert_calls, [])
        self.assertFalse(self.target.exists())
        self.assert_original_models_untouched()

    def test_a_toolkit_that_reports_a_failure_fails_the_export(self) -> None:
        toolkit = _RknnToolkit(result=False)

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertIn("could not convert the model", str(raised.exception))
        self.assertEqual(len(toolkit.convert_calls), 1)
        self.assert_original_models_untouched()

    def test_an_export_that_writes_no_artifact_fails(self) -> None:
        toolkit = _RknnToolkit(write_artifact=False)

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertIn(self.target.name, str(raised.exception))
        self.assertIn("did not produce", str(raised.exception))
        self.assert_original_models_untouched()

    def test_an_unexpected_toolkit_failure_is_wrapped(self) -> None:
        failure = RuntimeError("the toolkit crashed")
        toolkit = _RknnToolkit(error=failure)

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertIn("RuntimeError", str(raised.exception))
        self.assertIn("the toolkit crashed", str(raised.exception))
        self.assertIn(self.capability.label, str(raised.exception))
        self.assertIs(raised.exception.__cause__, failure)
        self.assert_original_models_untouched()

    def test_an_export_error_of_the_toolkit_is_not_wrapped_again(self) -> None:
        toolkit = _RknnToolkit(error=ExportError("the toolkit refused this model"))

        with _rknn_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertEqual(str(raised.exception), "the toolkit refused this model")
        self.assertIsNone(raised.exception.__cause__)
        self.assert_original_models_untouched()


@unittest.skipUnless(OPENVINO_INSTALLED, "the openvino module is not installed here")
class TestOpenvinoExport(_ExporterTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.capability = _capability("openvino:CPU")
        self.target = _target_for(self.capability, self.staging, "detector")

    def _export(self, capability: BackendCapability | None = None) -> ExportResult:
        return export(
            capability or self.capability,
            self.model,
            self.target,
            _params(),
            self.staging,
        )

    def test_the_original_model_is_converted_and_saved_into_staging(self) -> None:
        toolkit = _OpenvinoToolkit()

        with _openvino_toolkit(toolkit):
            result = self._export()

        self.assertEqual(toolkit.convert_calls, [str(self.model)])
        self.assertEqual(len(toolkit.save_calls), 1)
        self.assertEqual(toolkit.save_calls[0]["model"], "the-converted-model")
        self.assertEqual(toolkit.save_calls[0]["path"], str(self.target))
        self.assertEqual(toolkit.save_calls[0]["compress_to_fp16"], False)

        self.assertEqual(result.artifact_path, self.target)
        self.assertEqual(self.target.read_bytes(), ARTIFACT_BYTES)
        self.assert_staging_holds_only_the_artifact(self.target)
        self.assert_original_models_untouched()

    def test_the_declared_fp16_compression_is_passed_to_the_converter(self) -> None:
        for declared, expected in (("true", True), ("false", False)):
            with self.subTest(compress_to_fp16=declared):
                capability = replace(
                    self.capability, export_params={"compress_to_fp16": declared}
                )
                toolkit = _OpenvinoToolkit()

                with _openvino_toolkit(toolkit):
                    self._export(capability)

                self.assertEqual(toolkit.save_calls[0]["compress_to_fp16"], expected)

    def test_a_conversion_failure_fails_the_export(self) -> None:
        toolkit = _OpenvinoToolkit(error=RuntimeError("the model is not supported"))

        with _openvino_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertIn("RuntimeError", str(raised.exception))
        self.assertIn("the model is not supported", str(raised.exception))
        self.assertEqual(toolkit.save_calls, [])
        self.assertFalse(self.target.exists())
        self.assert_original_models_untouched()

    def test_an_export_that_writes_no_artifact_fails(self) -> None:
        toolkit = _OpenvinoToolkit(write_artifact=False)

        with _openvino_toolkit(toolkit):
            with self.assertRaises(ExportError) as raised:
                self._export()

        self.assertIn("did not produce", str(raised.exception))
        self.assertIn(self.target.name, str(raised.exception))
        self.assert_original_models_untouched()

    def test_every_openvino_backend_of_the_table_uses_the_same_exporter(self) -> None:
        keys = [
            capability.key
            for capability in (
                _capability("openvino:CPU"),
                _capability("openvino:GPU"),
                _capability("openvino:NPU"),
            )
        ]
        self.assertEqual(len(keys), 3)

        for key in keys:
            with self.subTest(key=key):
                capability = _capability(key)
                self.assertEqual(capability.exporter, "openvino")
                self.assertTrue(capability.exportable)

                target = _target_for(capability, self.staging, "detector")
                toolkit = _OpenvinoToolkit()

                with _openvino_toolkit(toolkit):
                    result = export(
                        capability, self.model, target, _params(), self.staging
                    )

                self.assertEqual(result.artifact_path, target)
                self.assertEqual(toolkit.save_calls[0]["path"], str(target))
                self.assert_original_models_untouched()


class TestExportContract(_ExporterTestCase):
    def test_a_backend_that_is_not_exportable_is_rejected(self) -> None:
        capability = _capability("onnx:cuda")
        target = _target_for(capability, self.staging, "detector")

        with self.assertRaises(ExportError) as raised:
            export(capability, self.model, target, _params(), self.staging)

        self.assertIn("no exporter in this build", str(raised.exception))
        self.assertIn(capability.label, str(raised.exception))
        self.assertFalse(target.exists())
        self.assert_original_models_untouched()

    def test_a_backend_without_a_registered_exporter_is_rejected(self) -> None:
        capability = replace(
            _capability("rknn"), exportable=True, exporter="does-not-exist"
        )
        target = _target_for(capability, self.staging, "detector")

        with self.assertRaises(ExportError) as raised:
            export(capability, self.model, target, _params(), self.staging)

        self.assertIn("no exporter is registered", str(raised.exception))
        self.assertIn("does-not-exist", str(raised.exception))
        self.assertFalse(target.exists())

    def test_a_missing_original_model_is_rejected(self) -> None:
        capability = _capability("rknn")
        target = _target_for(capability, self.staging, "detector")
        missing = self.models / "missing.onnx"

        with self.assertRaises(ExportError) as raised:
            export(capability, missing, target, _params(), self.staging)

        self.assertIn("does not exist", str(raised.exception))
        self.assertIn("missing.onnx", str(raised.exception))
        self.assertFalse(target.exists())
        self.assert_original_models_untouched()

    def test_the_target_directory_is_created_inside_staging(self) -> None:
        capability = _capability("rknn")
        target = self.staging / "deep" / "nested" / "detector.rknn"

        with _rknn_toolkit(_RknnToolkit()):
            result = export(
                capability,
                self.model,
                target,
                _params(FAKE_MODEL_TYPE),
                self.staging,
            )

        self.assertTrue(target.is_file())
        self.assertEqual(result.artifact_path, target)
        self.assert_original_models_untouched()

    def test_the_result_reports_the_artifact_the_versions_and_the_duration(
        self,
    ) -> None:
        capability = _capability("rknn")
        target = _target_for(capability, self.staging, "detector")

        with (
            _rknn_toolkit(_RknnToolkit()),
            patch(
                "myVision.detectors.adaptation.exporters.installed_version",
                side_effect=lambda name: f"{name}-installed",
            ),
        ):
            result = export(
                capability,
                self.model,
                target,
                _params(FAKE_MODEL_TYPE),
                self.staging,
            )

        self.assertIsInstance(result, ExportResult)
        self.assertEqual(result.artifact_path, target)
        self.assertEqual(
            result.toolchain_versions,
            {
                name: f"{name}-installed"
                for name in (
                    *capability.toolchain.modules,
                    *capability.toolchain.min_versions,
                )
            },
        )
        self.assertGreaterEqual(result.seconds, 0.0)
