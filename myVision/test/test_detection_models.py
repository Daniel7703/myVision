"""Tests for detection model import, validation, and security helpers."""

import io
import json
import os
import socket
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from fastapi import UploadFile
from pydantic import ValidationError

from myVision.api import detection_models as dm
from myVision.api.defs.request.detection_models_body import DetectionModelMetadata
from myVision.config import FrigateConfig
from myVision.detectors.detector_config import (
    InputDTypeEnum,
    InputTensorEnum,
    ModelTypeEnum,
    PixelFormatEnum,
)

try:
    import openvino as ov
    import openvino.opset13 as opset
except ImportError:  # pragma: no cover - OpenVINO ships with the image
    ov = None
    opset = None


def tensor_spec(
    name: str, shape: tuple[int | None, ...], dtype: str = "float32"
) -> dm.TensorSpec:
    return dm.TensorSpec(name=name, shape=shape, dtype=dtype)


def yolo_inspection(
    *,
    input_shape: tuple[int, ...] = (1, 3, 640, 640),
    output_shape: tuple[int, ...] = (1, 84, 8400),
    dtype: str = "float32",
    preset: str | None = None,
) -> dm.ModelInspection:
    return dm.analyze_model(
        "onnx",
        [tensor_spec("images", input_shape, dtype)],
        [tensor_spec("output0", output_shape, dtype)],
        preset=preset,
    )


def labelmap(count: int) -> str:
    return "\n".join(f"class_{index}" for index in range(count))


def write_openvino_ir(
    directory: str,
    *,
    input_shape: tuple[int, ...] = (1, 3, 64, 64),
    output_shape: tuple[int, ...] = (1, 84, 10),
    name: str = "model",
) -> str:
    """Write a minimal OpenVINO IR with a fixed input and constant output."""
    xml_path = os.path.join(directory, f"{name}.xml")
    source = opset.parameter(input_shape, ov.Type.f32, name="images")
    output = opset.constant(np.zeros(output_shape, dtype=np.float32))
    result = opset.result(output, name="output0")
    model = ov.Model([result], [source], "test")
    ov.save_model(model, xml_path, compress_to_fp16=False)
    return xml_path


class TestAnalyzeModel(unittest.TestCase):
    def test_accepts_yolo_one_to_many_output(self):
        inspection = yolo_inspection(preset="yolo26n")

        self.assertEqual(inspection.input_shape, (1, 3, 640, 640))
        self.assertEqual(inspection.output_shapes, ((1, 84, 8400),))
        self.assertEqual(inspection.input_layout, InputTensorEnum.nchw)
        self.assertEqual(inspection.input_pixel_format, PixelFormatEnum.rgb)
        self.assertEqual(inspection.input_dtype, InputDTypeEnum.float)
        self.assertEqual(inspection.model_type, ModelTypeEnum.yologeneric)
        self.assertEqual(inspection.class_count, 80)

    def test_infers_class_count_from_transposed_output(self):
        inspection = yolo_inspection(output_shape=(1, 8400, 84))

        self.assertEqual(inspection.model_type, ModelTypeEnum.yologeneric)
        self.assertEqual(inspection.class_count, 80)

    def test_infers_class_count_with_dynamic_anchor_dimension(self):
        inspection = dm.analyze_model(
            "onnx",
            [tensor_spec("images", (1, 3, 640, 640))],
            [tensor_spec("output0", (1, 84, None))],
        )

        self.assertEqual(inspection.class_count, 80)

    def test_infers_class_count_from_multiple_heads(self):
        inspection = dm.analyze_model(
            "onnx",
            [tensor_spec("images", (1, 3, 640, 640))],
            [
                tensor_spec("head_s", (1, 85, 80, 80)),
                tensor_spec("head_m", (1, 85, 40, 40)),
                tensor_spec("head_l", (1, 85, 20, 20)),
            ],
        )

        self.assertEqual(inspection.model_type, ModelTypeEnum.yologeneric)
        self.assertEqual(inspection.class_count, 80)

    def test_accepts_nhwc_input(self):
        inspection = dm.analyze_model(
            "onnx",
            [tensor_spec("images", (1, 640, 640, 3))],
            [tensor_spec("output0", (1, 84, 8400))],
        )

        self.assertEqual(inspection.input_layout, InputTensorEnum.nhwc)
        self.assertEqual(inspection.input_width, 640)
        self.assertEqual(inspection.input_height, 640)

    def test_rejects_non_4d_input(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "must be 4D"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, 640))],
                [tensor_spec("output0", (1, 84, 8400))],
            )

    def test_rejects_dynamic_input_dimensions(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "fixed shape"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, None, 640))],
                [tensor_spec("output0", (1, 84, 8400))],
            )

    def test_rejects_missing_outputs(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "no outputs"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, 640, 640))],
                [],
            )

    def test_rejects_end_to_end_detection_head(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "end-to-end"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, 640, 640))],
                [tensor_spec("detections", (1, 300, 6))],
            )

    def test_rejects_unsupported_channel_count(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "1, 3 or 4 channels"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 6, 640, 640))],
                [tensor_spec("output0", (1, 84, 8400))],
                declared_layout=InputTensorEnum.nchw,
            )

    def test_preset_rejects_wrong_input_shape(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "1x3x640x640"):
            yolo_inspection(input_shape=(1, 3, 320, 320), preset="yolo26n")

    def test_preset_rejects_conflicting_layout(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "input layout"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, 640, 640))],
                [tensor_spec("output0", (1, 84, 8400))],
                declared_layout=InputTensorEnum.nhwc,
                preset="yolo26n",
            )

    def test_declared_dtype_must_match_runtime_type(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "does not match"):
            dm.analyze_model(
                "onnx",
                [tensor_spec("images", (1, 3, 640, 640), "tensor(int32)")],
                [tensor_spec("output0", (1, 84, 8400))],
                declared_dtype=InputDTypeEnum.float,
            )


