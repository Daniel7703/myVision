"""Tests for the artifact fingerprint and the model content digest."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from myVision.detectors.adaptation.fingerprint import (
    FINGERPRINT_VERSION,
    FingerprintInputs,
    companion_paths,
    compute_fingerprint,
    digest_file,
    model_content_digest,
)

MODEL_BYTES = b"original-model-bytes" * 64
COMPANION_BYTES = b"original-weight-bytes" * 64


def _inputs(**overrides: object) -> FingerprintInputs:
    """One baseline set of fingerprint inputs, with single factors replaced."""
    values: dict[str, object] = {
        "source_path": "/models/detector.onnx",
        "source_digest": "a" * 64,
        "source_format": "onnx",
        "backend_key": "rknn",
        "export_params": {"quantization": "false"},
        "input_params": {"width": 320, "height": 320, "input_tensor": "nhwc"},
        "toolchain_versions": {"rknn-toolkit2": "2.3.2", "torch": "2.5.1"},
        "device": "rknn",
    }
    values.update(overrides)
    return FingerprintInputs(**values)  # type: ignore[arg-type]


class _ModelDirectoryTestCase(unittest.TestCase):
    """Gives every test a private directory that stands in for the model cache."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.models = Path(self._tmp.name) / "models"
        self.models.mkdir()

    def write_model(
        self, name: str = "detector.onnx", content: bytes = MODEL_BYTES
    ) -> Path:
        path = self.models / name
        path.write_bytes(content)
        return path

    def listing(self) -> list[str]:
        return sorted(os.listdir(self.models))


class TestDigestFile(_ModelDirectoryTestCase):
    def test_digest_matches_the_sha256_of_the_file(self) -> None:
        path = self.write_model()
        self.assertEqual(
            digest_file(str(path)), hashlib.sha256(MODEL_BYTES).hexdigest()
        )

    def test_digest_reads_a_file_larger_than_one_chunk(self) -> None:
        # larger than the chunk size the digest reads with, so the read loop
        # has to run more than once
        content = bytes(range(256)) * (4 * 1024 * 4)
        path = self.write_model(content=content)
        self.assertGreater(path.stat().st_size, 1024 * 1024)
        self.assertEqual(digest_file(str(path)), hashlib.sha256(content).hexdigest())

    def test_digest_is_stable_across_calls(self) -> None:
        path = self.write_model()
        self.assertEqual(digest_file(str(path)), digest_file(str(path)))

    def test_digest_changes_when_the_content_changes(self) -> None:
        path = self.write_model()
        before = digest_file(str(path))
        path.write_bytes(MODEL_BYTES + b"one-more-byte")
        self.assertNotEqual(digest_file(str(path)), before)

    def test_digesting_a_model_creates_no_file_next_to_it(self) -> None:
        path = self.write_model()
        before = self.listing()

        model_content_digest(str(path), "onnx")

        self.assertEqual(self.listing(), before)
        self.assertEqual(path.read_bytes(), MODEL_BYTES)


