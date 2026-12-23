"""Tests for phone camera publish tokens."""

import unittest

from joserfc import jwt
from joserfc.jwk import OctKey

from myVision.phone_camera.tokens import (
    DEVICE_TOKEN_TTL_SECONDS,
    PHONE_PUBLISH_SCOPE,
    create_device_token,
    validate_device_token,
)

SECRET = OctKey.import_key(b"a" * 64)
OTHER_SECRET = OctKey.import_key(b"b" * 64)


class TestPhoneCameraDeviceToken(unittest.TestCase):
    def test_valid_token_round_trips(self):
        token = create_device_token(SECRET, "front_door", 3, now=1000, expires_at=2000)

        claims = validate_device_token(token, SECRET, now=1500)

        self.assertIsNotNone(claims)
        self.assertEqual(claims.camera, "front_door")
        self.assertEqual(claims.version, 3)
        self.assertEqual(claims.expires_at, 2000)
        self.assertEqual(claims.issued_at, 1000)

    def test_default_expiry_is_seven_days(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000)

        claims = validate_device_token(token, SECRET, now=1001)

        self.assertEqual(claims.expires_at, 1000 + DEVICE_TOKEN_TTL_SECONDS)
        self.assertIsNone(
            validate_device_token(token, SECRET, now=1000 + DEVICE_TOKEN_TTL_SECONDS)
        )

    def test_token_has_no_user_role(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000)
        claims = jwt.decode(token, SECRET).claims

        self.assertEqual(claims["scope"], PHONE_PUBLISH_SCOPE)
        self.assertEqual(claims["sub"], "phone:front_door")
        self.assertNotIn("role", claims)

    def test_tampered_signature_is_rejected(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000)
        header, payload, signature = token.split(".")
        replacement = "A" if signature[0] != "A" else "B"
        tampered = f"{header}.{payload}.{replacement}{signature[1:]}"

        self.assertIsNone(validate_device_token(tampered, SECRET, now=1001))

    def test_wrong_secret_is_rejected(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000)

        self.assertIsNone(validate_device_token(token, OTHER_SECRET, now=1001))

    def test_malformed_token_is_rejected(self):
        self.assertIsNone(validate_device_token("not-a-token", SECRET, now=1001))

    def test_expired_token_is_rejected(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000, expires_at=1100)

        self.assertIsNone(validate_device_token(token, SECRET, now=1100))
        self.assertIsNone(validate_device_token(token, SECRET, now=1101))

    def test_wrong_scope_is_rejected(self):
        token = jwt.encode(
            {"alg": "HS256"},
            {
                "sub": "phone:front_door",
                "scope": "admin",
                "camera": "front_door",
                "ver": 1,
                "exp": 9999999999,
                "iat": 1000,
            },
            SECRET,
        )

        self.assertIsNone(validate_device_token(token, SECRET, now=1001))

    def test_missing_scope_is_rejected(self):
        token = jwt.encode(
            {"alg": "HS256"},
            {
                "sub": "phone:front_door",
                "camera": "front_door",
                "ver": 1,
                "exp": 9999999999,
                "iat": 1000,
            },
            SECRET,
        )

        self.assertIsNone(validate_device_token(token, SECRET, now=1001))

    def test_camera_mismatch_is_rejected(self):
        token = create_device_token(SECRET, "front_door", 1, now=1000)

        self.assertIsNone(
            validate_device_token(token, SECRET, camera="back_door", now=1001)
        )
        self.assertIsNotNone(
            validate_device_token(token, SECRET, camera="front_door", now=1001)
        )

    def test_version_mismatch_is_rejected(self):
        token = create_device_token(SECRET, "front_door", 2, now=1000)

        self.assertIsNone(validate_device_token(token, SECRET, version=1, now=1001))
        self.assertIsNone(validate_device_token(token, SECRET, version=3, now=1001))
        self.assertIsNotNone(validate_device_token(token, SECRET, version=2, now=1001))

    def test_subject_mismatch_is_rejected(self):
        token = jwt.encode(
            {"alg": "HS256"},
            {
                "sub": "phone:back_door",
                "scope": PHONE_PUBLISH_SCOPE,
                "camera": "front_door",
                "ver": 1,
                "exp": 9999999999,
                "iat": 1000,
            },
            SECRET,
        )

        self.assertIsNone(validate_device_token(token, SECRET, now=1001))

    def test_normal_user_token_is_rejected(self):
        token = jwt.encode(
            {"alg": "HS256"},
            {
                "sub": "admin",
                "role": "admin",
                "exp": 9999999999,
                "iat": 1000,
            },
            SECRET,
        )

        self.assertIsNone(validate_device_token(token, SECRET, now=1001))

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            create_device_token(SECRET, "", 1, now=1000)

        with self.assertRaises(ValueError):
            create_device_token(SECRET, "front_door", 0, now=1000)

        with self.assertRaises(ValueError):
            create_device_token(SECRET, "front_door", -1, now=1000)


if __name__ == "__main__":
    unittest.main()
