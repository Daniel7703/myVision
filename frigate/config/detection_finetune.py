"""Configuration for the detection fine-tune loop (datasets and training)."""

from pydantic import Field

from .base import FrigateBaseModel

# Explicit defaults. Every one of them is also returned by the runtime
# configuration endpoint so an administrator can read the value that is
# actually in effect without inspecting the config file.
DEFAULT_DATASET_MAX_BYTES = 20 * 1024 * 1024 * 1024
DEFAULT_DATASET_MAX_FILE_BYTES = 32 * 1024 * 1024
DEFAULT_EXPORT_MAX_BYTES = 4 * 1024 * 1024 * 1024
DEFAULT_MAX_CONCURRENT_JOBS = 1
DEFAULT_MAX_WALL_CLOCK_SECONDS = 6 * 60 * 60
DEFAULT_WORKSPACE_MAX_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_ARTIFACT_MAX_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MIN_FREE_MEMORY_BYTES = 1024 * 1024 * 1024
DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES = 512 * 1024 * 1024


class DetectionFinetuneConfig(FrigateBaseModel):
    """Quotas and resource caps for dataset storage and fine-tune training."""

    dataset_max_bytes: int = Field(
        default=DEFAULT_DATASET_MAX_BYTES,
        title="Dataset storage quota",
        description="Maximum total size of the controlled dataset storage directory. An operation that would push the directory past this size is rejected with a readable error.",
        gt=0,
    )
    dataset_max_file_bytes: int = Field(
        default=DEFAULT_DATASET_MAX_FILE_BYTES,
        title="Dataset single file limit",
        description="Maximum size of a single image or annotation file inside the dataset storage directory.",
        gt=0,
    )
    export_max_bytes: int = Field(
        default=DEFAULT_EXPORT_MAX_BYTES,
        title="Dataset export size limit",
        description="Maximum total size of one dataset export. An export that would exceed this size is refused and leaves no partial files.",
        gt=0,
    )
    max_concurrent_jobs: int = Field(
        default=DEFAULT_MAX_CONCURRENT_JOBS,
        title="Maximum concurrent training jobs",
        description="How many fine-tune jobs may run at the same time. A submission beyond this limit is refused with the current limit in the response.",
        ge=1,
    )
    max_wall_clock_seconds: int = Field(
        default=DEFAULT_MAX_WALL_CLOCK_SECONDS,
        title="Training wall clock limit",
        description="Maximum wall clock runtime of a single training job. A job that runs longer is terminated, its intermediate files are cleaned up, and the reason is recorded in its terminal state.",
        gt=0,
    )
    workspace_max_bytes: int = Field(
        default=DEFAULT_WORKSPACE_MAX_BYTES,
        title="Training workspace quota",
        description="Maximum disk usage of the controlled training workspace. A job that exceeds it is terminated and its intermediate files are cleaned up.",
        gt=0,
    )
    artifact_max_bytes: int = Field(
        default=DEFAULT_ARTIFACT_MAX_BYTES,
        title="Training artifact quota",
        description="Maximum size of the exported artifacts of one training job.",
        gt=0,
    )
    min_free_memory_bytes: int = Field(
        default=DEFAULT_MIN_FREE_MEMORY_BYTES,
        title="Minimum free system memory",
        description="Amount of free system memory a job requires before it may start. The preflight reports the required and the available amount.",
        ge=0,
    )
    min_free_device_memory_bytes: int = Field(
        default=DEFAULT_MIN_FREE_DEVICE_MEMORY_BYTES,
        title="Minimum free device memory",
        description="Amount of free accelerator memory a job requires before it may start on that device. The preflight reports the required and the available amount.",
        ge=0,
    )
    devices: list[str] = Field(
        default_factory=list,
        title="Allowed training devices",
        description="Accelerator devices a training job may request, such as 'cuda:0'. An empty list allows CPU training only. A job that requests a device outside this list is refused.",
    )

    def to_runtime_dict(self) -> dict[str, object]:
        """Return the effective values for the runtime configuration endpoint."""
        return {
            "dataset_max_bytes": self.dataset_max_bytes,
            "dataset_max_file_bytes": self.dataset_max_file_bytes,
            "export_max_bytes": self.export_max_bytes,
            "max_concurrent_jobs": self.max_concurrent_jobs,
            "max_wall_clock_seconds": self.max_wall_clock_seconds,
            "workspace_max_bytes": self.workspace_max_bytes,
            "artifact_max_bytes": self.artifact_max_bytes,
            "min_free_memory_bytes": self.min_free_memory_bytes,
            "min_free_device_memory_bytes": self.min_free_device_memory_bytes,
            "devices": list(self.devices),
        }