class TestLabelmapValidation(unittest.TestCase):
    def test_counts_plain_lines(self):
        self.assertEqual(dm.count_labelmap_classes(labelmap(80)), 80)

    def test_counts_unique_indices(self):
        text = "0 person\n1 car\n1 vehicle\n2 dog\n"

        self.assertEqual(dm.count_labelmap_classes(text), 3)

    def test_rejects_empty_labelmap(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "empty"):
            dm.count_labelmap_classes("  \n")

    def test_rejects_mixed_indexed_labelmap(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "Invalid labelmap"):
            dm.count_labelmap_classes("0 person\ncar\n")

    def test_matching_labelmap_passes(self):
        inspection = yolo_inspection()

        count = dm.validate_labelmap(inspection, labelmap_text=labelmap(80))

        self.assertEqual(count, 80)

    def test_mismatched_labelmap_is_rejected(self):
        inspection = yolo_inspection()

        with self.assertRaisesRegex(
            dm.DetectionModelError, "expected 80 classes, got 91"
        ):
            dm.validate_labelmap(inspection, labelmap_text=labelmap(91))

    def test_unknown_model_classes_require_expected_classes(self):
        inspection = dm.analyze_model(
            "onnx",
            [tensor_spec("images", (1, 3, 640, 640))],
            [tensor_spec("output0", (1, 300))],
        )

        with self.assertRaisesRegex(dm.DetectionModelError, "expected_classes"):
            dm.validate_labelmap(inspection, labelmap_text=labelmap(80))

    def test_expected_classes_must_match_model_output(self):
        inspection = yolo_inspection()

        with self.assertRaisesRegex(dm.DetectionModelError, "does not match"):
            dm.validate_labelmap(inspection, expected_classes=91)


