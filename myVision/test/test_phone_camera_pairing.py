"""Tests for phone camera pairing codes."""

import json
import os
import tempfile
import threading
import unittest

from myVision.phone_camera.pairing import (
    PAIRING_CODE_TTL_SECONDS,
    hash_pairing_code,
    issue_pairing_code,
    normalize_pairing_code,
    redeem_pairing_code,
)
from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore


class TestPhoneCameraPairing(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = os.path.join(self.temp_dir.name, ".phone_camera_state.json")
        self.store = PhoneCameraStateStore(self.path)
        self.store.put("front_door", PhoneCameraState(version=1))

    def test_issue_stores_only_the_code_hash(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)

        state = self.store.get("front_door")
        self.assertEqual(state.pairing_code_hash, hash_pairing_code(issued.code))
        self.assertEqual(state.pairing_expires_at, 1000.0 + PAIRING_CODE_TTL_SECONDS)
        self.assertFalse(state.pairing_used)
        self.assertEqual(issued.expires_at, state.pairing_expires_at)

        with open(self.path) as f:
            contents = f.read()

        self.assertNotIn(issued.code, contents)
        self.assertIn(hash_pairing_code(issued.code), contents)
        self.assertEqual(json.loads(contents)["cameras"]["front_door"]["version"], 1)

    def test_redeem_marks_code_used_and_clears_hash(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)

        redeemed = redeem_pairing_code(
            self.store, "front_door", issued.code, now=1001.0
        )

        self.assertIsNotNone(redeemed)
        self.assertTrue(redeemed.pairing_used)
        self.assertIsNone(redeemed.pairing_code_hash)
        self.assertEqual(redeemed.pairing_expires_at, 0.0)
        self.assertIsNone(
            redeem_pairing_code(self.store, "front_door", issued.code, now=1002.0)
        )

    def test_redeem_accepts_normalized_input(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)
        typed = f"{issued.code[:4].lower()}-{issued.code[4:].lower()}"

        redeemed = redeem_pairing_code(self.store, "front_door", typed, now=1001.0)

        self.assertIsNotNone(redeemed)
        self.assertEqual(normalize_pairing_code(typed), issued.code)

    def test_redeem_rejects_wrong_code(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)

        self.assertIsNone(
            redeem_pairing_code(self.store, "front_door", "WRONG", now=1001.0)
        )
        self.assertFalse(self.store.get("front_door").pairing_used)
        self.assertIsNotNone(
            redeem_pairing_code(self.store, "front_door", issued.code, now=1001.0)
        )

    def test_redeem_rejects_expired_code(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)

        self.assertIsNone(
            redeem_pairing_code(
                self.store,
                "front_door",
                issued.code,
                now=1000.0 + PAIRING_CODE_TTL_SECONDS + 1,
            )
        )
        self.assertFalse(self.store.get("front_door").pairing_used)

    def test_redeem_rejects_code_at_exact_expiry(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)

        self.assertIsNone(
            redeem_pairing_code(
                self.store,
                "front_door",
                issued.code,
                now=1000.0 + PAIRING_CODE_TTL_SECONDS,
            )
        )

    def test_redeem_rejects_unknown_camera(self):
        self.assertIsNone(
            redeem_pairing_code(self.store, "missing", "ANYTHING", now=1000.0)
        )

    def test_issue_requires_existing_state(self):
        with self.assertRaises(KeyError):
            issue_pairing_code(self.store, "missing", now=1000.0)

    def test_concurrent_redeem_only_succeeds_once(self):
        issued = issue_pairing_code(self.store, "front_door", now=1000.0)
        thread_count = 8
        barrier = threading.Barrier(thread_count)
        results: list[PhoneCameraState | None] = []
        results_lock = threading.Lock()

        def redeem() -> None:
            barrier.wait()
            result = redeem_pairing_code(
                self.store, "front_door", issued.code, now=1001.0
            )
            with results_lock:
                results.append(result)

        threads = [threading.Thread(target=redeem) for _ in range(thread_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(sum(result is not None for result in results), 1)

    def test_reissue_after_redeem_bumps_version(self):
        first = issue_pairing_code(self.store, "front_door", now=1000.0)
        redeemed = redeem_pairing_code(self.store, "front_door", first.code, now=1001.0)
        self.assertEqual(redeemed.version, 1)

        second = issue_pairing_code(self.store, "front_door", now=1002.0)

        self.assertEqual(self.store.get("front_door").version, 2)
        self.assertNotEqual(first.code, second.code)
        self.assertIsNone(
            redeem_pairing_code(self.store, "front_door", first.code, now=1003.0)
        )
        self.assertIsNotNone(
            redeem_pairing_code(self.store, "front_door", second.code, now=1003.0)
        )

    def test_reissue_before_redeem_keeps_version(self):
        first = issue_pairing_code(self.store, "front_door", now=1000.0)
        second = issue_pairing_code(self.store, "front_door", now=1001.0)

        self.assertEqual(self.store.get("front_door").version, 1)
        self.assertIsNone(
            redeem_pairing_code(self.store, "front_door", first.code, now=1002.0)
        )
        self.assertIsNotNone(
            redeem_pairing_code(self.store, "front_door", second.code, now=1002.0)
        )


if __name__ == "__main__":
    unittest.main()
