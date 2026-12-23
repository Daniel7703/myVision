"""Issue and validate the short-lived tokens that scope agent runs."""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import OctKey

AGENT_RUN_SCOPE = "agent_run"
RUN_TOKEN_TTL_SECONDS = 300

PermissionMode = Literal["readonly", "full"]

READONLY_MODE: PermissionMode = "readonly"
FULL_MODE: PermissionMode = "full"
PERMISSION_MODES: tuple[PermissionMode, ...] = (READONLY_MODE, FULL_MODE)


@dataclass(frozen=True)
class AgentRunClaims:
    """Validated claims from an agent run token."""

    run_id: str
    user: str
    role: str
    cameras: tuple[str, ...]
    mode: PermissionMode
    expires_at: int
    issued_at: int
    conversation_id: str | None = None

    @property
    def is_full(self) -> bool:
        """Return whether the run may use write tools."""
        return self.mode == FULL_MODE


def create_run_token(
    secret: OctKey,
    *,
    run_id: str,
    user: str,
    role: str,
    cameras: Iterable[str],
    mode: PermissionMode = READONLY_MODE,
    conversation_id: str | None = None,
    now: int | None = None,
    expires_at: int | None = None,
) -> str:
    """Create a token scoped to one run, user, camera set and permission mode."""
    if not run_id:
        raise ValueError("run_id must not be empty")

    if not user:
        raise ValueError("user must not be empty")

    if not role:
        raise ValueError("role must not be empty")

    if mode not in PERMISSION_MODES:
        raise ValueError(f"mode must be one of: {', '.join(PERMISSION_MODES)}")

    if conversation_id is not None and not conversation_id:
        raise ValueError("conversation_id must not be empty")

    camera_list = [camera for camera in cameras if camera]
    if not camera_list:
        raise ValueError("cameras must not be empty")

    if len(set(camera_list)) != len(camera_list):
        raise ValueError("cameras must not contain duplicates")

    issued_at = int(time.time()) if now is None else now
    expiration = issued_at + RUN_TOKEN_TTL_SECONDS if expires_at is None else expires_at

    claims: dict[str, object] = {
        "sub": user,
        "scope": AGENT_RUN_SCOPE,
        "run": run_id,
        "role": role,
        "cameras": camera_list,
        "mode": mode,
        "exp": expiration,
        "iat": issued_at,
    }

    if conversation_id is not None:
        claims["conversation"] = conversation_id

    return jwt.encode({"alg": "HS256"}, claims, secret)


def validate_run_token(
    token: str,
    secret: OctKey,
    *,
    run_id: str | None = None,
    mode: PermissionMode | None = None,
    camera: str | None = None,
    now: int | None = None,
    is_run_active: Callable[[str], bool] | None = None,
) -> AgentRunClaims | None:
    """Validate a run token, optionally pinning it to a run, mode and camera.

    Returns None when the token is expired, has an invalid signature, carries
    malformed claims, is pinned to something it does not match, or belongs to a
    run that is no longer active.
    """
    try:
        decoded = jwt.decode(token, secret)
    except (JoseError, TypeError, ValueError):
        return None

    claims = decoded.claims
    if claims.get("scope") != AGENT_RUN_SCOPE:
        return None

    user = claims.get("sub")
    if not isinstance(user, str) or not user:
        return None

    claimed_run = claims.get("run")
    if not isinstance(claimed_run, str) or not claimed_run:
        return None

    role = claims.get("role")
    if not isinstance(role, str) or not role:
        return None

    claimed_cameras = claims.get("cameras")
    if not isinstance(claimed_cameras, list) or not claimed_cameras:
        return None

    if any(
        not isinstance(claimed_camera, str) or not claimed_camera
        for claimed_camera in claimed_cameras
    ):
        return None

    claimed_mode = claims.get("mode")
    if claimed_mode == READONLY_MODE:
        mode_value: PermissionMode = READONLY_MODE
    elif claimed_mode == FULL_MODE:
        mode_value = FULL_MODE
    else:
        return None

    expires_at = claims.get("exp")
    if isinstance(expires_at, bool) or not isinstance(expires_at, int):
        return None

    issued_at = claims.get("iat")
    if isinstance(issued_at, bool) or not isinstance(issued_at, int):
        return None

    current_time = int(time.time()) if now is None else now
    if expires_at <= current_time:
        return None

    if run_id is not None and claimed_run != run_id:
        return None

    if mode is not None and mode_value != mode:
        return None

    if camera is not None and camera not in claimed_cameras:
        return None

    if is_run_active is not None and not is_run_active(claimed_run):
        return None

    claimed_conversation = claims.get("conversation")

    if claimed_conversation is not None and (
        not isinstance(claimed_conversation, str) or not claimed_conversation
    ):
        return None

    return AgentRunClaims(
        run_id=claimed_run,
        user=user,
        role=role,
        cameras=tuple(claimed_cameras),
        mode=mode_value,
        expires_at=expires_at,
        issued_at=issued_at,
        conversation_id=claimed_conversation,
    )


def limit_cameras(claims: AgentRunClaims, requested: Iterable[str] | None) -> list[str]:
    """Return the requested cameras the token allows, in request order."""
    if requested is None:
        return list(claims.cameras)

    allowed = set(claims.cameras)
    return [camera for camera in requested if camera in allowed]