class TestOnnxInspection(unittest.TestCase):
    def _session(self, input_shape, output_shape):
        input_node = SimpleNamespace(
            name="images", shape=list(input_shape), type="tensor(float)"
        )
        output_node = SimpleNamespace(
            name="output0", shape=list(output_shape), type="tensor(float)"
        )
        session = Mock()
        session.get_inputs.return_value = [input_node]
        session.get_outputs.return_value = [output_node]
        return session

    def test_reads_shapes_with_onnxruntime(self):
        session = self._session((1, 3, 640, 640), (1, 84, 8400))

        with patch("onnxruntime.InferenceSession", return_value=session) as ctor:
            inputs, outputs = dm.read_onnx_model("/tmp/model.onnx")

        ctor.assert_called_once_with(
            "/tmp/model.onnx", providers=["CPUExecutionProvider"]
        )
        self.assertEqual(inputs[0].shape, (1, 3, 640, 640))
        self.assertEqual(outputs[0].shape, (1, 84, 8400))

    def test_normalizes_dynamic_dimensions(self):
        session = self._session((None, 3, "height", 640), (1, 84, "anchors"))

        with patch("onnxruntime.InferenceSession", return_value=session):
            inputs, outputs = dm.read_onnx_model("/tmp/model.onnx")

        self.assertEqual(inputs[0].shape, (None, 3, None, 640))
        self.assertEqual(outputs[0].shape, (1, 84, None))

    def test_wraps_runtime_errors(self):
        with patch(
            "onnxruntime.InferenceSession", side_effect=RuntimeError("bad graph")
        ):
            with self.assertRaisesRegex(dm.DetectionModelError, "bad graph"):
                dm.read_onnx_model("/tmp/model.onnx")


@unittest.skipUnless(ov is not None, "OpenVINO is not installed")
class TestOpenvinoInspection(unittest.TestCase):
    def test_reads_shapes_from_ir(self):
        with tempfile.TemporaryDirectory() as directory:
            xml_path = write_openvino_ir(directory)

            inputs, outputs = dm.read_openvino_model(xml_path)

        self.assertEqual(inputs[0].name, "images")
        self.assertEqual(inputs[0].shape, (1, 3, 64, 64))
        self.assertEqual(inputs[0].dtype, "f32")
        self.assertEqual(outputs[0].name, "output0")
        self.assertEqual(outputs[0].shape, (1, 84, 10))

    def test_reads_dynamic_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            xml_path = write_openvino_ir(directory, input_shape=(-1, 3, 64, 64))

            inputs, _outputs = dm.read_openvino_model(xml_path)

        self.assertEqual(inputs[0].shape, (None, 3, 64, 64))

    def test_requires_matching_bin(self):
        with tempfile.TemporaryDirectory() as directory:
            xml_path = os.path.join(directory, "model.xml")
            with open(xml_path, "w", encoding="utf-8") as xml_file:
                xml_file.write("<net/>")

            with self.assertRaisesRegex(dm.DetectionModelError, ".bin"):
                dm.read_openvino_model(xml_path)


class TestFileValidation(unittest.TestCase):
    def test_accepts_normal_model_name(self):
        self.assertEqual(
            dm._validated_upload_name("my model.onnx", dm.MODEL_EXTENSIONS),
            "my model.onnx",
        )

    def test_rejects_traversal_names(self):
        for filename in ("../../evil.onnx", "dir/model.onnx", "..", "a\x00b.onnx"):
            with self.subTest(filename=filename):
                with self.assertRaises(dm.DetectionModelError):
                    dm._validated_upload_name(filename, dm.MODEL_EXTENSIONS)

    def test_rejects_extension_outside_whitelist(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "Unsupported"):
            dm._validated_upload_name("model.exe", dm.MODEL_EXTENSIONS)

    def test_derives_filename_from_url(self):
        self.assertEqual(
            dm._filename_from_url("https://example.com/models/yolo%20model.onnx?x=1"),
            "yolo model.onnx",
        )


class TestUrlSecurity(unittest.TestCase):
    @staticmethod
    def _addrinfo(*addresses: str):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
            for address in addresses
        ]

    def _validate(self, url: str, *addresses: str):
        with patch(
            "myVision.api.detection_models.socket.getaddrinfo",
            return_value=self._addrinfo(*addresses),
        ):
            dm._validate_external_url(url)

    def test_accepts_public_https_url(self):
        self._validate("https://example.com/model.onnx", "93.184.216.34")

    def test_rejects_non_https_url(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "HTTPS"):
            dm._validate_external_url("http://example.com/model.onnx")

    def test_rejects_embedded_credentials(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "credentials"):
            dm._validate_external_url("https://user:secret@example.com/model.onnx")

    def test_rejects_loopback(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "loopback"):
            self._validate("https://example.com/model.onnx", "127.0.0.1")

    def test_rejects_ipv6_loopback(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "loopback"):
            self._validate("https://example.com/model.onnx", "::1")

    def test_rejects_private_address(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "private"):
            self._validate("https://example.com/model.onnx", "10.1.2.3")

    def test_rejects_link_local_address(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "link-local"):
            self._validate("https://example.com/model.onnx", "169.254.10.1")

    def test_rejects_reserved_address(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "reserved"):
            self._validate("https://example.com/model.onnx", "240.0.0.1")

    def test_rejects_any_private_result(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "private"):
            self._validate(
                "https://example.com/model.onnx", "93.184.216.34", "192.168.1.5"
            )

    def test_rejects_unresolvable_host(self):
        with patch(
            "myVision.api.detection_models.socket.getaddrinfo",
            side_effect=socket.gaierror("nope"),
        ):
            with self.assertRaisesRegex(dm.DetectionModelError, "resolve"):
                dm._validate_external_url("https://example.com/model.onnx")


