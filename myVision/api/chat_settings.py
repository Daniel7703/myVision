"""Admin-only chat agent settings: skills, status, and probes."""

import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from myVision.api.auth import require_role
from myVision.api.chat_harness import (
    HarnessClient,
    HarnessError,
    resolve_harness_settings,
)
from myVision.api.defs.tags import Tags
from myVision.config.chat import ChatModelConfig, ChatRuntimeConfig
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.genai.agent_skill_store import log_skill_action
from myVision.genai.agent_skills import (
    Skill,
    SkillParameterError,
    default_roots,
    discover_skills,
)
from myVision.genai.skill_capabilities import capability_hints
from myVision.genai.skill_deployment import deployment_status
from myVision.genai.skill_parameter_store import (
    INVALID_CODES,
    SkillParameterStoreError,
    validate_skill_name,
    write_parameter_values,
)
from myVision.genai.skill_tools import (
    ProcessSkillTools,
    process_skill_unavailable_reason,
    tools_of,
)
from myVision.util.builtin import clean_camera_user_pass

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.chat])

PROBE_TIMEOUT_SECONDS = 10.0
MAX_ERROR_LENGTH = 400

# Registry statuses. A prompt skill is valid once it loaded. A process skill
# also needs the executable skill runtime, so it is reported as unavailable
# with a readable reason until the runtime can serve it.
STATUS_VALID = "valid"
STATUS_UNAVAILABLE = "unavailable"


class HarnessProbeBody(BaseModel):
    """Temporary settings for one harness connection and model probe."""

    url: str = Field(description="Harness base URL to test.")
    model: ChatModelConfig | None = Field(
        default=None,
        description="Temporary model to probe. Omit to test the connection only.",
    )
    runtime: ChatRuntimeConfig | None = Field(
        default=None,
        description="Temporary runtime parameters to include in the model probe.",
    )


class SkillParametersBody(BaseModel):
    """The parameter values an admin saves for one skill."""

    values: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "The values to save, keyed by parameter name. A value of null removes "
            "the saved value of that parameter."
        ),
    )


def _sanitize(message: str, *secrets: str) -> str:
    """Remove credentials from a harness error message."""
    text = clean_camera_user_pass(str(message or ""))

    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")

    text = re.sub(
        r"(?i)(api[_-]?key|authorization|bearer|token|secret)"
        r"(\s*[:=]\s*)\S+",
        r"\1\2***",
        text,
    )
    return text[:MAX_ERROR_LENGTH]


def _operator(request: Request) -> str:
    """Return the operator name for audit logs."""
    return request.headers.get("remote-user", "") or "unknown"


def _audit_name(name: Any) -> str:
    """Return a skill name that is safe to write into a log line."""
    cleaned = "".join(char for char in str(name) if char.isprintable())

    return cleaned[:64]


def _parameter_failure(
    operator: str, name: Any, reason: str, status_code: int
) -> JSONResponse:
    """Return a refused parameter write and record it in the audit log.

    Args:
        operator: The authenticated user.
        name: The skill the write was for.
        reason: The readable reason, which never repeats a value.
        status_code: The status of the response.

    Returns:
        The response, without a value, a path or anything private to a skill.
    """
    message = _sanitize(reason)

    log_skill_action(
        "set_parameters",
        operator=operator,
        name=_audit_name(name),
        success=False,
        reason=message,
    )

    return JSONResponse(
        status_code=status_code,
        content={"success": False, "message": message},
    )


def _registry_status(
    skill: Skill, config: Any, tools: ProcessSkillTools | None
) -> tuple[str, str | None]:
    """Return the registry status of a valid skill and why it is not valid.

    A prompt skill is valid once it loaded. A process skill also needs the
    executable skill runtime, so its status overlays what the runtime knows
    about the skill.

    Args:
        skill: The validated skill.
        config: The Frigate config, or None when it is not available.
        tools: The process skill tools of this app, or None when it has none.

    Returns:
        The status, and the readable reason when the skill is not usable.
    """
    if skill.kind == "prompt":
        return STATUS_VALID, None

    reason = process_skill_unavailable_reason(config, skill, tools)

    if reason is None:
        return STATUS_VALID, None

    return STATUS_UNAVAILABLE, _sanitize(reason)


