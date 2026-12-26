"""Chat and LLM tool calling APIs."""

import asyncio
import base64
import json
import logging
import operator
import os
import time
import uuid
from datetime import UTC, datetime
from functools import reduce
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from peewee import DoesNotExist, fn

from myVision.api import chat_harness
from myVision.api.agent_permissions import AlwaysAllowPolicy
from myVision.api.auth import (
    allow_any_authenticated,
    get_allowed_cameras_for_filter,
    require_camera_access,
)
from myVision.api.chat_util import (
    chunk_content,
    distance_to_score,
    format_local_time,
    fuse_scores,
    hydrate_event,
    parse_iso_to_timestamp,
)
from myVision.api.config_write import apply_config_set
from myVision.api.defs.query.events_query_parameters import EventsQueryParams
from myVision.api.defs.request.app_body import AppConfigSetBody
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.response.chat_response import (
    ChatCompletionResponse,
    ChatMessageResponse,
    ChatNotice,
    ToolCall,
    ToolCallInvocation,
)
from myVision.api.defs.tags import Tags
from myVision.api.event import _build_attribute_filter_clause, events
from myVision.api.export import _build_export_job, _validate_export_source
from myVision.chat.attachments import (
    AttachmentNotFoundError,
    load_attachment_content,
    store_pending_attachment,
)
from myVision.chat.persistence import append_messages as _append_messages
from myVision.chat.persistence import chat_atomic as _chat_atomic
from myVision.chat.persistence import (
    conversation_for_user as _conversation_for_user_persisted,
)
from myVision.chat.persistence import iso as _iso
from myVision.chat.persistence import (
    load_conversation_messages as _load_conversation_messages,
)
from myVision.chat.persistence import now as _now
from myVision.chat.persistence import (
    record_approval_decisions as _record_approval_decisions,
)
from myVision.chat.persistence import (
    record_approval_failures as _record_approval_failures,
)
from myVision.chat.persistence import serialize_conversation as _serialize_conversation
from myVision.chat.persistence import serialize_message as _serialize_message
from myVision.chat.persistence import (
    serialize_pending_approval as _serialize_pending_approval,
)
from myVision.chat.persistence import serialize_trace_block as _serialize_trace_block
from myVision.chat.persistence import (
    store_pending_approvals as _store_pending_approvals,
)
from myVision.chat.persistence import stored_message_to_wire as _stored_message_to_wire
from myVision.chat.persistence import stored_run_id as _stored_run_id
from myVision.chat.persistence import tail_message_id as _tail_message_id
from myVision.chat.schemas import (
    AlwaysAllowRequest,
    ConversationCreateRequest,
    ConversationRenameRequest,
    ToolExecuteRequest,
    VLMMonitorRequest,
)
from myVision.chat.streaming import (
    TOOL_REJECTED_RESULT,
    execute_pending_tools,
)
from myVision.chat.streaming import always_allowed_tools as _always_allowed_tools_impl
from myVision.chat.streaming import finish_tool_blocks as _finish_tool_blocks
from myVision.chat.streaming import (
    pending_tool_calls_from_tail as _pending_tool_calls_from_tail,
)
from myVision.chat.streaming import rejection_message as _rejection_message
from myVision.chat.streaming import start_tool_blocks as _start_tool_blocks
from myVision.chat.streaming import (
    tool_calls_awaiting_approval as _tool_calls_awaiting_approval,
)
from myVision.chat.streaming import tool_error_text as _tool_error_text
from myVision.chat.streaming import with_server_ids as _with_server_ids
from myVision.chat.tooling import embeddings_language as _embeddings_language
from myVision.chat.tooling import (
    register_chat_tool_implementations,
    tool_definitions_for_config,
    write_tool_names_for_config,
)
from myVision.chat_attachments.expansion import (
    AttachmentExpansionError,
    expand_attachments_for_model,
    model_supports_vision,
)
from myVision.chat_attachments.lifecycle import (
    delete_attachment_files,
    delete_conversation_attachment_records,
)
from myVision.chat_attachments.media import MediaProcessingError, extract_video_frames
from myVision.chat_attachments.registry import (
    AttachmentBindingError,
    AttachmentError,
    build_user_message_content,
    serialize_attachment,
    validate_attachment_ids,
)
from myVision.chat_attachments.store import AttachmentStorageError
from myVision.config import FrigateConfig
from myVision.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from myVision.frame_privacy.adapters import transform_frame_for_model
from myVision.genai.agent_skill_store import (
    SKILL_DELETE_ARGUMENTS,
    SKILL_WRITE_ARGUMENTS,
    SkillStoreError,
    create_skill,
    delete_skill,
    log_skill_action,
    reject_unsupported_arguments,
    update_skill,
    validate_skill_name,
)
from myVision.genai.agent_skills import user_skills_dir
from myVision.genai.artifacts import (
    artifact_chunk_from_payload,
    artifact_payload_from_result,
    bind_artifacts_to_message,
)
from myVision.genai.camera_tuning import (
    CameraTuningError,
    TrialExistsError,
    build_camera_config_data,
    build_camera_health,
    build_config_patch,
    get_trial_registry,
    read_camera_tunable_value,
    read_camera_tunables,
    validate_camera_changes,
)
from myVision.genai.prompts import (
    build_chat_system_prompt,
    get_attribute_classifications,
)
from myVision.genai.skill_deployment import (
    DEPLOYMENT_ACTIONS,
    DEPLOYMENT_DISABLED_REASON,
    DEPLOYMENT_TOOL_ARGUMENTS,
    DEPLOYMENT_TOOL_NAME,
    cancel_deployment,
    deploy_skill,
    deployment_enabled,
)
from myVision.genai.skill_tools import (
    PROCESS_SKILL_TOOL_PREFIX,
    process_skill_tool_definitions,
    runtime_enabled,
    tools_of,
)
from myVision.genai.tool_registry import (
    get_tool_definitions,
    get_tool_implementation,
    get_tool_implementation_names,
    get_write_tool_names,
    strip_tool_access,
)
from myVision.genai.trace_blocks import (
    TraceBlock,
    TraceRecorder,
    store_trace_blocks,
    trace_delta_chunk,
    trace_end_chunk,
    trace_start_chunk,
)
from myVision.genai.utils import (
    build_assistant_message_for_conversation,
)
from myVision.jobs.export import ExportQueueFullError, start_export_job
from myVision.jobs.vlm_watch import (
    MAX_WATCH_MINUTES,
    VLMWatchJob,
    get_vlm_watch_job,
    start_vlm_watch_job,
    stop_vlm_watch_job,
)
from myVision.models import (
    ChatArtifact,
    ChatAttachment,
    ChatConversation,
    ChatMessage,
    ChatPendingApproval,
    ChatTraceBlock,
    Event,
    Export,
    ExportCase,
)
from myVision.record.export import PlaybackSourceEnum
from myVision.scale.config_policy import (
    is_semantic_search_enabled,
    semantic_search_candidate_limit,
    semantic_search_enabled_cameras,
)
from myVision.scale.semantic_scoring import fusion_weights_from_config
from myVision.util.config import apply_section_update
from myVision.util.file import get_event_thumbnail_bytes, load_event_snapshot_image
from myVision.util.object_names import get_categorized_object_names

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.chat])

__all__ = [
    "TOOL_REJECTED_RESULT",
    "AlwaysAllowRequest",
    "ConversationCreateRequest",
    "ConversationRenameRequest",
    "ToolExecuteRequest",
    "VLMMonitorRequest",
    "_append_messages",
    "_execute_pending_tools",
    "_execute_tool_internal",
    "_iso",
    "_pending_tool_calls_from_tail",
    "_rejection_message",
    "_stored_message_to_wire",
    "_tool_calls_awaiting_approval",
    "_tool_error_text",
    "_with_server_ids",
    "add_always_allow",
    "cancel_vlm_monitor",
    "chat_completion",
    "clear_always_allow",
    "create_conversation",
    "delete_conversation",
    "execute_tool",
    "get_always_allow",
    "get_chat_attachment_content",
    "get_conversation",
    "get_tools",
    "get_vlm_monitor",
    "list_conversations",
    "rename_conversation",
    "router",
    "start_vlm_monitor",
    "upload_chat_attachment",
]


def _request_username(request: Request) -> str:
    """Return the authenticated user the request was made by."""
    username = request.headers.get("remote-user", "")

    if not username:
        raise HTTPException(status_code=401, detail="No authorization headers.")

    return username


def _always_allowed_tools(username: str) -> set[str]:
    """Return the configured always-allowed write tools for a user."""
    return _always_allowed_tools_impl(username, AlwaysAllowPolicy)


def _conversation_for_user(conversation_id: str, username: str) -> ChatConversation:
    """Return the conversation when the user owns it, otherwise raise 404.

    A conversation owned by somebody else is reported the same way as a
    conversation that does not exist, so the endpoints never reveal which
    conversations other users have.
    """
    try:
        return _conversation_for_user_persisted(conversation_id, username)
    except DoesNotExist:
        raise HTTPException(status_code=404, detail="Conversation not found") from None


def _resolve_conversation(
    conversation_id: str | None, username: str
) -> ChatConversation:
    """Return the conversation to continue, creating one when no id is given.

    Args:
        conversation_id: The conversation to continue, or None to start a new one.
        username: The authenticated user, who must own the conversation.

    Returns:
        The conversation row.

    Raises:
        HTTPException: If the conversation does not exist or belongs to another user.
    """
    if conversation_id:
        return _conversation_for_user(conversation_id, username)

    now = _now()
    return ChatConversation.create(
        id=uuid.uuid4().hex,
        user=username,
        title=None,
        frozen_at=now,
        created_at=now,
        updated_at=now,
    )


def _chat_system_message(
    config: FrigateConfig,
    allowed_cameras: list[str],
    semantic_search_enabled: bool,
    attribute_classifications: list[dict[str, Any]],
    frozen_at: datetime,
) -> dict[str, Any]:
    """Return the system message for a conversation.

    The prompt is rebuilt from the timestamp frozen when the conversation was
    created, so the prefix stays byte-identical across turns.
    """
    local_time = frozen_at.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)
    return {
        "role": "system",
        "content": build_chat_system_prompt(
            config=config,
            allowed_cameras=allowed_cameras,
            semantic_search_enabled=semantic_search_enabled,
            attribute_classifications=attribute_classifications,
            now=local_time,
        ),
    }


@router.get(
    "/chat/conversations",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List conversations",
    description="Returns the conversations created by the authenticated user.",
)
def list_conversations(request: Request) -> JSONResponse:
    """List the conversations the authenticated user created."""
    username = _request_username(request)
    conversations = (
        ChatConversation.select()
        .where(ChatConversation.user == username)
        .order_by(ChatConversation.updated_at.desc())
    )
    return JSONResponse(
        content={
            "conversations": [
                _serialize_conversation(conversation) for conversation in conversations
            ]
        }
    )


@router.post(
    "/chat/conversations",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Create a conversation",
    description="Creates an empty conversation owned by the authenticated user.",
)
def create_conversation(
    request: Request,
    body: ConversationCreateRequest | None = Body(default=None),
) -> JSONResponse:
    """Create a conversation owned by the authenticated user."""
    username = _request_username(request)
    now = _now()
    title = ((body.title if body is not None else "") or "").strip() or None
    conversation = ChatConversation.create(
        id=uuid.uuid4().hex,
        user=username,
        title=title,
        frozen_at=now,
        created_at=now,
        updated_at=now,
    )
    return JSONResponse(
        content={"conversation": _serialize_conversation(conversation)},
        status_code=201,
    )


@router.get(
    "/chat/conversations/{conversation_id}",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get a conversation",
    description="Returns a conversation with its messages, trace blocks, pending approvals and artifacts.",
)
def get_conversation(
    request: Request,
    conversation_id: str,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """Return one conversation with everything stored for it."""
    from myVision.api.chat_artifacts import _camera_access, _serialize_artifact
    from myVision.chat_artifacts.lifecycle import purge_expired_for_conversation
    from myVision.chat_artifacts.status import resolve_artifact_status

    username = _request_username(request)
    conversation = _conversation_for_user(conversation_id, username)
    messages = (
        ChatMessage.select()
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.seq)
    )
    trace_blocks = (
        ChatTraceBlock.select()
        .where(ChatTraceBlock.conversation_id == conversation_id)
        .order_by(ChatTraceBlock.seq)
    )
    pending_approvals = (
        ChatPendingApproval.select()
        .where(
            (ChatPendingApproval.conversation_id == conversation_id)
            & (ChatPendingApproval.status == "pending")
        )
        .order_by(ChatPendingApproval.created_at)
    )
    purge_expired_for_conversation(conversation_id)
    artifacts = (
        ChatArtifact.select()
        .where(ChatArtifact.conversation_id == conversation_id)
        .order_by(ChatArtifact.created_at)
    )
    return JSONResponse(
        content={
            "conversation": _serialize_conversation(conversation),
            "messages": [_serialize_message(message) for message in messages],
            "trace_blocks": [_serialize_trace_block(block) for block in trace_blocks],
            "pending_approvals": [
                _serialize_pending_approval(approval) for approval in pending_approvals
            ],
            "artifacts": [
                _serialize_artifact(
                    artifact,
                    resolve_artifact_status(artifact, request.app.frigate_config),
                )
                for artifact in artifacts
                if _camera_access(artifact, allowed_cameras)
            ],
        }
    )


@router.patch(
    "/chat/conversations/{conversation_id}",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Rename a conversation",
    description="Renames a conversation owned by the authenticated user.",
)
def rename_conversation(
    request: Request,
    conversation_id: str,
    body: ConversationRenameRequest = Body(...),
) -> JSONResponse:
    """Rename a conversation owned by the authenticated user."""
    username = _request_username(request)
    conversation = _conversation_for_user(conversation_id, username)
    title = body.title.strip()

    if not title:
        raise HTTPException(status_code=400, detail="Title must not be empty")

    conversation.title = title
    # Renaming must not reorder the list, so updated_at stays as it was.
    conversation.save(only=[ChatConversation.title])
    return JSONResponse(content={"conversation": _serialize_conversation(conversation)})


@router.delete(
    "/chat/conversations/{conversation_id}",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Delete a conversation",
    description="Deletes a conversation with its messages, trace blocks and pending approvals.",
)
def delete_conversation(request: Request, conversation_id: str) -> JSONResponse:
    """Delete a conversation and everything stored for it."""
    username = _request_username(request)
    _conversation_for_user(conversation_id, username)

    with _chat_atomic():
        attachment_ids = delete_conversation_attachment_records(conversation_id)
        ChatMessage.delete().where(
            ChatMessage.conversation_id == conversation_id
        ).execute()
        ChatTraceBlock.delete().where(
            ChatTraceBlock.conversation_id == conversation_id
        ).execute()
        ChatPendingApproval.delete().where(
            ChatPendingApproval.conversation_id == conversation_id
        ).execute()
        ChatConversation.delete().where(
            ChatConversation.id == conversation_id
        ).execute()

    delete_attachment_files(attachment_ids)
    return JSONResponse(content={"success": True, "message": "Conversation deleted"})


