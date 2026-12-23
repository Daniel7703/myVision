"""Shared fixtures for the detection fine-tune training tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_dataset import storage as dataset_storage
from myVision.detection_dataset import store as dataset_store
from myVision.detection_dataset.models import SOURCE_UPLOAD, ImageSource
from myVision.detection_training import storage as training_storage
from myVision.detection_training.backend import BackendInfo
from myVision.detection_training.manager import TrainingManager
from myVision.detection_training.preflight import PreflightProbes

DATASET_MAX_BYTES = 64 * 1024 * 1024
DATASET_MAX_FILE_BYTES = 4 * 1024 * 1024

DEFAULT_PLAN: dict[str, Any] = {
    "events": [
        {"type": "progress", "epoch": 1, "total_epochs": 2},
        {"type": "metric", "epoch": 1, "loss": 0.5, "metrics": {"val_map": 0.8}},
        {"type": "progress", "epoch": 2, "total_epochs": 2},
        {"type": "metric", "epoch": 2, "loss": 0.25, "metrics": {"val_map": 0.9}},
    ],
    "artifact_files": {"model.onnx": "fake-model", "labelmap.txt": "cat\n"},
    "exit_code": 0,
}

STUB_RUNNER = """
import json
import os
import sys
import time

arguments = sys.argv[1:]
spec_path = arguments[arguments.index("--spec") + 1]
plan_path = arguments[arguments.index("--plan") + 1]

with open(spec_path, encoding="utf-8") as handle:
    spec = json.load(handle)

with open(plan_path, encoding="utf-8") as handle:
    plan = json.load(handle)


def write_artifacts():
    written = []

    for name, content in (plan.get("artifact_files") or {}).items():
        path = os.path.join(spec["artifact_dir"], name)

        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

        written.append(name)

    return written


for line in plan.get("raw_lines", []):
    print(line, flush=True)

for event in plan.get("events", []):
    print(json.dumps(event), flush=True)

    if plan.get("event_delay"):
        time.sleep(plan["event_delay"])

workspace_file = plan.get("workspace_file")

if workspace_file:
    path = os.path.join(spec["workspace"], workspace_file["name"])

    with open(path, "wb") as handle:
        handle.write(b"x" * int(workspace_file["size"]))

if plan.get("write_artifact_before_error"):
    write_artifacts()

if plan.get("hold_seconds"):
    time.sleep(plan["hold_seconds"])

error = plan.get("error")

if error:
    print(json.dumps({"type": "error", "message": error}), flush=True)
    print(error, file=sys.stderr)
    sys.exit(int(plan.get("exit_code", 1)))

files = write_artifacts()
reported = plan.get("reported_files")

if not plan.get("skip_artifact_event"):
    print(
        json.dumps(
            {
                "type": "artifact",
                "files": reported if reported is not None else files,
            }
        ),
        flush=True,
    )

sys.exit(int(plan.get("exit_code", 0)))
"""


ARTIFACT_RUNNER = """
import json
import os
import shutil
import sys

arguments = sys.argv[1:]
spec_path = arguments[arguments.index("--spec") + 1]
source_dir = arguments[arguments.index("--source") + 1]

with open(spec_path, encoding="utf-8") as handle:
    spec = json.load(handle)

names = []

for name in sorted(os.listdir(source_dir)):
    shutil.copyfile(
        os.path.join(source_dir, name), os.path.join(spec["artifact_dir"], name)
    )
    names.append(name)

print(json.dumps({"type": "artifact", "files": names}), flush=True)
"""

STUB_PREDICTOR = """
import json
import sys

arguments = sys.argv[1:]
spec_path = arguments[arguments.index("--spec") + 1]
output_path = arguments[arguments.index("--output") + 1]
plan_path = arguments[arguments.index("--plan") + 1]

with open(spec_path, encoding="utf-8") as handle:
    spec = json.load(handle)

with open(plan_path, encoding="utf-8") as handle:
    plan = json.load(handle)

error = plan.get("error")

if error:
    print(error, file=sys.stderr)
    sys.exit(int(plan.get("exit_code", 1)))

entries = []

for index, image in enumerate(spec["images"]):
    predictions = plan.get("predictions", {}).get(str(index), [])
    entries.append({"image": image["path"], "predictions": predictions})

with open(output_path, "w", encoding="utf-8") as handle:
    json.dump(entries, handle)