class TestModelContentDigest(_ModelDirectoryTestCase):
    def test_digest_covers_the_companion_bin_of_an_openvino_ir_model(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        bin_path = self.write_model("detector.bin", COMPANION_BYTES)

        self.assertEqual(
            companion_paths(str(xml_path), "openvino-ir"), (str(bin_path),)
        )
        self.assertNotEqual(
            model_content_digest(str(xml_path), "openvino-ir"),
            digest_file(str(xml_path)),
        )

    def test_changing_the_bin_changes_the_ir_digest(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        bin_path = self.write_model("detector.bin", COMPANION_BYTES)
        before = model_content_digest(str(xml_path), "openvino-ir")

        bin_path.write_bytes(COMPANION_BYTES + b"one-more-weight")

        self.assertNotEqual(model_content_digest(str(xml_path), "openvino-ir"), before)

    def test_changing_the_xml_changes_the_ir_digest(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        self.write_model("detector.bin", COMPANION_BYTES)
        before = model_content_digest(str(xml_path), "openvino-ir")

        xml_path.write_bytes(b"<net version='2'/>")

        self.assertNotEqual(model_content_digest(str(xml_path), "openvino-ir"), before)

    def test_an_ir_model_without_a_bin_is_digested_on_its_own(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        alone = model_content_digest(str(xml_path), "openvino-ir")

        self.assertEqual(companion_paths(str(xml_path), "openvino-ir"), ())
        self.write_model("detector.bin", COMPANION_BYTES)
        self.assertNotEqual(model_content_digest(str(xml_path), "openvino-ir"), alone)

    def test_a_companion_is_ignored_for_another_source_format(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        bin_path = self.write_model("detector.bin", COMPANION_BYTES)
        before = model_content_digest(str(xml_path), "onnx")

        bin_path.write_bytes(COMPANION_BYTES + b"one-more-weight")

        self.assertEqual(companion_paths(str(xml_path), "onnx"), ())
        self.assertEqual(model_content_digest(str(xml_path), "onnx"), before)

    def test_a_companion_is_ignored_for_a_path_that_is_not_an_xml(self) -> None:
        bin_path = self.write_model("detector.bin", COMPANION_BYTES)
        self.write_model("detector.xml", b"<net/>")

        self.assertEqual(companion_paths(str(bin_path), "openvino-ir"), ())

    def test_digesting_an_ir_model_creates_no_file_next_to_it(self) -> None:
        xml_path = self.write_model("detector.xml", b"<net/>")
        self.write_model("detector.bin", COMPANION_BYTES)
        before = self.listing()

        model_content_digest(str(xml_path), "openvino-ir")
        compute_fingerprint(
            _inputs(
                source_path=str(xml_path),
                source_digest=model_content_digest(str(xml_path), "openvino-ir"),
                source_format="openvino-ir",
                backend_key="openvino:CPU",
            )
        )

        self.assertEqual(self.listing(), before)
        self.assertEqual(xml_path.read_bytes(), b"<net/>")
        self.assertEqual((self.models / "detector.bin").read_bytes(), COMPANION_BYTES)

    def test_two_models_with_the_same_content_share_a_digest(self) -> None:
        first = self.write_model("first.onnx")
        second = self.write_model("second.onnx")

        self.assertEqual(
            model_content_digest(str(first), "onnx"),
            model_content_digest(str(second), "onnx"),
        )


class TestComputeFingerprint(unittest.TestCase):
    def test_equal_inputs_give_an_equal_fingerprint(self) -> None:
        self.assertEqual(compute_fingerprint(_inputs()), compute_fingerprint(_inputs()))

    def test_the_fingerprint_is_a_usable_directory_name(self) -> None:
        fingerprint = compute_fingerprint(_inputs())
        self.assertEqual(len(fingerprint), 64)
        self.assertTrue(
            all(character in "0123456789abcdef" for character in fingerprint)
        )

    def test_changing_the_source_digest_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(source_digest="b" * 64)),
        )

    def test_changing_the_source_format_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(source_format="openvino-ir")),
        )

    def test_changing_the_backend_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(backend_key="openvino:NPU")),
        )

    def test_changing_an_export_param_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(export_params={"quantization": "true"})),
        )

    def test_adding_an_export_param_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(
                _inputs(export_params={"quantization": "false", "extra": "1"})
            ),
        )

    def test_changing_an_input_param_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(
                _inputs(
                    input_params={
                        "width": 640,
                        "height": 320,
                        "input_tensor": "nhwc",
                    }
                )
            ),
        )

    def test_changing_a_toolchain_version_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(
                _inputs(
                    toolchain_versions={
                        "rknn-toolkit2": "2.3.3",
                        "torch": "2.5.1",
                    }
                )
            ),
        )

    def test_changing_the_device_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(device="GPU")),
        )

    def test_dropping_the_device_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            compute_fingerprint(_inputs()),
            compute_fingerprint(_inputs(device=None)),
        )

    def test_the_order_of_the_mappings_does_not_change_the_fingerprint(self) -> None:
        self.assertEqual(
            compute_fingerprint(
                _inputs(toolchain_versions={"torch": "2.5.1", "rknn-toolkit2": "2.3.2"})
            ),
            compute_fingerprint(
                _inputs(toolchain_versions={"rknn-toolkit2": "2.3.2", "torch": "2.5.1"})
            ),
        )

    def test_moving_the_model_does_not_change_the_fingerprint(self) -> None:
        # identity is the model content, so a model that was moved or renamed
        # keeps reusing the artifact that was already built for it
        self.assertEqual(
            compute_fingerprint(_inputs(source_path="/models/detector.onnx")),
            compute_fingerprint(_inputs(source_path="/srv/models/renamed.onnx")),
        )

    def test_the_payload_records_the_fingerprint_version(self) -> None:
        payload = _inputs().payload()
        self.assertEqual(payload["fingerprint_version"], FINGERPRINT_VERSION)
        self.assertEqual(payload["backend"], "rknn")
        self.assertEqual(payload["source_digest"], "a" * 64)

    def test_the_payload_is_stable_for_equal_inputs(self) -> None:
        self.assertEqual(_inputs().payload(), _inputs().payload())


class TestFingerprintOfARealModel(_ModelDirectoryTestCase):
    def test_a_changed_model_file_produces_a_new_fingerprint(self) -> None:
        path = self.write_model()
        before = self.listing()

        first = compute_fingerprint(
            _inputs(source_path=str(path), source_digest=digest_file(str(path)))
        )
        path.write_bytes(MODEL_BYTES + b"retrained")
        second = compute_fingerprint(
            _inputs(source_path=str(path), source_digest=digest_file(str(path)))
        )

        self.assertNotEqual(first, second)
        self.assertEqual(self.listing(), before)