@router.post(
    "/chat/attachments",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Upload a chat attachment",
    description="Upload an image or video attachment for a subsequent user message.",
    operation_id="upload_chat_attachment",
    response_class=JSONResponse,
)
async def upload_chat_attachment(
    request: Request,
    file: UploadFile = File(...),
) -> JSONResponse:
    """Store a pending image or video attachment owned by the caller."""
    username = _request_username(request)

    try:
        attachment = await store_pending_attachment(
            username,
            file.filename or "attachment",
            file.content_type,
            file.file,
        )
    except (MediaProcessingError, AttachmentStorageError, AttachmentError) as err:
        return JSONResponse(content={"error": str(err)}, status_code=400)
    finally:
        await file.close()

    return JSONResponse(
        content={"attachment": serialize_attachment(attachment)}, status_code=201
    )


@router.get(
    "/chat/attachments/{attachment_id}/content",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Read chat attachment content",
    description="Returns an uploaded chat attachment inline, or as an attachment with download=1.",
    operation_id="get_chat_attachment_content",
    response_class=FileResponse,
)
async def get_chat_attachment_content(
    request: Request,
    attachment_id: str,
    download: bool = Query(False),
) -> Any:
    """Return one attachment's file to its owner or an admin."""
    username = _request_username(request)
    separator = getattr(request.app.frigate_config.proxy, "separator", ",")
    roles = [
        role.strip()
        for role in request.headers.get("remote-role", "").split(separator)
        if role.strip()
    ]
    is_admin = "admin" in roles

    try:
        attachment, path = await load_attachment_content(
            attachment_id, username, is_admin
        )
    except AttachmentNotFoundError:
        raise HTTPException(status_code=404, detail="Attachment not found") from None

    return FileResponse(
        path,
        media_type=attachment.media_type,
        filename=attachment.name,
        content_disposition_type="attachment" if download else "inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get(
    "/chat/tools",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get available tools",
    description="Returns OpenAI-compatible tool definitions for function calling.",
)
def get_tools(request: Request) -> JSONResponse:
    """Get list of available tools for LLM function calling."""
    return JSONResponse(
        content={"tools": tool_definitions_for_config(request.app.frigate_config)}
    )


def _write_tool_names_for_config(request: Request) -> set[str]:
    """Return the names of the write tools this server offers."""
    return write_tool_names_for_config(request.app.frigate_config)


@router.get(
    "/chat/always-allow",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get always allowed tools",
    description="Returns the write tools this user always allows, which run without asking for approval.",
)
def get_always_allow(request: Request) -> JSONResponse:
    """Return the write tools the user always allows."""
    username = _request_username(request)

    return JSONResponse(content={"tools": sorted(_always_allowed_tools(username))})


@router.post(
    "/chat/always-allow",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Always allow a tool",
    description="Adds a write tool to the tools this user always allows, so it runs without asking for approval.",
)
def add_always_allow(request: Request, body: AlwaysAllowRequest) -> JSONResponse:
    """Add one write tool to the tools the user always allows."""
    username = _request_username(request)

    if body.tool not in _write_tool_names_for_config(request):
        raise HTTPException(
            status_code=400,
            detail=f"{body.tool} is not a tool that changes state",
        )

    policy = AlwaysAllowPolicy()
    policy.allow(username, body.tool)

    return JSONResponse(content={"tools": sorted(policy.allowed_tools(username))})


@router.delete(
    "/chat/always-allow",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Clear always allowed tools",
    description="Removes every tool from the tools this user always allows, so each write tool asks again.",
)
def clear_always_allow(request: Request) -> JSONResponse:
    """Remove every tool from the tools the user always allows."""
    username = _request_username(request)
    policy = AlwaysAllowPolicy()

    for tool in policy.allowed_tools(username):
        policy.revoke(username, tool)

    return JSONResponse(content={"success": True, "tools": []})


def _resolve_zones(
    zones: list[str],
    config: FrigateConfig,
    target_cameras: list[str],
) -> list[str]:
    """Map zone names to their canonical config keys, case-insensitively.

    LLMs frequently echo a user's casing ("Front Yard") instead of the
    configured key ("front_yard"), or fall back to a zone's friendly name
    ("Front Walkway") instead of its ID ("front_walk"). The downstream zone
    filter is a SQLite GLOB over the JSON-encoded zones column, which stores
    config keys and is case-sensitive — so an unnormalized name silently
    returns zero matches. Build a lookup over the relevant cameras' configured
    zones, keyed by both the config key and the friendly name, and substitute
    when we find a match; unknown names pass through so behavior matches what
    the model asked for.
    """
    if not zones:
        return zones

    lookup: dict[str, str] = {}
    for camera_id in target_cameras:
        camera_config = config.cameras.get(camera_id)
        if camera_config is None:
            continue
        for zone_name, zone_config in camera_config.zones.items():
            lookup.setdefault(zone_name.lower(), zone_name)
            lookup.setdefault(
                zone_config.get_formatted_name(zone_name).lower(), zone_name
            )

    return [lookup.get(z.lower(), z) for z in zones]


