"""Main api runner."""

import asyncio
import copy
import logging
import os
import platform
import traceback
from dataclasses import asdict
from datetime import datetime, timedelta
from functools import reduce
from io import StringIO
from typing import Any

import aiofiles
import ruamel.yaml
from fastapi import APIRouter, Body, HTTPException, Path, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.params import Depends
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from markupsafe import escape
from peewee import SQL, fn, operator
from pydantic import ValidationError

from myVision.activity_contexts import activity_context_catalog
from myVision.api.auth import (
    allow_any_authenticated,
    allow_public,
    get_allowed_cameras_for_filter,
    get_current_user,
    require_role,
)
from myVision.api.config_util import update_config_state
from myVision.api.defs.query.app_query_parameters import (
    AppTimelineHourlyQueryParameters,
)
from myVision.api.defs.request.app_body import (
    AppConfigSetBody,
    GenAIPolishBody,
    GenAIProbeBody,
    MediaSyncBody,
)
from myVision.api.defs.tags import Tags
from myVision.api.plus_util import plus_rate_limited_response
from myVision.brand_camera.state import BrandCameraStateStore
from myVision.config import FrigateConfig, GenAIConfig, GenAIProviderEnum
from myVision.config.brand_camera import (
    redact_brand_camera_credentials_yaml,
    redact_brand_stream_sources_yaml,
    restore_masked_brand_camera_credentials,
    restore_masked_brand_stream_sources,
)
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.config.frame_privacy import apply_effective_frame_privacy
from myVision.config.notification_channels import (
    redact_channel_credentials_yaml,
    redact_notification_channels,
    restore_masked_channel_credentials,
)
from myVision.const import REDACTED_CREDENTIAL_SENTINEL, REPLAY_CAMERA_PREFIX
from myVision.ffmpeg_presets import FFMPEG_HWACCEL_VAAPI, _gpu_selector
from myVision.genai import PROVIDERS, load_providers
from myVision.genai.prompts import (
    build_activity_prompt_polish_prompt,
    build_fast_triage_prompt_translation_prompt,
    build_object_prompt_polish_prompt,
    fast_triage_prompt_template,
    fast_triage_prompt_variables,
)
from myVision.jobs.media_sync import (
    get_current_media_sync_job,
    get_media_sync_job_by_id,
    start_media_sync_job,
)
from myVision.models import Event, Timeline
from myVision.plus import PlusKeyStatus, PlusRateLimitError, load_plus_model_info
from myVision.scale.capacity_metrics import (
    DEFAULT_METRICS_WINDOW_SECONDS,
    CapacityMetricsError,
    UnknownCapacityScopeError,
    collect_capacity_metrics,
)
from myVision.scale.config_policy import ConfigPolicyResolver, PolicyError
from myVision.scale.config_query import ConfigQueryError, ConfigScope
from myVision.scale.config_state import ConfigState, matches_if_none_match
from myVision.scale.desired_state import (
    DesiredStateError,
    DesiredStateManager,
    DesiredStateNotFoundError,
    InvalidDesiredStateError,
    StaleDesiredStateError,
)
from myVision.scale.ingest import (
    IdempotentBatchIngestor,
    IngestError,
    InvalidIngestError,
)
from myVision.scale.leases import CameraLeaseManager, LeaseError
from myVision.scale.list_pagination import (
    ListQueryError,
    decode_list_cursor,
    encode_list_cursor,
    parse_fields,
    project_fields,
)
from myVision.scale.media import (
    MediaLocation,
    MediaLocatorError,
    MediaNotFoundError,
)
from myVision.scale.media_index import (
    CameraAccessPolicy,
    InvalidMediaIndexError,
    MediaIndexClosedError,
    MediaIndexError,
    SqliteMediaLocator,
)
from myVision.scale.metrics_cache import (
    MAX_EVENT_LABELS_PER_CAMERA,
    MAX_EVENT_METRIC_SERIES,
    MetricsAggregationCache,
    bound_event_counts,
    scope_global_stats,
)
from myVision.scale.node_registry import (
    InvalidNodeRegistrationError,
    NodeNotFoundError,
    NodeRegistration,
    NodeRegistry,
    NodeRegistryError,
    parse_capabilities_payload,
)
from myVision.scale.ownership import (
    InvalidOwnershipError,
    MigrationOutcome,
    NodeInUseError,
    OwnershipCoordinator,
    OwnershipError,
    PlacementError,
)
from myVision.scale.scheduler import (
    CameraDemand,
    CapacityAwareScheduler,
    NodeUsage,
    budget_to_node_capacity,
    build_node_candidates,
    capacity_violations,
    headroom_violations,
    resolve_camera_demand,
)
from myVision.stats.prometheus import get_metrics, update_metrics
from myVision.types import JobStatusTypesEnum
from myVision.util.builtin import (
    clean_camera_user_pass,
    deep_merge,
    flatten_config_data,
    is_masked_camera_path,
    load_labels,
    scope_stats_for_non_admin,
    split_config_key_path,
)
from myVision.util.config import (
    apply_section_update,
    find_config_file,
    redact_brand_camera_credentials,
    redact_credential,
)
from myVision.util.env import candidate_env_vars, substitute_frigate_vars
from myVision.util.live_streams import sync_transcode_streams as sync_transcode_streams
from myVision.util.object_names import get_categorized_object_names
from myVision.util.schema import get_config_schema
from myVision.util.services import (
    Go2rtcStreamIssue,
    find_restricted_go2rtc_exec_changes,
    find_restricted_go2rtc_stream_changes,
    get_nvidia_driver_info,
    process_logs,
    restart_frigate,
    vainfo_hwaccel,
)
from myVision.util.time import get_tz_modifiers
from myVision.version import VERSION

logger = logging.getLogger(__name__)


router = APIRouter(tags=[Tags.app])

# Short timeout for the /genai/probe path. The probe is interactive — fail
# fast on hung providers rather than holding an API worker thread.
_PROBE_TIMEOUT_SECONDS = 10
# Outer cap that returns control to the caller even if the underlying sync
# HTTP call ignores its timeout. The sync work continues in the background
# thread; only the response is bounded.
_PROBE_OUTER_TIMEOUT_SECONDS = 15


@router.get(
    "/", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def is_healthy():
    return "myVision is running. Alive and healthy!"


def _get_metrics_cache(request: Request) -> MetricsAggregationCache:
    cache = getattr(request.app, "metrics_cache", None)
    if not isinstance(cache, MetricsAggregationCache):
        cache = MetricsAggregationCache()
        request.app.metrics_cache = cache
    return cache


def _query_event_metric_counts() -> list[dict[str, Any]]:
    rows = list(
        Event.select(Event.camera, Event.label, fn.Count())
        .group_by(Event.camera, Event.label)
        .dicts()
    )
    return bound_event_counts(rows)


def _scoped_camera_ids(
    request: Request,
    config_obj: FrigateConfig,
    *,
    site_id: str | None,
    node_id: str | None,
    camera_id: str | None,
) -> list[str]:
    known_sites = set(config_obj.sites)
    for node_config in config_obj.edge_nodes.values():
        if node_config.site is not None:
            known_sites.add(node_config.site)
    if site_id is not None and site_id not in known_sites:
        raise HTTPException(status_code=404, detail=f"Unknown site: {site_id}")
    if camera_id is not None and camera_id not in config_obj.cameras:
        raise HTTPException(status_code=404, detail=f"Unknown camera: {camera_id}")
    if node_id is not None and node_id not in config_obj.edge_nodes:
        raise HTTPException(status_code=404, detail=f"Unknown edge node: {node_id}")
    if site_id is None and node_id is None and camera_id is None:
        return list(config_obj.cameras)
    coordinator = _get_ownership_coordinator(request)
    camera_to_node: dict[str, str] = {}
    for lease in coordinator.lease_manager.list_leases():
        if lease.state.value == "active":
            camera_to_node[lease.camera_id] = lease.node_id
    selected: list[str] = []
    for configured_camera_id, camera_config in config_obj.cameras.items():
        camera_site = getattr(camera_config, "site", None)
        if site_id is not None and camera_site != site_id:
            continue
        if camera_id is not None and configured_camera_id != camera_id:
            continue
        if node_id is not None and camera_to_node.get(configured_camera_id) != node_id:
            continue
        selected.append(configured_camera_id)
    return sorted(selected)


def _stats_version(stats_data: Any) -> Any:
    if not isinstance(stats_data, dict):
        return None
    service = stats_data.get("service")
    if isinstance(service, dict):
        return service.get("last_updated")
    return None


@router.get("/config/schema.json", dependencies=[Depends(allow_public())])
def config_schema(request: Request):
    return JSONResponse(content=get_config_schema(FrigateConfig))


@router.get(
    "/version", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def version():
    return VERSION


@router.get("/stats", dependencies=[Depends(allow_any_authenticated())])
def stats(
    request: Request,
    site_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    config_obj, _config_state = _get_config_state(request)
    selected_cameras = _scoped_camera_ids(
        request,
        config_obj,
        site_id=site_id,
        node_id=node_id,
        camera_id=camera_id,
    )
    stats_data = request.app.stats_emitter.get_latest_stats()
    is_admin = request.headers.get("remote-role") == "admin"
    scoped_request = any(value is not None for value in (site_id, node_id, camera_id))
    allowed = tuple(sorted(set(allowed_cameras)))
    cache = _get_metrics_cache(request)
    key = (
        "global_stats",
        id(stats_data),
        _stats_version(stats_data),
        site_id,
        node_id,
        camera_id,
        is_admin,
        allowed,
    )

    def load_scoped_stats() -> Any:
        if not scoped_request:
            payload: Any = stats_data
        else:
            payload = scope_global_stats(
                stats_data,
                camera_ids=selected_cameras,
                scope={
                    "site_id": site_id,
                    "node_id": node_id,
                    "camera_id": camera_id,
                },
            )
        if is_admin:
            return payload
        return scope_stats_for_non_admin(payload, set(allowed))

    lookup = cache.get_or_compute(key, load_scoped_stats)
    return JSONResponse(
        content=lookup.value,
        headers={
            "X-Metrics-Cache": "hit" if lookup.hit else "miss",
            "X-Metrics-Cache-TTL": str(int(cache.ttl_seconds)),
        },
    )


_STATS_HISTORY_DEFAULT_KEYS = (
    "service.last_updated",
    "cameras.camera_fps",
    "detectors.detection_fps",
)


@router.get("/stats/history", dependencies=[Depends(require_role(["admin"]))])
def stats_history(
    request: Request,
    keys: str | None = None,
    fields: str | None = None,
    limit: int = 200,
    cursor: str | None = None,
):
    if limit < 1 or limit > 5000:
        return JSONResponse(
            content={"success": False, "message": "limit must be between 1 and 5000"},
            status_code=400,
        )
    raw_keys = fields if fields is not None else keys
    if raw_keys:
        keys_list = [key.strip() for key in raw_keys.split(",") if key.strip()]
        if fields is not None and not keys_list:
            return JSONResponse(
                content={"success": False, "message": "Invalid fields"},
                status_code=400,
            )
    else:
        keys_list = list(_STATS_HISTORY_DEFAULT_KEYS)

    start = 0
    if cursor:
        try:
            cursor_payload = decode_list_cursor(cursor, expected_length=1)
        except ListQueryError:
            return JSONResponse(
                content={"success": False, "message": "Invalid cursor"},
                status_code=400,
            )
        start_value = cursor_payload[0]
        if (
            isinstance(start_value, bool)
            or not isinstance(start_value, int)
            or start_value < 0
        ):
            return JSONResponse(
                content={"success": False, "message": "Invalid cursor"},
                status_code=400,
            )
        start = start_value

    history = request.app.stats_emitter.get_stats_history(keys_list)
    rows = list(history[start : start + limit + 1])
    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]
    headers: dict[str, str] = {}
    if has_more:
        headers["X-Next-Cursor"] = encode_list_cursor([start + limit])
    return JSONResponse(content=rows, headers=headers)


@router.get("/metrics", dependencies=[Depends(require_role(["admin"]))])
def metrics(request: Request):
    """Expose cached Prometheus metrics with bounded event label cardinality."""
    stats = request.app.stats_emitter.get_latest_stats()
    cache = _get_metrics_cache(request)
    lookup = cache.get_or_compute(("event_counts",), _query_event_metric_counts)
    update_metrics(stats=stats, event_counts=lookup.value)
    content, content_type = get_metrics()
    return Response(
        content=content,
        media_type=content_type,
        headers={
            "X-Metrics-Cache": "hit" if lookup.hit else "miss",
            "X-Metrics-Cache-TTL": str(int(cache.ttl_seconds)),
        },
    )


@router.get(
    "/metrics/cache",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def metrics_cache_status(request: Request):
    """Return aggregation cache counters and metric cardinality bounds."""
    cache = _get_metrics_cache(request)
    return JSONResponse(
        content={
            "cache": cache.stats(),
            "event_metric_series_limit": MAX_EVENT_METRIC_SERIES,
            "event_metric_labels_per_camera_limit": MAX_EVENT_LABELS_PER_CAMERA,
        }
    )


@router.get(
    "/genai/models",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List available GenAI models",
    description="Returns available models for each configured GenAI provider.",
)
def genai_models(request: Request):
    return JSONResponse(content=request.app.genai_manager.list_models())


@router.get(
    "/genai/activity_contexts",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List built-in activity context templates",
    description=(
        "Returns the prompt text and default concerns for every built-in "
        "GenAI review activity context template, so the configuration UI can "
        "show what a selected template sends to the model."
    ),
)
def genai_activity_contexts():
    return JSONResponse(content=activity_context_catalog())


@router.get(
    "/genai/fast_triage_prompt",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get the built-in fast triage prompt",
    description=(
        "Returns the built-in GenAI fast behavior triage prompt template and "
        "the variables it supports, so the configuration UI can show and copy "
        "the template without duplicating it."
    ),
)
def genai_fast_triage_prompt():
    return JSONResponse(
        content={
            "template": fast_triage_prompt_template(),
            "placeholders": fast_triage_prompt_variables(),
        }
    )


@router.get(
    "/genai/roles",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get the model assigned to each GenAI role",
    description=(
        "Returns the selected model and its context size for each configured "
        "GenAI role. Reads only what the client saved when it initialized, so "
        "the provider is not queried for its model list."
    ),
)
def genai_roles(request: Request):
    return JSONResponse(content=request.app.genai_manager.role_info())


def _strip_markdown_fence(text: str) -> str:
    """Remove a code fence the model wrapped around its whole answer."""
    stripped = text.strip()
    if not (stripped.startswith("```") and stripped.endswith("```")):
        return stripped

    inner = stripped[3:-3]
    newline = inner.find("\n")
    if newline != -1:
        info = inner[:newline].strip()
        # A language tag has no spaces; an empty first line is just the fence.
        if info and " " not in info:
            inner = inner[newline + 1 :]

    return inner.strip()


GENAI_POLISH_TIMEOUT = 90.0


@router.post(
    "/genai/polish",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Polish or translate a GenAI prompt",
    description=(
        "Rewrites a review activity prompt or an object caption prompt into "
        "structured Markdown, or translates a fast triage prompt into the "
        "requested language, with the provider assigned to the chat role. The "
        "configuration UI shows the result as a preview before the user applies "
        "it."
    ),
)
async def genai_polish(request: Request, body: GenAIPolishBody):
    text = body.text.strip()
    if not text:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Prompt text is required"},
        )

    if len(text) > 20000:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "message": "Prompt text exceeds the 20000 character limit",
            },
        )

    chat_client = request.app.genai_manager.chat_client
    if chat_client is None:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "message": "No GenAI provider is assigned to the chat role",
            },
        )

    if body.prompt_type == "object_caption":
        polish_prompt = build_object_prompt_polish_prompt(body.language)
    elif body.prompt_type == "fast_triage":
        polish_prompt = build_fast_triage_prompt_translation_prompt(body.language)
    else:
        polish_prompt = build_activity_prompt_polish_prompt(body.language)

    messages = [
        {
            "role": "user",
            "content": f"{polish_prompt}\n\n---\n\n{text}",
        }
    ]

    try:
        response = await asyncio.wait_for(
            asyncio.to_thread(
                chat_client.chat_with_tools,
                messages=messages,
                tools=None,
                tool_choice=None,
            ),
            timeout=GENAI_POLISH_TIMEOUT,
        )
    except TimeoutError:
        logger.warning(
            "GenAI polish request timed out after %.0f seconds",
            GENAI_POLISH_TIMEOUT,
        )
        return JSONResponse(
            status_code=504,
            content={
                "success": False,
                "message": "GenAI prompt polish timed out",
            },
        )
    except Exception:
        logger.exception("Failed to polish an activity context prompt")
        return JSONResponse(
            status_code=502,
            content={"success": False, "message": "GenAI provider request failed"},
        )

    markdown = _strip_markdown_fence(response.get("content") or "")
    if not markdown:
        logger.warning("GenAI provider returned an empty polished prompt")
        return JSONResponse(
            status_code=502,
            content={"success": False, "message": "GenAI provider returned no text"},
        )

    return JSONResponse(content={"markdown": markdown})