"""

try:
    import openvino as ov
    import openvino.opset13 as opset
except ImportError:  # pragma: no cover - OpenVINO ships with the image
    ov = None
    opset = None


def write_openvino_ir(
    directory: str,
    *,
    input_shape: tuple[int, ...] = (1, 3, 64, 64),
    output_shape: tuple[int, ...] = (1, 5, 10),
    name: str = "model",
) -> str:
    """Write a minimal OpenVINO IR with a constant output.

    Args:
        directory: Directory the .xml and .bin pair is written to
        input_shape: Shape of the single model input
        output_shape: Shape of the constant model output
        name: Base name of the written files

    Returns:
        The path of the written .xml file.
    """
    if ov is None:  # pragma: no cover - OpenVINO ships with the image
        raise unittest.SkipTest("OpenVINO is not installed")

    xml_path = os.path.join(directory, f"{name}.xml")
    source = opset.parameter(input_shape, ov.Type.f32, name="images")
    output = opset.constant(np.zeros(output_shape, dtype=np.float32))
    result = opset.result(output, name="output0")
    model = ov.Model([result], [source], "test")
    ov.save_model(model, xml_path, compress_to_fp16=False)

    return xml_path


def png_bytes(width: int = 64, height: int = 48, value: int = 40) -> bytes:
    """Return a small PNG image."""
    image = np.full((height, width, 3), value, dtype=np.uint8)
    success, encoded = cv2.imencode(".png", image)
    assert success
    return encoded.tobytes()


class StubBackend:
    """A backend that only answers the questions the preflight asks."""

    def __init__(
        self,
        *,
        name: str = "stub",
        dependencies: tuple[str, ...] = ("torch",),
        devices: tuple[str, ...] = ("cpu", "cuda:0"),
        device_memory: int = 8 * 1024 * 1024 * 1024,
    ) -> None:
        self._info = BackendInfo(name=name, dependencies=dependencies, devices=devices)
        self._device_memory = device_memory

    def info(self) -> BackendInfo:
        return self._info

    def device_memory_free(self, device: str) -> int | None:
        return self._device_memory

    def train(self, spec: Any, emit: Callable[[Any], None]) -> None:
        raise AssertionError("The stub backend never trains")

    def export(self, spec: Any, artifact_dir: str) -> list[str]:
        raise AssertionError("The stub backend never exports")


def make_probes(
    *,
    backend: Any | None = None,
    available_modules: tuple[str, ...] = ("torch", "onnxruntime", "openvino"),
    occupancy: dict[str, str] | None = None,
    system_memory: int = 8 * 1024 * 1024 * 1024,
    disk_free: int = 64 * 1024 * 1024 * 1024,
) -> PreflightProbes:
    """Build preflight probes that answer without touching the host."""
    occupants = occupancy or {}

    return PreflightProbes(
        backend_loader=lambda: backend if backend is not None else StubBackend(),
        module_available=lambda name: name in available_modules,
        device_occupancy=lambda device: occupants.get(device),
        system_memory_free=lambda: system_memory,
        disk_free=lambda path: disk_free,
    )


def build_dataset_version(
    *, images: int = 2, annotations: bool = True
) -> tuple[str, str]:
    """Create a dataset with a label, images, annotations and a frozen version.

    Args:
        images: Number of images to add
        annotations: Whether the images get an annotation

    Returns:
        The dataset id and the version id.
    """
    dataset = dataset_store.create_dataset("Training", max_bytes=DATASET_MAX_FILE_BYTES)
    label = dataset_store.add_label(
        dataset.dataset_id, "cat", max_bytes=DATASET_MAX_FILE_BYTES
    )

    for index in range(images):
        image = dataset_store.add_image(
            dataset.dataset_id,
            data=png_bytes(value=40 + index),
            extension=".png",
            width=64,
            height=48,
            source=ImageSource(type=SOURCE_UPLOAD, upload_name=f"frame-{index}.png"),
            max_bytes=DATASET_MAX_FILE_BYTES,
            quota_bytes=DATASET_MAX_BYTES,
        )

        if annotations:
            dataset_store.add_annotation(
                dataset.dataset_id,
                image.image_id,
                label_id=label.label_id,
                box={"x1": 4, "y1": 6, "x2": 40, "y2": 30},
                max_bytes=DATASET_MAX_FILE_BYTES,
            )

    version = dataset_store.create_version(
        dataset.dataset_id, "v1", max_bytes=DATASET_MAX_FILE_BYTES
    )
    return dataset.dataset_id, version.version_id


def write_base_model(directory: str, name: str = "base.onnx") -> dict[str, Any]:
    """Write a placeholder base model file and return its entry."""
    path = os.path.join(directory, name)

    with open(path, "w", encoding="utf-8") as handle:
        handle.write("fake-base-model")

    return {
        "id": "base-model-1",
        "name": name,
        "format": "onnx",
        "path": path,
        "source": "imported",
        "labelmap_path": None,
        "class_count": 1,
    }


def directory_digest(root: str) -> dict[str, str]:
    """Return the size and digest of every file below a directory."""
    entries: dict[str, str] = {}

    for current, _directories, files in os.walk(root):
        for name in sorted(files):
            path = os.path.join(current, name)

            with open(path, "rb") as handle:
                content = handle.read()

            entries[os.path.relpath(path, root)] = f"{len(content)}:{hash(content)}"

    return entries


class TrainingTestCase(unittest.TestCase):
    """Base class that points the dataset and training storage at temp dirs."""

    def setUp(self) -> None:
        super().setUp()
        self._temp = tempfile.TemporaryDirectory(prefix="frigate-training-test-")
        self.addCleanup(self._temp.cleanup)
        self.root = os.path.realpath(self._temp.name)
        self.dataset_root = os.path.join(self.root, "datasets")
        self.training_root = os.path.join(self.root, "training")
        self._use_env(dataset_storage.DATASET_DIR_ENV_VAR, self.dataset_root)
        self._use_env(training_storage.TRAINING_DIR_ENV_VAR, self.training_root)
        dataset_storage.ensure_layout()

        self.base_model = write_base_model(self.root)
        self.runner_path = os.path.join(self.root, "stub_runner.py")

        with open(self.runner_path, "w", encoding="utf-8") as handle:
            handle.write(STUB_RUNNER)

        self.plan_path = os.path.join(self.root, "plan.json")
        self.write_plan(DEFAULT_PLAN)

    def _use_env(self, name: str, value: str) -> None:
        previous = os.environ.get(name)
        os.environ[name] = value

        def restore() -> None:
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous

        self.addCleanup(restore)

    def write_plan(self, plan: dict[str, Any]) -> None:
        """Replace the plan the stub training subprocess follows."""
        with open(self.plan_path, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)

    def command_factory(self, spec_path: str, workspace: str) -> list[str]:
        return [
            sys.executable,
            self.runner_path,
            "--spec",
            spec_path,
            "--plan",
            self.plan_path,
        ]

    def command_factory_for(self, plan_path: str) -> Callable[[str, str], list[str]]:
        """Return a command factory that runs the stub with one plan file."""

        def factory(spec_path: str, workspace: str) -> list[str]:
            return [
                sys.executable,
                self.runner_path,
                "--spec",
                spec_path,
                "--plan",
                plan_path,
            ]

        return factory

    def command_factory_by_epochs(
        self, plans: dict[int, str]
    ) -> Callable[[str, str], list[str]]:
        """Return a command factory that picks the plan by the epoch count.

        The epoch count is the only value of a specification that is known
        before a job is submitted, so it identifies which plan a job runs.
        """

        def factory(spec_path: str, workspace: str) -> list[str]:
            with open(spec_path, encoding="utf-8") as handle:
                spec = json.load(handle)

            return [
                sys.executable,
                self.runner_path,
                "--spec",
                spec_path,
                "--plan",
                plans[spec["params"]["epochs"]],
            ]

        return factory

    def make_manager(
        self,
        *,
        config: DetectionFinetuneConfig | None = None,
        probes: PreflightProbes | None = None,
        publisher: Callable[[Any], None] | None = None,
        base_models: list[dict[str, Any]] | None = None,
        command_factory: Callable[[str, str], list[str]] | None = None,
        evaluation_command_factory: Callable[[str, str], list[str]] | None = None,
        poll_interval: float = 0.05,
    ) -> TrainingManager:
        """Build a manager that supervises the stub training subprocess."""
        effective = config or DetectionFinetuneConfig()
        models = base_models if base_models is not None else [self.base_model]

        manager = TrainingManager(
            config_provider=lambda: effective,
            base_model_provider=lambda: models,
            publisher=publisher,
            command_factory=command_factory or self.command_factory,
            evaluation_command_factory=evaluation_command_factory,
            probes=probes or make_probes(),
            poll_interval=poll_interval,
            terminate_grace_seconds=2.0,
        )

        # Supervisor threads must finish before the temporary directories and
        # the storage overrides of this test go away.
        self.addCleanup(manager.wait_for_idle, 15.0)

        return manager

    def submit(
        self,
        manager: TrainingManager,
        dataset_id: str,
        version_id: str,
        **overrides: Any,
    ) -> Any:
        """Submit a job with valid defaults."""
        params = {
            "epochs": 2,
            "batch_size": 4,
            "input_size": 320,
            "learning_rate": 0.001,
        }
        params.update(overrides.pop("params", {}))

        return manager.submit(
            dataset_id=dataset_id,
            version_id=version_id,
            base_model=overrides.pop("base_model", self.base_model["id"]),
            params=params,
            submitted_by=overrides.pop("submitted_by", "admin"),
        )