class FakeResponse:
    def __init__(self, status_code=200, headers=None, chunks=()):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def iter_content(self, chunk_size):
        yield from self._chunks


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


class TestUrlDownload(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.destination = os.path.join(self.directory.name, "model.onnx")

    @staticmethod
    def _resolve(host, port, **_kwargs):
        address = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
        ]

    def test_revalidates_each_redirect_hop(self):
        session = FakeSession(
            [FakeResponse(302, {"location": "https://127.0.0.1/evil.onnx"})]
        )

        with patch(
            "myVision.api.detection_models.socket.getaddrinfo",
            side_effect=self._resolve,
        ):
            with self.assertRaisesRegex(dm.DetectionModelError, "not allowed"):
                dm._download_to_path(
                    "https://example.com/model.onnx",
                    self.destination,
                    max_bytes=1024,
                    session=session,
                )

        self.assertEqual(len(session.requests), 1)
        self.assertFalse(session.requests[0][1]["allow_redirects"])
        self.assertFalse(os.path.exists(self.destination))

    def test_enforces_size_cap_while_streaming(self):
        session = FakeSession([FakeResponse(200, chunks=[b"12345"])])

        with patch(
            "myVision.api.detection_models.socket.getaddrinfo",
            return_value=[
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    ("93.184.216.34", 443),
                )
            ],
        ):
            with self.assertRaisesRegex(dm.DetectionModelError, "larger"):
                dm._download_to_path(
                    "https://example.com/model.onnx",
                    self.destination,
                    max_bytes=4,
                    session=session,
                )

        self.assertFalse(os.path.exists(self.destination))

    def test_sets_connect_and_read_timeout(self):
        session = FakeSession([FakeResponse(200, chunks=[b"model"])])

        with patch(
            "myVision.api.detection_models.socket.getaddrinfo",
            return_value=[
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    ("93.184.216.34", 443),
                )
            ],
        ):
            final_url = dm._download_to_path(
                "https://example.com/model.onnx",
                self.destination,
                max_bytes=1024,
                session=session,
            )

        self.assertEqual(final_url, "https://example.com/model.onnx")
        self.assertEqual(session.requests[0][1]["timeout"], dm.URL_TIMEOUT)


