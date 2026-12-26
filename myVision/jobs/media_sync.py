"""Media sync job management with background execution."""

import logging
import math
import os
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from myVision.comms.inter_process import InterProcessRequestor
from myVision.const import CONFIG_DIR, UPDATE_JOB_STATE
from myVision.jobs.job import Job
from myVision.jobs.manager import (
    get_current_job,
    get_job_by_id,
    job_is_running,
    set_current_job,
)
from myVision.scale.edge_media_sync import (
    EDGE_MEDIA_SYNC_COMMAND,
    EDGE_MEDIA_TYPES,
)
from myVision.types import JobStatusTypesEnum
from myVision.util.media import sync_all_media, write_orphan_report

logger = logging.getLogger(__name__)

_EDGE_COMMAND_TIMEOUT = 300.0
_EDGE_NUMERIC_FIELDS = (
    "files_checked",
    "orphans_found",
    "orphans_deleted",
    "files_deleted",
    "records_deleted",
    "skipped",
    "bytes_reclaimed",
)
_EDGE_TOTAL_FIELDS = (
    "files_deleted",
    "records_deleted",
    "skipped",
    "bytes_reclaimed",
)
_MAX_EDGE_ERROR_LENGTH = 512
_PATH_PATTERN = re.compile(r"(?:[A-Za-z]:)?(?:/[^\s;,:]+)+")
_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)


class InvalidEdgeNodeResultError(ValueError):
    """Raised when an edge node result fails validation."""


def _sanitize_edge_error(value: object) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    text = _URL_PATTERN.sub("<url>", text)
    text = _PATH_PATTERN.sub("<path>", text)
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:_MAX_EDGE_ERROR_LENGTH]


