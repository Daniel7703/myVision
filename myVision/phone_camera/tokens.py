"""Issue and validate the scoped tokens used to publish phone camera streams."""

import time
from dataclasses import dataclass

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import OctKey

PHONE_PUBLISH_SCOPE = "phone_publish"
DEVICE_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
PHONE_TOKEN_SUBJECT_PREFIX = "phone:"


@dataclass(frozen=True)
class PhonePublishClaims:
    """Validated claims from a phone camera publish token."""

    camera: str
    version: int
    expires_at: int
    issued_at: int


def create_device_token(
    secret: OctKey,
    camera: str,
    version: int,
    *,
    now: int | None = None,
    expires_at: int | None = None,
) -> str:
    """Create a publish token scoped to one phone camera and version."""
    if not camera:
        raise ValueError("camera must not be empty")

    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("version must be a positive integer")

    issued_at = int(time.time()) if now is None else now
    expiration = (
        issued_at + DEVICE_TOKEN_TTL_SECONDS if expires_at is None else expires_at
    )

    return jwt.encode(
        {"alg": "HS256"},
        {
            "sub": f"{PHONE_TOKEN_SUBJECT_PREFIX}{camera}",
            "scope": PHONE_PUBLISH_SCOPE,
            "camera": camera,
            "ver": version,
            "exp": expiration,
            "iat": issued_at,
        },
        secret,
    )


def validate_device_token(
    token: str,
    secret: OctKey,
    *,
    camera: str | None = None,
    version: int | None = None,
    now: int | None = None,
) -> PhonePublishClaims | None:
    """Validate a publish token, optionally pinning it to a camera and version."""
    try:
        decoded = jwt.decode(token, secret)
    except (JoseError, TypeError, ValueError):
        return None

    claims = decoded.claims
    if claims.get("scope") != PHONE_PUBLISH_SCOPE:
        return None

    claimed_camera = claims.get("camera")
    if not isinstance(claimed_camera, str) or not claimed_camera:
        return None

    if claims.get("sub") != f"{PHONE_TOKEN_SUBJECT_PREFIX}{claimed_camera}":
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

    return PhonePublishClaims(
        camera=claimed_camera,
        version=claimed_version,
        expires_at=expires_at,
        issued_at=issued_at,
    )
