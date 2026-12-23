"""Fine-tune job manager: submission, state machine, supervision and cleanup.

Training never runs inside the API process. A job is supervised from a worker
thread that starts a subprocess in the controlled workspace of the job, reads
its events, enforces the resource caps and cleans up when the job ends.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Any

from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_dataset import store as dataset_store
from myVision.detection_dataset.models import DEFAULT_SPLIT_RATIO, DatasetVersion
from myVision.detection_dataset.storage import DatasetStorageError
from myVision.detection_training import evaluation, storage
from myVision.detection_training.backend import module_available
from myVision.detection_training.base_models import resolve_base_model
from myVision.detection_training.errors import (
    TrainingConflict,
    TrainingError,
    TrainingNotFound,
    TrainingQuotaExceeded,
    TrainingValidationError,
)
from myVision.detection_training.models import (
    ACTIVE_STATES,
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_QUEUED,
    STATE_RUNNING,
    TERMINAL_STATES,
    TrainingJob,
    can_transition,
    new_id,
    utc_now,
)
from myVision.detection_training.params import validate_params
from myVision.detection_training.preflight import (
    EXPORT_RUNTIME_MODULES,
    PreflightProbes,
    run_preflight,
)
from myVision.detection_training.telemetry import (
    append_event,
    normalize_event,
    read_history,
)
from myVision.jobs import manager as jobs_manager
from myVision.jobs.job import Job

logger = logging.getLogger(__name__)

JOB_TYPE = "detection_training"
TELEMETRY_TOPIC = "detection_training_telemetry"
RUNNER_MODULE = "myVision.detection_training.runner"

DEFAULT_POLL_INTERVAL = 1.0
TERMINATE_GRACE_SECONDS = 5.0
STDERR_TAIL_LINES = 20

MODEL_EXTENSIONS = {".onnx": "onnx", ".xml": "openvino"}
BIN_EXTENSION = ".bin"
LABELMAP_EXTENSION = ".txt"

_TIMEOUT = object()


@dataclass
class _SharedTrainingJob(Job):
    """Adapter that exposes a training job through the shared job registry."""

    job_type: str = JOB_TYPE


@dataclass
class _RunningJob:
    """The supervised subprocess of one running job."""

    job_id: str
    process: subprocess.Popen[str]
    lines: Queue[Any]
    started_monotonic: float
    sequence: int = 0
    stderr_tail: deque[str] = field(
        default_factory=lambda: deque(maxlen=STDERR_TAIL_LINES)
    )
    artifact_files: list[str] = field(default_factory=list)
    error_message: str | None = None
    terminated_reason: str | None = None
    last_metrics: dict[str, Any] | None = None
    total_epochs: int | None = None


def _shared_status(state: str) -> str:
    """Map a training state onto the status vocabulary of the shared jobs."""
    return "success" if state == STATE_COMPLETED else state


def _default_command(spec_path: str, workspace: str) -> list[str]:
    return [sys.executable, "-m", RUNNER_MODULE, "--spec", spec_path]


def _default_evaluation_command(spec_path: str, predictions_path: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        evaluation.EVALUATION_MODULE,
        "--spec",
        spec_path,
        "--output",
        predictions_path,
    ]


def _runner_environment() -> dict[str, str]:
    environment = dict(os.environ)
    repository_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (repository_root, existing) if part
    )
    return environment


class TrainingManager:
    """Owns every fine-tune job of one deployment."""

    def __init__(
        self,
        *,
        config_provider: Callable[[], DetectionFinetuneConfig],
        base_model_provider: Callable[[], Sequence[Mapping[str, Any]]],
        publisher: Callable[[Mapping[str, Any]], None] | None = None,
        command_factory: Callable[[str, str], list[str]] | None = None,
        evaluation_command_factory: Callable[[str, str], list[str]] | None = None,
        probes: PreflightProbes | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        terminate_grace_seconds: float = TERMINATE_GRACE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the manager and recover the jobs a restart interrupted.

        Args:
            config_provider: Returns the fine-tune configuration in effect
            base_model_provider: Returns the base models a job may start from
            publisher: Receives every telemetry event for broadcasting
            command_factory: Builds the training command for a specification
            evaluation_command_factory: Builds the offline prediction command
            probes: Preflight probes, injectable for tests
            poll_interval: Seconds between resource cap checks
            terminate_grace_seconds: Seconds a process may take to stop
            clock: Monotonic clock used for the wall clock limit
        """
        self._config_provider = config_provider
        self._base_model_provider = base_model_provider
        self._publisher = publisher
        self._command_factory = command_factory or _default_command
        self._evaluation_command_factory = (
            evaluation_command_factory or _default_evaluation_command
        )
        self._probes = probes or PreflightProbes()
        self._poll_interval = poll_interval
        self._terminate_grace_seconds = terminate_grace_seconds
        self._clock = clock

        self._lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._jobs: dict[str, TrainingJob] = {}
        self._running: dict[str, _RunningJob] = {}
        self._supervisors: dict[str, threading.Thread] = {}

        self._load_jobs()
        self._recover_unfinished()

    # ---- configuration and base models -----------------------------------

    def _config(self) -> DetectionFinetuneConfig:
        return self._config_provider()

    def base_models(self) -> list[dict[str, Any]]:
        """Return the base models a job may start from."""
        return [dict(model) for model in self._base_model_provider()]

    # ---- records ----------------------------------------------------------

    def _load_jobs(self) -> None:
        for job_id in storage.list_job_ids():
            try:
                payload = storage.read_job(job_id)
                job = TrainingJob.from_dict(payload)
            except (TrainingError, ValueError):
                logger.warning("Ignoring an unreadable training job record: %s", job_id)
                continue

            self._jobs[job.job_id] = job

    def _persist(self, job: TrainingJob) -> None:
        storage.write_job(job.job_id, job.to_dict())

    def _require_job(self, job_id: str) -> TrainingJob:
        job = self._jobs.get(storage.require_job_id(job_id))

        if job is None:
            raise TrainingNotFound(f"Training job '{job_id}' was not found.")

        return job

    def get(self, job_id: str) -> TrainingJob:
        """Return one job.

        Raises:
            TrainingNotFound: If the job does not exist.
        """
        with self._lock:
            return self._require_job(job_id)

    def list_jobs(self) -> list[TrainingJob]:
        """Return every job, newest submission first."""
        with self._lock:
            return sorted(
                self._jobs.values(), key=lambda job: job.submitted_at, reverse=True
            )

    def telemetry(self, job_id: str) -> list[dict[str, Any]]:
        """Return the complete event history of one job in production order."""
        with self._lock:
            self._require_job(job_id)

        return [
            event.to_dict() for event in read_history(storage.telemetry_file(job_id))
        ]

    # ---- submission -------------------------------------------------------

    def _require_version(self, dataset_id: Any, version_id: Any) -> DatasetVersion:
        if not isinstance(dataset_id, str) or not isinstance(version_id, str):
            raise TrainingValidationError(
                "A dataset id and a dataset version id are required."
            )

        try:
            version = dataset_store.load_version(dataset_id, version_id)
        except DatasetStorageError as err:
            raise TrainingValidationError(
                f"Dataset version '{version_id}' of dataset '{dataset_id}' is not "
                f"available: {err}"
            ) from err

        if version.annotation_count <= 0:
            raise TrainingValidationError(
                f"Dataset version '{version_id}' has no annotations, so it cannot "
                "be used for training."
            )

        return version

    def submit(
        self,
        *,
        dataset_id: Any,
        version_id: Any,
        base_model: Any,
        params: Mapping[str, Any],
        submitted_by: str | None = None,
    ) -> TrainingJob:
        """Validate a submission, record it and try to start it.

        Args:
            dataset_id: Dataset the version belongs to
            version_id: Immutable dataset version to train on
            base_model: Identifier of the base model
            params: The submitted training parameters
            submitted_by: Name of the administrator who submitted the job

        Returns:
            The recorded job, already started when it could start.

        Raises:
            TrainingValidationError: If a parameter, the base model or the
                dataset version is unusable. No job record is created then.
        """
        config = self._config()
        validated = validate_params(params, config.devices)
        model = resolve_base_model(self.base_models(), base_model)
        version = self._require_version(dataset_id, version_id)

        job = TrainingJob(
            dataset_id=version.dataset_id,
            version_id=version.version_id,
            version_name=version.name,
            base_model=model,
            params=validated.to_dict(),
            device=validated.device,
            submitted_by=submitted_by,
        )

        storage.ensure_layout()

        with self._lock:
            self._jobs[job.job_id] = job

            try:
                self._persist(job)
            except TrainingError:
                del self._jobs[job.job_id]
                raise

            limit = config.max_concurrent_jobs

            if len(self._running) >= limit:
                job.queue_reason = (
                    f"The concurrency limit of {limit} running job(s) is reached, "
                    "so this job stays queued."
                )
                self._persist(job)

        self._pump()

        with self._lock:
            return self._require_job(job.job_id)

    def retrain(self, job_id: str, submitted_by: str | None = None) -> TrainingJob:
        """Submit a new job with the parameters of a finished job.

        Raises:
            TrainingConflict: If the original job has not finished.
        """
        with self._lock:
            job = self._require_job(job_id)

            if job.state not in TERMINAL_STATES:
                raise TrainingConflict(
                    f"Training job '{job_id}' is '{job.state}' and has not "
                    "finished, so it cannot be started again."
                )

            dataset_id = job.dataset_id
            version_id = job.version_id
            params = dict(job.params)
            base_model = job.base_model.get("id")

        return self.submit(
            dataset_id=dataset_id,
            version_id=version_id,
            base_model=base_model,
            params=params,
            submitted_by=submitted_by,
        )

    # ---- scheduling -------------------------------------------------------

    def _queued_job_ids(self) -> list[str]:
        """Return the startable queued jobs, oldest submission first."""
        return [
            job.job_id
            for job in sorted(self._jobs.values(), key=lambda job: job.submitted_at)
            if job.state == STATE_QUEUED and not job.blocked
        ]

    def _pump(self) -> None:
        """Start queued jobs while the concurrency limit allows it.

        A job that cannot start, because its preflight failed or its process
        could not be launched, never keeps the jobs behind it from starting.
        """
        with self._start_lock:
            while True:
                with self._lock:
                    if len(self._running) >= self._config().max_concurrent_jobs:
                        return

                    candidates = self._queued_job_ids()

                if not candidates:
                    return

                started = False

                for job_id in candidates:
                    if self._attempt_start(job_id):
                        started = True
                        break

                if not started:
                    return

    def _attempt_start(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)

            if job is None or job.state != STATE_QUEUED or job.blocked:
                return False

            device = job.device

        result = run_preflight(
            device=device, config=self._config(), probes=self._probes
        )
        handle: _RunningJob | None = None

        with self._lock:
            job = self._jobs.get(job_id)

            if job is None or job.state != STATE_QUEUED:
                return False

            job.preflight = result.to_list()
            job.preflight_passed = result.ok

            if not result.ok:
                job.blocked = True
                job.queue_reason = "Preflight failed: " + " ".join(result.failures())
                self._persist(job)
                logger.info(
                    "Training job %s did not pass preflight and stays queued", job_id
                )
                return False

            try:
                handle = self._launch(job)
            except (TrainingError, OSError) as err:
                job.state = STATE_FAILED
                job.ended_at = utc_now()
                job.end_reason = str(err)
                job.queue_reason = None
                self._persist_quietly(job)
                self._cleanup(job_id, keep_artifact=False)
                logger.error("Training job %s could not be started: %s", job_id, err)
                return False

            job.state = STATE_RUNNING
            job.started_at = utc_now()
            job.queue_reason = None
            job.blocked = False
            job.pid = handle.process.pid
            self._running[job_id] = handle
            self._persist_quietly(job)
            self._register_shared_job(job)

        logger.info("Training job %s started", job_id)
        supervisor = threading.Thread(
            target=self._supervise,
            args=(job_id, handle),
            name=f"training-supervisor-{job_id}",
            daemon=True,
        )

        with self._lock:
            self._supervisors[job_id] = supervisor

        supervisor.start()
        return True

    def _launch(self, job: TrainingJob) -> _RunningJob:
        job_id = job.job_id
        spec = self._build_spec(job)
        storage.ensure_job_dir(job_id)
        workspace = storage.workspace_dir(job_id)
        artifact_dir = storage.artifact_dir(job_id)
        storage.assert_not_model_cache(artifact_dir)

        try:
            os.makedirs(workspace, exist_ok=True)
            os.makedirs(artifact_dir, exist_ok=True)
        except OSError as err:
            raise TrainingError(
                "Unable to create the training workspace.", status_code=500
            ) from err

        spec_path = storage.write_spec(job_id, spec)
        command = self._command_factory(spec_path, workspace)

        try:
            process = subprocess.Popen(  # noqa: S603 - controlled command
                command,
                cwd=workspace,
                env=_runner_environment(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as err:
            raise TrainingError(
                f"The training process could not be started: {err}", status_code=500
            ) from err

        epochs = job.params.get("epochs")
        total_epochs = epochs if isinstance(epochs, int) and epochs > 0 else None

        return _RunningJob(
            job_id=job_id,
            process=process,
            lines=Queue(),
            started_monotonic=self._clock(),
            total_epochs=total_epochs,
        )

    def _build_spec(self, job: TrainingJob) -> dict[str, Any]:
        """Read the frozen dataset version and describe the training input."""
        try:
            version = dataset_store.load_version(job.dataset_id, job.version_id)
        except DatasetStorageError as err:
            raise TrainingError(
                f"Dataset version '{job.version_id}' is no longer available: {err}"
            ) from err

        labels = {label.label_id: label.name for label in version.dataset.labels}
        image_ids = [image.image_id for image in version.dataset.images]
        split = dataset_store.assign_split(
            version.version_id, image_ids, ratio=DEFAULT_SPLIT_RATIO
        )
        validation_ids = set(split["val"])
        images: list[dict[str, Any]] = []

        for image in version.dataset.images:
            blob = dataset_store.image_blob_path(image)

            if not os.path.isfile(blob) or os.path.islink(blob):
                raise TrainingError(
                    f"The stored copy of image '{image.image_id}' is missing."
                )

            annotations = [
                {
                    "label": labels[annotation.label_id],
                    "x1": annotation.x1,
                    "y1": annotation.y1,
                    "x2": annotation.x2,
                    "y2": annotation.y2,
                }
                for annotation in image.annotations
                if annotation.label_id in labels
            ]

            images.append(
                {
                    "image_id": image.image_id,
                    "path": blob,
                    "width": image.width,
                    "height": image.height,
                    "split": "val" if image.image_id in validation_ids else "train",
                    "annotations": annotations,
                }
            )

        return {
            "job_id": job.job_id,
            "device": job.device,
            "params": dict(job.params),
            "base_model": dict(job.base_model),
            "dataset": {
                "dataset_id": version.dataset_id,
                "version_id": version.version_id,
                "name": version.name,
                "labels": [label.name for label in version.dataset.labels],
                "images": images,
                "split": split,
            },
            "workspace": storage.workspace_dir(job.job_id),
            "artifact_dir": storage.artifact_dir(job.job_id),
        }

    # ---- supervision ------------------------------------------------------

    def _read_stdout(self, handle: _RunningJob) -> None:
        stream = handle.process.stdout

        try:
            if stream is not None:
                for line in stream:
                    handle.lines.put(line)
        except (OSError, ValueError):
            logger.debug("The output of job %s could not be read", handle.job_id)
        finally:
            handle.lines.put(None)

    def _read_stderr(self, handle: _RunningJob) -> None:
        stream = handle.process.stderr

        if stream is None:
            return

        try:
            with open(
                storage.runner_log_file(handle.job_id), "a", encoding="utf-8"
            ) as log:
                for line in stream:
                    handle.stderr_tail.append(line.rstrip())
                    log.write(line)
                    log.flush()
        except (OSError, ValueError):
            logger.debug("The error output of job %s could not be read", handle.job_id)

    def _supervise(self, job_id: str, handle: _RunningJob) -> None:
        try:
            self._supervise_job(job_id, handle)
        except Exception:  # noqa: BLE001 - a supervisor thread must never die silently
            logger.exception("Supervising training job %s failed", job_id)
            self._terminate(handle)

            with self._lock:
                job = self._jobs.get(job_id)

                if job is not None and job.state not in TERMINAL_STATES:
                    self._apply_terminal(
                        job,
                        STATE_FAILED,
                        "The job could not be supervised and was stopped.",
                    )
                    self._persist_quietly(job)
        finally:
            with self._lock:
                self._running.pop(job_id, None)
                self._supervisors.pop(job_id, None)

    def _supervise_job(self, job_id: str, handle: _RunningJob) -> None:
        stdout_thread = threading.Thread(
            target=self._read_stdout,
            args=(handle,),
            name=f"training-stdout-{job_id}",
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=self._read_stderr,
            args=(handle,),
            name=f"training-stderr-{job_id}",
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        last_cap_check = self._clock()

        while True:
            try:
                line = handle.lines.get(timeout=self._poll_interval)
            except Empty:
                line = _TIMEOUT

            if line is None:
                break

            if line is not _TIMEOUT:
                self._handle_line(job_id, handle, line)

            now = self._clock()

            if now - last_cap_check >= self._poll_interval:
                last_cap_check = now
                reason = self._check_caps(job_id, handle)

                if reason is not None:
                    handle.terminated_reason = reason
                    self._terminate(handle)
                    break

        stdout_thread.join(timeout=self._terminate_grace_seconds)
        stderr_thread.join(timeout=self._terminate_grace_seconds)

        while True:
            try:
                line = handle.lines.get_nowait()
            except Empty:
                break

            if line is None:
                break

            self._handle_line(job_id, handle, line)

        try:
            handle.process.wait(timeout=self._terminate_grace_seconds)
        except subprocess.TimeoutExpired:
            self._terminate(handle)

        for stream in (handle.process.stdout, handle.process.stderr):
            if stream is None:
                continue

            try:
                stream.close()
            except (OSError, ValueError):
                logger.debug("The output of job %s was already closed", job_id)

        self._finalize(job_id, handle)

    def _handle_line(self, job_id: str, handle: _RunningJob, line: str) -> None:
        text = line.strip()

        if not text:
            return

        try:
            raw = json.loads(text)
        except ValueError:
            logger.debug("Ignoring non JSON output of job %s", job_id)
            return

        if not isinstance(raw, dict):
            return

        kind = raw.get("type")

        if kind == "artifact":
            files = raw.get("files")

            if isinstance(files, list):
                handle.artifact_files = [str(name) for name in files]
            return

        if kind == "error":
            message = raw.get("message")

            if isinstance(message, str) and message:
                handle.error_message = message
            return

        handle.sequence += 1
        event = normalize_event(
            job_id,
            handle.sequence,
            raw,
            timestamp=utc_now(),
            default_total_epochs=handle.total_epochs,
        )

        if event is None:
            handle.sequence -= 1
            logger.debug("Ignoring an unusable event of job %s", job_id)
            return

        if event.type == "metric":
            handle.last_metrics = {
                "epoch": event.epoch,
                "loss": event.loss,
                "metrics": dict(event.metrics),
            }

        try:
            append_event(storage.telemetry_file(job_id), event)
        except OSError:
            logger.warning("Unable to store a telemetry event of job %s", job_id)

        self._publish(event.to_dict())

    def _check_caps(self, job_id: str, handle: _RunningJob) -> str | None:
        config = self._config()
        elapsed = self._clock() - handle.started_monotonic

        if elapsed > config.max_wall_clock_seconds:
            return (
                "The job exceeded the wall clock limit of "
                f"{config.max_wall_clock_seconds} seconds."
            )

        used = storage.workspace_size(job_id)

        if used > config.workspace_max_bytes:
            return (
                f"The job exceeded the workspace limit of "
                f"{config.workspace_max_bytes} bytes by using {used} bytes."
            )

        return None

    def _publish(self, payload: Mapping[str, Any]) -> None:
        if self._publisher is None:
            return

        try:
            self._publisher(payload)
        except Exception:  # noqa: BLE001 - broadcasting must never break a job
            logger.debug("Unable to publish a training telemetry event", exc_info=True)

    # ---- completion -------------------------------------------------------

    def _stderr_reason(self, handle: _RunningJob) -> str | None:
        for line in reversed(handle.stderr_tail):
            if line.strip():
                return line.strip()

        return None

    def _apply_terminal(self, job: TrainingJob, state: str, reason: str) -> None:
        if not can_transition(job.state, state):
            logger.warning(
                "Ignoring an invalid transition of job %s from %s to %s",
                job.job_id,
                job.state,
                state,
            )
            return

        job.state = state
        job.ended_at = utc_now()
        job.end_reason = reason
        job.pid = None

    def _validate_artifact(
        self, job: TrainingJob, handle: _RunningJob
    ) -> dict[str, Any]:
        """Check the exported files and describe the artifact of a job."""
        if not handle.artifact_files:
            raise TrainingError("The training run did not export an artifact.")

        models: list[str] = []
        companions: list[str] = []
        labelmaps: list[str] = []
        files: list[dict[str, Any]] = []
        total_size = 0

        for name in handle.artifact_files:
            path = storage.artifact_file(job.job_id, name)

            if not os.path.isfile(path) or os.path.islink(path):
                raise TrainingError(f"The exported file '{name}' is missing.")

            extension = os.path.splitext(name)[1].lower()

            if extension in MODEL_EXTENSIONS:
                models.append(name)
            elif extension == BIN_EXTENSION:
                companions.append(name)
            elif extension == LABELMAP_EXTENSION:
                labelmaps.append(name)
            else:
                raise TrainingError(
                    f"The exported file '{name}' is neither a model nor a class "
                    "definition file."
                )

            size = os.path.getsize(path)
            total_size += size
            files.append(
                {
                    "name": name,
                    "size": size,
                    "sha256": storage.artifact_digest(job.job_id, name),
                }
            )

        if len(models) != 1:
            raise TrainingError("The export must contain exactly one model file.")

        if len(labelmaps) != 1:
            raise TrainingError(
                "The export must contain exactly one class definition file."
            )

        model_file = models[0]
        model_format = MODEL_EXTENSIONS[os.path.splitext(model_file)[1].lower()]
        bin_file: str | None = None

        if model_format == "openvino":
            if len(companions) != 1:
                raise TrainingError(
                    "An OpenVINO export must contain the matching .bin file."
                )

            bin_file = companions[0]

            if os.path.splitext(bin_file)[0] != os.path.splitext(model_file)[0]:
                raise TrainingError(
                    "The OpenVINO .xml and .bin files must share the same name."
                )
        elif companions:
            raise TrainingError(
                "A .bin companion is only valid for an OpenVINO .xml model."
            )

        runtime = EXPORT_RUNTIME_MODULES[model_format]

        if not module_available(runtime):
            raise TrainingError(
                f"The exported {model_format} model cannot be used on this "
                f"hardware because {runtime} is not installed."
            )

        limit = self._config().artifact_max_bytes

        if total_size > limit:
            raise TrainingQuotaExceeded(
                f"The exported artifact is {total_size} bytes, which exceeds the "
                f"artifact limit of {limit} bytes."
            )

        return {
            "job_id": job.job_id,
            "format": model_format,
            "model_file": model_file,
            "bin_file": bin_file,
            "labelmap_file": labelmaps[0],
            "files": files,
            "digest": next(
                entry["sha256"] for entry in files if entry["name"] == model_file
            ),
            "total_size": total_size,
            "exported_at": utc_now(),
            "base_model": dict(job.base_model),
            "dataset_id": job.dataset_id,
            "version_id": job.version_id,
            "params": dict(job.params),
            "location": os.path.join("jobs", job.job_id, storage.ARTIFACT_SUBDIR),
        }

    def _complete(self, job: TrainingJob, handle: _RunningJob) -> None:
        try:
            artifact = self._validate_artifact(job, handle)
        except TrainingError as err:
            self._apply_terminal(job, STATE_FAILED, str(err))
            return

        job.artifact = artifact
        job.export_format = artifact["format"]
        job.final_metrics = handle.last_metrics
        self._apply_terminal(job, STATE_COMPLETED, "The training run completed.")

    def _persist_quietly(self, job: TrainingJob) -> None:
        """Persist a job from a background thread without ever raising."""
        try:
            self._persist(job)
        except TrainingError as err:
            logger.error(
                "The record of training job %s was not saved: %s", job.job_id, err
            )

    def _finalize(self, job_id: str, handle: _RunningJob) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            self._running.pop(job_id, None)

            if job is None:
                return

            if job.state not in TERMINAL_STATES:
                if handle.terminated_reason is not None:
                    self._apply_terminal(job, STATE_FAILED, handle.terminated_reason)
                elif handle.process.returncode == 0:
                    self._complete(job, handle)
                else:
                    reason = (
                        handle.error_message
                        or self._stderr_reason(handle)
                        or (
                            "The training process exited with code "
                            f"{handle.process.returncode}."
                        )
                    )
                    self._apply_terminal(job, STATE_FAILED, reason)

            keep_artifact = job.state == STATE_COMPLETED
            final_state = job.state
            self._persist_quietly(job)

        self._cleanup(job_id, keep_artifact=keep_artifact)
        self._unregister_shared_job(job_id)
        logger.info("Training job %s finished with state %s", job_id, final_state)
        self._pump()

    def _cleanup(self, job_id: str, *, keep_artifact: bool) -> None:
        try:
            storage.remove_workspace(job_id)

            if not keep_artifact:
                storage.remove_artifact(job_id)
        except (OSError, TrainingError):
            logger.warning("The files of training job %s could not be cleaned", job_id)

    # ---- cancellation -----------------------------------------------------

    def _terminate(self, handle: _RunningJob) -> None:
        process = handle.process

        if process.poll() is not None:
            return

        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except OSError:
            try:
                process.terminate()
            except OSError:
                logger.debug("The training process %s was already gone", handle.job_id)

        try:
            process.wait(timeout=self._terminate_grace_seconds)
            return
        except subprocess.TimeoutExpired:
            logger.warning(
                "The training process of job %s ignored SIGTERM", handle.job_id
            )

        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except OSError:
            try:
                process.kill()
            except OSError:
                logger.debug("The training process %s was already gone", handle.job_id)

        try:
            process.wait(timeout=self._terminate_grace_seconds)
        except subprocess.TimeoutExpired:
            logger.error("The training process of job %s did not stop", handle.job_id)

    def cancel(self, job_id: str, operator: str | None = None) -> TrainingJob:
        """Cancel a queued or running job.

        Raises:
            TrainingConflict: If the job already reached a terminal state.
        """
        with self._lock:
            job = self._require_job(job_id)

            if job.state in TERMINAL_STATES:
                raise TrainingConflict(
                    f"Training job '{job_id}' already finished with state "
                    f"'{job.state}' and cannot be cancelled."
                )

            handle = self._running.pop(job_id, None)
            job.state = STATE_CANCELLED
            job.ended_at = utc_now()
            job.end_reason = (
                f"Cancelled by {operator}."
                if operator
                else "Cancelled by an administrator."
            )
            job.cancelled_at = job.ended_at
            job.cancelled_by = operator
            job.pid = None
            self._persist(job)

        if handle is not None:
            self._terminate(handle)

        self._cleanup(job_id, keep_artifact=False)
        self._unregister_shared_job(job_id)
        logger.info("Training job %s was cancelled", job_id)
        self._pump()

        with self._lock:
            return self._require_job(job_id)

    def delete_artifact(self, job_id: str) -> TrainingJob:
        """Delete the exported artifact of a finished job and free its space.

        Raises:
            TrainingConflict: If the job did not export an artifact.
        """
        with self._lock:
            job = self._require_job(job_id)

            if job.state != STATE_COMPLETED or job.artifact is None:
                raise TrainingConflict(
                    f"Training job '{job_id}' has no exported artifact to delete."
                )

            storage.remove_artifact(job.job_id)
            job.artifact = None
            job.artifact_deleted_at = utc_now()
            self._persist(job)

            return job

    # ---- evaluation -------------------------------------------------------

    def evaluate(
        self,
        job_id: str,
        *,
        confidence_threshold: float = evaluation.DEFAULT_CONFIDENCE_THRESHOLD,
        iou_threshold: float = evaluation.DEFAULT_IOU_THRESHOLD,
        created_by: str | None = None,
    ) -> dict[str, Any]:
        """Evaluate the exported artifact of a finished job on its version.

        The predictions are produced by a separate process and the dataset
        version is only read, so an evaluation never changes a dataset.

        Args:
            job_id: The job whose artifact is evaluated
            confidence_threshold: Lowest score a prediction is evaluated at
            iou_threshold: Intersection over union a match requires
            created_by: Name of the administrator who started the evaluation

        Returns:
            The stored evaluation report.

        Raises:
            TrainingNotFound: If the job does not exist.
            TrainingConflict: If the job has no exported artifact.
            TrainingError: If the artifact, the version or the predictions are
                unusable.
        """
        confidence = evaluation.validate_threshold(
            confidence_threshold, "confidence threshold"
        )
        iou = evaluation.validate_threshold(iou_threshold, "IoU threshold")

        with self._lock:
            job = self._require_job(job_id)

            if job.state != STATE_COMPLETED or job.artifact is None:
                raise TrainingConflict(
                    f"Training job '{job_id}' has no exported artifact to evaluate."
                )

            artifact = dict(job.artifact)
            dataset_id = job.dataset_id
            version_id = job.version_id
            version_name = job.version_name

        model_path = storage.artifact_file(job_id, artifact["model_file"])
        labelmap_path = storage.artifact_file(job_id, artifact["labelmap_file"])

        for path in (model_path, labelmap_path):
            if not os.path.isfile(path) or os.path.islink(path):
                raise TrainingError("The exported artifact is no longer complete.")

        digest = storage.artifact_digest(job_id, artifact["model_file"])

        if digest != artifact.get("digest"):
            raise TrainingError(
                "The exported artifact changed after it was recorded, so it cannot "
                "be evaluated."
            )

        version = self._require_version(dataset_id, version_id)
        model = evaluation.describe_model(model_path, str(artifact["format"]))
        model["labelmap_path"] = labelmap_path
        report_id = new_id()
        storage.ensure_evaluation_dir(job_id, report_id)
        spec_path = storage.write_evaluation_spec(
            job_id,
            report_id,
            evaluation.build_spec(
                job_id=job_id, report_id=report_id, model=model, version=version
            ),
        )
        predictions_path = storage.evaluation_predictions_file(job_id, report_id)
        self._run_predictions(job_id, report_id, spec_path, predictions_path)

        dataset = evaluation.build_evaluation_dataset(version)
        report, markdown = evaluation.run_evaluation(
            dataset,
            predictions_path,
            confidence_threshold=confidence,
            iou_threshold=iou,
        )
        record: dict[str, Any] = {
            "report_id": report_id,
            "job_id": job_id,
            "artifact_digest": digest,
            "artifact_format": artifact["format"],
            "dataset_id": dataset_id,
            "version_id": version_id,
            "version_name": version_name,
            "confidence_threshold": confidence,
            "iou_threshold": iou,
            "created_at": utc_now(),
            "created_by": created_by,
            "report": report,
            "markdown": markdown,
        }
        storage.write_evaluation(job_id, report_id, record)
        logger.info("Evaluated the artifact of training job %s", job_id)

        return record

    def _run_predictions(
        self, job_id: str, report_id: str, spec_path: str, predictions_path: str
    ) -> None:
        """Run the offline prediction process of one evaluation."""
        command = self._evaluation_command_factory(spec_path, predictions_path)
        timeout = float(self._config().max_wall_clock_seconds)
        directory = storage.evaluation_dir(job_id, report_id)

        try:
            completed = subprocess.run(  # noqa: S603 - controlled command
                command,
                cwd=directory,
                env=_runner_environment(),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as err:
            raise TrainingError(
                f"The evaluation of training job '{job_id}' timed out after "
                f"{int(timeout)} seconds."
            ) from err
        except OSError as err:
            raise TrainingError(
                f"The evaluation process could not be started: {err}", status_code=500
            ) from err

        try:
            with open(
                storage.evaluation_log_file(job_id, report_id), "w", encoding="utf-8"
            ) as log:
                log.write(completed.stdout or "")
                log.write(completed.stderr or "")
        except OSError:
            logger.debug("The evaluation log of job %s could not be written", job_id)

        if completed.returncode != 0:
            lines = (completed.stderr or completed.stdout or "").strip().splitlines()
            detail = lines[-1] if lines else f"exit code {completed.returncode}"
            raise TrainingError(
                f"The evaluation of training job '{job_id}' failed: {detail}"
            )

    def evaluations(self, job_id: str) -> list[dict[str, Any]]:
        """Return every evaluation report of one job, newest first."""
        with self._lock:
            self._require_job(job_id)

        records: list[dict[str, Any]] = []

        for report_id in storage.list_evaluation_ids(job_id):
            try:
                records.append(storage.read_evaluation(job_id, report_id))
            except TrainingError as err:
                logger.warning("Ignoring an unreadable evaluation report: %s", err)

        records.sort(key=lambda record: str(record.get("created_at", "")), reverse=True)

        return records

    def evaluation(self, job_id: str, report_id: str) -> dict[str, Any]:
        """Return one evaluation report of a job.

        Raises:
            TrainingNotFound: If the job or the report does not exist.
        """
        with self._lock:
            self._require_job(job_id)

        return storage.read_evaluation(job_id, report_id)

    # ---- restart recovery and shared registry ------------------------------

    def _recover_unfinished(self) -> None:
        for job in list(self._jobs.values()):
            if job.state not in ACTIVE_STATES:
                continue

            job.state = STATE_FAILED
            job.ended_at = utc_now()
            job.end_reason = "The service restarted before this job finished."
            job.pid = None
            job.blocked = False
            storage.remove_workspace(job.job_id)
            storage.remove_artifact(job.job_id)
            self._persist(job)
            logger.warning("Marked interrupted training job %s as failed", job.job_id)

    def _register_shared_job(self, job: TrainingJob) -> None:
        try:
            jobs_manager.set_current_job(
                _SharedTrainingJob(
                    id=job.job_id,
                    status=_shared_status(job.state),
                    start_time=time.time(),
                )
            )
        except (AttributeError, TypeError, ValueError):
            logger.debug("Unable to register training job %s", job.job_id)

    def _unregister_shared_job(self, job_id: str) -> None:
        try:
            current = jobs_manager.get_current_job(JOB_TYPE)
        except (AttributeError, TypeError, ValueError):
            return

        if current is not None and current.id == job_id:
            jobs_manager.clear_current_job(JOB_TYPE, job_id)

    # ---- helpers ----------------------------------------------------------

    def wait_for_terminal(self, job_id: str, timeout: float) -> TrainingJob:
        """Wait until a job reaches a terminal state and its files are settled.

        Args:
            job_id: The job to wait for
            timeout: Maximum number of seconds to wait

        Returns:
            The job in its terminal state, after its supervisor finished.

        Raises:
            TimeoutError: If the job did not finish in time.
        """
        deadline = time.monotonic() + timeout

        while True:
            job = self.get(job_id)

            if job.state in TERMINAL_STATES:
                # The supervisor still has to clean up after a terminal state.
                with self._lock:
                    supervisor = self._supervisors.get(job_id)

                if supervisor is None:
                    return job

                remaining = deadline - time.monotonic()

                if remaining > 0:
                    supervisor.join(timeout=remaining)
                    continue

            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Training job '{job_id}' did not finish within {timeout} seconds."
                )

            time.sleep(0.02)

    def wait_for_idle(self, timeout: float = 10.0) -> bool:
        """Wait until no supervised job is still running.

        Args:
            timeout: Maximum number of seconds to wait

        Returns:
            True when every supervisor finished within the timeout.
        """
        deadline = time.monotonic() + timeout

        while True:
            with self._lock:
                supervisors = list(self._supervisors.values())

            if not supervisors:
                return True

            remaining = deadline - time.monotonic()

            if remaining <= 0:
                return False

            for supervisor in supervisors:
                supervisor.join(timeout=remaining)
