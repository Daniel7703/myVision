"""Tests for the short-lived tokens that scope agent runs."""

import unittest

from joserfc import jwt
from joserfc.jwk import OctKey

from myVision.api.agent_tokens import (
    AGENT_RUN_SCOPE,
    FULL_MODE,
    READONLY_MODE,
    RUN_TOKEN_TTL_SECONDS,
    create_run_token,
    limit_cameras,
    validate_run_token,
)

SECRET = OctKey.import_key(b"a" * 64)
OTHER_SECRET = OctKey.import_key(b"b" * 64)
NOW = 1_700_000_000
CAMERAS = ["front_door", "back_yard"]


def _issue(**overrides: object) -> str:
    payload: dict[str, object] = {
        "run_id": "run-1",
        "user": "alice",
        "role": "admin",
        "cameras": CAMERAS,
        "mode": READONLY_MODE,
    }
    payload.update(overrides)
    return create_run_token(SECRET, now=NOW, **payload)  # type: ignore[arg-type]


def _encode_raw(claims: dict[str, object], secret: OctKey = SECRET) -> str:
    return jwt.encode({"alg": "HS256"}, claims, secret)


def _valid_claims(**overrides: object) -> dict[str, object]:
    claims: dict[str, object] = {
        "sub": "alice",
        "scope": AGENT_RUN_SCOPE,
        "run": "run-1",
        "role": "admin",
        "cameras": list(CAMERAS),
        "mode": READONLY_MODE,
        "exp": NOW + RUN_TOKEN_TTL_SECONDS,
        "iat": NOW,
    }
    claims.update(overrides)
    return claims


class TestCreateRunToken(unittest.TestCase):
    def test_roundtrip_returns_bound_claims(self) -> None:
        token = _issue()
        claims = validate_run_token(token, SECRET, now=NOW)

        self.assertIsNotNone(claims)
        assert claims is not None
        self.assertEqual(claims.run_id, "run-1")
        self.assertEqual(claims.user, "alice")
        self.assertEqual(claims.role, "admin")
        self.assertEqual(claims.cameras, ("front_door", "back_yard"))
        self.assertEqual(claims.mode, READONLY_MODE)
        self.assertFalse(claims.is_full)
        self.assertEqual(claims.issued_at, NOW)
        self.assertEqual(claims.expires_at, NOW + RUN_TOKEN_TTL_SECONDS)

    def test_full_mode_is_recorded(self) -> None:
        claims = validate_run_token(_issue(mode=FULL_MODE), SECRET, now=NOW)

        self.assertIsNotNone(claims)
        assert claims is not None
        self.assertEqual(claims.mode, FULL_MODE)
        self.assertTrue(claims.is_full)

    def test_explicit_expiration_is_used(self) -> None:
        token = _issue(expires_at=NOW + 30)
        claims = validate_run_token(token, SECRET, now=NOW)

        self.assertIsNotNone(claims)
        assert claims is not None
        self.assertEqual(claims.expires_at, NOW + 30)

    def test_rejects_invalid_input(self) -> None:
        for overrides in (
            {"run_id": ""},
            {"user": ""},
            {"role": ""},
            {"cameras": []},
            {"cameras": ["front_door", "front_door"]},
            {"mode": "partial"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    _issue(**overrides)


class TestValidateRunToken(unittest.TestCase):
    def test_expired_token_is_rejected(self) -> None:
        token = _issue()

        self.assertIsNone(
            validate_run_token(token, SECRET, now=NOW + RUN_TOKEN_TTL_SECONDS)
        )
        self.assertIsNone(
            validate_run_token(token, SECRET, now=NOW + RUN_TOKEN_TTL_SECONDS + 1)
        )

    def test_invalid_signature_is_rejected(self) -> None:
        self.assertIsNone(validate_run_token(_issue(), OTHER_SECRET, now=NOW))
        self.assertIsNone(
            validate_run_token(
                _encode_raw(_valid_claims(), OTHER_SECRET), SECRET, now=NOW
            )
        )
        self.assertIsNone(validate_run_token("not-a-token", SECRET, now=NOW))

    def test_camera_outside_allowed_set_is_rejected(self) -> None:
        token = _issue()

        self.assertIsNone(validate_run_token(token, SECRET, camera="garage", now=NOW))
        self.assertIsNotNone(
            validate_run_token(token, SECRET, camera="front_door", now=NOW)
        )

    def test_tampered_mode_is_rejected(self) -> None:
        readonly_token = _issue()

        self.assertIsNone(
            validate_run_token(readonly_token, SECRET, mode=FULL_MODE, now=NOW)
        )
        self.assertIsNotNone(
            validate_run_token(_issue(mode=FULL_MODE), SECRET, mode=FULL_MODE, now=NOW)
        )
        self.assertIsNone(
            validate_run_token(
                _encode_raw(_valid_claims(mode=FULL_MODE), OTHER_SECRET),
                SECRET,
                now=NOW,
            )
        )
        self.assertIsNone(
            validate_run_token(
                _encode_raw(_valid_claims(mode="partial")), SECRET, now=NOW
            )
        )

    def test_ended_run_is_rejected(self) -> None:
        token = _issue()

        self.assertIsNone(
            validate_run_token(token, SECRET, now=NOW, is_run_active=lambda run: False)
        )
        self.assertIsNotNone(
            validate_run_token(token, SECRET, now=NOW, is_run_active=lambda run: True)
        )

    def test_run_id_pin_mismatch_is_rejected(self) -> None:
        self.assertIsNone(validate_run_token(_issue(), SECRET, run_id="run-2", now=NOW))

    def test_foreign_scope_is_rejected(self) -> None:
        token = _encode_raw(_valid_claims(scope="phone_publish"))

        self.assertIsNone(validate_run_token(token, SECRET, now=NOW))

    def test_malformed_claims_are_rejected(self) -> None:
        for overrides in (
            {"sub": ""},
            {"sub": 7},
            {"run": ""},
            {"role": ""},
            {"cameras": []},
            {"cameras": "front_door"},
            {"cameras": [""]},
            {"cameras": [1]},
            {"exp": True},
            {"exp": "soon"},
            {"iat": False},
            {"iat": None},
        ):
            with self.subTest(overrides=overrides):
                token = _encode_raw(_valid_claims(**overrides))
                self.assertIsNone(validate_run_token(token, SECRET, now=NOW))


class TestLimitCameras(unittest.TestCase):
    def test_filters_to_allowed_cameras(self) -> None:
        claims = validate_run_token(_issue(), SECRET, now=NOW)
        assert claims is not None

        self.assertEqual(
            limit_cameras(claims, ["garage", "back_yard", "front_door"]),
            ["back_yard", "front_door"],
        )
        self.assertEqual(limit_cameras(claims, ["garage"]), [])
        self.assertEqual(limit_cameras(claims, None), CAMERAS)


if __name__ == "__main__":
    unittest.main()
