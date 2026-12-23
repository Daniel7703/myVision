"""One-time pairing codes for phone cameras."""

import hashlib
import secrets
import time
from dataclasses import dataclass, replace

from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore

PAIRING_CODE_TTL_SECONDS = 10 * 60
PAIRING_CODE_LENGTH = 12

# Uppercase without characters that are easy to confuse when typed by hand.
_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


@dataclass(frozen=True)
class IssuedPairingCode:
    """A pairing code returned to the administrator exactly once."""

    code: str
    expires_at: float


def normalize_pairing_code(code: str) -> str:
    """Normalize a code typed or scanned by the user."""
    return code.strip().replace(" ", "").replace("-", "").upper()


def hash_pairing_code(code: str) -> str:
    """Hash a normalized pairing code for storage."""
    return hashlib.sha256(normalize_pairing_code(code).encode("utf-8")).hexdigest()


def _new_pairing_code() -> str:
    return "".join(
        secrets.choice(_PAIRING_ALPHABET) for _ in range(PAIRING_CODE_LENGTH)
    )


def issue_pairing_code(
    store: PhoneCameraStateStore,
    camera: str,
    now: float | None = None,
) -> IssuedPairingCode:
    """Replace a camera's pairing code with a fresh single-use code.

    If the previous code was already redeemed, the credential version is
    advanced so tokens issued to the old device stop working immediately.
    """
    issued_at = time.time() if now is None else now
    code = _new_pairing_code()
    code_hash = hash_pairing_code(code)
    expires_at = issued_at + PAIRING_CODE_TTL_SECONDS

    def replace_code(current: PhoneCameraState) -> PhoneCameraState:
        version = current.version + 1 if current.pairing_used else current.version
        return replace(
            current,
            version=version,
            pairing_code_hash=code_hash,
            pairing_expires_at=expires_at,
            pairing_used=False,
        )

    if store.update(camera, replace_code) is None:
        raise KeyError(camera)

    return IssuedPairingCode(code=code, expires_at=expires_at)


def redeem_pairing_code(
    store: PhoneCameraStateStore,
    camera: str,
    code: str,
    now: float | None = None,
) -> PhoneCameraState | None:
    """Consume a pairing code and return the updated state on success.

    The code must match the stored hash, be unused, and be unexpired. The
    check and the state update happen under the store lock, so two concurrent
    requests cannot redeem the same code.
    """
    redeemed_at = time.time() if now is None else now
    code_hash = hash_pairing_code(code)
    redeemed: PhoneCameraState | None = None

    def consume(current: PhoneCameraState) -> PhoneCameraState | None:
        nonlocal redeemed

        if current.pairing_used or current.pairing_code_hash is None:
            return None

        if current.pairing_expires_at <= redeemed_at:
            return None

        if not secrets.compare_digest(current.pairing_code_hash, code_hash):
            return None

        redeemed = replace(
            current,
            pairing_code_hash=None,
            pairing_expires_at=0.0,
            pairing_used=True,
        )
        return redeemed

    store.update(camera, consume)
    return redeemed