def _registry_payload(
    skill: Skill, config: Any, tools: ProcessSkillTools | None
) -> dict[str, Any]:
    """Return the read-only registry information of a valid skill.

    Args:
        skill: The validated skill.
        config: The Frigate config, or None when it is not available.
        tools: The process skill tools of this app, or None when it has none.

    Returns:
        Where the skill comes from, its status, what it declares, and the
        hints its declared capabilities add up to. The hints come from the
        Frigate-side catalog, never from the skill itself.
    """
    status, reason = _registry_status(skill, config, tools)
    hints = capability_hints(skill.capabilities)

    return {
        "source": skill.source,
        "status": status,
        "status_reason": reason,
        "version": skill.version,
        "capabilities": list(skill.capabilities),
        "platform_hints": list(hints.platform),
        "dependency_hints": list(hints.dependencies),
        "unlockable_ui_items": list(hints.ui_items),
    }


def _skill_entry(
    skill: Skill, config: Any, tools: ProcessSkillTools | None
) -> dict[str, Any]:
    """Return one valid skill with its registry information.

    Args:
        skill: The validated skill.
        config: The Frigate config, or None when it is not available.
        tools: The process skill tools of this app, or None when it has none.

    Returns:
        The skill without its body, its directory or anything else that is
        private to it, with the latest deployment status of the skill.
        Declared parameters are only returned for a skill that declares them.
    """
    entry: dict[str, Any] = {
        "name": skill.name,
        "description": skill.description,
        "source": skill.source,
        "kind": skill.kind,
        "registry": _registry_payload(skill, config, tools),
        "deployment": deployment_status(skill),
    }

    if skill.parameters:
        entry["parameters"] = [parameter.as_dict() for parameter in skill.parameters]

    return entry


def _skill_payload(config: Any, tools: ProcessSkillTools | None) -> dict[str, Any]:
    """Return the discovered skills without their bodies or roots."""
    found = discover_skills(default_roots())

    return {
        "skills": [_skill_entry(skill, config, tools) for skill in found.skills],
        "problems": [
            {
                "name": problem.path.name,
                "reason": _sanitize(problem.reason).replace(
                    str(problem.path), problem.path.name
                ),
            }
            for problem in found.problems
        ],
    }


@router.get(
    "/chat/skills",
    dependencies=[Depends(require_role(["admin"]))],
    summary="List chat agent skills",
    description=(
        "Return the installed chat agent skills with their registry information, "
        "their latest deployment status and their declared parameters, and the "
        "directories that could not be loaded. Skill file bodies, scripts and "
        "configuration roots are never returned."
    ),
)
def get_chat_skills(request: Request) -> dict[str, Any]:
    """Return the valid skills, their registry information and the load problems."""
    app = getattr(request, "app", None)

    return _skill_payload(getattr(app, "frigate_config", None), tools_of(app))


@router.patch(
    "/chat/skills/{name}/parameters",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Save the parameter values of a chat agent skill",
    description=(
        "Validate the submitted values against the parameters the skill declares "
        "and save them in the parameter store of the user skills root. A value "
        "that does not match its declaration is refused with a readable reason "
        "and nothing is written. Values are merged over the saved ones, and a "
        "null removes a saved value. The response never contains a value."
    ),
)
def set_chat_skill_parameters(
    request: Request, name: str, body: SkillParametersBody
) -> JSONResponse:
    """Validate and save the parameter values of one skill."""
    operator = _operator(request)

    try:
        validate_skill_name(name)
    except SkillParameterStoreError as err:
        return _parameter_failure(operator, name, str(err), 400)

    skill = next(
        (
            entry
            for entry in discover_skills(default_roots()).skills
            if entry.name == name
        ),
        None,
    )

    if skill is None:
        return _parameter_failure(
            operator, name, f"No valid skill named {name} is installed", 404
        )

    if not skill.parameters:
        return _parameter_failure(
            operator, name, f"The skill {name} does not declare any parameters", 400
        )

    try:
        saved = write_parameter_values(skill, body.values)
    except SkillParameterError as err:
        return _parameter_failure(operator, name, str(err), 400)
    except SkillParameterStoreError as err:
        status_code = 400 if err.code in INVALID_CODES else 500
        return _parameter_failure(operator, name, str(err), status_code)

    log_skill_action(
        "set_parameters",
        operator=operator,
        name=skill.name,
        success=True,
        body_bytes=saved.size,
    )

    return JSONResponse(
        status_code=200,
        content={"success": True, "name": skill.name, "saved": list(saved.names)},
    )


