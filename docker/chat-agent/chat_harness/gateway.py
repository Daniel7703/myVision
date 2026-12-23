"""The HTTP face of the harness gateway.

Frigate creates a run, reads its events as NDJSON, answers an approval with a
resume and cancels a run. The gateway holds no Frigate credentials: the run
token it is given belongs to one run and only reaches Frigate's MCP endpoint.
"""

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from chat_harness.config import GatewaySettings, load_settings
from chat_harness.contract import (
    CreateRunRequest,
    ModelProbeRequest,
    ResumeRequest,
)
from chat_harness.runs import AgentDriver, RunError, RunManager, RunRecord

logger = logging.getLogger(__name__)

RUNS_PATH = "/v1/runs"
HEALTH_PATH = "/healthz"


def create_app(
    *,
    settings: GatewaySettings | None = None,
    driver: AgentDriver | None = None,
) -> FastAPI:
    """Build the gateway app.

    Args:
        settings: The settings to serve with. Read from the environment when
            omitted.
        driver: The agent driver to use. The openjiuwen driver is built at
            startup when omitted.

    Returns:
        The FastAPI app.
    """
    resolved = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active = driver

        if active is None:
            # imported here so the contract and the tests do not pay for the
            # framework import
            from chat_harness.driver import OpenJiuwenDriver

            try:
                active = await OpenJiuwenDriver.create(resolved)
            except Exception as err:
                logger.exception("The harness could not be built")
                app.state.manager = None
                app.state.driver = None
                app.state.driver_error = str(err)
                yield
                return

        app.state.driver = active
        app.state.driver_error = None
        app.state.manager = RunManager(active, max_runs=resolved.max_runs)

        try:
            yield
        finally:
            manager = getattr(app.state, "manager", None)

            if manager is not None:
                await manager.shutdown()

    app = FastAPI(
        debug=False,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.manager = None
    app.state.driver = None
    app.state.driver_error = None

    @app.exception_handler(RunError)
    async def handle_run_error(request: Request, err: RunError) -> JSONResponse:
        return _error(err.status_code, err.code, err.message)

    @app.get(HEALTH_PATH)
    async def health(request: Request) -> JSONResponse:
        """Report whether runs can be served."""
        manager = _optional_manager(request)
        active: AgentDriver | None = getattr(request.app.state, "driver", None)

        if manager is None or active is None:
            return JSONResponse(
                {
                    "status": "starting",
                    "reason": getattr(request.app.state, "driver_error", None)
                    or "The harness is still starting.",
                },
                status_code=503,
            )

        if not active.ready:
            return JSONResponse(
                {"status": "starting", "reason": active.reason or "Not ready."},
                status_code=503,
            )

        return JSONResponse(
            {
                "status": "ready",
                "instances": list(active.instances),
                "model": resolved.describe_model(),
            }
        )

    @app.post("/v1/model/probe")
    async def probe_model(
        request: Request, payload: ModelProbeRequest
    ) -> JSONResponse:
        """Validate a model without creating a run."""
        active = getattr(request.app.state, "driver", None)
        probe = getattr(active, "probe_model", None)

        if probe is None:
            raise RunError(
                503,
                "not_ready",
                "The harness cannot probe models yet.",
            )

        return JSONResponse(await probe(payload.model, payload.runtime))

    @app.post(RUNS_PATH, status_code=201)
    async def create_run(request: Request, payload: CreateRunRequest) -> JSONResponse:
        """Start a run."""
        record = await _manager(request).create(payload)
        return JSONResponse(record.summary(), status_code=201)

    @app.get(RUNS_PATH + "/{run_id}")
    async def get_run(request: Request, run_id: str) -> JSONResponse:
        """Return the state of a run."""
        record = _require_run(_manager(request), run_id)
        return JSONResponse(record.summary())

    @app.get(RUNS_PATH + "/{run_id}/events")
    async def stream_events(
        request: Request, run_id: str, after: int = Query(0, ge=0)
    ) -> StreamingResponse:
        """Stream the events of a run as NDJSON, starting after a sequence."""
        record = _require_run(_manager(request), run_id)

        async def generate() -> AsyncIterator[str]:
            cursor = after

            while True:
                batch = await record.events.read(cursor)

                if not batch:
                    return

                for event in batch:
                    cursor = event["seq"]
                    yield json.dumps(event, default=str) + "\n"

        return StreamingResponse(
            generate(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post(RUNS_PATH + "/{run_id}/resume", status_code=202)
    async def resume_run(
        request: Request, run_id: str, payload: ResumeRequest
    ) -> JSONResponse:
        """Answer every approval a run is paused on and continue the run."""
        record = await _manager(request).resume(
            run_id,
            [(item.call_id, item.decision) for item in payload.decisions],
        )
        return JSONResponse(record.summary(), status_code=202)

    @app.post(RUNS_PATH + "/{run_id}/cancel", status_code=202)
    async def cancel_run(request: Request, run_id: str) -> JSONResponse:
        """Cancel a run."""
        record = await _manager(request).cancel(run_id)
        return JSONResponse(record.summary(), status_code=202)

    return app


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=status_code
    )


def _optional_manager(request: Request) -> RunManager | None:
    return getattr(request.app.state, "manager", None)


def _manager(request: Request) -> RunManager:
    manager = _optional_manager(request)

    if manager is None:
        raise RunError(
            503,
            "not_ready",
            getattr(request.app.state, "driver_error", None)
            or "The harness is not ready.",
        )

    return manager


def _require_run(manager: RunManager, run_id: str) -> RunRecord:
    record = manager.get(run_id)

    if record is None:
        raise RunError(404, "run_not_found", f"Run {run_id} is unknown.")

    return record