class TestImportUpload(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache_patch = patch.object(dm, "MODEL_CACHE_DIR", self.directory.name)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

        self.inspection = yolo_inspection()

    def _upload(self, filename, contents, **kwargs):
        return UploadFile(file=io.BytesIO(contents), filename=filename, **kwargs)

    def test_publishes_complete_asset_atomically(self):
        metadata = DetectionModelMetadata(preset="yolo26n", license="AGPL-3.0")

        with patch.object(dm, "inspect_model", return_value=self.inspection):
            entry = dm.import_uploaded_model(
                self._upload("my model.onnx", b"weights"),
                None,
                self._upload("labels.txt", labelmap(80).encode()),
                metadata,
            )

        asset_dir = os.path.join(self.directory.name, "imported", entry["model_id"])
        self.assertTrue(os.path.isfile(os.path.join(asset_dir, "model.onnx")))
        self.assertTrue(os.path.isfile(os.path.join(asset_dir, "labelmap.txt")))

        with open(os.path.join(asset_dir, "metadata.json"), encoding="utf-8") as f:
            stored = json.load(f)

        self.assertEqual(stored["original_filename"], "my model.onnx")
        self.assertEqual(stored["source"], "upload")
        self.assertEqual(stored["license"], "AGPL-3.0")
        self.assertEqual(stored["class_count"], 80)
        self.assertEqual(stored["labelmap_class_count"], 80)
        self.assertEqual(stored["preset"], "yolo26n")
        self.assertEqual(stored["input_shape"], [1, 3, 640, 640])

        leftovers = [
            name
            for name in os.listdir(os.path.join(self.directory.name, "imported"))
            if name.startswith(".")
        ]
        self.assertEqual(leftovers, [])

    def test_cleans_up_when_validation_fails(self):
        with patch.object(dm, "inspect_model", return_value=self.inspection):
            with self.assertRaisesRegex(dm.DetectionModelError, "Labelmap"):
                dm.import_uploaded_model(
                    self._upload("model.onnx", b"weights"),
                    None,
                    self._upload("labels.txt", labelmap(3).encode()),
                    None,
                )

        root = os.path.join(self.directory.name, "imported")
        self.assertEqual(os.listdir(root), [])

    def test_enforces_model_size_limit(self):
        with patch.object(dm, "MAX_MODEL_FILE_BYTES", 4):
            with self.assertRaisesRegex(dm.DetectionModelError, "maximum allowed size"):
                dm.import_uploaded_model(
                    self._upload("model.onnx", b"12345"), None, None, None
                )

        root = os.path.join(self.directory.name, "imported")
        self.assertEqual(os.listdir(root), [])

    def test_openvino_requires_matching_bin_name(self):
        with self.assertRaisesRegex(dm.DetectionModelError, "share the same name"):
            dm.import_uploaded_model(
                self._upload("model.xml", b"<net/>"),
                self._upload("other.bin", b"weights"),
                None,
                None,
            )

        self.assertFalse(os.path.exists(os.path.join(self.directory.name, "imported")))


class TestImportedModelConfig(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache_patch = patch(
            "myVision.config.config.MODEL_CACHE_DIR", self.directory.name
        )
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)
        self.label_patch = patch(
            "myVision.detectors.detector_config.load_labels", return_value={}
        )
        self.label_patch.start()
        self.addCleanup(self.label_patch.stop)

    def _config(self, model_path: str, labelmap_path: str | None = None):
        model = {"path": model_path, "devices": ["cpu"]}
        if labelmap_path is not None:
            model["labelmap_path"] = labelmap_path

        return {
            "mqtt": {"host": "mqtt"},
            "models": [model],
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    }
                }
            },
        }

    def _imported_dir(self) -> str:
        asset_dir = os.path.join(self.directory.name, "imported", uuid.uuid4().hex)
        os.makedirs(asset_dir)
        return asset_dir

    def test_accepts_existing_imported_model_path(self):
        asset_dir = self._imported_dir()
        model_path = os.path.join(asset_dir, "model.onnx")
        with open(model_path, "wb") as model_file:
            model_file.write(b"weights")

        config = FrigateConfig(**self._config(model_path))

        self.assertEqual(config.primary_model.path, model_path)

    def test_rejects_missing_imported_model_file(self):
        asset_dir = self._imported_dir()
        model_path = os.path.join(asset_dir, "model.onnx")

        with self.assertRaisesRegex(ValidationError, "does not exist"):
            FrigateConfig(**self._config(model_path))

    def test_rejects_imported_openvino_model_without_bin(self):
        asset_dir = self._imported_dir()
        model_path = os.path.join(asset_dir, "model.xml")
        with open(model_path, "w", encoding="utf-8") as model_file:
            model_file.write("<net/>")

        with self.assertRaisesRegex(ValidationError, ".bin"):
            FrigateConfig(**self._config(model_path))

    def test_rejects_missing_imported_labelmap(self):
        asset_dir = self._imported_dir()
        model_path = os.path.join(asset_dir, "model.onnx")
        with open(model_path, "wb") as model_file:
            model_file.write(b"weights")

        with self.assertRaisesRegex(ValidationError, "does not exist"):
            FrigateConfig(
                **self._config(model_path, os.path.join(asset_dir, "labelmap.txt"))
            )

    def test_keeps_allowing_missing_custom_paths_outside_imports(self):
        config = FrigateConfig(
            **self._config("/tmp/does-not-exist-frigate-test/model.onnx")
        )

        self.assertEqual(
            config.primary_model.path,
            "/tmp/does-not-exist-frigate-test/model.onnx",
        )


if __name__ == "__main__":
    unittest.main()