@router.get(
    "/chat/harness/status",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Read chat harness status",
    description=(
        "Return whether the harness is enabled and reachable, which Generative AI "
        "provider and model serve chat, how many skills are installed, and the "
        "last readable error. Model API keys are never returned."
    ),
)
async def get_harness_status(request: Request) -> dict[str, Any]:
    """Return the current harness and skill summary."""
    config = request.app.frigate_config
    harness = config.chat.harness
    enabled = bool(getattr(harness, "enabled", False))
    settings = resolve_harness_settings(config)
    manager = getattr(request.app, "genai_manager", None)
    chat_role = manager.role_info().get("chat") if manager is not None else None
    model_provider = str(chat_role.get("name")) if chat_role else None
    model_name = str(chat_role.get("model")) if chat_role else None
    mcp_url = (
        settings.mcp_url
        if settings is not None
        else str(getattr(harness, "mcp_url", "") or "")
        or f"http://127.0.0.1:{int(getattr(harness, 'mcp_port', 5002))}/mcp"
    )
    skills = discover_skills(default_roots())
    reachable: bool | None = None
    last_error: str | None = None

    if enabled and settings is not None:
        client = HarnessClient(settings.url, timeout=PROBE_TIMEOUT_SECONDS)

        try:
            await client.health()
            reachable = True
        except HarnessError as err:
            reachable = False
            last_error = _sanitize(str(err))
        except Exception:
            logger.exception("The chat harness returned an unreadable status")
            reachable = False
            last_error = "The harness returned an unreadable response."
        finally:
            await client.aclose()
    elif enabled:
        reachable = False
        last_error = "The harness is enabled but has no valid URL."

    return {
        "enabled": enabled,
        "reachable": reachable,
        "model_provider": model_provider,
        "model_name": model_name or None,
        "skill_count": len(skills.skills),
        "mcp_url": mcp_url,
        "last_error": last_error,
    }


@router.post(
    "/chat/harness/probe",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Test chat harness settings",
    description=(
        "Test a harness connection with the submitted settings and, when a model "
        "is given, ask the sidecar to build and use it. Nothing is written and "
        "no chat run is created."
    ),
)
async def probe_harness(request: Request, body: HarnessProbeBody) -> JSONResponse:
    """Test a temporary harness connection and optional model."""
    url = body.url.strip().rstrip("/")
    parsed = urlsplit(url)

    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "reachable": False,
                "model": None,
                "latency_ms": 0.0,
                "error": "The harness URL must be an http or https address.",
            },
        )

    model: dict[str, Any] | None = None
    secret = ""

    if body.model is not None:
        api_key = str(body.model.api_key or "")

        if api_key == REDACTED_CREDENTIAL_SENTINEL:
            saved = getattr(
                getattr(request.app.frigate_config.chat.harness, "model", None),
                "api_key",
                None,
            )

            if not saved:
                return JSONResponse(
                    status_code=400,
                    content={
                        "success": False,
                        "reachable": False,
                        "model": None,
                        "latency_ms": 0.0,
                        "error": (
                            "The saved model API key is not available. Enter a key "
                            "before probing."
                        ),
                    },
                )

            api_key = str(saved)

        secret = api_key
        model = {
            "base_url": body.model.base_url.rstrip("/"),
            "model": body.model.model,
            "api_key": api_key,
        }

    runtime = body.runtime.model_dump() if body.runtime is not None else None
    client = HarnessClient(url, timeout=PROBE_TIMEOUT_SECONDS)
    started = time.monotonic()

    try:
        health = await client.health()
    except HarnessError as err:
        return JSONResponse(
            content={
                "success": False,
                "reachable": False,
                "model": None,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "error": _sanitize(str(err), secret),
            }
        )
    except Exception:
        logger.exception("The chat harness probe returned an unreadable response")
        return JSONResponse(
            content={
                "success": False,
                "reachable": False,
                "model": None,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "error": "The harness returned an unreadable response.",
            }
        )

    reported_model = health.get("model")
    result_model = reported_model if isinstance(reported_model, str) else None

    if model is not None:
        try:
            probe = await client.probe_model(model, runtime)
        except HarnessError as err:
            return JSONResponse(
                content={
                    "success": False,
                    "reachable": True,
                    "model": result_model,
                    "latency_ms": round((time.monotonic() - started) * 1000, 1),
                    "error": _sanitize(str(err), secret),
                }
            )
        except Exception:
            logger.exception("The model probe returned an unreadable response")
            return JSONResponse(
                content={
                    "success": False,
                    "reachable": True,
                    "model": result_model,
                    "latency_ms": round((time.monotonic() - started) * 1000, 1),
                    "error": "The model probe returned an unreadable response.",
                }
            )
        finally:
            await client.aclose()

        probed_model = probe.get("model")

        if isinstance(probed_model, str):
            result_model = probed_model
    else:
        await client.aclose()

    logger.info("Chat harness probe succeeded")
    return JSONResponse(
        content={
            "success": True,
            "reachable": True,
            "model": result_model,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "error": None,
        }
    )


__all__ = ["router"]
