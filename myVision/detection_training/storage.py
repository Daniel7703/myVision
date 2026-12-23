"""Controlled storage for detection fine-tune jobs.

Every file a training job produces lives below one controlled root. The path
helpers reuse the dataset storage path safety so there is a single place that
turns a caller supplied value into a path inside a controlled directory.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from myVision.const import CONFIG_DIR, MODEL_CACHE_DIR
from myVision.detection_dataset.storage import (
    ID_PATTERN,
    DatasetStorageError,
    directory_size,
    remove_tree,
    safe_child,
    sha256_file,
    write_bytes_atomically,
)
from myVision.detection_training.errors import TrainingError, TrainingNotFound
from myVision.util.path import is_contained_in

logger = logging.getLogger(__name__)

# Overridable so tests never touch the real configuration directory.
TRAINING_DIR_ENV_VAR = "DETECTION_TRAINING_DIR"

JOBS_SUBDIR = "jobs"
JOB_FILE = "job.json"
SPEC_FILE = "spec.json"
TELEMETRY_FILE = "telemetry.jsonl"
RUNNER_LOG_FILE = "runner.log"
WORKSPACE_SUBDIR = "workspace"
ARTIFACT_SUBDIR = "artifact"

MAX_JOB_FILE_BYTES = 8 * 1024 * 1024


def training_root() -> str:
    """The controlled root of the training storage."""
    override = os.environ.get(TRAINING_DIR_ENV_VAR)

    if override:
        return os.path.abspath(override)

    return os.path.join(CONFIG_DIR, "detection_training")


def jobs_root() -> str:
    """Directory that holds one sub directory per job."""
    return os.path.join(training_root(), JOBS_SUBDIR)


def require_job_id(value: str | None) -> str:
    """Return a validated job id.

    Raises:
        TrainingError: If the value is not a usable job id.
    """
    if not value or not ID_PATTERN.fullmatch(value):
        raise TrainingError("Invalid job id.")

    return value


def _safe_join(base: str, *parts: str) -> str:
    try:
        return safe_child(base, *parts)
    except DatasetStorageError as err:
        raise TrainingError(str(err)) from err


def job_dir(job_id: str) -> str:
    """Return the controlled directory of one job."""
    return _safe_join(jobs_root(), require_job_id(job_id))


def job_file(job_id: str) -> str:
    return os.path.join(job_dir(job_id), JOB_FILE)


def spec_file(job_id: str) -> str:
    return os.path.join(job_dir(job_id), SPEC_FILE)


def telemetry_file(job_id: str) -> str:
    return os.path.join(job_dir(job_id), TELEMETRY_FILE)


def runner_log_file(job_id: str) -> str:
    return os.path.join(job_dir(job_id), RUNNER_LOG_FILE)


def workspace_dir(job_id: str) -> str:
    """Directory the training subprocess works in."""
    return os.path.join(job_dir(job_id), WORKSPACE_SUBDIR)


def artifact_dir(job_id: str) -> str:
    """Directory the exported artifact of a job is written to."""
    return os.path.join(job_dir(job_id), ARTIFACT_SUBDIR)


def assert_not_model_cache(path: str) -> None:
    """Refuse a path that would write into the detection model cache.

    Raises:
        TrainingError: If the path resolves inside the model cache.
    """
    if is_contained_in(os.path.realpath(path), os.path.realpath(MODEL_CACHE_DIR)):
        raise TrainingError(
            "Training files must never be written into the detection model cache."
        )


def ensure_layout() -> str:
    """Create the controlled layout and return the root."""
    root = training_root()
    assert_not_model_cache(root)

    for directory in (root, jobs_root()):
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as err:
            raise TrainingError(
                "Unable to create the training storage directory.", status_code=500
            ) from err

    return root


def ensure_job_dir(job_id: str) -> str:
    """Create the directory of one job."""
    directory = job_dir(job_id)
    assert_not_model_cache(directory)

    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as err:
        raise TrainingError(
            "Unable to create the training job directory.", status_code=500
        ) from err

    return directory


def list_job_ids() -> list[str]:
    """Return every stored job id, oldest directory name first."""
    root = jobs_root()

    if not os.path.isdir(root):
        return []

    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []

    return [name for name in names if ID_PATTERN.fullmatch(name)]


def read_job(job_id: str) -> dict[str, Any]:
    """Read the stored record of one job.

    Raises:
        TrainingNotFound: If the job has no readable record.
    """
    path = job_file(job_id)

    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError as err:
        raise TrainingNotFound(f"Training job '{job_id}' was not found.") from err
    except (OSError, ValueError) as err:
        raise TrainingError(
            f"The record of training job '{job_id}' could not be read."
        ) from err

    if not isinstance(payload, dict):
        raise TrainingError(f"The record of training job '{job_id}' could not be read.")

    return payload


def write_job(job_id: str, payload: dict[str, Any]) -> None:
    """Write the record of one job without ever leaving a partial file."""
    ensure_job_dir(job_id)
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    try:
        write_bytes_atomically(job_file(job_id), data, max_bytes=MAX_JOB_FILE_BYTES)
    except DatasetStorageError as err:
        raise TrainingError(str(err), status_code=err.status_code) from err


def write_spec(job_id: str, payload: dict[str, Any]) -> str:
    """Write the training specification of one job and return its path."""
    ensure_job_dir(job_id)
    path = spec_file(job_id)
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    try:
        write_bytes_atomically(path, data, max_bytes=MAX_JOB_FILE_BYTES)
    except DatasetStorageError as err:
        raise TrainingError(str(err), status_code=err.status_code) from err

    return path


def workspace_size(job_id: str) -> int:
    """Return the disk usage of the workspace of one job."""
    return directory_size(workspace_dir(job_id))


def remove_workspace(job_id: str) -> None:
    """Remove the intermediate files of one job, ignoring absence."""
    remove_tree(workspace_dir(job_id))


def remove_artifact(job_id: str) -> None:
    """Remove the exported artifact of one job, ignoring absence."""
    remove_tree(artifact_dir(job_id))


def artifact_file(job_id: str, name: str) -> str:
    """Return the controlled path of one artifact file.

    Raises:
        TrainingError: If the name is not a plain file name inside the artifact
            directory.
    """
    return _safe_join(artifact_dir(job_id), name)


def artifact_digest(job_id: str, name: str) -> str:
    """Return the sha256 digest of one artifact file."""
    return sha256_file(artifact_file(job_id, name))


EVALUATIONS_SUBDIR = "evaluations"
EVALUATION_SPEC_FILE = "spec.json"
EVALUATION_PREDICTIONS_FILE = "predictions.json"
EVALUATION_REPORT_FILE = "report.json"
EVALUATION_LOG_FILE = "evaluation.log"

MAX_REPORT_FILE_BYTES = 32 * 1024 * 1024


def require_report_id(value: str | None) -> str:
    """Return a validated evaluation report id.

    Raises:
        TrainingError: If the value is not a usable report id.
    """
    if not value or not ID_PATTERN.fullmatch(value):
        raise TrainingError("Invalid evaluation report id.")

    return value


def evaluations_dir(job_id: str) -> str:
    """Directory that holds one sub directory per evaluation of a job."""
    return os.path.join(job_dir(job_id), EVALUATIONS_SUBDIR)


def evaluation_dir(job_id: str, report_id: str) -> str:
    """Return the controlled directory of one evaluation."""
    return _safe_join(evaluations_dir(job_id), require_report_id(report_id))


def evaluation_spec_file(job_id: str, report_id: str) -> str:
    return os.path.join(evaluation_dir(job_id, report_id), EVALUATION_SPEC_FILE)


def evaluation_predictions_file(job_id: str, report_id: str) -> str:
    return os.path.join(evaluation_dir(job_id, report_id), EVALUATION_PREDICTIONS_FILE)


def evaluation_report_file(job_id: str, report_id: str) -> str:
    return os.path.join(evaluation_dir(job_id, report_id), EVALUATION_REPORT_FILE)


def evaluation_log_file(job_id: str, report_id: str) -> str:
    return os.path.join(evaluation_dir(job_id, report_id), EVALUATION_LOG_FILE)


def ensure_evaluation_dir(job_id: str, report_id: str) -> str:
    """Create the directory of one evaluation."""
    directory = evaluation_dir(job_id, report_id)
    assert_not_model_cache(directory)

    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as err:
        raise TrainingError(
            "Unable to create the evaluation directory.", status_code=500
        ) from err

    return directory


def list_evaluation_ids(job_id: str) -> list[str]:
    """Return every stored evaluation report id of one job."""
    root = evaluations_dir(job_id)

    if not os.path.isdir(root):
        return []

    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []

    return [name for name in names if ID_PATTERN.fullmatch(name)]


def write_evaluation_spec(job_id: str, report_id: str, payload: dict[str, Any]) -> str:
    """Write the specification of one evaluation and return its path."""
    ensure_evaluation_dir(job_id, report_id)
    path = evaluation_spec_file(job_id, report_id)
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    try:
        write_bytes_atomically(path, data, max_bytes=MAX_JOB_FILE_BYTES)
    except DatasetStorageError as err:
        raise TrainingError(str(err), status_code=err.status_code) from err

    return path


def write_evaluation(job_id: str, report_id: str, payload: dict[str, Any]) -> str:
    """Write the report of one evaluation without leaving a partial file."""
    ensure_evaluation_dir(job_id, report_id)
    path = evaluation_report_file(job_id, report_id)
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

    try:
        write_bytes_atomically(path, data, max_bytes=MAX_REPORT_FILE_BYTES)
    except DatasetStorageError as err:
        raise TrainingError(str(err), status_code=err.status_code) from err

    return path


def read_evaluation(job_id: str, report_id: str) -> dict[str, Any]:
    """Read the stored report of one evaluation.

    Raises:
        TrainingNotFound: If the evaluation has no readable report.
    """
    path = evaluation_report_file(job_id, report_id)

    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError as err:
        raise TrainingNotFound(
            f"Evaluation report '{report_id}' of training job '{job_id}' was not found."
        ) from err
    except (OSError, ValueError) as err:
        raise TrainingError(
            f"The evaluation report '{report_id}' of training job '{job_id}' could "
            "not be read."
        ) from err

    if not isinstance(payload, dict):
        raise TrainingError(
            f"The evaluation report '{report_id}' of training job '{job_id}' could "
            "not be read."
        )

    return payload
