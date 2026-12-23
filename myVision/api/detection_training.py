"""API endpoints for detection fine-tune jobs."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from myVision.api.auth import require_role
from myVision.api.defs.request.detection_training_body import (
    TrainingEvaluationCreateBody,
    TrainingJobCreateBody,
)
from myVision.api.defs.tags import Tags
from myVision.config.detection_finetune import DetectionFinetuneConfig
from myVision.detection_training.base_models import list_base_models
from myVision.detection_training.errors import TrainingError
from myVision.detection_training.manager import TELEMETRY_TOPIC, TrainingManager
from myVision.detection_training.params import PARAMETER_RANGES
from myVision.detection_training.preflight import PreflightProbes

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/detection-training",
    tags=[Tags.detection_training],
    dependencies=[Depends(require_role(["admin"]))],
)

TRAINING_CONFIG_KEYS = (
    "max_concurrent_jobs",
    "max_wall_clock_seconds",
    "workspace_max_bytes",
    "artifact_max_bytes",
    "min_free_memory_bytes",
    "min_free_device_memory_bytes",
    "devices",
)


def _error_response(error: TrainingError) -> JSONResponse:
    content: dict[str, Any] = {
        "success": False,
        "message": str(error),
    }

    if error.details:
        content["details"] = error.details

    return JSONResponse(content=content, status_code=error.status_code)


def _success(content: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(content={"success": True, **content}, status_code=status_code)


def _operator(request: Request) -> str | None:
    username = request.headers.get("remote-user")

    return username if username else None


def _device_occupancy(app: Any) -> Callable[[str], str | None]:
    """Report the running detection model that occupies a device."""

    def occupancy(device: str) -> str | None:
        lifecycle = getattr(app, "model_lifecycle", None)
        config = getattr(app, "frigate_config", None)

        if lifecycle is None or config is None:
            return None

        states = getattr(lifecycle, "states", {}) or {}

        for model in getattr(config, "models", []) or []:
            if states.get(getattr(model, "scene", "")) != "running":
                continue

            if device in (getattr(model, "devices", None) or []):
                return str(getattr(model, "scene", ""))

        return None

    return occupancy


def _telemetry_publisher(app: Any) -> Callable[[Mapping[str, Any]], None] | None:
    dispatcher = getattr(app, "dispatcher", None)

    if dispatcher is None:
        return None

    def publish(payload: Mapping[str, Any]) -> None:
        # Local only: training telemetry is administrator data and never
        # belongs on the MQTT broker.
        dispatcher.publish_local(TELEMETRY_TOPIC, json.dumps(payload))

    return publish


def build_training_manager(app: Any) -> TrainingManager:
    """Create the training manager of one application instance.

    Args:
        app: The FastAPI application the manager belongs to

    Returns:
        The manager, which also recovers the jobs a restart interrupted.
    """

    def config_provider() -> DetectionFinetuneConfig:
        return app.frigate_config.detection_finetune

    def base_model_provider() -> list[dict[str, Any]]:
        return list_base_models(app.frigate_config)

    return TrainingManager(
        config_provider=config_provider,
        base_model_provider=base_model_provider,
        publisher=_telemetry_publisher(app),
        probes=PreflightProbes(device_occupancy=_device_occupancy(app)),
    )


def get_training_manager(request: Request) -> TrainingManager:
    """Return the training manager of the application, creating it on demand."""
    manager = getattr(request.app.state, "detection_training_manager", None)

    if manager is None:
        manager = build_training_manager(request.app)
        request.app.state.detection_training_manager = manager

    return manager


@router.get("/config")
def get_training_config(request: Request):
    """Return the training limits that are currently in effect."""
    runtime = request.app.frigate_config.detection_finetune.to_runtime_dict()
    config = {key: runtime[key] for key in TRAINING_CONFIG_KEYS if key in runtime}

    return _success({"config": config, "parameter_ranges": PARAMETER_RANGES})


@router.get("/base-models")
def get_training_base_models(request: Request):
    """Return every model a fine-tune job may start from."""
    return _success({"base_models": get_training_manager(request).base_models()})


@router.post("/jobs")
def submit_training_job(request: Request, body: TrainingJobCreateBody):
    """Validate a submission, record the job and start it when possible."""
    try:
        job = get_training_manager(request).submit(
            dataset_id=body.dataset_id,
            version_id=body.version_id,
            base_model=body.base_model,
            params=body.params,
            submitted_by=_operator(request),
        )
    except TrainingError as err:
        return _error_response(err)

    return _success({"job": job.to_dict()}, status_code=201)


@router.get("/jobs")
def list_training_jobs(request: Request):
    """List every fine-tune job, newest submission first."""
    jobs = get_training_manager(request).list_jobs()

    return _success({"jobs": [job.to_dict() for job in jobs]})


@router.get("/jobs/{job_id}")
def get_training_job(request: Request, job_id: str):
    """Return one fine-tune job with its preflight, metrics and artifact."""
    try:
        job = get_training_manager(request).get(job_id)
    except TrainingError as err:
        return _error_response(err)

    return _success({"job": job.to_dict()})


@router.get("/jobs/{job_id}/telemetry")
def get_training_job_telemetry(request: Request, job_id: str):
    """Return the complete progress and metric history of one job."""
    try:
        events = get_training_manager(request).telemetry(job_id)
    except TrainingError as err:
        return _error_response(err)

    return _success({"job_id": job_id, "events": events})


@router.post("/jobs/{job_id}/cancel")
def cancel_training_job(request: Request, job_id: str):
    """Cancel a queued or running job and clean up its intermediate files."""
    try:
        job = get_training_manager(request).cancel(job_id, _operator(request))
    except TrainingError as err:
        return _error_response(err)

    return _success({"job": job.to_dict()})


@router.post("/jobs/{job_id}/retrain")
def retrain_training_job(request: Request, job_id: str):
    """Start a new job with the parameters of a finished job."""
    try:
        job = get_training_manager(request).retrain(job_id, _operator(request))
    except TrainingError as err:
        return _error_response(err)

    return _success({"job": job.to_dict()}, status_code=201)


@router.delete("/jobs/{job_id}/artifact")
def delete_training_artifact(request: Request, job_id: str):
    """Delete the exported artifact of a finished job and free its space."""
    try:
        job = get_training_manager(request).delete_artifact(job_id)
    except TrainingError as err:
        return _error_response(err)

    return _success({"job": job.to_dict()})


@router.post("/jobs/{job_id}/evaluations")
def create_training_evaluation(
    request: Request, job_id: str, body: TrainingEvaluationCreateBody
):
    """Evaluate the exported artifact of a finished job on its dataset version."""
    try:
        evaluation = get_training_manager(request).evaluate(
            job_id,
            confidence_threshold=body.confidence_threshold,
            iou_threshold=body.iou_threshold,
            created_by=_operator(request),
        )
    except TrainingError as err:
        return _error_response(err)

    return _success({"evaluation": evaluation}, status_code=201)


@router.get("/jobs/{job_id}/evaluations")
def list_training_evaluations(request: Request, job_id: str):
    """List every evaluation report of one job, newest first."""
    try:
        evaluations = get_training_manager(request).evaluations(job_id)
    except TrainingError as err:
        return _error_response(err)

    return _success({"job_id": job_id, "evaluations": evaluations})


@router.get("/jobs/{job_id}/evaluations/{report_id}")
def get_training_evaluation(request: Request, job_id: str, report_id: str):
    """Return one evaluation report of a job."""
    try:
        evaluation = get_training_manager(request).evaluation(job_id, report_id)
    except TrainingError as err:
        return _error_response(err)

    return _success({"evaluation": evaluation})