@router.post(
    "/genai/probe",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Probe a GenAI provider without saving config",
    description=(
        "Builds a transient client from the request body and returns its "
        "available models. Used to validate provider credentials in the UI "
        "before saving the configuration."
    ),
)
async def genai_probe(request: Request, body: GenAIProbeBody):
    load_providers()

    provider_cls = PROVIDERS.get(body.provider)
    if not provider_cls:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Unknown provider"},
        )

    api_key = body.api_key
    if api_key == REDACTED_CREDENTIAL_SENTINEL:
        saved_cfg = (
            request.app.frigate_config.genai.get(body.name) if body.name else None
        )
        api_key = saved_cfg.api_key if saved_cfg else None

    # The OpenAI-compatible SDKs accept "timeout" as a constructor kwarg via
    # provider_options; other plugins use GenAIClient.timeout passed below.
    # Don't inject timeout for Gemini — its HttpOptions interprets the value
    # in milliseconds and would clash with the plugin's own default.
    probe_provider_options: dict[str, Any] = dict(body.provider_options or {})
    if body.provider in (GenAIProviderEnum.openai, GenAIProviderEnum.azure_openai):
        probe_provider_options.setdefault("timeout", _PROBE_TIMEOUT_SECONDS)

    try:
        transient_cfg = GenAIConfig(
            provider=body.provider,
            api_key=api_key,
            base_url=body.base_url,
            provider_options=probe_provider_options,
            # model is required by the schema but irrelevant for listing.
            model="probe",
            roles=[],
        )
    except ValidationError:
        logger.exception("GenAI probe: invalid configuration")
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Invalid provider configuration"},
        )

    try:
        client = provider_cls(
            transient_cfg,
            timeout=_PROBE_TIMEOUT_SECONDS,
            validate_model=False,
        )
    except Exception:
        logger.exception("GenAI probe: failed to construct client")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to connect to provider",
            },
        )

    try:
        models = await asyncio.wait_for(
            asyncio.to_thread(client.list_models),
            timeout=_PROBE_OUTER_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return JSONResponse(
            content={"success": False, "message": "Probe timed out"},
        )
    except Exception:
        logger.exception("GenAI probe: list_models failed")
        return JSONResponse(
            content={"success": False, "message": "Provider returned no models"},
        )

    if not models:
        return JSONResponse(
            content={
                "success": False,
                "message": (
                    "No models returned. Check the API key, base URL, and "
                    "that the provider is reachable."
                ),
            },
        )

    return JSONResponse(content={"success": True, "models": models})


def _resolve_config_scope(
    request: Request, site: str | None, camera: str | None
) -> ConfigScope | None:
    if site is None and camera is None:
        return None
    config_obj: FrigateConfig = request.app.frigate_config
    if camera is not None:
        camera_config = config_obj.cameras.get(camera)
        if camera_config is None:
            raise HTTPException(status_code=404, detail=f"Unknown camera: {camera}")
        if site is not None and camera_config.site != site:
            raise HTTPException(
                status_code=404,
                detail=f"Camera '{camera}' does not belong to site '{site}'",
            )
    if site is not None and site not in config_obj.sites:
        raise HTTPException(status_code=404, detail=f"Unknown site: {site}")
    return ConfigScope(site_id=site, camera_id=camera)


@router.get("/config", dependencies=[Depends(allow_any_authenticated())])
def config(
    request: Request,
    site: str | None = None,
    camera: str | None = None,
):
    config_obj: FrigateConfig = request.app.frigate_config
    config_state = request.app.config_state
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(config_obj)
        request.app.config_state = config_state
    scope = _resolve_config_scope(request, site, camera)
    role = request.headers.get("remote-role", "")
    etag = config_state.etag(scope, role=role)
    headers = {
        "ETag": etag,
        "X-Config-Version": str(config_state.version),
        "Vary": "remote-role",
    }
    if matches_if_none_match(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)

    config: dict[str, Any] = copy.deepcopy(config_state.snapshot)

    # the raw sections are not what the resolver produces, so the settings form
    # reads the effective values instead
    apply_effective_frame_privacy(config, config_obj)

    is_admin = request.headers.get("remote-role") == "admin"

    # hide environment_vars, the notification email and ffmpeg args (which
    # can carry auth headers) from non-admin users
    if not is_admin:
        config.pop("environment_vars", None)
        redact_credential(config["notifications"], "email")
        _drop_ffmpeg_args(config.get("ffmpeg", {}))

        # channel instances hold credentials, so the whole section and the
        # camera routes that name its channels are removed
        config.pop("notification_channels", None)

        # brand accounts hold provider credentials, so the whole section is
        # removed for the same reason
        config.pop("brand_cameras", None)

        for camera_dict in config.get("cameras", {}).values():
            if isinstance(camera_dict, dict):
                camera_dict.pop("notification_routes", None)
    else:
        redact_notification_channels(config.get("notification_channels") or {})
        redact_brand_camera_credentials(config)

    # redact mqtt credentials
    redact_credential(config["mqtt"], "password")

    # redact proxy secret
    redact_credential(config["proxy"], "auth_secret")

    # redact genai api keys; base_url and provider_options can carry proxy auth
    for _genai_name, genai_cfg in config.get("genai", {}).items():
        if isinstance(genai_cfg, dict):
            redact_credential(genai_cfg, "api_key")

            if not is_admin:
                genai_cfg.pop("base_url", None)
                genai_cfg.pop("provider_options", None)

    # redact the chat harness model key; harness endpoints can carry proxy auth
    chat_harness = config.get("chat", {}).get("harness")
    if isinstance(chat_harness, dict):
        model_cfg = chat_harness.get("model")
        if isinstance(model_cfg, dict):
            redact_credential(model_cfg, "api_key")

        if not is_admin:
            for key in ("url", "mcp_url", "mcp_host", "mcp_port", "model", "runtime"):
                chat_harness.pop(key, None)

    for camera_name, camera in request.app.frigate_config.cameras.items():
        camera_dict = config["cameras"][camera_name]

        # redact onvif credentials
        onvif_dict = camera_dict.get("onvif", {})
        if onvif_dict:
            redact_credential(onvif_dict, "password")

        # clean paths
        for input in camera_dict.get("ffmpeg", {}).get("inputs", []):
            input["path"] = clean_camera_user_pass(input["path"])

        # add clean ffmpeg_cmds
        camera_dict["ffmpeg_cmds"] = copy.deepcopy(camera.ffmpeg_cmds)
        for cmd in camera_dict["ffmpeg_cmds"]:
            cmd["cmd"] = clean_camera_user_pass(" ".join(cmd["cmd"]))

        camera_dict["detect_resolution_source"] = camera.detect_resolution_source

        # masking misses vendor-specific credentials in paths and args, and the
        # non-admin UI never reads them
        if not is_admin:
            ffmpeg = camera_dict.get("ffmpeg", {})
            _drop_ffmpeg_args(ffmpeg)

            for input in ffmpeg.get("inputs", []):
                input["path"] = ""
                _drop_ffmpeg_args(input)

            camera_dict["ffmpeg_cmds"] = []
            camera_dict.pop("webui_url", None)

        # ensure that zones are relative
        for zone_name, zone in config_obj.cameras[camera_name].zones.items():
            camera_dict["zones"][zone_name]["color"] = zone.color

        # Re-dump profile overrides with exclude_unset so that only
        # explicitly-set fields are returned (not Pydantic defaults).
        # Without this, the frontend merges defaults (e.g. threshold=30)
        # over the camera's actual base values (e.g. threshold=20).
        if camera.profiles:
            for profile_name, profile_config in camera.profiles.items():
                profile_dict = profile_config.model_dump(
                    mode="json", warnings="none", exclude_unset=True
                )
                camera_dict.setdefault("profiles", {})[profile_name] = profile_dict

                if not is_admin:
                    redact_credential(profile_dict.get("notifications") or {}, "email")

        # When a profile is active, the top-level camera sections contain
        # profile-merged (effective) values.  Include the original base
        # configs so the frontend settings can display them separately.
        if (
            config_obj.active_profile is not None
            and request.app.profile_manager is not None
        ):
            base_sections = request.app.profile_manager.get_base_configs_for_api(
                camera_name
            )
            if base_sections:
                # copy so redaction below can't alter the profile manager's cache
                camera_dict["base_config"] = copy.deepcopy(base_sections)

        # cameras inherit the global notification email
        if not is_admin:
            redact_credential(camera_dict["notifications"], "email")
            redact_credential(
                camera_dict.get("base_config", {}).get("notifications", {}), "email"
            )

    # remove go2rtc stream passwords
    go2rtc: dict[str, Any] = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc.get("streams", {}).items():
        if stream is None:
            continue
        if isinstance(stream, str):
            cleaned = clean_camera_user_pass(stream)
        else:
            cleaned = []

            for item in stream:
                cleaned.append(clean_camera_user_pass(item))

        config["go2rtc"]["streams"][stream_name] = cleaned

    _redact_go2rtc_credentials(config["go2rtc"])

    if not is_admin:
        # go2rtc allows arbitrary extra keys, so non-admins get only what the
        # UI reads: stream names, and webrtc, whose ice_servers credentials
        # the browser needs
        config["go2rtc"] = {
            "streams": {name: [] for name in config["go2rtc"].get("streams", {})},
            "webrtc": config["go2rtc"].get("webrtc", {}),
        }

    config["plus"] = {"enabled": request.app.frigate_config.plus_api.is_active()}

    for index, model in enumerate(config_obj.models):
        model_dict = config["models"][index]
        model_dict["colormap"] = model.colormap
        model_dict["all_attributes"] = model.all_attributes
        model_dict["non_logo_attributes"] = model.non_logo_attributes
        model_dict["labelmap"] = model.merged_labelmap

        # report the configured reference rather than the resolved cache path,
        # so saving the config back doesn't lose the Frigate+ model
        if model.plus_id:
            model_dict["path"] = f"plus://{model.plus_id}"

        if not config["plus"]["enabled"]:
            continue

        # Add model plus data if plus is enabled
        model_dict["plus"] = None

        if model.path:
            model_dict["plus"] = load_plus_model_info(os.path.basename(model.path))

    if scope is not None:
        config = config_state.filter_config_for_scope(config, scope)

    return JSONResponse(content=config, headers=headers)


@router.get("/config/version", dependencies=[Depends(allow_any_authenticated())])
def config_version(request: Request):
    config_obj: FrigateConfig = request.app.frigate_config
    config_state = request.app.config_state
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(config_obj)
        request.app.config_state = config_state
    role = request.headers.get("remote-role", "")
    return JSONResponse(
        content={
            "version": config_state.version,
            "etag": config_state.etag(role=role),
        }
    )


@router.get("/config/changes", dependencies=[Depends(require_role(["admin"]))])
def config_changes(
    request: Request,
    since: int,
    site: str | None = None,
    camera: str | None = None,
):
    config_obj: FrigateConfig = request.app.frigate_config
    config_state = request.app.config_state
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(config_obj)
        request.app.config_state = config_state
    scope = _resolve_config_scope(request, site, camera)
    return JSONResponse(content=config_state.changes_since(since, scope))


async def _require_config_auth(request: Request) -> None:
    """Require authentication before checking the admin role for config routes."""
    username = request.headers.get("remote-user")
    role = request.headers.get("remote-role")
    if not username or not role:
        raise HTTPException(status_code=401, detail="No authorization headers.")


def _get_config_state(request: Request) -> tuple[FrigateConfig, ConfigState]:
    config_obj: FrigateConfig = request.app.frigate_config
    config_state = request.app.config_state
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(config_obj)
        request.app.config_state = config_state
    return config_obj, config_state


def _get_desired_state_manager(request: Request) -> DesiredStateManager:
    manager = getattr(request.app, "desired_state_manager", None)
    if not isinstance(manager, DesiredStateManager):
        manager = DesiredStateManager(
            ":memory:",
            node_registry=_get_node_registry(request),
        )
        request.app.desired_state_manager = manager
    return manager


def _ensure_node_desired_state(
    request: Request, node_id: str
) -> tuple[DesiredStateManager, dict[str, Any]]:
    config_obj, config_state = _get_config_state(request)
    if node_id not in config_obj.edge_nodes:
        raise HTTPException(status_code=404, detail=f"Unknown edge node: {node_id}")
    manager = _get_desired_state_manager(request)
    try:
        coordinator = _get_ownership_coordinator(request)
        owned_cameras = coordinator.active_owned_cameras(node_id)
        payload = manager.get_or_generate(
            node_id, config_state, owned_cameras=owned_cameras
        )
    except ConfigQueryError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except InvalidDesiredStateError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except DesiredStateError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return manager, payload


@router.get(
    "/nodes/{node_id}/desired-state",
    dependencies=[Depends(require_role(["admin"]))],
)
def node_desired_state(request: Request, node_id: str):
    _manager, payload = _ensure_node_desired_state(request, node_id)
    etag = str(payload["etag"])
    headers = {
        "ETag": etag,
        "X-Config-Version": str(payload["config_version"]),
        "X-Desired-Version": str(payload["desired_version"]),
    }
    if matches_if_none_match(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(content=payload, headers=headers)


@router.get(
    "/nodes/{node_id}/desired-state/status",
    dependencies=[Depends(require_role(["admin"]))],
)
def node_desired_state_status(request: Request, node_id: str):
    manager, _payload = _ensure_node_desired_state(request, node_id)
    try:
        status = manager.status(node_id)
    except DesiredStateNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except DesiredStateError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/desired-state/ack",
    dependencies=[Depends(require_role(["admin"]))],
)
def acknowledge_node_desired_state(
    request: Request,
    node_id: str,
    payload: dict[str, Any] = Body(...),
):
    _manager, _state = _ensure_node_desired_state(request, node_id)
    manager = _get_desired_state_manager(request)
    applied_version = payload.get("applied_version", payload.get("version"))
    try:
        status = manager.acknowledge(
            node_id,
            applied_version,  # type: ignore[arg-type]
        )
    except InvalidDesiredStateError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except DesiredStateNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except DesiredStateError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/desired-state/report",
    dependencies=[Depends(require_role(["admin"]))],
)
def report_node_desired_state(
    request: Request,
    node_id: str,
    payload: dict[str, Any] = Body(...),
):
    _manager, _state = _ensure_node_desired_state(request, node_id)
    manager = _get_desired_state_manager(request)
    state_raw = payload.get(
        "state", payload.get("convergence_state", payload.get("status"))
    )
    version_raw = payload.get(
        "version", payload.get("desired_version", payload.get("applied_version"))
    )
    error_raw = payload.get("error")
    try:
        if state_raw is None and version_raw is not None:
            status = manager.acknowledge(
                node_id,
                version_raw,  # type: ignore[arg-type]
            )
        else:
            status = manager.report(
                node_id,
                version=version_raw,  # type: ignore[arg-type]
                state=state_raw,  # type: ignore[arg-type]
                applied_version=payload.get("applied_version"),  # type: ignore[arg-type]
                error=error_raw,  # type: ignore[arg-type]
            )
    except InvalidDesiredStateError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except DesiredStateNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except StaleDesiredStateError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    except DesiredStateError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