async def _execute_search_objects(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> JSONResponse:
    """
    Execute the search_objects tool.

    Routes to the semantic path when the LLM supplied a `semantic_query`
    and semantic search is enabled; otherwise delegates to the standard
    events API logic.
    """
    config = request.app.frigate_config
    semantic_query = arguments.get("semantic_query")
    if isinstance(semantic_query, str):
        semantic_query = semantic_query.strip() or None
    else:
        semantic_query = None

    if (
        semantic_query
        and is_semantic_search_enabled(config)
        and semantic_search_enabled_cameras(config, allowed_cameras)
    ):
        return await _execute_search_objects_semantic(
            request, arguments, allowed_cameras, semantic_query
        )

    # Parse after/before as server local time; convert to Unix timestamp
    after = arguments.get("after")
    before = arguments.get("before")

    def _parse_as_local_timestamp(s: str):
        s = s.replace("Z", "").strip()[:19]
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
        return time.mktime(dt.timetuple())

    if after:
        try:
            after = _parse_as_local_timestamp(after)
        except (ValueError, AttributeError, TypeError):
            logger.warning(f"Invalid 'after' timestamp format: {after}")
            after = None

    if before:
        try:
            before = _parse_as_local_timestamp(before)
        except (ValueError, AttributeError, TypeError):
            logger.warning(f"Invalid 'before' timestamp format: {before}")
            before = None

    # Convert zones array to comma-separated string if provided
    zones = arguments.get("zones")
    if isinstance(zones, list):
        camera_arg = arguments.get("camera")
        target_cameras = (
            [camera_arg] if camera_arg and camera_arg != "all" else allowed_cameras
        )
        zones = _resolve_zones(zones, config, target_cameras)
        zones = ",".join(zones)
    elif zones is None:
        zones = "all"

    attribute = arguments.get("attribute")

    # Build query parameters compatible with EventsQueryParams
    query_params = EventsQueryParams(
        cameras=arguments.get("camera", "all"),
        labels=arguments.get("label", "all"),
        sub_labels=arguments.get("sub_label", "all"),  # case-insensitive on the backend
        attributes=attribute if attribute else "all",
        zones=zones,
        zone=zones,
        after=after,
        before=before,
        limit=arguments.get("limit", 25),
    )

    try:
        # Call the events endpoint function directly
        # The events function is synchronous and takes params and allowed_cameras
        response = events(query_params, allowed_cameras)

        # The response is already a JSONResponse with event data
        # Return it as-is for the LLM
        return response
    except Exception as e:
        logger.exception(f"Error executing search_objects: {e}")
        return JSONResponse(
            content={
                "success": False,
                "message": "Error searching objects",
            },
            status_code=500,
        )


async def _execute_search_objects_semantic(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
    semantic_query: str,
) -> JSONResponse:
    """Search objects via fused thumbnail + description embeddings.

    Runs both visual and description vec searches against `semantic_query`,
    intersects the candidates with the structured filters (camera, label,
    sub_label, zones, time window) the LLM supplied, and ranks the survivors
    by fused similarity. Mirrors the candidate-then-filter pattern used by
    find_similar_objects since sqlite-vec's IN filter is unreliable.
    """

    config = request.app.frigate_config
    context = request.app.embeddings
    if context is None:
        logger.warning(
            "semantic_query supplied but embeddings context is unavailable; "
            "returning empty results."
        )
        return JSONResponse(content=[])

    after = parse_iso_to_timestamp(arguments.get("after"))
    before = parse_iso_to_timestamp(arguments.get("before"))

    camera_arg = arguments.get("camera")
    enabled_allowed_cameras = semantic_search_enabled_cameras(config, allowed_cameras)
    if camera_arg and camera_arg != "all":
        if camera_arg not in allowed_cameras:
            return JSONResponse(content=[])
        cameras = [camera_arg]
    else:
        cameras = list(enabled_allowed_cameras)

    cameras = semantic_search_enabled_cameras(config, cameras)
    if not cameras:
        return JSONResponse(content=[])

    label = arguments.get("label")
    sub_label = arguments.get("sub_label")
    attribute = arguments.get("attribute")

    zones = arguments.get("zones")
    if isinstance(zones, list) and zones:
        zones = _resolve_zones(zones, config, cameras)
    else:
        zones = None

    limit = int(arguments.get("limit", 25))
    limit = max(1, min(limit, 100))
    candidate_limit = semantic_search_candidate_limit(config)
    fusion_weights = fusion_weights_from_config(config)
    requested_modalities = ["thumbnail", "description"]

    visual_distances: dict[str, float] = {}
    description_distances: dict[str, float] = {}
    try:
        rows = await asyncio.to_thread(
            context.search_thumbnail,
            semantic_query,
            candidate_limit=candidate_limit,
        )
        visual_distances = {row[0]: row[1] for row in rows}
    except Exception:
        logger.exception(
            "search_thumbnail failed for semantic_query: %s", semantic_query
        )

    try:
        rows = await asyncio.to_thread(
            context.search_description,
            semantic_query,
            candidate_limit=candidate_limit,
        )
        description_distances = {row[0]: row[1] for row in rows}
    except Exception:
        logger.exception(
            "search_description failed for semantic_query: %s", semantic_query
        )

    vec_ids = set(visual_distances) | set(description_distances)
    if not vec_ids:
        return JSONResponse(content=[])

    clauses = [Event.id.in_(list(vec_ids)), Event.camera.in_(cameras)]
    if after is not None:
        clauses.append(Event.start_time >= after)
    if before is not None:
        clauses.append(Event.start_time <= before)
    if label:
        clauses.append(Event.label == label)
    if sub_label:
        # case-insensitive match to mirror events() behavior
        clauses.append(fn.LOWER(Event.sub_label.cast("text")) == sub_label.lower())
    if attribute:
        attribute_clause = _build_attribute_filter_clause(attribute)
        if attribute_clause is not None:
            clauses.append(attribute_clause)
    if zones:
        zone_clauses = [Event.zones.cast("text") % f'*"{zone}"*' for zone in zones]
        clauses.append(reduce(operator.or_, zone_clauses))

    eligible = {e.id: e for e in Event.select().where(reduce(operator.and_, clauses))}

    scored: list[tuple[str, float, list[str], list[str]]] = []
    for eid in eligible:
        v_score = (
            distance_to_score(visual_distances[eid], context.thumb_stats)
            if eid in visual_distances
            else None
        )
        d_score = (
            distance_to_score(description_distances[eid], context.desc_stats)
            if eid in description_distances
            else None
        )
        fused = fuse_scores(v_score, d_score, weights=fusion_weights)
        if fused is None:
            continue
        sources = [
            modality
            for modality, available in (
                ("thumbnail", eid in visual_distances),
                ("description", eid in description_distances),
            )
            if available
        ]
        missing = [
            modality for modality in requested_modalities if modality not in sources
        ]
        scored.append((eid, fused, sources, missing))

    scored.sort(key=lambda item: item[1], reverse=True)
    scored = scored[:limit]

    results = [
        hydrate_event(
            eligible[eid],
            score=score,
            sources=sources,
            missing_modalities=missing,
            fusion_version=fusion_weights.version,
        )
        for eid, score, sources, missing in scored
    ]
    return JSONResponse(content=results)


async def _execute_find_similar_objects(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Execute the find_similar_objects tool.

    Returns a plain dict (not JSONResponse) so the chat loop can embed it
    directly in tool-result messages.
    """
    # 1. Semantic search enabled?
    config = request.app.frigate_config
    if not is_semantic_search_enabled(config):
        return {
            "error": "semantic_search_disabled",
            "message": (
                "Semantic search must be enabled to find similar objects. "
                "Enable it in the myVision config under semantic_search."
            ),
        }

    context = request.app.embeddings
    if context is None:
        return {
            "error": "semantic_search_disabled",
            "message": "Embeddings context is not available.",
        }

    # 2. Anchor lookup.
    event_id = arguments.get("event_id")
    if not event_id:
        return {"error": "missing_event_id", "message": "event_id is required."}

    try:
        anchor = Event.get(Event.id == event_id)
    except Event.DoesNotExist:
        return {
            "error": "anchor_not_found",
            "message": f"Could not find event {event_id}.",
        }

    # 3. Parse params.
    if not is_semantic_search_enabled(config, anchor.camera):
        return {
            "error": "semantic_search_disabled",
            "message": (
                "Semantic search is disabled for the anchor event's camera scope."
            ),
        }

    enabled_allowed_cameras = semantic_search_enabled_cameras(config, allowed_cameras)
    after = parse_iso_to_timestamp(arguments.get("after"))
    before = parse_iso_to_timestamp(arguments.get("before"))

    cameras = arguments.get("cameras")
    if cameras:
        # Respect RBAC and effective semantic search scope.
        cameras = [c for c in cameras if c in enabled_allowed_cameras]
    else:
        cameras = list(enabled_allowed_cameras) if allowed_cameras else None

    if cameras == []:
        return {
            "anchor": hydrate_event(anchor),
            "results": [],
            "similarity_mode": arguments.get("similarity_mode", "fused"),
            "candidate_truncated": False,
        }

    labels = arguments.get("labels") or [anchor.label]
    sub_labels = arguments.get("sub_labels")
    zones = arguments.get("zones")

    if zones:
        zones = _resolve_zones(
            zones, request.app.frigate_config, cameras or list(allowed_cameras)
        )

    similarity_mode = arguments.get("similarity_mode", "fused")
    if similarity_mode not in ("visual", "semantic", "fused"):
        similarity_mode = "fused"

    min_score = arguments.get("min_score")
    limit = int(arguments.get("limit", 10))
    limit = max(1, min(limit, 50))
    candidate_limit = semantic_search_candidate_limit(config)
    fusion_weights = fusion_weights_from_config(config)
    requested_modalities = {
        "visual": ["thumbnail"],
        "semantic": ["description"],
        "fused": ["thumbnail", "description"],
    }[similarity_mode]

    # 4. Run similarity searches. We deliberately do NOT pass event_ids into
    # the vec queries — the IN filter on sqlite-vec is broken in the installed
    # version (see myVision/embeddings/__init__.py). Mirror the pattern used by
    # myVision/api/event.py events_search: fetch top-k globally, then intersect
    # with the structured filters via Peewee.
    visual_distances: dict[str, float] = {}
    description_distances: dict[str, float] = {}

    try:
        if similarity_mode in ("visual", "fused"):
            rows = await asyncio.to_thread(
                context.search_thumbnail,
                anchor,
                candidate_limit=candidate_limit,
            )
            visual_distances = {row[0]: row[1] for row in rows}

        if similarity_mode in ("semantic", "fused"):
            query_text = (
                (anchor.data or {}).get("description")
                or anchor.sub_label
                or anchor.label
            )
            rows = await asyncio.to_thread(
                context.search_description,
                query_text,
                candidate_limit=candidate_limit,
            )
            description_distances = {row[0]: row[1] for row in rows}
    except Exception:
        logger.exception("Similarity search failed")
        return {
            "error": "similarity_search_failed",
            "message": "Failed to run similarity search.",
        }

    vec_ids = set(visual_distances) | set(description_distances)
    vec_ids.discard(anchor.id)
    candidate_truncated = (
        len(visual_distances) >= candidate_limit
        or len(description_distances) >= candidate_limit
    )

    if not vec_ids:
        return {
            "anchor": hydrate_event(anchor),
            "results": [],
            "similarity_mode": similarity_mode,
            "candidate_truncated": candidate_truncated,
        }

    # 5. Apply structured filters, intersected with vec hits.
    clauses = [Event.id.in_(list(vec_ids))]
    if after is not None:
        clauses.append(Event.start_time >= after)
    if before is not None:
        clauses.append(Event.start_time <= before)
    if cameras:
        clauses.append(Event.camera.in_(cameras))
    if labels:
        clauses.append(Event.label.in_(labels))
    if sub_labels:
        clauses.append(Event.sub_label.in_(sub_labels))
    if zones:
        # Mirror the pattern used by myVision/api/event.py for JSON-array zone match.
        zone_clauses = [Event.zones.cast("text") % f'*"{zone}"*' for zone in zones]
        clauses.append(reduce(operator.or_, zone_clauses))

    eligible = {e.id: e for e in Event.select().where(reduce(operator.and_, clauses))}

    # 6. Fuse and rank.
    scored: list[tuple[str, float, list[str], list[str]]] = []
    for eid in eligible:
        v_score = (
            distance_to_score(visual_distances[eid], context.thumb_stats)
            if eid in visual_distances
            else None
        )
        d_score = (
            distance_to_score(description_distances[eid], context.desc_stats)
            if eid in description_distances
            else None
        )
        fused = fuse_scores(v_score, d_score, weights=fusion_weights)
        if fused is None:
            continue
        if min_score is not None and fused < min_score:
            continue
        sources = [
            modality
            for modality, available in (
                ("thumbnail", eid in visual_distances),
                ("description", eid in description_distances),
            )
            if available
        ]
        missing = [
            modality for modality in requested_modalities if modality not in sources
        ]
        scored.append((eid, fused, sources, missing))

    scored.sort(key=lambda item: item[1], reverse=True)
    scored = scored[:limit]

    results = [
        hydrate_event(
            eligible[eid],
            score=score,
            sources=sources,
            missing_modalities=missing,
            fusion_version=fusion_weights.version,
        )
        for eid, score, sources, missing in scored
    ]

    return {
        "anchor": hydrate_event(anchor),
        "results": results,
        "similarity_mode": similarity_mode,
        "candidate_truncated": candidate_truncated,
        "fusion_version": fusion_weights.version,
    }


@router.post(
    "/chat/execute",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Execute a tool",
    description="Execute a tool function call from an LLM.",
)
async def execute_tool(
    request: Request,
    body: ToolExecuteRequest = Body(...),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """
    Execute a tool function call.

    This endpoint receives tool calls from LLMs and executes the corresponding
    Frigate operations, returning results in a format the LLM can understand.
    """
    tool_name = body.tool_name
    arguments = body.arguments

    logger.debug(f"Executing tool: {tool_name} with arguments: {arguments}")

    if tool_name == "search_objects":
        return await _execute_search_objects(request, arguments, allowed_cameras)

    if tool_name == "get_categorized_object_names":
        return JSONResponse(
            content=_execute_get_categorized_object_names(request, allowed_cameras)
        )

    if tool_name == "find_similar_objects":
        result = await _execute_find_similar_objects(
            request, arguments, allowed_cameras
        )
        status_code = 200 if "error" not in result else 400
        return JSONResponse(content=result, status_code=status_code)

    if tool_name == "set_camera_state":
        result = await _execute_set_camera_state(request, arguments)
        return JSONResponse(
            content=result, status_code=200 if result.get("success") else 400
        )

    return JSONResponse(
        content={
            "success": False,
            "message": f"Unknown tool: {tool_name}",
            "tool": tool_name,
        },
        status_code=400,
    )


async def _execute_get_live_context(
    request: Request,
    camera: str,
    allowed_cameras: list[str],
) -> dict[str, Any]:
    # Reject wildcards explicitly so models retry with a real camera name
    # instead of silently fanning out across every camera.
    if camera in ("*", "all"):
        return {
            "error": (
                "get_live_context requires a single camera name; wildcards "
                "are not supported. Call this tool once per camera."
            ),
            "available_cameras": allowed_cameras,
        }

    if camera not in allowed_cameras:
        return {
            "error": f"Camera '{camera}' not found or access denied",
            "available_cameras": allowed_cameras,
        }

    if camera not in request.app.frigate_config.cameras:
        return {
            "error": f"Camera '{camera}' not found",
        }

    try:
        frame_processor = request.app.detected_frames_processor
        camera_state = frame_processor.get_camera_state(camera)

        if camera_state is None:
            return {
                "error": f"Camera '{camera}' state not available",
            }

        tracked_objects_dict = {}
        with camera_state.current_frame_lock:
            tracked_objects = camera_state.tracked_objects.copy()
            frame_time = camera_state.current_frame_time

        for obj_id, tracked_obj in tracked_objects.items():
            obj_dict = tracked_obj.to_dict()
            if obj_dict.get("frame_time") == frame_time:
                tracked_objects_dict[obj_id] = {
                    "label": obj_dict.get("label"),
                    "zones": obj_dict.get("current_zones", []),
                    "sub_label": obj_dict.get("sub_label"),
                    "stationary": obj_dict.get("stationary", False),
                }

        result: dict[str, Any] = {
            "camera": camera,
            "timestamp": frame_time,
            "detections": list(tracked_objects_dict.values()),
        }

        # Grab live frame when the chat model supports vision
        image_url = await _get_live_frame_image_url(request, camera, allowed_cameras)
        if image_url:
            chat_client = request.app.genai_manager.chat_client
            if chat_client is not None and chat_client.supports_vision:
                # Pass image URL so it can be injected as a user message
                # (images can't be in tool results)
                result["_image_url"] = image_url

        return result

    except Exception as e:
        logger.exception(f"Error executing get_live_context: {e}")
        return {
            "error": "Error getting live context",
        }


async def _get_live_frame_image_url(
    request: Request,
    camera: str,
    allowed_cameras: list[str],
) -> str | None:
    """
    Fetch the current live frame for a camera as a base64 data URL.

    Returns None if the frame cannot be retrieved. Used by get_live_context
    to attach the live image to the conversation.
    """
    if (
        camera not in allowed_cameras
        or camera not in request.app.frigate_config.cameras
    ):
        return None
    try:
        frame_processor = request.app.detected_frames_processor
        if frame_processor.get_camera_state(camera) is None:
            return None
        frame = frame_processor.get_current_frame(camera, {})
        if frame is None:
            return None

        camera_config = request.app.frigate_config.cameras.get(camera)

        if camera_config is None:
            return None

        model_frame = transform_frame_for_model(camera_config, "chat", frame)

        if model_frame is None:
            logger.warning(
                "Not sending the live frame of %s to the model because it could "
                "not be transformed",
                camera,
            )
            return None

        return _encode_frame_data_url(model_frame)
    except Exception as e:
        logger.debug("Failed to get live frame for %s: %s", camera, e)
        return None


def _encode_frame_data_url(frame: np.ndarray, target_height: int = 480) -> str:
    """Downscale a BGR frame and encode it as a JPEG data URL for the model."""
    height, width = frame.shape[:2]
    if height > target_height:
        scale = target_height / height
        frame = cv2.resize(
            frame,
            (int(width * scale), target_height),
            interpolation=cv2.INTER_AREA,
        )
    _, img_encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    b64 = base64.b64encode(img_encoded.tobytes()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


def _request_roles(request: Request) -> list[str]:
    """Roles from the auth proxy header, split on the configured separator."""
    separator = request.app.frigate_config.proxy.separator
    header = request.headers.get("remote-role", "")
    return [r.strip() for r in header.split(separator) if r.strip()]


DEFAULT_SIDECAR_SKILLS_ROOT = "/var/lib/frigate-harness/skills"


def _configured_sidecar_skills_root() -> Path:
    """Return the first skill root the sidecar is configured to read."""
    configured = os.environ.get("FRIGATE_HARNESS_SKILLS_DIRS", "")
    first = next((part.strip() for part in configured.split(",") if part.strip()), "")
    return Path(first) if first else Path(DEFAULT_SIDECAR_SKILLS_ROOT)


def _skill_root_hint() -> str | None:
    """Return a hint when the sidecar reads a different skill root."""
    try:
        same_root = (
            _configured_sidecar_skills_root().resolve() == user_skills_dir().resolve()
        )
    except OSError:
        same_root = False

    if same_root:
        return None

    return (
        "The agent sidecar reads skills from "
        f"{_configured_sidecar_skills_root()}, but Frigate writes them to "
        f"{user_skills_dir()}. Mount the Frigate skill root at the sidecar "
        "path and list it first in FRIGATE_HARNESS_SKILLS_DIRS."
    )


def _write_enabled_skill_list(request: Request, values: list[str]) -> str | None:
    """Persist the enabled skill list and return an error message on failure."""
    body = AppConfigSetBody(
        config_data={"chat": {"skills": {"enabled": values}}},
        requires_restart=0,
    )

    try:
        response = apply_config_set(request, body)
    except Exception as err:
        logger.exception("Failed to save the enabled skill list")
        return f"The skill list could not be saved: {err}"

    if response.status_code == 200:
        return None

    try:
        payload = json.loads(response.body)
    except (TypeError, ValueError):
        payload = {}

    if isinstance(payload, dict):
        message = payload.get("message") or payload.get("error")

        if message:
            return str(message)

    return "The skill list could not be saved."


def _change_enabled_skill_list(
    request: Request, name: str, action: str
) -> tuple[list[str], bool, bool]:
    """Add or remove a name from a non-empty enabled list.

    An empty list means every skill is enabled, so it is left untouched.
    Returns the previous list, whether it changed, and whether the skill is
    enabled afterwards.
    """
    current = list(request.app.frigate_config.chat.skills.enabled)

    if not current:
        return current, False, True

    if action == "create":
        desired = current if name in current else [*current, name]
    else:
        desired = [skill for skill in current if skill != name]

    if desired == current:
        return current, False, name in desired

    error = _write_enabled_skill_list(request, desired)

    if error:
        raise SkillStoreError(error, code="config_write_failed", field="enabled")

    return current, True, name in desired


def _restore_enabled_skill_list(request: Request, previous: list[str]) -> None:
    """Best-effort restore after a file mutation fails."""
    error = _write_enabled_skill_list(request, previous)

    if error:
        logger.error("Failed to restore the enabled skill list: %s", error)


def _skill_operator(request: Request) -> str:
    """Return the operator name for audit logs."""
    return request.headers.get("remote-user", "") or "unknown"


def _skill_name_for_log(name: Any) -> str:
    """Return a bounded name for audit logs."""
    return str(name)[:64] if name is not None else ""


def _skill_enabled(request: Request, name: str) -> bool:
    """Return whether a skill is enabled under the current list."""
    enabled = request.app.frigate_config.chat.skills.enabled
    return not enabled or name in enabled


async def _execute_create_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Create a user skill and enable it when an explicit list is used."""
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to create skills."}

    name = arguments.get("name")
    body = arguments.get("body")
    operator = _skill_operator(request)

    try:
        reject_unsupported_arguments(arguments, SKILL_WRITE_ARGUMENTS)
        mutation = create_skill(name, arguments.get("description"), body)
    except SkillStoreError as err:
        log_skill_action(
            "create",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            reason=str(err),
        )
        return err.as_result("create", name)

    try:
        _previous, _changed, enabled = _change_enabled_skill_list(
            request, mutation.name, "create"
        )
    except SkillStoreError as err:
        rollback_error = None

        try:
            delete_skill(mutation.name)
        except SkillStoreError as rollback_err:
            rollback_error = str(rollback_err)
            logger.exception("Failed to roll back skill %s", mutation.name)

        log_skill_action(
            "create",
            operator=operator,
            name=mutation.name,
            success=False,
            reason=str(err),
        )
        result = err.as_result("create", mutation.name)

        if rollback_error:
            result["rollback_error"] = rollback_error

        return result

    log_skill_action(
        "create",
        operator=operator,
        name=mutation.name,
        success=True,
        body_bytes=len(str(body).encode("utf-8")),
    )
    result = {
        "success": True,
        "action": "create",
        "name": mutation.name,
        "enabled": enabled,
    }
    hint = _skill_root_hint()

    if hint:
        result["hint"] = hint

    return result


async def _execute_update_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Update a user skill without changing the enabled list."""
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to update skills."}

    name = arguments.get("name")
    operator = _skill_operator(request)

    try:
        reject_unsupported_arguments(arguments, SKILL_WRITE_ARGUMENTS)
        mutation = update_skill(
            name,
            description=arguments.get("description"),
            body=arguments.get("body"),
        )
    except SkillStoreError as err:
        log_skill_action(
            "update",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            reason=str(err),
        )
        return err.as_result("update", name)

    body = arguments.get("body")
    log_skill_action(
        "update",
        operator=operator,
        name=mutation.name,
        success=True,
        body_bytes=len(str(body).encode("utf-8")) if body is not None else 0,
    )
    result = {
        "success": True,
        "action": "update",
        "name": mutation.name,
        "enabled": _skill_enabled(request, mutation.name),
    }
    hint = _skill_root_hint()

    if hint:
        result["hint"] = hint

    return result


async def _execute_delete_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Delete a user skill, restoring the enabled list if the file remains."""
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to delete skills."}

    name = arguments.get("name")
    operator = _skill_operator(request)

    try:
        reject_unsupported_arguments(arguments, SKILL_DELETE_ARGUMENTS)
        skill_name = validate_skill_name(name)
    except SkillStoreError as err:
        log_skill_action(
            "delete",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            reason=str(err),
        )
        return err.as_result("delete", name)

    try:
        _previous, changed, _enabled = _change_enabled_skill_list(
            request, skill_name, "delete"
        )
    except SkillStoreError as err:
        log_skill_action(
            "delete",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            reason=str(err),
        )
        return err.as_result("delete", name)

    try:
        mutation = delete_skill(name)
    except SkillStoreError as err:
        if changed:
            _restore_enabled_skill_list(request, _previous)

        log_skill_action(
            "delete",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            reason=str(err),
        )
        return err.as_result("delete", name)

    log_skill_action(
        "delete",
        operator=operator,
        name=mutation.name,
        success=True,
    )
    result = {
        "success": True,
        "action": "delete",
        "name": mutation.name,
        "enabled": False,
    }
    hint = _skill_root_hint()

    if hint:
        result["hint"] = hint

    return result


async def _execute_deploy_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Deploy a user skill, or cancel the deployment that is running.

    A deployment never changes the enabled skill list: enabling stays an
    explicit step of the operator.
    """
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to deploy skills."}

    name = arguments.get("name")
    operator = _skill_operator(request)
    config = request.app.frigate_config
    unsupported = sorted(set(arguments) - DEPLOYMENT_TOOL_ARGUMENTS)

    if unsupported:
        err = SkillStoreError(
            f"{unsupported[0]} is not a supported argument of "
            f"{DEPLOYMENT_TOOL_NAME}, because a deployment only takes a name "
            "and an action",
            code="unsupported_argument",
            field=unsupported[0],
        )
        log_skill_action(
            "deploy",
            operator=operator,
            name=_skill_name_for_log(name),
            success=False,
            phase="plan",
            reason=str(err),
        )
        return err.as_result("deploy", name)

    action = arguments.get("action", "deploy")

    if action not in DEPLOYMENT_ACTIONS:
        return {
            "error": f"The action must be one of: {', '.join(DEPLOYMENT_ACTIONS)}.",
        }

    # Cancelling only stops a deployment that is already running, so it stays
    # possible after the deployment tool was turned off.
    if action == "cancel":
        try:
            skill_name = validate_skill_name(name)
        except SkillStoreError as err:
            return err.as_result("cancel", name)

        cancelled = cancel_deployment(skill_name)

        return {
            "success": cancelled,
            "action": "cancel",
            "name": skill_name,
            "result": "cancelled" if cancelled else "not_running",
            "reason": (
                "The running deployment was asked to stop and rolls back what it "
                "produced."
                if cancelled
                else "No deployment of this skill is running."
            ),
        }

    if not deployment_enabled(config):
        return {"error": DEPLOYMENT_DISABLED_REASON}

    return await deploy_skill(name, config=config, operator=operator)


async def _execute_set_camera_state(
    request: Request,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to change camera settings."}

    camera = arguments.get("camera", "").strip()
    feature = arguments.get("feature", "").strip()
    value = arguments.get("value", "").strip()

    if not camera or not feature or not value:
        return {"error": "camera, feature, and value are all required."}

    dispatcher = request.app.dispatcher
    frigate_config = request.app.frigate_config

    if feature == "profile":
        if camera != "*":
            return {"error": "Profile feature requires camera='*'."}
        dispatcher._receive("profile/set", value)
        return {"success": True, "camera": camera, "feature": feature, "value": value}

    if feature in {"motion_mask", "object_mask", "zone", "zones", "mask", "masks"}:
        return {
            "error": (
                f"set_camera_state does not support '{feature}'. Zones and masks "
                "are structural configuration and camera tuning cannot change them."
            )
        }

    if feature not in dispatcher._camera_settings_handlers:
        return {"error": f"Unknown feature: {feature}"}

    if camera == "*":
        cameras = list(frigate_config.cameras.keys())
    elif camera not in frigate_config.cameras:
        return {"error": f"Camera '{camera}' not found."}
    else:
        cameras = [camera]

    for cam in cameras:
        dispatcher._receive(f"{cam}/{feature}/set", value)

    return {"success": True, "camera": camera, "feature": feature, "value": value}


async def _execute_get_camera_config(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    camera = str(arguments.get("camera", "")).strip()
    section = arguments.get("section")

    if not camera:
        return {"error": "camera is required."}

    if camera not in allowed_cameras:
        return {"error": f"Camera '{camera}' is not available."}

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return {"error": f"Camera '{camera}' not found."}

    try:
        return read_camera_tunables(
            camera,
            camera_config,
            str(section) if section else None,
        )
    except CameraTuningError as err:
        return {"error": str(err)}


async def _execute_get_camera_health(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    camera = str(arguments.get("camera", "")).strip()
    raw_window = arguments.get("window_minutes", 15)

    if not camera:
        return {"error": "camera is required."}

    if isinstance(raw_window, bool) or not isinstance(raw_window, int):
        return {"error": "window_minutes must be an integer between 1 and 1440."}
    if raw_window < 1 or raw_window > 1440:
        return {"error": "window_minutes must be between 1 and 1440."}

    if camera not in allowed_cameras:
        return {"error": f"Camera '{camera}' is not available."}

    if camera not in request.app.frigate_config.cameras:
        return {"error": f"Camera '{camera}' not found."}

    try:
        latest_stats = request.app.stats_emitter.get_latest_stats()
        history = request.app.stats_emitter.get_stats_history(
            ["cameras.camera_fps", "cameras.detection_fps", "service.last_updated"]
        )
    except Exception:
        logger.exception("Failed to read stats for camera health")
        return {"error": "Camera health is unavailable right now."}

    now = time.time()
    window_start = now - raw_window * 60
    since = datetime.fromtimestamp(window_start)
    from myVision.models import ReviewSegment

    reviews = ReviewSegment.select().where(
        (ReviewSegment.camera == camera) & (ReviewSegment.start_time >= since)
    )
    counts = {
        "total": reviews.count(),
        "alerts": reviews.where(ReviewSegment.severity == "alert").count(),
        "detections": reviews.where(ReviewSegment.severity == "detection").count(),
    }

    return build_camera_health(
        camera,
        latest_stats,
        history,
        counts,
        raw_window,
        now=now,
    )


def _trial_timeout_minutes(request: Request) -> int:
    """Return the configured trial timeout, falling back to the default."""
    chat_config = getattr(request.app.frigate_config, "chat", None)
    tuning_config = getattr(chat_config, "camera_tuning", None)
    timeout = getattr(tuning_config, "trial_timeout_minutes", None)
    return timeout if isinstance(timeout, int) and timeout > 0 else 30


def _current_run_id(request: Request) -> str | None:
    run_id = getattr(getattr(request, "state", None), "run_id", None)
    return str(run_id) if run_id else None


def _current_conversation_id(request: Request) -> str | None:
    conversation_id = getattr(getattr(request, "state", None), "conversation_id", None)
    return str(conversation_id) if conversation_id else None


def _trial_restore(camera_config: Any, changes: dict[str, Any]) -> dict[str, Any]:
    """Snapshot the full sections a set of changes touches."""
    restore: dict[str, Any] = {}
    for path in changes:
        section = path.split(".", 1)[0]
        if section in restore:
            continue
        current = getattr(camera_config, section, None)
        if current is None:
            continue
        restore[section] = current.model_dump()
    return restore


def _publish_camera_sections(request: Request, camera: str, sections: set[str]) -> None:
    """Publish updated camera settings to the other processes."""
    publisher = getattr(request.app, "config_publisher", None)
    if publisher is None:
        return

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return

    fields = ("detect", "motion", "objects", "review")
    for field in fields:
        if field not in sections:
            continue
        settings = getattr(camera_config, field, None)
        if settings is None:
            continue
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum[field], camera),
            settings,
        )

    if "detect" in sections:
        if camera_config.motion is not None:
            publisher.publish_update(
                CameraConfigUpdateTopic(CameraConfigUpdateEnum.motion, camera),
                camera_config.motion,
            )
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum.objects, camera),
            camera_config.objects,
        )
        if camera_config.zones:
            publisher.publish_update(
                CameraConfigUpdateTopic(CameraConfigUpdateEnum.zones, camera),
                camera_config.zones,
            )
        publisher.publish_update(
            CameraConfigUpdateTopic(CameraConfigUpdateEnum.refresh, camera),
            camera_config,
        )


def _apply_camera_changes(
    request: Request, camera: str, changes: dict[str, Any]
) -> str | None:
    """Apply validated changes in memory without writing the config file."""
    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return f"Camera '{camera}' not found."

    grouped = build_camera_config_data(camera, changes)["cameras"][camera]
    touched: set[str] = set()
    for section in ("detect", "motion", "objects", "review"):
        update = grouped.get(section)
        if not isinstance(update, dict):
            continue
        error = apply_section_update(camera_config, section, update)
        if error is not None:
            return error
        touched.add(section)

    _publish_camera_sections(request, camera, touched)
    return None


def _restore_camera_sections(
    request: Request, camera: str, restore: dict[str, Any]
) -> str | None:
    """Put snapshotted sections back into the in-memory config."""
    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return f"Camera '{camera}' not found."

    touched: set[str] = set()
    for section, snapshot in restore.items():
        error = apply_section_update(camera_config, section, snapshot)
        if error is not None:
            return error
        touched.add(section)

    _publish_camera_sections(request, camera, touched)
    return None


def _restore_trial(request: Request, trial: Any) -> str | None:
    if not trial.restore:
        return None
    return _restore_camera_sections(request, trial.camera, trial.restore)


def _expire_trials(request: Request) -> None:
    """Roll back expired trials the next time a tuning tool runs."""
    for trial in get_trial_registry().expire():
        error = _restore_trial(request, trial)
        if error is not None:
            logger.error(
                "Failed to roll back expired camera trial %s: %s",
                trial.trial_id,
                error,
            )


def _rollback_trials_for_run(request: Request, run_id: str) -> None:
    """Roll back every trial a finished run still owns."""
    registry = get_trial_registry()
    for trial in registry.for_run(run_id):
        error = _restore_trial(request, trial)
        if error is not None:
            logger.error(
                "Failed to roll back camera trial %s: %s", trial.trial_id, error
            )
        registry.remove(trial.trial_id)


async def _execute_apply_camera_trial(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to tune cameras."}

    camera = str(arguments.get("camera", "")).strip()
    changes = arguments.get("changes")
    if not camera:
        return {"error": "camera is required."}
    if not isinstance(changes, dict) or not changes:
        return {"error": "changes must be a non-empty object."}
    if camera not in allowed_cameras:
        return {"error": f"Camera '{camera}' is not available."}

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return {"error": f"Camera '{camera}' not found."}

    run_id = _current_run_id(request)
    conversation_id = _current_conversation_id(request)
    if not run_id or not conversation_id:
        return {"error": "Camera tuning requires an active chat run."}

    try:
        validated = validate_camera_changes(camera_config, changes)
    except CameraTuningError as err:
        return {"error": str(err)}

    _expire_trials(request)
    registry = get_trial_registry()
    existing = next(
        (trial for trial in registry.for_run(run_id) if trial.camera == camera),
        None,
    )
    if existing is not None:
        return {
            "error": (
                f"A trial is already active for camera '{camera}'. "
                "End it before starting another."
            ),
            "trial_id": existing.trial_id,
        }

    baseline = {
        path: read_camera_tunable_value(camera_config, path) for path in validated
    }
    restore = _trial_restore(camera_config, validated)

    try:
        error = _apply_camera_changes(request, camera, validated)
    except Exception:
        logger.exception("Failed to apply camera trial for %s", camera)
        _restore_camera_sections(request, camera, restore)
        return {"error": "The trial could not be applied."}

    if error is not None:
        _restore_camera_sections(request, camera, restore)
        return {"error": error}

    timeout_minutes = _trial_timeout_minutes(request)
    try:
        trial = registry.create(
            run_id=run_id,
            conversation_id=conversation_id,
            camera=camera,
            baseline=baseline,
            applied=validated,
            timeout_minutes=timeout_minutes,
            restore=restore,
        )
    except TrialExistsError as err:
        _restore_camera_sections(request, camera, restore)
        return {"error": str(err), "trial_id": err.trial_id}
    except Exception:
        logger.exception("Failed to register camera trial for %s", camera)
        _restore_camera_sections(request, camera, restore)
        return {"error": "The trial could not be registered."}

    return {
        "trial_id": trial.trial_id,
        "camera": camera,
        "baseline": trial.baseline,
        "applied": trial.applied,
        "timeout_minutes": timeout_minutes,
        "expires_at": datetime.fromtimestamp(trial.expires_at, UTC).isoformat(),
    }


async def _execute_end_camera_trial(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to tune cameras."}

    trial_id = str(arguments.get("trial_id", "")).strip()
    decision = str(arguments.get("decision", "")).strip()
    if not trial_id:
        return {"error": "trial_id is required."}
    if decision not in ("keep", "discard"):
        return {"error": "decision must be 'keep' or 'discard'."}

    _expire_trials(request)
    registry = get_trial_registry()
    trial = registry.get(trial_id)
    if trial is None:
        return {"error": f"Trial '{trial_id}' is not active."}
    if trial.camera not in allowed_cameras:
        return {"error": f"Camera '{trial.camera}' is not available."}

    conversation_id = _current_conversation_id(request)
    if conversation_id and trial.conversation_id != conversation_id:
        return {"error": f"Trial '{trial_id}' is not active."}

    if decision == "discard":
        error = _restore_trial(request, trial)
        if error is not None:
            return {"error": error}

    registry.remove(trial_id)
    return {
        "success": True,
        "trial_id": trial_id,
        "camera": trial.camera,
        "decision": decision,
    }


async def _execute_create_config_patch(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Create a reviewable YAML patch without writing the config file."""
    from myVision.chat_artifacts.quota import ArtifactQuotaError
    from myVision.chat_artifacts.registry import (
        ArtifactCreationError,
        store_artifact,
    )

    if "admin" not in _request_roles(request):
        return {"error": "Admin privileges required to tune cameras."}

    conversation_id = getattr(getattr(request, "state", None), "conversation_id", None)
    if not conversation_id:
        return {
            "error": "Config patches can only be created inside a chat conversation."
        }

    camera = str(arguments.get("camera", "")).strip()
    changes = arguments.get("changes")
    if not camera:
        return {"error": "camera is required."}
    if not isinstance(changes, dict) or not changes:
        return {"error": "changes must be a non-empty object."}
    if camera not in allowed_cameras:
        return {"error": f"Camera '{camera}' is not available."}

    camera_config = request.app.frigate_config.cameras.get(camera)
    if camera_config is None:
        return {"error": f"Camera '{camera}' not found."}

    rationale = arguments.get("rationale")
    observations = arguments.get("observations")
    try:
        patch = build_config_patch(
            camera,
            camera_config,
            changes,
            rationale=str(rationale) if rationale else "",
            observations=observations if isinstance(observations, dict) else {},
        )
    except CameraTuningError as err:
        return {"error": str(err)}

    run_id = _current_run_id(request)
    active_trial = None
    if run_id:
        active_trial = next(
            (
                trial
                for trial in get_trial_registry().for_run(run_id)
                if trial.camera == camera
            ),
            None,
        )

    trial_mismatches: list[str] = []
    if active_trial is not None:
        trial_mismatches = sorted(
            row["path"]
            for row in patch["preview"]["changes"]
            if active_trial.applied.get(row["path"]) != row["after"]
        )

    try:
        artifact = store_artifact(
            conversation_id,
            "yaml",
            patch["name"],
            "application/yaml",
            "yaml",
            patch["data"],
            config=request.app.frigate_config,
            cameras=list(allowed_cameras),
            preview=patch["preview"],
        )
    except (ArtifactCreationError, ArtifactQuotaError) as err:
        return {"error": str(err)}

    result = {
        "artifact_id": artifact.id,
        "name": artifact.name,
        "kind": artifact.kind,
        "status": artifact.status,
        "requires_restart": patch["preview"]["requires_restart"],
        "restart_fields": patch["preview"]["restart_fields"],
    }

    if active_trial is not None:
        result["active_trial_id"] = active_trial.trial_id
        result["trial_mismatches"] = trial_mismatches

    return result


def _execute_get_categorized_object_names(
    request: Request,
    allowed_cameras: list[str],
) -> dict[str, Any]:
    names = get_categorized_object_names(request.app.frigate_config, allowed_cameras)

    if not names:
        return {
            "names": {},
            "message": "No names configured; search by label or semantic_query.",
        }

    return {"names": names}


def _execute_get_export_cases(allowed_cameras: list[str]) -> dict[str, Any]:
    """List export cases with how many accessible exports each one holds."""

    count_rows = (
        Export.select(Export.export_case, fn.COUNT(Export.id))
        .where(Export.camera << allowed_cameras, Export.export_case.is_null(False))
        .group_by(Export.export_case)
        .tuples()
    )
    counts = {case_id: count for case_id, count in count_rows}

    cases: list[dict[str, Any]] = []
    for case in ExportCase.select().order_by(ExportCase.created_at.desc()):
        created_at = case.created_at
        cases.append(
            {
                "id": case.id,
                "name": case.name,
                "description": case.description,
                "created_at_local": format_local_time(created_at.timestamp())
                if isinstance(created_at, datetime)
                else str(created_at),
                "export_count": counts.get(case.id, 0),
            }
        )

    if not cases:
        return {"cases": [], "message": "No export cases exist yet."}

    return {"cases": cases}


async def _execute_create_export(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Queue a recording export, optionally attached to an existing case."""
    config = request.app.frigate_config
    camera = (arguments.get("camera") or "").strip()
    start_time = parse_iso_to_timestamp(arguments.get("start_time"))
    end_time = parse_iso_to_timestamp(arguments.get("end_time"))
    name = (arguments.get("name") or "").strip() or None

    if not camera or start_time is None or end_time is None:
        return {"error": "camera, start_time, and end_time are all required."}

    if camera not in config.cameras:
        return {"error": f"Camera '{camera}' not found."}

    if camera not in allowed_cameras:
        return {"error": f"Camera '{camera}' not found or access denied"}

    if end_time <= start_time:
        return {"error": "end_time must be after start_time."}

    try:
        playback_source = PlaybackSourceEnum(arguments.get("source") or "recordings")
    except ValueError:
        return {"error": "source must be 'recordings' or 'preview'."}

    # Mirror the export API: attaching to an existing case is admin-only
    # until case-level ACLs exist.
    export_case_id = (arguments.get("export_case_id") or "").strip() or None
    if export_case_id is not None:
        if "admin" not in _request_roles(request):
            return {"error": "Only admins can attach exports to an existing case."}
        try:
            ExportCase.get(ExportCase.id == export_case_id)
        except ExportCase.DoesNotExist:
            return {"error": f"Export case '{export_case_id}' not found."}

    source_error = _validate_export_source(
        camera, start_time, end_time, playback_source
    )
    if source_error is not None:
        return {"error": source_error}

    export_job = _build_export_job(
        camera,
        start_time,
        end_time,
        name,
        None,
        playback_source,
        export_case_id,
        chapters=config.cameras[camera].record.export.chapters,
    )
    try:
        start_export_job(config, export_job)
    except ExportQueueFullError:
        return {"error": "Export queue is full. Try again once current exports finish."}

    conversation_id = getattr(getattr(request, "state", None), "conversation_id", None)
    artifact_id = None
    artifact_name = None
    artifact_kind = None
    artifact_status = None
    artifact_error = None

    if conversation_id:
        from myVision.chat_artifacts.quota import ArtifactQuotaError
        from myVision.chat_artifacts.registry import (
            ArtifactCreationError,
            register_video_artifact,
        )

        export_name = name or f"{camera} export"
        if not export_name.lower().endswith(".mp4"):
            export_name = f"{export_name}.mp4"

        try:
            artifact = register_video_artifact(
                conversation_id,
                export_name,
                export_job.id,
                config=config,
                cameras=list(allowed_cameras),
            )
            artifact_id = artifact.id
            artifact_name = artifact.name
            artifact_kind = artifact.kind
            artifact_status = artifact.status
        except (ArtifactCreationError, ArtifactQuotaError) as err:
            artifact_error = str(err)

    return {
        "success": True,
        "export_id": export_job.id,
        "artifact_id": artifact_id,
        "artifact_name": artifact_name,
        "artifact_kind": artifact_kind,
        "artifact_status": artifact_status,
        "artifact_error": artifact_error,
        "status": "queued",
        "camera": camera,
        "name": name,
        "source": playback_source.value,
        "start_time_local": format_local_time(start_time),
        "end_time_local": format_local_time(end_time),
        "export_case_id": export_case_id,
        "message": (
            "Export queued. A file card was added under this answer; click it to "
            "see progress, then preview or download the video when it is ready."
            if artifact_id
            else "Export queued. It will appear on the Export page when finished."
        ),
    }


async def _execute_create_report(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Render a structured report and register it as a chat artifact."""
    from myVision.chat_artifacts.quota import ArtifactQuotaError
    from myVision.chat_artifacts.registry import (
        ArtifactCreationError,
        store_artifact,
    )
    from myVision.chat_artifacts.renderers import ReportRenderError, render_report

    conversation_id = getattr(getattr(request, "state", None), "conversation_id", None)
    if not conversation_id:
        return {"error": "Reports can only be created inside a chat conversation."}

    report_format = (arguments.get("format") or "").strip()
    title = arguments.get("title") or ""
    sections = arguments.get("sections")
    file_name = arguments.get("file_name")

    try:
        rendered = render_report(
            report_format,
            title,
            sections,
            file_name=file_name if isinstance(file_name, str) else None,
        )
    except ReportRenderError as err:
        return {"error": str(err)}

    try:
        artifact = store_artifact(
            conversation_id,
            rendered.format,
            rendered.name,
            rendered.media_type,
            rendered.extension,
            rendered.data,
            config=request.app.frigate_config,
            cameras=list(allowed_cameras),
            preview=rendered.preview,
        )
    except (ArtifactCreationError, ArtifactQuotaError) as err:
        return {"error": str(err)}

    return {
        "artifact_id": artifact.id,
        "name": artifact.name,
        "kind": artifact.kind,
        "status": artifact.status,
    }


async def _execute_get_event_image(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Attach an event's thumbnail or snapshot for a vision model to view."""
    event_id = (arguments.get("event_id") or "").strip()
    if not event_id:
        return {"error": "event_id is required."}

    image_type = arguments.get("image") or "thumbnail"
    if image_type not in ("thumbnail", "snapshot"):
        return {"error": "image must be 'thumbnail' or 'snapshot'."}

    try:
        event = Event.get(Event.id == event_id)
    except Event.DoesNotExist:
        return {"error": f"Could not find event {event_id}."}

    if event.camera not in allowed_cameras:
        return {"error": f"Event {event_id} not found or access denied"}

    conversation_id = _current_conversation_id(request)
    chat_client = request.app.genai_manager.chat_client
    vision_available = chat_client is not None and chat_client.supports_vision

    if not vision_available and not conversation_id:
        return {
            "error": (
                "The configured chat model does not support vision, so images "
                "cannot be viewed."
            )
        }

    notes: list[str] = []
    frame = None
    if image_type == "snapshot":
        if event.has_snapshot:
            frame, _ = load_event_snapshot_image(event)
        if frame is None:
            notes.append("Snapshot not available; returning the thumbnail instead.")
            image_type = "thumbnail"

    if frame is None:
        thumbnail = get_event_thumbnail_bytes(event)
        if thumbnail:
            frame = cv2.imdecode(
                np.frombuffer(thumbnail, dtype=np.uint8), cv2.IMREAD_COLOR
            )

    if frame is None:
        return {"error": f"No image is available for event {event_id}."}

    result: dict[str, Any] = {
        "id": event.id,
        "camera": event.camera,
        "label": event.label,
        "sub_label": event.sub_label,
        "zones": event.zones,
        "start_time_local": format_local_time(event.start_time),
        "image": image_type,
    }
    if event.end_time is not None:
        result["end_time_local"] = format_local_time(event.end_time)
    description = (event.data or {}).get("description")
    if description:
        result["description"] = description

    artifact_stored = False
    if conversation_id:
        from myVision.chat_artifacts.quota import ArtifactQuotaError
        from myVision.chat_artifacts.registry import (
            ArtifactCreationError,
            store_artifact,
        )
        from myVision.chat_artifacts.store import ArtifactStorageError

        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            try:
                artifact = store_artifact(
                    conversation_id,
                    "image",
                    f"{event.camera}-{image_type}-{event.id}.jpg",
                    "image/jpeg",
                    "jpg",
                    encoded.tobytes(),
                    config=request.app.frigate_config,
                    cameras=[event.camera],
                    preview={"event_id": event.id, "image": image_type},
                )
            except (
                ArtifactCreationError,
                ArtifactQuotaError,
                ArtifactStorageError,
            ) as err:
                logger.warning(
                    "Could not store the image artifact for event %s: %s",
                    event.id,
                    err,
                )
                result["artifact_error"] = str(err)
            else:
                artifact_stored = True
                result["artifact_id"] = artifact.id
                result["artifact_name"] = artifact.name
                result["artifact_kind"] = artifact.kind
                result["artifact_status"] = artifact.status
        else:
            logger.warning("Could not encode the image artifact for event %s", event.id)
            result["artifact_error"] = "The image could not be encoded."

    if vision_available:
        camera_config = request.app.frigate_config.cameras.get(str(event.camera))

        if camera_config is None:
            return {"error": f"Camera {event.camera} is no longer configured."}

        model_frame = transform_frame_for_model(camera_config, "chat", frame)

        if model_frame is None:
            return {
                "error": "The image could not be transformed for the model.",
            }

        result["_image_url"] = _encode_frame_data_url(model_frame)
        result["_image_text"] = (
            f"Here is the {image_type} for event {event.id} "
            f"({event.sub_label or event.label} on {event.camera})."
        )
    elif not artifact_stored:
        return {
            "error": (
                "The configured chat model does not support vision, so images "
                "cannot be viewed."
            )
        }
    else:
        notes.append(
            "The image was saved as a chat artifact, but the configured chat "
            "model does not support vision, so it cannot be viewed here."
        )

    if notes:
        result["note"] = " ".join(notes)

    return result


async def _execute_get_event_video(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Attach an event's recorded clip as a playable chat artifact."""
    event_id = (arguments.get("event_id") or "").strip()
    if not event_id:
        return {"error": "event_id is required."}

    try:
        event = Event.get(Event.id == event_id)
    except Event.DoesNotExist:
        return {"error": f"Could not find event {event_id}."}

    if event.camera not in allowed_cameras:
        return {"error": f"Event {event_id} not found or access denied"}

    if not event.has_clip:
        return {
            "error": (
                f"Event {event_id} has no recorded clip. Use search_objects to "
                "find an event with a clip first."
            )
        }

    conversation_id = _current_conversation_id(request)
    if not conversation_id:
        return {
            "error": ("Event videos can only be attached inside a chat conversation.")
        }

    from myVision.chat_artifacts.quota import ArtifactQuotaError
    from myVision.chat_artifacts.registry import (
        ArtifactCreationError,
        register_event_video_artifact,
    )
    from myVision.chat_artifacts.status import event_clip_available

    if not event_clip_available(event):
        return {
            "error": (
                f"Event {event_id} has no recording available for its time range."
            )
        }

    try:
        artifact = register_event_video_artifact(
            conversation_id,
            f"{event.camera}-{event.id}.mp4",
            event.id,
            event.camera,
            config=request.app.frigate_config,
        )
    except (ArtifactCreationError, ArtifactQuotaError) as err:
        logger.warning(
            "Could not register the video artifact for event %s: %s",
            event.id,
            err,
        )
        return {"error": str(err)}

    result: dict[str, Any] = {
        "id": event.id,
        "camera": event.camera,
        "label": event.label,
        "sub_label": event.sub_label,
        "zones": event.zones,
        "start_time_local": format_local_time(event.start_time),
        "clip_available": True,
        "artifact_id": artifact.id,
        "artifact_name": artifact.name,
        "artifact_kind": artifact.kind,
        "artifact_status": artifact.status,
    }
    if event.end_time is not None:
        result["end_time_local"] = format_local_time(event.end_time)
    description = (event.data or {}).get("description")
    if description:
        result["description"] = description

    result["note"] = (
        "The event clip is attached as a video artifact. It can be played or "
        "downloaded in the chat."
    )
    return result


async def _run_search_objects(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run search_objects and return its result as a dict."""
    response = await _execute_search_objects(request, arguments, allowed_cameras)
    try:
        if hasattr(response, "body"):
            body_str = response.body.decode("utf-8")
            return json.loads(body_str)
        elif hasattr(response, "content"):
            return response.content
        else:
            return {}
    except (json.JSONDecodeError, AttributeError) as e:
        logger.warning(f"Failed to extract tool result: {e}")
        return {"error": "Failed to parse tool result"}


async def _run_get_categorized_object_names(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_categorized_object_names."""
    return _execute_get_categorized_object_names(request, allowed_cameras)


async def _run_find_similar_objects(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run find_similar_objects."""
    return await _execute_find_similar_objects(request, arguments, allowed_cameras)


async def _run_set_camera_state(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run set_camera_state."""
    return await _execute_set_camera_state(request, arguments)


async def _run_get_camera_config(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_camera_config."""
    return await _execute_get_camera_config(request, arguments, allowed_cameras)


async def _run_get_camera_health(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_camera_health."""
    return await _execute_get_camera_health(request, arguments, allowed_cameras)


async def _run_apply_camera_trial(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run apply_camera_trial."""
    return await _execute_apply_camera_trial(request, arguments, allowed_cameras)


async def _run_end_camera_trial(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run end_camera_trial."""
    return await _execute_end_camera_trial(request, arguments, allowed_cameras)


async def _run_create_config_patch(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run create_config_patch."""
    return await _execute_create_config_patch(request, arguments, allowed_cameras)


async def _run_get_live_context(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_live_context for a single camera."""
    camera = arguments.get("camera")
    if not camera:
        logger.error(
            "Tool get_live_context failed: camera parameter is required. Arguments: %s",
            json.dumps(arguments),
        )
        return {
            "error": (
                "get_live_context requires a single camera name; "
                "wildcards and empty values are not supported. "
                "Call this tool once per camera."
            ),
            "available_cameras": allowed_cameras,
        }
    return await _execute_get_live_context(request, camera, allowed_cameras)


async def _run_start_camera_watch(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run start_camera_watch."""
    return await _execute_start_camera_watch(request, arguments)


async def _run_stop_camera_watch(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run stop_camera_watch."""
    return _execute_stop_camera_watch(request)


async def _run_get_profile_status(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_profile_status."""
    return _execute_get_profile_status(request)


async def _run_get_recap(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_recap."""
    return _execute_get_recap(arguments, allowed_cameras)


async def _run_get_export_cases(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_export_cases."""
    return _execute_get_export_cases(allowed_cameras)


async def _run_create_export(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run create_export."""
    return await _execute_create_export(request, arguments, allowed_cameras)


async def _run_create_report(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run create_report."""
    return await _execute_create_report(request, arguments, allowed_cameras)


async def _run_create_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run create_skill."""
    return await _execute_create_skill(request, arguments, allowed_cameras)


async def _run_update_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run update_skill."""
    return await _execute_update_skill(request, arguments, allowed_cameras)


async def _run_delete_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run delete_skill."""
    return await _execute_delete_skill(request, arguments, allowed_cameras)


async def _run_deploy_skill(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run deploy_skill."""
    return await _execute_deploy_skill(request, arguments, allowed_cameras)


async def _run_get_event_video(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_event_video."""
    return await _execute_get_event_video(request, arguments, allowed_cameras)


async def _run_get_event_image(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_event_image."""
    return await _execute_get_event_image(request, arguments, allowed_cameras)


def _optional_number_arg(
    arguments: dict[str, Any], key: str, *, integer: bool = False
) -> int | float | None:
    value = arguments.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number.")
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{key} must be a finite number.")
    if integer:
        if int(value) != value:
            raise ValueError(f"{key} must be an integer.")
        return int(value)
    return float(value)


async def _execute_get_video_attachment_frames(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Extract timestamped frames from a bound video attachment."""
    tenant_state = getattr(request, "state", None)
    conversation_id = getattr(tenant_state, "conversation_id", None)
    if not conversation_id:
        return {
            "error": "Video attachments can only be inspected inside a chat conversation."
        }

    attachment_id = arguments.get("attachment_id")
    if not isinstance(attachment_id, str) or not attachment_id.strip():
        return {"error": "attachment_id is required."}

    try:
        frame_count = _optional_number_arg(arguments, "frame_count", integer=True)
        interval_seconds = _optional_number_arg(arguments, "interval_seconds")
        start_seconds = _optional_number_arg(arguments, "start_seconds")
        end_seconds = _optional_number_arg(arguments, "end_seconds")
    except ValueError as err:
        return {"error": str(err)}

    if frame_count is not None and interval_seconds is not None:
        return {"error": "frame_count and interval_seconds cannot be used together."}
    if frame_count is not None and not 1 <= frame_count <= 120:
        return {"error": "frame_count must be an integer between 1 and 120."}
    if interval_seconds is not None and interval_seconds <= 0:
        return {"error": "interval_seconds must be greater than 0."}

    username = None
    headers = getattr(request, "headers", None)
    if headers is not None:
        try:
            username = headers.get("remote-user")
        except Exception:
            username = None

    attachment = ChatAttachment.get_or_none(
        (ChatAttachment.id == attachment_id)
        & (ChatAttachment.conversation_id == conversation_id)
    )
    if (
        attachment is None
        or attachment.kind != "video"
        or attachment.status != "bound"
        or (username and attachment.user != username)
    ):
        return {"error": "Video attachment was not found in this conversation."}

    preview = attachment.preview if isinstance(attachment.preview, dict) else {}
    duration = preview.get("duration")
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or duration <= 0
    ):
        return {"error": "Video metadata is unavailable."}

    try:
        extraction = extract_video_frames(
            attachment.id,
            attachment.storage_path,
            float(duration),
            frame_count=frame_count,
            interval_seconds=interval_seconds,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
        )
    except (MediaProcessingError, AttachmentStorageError, ValueError) as err:
        return {"error": str(err) or "Could not extract video frames."}

    images: list[dict[str, Any]] = []
    frame_summary: list[dict[str, Any]] = []
    try:
        for index, frame in enumerate(extraction.frames, start=1):
            with open(frame.storage_path, "rb") as handle:
                data = handle.read()
            encoded = base64.b64encode(data).decode("ascii")
            images.append(
                {
                    "url": f"data:image/jpeg;base64,{encoded}",
                    "text": (
                        f"Video frame {index}/{len(extraction.frames)} "
                        f"at {frame.timestamp:.2f}s"
                    ),
                }
            )
            frame_summary.append(
                {"index": index, "timestamp": round(frame.timestamp, 3)}
            )
    except OSError:
        return {"error": "Could not read the extracted video frames."}

    return {
        "attachment_id": attachment.id,
        "kind": attachment.kind,
        "name": attachment.name,
        "duration": float(duration),
        "width": preview.get("width"),
        "height": preview.get("height"),
        "frame_count": len(extraction.frames),
        "frames": frame_summary,
        "cached": extraction.cached,
        "_image_urls": images,
    }


async def _run_get_video_attachment_frames(
    request: Request,
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Run get_video_attachment_frames."""
    return await _execute_get_video_attachment_frames(
        request, arguments, allowed_cameras
    )


register_chat_tool_implementations(
    {
        "search_objects": _run_search_objects,
        "get_categorized_object_names": _run_get_categorized_object_names,
        "find_similar_objects": _run_find_similar_objects,
        "set_camera_state": _run_set_camera_state,
        "get_camera_config": _run_get_camera_config,
        "get_camera_health": _run_get_camera_health,
        "apply_camera_trial": _run_apply_camera_trial,
        "end_camera_trial": _run_end_camera_trial,
        "create_config_patch": _run_create_config_patch,
        "get_live_context": _run_get_live_context,
        "start_camera_watch": _run_start_camera_watch,
        "stop_camera_watch": _run_stop_camera_watch,
        "get_profile_status": _run_get_profile_status,
        "get_recap": _run_get_recap,
        "get_export_cases": _run_get_export_cases,
        "create_export": _run_create_export,
        "create_report": _run_create_report,
        "create_skill": _run_create_skill,
        "update_skill": _run_update_skill,
        "delete_skill": _run_delete_skill,
        DEPLOYMENT_TOOL_NAME: _run_deploy_skill,
        "get_event_video": _run_get_event_video,
        "get_event_image": _run_get_event_image,
        "get_video_attachment_frames": _run_get_video_attachment_frames,
    }
)


async def _execute_process_skill_tool(
    tool_name: str,
    arguments: dict[str, Any],
    request: Request,
    allowed_cameras: list[str],
) -> dict[str, Any] | None:
    """Run a process skill tool call, or return None when the call is not one.

    A process skill is an ordinary read-only chat tool, so its call travels the
    same path as every other tool call: the registry implementation is looked up
    first, and only a name the registry does not know reaches this function.

    Args:
        tool_name: The tool the agent called.
        arguments: The arguments of the call.
        request: The request the call arrived with.
        allowed_cameras: The cameras the run may touch.

    Returns:
        The result of the process skill tool, or None when the tool is not the
        tool of an enabled process skill.
    """
    if not tool_name.startswith(PROCESS_SKILL_TOOL_PREFIX):
        return None

    app = getattr(request, "app", None)
    config = getattr(app, "frigate_config", None)

    if not runtime_enabled(config):
        return None

    tools = tools_of(app)

    if tools is None:
        return {"error": "The executable skill runtime is not available."}

    return await tools.call(tool_name, arguments, allowed_cameras, config)


async def _execute_tool_internal(
    tool_name: str,
    arguments: dict[str, Any],
    request: Request,
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """
    Internal helper to execute a tool and return the result as a dict.

    This is used by the chat completion endpoint to execute tools.
    """
    handler = get_tool_implementation(tool_name)

    if handler is None:
        skill_result = await _execute_process_skill_tool(
            tool_name, arguments, request, allowed_cameras
        )

        if skill_result is not None:
            return skill_result

        logger.error(
            "Tool call failed: unknown tool %r. Expected one of: %s. Arguments received: %s",
            tool_name,
            ", ".join(sorted(get_tool_implementation_names())),
            json.dumps(arguments),
        )
        return {"error": f"Unknown tool: {tool_name}"}

    return await handler(request, arguments, allowed_cameras)


async def _execute_start_camera_watch(
    request: Request,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    camera = arguments.get("camera", "").strip()
    condition = arguments.get("condition", "").strip()
    max_duration_minutes = int(arguments.get("max_duration_minutes", 60))
    max_duration_minutes = max(1, min(MAX_WATCH_MINUTES, max_duration_minutes))
    labels = arguments.get("labels") or []
    zones = arguments.get("zones") or []

    if not camera or not condition:
        return {"error": "camera and condition are required."}

    for value in (labels, zones):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return {"error": "labels and zones must be lists of strings."}

    config = request.app.frigate_config
    if camera not in config.cameras:
        return {"error": f"Camera '{camera}' not found."}

    await require_camera_access(camera, request=request)

    if zones:
        zones = _resolve_zones(zones, config, [camera])

    genai_manager = request.app.genai_manager
    chat_client = genai_manager.chat_client
    if chat_client is None or not chat_client.supports_vision:
        return {"error": "VLM watch requires a chat model with vision support."}

    try:
        job_id = start_vlm_watch_job(
            camera=camera,
            condition=condition,
            max_duration_minutes=max_duration_minutes,
            config=config,
            frame_processor=request.app.detected_frames_processor,
            genai_manager=genai_manager,
            dispatcher=request.app.dispatcher,
            labels=labels,
            zones=zones,
            username=request.headers.get("remote-user", ""),
        )
    except RuntimeError as e:
        logger.exception("Failed to start VLM watch job: %s", e)
        return {"error": "Failed to start VLM watch job."}

    return {
        "success": True,
        "job_id": job_id,
        "message": (
            f"Now watching '{camera}' for: {condition}. "
            f"You'll receive a notification when the condition is met (timeout: {max_duration_minutes} min)."
        ),
    }


def _can_cancel_watch_job(request: Request, job: VLMWatchJob) -> bool:
    """Admins can cancel any watch job; other users only jobs they started."""
    role = request.headers.get("remote-role", "viewer")
    username = request.headers.get("remote-user", "")
    return role == "admin" or username == job.username


def _execute_stop_camera_watch(request: Request) -> dict[str, Any]:
    job = get_vlm_watch_job()
    if job is not None and not _can_cancel_watch_job(request, job):
        return {"success": False, "message": "Not authorized to cancel this watch job."}

    cancelled = stop_vlm_watch_job()
    if cancelled:
        return {"success": True, "message": "Watch job cancelled."}
    return {"success": False, "message": "No active watch job to cancel."}


def _execute_get_profile_status(request: Request) -> dict[str, Any]:
    """Return profile status including active profile and activation timestamps."""
    profile_manager = getattr(request.app, "profile_manager", None)
    if profile_manager is None:
        return {"error": "Profile manager is not available."}

    info = profile_manager.get_profile_info()

    # Convert timestamps to human-readable local times inline
    last_activated = {}
    for name, ts in info.get("last_activated", {}).items():
        try:
            dt = datetime.fromtimestamp(ts)
            last_activated[name] = dt.strftime("%Y-%m-%d %I:%M:%S %p")
        except (TypeError, ValueError, OSError):
            last_activated[name] = str(ts)

    return {
        "active_profile": info.get("active_profile"),
        "profiles": info.get("profiles", []),
        "last_activated": last_activated,
    }


def _execute_get_recap(
    arguments: dict[str, Any],
    allowed_cameras: list[str],
) -> dict[str, Any]:
    """Fetch review segments with GenAI metadata for a time period."""
    from functools import reduce

    from peewee import operator

    from myVision.models import ReviewSegment

    after_str = arguments.get("after")
    before_str = arguments.get("before")

    def _parse_as_local_timestamp(s: str):
        s = s.replace("Z", "").strip()[:19]
        dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
        return time.mktime(dt.timetuple())

    try:
        after = _parse_as_local_timestamp(after_str)
    except (ValueError, AttributeError, TypeError):
        return {"error": f"Invalid 'after' timestamp: {after_str}"}

    try:
        before = _parse_as_local_timestamp(before_str)
    except (ValueError, AttributeError, TypeError):
        return {"error": f"Invalid 'before' timestamp: {before_str}"}

    cameras = arguments.get("cameras", "all")
    if cameras != "all":
        requested = set(cameras.split(","))
        camera_list = list(requested.intersection(allowed_cameras))
        if not camera_list:
            return {"events": [], "message": "No accessible cameras matched."}
    else:
        camera_list = allowed_cameras

    clauses = [
        (ReviewSegment.start_time < before)
        & ((ReviewSegment.end_time.is_null(True)) | (ReviewSegment.end_time > after)),
        (ReviewSegment.camera << camera_list),
    ]

    severity_filter = arguments.get("severity")
    if severity_filter:
        clauses.append(ReviewSegment.severity == severity_filter)

    try:
        rows = (
            ReviewSegment.select(
                ReviewSegment.camera,
                ReviewSegment.start_time,
                ReviewSegment.end_time,
                ReviewSegment.severity,
                ReviewSegment.data,
            )
            .where(reduce(operator.and_, clauses))
            .order_by(ReviewSegment.start_time.asc())
            .limit(100)
            .dicts()
            .iterator()
        )

        events: list[dict[str, Any]] = []

        for row in rows:
            data = row.get("data") or {}
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except json.JSONDecodeError:
                    data = {}

            camera = row["camera"]
            event: dict[str, Any] = {
                "camera": camera.replace("_", " ").title(),
                "severity": row.get("severity", "detection"),
            }

            # Include GenAI metadata when available
            metadata = data.get("metadata")
            if metadata and isinstance(metadata, dict):
                if metadata.get("title"):
                    event["title"] = metadata["title"]
                if metadata.get("scene"):
                    event["description"] = metadata["scene"]
                threat = metadata.get("potential_threat_level")
                if threat is not None:
                    threat_labels = {
                        0: "normal",
                        1: "needs_review",
                        2: "security_concern",
                    }
                    event["threat_level"] = threat_labels.get(threat, str(threat))

            # Only include objects/zones/audio when there's no GenAI description
            # to keep the payload concise — the description already covers these
            if "description" not in event:
                objects = data.get("objects", [])
                if objects:
                    event["objects"] = objects
                zones = data.get("zones", [])
                if zones:
                    event["zones"] = zones
                audio = data.get("audio", [])
                if audio:
                    event["audio"] = audio

            start_ts = row.get("start_time")
            end_ts = row.get("end_time")
            if start_ts is not None:
                try:
                    event["time"] = datetime.fromtimestamp(start_ts).strftime(
                        "%I:%M %p"
                    )
                except (TypeError, ValueError, OSError):
                    pass
            if end_ts is not None and start_ts is not None:
                try:
                    event["duration_seconds"] = round(end_ts - start_ts)
                except (TypeError, ValueError):
                    pass

            events.append(event)

        if not events:
            return {
                "events": [],
                "message": "No activity was found during this time period.",
            }

        return {"events": events}
    except Exception as e:
        logger.exception("Error executing get_recap: %s", e)
        return {"error": "Failed to fetch recap data."}


async def _execute_pending_tools(
    pending_tool_calls: list[dict[str, Any]],
    request: Request,
    allowed_cameras: list[str],
    decisions: dict[str, str] | None = None,
    failed_calls: list[str] | None = None,
    timings: dict[str, int] | None = None,
) -> tuple[list[ToolCall], list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute tool calls using this module's patchable internal executor."""
    return await execute_pending_tools(
        pending_tool_calls,
        request,
        allowed_cameras,
        executor=_execute_tool_internal,
        decisions=decisions,
        failed_calls=failed_calls,
        timings=timings,
    )


@router.post(
    "/chat/completion",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Chat completion with tool calling",
    description=(
        "Send a chat message to the configured GenAI provider with tool calling support. "
        "The LLM can call Frigate tools to answer questions about your cameras and events. "
        "The server owns the conversation, so send the conversation_id returned by the "
        "previous response together with the new message."
    ),
)
async def chat_completion(
    request: Request,
    body: ChatCompletionRequest = Body(...),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """
    Chat completion endpoint with tool calling support.

    This endpoint:
    1. Resolves the conversation, creating one when no id is given
    2. Loads the stored transcript and prepends the system prompt
    3. Stores the new message and sends the transcript + tools to the LLM
    4. Handles tool_calls if present
    5. Executes tools, stores their results and sends them back to the LLM
    6. Repeats until final answer
    7. Returns the response, including the conversation_id, to the user
    """
    genai_client = request.app.genai_manager.chat_client
    if not genai_client:
        return JSONResponse(
            content={
                "error": "GenAI is not configured. Please configure a GenAI provider in your myVision config.",
            },
            status_code=400,
        )

    # Reject malformed input before touching the database so an invalid
    # request never leaves an empty conversation behind.
    if body.message is not None and body.message.role != "user":
        return JSONResponse(
            content={
                "error": "Only user messages can be appended to a conversation.",
            },
            status_code=400,
        )

    username = _request_username(request)
    if body.attachment_ids and body.message is None:
        return JSONResponse(
            content={"error": "attachment_ids require a user message."},
            status_code=400,
        )

    attachments = []
    if body.attachment_ids:
        try:
            attachments = await asyncio.to_thread(
                validate_attachment_ids, username, body.attachment_ids
            )
        except AttachmentBindingError as err:
            return JSONResponse(
                content={"error": str(err)}, status_code=err.status_code
            )

    message_content = (
        build_user_message_content(body.message.content, attachments)
        if body.message is not None
        else None
    )

    if attachments:
        if not model_supports_vision(genai_client, body.model):
            return JSONResponse(
                content={
                    "error": "The selected chat model does not support image or video input.",
                },
                status_code=400,
            )
        try:
            await asyncio.to_thread(
                expand_attachments_for_model,
                [{"role": "user", "content": message_content}],
            )
        except AttachmentExpansionError as err:
            return JSONResponse(content={"error": str(err)}, status_code=400)

    conversation_row = await asyncio.to_thread(
        _resolve_conversation, body.conversation_id, username
    )
    conversation_id = conversation_row.id

    # Tools that create artifacts need the conversation context. The server
    # resolves it, so a client cannot point tools at another conversation.
    state = getattr(request, "state", None)
    if state is None:
        state = SimpleNamespace()
        request.state = state
    state.conversation_id = conversation_id

    config = request.app.frigate_config
    enabled_allowed_cameras = semantic_search_enabled_cameras(config, allowed_cameras)
    semantic_search_enabled = bool(
        is_semantic_search_enabled(config) and enabled_allowed_cameras
    )
    attribute_classifications = get_attribute_classifications(config)
    tools = get_tool_definitions(
        semantic_search_enabled=semantic_search_enabled,
        attribute_classifications=attribute_classifications,
        embeddings_language=_embeddings_language(config),
        skill_deployment_enabled=deployment_enabled(config),
    )
    # A process skill is an ordinary read-only tool next to the chat tools, and
    # only while the executable skill runtime is enabled.
    tools = tools + process_skill_tool_definitions(config)
    write_tools = get_write_tool_names(tools)
    llm_tools = strip_tool_access(tools)
    always_allowed = await asyncio.to_thread(_always_allowed_tools, username)

    # The server owns the transcript. The system prompt is rebuilt from the
    # timestamp frozen when the conversation was created so its prefix stays
    # byte-identical across turns.
    conversation: list[dict[str, Any]] = [
        _chat_system_message(
            config=config,
            allowed_cameras=allowed_cameras,
            semantic_search_enabled=semantic_search_enabled,
            attribute_classifications=attribute_classifications,
            frozen_at=conversation_row.frozen_at,
        )
    ]
    conversation.extend(
        await asyncio.to_thread(_load_conversation_messages, conversation_id)
    )

    tool_iterations = 0
    tool_calls: list[ToolCall] = []
    max_iterations = body.max_tool_iterations

    # Resume after an approval pause: run the tail's tool calls (honoring the
    # client's decisions) before asking the model for anything new.
    resume_pending = _pending_tool_calls_from_tail(conversation)

    run_id = uuid.uuid4().hex
    recorder = TraceRecorder()
    pending_message_id: str | None = None

    if resume_pending:
        # A resumed conversation continues the run that paused, and its tool
        # blocks belong to the assistant message that requested the calls.
        stored_run_id = await asyncio.to_thread(
            _stored_run_id, conversation_id, [tc["id"] for tc in resume_pending]
        )

        if stored_run_id is not None:
            run_id = stored_run_id

        pending_message_id = await asyncio.to_thread(_tail_message_id, conversation_id)

    state.run_id = run_id

    async def _store_blocks(blocks: list[TraceBlock], message_id: str | None) -> None:
        """Store finished blocks with the message they belong to."""
        if blocks:
            await asyncio.to_thread(
                store_trace_blocks, conversation_id, blocks, message_id
            )

    def _thought_blocks(reasoning: str | None) -> list[TraceBlock]:
        """Return the thinking block of one model call, when it produced one."""
        if not reasoning:
            return []

        block = recorder.start("thought")
        recorder.append(block.id, reasoning)
        return [recorder.finish(block.id)]

    async def _run_pending_tools(
        pending_tool_calls: list[dict[str, Any]],
        tool_blocks: dict[str, TraceBlock] | None = None,
    ) -> tuple[
        list[ToolCall], list[dict[str, Any]], list[dict[str, Any]], list[TraceBlock]
    ]:
        """Run the calls of one iteration and record what happened to them.

        Args:
            pending_tool_calls: The calls of one iteration.
            tool_blocks: The blocks already started for these calls, keyed by
                call id. Streaming starts them first so the client sees them
                while the tools run; otherwise they are started here.

        Returns:
            The executed calls, the tool results, the extra messages to inject
            after them, and the closed tool blocks.
        """
        await asyncio.to_thread(
            _record_approval_decisions,
            conversation_id,
            {
                tc["id"]: (
                    "rejected"
                    if body.tool_decisions.get(tc["id"]) == "reject"
                    else "approved"
                )
                for tc in pending_tool_calls
            },
        )

        if tool_blocks is None:
            tool_blocks = _start_tool_blocks(
                recorder, pending_tool_calls, body.tool_decisions
            )

        failed_calls: list[str] = []
        timings: dict[str, int] = {}
        executed_calls, tool_results, extra_msgs = await _execute_pending_tools(
            pending_tool_calls,
            request,
            allowed_cameras,
            decisions=body.tool_decisions,
            failed_calls=failed_calls,
            timings=timings,
        )
        await asyncio.to_thread(
            _record_approval_failures, conversation_id, failed_calls
        )
        blocks = _finish_tool_blocks(
            recorder, tool_blocks, tool_results, timings, failed_calls
        )
        await _store_blocks(blocks, pending_message_id)
        return executed_calls, tool_results, extra_msgs, blocks

    harness_model = request.app.genai_manager.chat_model_override(body.model)
    harness = chat_harness.resolve_harness_settings(config, model=harness_model)
    harness_notice: ChatNotice | None = None

    new_message: dict[str, Any] | None = None
    if body.message is not None:
        new_message = {"role": "user", "content": message_content}
    elif resume_pending is None:
        # A harness run keeps its approvals out of the transcript, so the tail
        # alone cannot tell that the conversation is waiting for a decision.
        harness_paused = harness is not None and (
            await asyncio.to_thread(chat_harness.paused_calls, conversation_id)
            is not None
        )

        if not harness_paused:
            return JSONResponse(
                content={
                    "error": "A message is required unless the conversation is paused waiting for tool approvals.",
                },
                status_code=400,
            )

    if harness is not None:
        fallback = chat_harness.Fallback()
        delegated = await chat_harness.complete(
            request=request,
            body=body,
            settings=harness,
            conversation_id=conversation_id,
            username=username,
            allowed_cameras=allowed_cameras,
            conversation=conversation,
            new_message=new_message,
            attachment_ids=body.attachment_ids,
            fallback=fallback,
        )

        if delegated is not None:
            return delegated

        if fallback.reason != chat_harness.REASON_BUILTIN_PAUSE:
            # The agent could not answer this request, so the built-in loop
            # takes over and the client is told that agent mode was not used.
            harness_notice = ChatNotice(
                code=chat_harness.HARNESS_UNAVAILABLE_CODE,
                message=chat_harness.HARNESS_UNAVAILABLE_MESSAGE,
            )

    if new_message is None and resume_pending is None:
        # The request answered the approvals of a harness run that the harness
        # could not continue, and the built-in loop has no calls of its own to
        # resume, so no model call is made and the run stays paused.
        return JSONResponse(
            content={
                "error": "The paused agent run could not be resumed. Send a new message to start over.",
            },
            status_code=503,
        )

    if new_message is not None and resume_pending:
        # The client moved on without deciding, so decline the paused calls to
        # keep the stored transcript valid for the provider.
        await asyncio.to_thread(
            _record_approval_decisions,
            conversation_id,
            {tc["id"]: "rejected" for tc in resume_pending},
        )
        (
            _declined_calls,
            declined_results,
            declined_extra,
        ) = await _execute_pending_tools(
            resume_pending,
            request,
            allowed_cameras,
            decisions={tc["id"]: "reject" for tc in resume_pending},
        )
        await asyncio.to_thread(
            _append_messages, conversation_id, declined_results + declined_extra
        )
        conversation.extend(declined_results)
        conversation.extend(declined_extra)
        resume_pending = None
        pending_message_id = None

    if new_message is not None:
        await asyncio.to_thread(
            _append_messages,
            conversation_id,
            [new_message],
            attachment_ids=body.attachment_ids,
            username=username,
        )
        conversation.append(new_message)

    logger.debug(
        f"Starting chat completion for conversation {conversation_id} with "
        f"{len(conversation)} message(s), {len(tools)} tool(s) available, "
        f"max_iterations={max_iterations}"
    )

    # True LLM streaming when client supports it and stream requested
    if body.stream and hasattr(genai_client, "chat_with_tools_stream"):
        stream_iterations = 0
        preserve_trials = False

        async def _stream_body_llm():
            nonlocal conversation, stream_iterations, pending_message_id
            nonlocal preserve_trials
            pending: list[dict[str, Any]] | None = resume_pending
            sent_artifacts: set[str] = set()
            created_artifacts: list[str] = []

            def _emit(payload: dict[str, Any]) -> bytes:
                return json.dumps(payload).encode("utf-8") + b"\n"

            def _emit_chain(extra: list[dict[str, Any]] | None = None) -> bytes:
                # Return the full conversation (including the system message) so
                # the client can render it. The server keeps the authoritative
                # copy, so the client must not send it back.
                return _emit(
                    {"type": "messages", "messages": conversation + (extra or [])}
                )

            async def _finish_thought(
                block: TraceBlock | None,
                message_id: str | None,
                status: str = "complete",
            ) -> bytes | None:
                """Store the thinking of one model call once it is over.

                Returns:
                    The chunk that closes the block, or None when the call
                    produced no thinking.
                """
                if block is None:
                    return None

                recorder.finish(block.id, status=status)
                await _store_blocks([block], message_id)
                return _emit(trace_end_chunk(block))

            yield _emit({"type": "conversation", "conversation_id": conversation_id})

            if harness_notice is not None:
                yield _emit(
                    {
                        "type": "notice",
                        "code": harness_notice.code,
                        "message": harness_notice.message,
                    }
                )

            while stream_iterations < max_iterations:
                if await request.is_disconnected():
                    logger.debug("Client disconnected, stopping chat stream")
                    return

                if pending is None:
                    logger.debug(
                        f"Streaming LLM (iteration {stream_iterations + 1}/{max_iterations}) "
                        f"with {len(conversation)} message(s)"
                    )
                    thought_block: TraceBlock | None = None
                    expanded_messages = await asyncio.to_thread(
                        expand_attachments_for_model, conversation
                    )
                    async for event in genai_client.chat_with_tools_stream(
                        messages=expanded_messages,
                        tools=llm_tools if llm_tools else None,
                        tool_choice="auto",
                        enable_thinking=body.enable_thinking,
                        model=body.model,
                    ):
                        if await request.is_disconnected():
                            logger.debug("Client disconnected, stopping chat stream")
                            return
                        kind, value = event
                        if kind == "content_delta":
                            yield _emit({"type": "content", "delta": value})
                        elif kind == "reasoning_delta":
                            if thought_block is None:
                                thought_block = recorder.start("thought")
                                yield _emit(trace_start_chunk(thought_block))

                            recorder.append(thought_block.id, value)
                            yield _emit(trace_delta_chunk(thought_block.id, value))
                            yield _emit({"type": "reasoning", "delta": value})
                        elif kind == "stats":
                            yield _emit({"type": "stats", **value})
                        elif kind == "message":
                            msg = value
                            if msg.get("finish_reason") == "error":
                                chunk = await _finish_thought(
                                    thought_block, None, "failed"
                                )
                                if chunk is not None:
                                    yield chunk
                                yield _emit(
                                    {
                                        "type": "error",
                                        "error": "An error occurred while processing your request.",
                                    }
                                )
                                return
                            requested = msg.get("tool_calls")
                            if requested:
                                requested = _with_server_ids(requested)
                                stream_iterations += 1
                                assistant_message = (
                                    build_assistant_message_for_conversation(
                                        msg.get("content"), requested
                                    )
                                )
                                conversation.append(assistant_message)
                                message_ids = await asyncio.to_thread(
                                    _append_messages,
                                    conversation_id,
                                    [assistant_message],
                                )
                                pending_message_id = (
                                    message_ids[0] if message_ids else None
                                )
                                chunk = await _finish_thought(
                                    thought_block, pending_message_id
                                )
                                if chunk is not None:
                                    yield chunk
                                pending = requested
                                break
                            # Streaming never appends the final assistant message
                            # to the conversation, so add it to the chain.
                            final_message = {
                                "role": "assistant",
                                "content": msg.get("content"),
                            }
                            message_ids = await asyncio.to_thread(
                                _append_messages,
                                conversation_id,
                                [final_message],
                            )
                            if message_ids:
                                await asyncio.to_thread(
                                    bind_artifacts_to_message,
                                    created_artifacts,
                                    message_ids[0],
                                )
                            chunk = await _finish_thought(
                                thought_block,
                                message_ids[0] if message_ids else None,
                            )
                            if chunk is not None:
                                yield chunk
                            yield _emit_chain(extra=[final_message])
                            yield _emit({"type": "done"})
                            return
                    if pending is None:
                        # The stream ended without a final message; nothing
                        # more to run.
                        chunk = await _finish_thought(thought_block, None, "failed")
                        if chunk is not None:
                            yield chunk
                        break

                awaiting = _tool_calls_awaiting_approval(
                    pending, body, write_tools, always_allowed
                )
                if awaiting:
                    # Pause before running write tools. The client shows the
                    # calls, collects decisions, and resends the conversation_id
                    # with its decisions; the paused calls are stored so they
                    # survive a refresh.
                    await asyncio.to_thread(
                        _store_pending_approvals, conversation_id, run_id, awaiting
                    )
                    yield _emit_chain()
                    yield _emit({"type": "approval_required", "tool_calls": awaiting})
                    yield _emit({"type": "done"})
                    preserve_trials = True
                    return

                if await request.is_disconnected():
                    logger.debug("Client disconnected before tool execution")
                    return

                # Open a block per call before it runs so the client can show
                # the tool as running, then close each one with what happened.
                tool_blocks = _start_tool_blocks(recorder, pending, body.tool_decisions)

                for block in tool_blocks.values():
                    yield _emit(trace_start_chunk(block))

                (
                    _executed_calls,
                    tool_results,
                    extra_msgs,
                    finished_blocks,
                ) = await _run_pending_tools(pending, tool_blocks)

                for block in finished_blocks:
                    yield _emit(trace_end_chunk(block))

                for result in tool_results:
                    payload = artifact_payload_from_result(result)
                    if payload is None or payload["id"] in sent_artifacts:
                        continue

                    sent_artifacts.add(payload["id"])
                    created_artifacts.append(payload["id"])
                    yield _emit(artifact_chunk_from_payload(payload))

                await asyncio.to_thread(
                    _append_messages, conversation_id, tool_results + extra_msgs
                )
                conversation.extend(tool_results)
                conversation.extend(extra_msgs)
                pending = None
                pending_message_id = None
                # Emit the running chain so the client can render tool
                # calls live. The server stores them, so the client does not
                # need to send them back.
                yield _emit_chain()

            yield _emit_chain()
            if stream_iterations >= max_iterations:
                # Without this the turn ends on tool results with no answer,
                # and the client has nothing to tell the user.
                logger.warning(
                    "Max tool iterations (%d) reached in chat stream", max_iterations
                )
                yield _emit(
                    {
                        "type": "error",
                        "error": "I reached the maximum number of tool call iterations. Please try rephrasing your question.",
                    }
                )
            yield _emit({"type": "done"})

        async def stream_body_llm():
            try:
                async for chunk in _stream_body_llm():
                    yield chunk
            finally:
                if not preserve_trials:
                    _rollback_trials_for_run(request, run_id)

        return StreamingResponse(
            stream_body_llm(),
            media_type="application/x-ndjson",
            headers={"X-Accel-Buffering": "no"},
        )

    preserve_trials = False
    try:
        pending_tool_calls = resume_pending
        created_artifacts: list[str] = []
        while tool_iterations < max_iterations:
            if pending_tool_calls is None:
                logger.debug(
                    f"Calling LLM (iteration {tool_iterations + 1}/{max_iterations}) "
                    f"with {len(conversation)} message(s) in conversation"
                )
                expanded_messages = await asyncio.to_thread(
                    expand_attachments_for_model, conversation
                )
                response = await asyncio.to_thread(
                    genai_client.chat_with_tools,
                    messages=expanded_messages,
                    tools=llm_tools if llm_tools else None,
                    tool_choice="auto",
                    enable_thinking=body.enable_thinking,
                    model=body.model,
                )

                if response.get("finish_reason") == "error":
                    logger.error("GenAI client returned an error")
                    return JSONResponse(
                        content={
                            "error": "An error occurred while processing your request.",
                        },
                        status_code=500,
                    )

                pending_tool_calls = response.get("tool_calls")
                if pending_tool_calls:
                    pending_tool_calls = _with_server_ids(pending_tool_calls)
                assistant_message = build_assistant_message_for_conversation(
                    response.get("content"), pending_tool_calls
                )
                conversation.append(assistant_message)
                message_ids = await asyncio.to_thread(
                    _append_messages, conversation_id, [assistant_message]
                )
                pending_message_id = message_ids[0] if message_ids else None
                if not pending_tool_calls and created_artifacts:
                    await asyncio.to_thread(
                        bind_artifacts_to_message,
                        created_artifacts,
                        pending_message_id,
                    )
                thought_blocks = _thought_blocks(response.get("reasoning"))
                await _store_blocks(thought_blocks, pending_message_id)

                if not pending_tool_calls:
                    logger.debug(
                        f"Chat completion finished with final answer (iterations: {tool_iterations})"
                    )
                    final_content = response.get("content") or ""

                    if body.stream:
                        chain = list(conversation)

                        async def stream_body() -> Any:
                            def _emit(payload: dict[str, Any]) -> bytes:
                                return json.dumps(payload).encode("utf-8") + b"\n"

                            yield _emit(
                                {
                                    "type": "conversation",
                                    "conversation_id": conversation_id,
                                }
                            )

                            if harness_notice is not None:
                                yield _emit(
                                    {
                                        "type": "notice",
                                        "code": harness_notice.code,
                                        "message": harness_notice.message,
                                    }
                                )

                            yield _emit({"type": "messages", "messages": chain})
                            # The underlying client did not stream, so replay
                            # every block of the run up front: one thinking
                            # block per model call, then the tool blocks.
                            for block in recorder.blocks():
                                yield _emit(trace_start_chunk(block))

                                if block.content:
                                    if block.kind == "thought":
                                        yield _emit(
                                            {
                                                "type": "reasoning",
                                                "delta": block.content,
                                            }
                                        )

                                    yield _emit(
                                        trace_delta_chunk(block.id, block.content)
                                    )

                                yield _emit(trace_end_chunk(block))
                            # Stream content in word-sized chunks for smooth UX
                            for part in chunk_content(final_content):
                                yield _emit({"type": "content", "delta": part})
                            yield _emit({"type": "done"})

                        return StreamingResponse(
                            stream_body(),
                            media_type="application/x-ndjson",
                        )

                    return JSONResponse(
                        content=ChatCompletionResponse(
                            conversation_id=conversation_id,
                            message=ChatMessageResponse(
                                role="assistant",
                                content=final_content,
                                reasoning=response.get("reasoning"),
                                tool_calls=None,
                            ),
                            finish_reason=response.get("finish_reason", "stop"),
                            tool_iterations=tool_iterations,
                            tool_calls=tool_calls,
                            notice=harness_notice,
                            messages=list(conversation),
                        ).model_dump(),
                    )

                tool_iterations += 1
                logger.debug(
                    f"Tool calls detected (iteration {tool_iterations}/{max_iterations}): "
                    f"{len(pending_tool_calls)} tool(s) to execute"
                )

            awaiting = _tool_calls_awaiting_approval(
                pending_tool_calls, body, write_tools, always_allowed
            )
            if awaiting:
                # Pause before running write tools; the client resends the
                # conversation_id with its decisions to continue. The paused
                # calls are stored so they survive a refresh.
                await asyncio.to_thread(
                    _store_pending_approvals, conversation_id, run_id, awaiting
                )
                preserve_trials = True
                return JSONResponse(
                    content=ChatCompletionResponse(
                        conversation_id=conversation_id,
                        message=ChatMessageResponse(
                            role="assistant",
                            content=None,
                            tool_calls=[ToolCallInvocation(**tc) for tc in awaiting],
                        ),
                        finish_reason="approval_required",
                        tool_iterations=tool_iterations,
                        tool_calls=tool_calls,
                        notice=harness_notice,
                        messages=list(conversation),
                    ).model_dump(),
                )

            (
                executed_calls,
                tool_results,
                extra_msgs,
                _finished_tool_blocks,
            ) = await _run_pending_tools(pending_tool_calls)
            tool_calls.extend(executed_calls)
            for result in tool_results:
                payload = artifact_payload_from_result(result)
                if payload is not None and payload["id"] not in created_artifacts:
                    created_artifacts.append(payload["id"])
            await asyncio.to_thread(
                _append_messages, conversation_id, tool_results + extra_msgs
            )
            conversation.extend(tool_results)
            conversation.extend(extra_msgs)
            pending_tool_calls = None
            pending_message_id = None
            logger.debug(
                f"Added {len(tool_results)} tool result(s) to conversation. "
                f"Continuing with next LLM call..."
            )

        logger.warning(
            f"Max tool iterations ({max_iterations}) reached. Returning partial response."
        )
        return JSONResponse(
            content=ChatCompletionResponse(
                conversation_id=conversation_id,
                message=ChatMessageResponse(
                    role="assistant",
                    content="I reached the maximum number of tool call iterations. Please try rephrasing your question.",
                    tool_calls=None,
                ),
                finish_reason="length",
                tool_iterations=tool_iterations,
                tool_calls=tool_calls,
                notice=harness_notice,
                messages=list(conversation),
            ).model_dump(),
        )

    except Exception as e:
        logger.exception(f"Error in chat completion: {e}")
        return JSONResponse(
            content={
                "error": "An error occurred while processing your request.",
            },
            status_code=500,
        )
    finally:
        if not preserve_trials:
            _rollback_trials_for_run(request, run_id)


# ---------------------------------------------------------------------------
# VLM Monitor endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/vlm/monitor",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Start a VLM watch job",
    description=(
        "Start monitoring a camera with the vision provider. "
        "The VLM analyzes live frames until the specified condition is met, "
        "then sends a notification. Only one watch job can run at a time."
    ),
)
async def start_vlm_monitor(
    request: Request,
    body: VLMMonitorRequest,
) -> JSONResponse:
    config = request.app.frigate_config
    genai_manager = request.app.genai_manager

    if body.camera not in config.cameras:
        return JSONResponse(
            content={"success": False, "message": f"Camera '{body.camera}' not found."},
            status_code=404,
        )

    await require_camera_access(body.camera, request=request)

    chat_client = genai_manager.chat_client
    if chat_client is None or not chat_client.supports_vision:
        return JSONResponse(
            content={
                "success": False,
                "message": "VLM watch requires a chat model with vision support.",
            },
            status_code=400,
        )

    try:
        job_id = start_vlm_watch_job(
            camera=body.camera,
            condition=body.condition,
            max_duration_minutes=body.max_duration_minutes,
            config=config,
            frame_processor=request.app.detected_frames_processor,
            genai_manager=genai_manager,
            dispatcher=request.app.dispatcher,
            labels=body.labels,
            zones=body.zones,
            username=request.headers.get("remote-user", ""),
        )
    except RuntimeError as e:
        logger.exception("Failed to start VLM watch job: %s", e)
        return JSONResponse(
            content={"success": False, "message": "Failed to start VLM watch job."},
            status_code=409,
        )

    return JSONResponse(
        content={"success": True, "job_id": job_id},
        status_code=201,
    )


@router.get(
    "/vlm/monitor",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get current VLM watch job",
    description="Returns the current (or most recently completed) VLM watch job.",
)
async def get_vlm_monitor(request: Request) -> JSONResponse:
    job = get_vlm_watch_job()
    if job is None:
        return JSONResponse(content={"active": False}, status_code=200)

    role = request.headers.get("remote-role", "viewer")
    username = request.headers.get("remote-user", "")

    # Admin and the job's creator always see the job. Other users only see it
    # if they have access to the camera being watched; otherwise hide it.
    if role != "admin" and username != job.username:
        try:
            await require_camera_access(job.camera, request=request)
        except HTTPException:
            return JSONResponse(content={"active": False}, status_code=200)

    return JSONResponse(content={"active": True, **job.to_dict()}, status_code=200)


@router.delete(
    "/vlm/monitor",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Cancel the current VLM watch job",
    description="Cancels the running watch job if one exists.",
)
async def cancel_vlm_monitor(request: Request) -> JSONResponse:
    job = get_vlm_watch_job()
    if job is None:
        return JSONResponse(
            content={"success": False, "message": "No active watch job to cancel."},
            status_code=404,
        )

    if not _can_cancel_watch_job(request, job):
        return JSONResponse(
            content={
                "success": False,
                "message": "Not authorized to cancel this watch job.",
            },
            status_code=403,
        )

    cancelled = stop_vlm_watch_job()
    if not cancelled:
        return JSONResponse(
            content={"success": False, "message": "No active watch job to cancel."},
            status_code=404,
        )
    return JSONResponse(content={"success": True}, status_code=200)
