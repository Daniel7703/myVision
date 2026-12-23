"""Issue and validate the scoped tokens used to publish local camera streams."""

import time
from dataclasses import dataclass

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import OctKey

LOCAL_CAMERA_PUBLISH_SCOPE = "local_camera_publish"
LOCAL_CAMERA_TOKEN_TTL_SECONDS = 10 * 60
LOCAL_CAMERA_TOKEN_SUBJECT_PREFIX = "local_camera:"


@dataclass(frozen=True)
class LocalCameraPublishClaims:
    """Validated claims from a local camera publish token."""

    camera: str
    version: int
    kind: str
    expires_at: int
    issued_at: int


def create_publish_token(
    secret: OctKey,
    camera: str,
    version: int,
    kind: str = "browser",
    *,
    now: int | None = None,
    expires_at: int | None = None,
) -> str:
    """Create a publish token scoped to one local camera and version."""
    if not camera:
        raise ValueError("camera must not be empty")

    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("version must be a positive integer")

    if kind not in ("device", "browser"):
        raise ValueError("kind must be device or browser")

    issued_at = int(time.time()) if now is None else now
    expiration = (
        issued_at + LOCAL_CAMERA_TOKEN_TTL_SECONDS if expires_at is None else expires_at
    )

    return jwt.encode(
        {"alg": "HS256"},
        {
            "sub": f"{LOCAL_CAMERA_TOKEN_SUBJECT_PREFIX}{camera}",
            "scope": LOCAL_CAMERA_PUBLISH_SCOPE,
            "camera": camera,
            "kind": kind,
            "ver": version,
            "exp": expiration,
            "iat": issued_at,
        },
        secret,
    )


def validate_publish_token(
    token: str,
    secret: OctKey,
    *,
    camera: str | None = None,
    version: int | None = None,
    now: int | None = None,
) -> LocalCameraPublishClaims | None:
    """Validate a publish token, optionally pinning it to a camera and version."""
    try:
        decoded = jwt.decode(token, secret)
    except (JoseError, TypeError, ValueError):
        return None

    claims = decoded.claims
    if claims.get("scope") != LOCAL_CAMERA_PUBLISH_SCOPE:
        return None

    claimed_camera = claims.get("camera")
    if not isinstance(claimed_camera, str) or not claimed_camera:
        return None

    if claims.get("sub") != f"{LOCAL_CAMERA_TOKEN_SUBJECT_PREFIX}{claimed_camera}":
        return None

    kind = claims.get("kind")
    if kind not in ("device", "browser"):
        return None

    claimed_version = claims.get("ver")
    if (
        isinstance(claimed_version, bool)
        or not isinstance(claimed_version, int)
        or claimed_version < 1
    ):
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

    if camera is not None and claimed_camera != camera:
        return None

    if version is not None and claimed_version != version:
        return None

    return LocalCameraPublishClaims(
        camera=claimed_camera,
        version=claimed_version,
        kind=kind,
        expires_at=expires_at,
        issued_at=issued_at,
    )


__all__ = [
    "LOCAL_CAMERA_PUBLISH_SCOPE",
    "LOCAL_CAMERA_TOKEN_SUBJECT_PREFIX",
    "LOCAL_CAMERA_TOKEN_TTL_SECONDS",
    "LocalCameraPublishClaims",
    "create_publish_token",
    "validate_publish_token",
]