def _get_node_registry(request: Request) -> NodeRegistry:
    registry = getattr(request.app, "node_registry", None)
    if not isinstance(registry, NodeRegistry):
        registry = NodeRegistry(":memory:")
        request.app.node_registry = registry
    return registry


def _get_batch_ingestor(request: Request) -> IdempotentBatchIngestor:
    ingestor = getattr(request.app, "batch_ingestor", None)
    if not isinstance(ingestor, IdempotentBatchIngestor):
        ingestor = IdempotentBatchIngestor(":memory:")
        request.app.batch_ingestor = ingestor
    return ingestor


def _get_media_locator(request: Request) -> SqliteMediaLocator:
    locator = getattr(request.app, "media_locator", None)
    if not isinstance(locator, SqliteMediaLocator):
        locator = SqliteMediaLocator(":memory:")
        request.app.media_locator = locator
    return locator


@router.post("/nodes/register", dependencies=[Depends(require_role(["admin"]))])
def register_edge_node(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Register an edge node or refresh its registration with a stable identity."""
    try:
        capabilities = parse_capabilities_payload(payload)
        registration = NodeRegistration(
            node_id=payload.get("node_id"),
            site_id=payload.get("site_id"),
            version=payload.get("version", "0.0.0"),
            capabilities=capabilities,
        )
        record = _get_node_registry(request).register(registration)
        status = _get_node_registry(request).require_status(record.node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/heartbeat",
    dependencies=[Depends(require_role(["admin"]))],
)
def heartbeat_edge_node(
    request: Request,
    node_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    """Record a node health heartbeat and return its computed status."""
    reported_healthy: Any = True
    runtime_status: dict[str, Any] | None = None
    if payload is not None:
        if "healthy" in payload:
            reported_healthy = payload["healthy"]
        elif "reported_healthy" in payload:
            reported_healthy = payload["reported_healthy"]
        runtime_value = payload.get("runtime", payload)
        runtime_status = {
            key: runtime_value[key]
            for key in (
                "degraded_reasons",
                "backpressure",
                "drop_counters",
                "disk_free_bytes",
                "storage_headroom_bytes",
                "storage_pressure",
            )
            if isinstance(runtime_value, dict) and key in runtime_value
        }
        if "runtime" in payload and isinstance(payload["runtime"], dict):
            runtime_status = payload["runtime"]
    try:
        record = _get_node_registry(request).heartbeat(
            node_id,
            reported_healthy=reported_healthy,
            runtime_status=runtime_status,
        )
        status = _get_node_registry(request).require_status(record.node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    try:
        get_ownership_coordinator_for_app(request.app).renew_node_leases(record.node_id)
    except (LeaseError, OwnershipError) as err:
        logger.warning(
            "Unable to renew camera leases for node %s: %s", record.node_id, err
        )
    return JSONResponse(content=status.to_dict())


@router.patch(
    "/nodes/{node_id}/capabilities",
    dependencies=[Depends(require_role(["admin"]))],
)
@router.put(
    "/nodes/{node_id}/capabilities",
    dependencies=[Depends(require_role(["admin"]))],
)
def update_edge_node_capabilities(
    request: Request,
    node_id: str,
    payload: dict[str, Any] = Body(...),
):
    """Replace a registered node's advertised capabilities."""
    try:
        capabilities = parse_capabilities_payload(payload)
        record = _get_node_registry(request).update_capabilities(
            node_id,
            capabilities,
            version=payload.get("version"),
            site_id=payload.get("site_id"),
        )
        status = _get_node_registry(request).require_status(record.node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


_NODE_LIST_FIELDS = frozenset(
    {
        "node_id",
        "identity",
        "site_id",
        "version",
        "capabilities",
        "healthy",
        "reported_healthy",
        "heartbeat_timed_out",
        "heartbeat_age_seconds",
        "registered_at",
        "last_heartbeat_at",
        "updated_at",
        "cordoned",
        "draining",
        "state",
        "degraded",
        "degraded_reasons",
        "backpressure",
        "drop_counters",
        "disk_free_bytes",
        "storage_headroom_bytes",
        "runtime",
    }
)
_NODE_LIST_DEFAULT_FIELDS = (
    "node_id",
    "site_id",
    "healthy",
    "state",
    "degraded",
    "cordoned",
    "draining",
    "last_heartbeat_at",
)


@router.get("/nodes", dependencies=[Depends(require_role(["admin"]))])
def list_edge_nodes(
    request: Request,
    site: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    fields: str | None = None,
):
    """List registered node health and capability status."""
    if limit is not None and limit < 1:
        raise HTTPException(status_code=400, detail="limit must be at least 1")
    try:
        selected_fields = parse_fields(
            fields, _NODE_LIST_FIELDS, default=_NODE_LIST_DEFAULT_FIELDS
        )
    except ListQueryError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    cursor_node_id: str | None = None
    if cursor:
        try:
            cursor_payload = decode_list_cursor(cursor, expected_length=1)
        except ListQueryError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        if not isinstance(cursor_payload[0], str) or not cursor_payload[0]:
            raise HTTPException(status_code=400, detail="Invalid cursor")
        cursor_node_id = cursor_payload[0]
    try:
        statuses = _get_node_registry(request).list_statuses(site_id=site)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    statuses = sorted(statuses, key=lambda status: status.node_id)
    total = len(statuses)
    if cursor_node_id is not None:
        statuses = [status for status in statuses if status.node_id > cursor_node_id]
    has_more = limit is not None and len(statuses) > limit
    if limit is not None:
        statuses = statuses[:limit]
    nodes = [
        project_fields(
            {
                field: value
                for field, value in node_dict.items()
                if field in _NODE_LIST_FIELDS
            },
            selected_fields,
        )
        for node_dict in (status.to_dict() for status in statuses)
    ]
    next_cursor = (
        encode_list_cursor([statuses[-1].node_id]) if has_more and statuses else None
    )
    return JSONResponse(
        content={
            "nodes": nodes,
            "count": len(nodes),
            "total": total,
            "next_cursor": next_cursor,
        }
    )


@router.get("/nodes/{node_id}", dependencies=[Depends(require_role(["admin"]))])
def get_edge_node(request: Request, node_id: str):
    """Return a registered node's identity, capabilities, and health status."""
    try:
        status = _get_node_registry(request).require_status(node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.delete(
    "/nodes/{node_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def unregister_edge_node(request: Request, node_id: str):
    """Unregister a runtime edge node when it is idle and not draining."""
    from myVision.api.scale_config_write import ScaleConfigError

    try:
        coordinator = _get_ownership_coordinator(request)
        record = coordinator.unregister_node(node_id)
    except (InvalidOwnershipError, InvalidNodeRegistrationError) as err:
        return ScaleConfigError(400, "validation_error", str(err)).to_response()
    except NodeNotFoundError as err:
        return ScaleConfigError(404, "not_found", str(err)).to_response()
    except NodeInUseError as err:
        return ScaleConfigError(
            409,
            "node_in_use",
            str(err),
            extra={
                "node_id": err.node_id,
                "draining": err.draining,
                "active_cameras": list(err.active_cameras),
            },
        ).to_response()
    except (OwnershipError, NodeRegistryError) as err:
        return ScaleConfigError(503, "registry_unavailable", str(err)).to_response()
    return JSONResponse(
        content={
            "success": True,
            "node_id": record.node_id,
            "deleted": True,
        }
    )


def get_ownership_coordinator_for_app(app: Any) -> OwnershipCoordinator:
    registry = getattr(app, "node_registry", None)
    if not isinstance(registry, NodeRegistry):
        registry = NodeRegistry(":memory:")
        app.node_registry = registry
    config_obj: FrigateConfig = app.frigate_config
    config_state = getattr(app, "config_state", None)
    if not isinstance(config_state, ConfigState):
        config_state = ConfigState(config_obj)
        app.config_state = config_state
    coordinator = getattr(app, "ownership_coordinator", None)
    if (
        isinstance(coordinator, OwnershipCoordinator)
        and not coordinator.closed
        and coordinator.node_registry is registry
    ):
        coordinator.update_config(config_obj, config_state)
        return coordinator
    lease_manager = getattr(app, "lease_manager", None)
    if not isinstance(lease_manager, CameraLeaseManager):
        lease_manager = CameraLeaseManager(":memory:")
        app.lease_manager = lease_manager
    desired_state_manager = getattr(app, "desired_state_manager", None)
    if not isinstance(desired_state_manager, DesiredStateManager):
        desired_state_manager = DesiredStateManager(
            ":memory:",
            node_registry=registry,
        )
        app.desired_state_manager = desired_state_manager
    coordinator = OwnershipCoordinator(
        node_registry=registry,
        lease_manager=lease_manager,
        config=config_obj,
        desired_state_manager=desired_state_manager,
        config_state=config_state,
    )
    app.ownership_coordinator = coordinator
    return coordinator


def _get_ownership_coordinator(request: Request) -> OwnershipCoordinator:
    return get_ownership_coordinator_for_app(request.app)


_PLACEMENT_STATES = {
    "active",
    "expired",
    "released",
    "revoked",
    "unassigned",
}


def _placement_error_response(err: PlacementError) -> JSONResponse:
    error_payload = err.to_dict()
    return JSONResponse(
        status_code=err.status_code,
        content={
            "success": False,
            "message": err.message,
            "error": error_payload,
        },
    )


def _placement_validation_response(
    message: str, *, field_path: str | None = None
) -> JSONResponse:
    error_payload: dict[str, Any] = {
        "code": "validation_error",
        "message": message,
    }
    if field_path is not None:
        error_payload["field_path"] = field_path
    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "message": message,
            "error": error_payload,
        },
    )


def _placement_service_unavailable_response(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "success": False,
            "message": message,
            "error": {
                "code": "placement_unavailable_service",
                "message": message,
            },
        },
    )


def _placement_item(
    camera_id: str,
    camera_config: Any,
    lease: Any,
) -> dict[str, Any]:
    placement = getattr(camera_config, "placement", None)
    required_node_id = (
        None if placement is None else getattr(placement, "required_node_id", None)
    )
    preferred_node_id = (
        None if placement is None else getattr(placement, "preferred_node_id", None)
    )
    required_capabilities = (
        []
        if placement is None
        else list(getattr(placement, "required_capabilities", []) or [])
    )
    site_id = getattr(camera_config, "site", None)
    if lease is None:
        return {
            "camera_id": camera_id,
            "site_id": site_id,
            "node_id": None,
            "state": "unassigned",
            "epoch": None,
            "fencing_token": None,
            "granted_at": None,
            "expires_at": None,
            "grace_until": None,
            "required_node_id": required_node_id,
            "preferred_node_id": preferred_node_id,
            "required_capabilities": required_capabilities,
        }
    raw_state = getattr(lease, "state", None)
    if raw_state is None:
        state = "active"
    elif hasattr(raw_state, "value"):
        state = str(raw_state.value)
    else:
        state = str(raw_state)
    return {
        "camera_id": camera_id,
        "site_id": site_id if site_id is not None else lease.site_id,
        "node_id": lease.node_id,
        "state": state,
        "epoch": lease.epoch,
        "fencing_token": lease.fencing_token,
        "granted_at": lease.granted_at,
        "expires_at": lease.expires_at,
        "grace_until": lease.grace_until,
        "required_node_id": required_node_id,
        "preferred_node_id": preferred_node_id,
        "required_capabilities": required_capabilities,
    }


@router.get(
    "/placements",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def list_camera_placements(
    request: Request,
    camera_id: str | None = None,
    site_id: str | None = None,
    node_id: str | None = None,
    state: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
):
    """List configured camera placement state and active or historical leases."""
    if limit is not None and limit < 1:
        return _placement_validation_response(
            "limit must be at least 1", field_path="limit"
        )
    if state is not None and state not in _PLACEMENT_STATES:
        return _placement_validation_response(
            f"Unknown placement state: {state}", field_path="state"
        )
    cursor_camera_id: str | None = None
    if cursor:
        try:
            cursor_payload = decode_list_cursor(cursor, expected_length=1)
        except ListQueryError as err:
            return _placement_validation_response(str(err), field_path="cursor")
        if not isinstance(cursor_payload[0], str) or not cursor_payload[0]:
            return _placement_validation_response("Invalid cursor", field_path="cursor")
        cursor_camera_id = cursor_payload[0]
    config_obj, _config_state = _get_config_state(request)
    try:
        coordinator = _get_ownership_coordinator(request)
        leases = coordinator.lease_manager.list_leases()
    except OwnershipError as err:
        return _placement_service_unavailable_response(str(err))
    except (LeaseError, NodeRegistryError, DesiredStateError) as err:
        return _placement_service_unavailable_response(str(err))
    lease_by_camera = {lease.camera_id: lease for lease in leases}
    items: list[dict[str, Any]] = []
    for configured_camera_id in sorted(config_obj.cameras):
        camera_config = config_obj.cameras[configured_camera_id]
        item = _placement_item(
            configured_camera_id,
            camera_config,
            lease_by_camera.get(configured_camera_id),
        )
        if camera_id is not None and item["camera_id"] != camera_id:
            continue
        if site_id is not None and item["site_id"] != site_id:
            continue
        if node_id is not None and item["node_id"] != node_id:
            continue
        if state is not None and item["state"] != state:
            continue
        items.append(item)
    total = len(items)
    if cursor_camera_id is not None:
        items = [item for item in items if item["camera_id"] > cursor_camera_id]
    has_more = limit is not None and len(items) > limit
    if limit is not None:
        items = items[:limit]
    next_cursor = (
        encode_list_cursor([items[-1]["camera_id"]]) if has_more and items else None
    )
    return JSONResponse(
        content={
            "placements": items,
            "count": len(items),
            "total": total,
            "next_cursor": next_cursor,
        }
    )


@router.post(
    "/placements",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def create_camera_placement(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Assign an unleased camera to an eligible edge node."""
    if not isinstance(payload, dict):
        return _placement_validation_response("Request body must be an object")
    raw_camera_id = payload.get("camera_id")
    if not isinstance(raw_camera_id, str) or not raw_camera_id.strip():
        return _placement_validation_response(
            "camera_id is required", field_path="camera_id"
        )
    node_id = payload.get("node_id")
    if node_id is not None and (not isinstance(node_id, str) or not node_id.strip()):
        return _placement_validation_response(
            "node_id must be a non-empty string", field_path="node_id"
        )
    allow_degraded = payload.get("allow_degraded", False)
    if not isinstance(allow_degraded, bool):
        return _placement_validation_response(
            "allow_degraded must be a boolean", field_path="allow_degraded"
        )
    try:
        result = _get_ownership_coordinator(request).assign_camera(
            raw_camera_id,
            target_node_id=node_id,
            allow_degraded=allow_degraded,
        )
    except PlacementError as err:
        return _placement_error_response(err)
    except InvalidOwnershipError as err:
        return _placement_validation_response(str(err))
    except (OwnershipError, LeaseError, NodeRegistryError, DesiredStateError) as err:
        return _placement_service_unavailable_response(str(err))
    config_obj, _config_state = _get_config_state(request)
    camera_config = config_obj.cameras.get(raw_camera_id)
    return JSONResponse(
        content={
            "success": True,
            "created": result.created,
            "placement": _placement_item(raw_camera_id, camera_config, result),
        }
    )


@router.delete(
    "/placements/{camera_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def delete_camera_placement(
    request: Request,
    camera_id: str,
    expected_epoch: int | None = None,
):
    """Release a camera lease without triggering automatic reassignment."""
    if expected_epoch is not None and expected_epoch <= 0:
        return _placement_validation_response(
            "expected_epoch must be a positive integer",
            field_path="expected_epoch",
        )
    try:
        released = _get_ownership_coordinator(request).release_camera(
            camera_id, expected_epoch=expected_epoch
        )
    except PlacementError as err:
        return _placement_error_response(err)
    except InvalidOwnershipError as err:
        return _placement_validation_response(str(err))
    except (OwnershipError, LeaseError, NodeRegistryError, DesiredStateError) as err:
        return _placement_service_unavailable_response(str(err))
    config_obj, _config_state = _get_config_state(request)
    camera_config = config_obj.cameras.get(camera_id)
    return JSONResponse(
        content={
            "success": True,
            "released": True,
            "camera_id": released.camera_id,
            "node_id": released.node_id,
            "epoch": released.epoch,
            "placement": _placement_item(camera_id, camera_config, released),
        }
    )


def _site_ids(config_obj: FrigateConfig) -> list[str]:
    site_ids = set(config_obj.sites)
    for node_config in config_obj.edge_nodes.values():
        if node_config.site is not None:
            site_ids.add(node_config.site)
    return sorted(site_ids)


def _dump_optional_model(
    value: Any, *, exclude_none: bool = False
) -> dict[str, Any] | None:
    if value is None or not hasattr(value, "model_dump"):
        return None
    return value.model_dump(mode="json", exclude_none=exclude_none)


def _site_payload(
    config_obj: FrigateConfig,
    registry: NodeRegistry,
    site_id: str,
) -> dict[str, Any]:
    site_config = config_obj.sites.get(site_id)
    node_ids = sorted(
        node_id
        for node_id, node_config in config_obj.edge_nodes.items()
        if node_config.site == site_id
    )
    nodes: list[dict[str, Any]] = []
    for node_id in node_ids:
        node_config = config_obj.edge_nodes[node_id]
        record = registry.get(node_id)
        status = registry.get_status(node_id)
        nodes.append(
            {
                "node_id": node_id,
                "site_id": site_id,
                "capabilities": sorted(node_config.capabilities),
                "capacity_budget": _dump_optional_model(node_config.capacity_budget),
                "registered": record is not None,
                "healthy": None if status is None else status.healthy,
                "cordoned": False if status is None else status.cordoned,
                "draining": False if status is None else status.draining,
                "status": None if status is None else status.to_dict(),
            }
        )
    camera_ids = sorted(
        camera_id
        for camera_id, camera_config in config_obj.cameras.items()
        if camera_config.site == site_id
    )
    cameras = [
        {
            "camera_id": camera_id,
            "name": getattr(config_obj.cameras[camera_id], "name", camera_id),
        }
        for camera_id in camera_ids
    ]
    payload: dict[str, Any] = {
        "site_id": site_id,
        "name": site_id if site_config is None else (site_config.name or site_id),
        "configured": site_config is not None,
        "semantic_search": (
            None
            if site_config is None
            else _dump_optional_model(site_config.semantic_search)
        ),
        "retention_policy": (
            None
            if site_config is None
            else _dump_optional_model(site_config.retention_policy)
        ),
        "capacity_budget": (
            None
            if site_config is None
            else _dump_optional_model(site_config.capacity_budget, exclude_none=True)
        ),
        "capacity_alert_thresholds": (
            None
            if site_config is None
            else _dump_optional_model(
                site_config.capacity_alert_thresholds, exclude_none=True
            )
        ),
        "nodes": nodes,
        "node_ids": node_ids,
        "cameras": cameras,
        "camera_ids": camera_ids,
        "camera_count": len(camera_ids),
        "node_count": len(node_ids),
    }
    return payload


def _zero_capacity_demand() -> CameraDemand:
    return CameraDemand(camera_id="__capacity__", site_id="", camera_slots=0)


def _site_capacity_payload(
    config_obj: FrigateConfig,
    site_id: str,
    candidates: list[Any],
) -> dict[str, Any]:
    site_candidates = [
        candidate for candidate in candidates if candidate.site_id == site_id
    ]
    usage = NodeUsage(
        cameras=sum(candidate.usage.cameras for candidate in site_candidates),
        event_rate=sum(candidate.usage.event_rate for candidate in site_candidates),
        embedding_rate=sum(
            candidate.usage.embedding_rate for candidate in site_candidates
        ),
        storage_bytes=sum(
            candidate.usage.storage_bytes for candidate in site_candidates
        ),
        accelerator_slots=sum(
            candidate.usage.accelerator_slots for candidate in site_candidates
        ),
    )
    site_config = config_obj.sites.get(site_id)
    site_budget = None if site_config is None else site_config.capacity_budget
    capacity = budget_to_node_capacity(site_budget, base=config_obj.capacity_budget)
    demand = _zero_capacity_demand()
    hard_violations = capacity_violations(capacity, usage, demand)
    headroom = headroom_violations(capacity, usage, demand)
    return {
        "site_id": site_id,
        "capacity": asdict(capacity),
        "usage": asdict(usage),
        "hard_violations": list(hard_violations),
        "headroom_violations": list(headroom),
        "within_capacity": not hard_violations,
        "has_headroom": not headroom,
        "node_ids": sorted(candidate.node_id for candidate in site_candidates),
        "node_count": len(site_candidates),
    }


def _optional_target_node_id(payload: dict[str, Any] | None) -> str | None:
    if payload is None:
        return None
    target_node_id = payload.get("target_node_id")
    if target_node_id is not None and not isinstance(target_node_id, str):
        raise HTTPException(status_code=400, detail="target_node_id must be a string")
    return target_node_id  # type: ignore[return-value]


@router.post(
    "/nodes/{node_id}/cordon",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def cordon_edge_node(
    request: Request,
    node_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    """Stop scheduling new cameras onto an edge node."""
    cordoned = True if payload is None else payload.get("cordoned", True)
    registry = _get_node_registry(request)
    try:
        registry.set_cordoned(node_id, cordoned)
        status = registry.require_status(node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/uncordon",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def uncordon_edge_node(request: Request, node_id: str):
    """Allow scheduling new cameras onto a cordoned edge node again."""
    registry = _get_node_registry(request)
    try:
        registry.set_cordoned(node_id, False)
        status = registry.require_status(node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/drain",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def drain_edge_node(
    request: Request,
    node_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    """Mark a node draining and migrate its camera ownership."""
    target_node_id = _optional_target_node_id(payload)
    try:
        status = _get_ownership_coordinator(request).drain_node(
            node_id, target_node_id=target_node_id
        )
    except (InvalidOwnershipError, InvalidNodeRegistrationError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.get(
    "/nodes/{node_id}/drain",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_edge_node_drain(request: Request, node_id: str):
    """Return current drain progress for an edge node."""
    try:
        status = _get_ownership_coordinator(request).get_drain_status(node_id)
    except (InvalidOwnershipError, InvalidNodeRegistrationError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.post(
    "/nodes/{node_id}/drain/cancel",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def cancel_edge_node_drain(request: Request, node_id: str):
    """Clear the draining flag without changing current camera ownership."""
    registry = _get_node_registry(request)
    try:
        registry.set_draining(node_id, False)
        status = registry.require_status(node_id)
    except InvalidNodeRegistrationError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except NodeRegistryError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(content=status.to_dict())


@router.get(
    "/sites",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def list_sites(request: Request):
    """List configured sites with node and camera membership."""
    config_obj, config_state = _get_config_state(request)
    registry = _get_node_registry(request)
    etag = config_state.etag(role="admin")
    sites = [
        _site_payload(config_obj, registry, site_id)
        for site_id in _site_ids(config_obj)
    ]
    return JSONResponse(
        content={
            "sites": sites,
            "count": len(sites),
            "total": len(sites),
            "config_version": config_state.version,
            "etag": etag,
        },
        headers={
            "ETag": etag,
            "X-Config-Version": str(config_state.version),
        },
    )


@router.get(
    "/sites/{site_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def get_site(request: Request, site_id: str):
    """Return one configured site with node and camera membership."""
    config_obj, config_state = _get_config_state(request)
    if site_id not in config_obj.sites:
        message = f"Unknown site: {site_id}"
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "message": message,
                "error": {"code": "not_found", "message": message},
            },
        )
    registry = _get_node_registry(request)
    etag = config_state.etag(role="admin")
    payload = _site_payload(config_obj, registry, site_id)
    payload["config_version"] = config_state.version
    payload["etag"] = etag
    return JSONResponse(
        content=payload,
        headers={
            "ETag": etag,
            "X-Config-Version": str(config_state.version),
        },
    )


@router.get(
    "/edge-nodes",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def list_edge_node_configs(request: Request):
    """List persistent edge node configuration entries."""
    from myVision.api.scale_config_write import edge_node_config_payload

    config_obj, config_state = _get_config_state(request)
    edge_nodes = [
        edge_node_config_payload(node_id, config_obj.edge_nodes[node_id])
        for node_id in sorted(config_obj.edge_nodes)
    ]
    etag = config_state.etag(role="admin")
    return JSONResponse(
        content={
            "edge_nodes": edge_nodes,
            "count": len(edge_nodes),
            "total": len(edge_nodes),
            "config_version": config_state.version,
            "etag": etag,
        },
        headers={
            "ETag": etag,
            "X-Config-Version": str(config_state.version),
        },
    )


@router.get(
    "/edge-nodes/{node_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def get_edge_node_config(request: Request, node_id: str):
    """Return one persistent edge node configuration entry."""
    from myVision.api.scale_config_write import edge_node_config_payload

    config_obj, config_state = _get_config_state(request)
    node_config = config_obj.edge_nodes.get(node_id)
    if node_config is None:
        message = f"Unknown edge node configuration: {node_id}"
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "message": message,
                "error": {"code": "not_found", "message": message},
            },
        )
    etag = config_state.etag(role="admin")
    payload = edge_node_config_payload(node_id, node_config)
    payload["config_version"] = config_state.version
    payload["etag"] = etag
    return JSONResponse(
        content=payload,
        headers={
            "ETag": etag,
            "X-Config-Version": str(config_state.version),
        },
    )


@router.put(
    "/sites/{site_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def put_site_config(
    request: Request,
    site_id: str,
    body: Any = Body(default=None),
):
    """Create or replace a persistent site configuration entry."""
    from myVision.api.scale_config_write import ScaleConfigError, save_site_config

    try:
        return save_site_config(request, site_id, body, request.headers.get("if-match"))
    except ScaleConfigError as err:
        return err.to_response()


@router.delete(
    "/sites/{site_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def remove_site_config(request: Request, site_id: str):
    """Delete a persistent site configuration entry."""
    from myVision.api.scale_config_write import ScaleConfigError, delete_site_config

    try:
        return delete_site_config(request, site_id, request.headers.get("if-match"))
    except ScaleConfigError as err:
        return err.to_response()


@router.put(
    "/edge-nodes/{node_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def put_edge_node_config(
    request: Request,
    node_id: str,
    body: Any = Body(default=None),
):
    """Create or replace a persistent edge node configuration entry."""
    from myVision.api.scale_config_write import (
        ScaleConfigError,
        save_edge_node_config,
    )

    try:
        return save_edge_node_config(
            request, node_id, body, request.headers.get("if-match")
        )
    except ScaleConfigError as err:
        return err.to_response()


@router.delete(
    "/edge-nodes/{node_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def remove_edge_node_config(request: Request, node_id: str):
    """Delete a persistent edge node configuration entry."""
    from myVision.api.scale_config_write import (
        ScaleConfigError,
        delete_edge_node_config,
    )

    try:
        return delete_edge_node_config(
            request, node_id, request.headers.get("if-match")
        )
    except ScaleConfigError as err:
        return err.to_response()


def _get_edge_deployment_manager(request: Request):
    from myVision.scale.edge_deployment import EdgeDeploymentManager

    manager = getattr(request.app.state, "edge_deployment_manager", None)
    if not isinstance(manager, EdgeDeploymentManager):
        manager = EdgeDeploymentManager()
        request.app.state.edge_deployment_manager = manager
    return manager


def _edge_deployment_error_response(err: Any) -> JSONResponse:
    return JSONResponse(
        status_code=int(getattr(err, "status_code", 500)),
        content=err.to_response_payload(),
    )


@router.get(
    "/deployment/mode",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def get_deployment_mode(request: Request):
    """Return configured, running, and effective deployment mode."""
    from myVision.api.scale_config_write import deployment_mode_payload

    _, config_state = _get_config_state(request)
    mode_state = deployment_mode_payload(request)
    etag = config_state.etag(role="admin")
    return JSONResponse(
        content={
            "success": True,
            **mode_state,
            "config_version": config_state.version,
            "etag": etag,
        },
        headers={
            "ETag": etag,
            "X-Config-Version": str(config_state.version),
        },
    )


@router.put(
    "/deployment/mode",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def put_deployment_mode(
    request: Request,
    body: Any = Body(default=None),
):
    """Persist the deployment mode selected in the management UI."""
    from myVision.api.scale_config_write import (
        ScaleConfigError,
        save_deployment_mode,
    )

    try:
        return save_deployment_mode(request, body, request.headers.get("if-match"))
    except ScaleConfigError as err:
        return err.to_response()


@router.get(
    "/edge-deployments",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def list_edge_deployments(request: Request):
    """List deployment status for configured and previously deployed edge nodes."""
    config_obj, config_state = _get_config_state(request)
    manager = _get_edge_deployment_manager(request)
    statuses = manager.all_statuses(config_obj.edge_nodes)
    return JSONResponse(
        content={
            "edge_deployments": statuses,
            "count": len(statuses),
            "total": len(statuses),
            "running_mode": getattr(request.app.state, "running_deployment_mode", None),
            "edge_channel_enabled": bool(
                getattr(request.app.state, "edge_channel_enabled", False)
            ),
            "config_version": config_state.version,
        }
    )


@router.get(
    "/edge-deployments/{node_id}",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def get_edge_deployment(request: Request, node_id: str):
    """Return deployment status for one edge node."""
    config_obj, _config_state = _get_config_state(request)
    manager = _get_edge_deployment_manager(request)
    statuses = {
        status["node_id"]: status
        for status in manager.all_statuses(config_obj.edge_nodes)
    }
    status = statuses.get(node_id)
    if status is None:
        message = f"Unknown edge deployment: {node_id}"
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "message": message,
                "error": {"code": "not_found", "message": message},
            },
        )
    return JSONResponse(content={"success": True, "deployment": status})


@router.post(
    "/edge-nodes/{node_id}/deploy",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def deploy_edge_node(request: Request, node_id: str):
    """Deploy one configured edge node over SSH from the control plane."""
    from myVision.api.scale_config_write import (
        ScaleConfigError,
        ensure_deployment_signing_key,
    )
    from myVision.scale.edge_deployment import (
        EdgeDeploymentError,
        derive_control_plane_url,
    )

    config_obj, _config_state = _get_config_state(request)
    state = request.app.state
    if (
        not bool(getattr(state, "edge_channel_enabled", False))
        or getattr(state, "running_deployment_mode", None) != "control-plane"
    ):
        message = (
            "Edge nodes can only be deployed while the control-plane runtime is active"
        )
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "message": message,
                "error": {"code": "control_plane_required", "message": message},
            },
        )
    node_config = config_obj.edge_nodes.get(node_id)
    if node_config is None:
        message = f"Unknown edge node configuration: {node_id}"
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "message": message,
                "error": {"code": "not_found", "message": message},
            },
        )
    if node_config.deployment is None:
        message = f"Edge node '{node_id}' does not have deployment settings"
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "message": message,
                "error": {
                    "code": "deployment_not_configured",
                    "message": message,
                    "field_path": "deployment",
                    "field_errors": [{"path": "deployment", "message": message}],
                },
            },
        )
    try:
        config_obj = ensure_deployment_signing_key(request)
    except ScaleConfigError as err:
        return err.to_response()
    try:
        derived_control_plane_url = derive_control_plane_url(
            str(request.base_url),
            peer_host=node_config.deployment.host,
            peer_port=node_config.deployment.ssh_port,
        )
        owned_cameras: list[str] | None = None
        try:
            owned_cameras = _get_ownership_coordinator(request).active_owned_cameras(
                node_id
            )
        except (LeaseError, OwnershipError):
            logger.debug("Unable to resolve owned cameras for %s", node_id)
        manager = _get_edge_deployment_manager(request)
        status = manager.start_deploy(
            config_obj,
            node_id,
            control_plane_url=derived_control_plane_url,
            owned_cameras=owned_cameras,
        )
    except EdgeDeploymentError as err:
        return _edge_deployment_error_response(err)
    return JSONResponse(
        status_code=202, content={"success": True, "deployment": status}
    )


@router.put(
    "/cameras/{camera_id}/site",
    tags=[Tags.scale],
    dependencies=[
        Depends(_require_config_auth),
        Depends(require_role(["admin"])),
    ],
)
def put_camera_site_config(
    request: Request,
    camera_id: str,
    body: Any = Body(default=None),
):
    """Assign or clear a camera site in the persistent configuration."""
    from myVision.api.scale_config_write import (
        ScaleConfigError,
        update_camera_site,
    )

    try:
        return update_camera_site(
            request, camera_id, body, request.headers.get("if-match")
        )
    except ScaleConfigError as err:
        return err.to_response()


@router.post(
    "/scheduler/admission",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def check_scheduler_admission(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Evaluate node capacity, headroom, and degraded state for new work."""
    config_obj, _config_state = _get_config_state(request)
    registry = _get_node_registry(request)
    coordinator = _get_ownership_coordinator(request)
    camera_id = payload.get("camera_id")
    if not isinstance(camera_id, str) or not camera_id.strip():
        raise HTTPException(status_code=400, detail="camera_id is required")
    camera_config = config_obj.cameras.get(camera_id)
    site_id = payload.get(
        "site_id", None if camera_config is None else camera_config.site
    )
    if site_id is not None and not isinstance(site_id, str):
        raise HTTPException(status_code=400, detail="site_id must be a string")
    raw_caps = payload.get("required_capabilities", [])
    if not isinstance(raw_caps, list) or any(
        not isinstance(item, str) for item in raw_caps
    ):
        raise HTTPException(
            status_code=400, detail="required_capabilities must be a list of strings"
        )
    target_node_id = payload.get("node_id")
    if target_node_id is not None and not isinstance(target_node_id, str):
        raise HTTPException(status_code=400, detail="node_id must be a string")
    allow_degraded = payload.get("allow_degraded", False)
    if not isinstance(allow_degraded, bool):
        raise HTTPException(status_code=400, detail="allow_degraded must be a boolean")
    numbers: dict[str, float] = {}
    for key, default in (
        ("event_rate", 0.0),
        ("embedding_rate", 0.0),
        ("storage_bytes", 0.0),
        ("accelerator_slots", 0.0),
        ("camera_slots", 1.0),
    ):
        raw = payload.get(key, default)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
            raise HTTPException(status_code=400, detail=f"{key} must be non-negative")
        numbers[key] = float(raw)
    try:
        demand = resolve_camera_demand(
            camera_id,
            camera_config,
            site_id=site_id,
            required_capabilities=raw_caps,
            explicit_node_id=target_node_id,
            camera_slots=int(numbers["camera_slots"]),
            event_rate=numbers["event_rate"],
            embedding_rate=numbers["embedding_rate"],
            storage_bytes=int(numbers["storage_bytes"]),
            accelerator_slots=int(numbers["accelerator_slots"]),
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    try:
        candidates = build_node_candidates(
            config_obj,
            usages=coordinator.node_usages(),
            node_registry=registry,
        )
    except (InvalidOwnershipError, OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    if target_node_id is not None:
        candidates = [
            candidate for candidate in candidates if candidate.node_id == target_node_id
        ]
    scheduler = CapacityAwareScheduler(allow_degraded=allow_degraded)
    decision = scheduler.select_node(demand, candidates)
    return JSONResponse(
        content={
            "accepted": decision.accepted,
            "node_id": decision.node_id,
            "reason": decision.reason.value,
            "degraded": decision.degraded,
            "degraded_reasons": list(decision.degraded_reasons),
            "blocked_dimensions": list(decision.blocked_dimensions),
            "camera_id": camera_id,
            "site_id": demand.site_id,
            "allow_degraded": allow_degraded,
            "required_node_id": decision.required_node_id,
            "preferred_node_id": decision.preferred_node_id,
            "preferred_node_honored": decision.preferred_node_honored,
        }
    )


@router.get(
    "/scheduler/status",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_scheduler_status(request: Request, site: str | None = None):
    """Return scheduler candidates, capacity, and eligibility state."""
    config_obj, _config_state = _get_config_state(request)
    registry = _get_node_registry(request)
    coordinator = _get_ownership_coordinator(request)
    try:
        usages = coordinator.node_usages()
        candidates = build_node_candidates(
            config_obj,
            usages=usages,
            node_registry=registry,
        )
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    if site is not None:
        candidates = [
            candidate for candidate in candidates if candidate.site_id == site
        ]
    demand = _zero_capacity_demand()
    nodes: list[dict[str, Any]] = []
    for candidate in candidates:
        hard_violations = capacity_violations(
            candidate.capacity, candidate.usage, demand
        )
        headroom = headroom_violations(candidate.capacity, candidate.usage, demand)
        nodes.append(
            {
                "node_id": candidate.node_id,
                "site_id": candidate.site_id,
                "capabilities": sorted(candidate.capabilities),
                "capacity": asdict(candidate.capacity),
                "usage": asdict(candidate.usage),
                "healthy": candidate.healthy,
                "cordoned": candidate.cordoned,
                "draining": candidate.draining,
                "eligible": (
                    candidate.healthy
                    and not candidate.cordoned
                    and not candidate.draining
                ),
                "capacity_violations": list(hard_violations),
                "headroom_violations": list(headroom),
                "degraded_reasons": list(candidate.degraded_reasons),
            }
        )
    return JSONResponse(
        content={
            "scheduler": {
                "strategy": "capacity_aware",
                "allow_degraded": False,
                "reserved_headroom": True,
            },
            "nodes": nodes,
            "summary": {
                "total_nodes": len(nodes),
                "healthy_nodes": sum(1 for node in nodes if node["healthy"]),
                "eligible_nodes": sum(1 for node in nodes if node["eligible"]),
                "cordoned_nodes": sum(1 for node in nodes if node["cordoned"]),
                "draining_nodes": sum(1 for node in nodes if node["draining"]),
                "unhealthy_nodes": sum(1 for node in nodes if not node["healthy"]),
            },
        }
    )


def _load_capacity_metrics(
    request: Request,
    *,
    site_id: str | None,
    node_id: str | None,
    camera_id: str | None,
    window_seconds: float,
) -> tuple[dict[str, Any], bool, MetricsAggregationCache]:
    config_obj, _config_state = _get_config_state(request)
    registry = _get_node_registry(request)
    coordinator = _get_ownership_coordinator(request)
    try:
        normalized_window = float(window_seconds)
        cache = _get_metrics_cache(request)
        lookup = cache.get_or_compute(
            (
                "capacity_metrics",
                site_id,
                node_id,
                camera_id,
                normalized_window,
            ),
            lambda: collect_capacity_metrics(
                config_obj,
                node_registry=registry,
                ownership_coordinator=coordinator,
                site_id=site_id,
                node_id=node_id,
                camera_id=camera_id,
                window_seconds=window_seconds,
            ),
        )
    except UnknownCapacityScopeError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except CapacityMetricsError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    payload = lookup.value
    if not isinstance(payload, dict):
        payload = {}
    return payload, lookup.hit, cache


def _capacity_cache_headers(
    cache: MetricsAggregationCache, hit: bool
) -> dict[str, str]:
    return {
        "X-Metrics-Cache": "hit" if hit else "miss",
        "X-Metrics-Cache-TTL": str(int(cache.ttl_seconds)),
    }


@router.get(
    "/capacity/metrics",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_capacity_metrics(
    request: Request,
    site_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    window_seconds: float = DEFAULT_METRICS_WINDOW_SECONDS,
):
    """Return aggregated event, storage, retention, vector, and runtime metrics."""
    cached, hit, cache = _load_capacity_metrics(
        request,
        site_id=site_id,
        node_id=node_id,
        camera_id=camera_id,
        window_seconds=window_seconds,
    )
    payload = dict(cached)
    payload["cache_hit"] = hit
    payload["cache"] = {"hit": hit, "ttl_seconds": cache.ttl_seconds}
    return JSONResponse(
        content=payload,
        headers=_capacity_cache_headers(cache, hit),
    )


@router.get(
    "/capacity/summary",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_capacity_summary(
    request: Request,
    site_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    window_seconds: float = DEFAULT_METRICS_WINDOW_SECONDS,
):
    """Return the scoped capacity and retention view with active alerts."""
    cached, hit, cache = _load_capacity_metrics(
        request,
        site_id=site_id,
        node_id=node_id,
        camera_id=camera_id,
        window_seconds=window_seconds,
    )
    payload = dict(cached)
    payload["view"] = "capacity-retention"
    payload["cache_hit"] = hit
    payload["cache"] = {"hit": hit, "ttl_seconds": cache.ttl_seconds}
    return JSONResponse(
        content=payload,
        headers=_capacity_cache_headers(cache, hit),
    )


@router.get(
    "/capacity/alerts",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_capacity_alerts(
    request: Request,
    site_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    window_seconds: float = DEFAULT_METRICS_WINDOW_SECONDS,
):
    """Return queryable capacity and retention alerts for the requested scope."""
    cached, hit, cache = _load_capacity_metrics(
        request,
        site_id=site_id,
        node_id=node_id,
        camera_id=camera_id,
        window_seconds=window_seconds,
    )
    alerts = cached.get("alerts", [])
    if not isinstance(alerts, list):
        alerts = []
    alert_count = len(alerts)
    payload = {
        "filters": cached.get("filters", {}),
        "generated_at": cached.get("generated_at"),
        "alerts": alerts,
        "alert_count": alert_count,
        "count": alert_count,
        "total": alert_count,
        "alerts_by_severity": cached.get("alerts_by_severity", {}),
        "cache_hit": hit,
        "cache": {"hit": hit, "ttl_seconds": cache.ttl_seconds},
    }
    return JSONResponse(
        content=payload,
        headers=_capacity_cache_headers(cache, hit),
    )


@router.get(
    "/capacity",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_capacity_status(request: Request, site: str | None = None):
    """Return per-node and per-site capacity usage against budgets."""
    config_obj, _config_state = _get_config_state(request)
    registry = _get_node_registry(request)
    coordinator = _get_ownership_coordinator(request)
    try:
        usages = coordinator.node_usages()
        candidates = build_node_candidates(
            config_obj,
            usages=usages,
            node_registry=registry,
        )
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    demand = _zero_capacity_demand()
    if site is not None:
        candidates = [
            candidate for candidate in candidates if candidate.site_id == site
        ]
    nodes: list[dict[str, Any]] = []
    for candidate in candidates:
        hard_violations = capacity_violations(
            candidate.capacity, candidate.usage, demand
        )
        headroom = headroom_violations(candidate.capacity, candidate.usage, demand)
        nodes.append(
            {
                "node_id": candidate.node_id,
                "site_id": candidate.site_id,
                "capacity": asdict(candidate.capacity),
                "usage": asdict(candidate.usage),
                "hard_violations": list(hard_violations),
                "headroom_violations": list(headroom),
                "within_capacity": not hard_violations,
                "has_headroom": not headroom,
            }
        )
    site_ids = (
        [site]
        if site is not None
        else sorted(
            {
                *config_obj.sites,
                *(
                    candidate.site_id
                    for candidate in candidates
                    if candidate.site_id is not None
                ),
            }
        )
    )
    sites = [
        _site_capacity_payload(config_obj, site_id, candidates) for site_id in site_ids
    ]
    total_usage = NodeUsage(
        cameras=sum(candidate.usage.cameras for candidate in candidates),
        event_rate=sum(candidate.usage.event_rate for candidate in candidates),
        embedding_rate=sum(candidate.usage.embedding_rate for candidate in candidates),
        storage_bytes=sum(candidate.usage.storage_bytes for candidate in candidates),
        accelerator_slots=sum(
            candidate.usage.accelerator_slots for candidate in candidates
        ),
    )
    return JSONResponse(
        content={
            "nodes": nodes,
            "sites": sites,
            "total_usage": asdict(total_usage),
            "within_capacity": all(node["within_capacity"] for node in nodes),
            "has_headroom": all(node["has_headroom"] for node in nodes),
        }
    )


@router.post("/ingest/batch", dependencies=[Depends(require_role(["admin"]))])
def ingest_edge_batch(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    node_id = payload.get("node_id")
    items = payload.get("items")
    batch_id = payload.get("batch_id")
    if not isinstance(node_id, str) or not isinstance(items, list):
        return JSONResponse(
            content={
                "success": False,
                "message": "node_id and items are required",
            },
            status_code=400,
        )
    if batch_id is not None and not isinstance(batch_id, str):
        return JSONResponse(
            content={"success": False, "message": "batch_id must be a string"},
            status_code=400,
        )
    try:
        result = _get_batch_ingestor(request).ingest_batch(
            node_id,
            items,
            batch_id=batch_id,
        )
    except InvalidIngestError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except IngestError:
        logger.exception("Failed to ingest edge event batch")
        return JSONResponse(
            content={"success": False, "message": "Failed to ingest edge batch"},
            status_code=503,
        )
    return JSONResponse(content=result.to_dict())


@router.get(
    "/retention/policies",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_retention_policies(
    request: Request,
    site_id: str | None = None,
    camera_id: str | None = None,
):
    """Return effective per-camera retention policies by asset category."""
    config_obj, _config_state = _get_config_state(request)
    if site_id is not None and site_id not in config_obj.sites:
        return JSONResponse(
            content={"success": False, "message": f"Unknown site: {site_id}"},
            status_code=404,
        )
    if camera_id is not None and camera_id not in config_obj.cameras:
        return JSONResponse(
            content={"success": False, "message": f"Unknown camera: {camera_id}"},
            status_code=404,
        )
    resolver = ConfigPolicyResolver(config_obj)
    selected_cameras = (
        [camera_id]
        if camera_id is not None
        else sorted(
            candidate
            for candidate, camera_config in config_obj.cameras.items()
            if site_id is None or camera_config.site == site_id
        )
    )
    cameras: list[dict[str, Any]] = []
    try:
        for selected in selected_cameras:
            base = resolver.retention_days(selected)
            assets = resolver.retention_assets(selected)
            difference_hint = resolver.retention_media_metadata_hint(selected)
            camera_config = config_obj.cameras[selected]
            cameras.append(
                {
                    "camera_id": selected,
                    "site_id": camera_config.site,
                    "retention_days": base.value,
                    "retention_source": base.source,
                    "assets": {
                        category: {
                            "days": resolved.value,
                            "source": resolved.source,
                        }
                        for category, resolved in assets.items()
                    },
                    "media_metadata_difference": difference_hint is not None,
                    "media_metadata_retention_hint": difference_hint,
                }
            )
    except PolicyError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    return JSONResponse(
        content={
            "template": config_obj.retention_policy.template.value,
            "default_retention_days": config_obj.retention_policy.resolved_days(),
            "categories": [
                "recordings",
                "event_clips",
                "event_metadata",
                "thumbnails",
                "semantic_vectors",
            ],
            "cameras": cameras,
            "count": len(cameras),
        }
    )


@router.post("/media/index", dependencies=[Depends(require_role(["admin"]))])
def index_media_location(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Persist center metadata for media stored on an edge node."""
    try:
        location = MediaLocation(
            media_id=payload.get("media_id"),
            event_id=payload.get("event_id", ""),
            camera_id=payload.get("camera_id"),
            kind=payload.get("kind"),
            node_id=payload.get("node_id"),
            uri=payload.get("uri", ""),
            available=payload.get("available", True),
            unavailable_reason=payload.get("unavailable_reason"),
            expires_at=payload.get("expires_at"),
        )
        locator = _get_media_locator(request)
        locator.put(location)
        stored = locator.get(location.media_id)
    except InvalidMediaIndexError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaIndexClosedError:
        return JSONResponse(
            content={"success": False, "message": "Media index is closed"},
            status_code=503,
        )
    except MediaIndexError:
        logger.exception("Failed to index media location")
        return JSONResponse(
            content={"success": False, "message": "Failed to index media location"},
            status_code=503,
        )
    return JSONResponse(
        content={"location": None if stored is None else stored.to_dict()}
    )


@router.get("/media/index", dependencies=[Depends(require_role(["admin"]))])
def list_media_locations(
    request: Request,
    event_id: str | None = None,
    node_id: str | None = None,
    camera_id: str | None = None,
    kind: str | None = None,
    available: bool | None = None,
):
    """List indexed media metadata without contacting edge nodes."""
    try:
        locations = _get_media_locator(request).list_locations(
            event_id=event_id,
            node_id=node_id,
            camera_id=camera_id,
            kind=kind,
            available=available,
        )
    except InvalidMediaIndexError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaIndexClosedError:
        return JSONResponse(
            content={"success": False, "message": "Media index is closed"},
            status_code=503,
        )
    except MediaIndexError:
        logger.exception("Failed to list media locations")
        return JSONResponse(
            content={"success": False, "message": "Failed to list media locations"},
            status_code=503,
        )
    locator = _get_media_locator(request)
    config_obj, _config_state = _get_config_state(request)
    retention_resolver = ConfigPolicyResolver(config_obj)
    items: list[dict[str, Any]] = []
    hints: list[str] = []
    expired_count = 0
    for location in locations:
        status = locator.describe_location(location)
        item = {**location.to_dict(), **status}
        items.append(item)
        if status["expired"]:
            expired_count += 1
        if location.camera_id in config_obj.cameras:
            try:
                hint = retention_resolver.retention_media_metadata_hint(
                    location.camera_id
                )
            except PolicyError:
                hint = None
            if hint is not None and hint not in hints:
                hints.append(hint)
    return JSONResponse(
        content={
            "locations": items,
            "count": len(items),
            "expired_count": expired_count,
            "retention_hint": " ".join(hints) if hints else None,
        }
    )


@router.post("/media/availability", dependencies=[Depends(require_role(["admin"]))])
def update_media_availability(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Update availability status for one indexed media item."""
    media_id = payload.get("media_id")
    available = payload.get("available")
    reason = payload.get("reason")
    if not isinstance(media_id, str) or not isinstance(available, bool):
        return JSONResponse(
            content={
                "success": False,
                "message": "media_id and available are required",
            },
            status_code=400,
        )
    if reason is not None and not isinstance(reason, str):
        return JSONResponse(
            content={"success": False, "message": "reason must be a string"},
            status_code=400,
        )
    locator = _get_media_locator(request)
    try:
        locator.update_availability(media_id, available=available, reason=reason)
        location = locator.get(media_id)
    except InvalidMediaIndexError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaNotFoundError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=404,
        )
    except MediaIndexClosedError:
        return JSONResponse(
            content={"success": False, "message": "Media index is closed"},
            status_code=503,
        )
    except MediaIndexError:
        logger.exception("Failed to update media availability")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to update media availability",
            },
            status_code=503,
        )
    return JSONResponse(
        content={"location": None if location is None else location.to_dict()}
    )


@router.post(
    "/media/nodes/{node_id}/availability",
    dependencies=[Depends(require_role(["admin"]))],
)
def update_media_node_availability(
    request: Request,
    node_id: str,
    payload: dict[str, Any] = Body(...),
):
    """Update reachability state for an edge media node."""
    available = payload.get("available")
    reason = payload.get("reason")
    if not isinstance(available, bool):
        return JSONResponse(
            content={"success": False, "message": "available is required"},
            status_code=400,
        )
    if reason is not None and not isinstance(reason, str):
        return JSONResponse(
            content={"success": False, "message": "reason must be a string"},
            status_code=400,
        )
    locator = _get_media_locator(request)
    try:
        locator.set_node_availability(node_id, available=available, reason=reason)
        node_available, node_reason = locator.node_availability(node_id)
    except InvalidMediaIndexError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaIndexClosedError:
        return JSONResponse(
            content={"success": False, "message": "Media index is closed"},
            status_code=503,
        )
    except MediaIndexError:
        logger.exception("Failed to update media node availability")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to update media node availability",
            },
            status_code=503,
        )
    return JSONResponse(
        content={
            "node_id": node_id,
            "available": node_available,
            "reason": node_reason,
        }
    )


@router.get(
    "/media/playback/{media_id:path}",
    dependencies=[Depends(allow_any_authenticated())],
)
def query_media_playback(
    request: Request,
    media_id: str,
    ttl_seconds: float = 300.0,
    current_user: dict[str, Any] = Depends(get_current_user),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Return a short-lived playback grant for authorized media."""
    subject = current_user.get("username") if isinstance(current_user, dict) else None
    policy = CameraAccessPolicy(allowed_cameras)
    locator = _get_media_locator(request)
    try:
        decision = locator.query_playback(
            media_id,
            subject if isinstance(subject, str) else None,
            policy,
            ttl_seconds=ttl_seconds,
        )
    except InvalidMediaIndexError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaIndexClosedError:
        return JSONResponse(
            content={"success": False, "message": "Media index is closed"},
            status_code=503,
        )
    except MediaLocatorError as err:
        return JSONResponse(
            content={"success": False, "message": str(err)},
            status_code=400,
        )
    except MediaIndexError:
        logger.exception("Failed to query media playback")
        return JSONResponse(
            content={"success": False, "message": "Failed to query media playback"},
            status_code=503,
        )
    status_code = {
        "authorized": 200,
        "forbidden": 403,
        "not_found": 404,
        "unavailable": 410,
    }.get(decision.status, 500)
    return JSONResponse(content=decision.to_dict(), status_code=status_code)


@router.get(
    "/migrations/interruptions",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def list_camera_interruptions(
    request: Request,
    camera_id: str | None = None,
    unresolved_only: bool = False,
):
    """List recorded camera interruptions and reassignment advisories."""
    try:
        interruptions = _get_ownership_coordinator(request).list_interruptions(
            camera_id=camera_id,
            unresolved_only=unresolved_only,
        )
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except OwnershipError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(
        content={
            "interruptions": [item.to_dict() for item in interruptions],
            "count": len(interruptions),
        }
    )


@router.post(
    "/migrations/reassign",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def reassign_cameras(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
):
    """Reallocate interrupted cameras whose lease grace period has elapsed."""
    target_node_id = _optional_target_node_id(payload)
    coordinator = _get_ownership_coordinator(request)
    try:
        coordinator.check_node_failures()
        results = coordinator.reassign_expired_cameras(target_node_id=target_node_id)
        unresolved = coordinator.list_interruptions(unresolved_only=True)
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except OwnershipError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    return JSONResponse(
        content={
            "results": [result.to_dict() for result in results],
            "count": len(results),
            "reassigned": sum(1 for result in results if result.migrated),
            "unresolved_interruptions": [item.to_dict() for item in unresolved],
        }
    )


@router.get(
    "/migrations",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def list_camera_migrations(
    request: Request,
    camera_id: str | None = None,
    from_node_id: str | None = None,
    to_node_id: str | None = None,
    outcome: str | None = None,
    limit: int | None = None,
):
    """List camera migration attempts with optional filters."""
    if limit is not None and limit < 1:
        raise HTTPException(status_code=400, detail="limit must be at least 1")
    outcome_filter: MigrationOutcome | None = None
    if outcome is not None:
        try:
            outcome_filter = MigrationOutcome(outcome)
        except ValueError as err:
            raise HTTPException(
                status_code=400, detail=f"Unknown migration outcome: {outcome}"
            ) from err
    try:
        migrations = _get_ownership_coordinator(request).list_migrations(
            camera_id=camera_id
        )
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except OwnershipError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    if from_node_id is not None:
        migrations = [item for item in migrations if item.from_node_id == from_node_id]
    if to_node_id is not None:
        migrations = [item for item in migrations if item.to_node_id == to_node_id]
    if outcome_filter is not None:
        migrations = [item for item in migrations if item.outcome is outcome_filter]
    total = len(migrations)
    if limit is not None:
        migrations = migrations[:limit]
    return JSONResponse(
        content={
            "migrations": [item.to_dict() for item in migrations],
            "count": len(migrations),
            "total": total,
        }
    )


@router.get(
    "/migrations/{camera_id}",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def get_camera_migrations(request: Request, camera_id: str):
    """Return migration history for one camera."""
    try:
        migrations = _get_ownership_coordinator(request).list_migrations(
            camera_id=camera_id
        )
    except InvalidOwnershipError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except OwnershipError as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    if not migrations:
        raise HTTPException(
            status_code=404, detail=f"No migrations found for camera: {camera_id}"
        )
    return JSONResponse(
        content={
            "camera_id": camera_id,
            "migrations": [item.to_dict() for item in migrations],
            "count": len(migrations),
        }
    )


@router.post(
    "/migrations",
    tags=[Tags.scale],
    dependencies=[Depends(require_role(["admin"]))],
)
def migrate_camera_operation(
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """Manually migrate one camera to a capacity-eligible target node."""
    camera_id = payload.get("camera_id")
    target_node_id = _optional_target_node_id(payload)
    try:
        result = _get_ownership_coordinator(request).migrate_camera(
            camera_id,  # type: ignore[arg-type]
            target_node_id=target_node_id,
        )
    except (InvalidOwnershipError, InvalidNodeRegistrationError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except NodeNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except (OwnershipError, NodeRegistryError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    if result.reason == "camera_not_found":
        raise HTTPException(
            status_code=404, detail=f"Camera has no active lease: {camera_id}"
        )
    return JSONResponse(content=result.to_dict())


def _drop_ffmpeg_args(ffmpeg: dict[str, Any]) -> None:
    for key in ("global_args", "input_args", "output_args"):
        ffmpeg.pop(key, None)


def _redact_go2rtc_credentials(go2rtc: dict[str, Any]) -> None:
    """Redact go2rtc secrets outside of stream URLs, in place."""
    for section in ("rtsp", "api", "mqtt"):
        if isinstance(go2rtc.get(section), dict):
            redact_credential(go2rtc[section], "username")
            redact_credential(go2rtc[section], "password")

    if isinstance(go2rtc.get("ngrok"), dict):
        redact_credential(go2rtc["ngrok"], "command")

    if isinstance(go2rtc.get("homekit"), dict):
        for accessory in go2rtc["homekit"].values():
            if isinstance(accessory, dict):
                for key in ("pin", "device_private", "pairings"):
                    redact_credential(accessory, key)

    # publish destinations carry stream keys in the URL path
    if isinstance(go2rtc.get("publish"), dict):
        for name in list(go2rtc["publish"]):
            redact_credential(go2rtc["publish"], name)

    # Xiaomi account tokens grant access to the camera list and stream keys
    if isinstance(go2rtc.get("xiaomi"), dict):
        for account_id in list(go2rtc["xiaomi"]):
            redact_credential(go2rtc["xiaomi"], account_id)


@router.get("/profiles", dependencies=[Depends(allow_any_authenticated())])
def get_profiles(request: Request):
    """List all available profiles and the currently active profile."""
    profile_manager = request.app.profile_manager
    return JSONResponse(content=profile_manager.get_profile_info())


@router.get("/profile/active", dependencies=[Depends(allow_any_authenticated())])
def get_active_profile(request: Request):
    """Get the currently active profile."""
    config_obj: FrigateConfig = request.app.frigate_config
    return JSONResponse(content={"active_profile": config_obj.active_profile})


@router.get("/ffmpeg/presets", dependencies=[Depends(allow_any_authenticated())])
def ffmpeg_presets():
    """Return available ffmpeg preset keys for config UI usage."""
    machine = platform.machine().lower()
    is_arm64 = machine in ("aarch64", "arm64", "armv8", "armv7l")

    if is_arm64:
        hwaccel_presets = [
            "preset-rpi-64-h264",
            "preset-rpi-64-h265",
            "preset-apple-silicon-h264",
            "preset-apple-silicon-h265",
            "preset-jetson-h264",
            "preset-jetson-h265",
            "preset-rkmpp",
            "preset-vaapi",
        ]
    else:
        hwaccel_presets = [
            "preset-vaapi",
            "preset-intel-qsv-h264",
            "preset-intel-qsv-h265",
            "preset-nvidia",
        ]

    input_presets = [
        "preset-http-jpeg-generic",
        "preset-http-mjpeg-generic",
        "preset-http-reolink",
        "preset-rtmp-generic",
        "preset-rtsp-generic",
        "preset-rtsp-restream",
        "preset-rtsp-restream-low-latency",
        "preset-rtsp-udp",
        "preset-rtsp-blue-iris",
    ]
    record_output_presets = [
        "preset-record-generic",
        "preset-record-generic-audio-copy",
        "preset-record-generic-audio-aac",
        "preset-record-mjpeg",
        "preset-record-jpeg",
        "preset-record-ubiquiti",
    ]

    return JSONResponse(
        content={
            "hwaccel_args": hwaccel_presets,
            "input_args": input_presets,
            "output_args": {
                "record": record_output_presets,
                "detect": [],
            },
        }
    )


@router.get("/config/raw_paths", dependencies=[Depends(require_role(["admin"]))])
def config_raw_paths(request: Request):
    """Admin-only endpoint that returns camera paths and go2rtc streams without credential masking."""
    config_obj: FrigateConfig = request.app.frigate_config

    raw_paths = {"cameras": {}, "go2rtc": {"streams": {}}}

    # Extract raw camera ffmpeg input paths
    for camera_name, camera in config_obj.cameras.items():
        raw_paths["cameras"][camera_name] = {
            "ffmpeg": {
                "inputs": [
                    {"path": input.path, "roles": input.roles}
                    for input in camera.ffmpeg.inputs
                ]
            }
        }

    # Extract raw go2rtc stream URLs
    go2rtc_config = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc_config.get("streams", {}).items():
        if stream is None:
            continue
        raw_paths["go2rtc"]["streams"][stream_name] = stream

    return JSONResponse(content=raw_paths)


def _brand_stream_names(request: Request) -> tuple[str, ...]:
    """Return the go2rtc stream names that belong to brand cameras."""
    store = getattr(request.app.state, "brand_camera_state_store", None)

    if store is None:
        store = BrandCameraStateStore()
        request.app.state.brand_camera_state_store = store

    return store.stream_names()


@router.get("/config/raw", dependencies=[Depends(require_role(["admin"]))])
def config_raw(request: Request):
    config_file = find_config_file()

    if not os.path.isfile(config_file):
        return JSONResponse(
            content=({"success": False, "message": "Could not find file"}),
            status_code=404,
        )

    with open(config_file) as f:
        raw_config = f.read()

    try:
        raw_config = redact_channel_credentials_yaml(raw_config)
        raw_config = redact_brand_camera_credentials_yaml(raw_config)
        # a provider resolved stream source embeds the account credentials, so
        # an export of the config must not show it in clear text
        raw_config = redact_brand_stream_sources_yaml(
            raw_config, _brand_stream_names(request)
        )
    except ruamel.yaml.YAMLError:
        return JSONResponse(
            content=({"success": False, "message": "Could not parse file"}),
            status_code=400,
        )

    return JSONResponse(content=raw_config, media_type="text/plain", status_code=200)


def _go2rtc_config(raw_config: str) -> tuple[dict[str, Any], Any]:
    """Load the go2rtc section and environment_vars with the same loader Frigate
    and go2rtc startup use.

    Raises ruamel.yaml.YAMLError when the config cannot be parsed.
    """
    loaded = ruamel.yaml.YAML().load(raw_config)
    if not isinstance(loaded, dict):
        return {}, None

    go2rtc = loaded.get("go2rtc")
    return go2rtc if isinstance(go2rtc, dict) else {}, loaded.get("environment_vars")


def _restricted_go2rtc_response(
    old_raw_config: str, new_raw_config: str
) -> JSONResponse | None:
    """Reject config changes that add restricted go2rtc sources or options.

    The same sources are rejected by PUT /go2rtc/streams, and go2rtc would
    otherwise load them from the saved config on the next restart.
    """
    try:
        new_go2rtc, new_env_vars = _go2rtc_config(new_raw_config)
    except ruamel.yaml.YAMLError:
        logger.warning("Rejected config change that could not be parsed")
        return JSONResponse(
            content={"success": False, "message": "Unable to parse config"},
            status_code=400,
        )

    try:
        old_go2rtc, _ = _go2rtc_config(old_raw_config)
    except ruamel.yaml.YAMLError:
        # with no readable saved config, every source is treated as new
        old_go2rtc = {}

    issues = find_restricted_go2rtc_stream_changes(
        old_go2rtc.get("streams"), new_go2rtc.get("streams"), new_env_vars
    )
    exec_keys = find_restricted_go2rtc_exec_changes(old_go2rtc, new_go2rtc)
    if not issues and not exec_keys:
        return None

    messages = []
    if exec_keys:
        messages.append(f"Restricted go2rtc option: {', '.join(exec_keys)}")
    for issue, label in (
        (Go2rtcStreamIssue.restricted, "Restricted go2rtc stream source in"),
        (Go2rtcStreamIssue.unknown_variable, "Unknown variable in go2rtc stream"),
        (
            Go2rtcStreamIssue.invalid_placeholder,
            "Invalid variable placeholder in go2rtc stream",
        ),
        (Go2rtcStreamIssue.invalid_name, "Invalid go2rtc stream name"),
    ):
        names = [name for name, found in issues.items() if found == issue]
        if names:
            messages.append(f"{label}: {', '.join(names)}")

    logger.warning("Rejected config change: %s", "; ".join(messages))
    return JSONResponse(
        content={"success": False, "message": "; ".join(messages)},
        status_code=400,
    )


@router.post("/config/save", dependencies=[Depends(require_role(["admin"]))])
def config_save(
    request: Request, save_option: str, body: Any = Body(media_type="text/plain")
):
    new_config = body.decode()
    if not new_config:
        return JSONResponse(
            content=(
                {"success": False, "message": "Config with body param is required"}
            ),
            status_code=400,
        )

    config_file = find_config_file()

    try:
        with open(config_file) as f:
            old_raw_config = f.read()
    except OSError:
        old_raw_config = ""

    # a redacted channel credential is replaced with the saved value, so an
    # untouched credential keeps its real value and the config validates
    try:
        new_config, restore_error = restore_masked_channel_credentials(
            new_config, old_raw_config
        )

        if restore_error is None:
            new_config, restore_error = restore_masked_brand_camera_credentials(
                new_config, old_raw_config
            )

        if restore_error is None:
            new_config, restore_error = restore_masked_brand_stream_sources(
                new_config, old_raw_config, _brand_stream_names(request)
            )
    except ruamel.yaml.YAMLError:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Your configuration is invalid.\nSee the official documentation at docs.frigate.video.",
                }
            ),
            status_code=400,
        )

    if restore_error is not None:
        return JSONResponse(
            content={"success": False, "message": restore_error},
            status_code=400,
        )

    # Validate the config schema
    try:
        # Use ruamel to parse and preserve line numbers
        yaml_config = ruamel.yaml.YAML()
        yaml_config.preserve_quotes = True
        full_config = yaml_config.load(StringIO(new_config))

        FrigateConfig.parse_yaml(new_config)

    except ValidationError as e:
        error_message = []

        for error in e.errors():
            error_path = error["loc"]
            current = full_config
            line_number = "Unknown"
            last_line_number = "Unknown"

            try:
                for i, part in enumerate(error_path):
                    key = int(part) if part.isdigit() else part

                    if isinstance(current, ruamel.yaml.comments.CommentedMap):
                        current = current[key]
                    elif isinstance(current, list):
                        current = current[key]

                    if hasattr(current, "lc"):
                        last_line_number = current.lc.line

                    if i == len(error_path) - 1:
                        if hasattr(current, "lc"):
                            line_number = current.lc.line
                        else:
                            line_number = last_line_number

            except Exception:
                line_number = "Unable to determine"

            error_message.append(
                f"Line {line_number}: {' -> '.join(map(str, error_path))} - {error.get('msg', error.get('type', 'Unknown'))}"
            )

        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Your configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n"
                    + "\n".join(error_message),
                }
            ),
            status_code=400,
        )

    except Exception:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"\nYour configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n{escape(str(traceback.format_exc()))}",
                }
            ),
            status_code=400,
        )

    restricted_response = _restricted_go2rtc_response(old_raw_config, new_config)
    if restricted_response is not None:
        return restricted_response

    # Save the config to file
    try:
        with open(config_file, "w") as f:
            f.write(new_config)
            f.close()
    except Exception:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Could not write config file, be sure that myVision has write permission on the config file.",
                }
            ),
            status_code=400,
        )

    if save_option == "restart":
        try:
            restart_frigate()
        except Exception as e:
            logging.error(f"Error restarting Frigate: {e}")
            return JSONResponse(
                content=(
                    {
                        "success": True,
                        "message": "Config successfully saved, unable to restart myVision",
                    }
                ),
                status_code=200,
            )

        return JSONResponse(
            content=(
                {
                    "success": True,
                    "message": "Config successfully saved, restarting (this can take up to one minute)...",
                }
            ),
            status_code=200,
        )
    else:
        return JSONResponse(
            content=({"success": True, "message": "Config successfully saved."}),
            status_code=200,
        )


def _restore_masked_camera_paths(
    config_data: dict, saved: dict, shown_env_vars: dict[str, str]
) -> str | None:
    """Substitute incoming masked camera paths with the saved ones.

    The /config response masks ffmpeg input credentials, so the settings UI
    sends the masked path back when sibling fields (e.g. hwaccel_args) are
    edited. Each masked path is matched to the saved input that masks to the
    same value, with roles breaking a tie, so deleting or reordering inputs
    keeps each path's own credentials. Saved paths resolve with
    `shown_env_vars`, the block the running config and /config used. The saved
    path is restored as written, keeping any {FRIGATE_*} placeholder. Mutates
    `config_data` in place and returns an error message when a masked path has
    no single match.
    """
    cameras = config_data.get("cameras")
    if not isinstance(cameras, dict):
        return None

    saved_cameras = saved.get("cameras")
    if not isinstance(saved_cameras, dict):
        saved_cameras = {}

    for camera_name, camera_data in cameras.items():
        if not isinstance(camera_data, dict):
            continue
        inputs = camera_data.get("ffmpeg", {}).get("inputs")
        if not isinstance(inputs, list):
            continue

        saved_camera = saved_cameras.get(camera_name)
        saved_ffmpeg = (
            saved_camera.get("ffmpeg") if isinstance(saved_camera, dict) else None
        )
        saved_inputs = [
            inp
            for inp in (
                saved_ffmpeg.get("inputs") if isinstance(saved_ffmpeg, dict) else None
            )
            or []
            if isinstance(inp, dict) and isinstance(inp.get("path"), str)
        ]

        for index, input_obj in enumerate(inputs):
            if not isinstance(input_obj, dict):
                continue
            path = input_obj.get("path")
            if not isinstance(path, str) or not is_masked_camera_path(path):
                continue
            with candidate_env_vars(shown_env_vars):
                candidates = [
                    inp
                    for inp in saved_inputs
                    if clean_camera_user_pass(_resolve_frigate_vars(inp["path"]))
                    == path
                ]
            if len({inp["path"] for inp in candidates}) > 1:
                candidates = [
                    inp
                    for inp in candidates
                    if inp.get("roles") == input_obj.get("roles")
                ]
            real_paths = {inp["path"] for inp in candidates}
            if len(real_paths) != 1:
                return (
                    f"Input {index} of camera {camera_name} has masked credentials "
                    "that could not be matched; resend it with real credentials"
                )
            input_obj["path"] = real_paths.pop()

    return None


def _resolve_frigate_vars(value: str) -> str:
    """Resolve {FRIGATE_*} placeholders the way /config shows them."""
    try:
        return substitute_frigate_vars(value)
    except ValueError:
        return value


def _saved_config_from_memory(config: FrigateConfig) -> dict[str, Any]:
    """Shape the in-memory camera inputs like the saved YAML."""
    return {
        "cameras": {
            name: {
                "ffmpeg": {
                    "inputs": [
                        {"path": inp.path, "roles": [role.value for role in inp.roles]}
                        for inp in camera.ffmpeg.inputs
                    ]
                }
            }
            for name, camera in config.cameras.items()
        },
    }


def _config_data_to_updates(
    config_data: dict, saved: dict[str, Any], running: FrigateConfig
) -> tuple[dict[str, Any], str | None]:
    """Flatten a /config/set payload after restoring masked credentials.

    `saved` is the config the masked values were taken from. Returns the flat
    updates, or an error message when a masked value can't be restored.
    """
    error = _restore_masked_camera_paths(config_data, saved, running.environment_vars)
    if error:
        return {}, error

    updates = flatten_config_data(config_data)
    # Convert None values to empty strings for deletion (e.g., when deleting masks)
    updates = {k: ("" if v is None else v) for k, v in updates.items()}
    # Drop sentinel-valued fields so untouched credential placeholders don't
    # clobber the saved YAML value.
    updates = {k: v for k, v in updates.items() if v != REDACTED_CREDENTIAL_SENTINEL}

    error = _find_masked_update(updates)
    if error:
        return {}, error

    return updates, None


def _holds_masked_value(value: Any) -> bool:
    if isinstance(value, str):
        return REDACTED_CREDENTIAL_SENTINEL in value or is_masked_camera_path(value)
    if isinstance(value, dict):
        return any(_holds_masked_value(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_masked_value(v) for v in value)
    return False


def _find_masked_update(updates: dict[str, Any]) -> str | None:
    """Return an error naming the first update that still holds a masked value.

    Runs after the restores so a masked path or redaction sentinel that could
    not be restored is never written over the real credential.
    """
    for key, value in updates.items():
        if _holds_masked_value(value):
            return (
                f"{key} contains masked or saved credentials; "
                "resend it with real values"
            )
    return None


def _config_set_in_memory(request: Request, body: AppConfigSetBody) -> JSONResponse:
    """Apply config changes in-memory only, without writing to YAML.

    Used for temporary config changes like debug replay camera tuning.
    Updates the in-memory Pydantic config and publishes ZMQ updates,
    bypassing YAML parsing entirely.
    """
    try:
        updates = {}
        if body.config_data:
            updates, error = _config_data_to_updates(
                body.config_data,
                _saved_config_from_memory(request.app.frigate_config),
                request.app.frigate_config,
            )
            if error:
                return JSONResponse(
                    content={"success": False, "message": error}, status_code=400
                )

        if not updates:
            return JSONResponse(
                content={"success": False, "message": "No configuration data provided"},
                status_code=400,
            )

        config: FrigateConfig = request.app.frigate_config

        # Group flat key paths into nested per-camera, per-section dicts
        grouped: dict[str, dict[str, dict]] = {}
        for key_path, value in updates.items():
            parts = key_path.split(".")
            if len(parts) < 3 or parts[0] != "cameras":
                continue

            cam, section = parts[1], parts[2]
            grouped.setdefault(cam, {}).setdefault(section, {})

            # Build nested dict from remaining path (e.g. "filters.person.threshold")
            target = grouped[cam][section]
            for part in parts[3:-1]:
                target = target.setdefault(part, {})
            if len(parts) > 3:
                target[parts[-1]] = value
            elif isinstance(value, dict):
                grouped[cam][section] = deep_merge(
                    grouped[cam][section], value, override=True
                )
            else:
                grouped[cam][section] = value

        # Apply each section update
        for cam_name, sections in grouped.items():
            camera_config = config.cameras.get(cam_name)
            if not camera_config:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Camera '{cam_name}' not found",
                    },
                    status_code=400,
                )

            # an unresolvable scene would crash the threads that look up the model
            detect_update = sections.get("detect")
            if isinstance(detect_update, dict) and "scene" in detect_update:
                try:
                    config._resolve_camera_model(cam_name, detect_update["scene"])
                except (TypeError, ValueError):
                    return JSONResponse(
                        content={"success": False, "message": "Invalid detect scene"},
                        status_code=400,
                    )

            for section_name, update in sections.items():
                err = apply_section_update(camera_config, section_name, update)
                if err is not None:
                    return JSONResponse(
                        content={"success": False, "message": err},
                        status_code=400,
                    )

            # the model is resolved again from the scene when the replay
            # camera is recycled by the refresh below
            if "detect" in sections and cam_name.startswith(REPLAY_CAMERA_PREFIX):
                config.drop_camera_model(cam_name)

        # Publish ZMQ updates so processing threads pick up changes
        if body.update_topic and body.update_topic.startswith("config/cameras/"):
            _, _, camera, field = body.update_topic.split("/")
            settings = getattr(config.cameras.get(camera, None), field, None)

            if settings is not None:
                request.app.config_publisher.publish_update(
                    CameraConfigUpdateTopic(CameraConfigUpdateEnum[field], camera),
                    settings,
                )

                # detect resize also republishes motion + objects so other
                # processes pick up the rebuilt masks, and fires refresh so
                # the camera maintainer recycles the camera process to pick
                # up the new ffmpeg cmd / SHM sizing
                if field == "detect":
                    cam_cfg = config.cameras.get(camera)
                    if cam_cfg is not None:
                        if cam_cfg.motion is not None:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.motion, camera
                                ),
                                cam_cfg.motion,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.objects, camera
                            ),
                            cam_cfg.objects,
                        )
                        if cam_cfg.zones:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.zones, camera
                                ),
                                cam_cfg.zones,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.refresh, camera
                            ),
                            cam_cfg,
                        )

        update_config_state(request.app, config)

        return JSONResponse(
            content={"success": True, "message": "Config applied in-memory"},
            status_code=200,
        )
    except Exception as e:
        logger.error(f"Error applying config in-memory: {e}")
        return JSONResponse(
            content={"success": False, "message": "Error applying config"},
            status_code=500,
        )


def _config_path_exists(data: Any, key_path: str) -> bool:
    """Return whether a dotted config path is present in parsed yaml."""
    for key in split_config_key_path(key_path):
        if not isinstance(data, dict) or key not in data:
            return False

        data = data[key]

    return True


@router.put("/config/set", dependencies=[Depends(require_role(["admin"]))])
def config_set(request: Request, body: AppConfigSetBody):
    from myVision.api.config_write import apply_config_set

    return apply_config_set(request, body)


@router.get("/vainfo", dependencies=[Depends(allow_any_authenticated())])
def vainfo():
    # Use LibvaGpuSelector to pick an appropriate libva device (if available)
    selected_gpu = ""
    try:
        selected_gpu = _gpu_selector.get_gpu_arg(FFMPEG_HWACCEL_VAAPI, 0) or ""
    except Exception:
        selected_gpu = ""

    # If selected_gpu is empty, pass None to vainfo_hwaccel to run plain `vainfo`.
    vainfo = vainfo_hwaccel(device_name=selected_gpu or None)
    return JSONResponse(
        content={
            "return_code": vainfo.returncode,
            "stderr": (
                vainfo.stderr.decode("unicode_escape").strip()
                if vainfo.returncode != 0
                else ""
            ),
            "stdout": (
                vainfo.stdout.decode("unicode_escape").strip()
                if vainfo.returncode == 0
                else ""
            ),
        }
    )


@router.get("/nvinfo", dependencies=[Depends(allow_any_authenticated())])
def nvinfo():
    return JSONResponse(content=get_nvidia_driver_info())


@router.get(
    "/logs/{service}",
    tags=[Tags.logs],
    dependencies=[Depends(require_role(["admin"]))],
)
async def logs(
    service: str = Path(json_schema_extra={"enum": ["myVision", "nginx", "go2rtc"]}),
    download: str | None = None,
    stream: bool | None = False,
    start: int | None = 0,
    end: int | None = None,
):
    """Get logs for the requested service (myVision/nginx/go2rtc)"""

    def download_logs(service_location: str):
        try:
            file = open(service_location)
            contents = file.read()
            file.close()
            return JSONResponse(jsonable_encoder(contents))
        except FileNotFoundError as e:
            logger.error(e)
            return JSONResponse(
                content={"success": False, "message": "Could not find log file"},
                status_code=500,
            )

    async def stream_logs(file_path: str):
        """Asynchronously stream log lines."""
        buffer = ""
        try:
            async with aiofiles.open(file_path) as file:
                await file.seek(0, 2)
                while True:
                    line = await file.readline()
                    if line:
                        buffer += line
                        # Process logs only when there are enough lines in the buffer
                        if "\n" in buffer:
                            _, processed_lines = process_logs(buffer, service)
                            buffer = ""
                            for processed_line in processed_lines:
                                yield f"{processed_line}\n"
                    else:
                        await asyncio.sleep(0.1)
        except FileNotFoundError:
            yield "Log file not found.\n"

    log_locations = {
        "myVision": "/dev/shm/logs/frigate/current",
        "go2rtc": "/dev/shm/logs/go2rtc/current",
        "nginx": "/dev/shm/logs/nginx/current",
    }
    service_location = log_locations.get(service)

    if not service_location:
        return JSONResponse(
            content={"success": False, "message": "Not a valid service"},
            status_code=404,
        )

    if download:
        return download_logs(service_location)

    if stream:
        return StreamingResponse(stream_logs(service_location), media_type="text/plain")

    # For full logs initially
    try:
        async with aiofiles.open(service_location) as file:
            contents = await file.read()

        total_lines, log_lines = process_logs(contents, service, start, end)
        return JSONResponse(
            content={"totalLines": total_lines, "lines": log_lines},
            status_code=200,
        )
    except FileNotFoundError as e:
        logger.error(e)
        return JSONResponse(
            content={"success": False, "message": "Could not find log file"},
            status_code=500,
        )


@router.post("/restart", dependencies=[Depends(require_role(["admin"]))])
def restart():
    try:
        restart_frigate()
    except Exception as e:
        logging.error(f"Error restarting Frigate: {e}")
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Unable to restart myVision.",
                }
            ),
            status_code=500,
        )

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": "Restarting (this can take up to one minute)...",
            }
        ),
        status_code=200,
    )


def _media_sync_edge_broker(request: Request) -> Any | None:
    """Return the edge command broker only while the control plane is active."""
    state = request.app.state
    if getattr(state, "running_deployment_mode", None) != "control-plane":
        return None
    broker = getattr(request.app, "edge_command_broker", None)
    if broker is None:
        return None
    if not callable(getattr(broker, "online_nodes", None)):
        return None
    if not callable(getattr(broker, "send_and_wait", None)):
        return None
    return broker


@router.post(
    "/media/sync",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Start media sync job",
    description="""Start an asynchronous media sync job for the selected media types.

    By default the job only finds and optionally removes orphaned media files. Set
    `reset=true` to permanently delete all selected media files and their database
    references, skipping orphan detection and the 50% safety threshold. Reset mode
    requires `dry_run`, `force`, and `verbose` to be explicitly false; any true
    value returns 422. Recordings and review records are deleted even while active,
    and recording reset clears `Event.has_clip` while keeping event rows. The
    `events` type deletes all event rows, Browse history, timelines, tracked target
    hits, event snapshots, thumbnails, plate crops, and embeddings. The
    `face_attempts` type deletes only recent recognition attempt images and keeps
    registered faces and training images. Only exports still in progress are
    skipped.

    Returns 202 with job details when queued, 409 if a job is already running, or
    422 when reset mode is combined with an incompatible option.""",
    responses={
        202: {
            "description": "Media sync job queued",
            "content": {
                "application/json": {
                    "example": {
                        "job": {
                            "job_type": "media_sync",
                            "status": "queued",
                            "id": "a1b2c3d4e5f6",
                        }
                    }
                }
            },
        },
        409: {
            "description": "A media sync job is already running",
            "content": {
                "application/json": {
                    "example": {
                        "error": "A media sync job is already running",
                        "current_job_id": "a1b2c3d4e5f6",
                    }
                }
            },
        },
    },
)
def sync_media(request: Request, body: MediaSyncBody = Body(...)):
    """Start an async media sync or reset job.

    Syncs specified media types: event snapshots, event thumbnails, review thumbnails,
    previews, exports, and/or recordings. Job runs in background; use /media/sync/current
    or /media/sync/status/{job_id} to check status. Reset mode permanently deletes the
    selected media files and their database references instead of only orphaned files.
    Active recordings and review records are deleted too, and recording reset clears
    event clip references. Reset also supports deleting event records and recent face
    recognition attempts. Only in-progress exports are skipped.

    Args:
        body: MediaSyncBody with dry_run, reset, and media_types fields.
              media_types can include: 'all', 'event_snapshots', 'event_thumbnails',
              'review_thumbnails', 'previews', 'exports', 'recordings', 'events',
              'face_attempts'.

    Returns:
        202 Accepted with job_id, 409 Conflict if a job is already running, or 422
        when reset is combined with dry_run, force, or verbose.
    """
    job_id = start_media_sync_job(
        dry_run=body.dry_run,
        media_types=body.media_types,
        force=body.force,
        verbose=body.verbose,
        reset=body.reset,
        broadcast=getattr(request.app, "dispatcher", None) is not None,
        edge_command_broker=_media_sync_edge_broker(request),
    )

    if job_id is None:
        # A job is already running
        current = get_current_media_sync_job()
        return JSONResponse(
            content={
                "error": "A media sync job is already running",
                "current_job_id": current.id if current else None,
            },
            status_code=409,
        )

    return JSONResponse(
        content={
            "job": {
                "job_type": "media_sync",
                "status": JobStatusTypesEnum.queued,
                "id": job_id,
            }
        },
        status_code=202,
    )


@router.get(
    "/media/sync/current",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get current media sync job",
    description="""Retrieve the current running media sync job, if any. Returns the job details
    or null when no job is active.""",
)
def get_media_sync_current():
    """Get the current running media sync job, if any."""
    job = get_current_media_sync_job()

    if job is None:
        return JSONResponse(content={"job": None}, status_code=200)

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get(
    "/media/sync/status/{job_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get media sync job status",
    description="""Get status and results for the specified media sync job id. Returns 200 with
    job details including results, or 404 if the job is not found.""",
)
def get_media_sync_status(job_id: str):
    """Get the status of a specific media sync job."""
    job = get_media_sync_job_by_id(job_id)

    if job is None:
        return JSONResponse(
            content={"error": "Job not found"},
            status_code=404,
        )

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get("/labels", dependencies=[Depends(allow_any_authenticated())])
def get_labels(
    camera: str = "",
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        if camera:
            if camera not in allowed_cameras:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Access denied to camera '{camera}'",
                    },
                    status_code=403,
                )
            events = Event.select(Event.label).where(Event.camera == camera).distinct()
        else:
            events = (
                Event.select(Event.label)
                .where(Event.camera << allowed_cameras)
                .distinct()
            )
    except Exception as e:
        logger.error(e)
        return JSONResponse(
            content=({"success": False, "message": "Failed to get labels"}),
            status_code=404,
        )

    labels = sorted([e.label for e in events])
    return JSONResponse(content=labels)


@router.get("/sub_labels", dependencies=[Depends(allow_any_authenticated())])
def get_sub_labels(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        events = (
            Event.select(Event.sub_label)
            .where(Event.camera << allowed_cameras)
            .distinct()
        )
    except Exception:
        return JSONResponse(
            content=({"success": False, "message": "Failed to get sub_labels"}),
            status_code=404,
        )

    sub_labels = [e.sub_label for e in events]

    if None in sub_labels:
        sub_labels.remove(None)

    if split_joined:
        original_labels = sub_labels.copy()

        for label in original_labels:
            if "," in label:
                sub_labels.remove(label)
                parts = label.split(",")

                for part in parts:
                    if part.strip() not in sub_labels:
                        sub_labels.append(part.strip())

    sub_labels.sort()
    return JSONResponse(content=sub_labels)


@router.get(
    "/categorized_object_names",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get known object names by object type",
    description="""Returns the sub labels and attributes this install can attach,
    grouped by object type. Unlike /sub_labels, which reflects what has already been
    detected, this reads the config and model files, so it covers recognized face
    names, named license plates, custom object classification categories, and the
    detector attributes of tracked objects.""",
)
def categorized_object_names(
    request: Request,
    object_type: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    return JSONResponse(
        content=get_categorized_object_names(
            request.app.frigate_config, allowed_cameras, object_type
        )
    )


@router.get("/audio_labels", dependencies=[Depends(allow_any_authenticated())])
def get_audio_labels(request: Request):
    labels = load_labels("/audio-labelmap.txt", prefill=521)

    # configured overrides group several audio classes under one label, and the
    # detector merges them over the defaults at runtime. Offer them here too, or
    # a grouped label could never be picked in the UI.
    config: FrigateConfig = request.app.frigate_config
    labels.update(config.audio.labelmap)

    for camera in config.cameras.values():
        labels.update(camera.audio.labelmap)

    return JSONResponse(content=labels)


@router.get("/plus/models", dependencies=[Depends(allow_any_authenticated())])
def plusModels(request: Request, filterByCurrentModelDetector: bool = False):
    if not request.app.frigate_config.plus_api.is_active():
        return JSONResponse(
            content=({"success": False, "message": "myVision+ is not enabled"}),
            status_code=400,
        )

    try:
        models: dict[Any, Any] = request.app.frigate_config.plus_api.get_models()
    except PlusRateLimitError as err:
        return plus_rate_limited_response(err)

    if not models["list"]:
        return JSONResponse(
            content=({"success": False, "message": "No models found"}),
            status_code=400,
        )

    modelList = models["list"]

    config: FrigateConfig = request.app.frigate_config
    primary_model = config.primary_model

    # current model type
    modelType = primary_model.model_type

    # current detectorType for comparing to supportedDetectors
    detectorType = config.devices_for_model(primary_model)[0].detector

    validModels = []

    for model in sorted(
        filter(
            lambda m: (
                not filterByCurrentModelDetector
                or (detectorType in m["supportedDetectors"] and modelType in m["type"])
            ),
            modelList,
        ),
        key=(lambda m: m["trainDate"]),
        reverse=True,
    ):
        validModels.append(model)

    return JSONResponse(content=validModels)


@router.post("/plus/validate", dependencies=[Depends(require_role(["admin"]))])
async def validate_plus_key(request: Request):
    """Validate the configured Frigate+ API key with the Frigate+ server."""
    plus_api = request.app.frigate_config.plus_api
    status = await plus_api.validate_key()
    content: dict[str, Any] = {
        "success": status == PlusKeyStatus.valid,
        "status": status.value,
    }

    if status == PlusKeyStatus.rate_limited:
        content["retry_after"] = plus_api.rate_limit_remaining()

    return JSONResponse(content=content)


@router.get(
    "/recognized_license_plates", dependencies=[Depends(allow_any_authenticated())]
)
def get_recognized_license_plates(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        query = (
            Event.select(
                SQL("json_extract(data, '$.recognized_license_plate') AS plate")
            )
            .where(
                (SQL("json_extract(data, '$.recognized_license_plate') IS NOT NULL"))
                & (Event.camera << allowed_cameras)
            )
            .distinct()
        )
        recognized_license_plates = [row[0] for row in query.tuples()]
    except Exception:
        return JSONResponse(
            content=(
                {"success": False, "message": "Failed to get recognized license plates"}
            ),
            status_code=404,
        )

    if split_joined:
        original_recognized_license_plates = recognized_license_plates.copy()
        for recognized_license_plate in original_recognized_license_plates:
            if recognized_license_plate and "," in recognized_license_plate:
                recognized_license_plates.remove(recognized_license_plate)
                parts = recognized_license_plate.split(",")
                for part in parts:
                    if part.strip() not in recognized_license_plates:
                        recognized_license_plates.append(part.strip())

    recognized_license_plates = list(set(recognized_license_plates))
    recognized_license_plates.sort()
    return JSONResponse(content=recognized_license_plates)


@router.get("/timeline", dependencies=[Depends(allow_any_authenticated())])
def timeline(
    camera: str = "all",
    limit: int = 100,
    source_id: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    clauses = []

    selected_columns = [
        Timeline.timestamp,
        Timeline.camera,
        Timeline.source,
        Timeline.source_id,
        Timeline.class_type,
        Timeline.data,
    ]

    if camera != "all":
        clauses.append(Timeline.camera == camera)

    if source_id:
        source_ids = [sid.strip() for sid in source_id.split(",")]
        if len(source_ids) == 1:
            clauses.append(Timeline.source_id == source_ids[0])
        else:
            clauses.append(Timeline.source_id.in_(source_ids))

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(*selected_columns)
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.asc())
        .limit(limit)
        .dicts()
    )

    return JSONResponse(content=[t for t in timeline])


@router.get("/timeline/hourly", dependencies=[Depends(allow_any_authenticated())])
def hourly_timeline(
    params: AppTimelineHourlyQueryParameters = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Get hourly summary for timeline."""
    cameras = params.cameras
    labels = params.labels
    before = params.before
    after = params.after
    limit = params.limit
    tz_name = params.timezone

    _, minute_modifier, _ = get_tz_modifiers(tz_name)
    minute_offset = int(minute_modifier.split(" ")[0])

    clauses = []

    if cameras != "all":
        camera_list = cameras.split(",")
        clauses.append(Timeline.camera << camera_list)

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if labels != "all":
        label_list = labels.split(",")
        clauses.append(Timeline.data["label"] << label_list)

    if before:
        clauses.append(Timeline.timestamp < before)

    if after:
        clauses.append(Timeline.timestamp > after)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(
            Timeline.camera,
            Timeline.timestamp,
            Timeline.data,
            Timeline.class_type,
            Timeline.source_id,
            Timeline.source,
        )
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.desc())
        .limit(limit)
        .dicts()
        .iterator()
    )

    count = 0
    start = 0
    end = 0
    hours: dict[str, list[dict[str, Any]]] = {}

    for t in timeline:
        if count == 0:
            start = t["timestamp"]
        else:
            end = t["timestamp"]

        count += 1

        hour = (
            datetime.fromtimestamp(t["timestamp"]).replace(
                minute=0, second=0, microsecond=0
            )
            + timedelta(
                minutes=minute_offset,
            )
        ).timestamp()
        if hour not in hours:
            hours[hour] = [t]
        else:
            hours[hour].insert(0, t)

    return JSONResponse(
        content={
            "start": start,
            "end": end,
            "count": count,
            "hours": hours,
        }
    )