def _coerce_nonnegative_int(value: object, field_name: str) -> int:
    if isinstance(value, bool):
        raise InvalidEdgeNodeResultError(f"{field_name} must be an integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise InvalidEdgeNodeResultError(f"{field_name} must be an integer")
        result = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise InvalidEdgeNodeResultError(f"{field_name} must be an integer")
        try:
            result = int(text)
        except ValueError as err:
            raise InvalidEdgeNodeResultError(
                f"{field_name} must be an integer"
            ) from err
    else:
        raise InvalidEdgeNodeResultError(f"{field_name} must be an integer")
    if result < 0:
        raise InvalidEdgeNodeResultError(f"{field_name} must be non-negative")
    return result


def _normalize_edge_type_result(media_type: str, raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise InvalidEdgeNodeResultError("edge media result must be a mapping")
    raw_media_type = raw.get("media_type")
    if raw_media_type is not None and raw_media_type != media_type:
        raise InvalidEdgeNodeResultError("edge media type mismatch")
    normalized: dict[str, Any] = {"media_type": media_type}
    for field_name in _EDGE_NUMERIC_FIELDS:
        normalized[field_name] = _coerce_nonnegative_int(
            raw.get(field_name, 0), field_name
        )
    aborted = raw.get("aborted", False)
    if not isinstance(aborted, bool):
        raise InvalidEdgeNodeResultError("aborted must be a boolean")
    normalized["aborted"] = aborted
    raw_error = raw.get("error")
    if raw_error is not None and not isinstance(raw_error, str):
        raise InvalidEdgeNodeResultError("error must be a string or null")
    if isinstance(raw_error, str) and len(raw_error) > _MAX_EDGE_ERROR_LENGTH:
        raise InvalidEdgeNodeResultError("error is too long")
    normalized["error"] = _sanitize_edge_error(raw_error)
    supported = raw.get("supported", True)
    if not isinstance(supported, bool):
        raise InvalidEdgeNodeResultError("supported must be a boolean")
    normalized["supported"] = supported
    return normalized


def _zero_edge_totals() -> dict[str, int]:
    return {field_name: 0 for field_name in _EDGE_TOTAL_FIELDS}


def _expected_edge_media_types(media_types: Sequence[str]) -> tuple[str, ...]:
    if "all" in media_types:
        return EDGE_MEDIA_TYPES
    selected = set(media_types)
    return tuple(
        media_type for media_type in EDGE_MEDIA_TYPES if media_type in selected
    )


def _normalize_edge_node_outcome(
    node_id: str,
    outcome: Any | None,
    expected_types: Sequence[str],
) -> dict[str, Any]:
    if outcome is None:
        return {
            "node_id": node_id,
            "status": "failed",
            "command_id": "",
            "results": {},
            "totals": _zero_edge_totals(),
            "error": "missing edge command result",
        }

    raw_status = getattr(outcome, "status", None)
    command_id = getattr(outcome, "command_id", "")
    if not isinstance(command_id, str):
        command_id = ""
    raw_error = getattr(outcome, "error", None)

    if raw_status == "ok" and not raw_error:
        status = "success"
    elif raw_status == "ok":
        status = "failed"
    elif raw_status == "error":
        status = "failed"
    elif raw_status in ("failed", "offline", "timeout"):
        status = raw_status
    else:
        status = "failed"

    if status != "success":
        default_errors = {
            "failed": "edge command failed",
            "offline": "edge node is offline",
            "timeout": "edge command timed out",
        }
        error = _sanitize_edge_error(raw_error) or default_errors[status]
        return {
            "node_id": node_id,
            "status": status,
            "command_id": command_id,
            "results": {},
            "totals": _zero_edge_totals(),
            "error": error,
        }

    raw_result = getattr(outcome, "result", None)
    try:
        if not isinstance(raw_result, Mapping):
            raise InvalidEdgeNodeResultError("edge result must be a mapping")
        raw_results = raw_result.get("results")
        if not isinstance(raw_results, Mapping):
            raise InvalidEdgeNodeResultError("edge results must be a mapping")
        normalized_results: dict[str, dict[str, Any]] = {}
        for media_type in expected_types:
            if media_type not in raw_results:
                continue
            normalized_results[media_type] = _normalize_edge_type_result(
                media_type, raw_results[media_type]
            )
    except InvalidEdgeNodeResultError:
        logger.warning("Invalid media sync result from edge node %s", node_id)
        return {
            "node_id": node_id,
            "status": "failed",
            "command_id": command_id,
            "results": {},
            "totals": _zero_edge_totals(),
            "error": "invalid edge node result",
        }

    totals = _zero_edge_totals()
    for result in normalized_results.values():
        for field_name in _EDGE_TOTAL_FIELDS:
            totals[field_name] += int(result[field_name])
    return {
        "node_id": node_id,
        "status": "success",
        "command_id": command_id,
        "results": normalized_results,
        "totals": totals,
        "error": _sanitize_edge_error(raw_error),
    }


@dataclass
class MediaSyncJob(Job):
    """In-memory job state for media sync operations."""

    job_type: str = "media_sync"
    dry_run: bool = False
    media_types: list[str] = field(default_factory=lambda: ["all"])
    force: bool = False
    verbose: bool = False
    reset: bool = False


class MediaSyncRunner(threading.Thread):
    """Thread-based runner for media sync jobs."""

    def __init__(
        self,
        job: MediaSyncJob,
        broadcast: bool = True,
        edge_command_broker: Any | None = None,
        edge_command_timeout: float = _EDGE_COMMAND_TIMEOUT,
    ) -> None:
        super().__init__(daemon=True, name="media_sync")
        if (
            isinstance(edge_command_timeout, bool)
            or not isinstance(edge_command_timeout, (int, float))
            or not math.isfinite(float(edge_command_timeout))
            or float(edge_command_timeout) <= 0.0
        ):
            raise ValueError("edge_command_timeout must be a positive finite number")
        self.job = job
        self.broadcast = broadcast
        self.requestor = InterProcessRequestor() if broadcast else None
        self.edge_command_broker = edge_command_broker
        self.edge_command_timeout = float(edge_command_timeout)

    def _collect_edge_results(
        self, node_ids: Sequence[str]
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        if not node_ids:
            return [], _zero_edge_totals()
        payload = {
            "job_id": self.job.id,
            "reset": self.job.reset,
            "media_types": list(self.job.media_types),
            "dry_run": self.job.dry_run,
            "force": self.job.force,
            "verbose": self.job.verbose,
        }
        try:
            outcomes = self.edge_command_broker.send_and_wait(
                list(node_ids),
                EDGE_MEDIA_SYNC_COMMAND,
                payload,
                timeout=self.edge_command_timeout,
            )
        except Exception as err:
            logger.warning("Failed to dispatch media sync edge commands: %s", err)
            outcomes = {}
        if not isinstance(outcomes, Mapping):
            outcomes = {}
        expected_types = _expected_edge_media_types(self.job.media_types)
        edge_nodes = [
            _normalize_edge_node_outcome(node_id, outcomes.get(node_id), expected_types)
            for node_id in node_ids
        ]
        edge_totals = _zero_edge_totals()
        for node in edge_nodes:
            if node["status"] != "success":
                continue
            for field_name in _EDGE_TOTAL_FIELDS:
                edge_totals[field_name] += int(node["totals"][field_name])
        return edge_nodes, edge_totals

    def run(self) -> None:
        """Execute the media sync job and broadcast status updates."""
        try:
            # Update job status to running
            self.job.status = JobStatusTypesEnum.running
            self.job.start_time = datetime.now().timestamp()
            self._broadcast_status()

            # Read registered edge nodes at task start in control-plane mode.
            node_ids: list[str] = []
            if self.edge_command_broker is not None:
                try:
                    online_nodes = self.edge_command_broker.online_nodes()
                    node_ids = [
                        node_id
                        for node_id in online_nodes
                        if isinstance(node_id, str) and node_id
                    ]
                except Exception as err:
                    logger.warning(
                        "Failed to read registered edge nodes for media sync: %s", err
                    )

            # Execute sync with provided parameters
            logger.debug(
                f"Starting media sync job {self.job.id}: "
                f"media_types={self.job.media_types}, "
                f"dry_run={self.job.dry_run}, "
                f"force={self.job.force}, "
                f"reset={self.job.reset}"
            )

            results = sync_all_media(
                dry_run=self.job.dry_run,
                media_types=self.job.media_types,
                force=self.job.force,
                reset=self.job.reset,
            )

            # Write verbose report if requested
            if self.job.verbose:
                report_dir = os.path.join(CONFIG_DIR, "media_sync")
                os.makedirs(report_dir, exist_ok=True)
                report_path = os.path.join(report_dir, f"{self.job.id}.txt")
                write_orphan_report(
                    results,
                    report_path,
                    job_id=self.job.id,
                    dry_run=self.job.dry_run,
                )
                logger.info(
                    "Media sync verbose orphan report written to %s", report_path
                )

            result_dict = results.to_dict()
            if self.edge_command_broker is not None:
                edge_nodes, edge_totals = self._collect_edge_results(node_ids)
                result_dict["edge_nodes"] = edge_nodes
                result_dict["edge_totals"] = edge_totals

            # Store results and mark as complete
            self.job.results = result_dict
            self.job.status = JobStatusTypesEnum.success
            self.job.end_time = datetime.now().timestamp()

            logger.debug(f"Media sync job {self.job.id} completed successfully")
            self._broadcast_status()

        except Exception as e:
            logger.exception(f"Media sync job {self.job.id} failed: {e}")
            self.job.status = JobStatusTypesEnum.failed
            self.job.error_message = str(e)
            self.job.end_time = datetime.now().timestamp()
            self._broadcast_status()

        finally:
            if self.requestor:
                self.requestor.stop()

    def _broadcast_status(self) -> None:
        """Broadcast job status update via IPC to all WebSocket subscribers."""
        if self.requestor is None:
            return

        try:
            self.requestor.send_data(
                UPDATE_JOB_STATE,
                self.job.to_dict(),
            )
        except Exception as e:
            logger.warning(f"Failed to broadcast media sync status: {e}")


def start_media_sync_job(
    dry_run: bool = False,
    media_types: list[str] | None = None,
    force: bool = False,
    verbose: bool = False,
    reset: bool = False,
    broadcast: bool = True,
    edge_command_broker: Any | None = None,
    edge_command_timeout: float = _EDGE_COMMAND_TIMEOUT,
) -> str | None:
    """Start a new media sync job if none is currently running.

    Returns job ID on success, None if job already running.
    """
    # Check if a job is already running
    if job_is_running("media_sync"):
        current = get_current_job("media_sync")
        logger.warning(
            f"Media sync job {current.id if current else 'unknown'} is already running. Rejecting new request."
        )
        return None

    # Create and start new job
    job = MediaSyncJob(
        dry_run=dry_run,
        media_types=media_types or ["all"],
        force=force,
        verbose=verbose,
        reset=reset,
    )

    logger.debug(f"Creating new media sync job: {job.id}")
    set_current_job(job)

    # Start the background runner
    runner = MediaSyncRunner(
        job,
        broadcast=broadcast,
        edge_command_broker=edge_command_broker,
        edge_command_timeout=edge_command_timeout,
    )
    runner.start()

    return job.id


def get_current_media_sync_job() -> MediaSyncJob | None:
    """Get the current running/queued media sync job, if any."""
    return cast(MediaSyncJob | None, get_current_job("media_sync"))


def get_media_sync_job_by_id(job_id: str) -> MediaSyncJob | None:
    """Get media sync job by ID. Currently only tracks the current job."""
    return cast(MediaSyncJob | None, get_job_by_id("media_sync", job_id))
