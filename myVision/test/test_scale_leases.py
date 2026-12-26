"""Tests for camera ownership leases, fencing epochs, and write validation."""

from __future__ import annotations

import math
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from myVision.scale.leases import (
    CameraLease,
    CameraLeaseManager,
    InvalidLeaseError,
    LeaseClosedError,
    LeaseConflictError,
    LeaseExpiredError,
    LeaseManager,
    LeaseNotFoundError,
    LeaseState,
    StaleOwnerError,
)


class TestCameraLeaseManager(unittest.TestCase):
    def setUp(self) -> None:
        self.now = [100.0]
        self.manager = CameraLeaseManager(
            ":memory:",
            clock=lambda: self.now[0],
            default_ttl=30.0,
            default_grace=10.0,
        )
        self.addCleanup(self.manager.close)

    def test_acquire_transfer_and_stale_owner_rejection(self) -> None:
        lease = self.manager.acquire_lease("front_door", "site-a", "edge-a", now=100.0)
        self.assertEqual(lease.camera_id, "front_door")
        self.assertEqual(lease.site_id, "site-a")
        self.assertEqual(lease.node_id, "edge-a")
        self.assertEqual(lease.epoch, 1)
        self.assertEqual(lease.state, LeaseState.ACTIVE)
        self.assertEqual(lease.granted_at, 100.0)
        self.assertEqual(lease.expires_at, 130.0)
        self.assertEqual(lease.grace_until, 140.0)
        self.assertEqual(lease.fencing_token, "front_door:1")
        self.assertTrue(lease.is_active_at(120.0))
        self.assertFalse(lease.is_active_at(130.0))
        self.assertEqual(lease.to_dict()["fencing_token"], "front_door:1")

        repeated = self.manager.acquire_lease(
            "front_door", "site-a", "edge-a", now=101.0
        )
        self.assertEqual(repeated, lease)
        with self.assertRaises(LeaseConflictError):
            self.manager.acquire_lease("front_door", "site-a", "edge-b", now=101.0)
        with self.assertRaises(LeaseConflictError):
            self.manager.acquire_lease("front_door", "site-b", "edge-a", now=101.0)

        self.assertEqual(
            self.manager.validate_formal_write(
                "front_door",
                "edge-a",
                1,
                write_kind="recording_segment",
                now=105.0,
            ),
            lease,
        )
        self.assertEqual(
            self.manager.authorize_write(
                "front_door",
                "edge-a",
                1,
                write_kind="event_metadata",
                now=106.0,
            ),
            lease,
        )
        self.assertEqual(self.manager.rejection_count(), 0)

        transferred = self.manager.transfer_lease(
            "front_door",
            "edge-b",
            expected_epoch=1,
            now=107.0,
        )
        self.assertEqual(transferred.epoch, 2)
        self.assertEqual(transferred.node_id, "edge-b")
        self.assertEqual(transferred.site_id, "site-a")
        self.assertEqual(transferred.expires_at, 137.0)
        self.assertEqual(transferred.grace_until, 147.0)
        history = self.manager.list_history("front_door")
        self.assertEqual([entry.epoch for entry in history], [1, 2])
        self.assertEqual(history[0].state, LeaseState.SUPERSEDED)
        self.assertEqual(history[1].state, LeaseState.ACTIVE)

        with self.assertRaises(StaleOwnerError) as stale:
            self.manager.validate_formal_write(
                "front_door",
                "edge-a",
                1,
                write_kind="recording_segment",
                now=108.0,
            )
        error = stale.exception
        self.assertEqual(error.camera_id, "front_door")
        self.assertEqual(error.node_id, "edge-a")
        self.assertEqual(error.epoch, 1)
        self.assertEqual(error.provided_epoch, 1)
        self.assertEqual(error.current_epoch, 2)
        self.assertEqual(error.current_node_id, "edge-b")
        self.assertEqual(error.reason, "stale_epoch")
        self.assertEqual(self.manager.rejection_count("front_door"), 1)
        rejections = self.manager.list_rejections(camera_id="front_door")
        self.assertEqual(len(rejections), 1)
        rejection = rejections[0]
        self.assertEqual(rejection.node_id, "edge-a")
        self.assertEqual(rejection.epoch, 1)
        self.assertEqual(rejection.reason, "stale_epoch")
        self.assertEqual(rejection.current_node_id, "edge-b")
        self.assertEqual(rejection.current_epoch, 2)
        self.assertEqual(rejection.write_kind, "recording_segment")
        self.assertEqual(rejection.recorded_at, 108.0)
        self.assertEqual(rejection.to_dict()["reason"], "stale_epoch")

        with self.assertRaises(StaleOwnerError) as wrong_owner:
            self.manager.validate_formal_write("front_door", "edge-a", 2, now=109.0)
        self.assertEqual(wrong_owner.exception.reason, "stale_owner")
        with self.assertRaises(StaleOwnerError) as future:
            self.manager.validate_formal_write("front_door", "edge-b", 3, now=109.0)
        self.assertEqual(future.exception.reason, "invalid_epoch")
        with self.assertRaises(StaleOwnerError) as unknown:
            self.manager.validate_formal_write("missing_camera", "edge-a", 1, now=109.0)
        self.assertEqual(unknown.exception.reason, "camera_not_found")
        self.assertIsNone(unknown.exception.current_epoch)
        self.assertIsNone(unknown.exception.current_node_id)
        self.assertEqual(self.manager.rejection_count(), 4)
        self.assertEqual(self.manager.list_rejections(limit=2)[0].reason, "stale_epoch")

        with self.assertRaises(LeaseConflictError):
            self.manager.transfer_lease(
                "front_door", "edge-a", expected_epoch=1, now=110.0
            )
        self.assertEqual(self.manager.get_lease("front_door").epoch, 2)  # type: ignore[union-attr]
        self.assertEqual(
            self.manager.validate_formal_write(
                "front_door", "edge-b", 2, now=111.0
            ).node_id,
            "edge-b",
        )
        self.assertEqual(self.manager.rejection_count(), 4)

        released = self.manager.release_lease("front_door", "edge-b", 2, now=112.0)
        self.assertEqual(released.state, LeaseState.RELEASED)
        self.assertEqual(
            self.manager.release_lease("front_door", "edge-b", 2, now=113.0).state,
            LeaseState.RELEASED,
        )
        with self.assertRaises(StaleOwnerError) as released_error:
            self.manager.validate_formal_write("front_door", "edge-b", 2, now=114.0)
        self.assertEqual(released_error.exception.reason, "lease_released")
        with self.assertRaises(StaleOwnerError):
            self.manager.renew_lease("front_door", "edge-b", 2, now=114.0)
        with self.assertRaises(StaleOwnerError):
            self.manager.release_lease("front_door", "edge-a", 1, now=114.0)

        reacquired = self.manager.acquire_lease(
            "front_door", "site-a", "edge-a", expected_epoch=2, now=115.0
        )
        self.assertEqual(reacquired.epoch, 3)
        self.assertEqual(reacquired.node_id, "edge-a")
        self.assertEqual(
            [entry.state for entry in self.manager.list_history("front_door")],
            [
                LeaseState.SUPERSEDED,
                LeaseState.RELEASED,
                LeaseState.ACTIVE,
            ],
        )

        revoked = self.manager.revoke_lease("front_door", now=116.0)
        self.assertEqual(revoked.state, LeaseState.REVOKED)
        self.assertEqual(
            self.manager.revoke_lease("front_door", now=117.0).state,
            LeaseState.REVOKED,
        )
        with self.assertRaises(StaleOwnerError) as revoked_error:
            self.manager.validate_formal_write("front_door", "edge-a", 3, now=118.0)
        self.assertEqual(revoked_error.exception.reason, "lease_revoked")
        after_revoke = self.manager.acquire_lease(
            "front_door", "site-a", "edge-b", now=119.0
        )
        self.assertEqual(after_revoke.epoch, 4)
        self.assertEqual(after_revoke.node_id, "edge-b")

    def test_expiration_renewal_grace_and_reallocation(self) -> None:
        lease = self.manager.acquire_lease("camera-1", "site-a", "edge-a", now=200.0)
        # default_ttl=30 and default_grace=10 from setUp.
        self.assertEqual(lease.expires_at, 230.0)
        self.assertEqual(lease.grace_until, 240.0)

        renewed = self.manager.renew_lease(
            "camera-1", "edge-a", 1, ttl_seconds=10.0, now=205.0
        )
        self.assertEqual(renewed.epoch, 1)
        self.assertEqual(renewed.expires_at, 215.0)
        self.assertEqual(renewed.grace_until, 225.0)
        self.assertEqual(renewed.updated_at, 205.0)
        with self.assertRaises(StaleOwnerError) as wrong_node:
            self.manager.renew_lease("camera-1", "edge-b", 1, now=206.0)
        self.assertEqual(wrong_node.exception.reason, "stale_owner")
        with self.assertRaises(StaleOwnerError) as future_epoch:
            self.manager.renew_lease("camera-1", "edge-a", 2, now=206.0)
        self.assertEqual(future_epoch.exception.reason, "invalid_epoch")
        with self.assertRaises(LeaseNotFoundError):
            self.manager.renew_lease("missing", "edge-a", 1, now=206.0)
        self.assertEqual(self.manager.rejection_count(), 0)

        expired = self.manager.get_lease("camera-1", now=215.0)
        self.assertIsNotNone(expired)
        assert expired is not None
        self.assertEqual(expired.state, LeaseState.EXPIRED)
        with self.assertRaises(LeaseExpiredError) as expired_write:
            self.manager.validate_formal_write("camera-1", "edge-a", 1, now=215.0)
        write_error = expired_write.exception
        self.assertEqual(write_error.reason, "lease_expired")
        self.assertEqual(write_error.expires_at, 215.0)
        self.assertEqual(write_error.grace_until, 225.0)
        self.assertEqual(self.manager.rejection_count(), 1)
        self.assertEqual(self.manager.list_rejections()[0].reason, "lease_expired")
        with self.assertRaises(LeaseExpiredError):
            self.manager.renew_lease("camera-1", "edge-a", 1, now=215.0)
        with self.assertRaises(LeaseExpiredError):
            self.manager.release_lease("camera-1", "edge-a", 1, now=215.0)
        self.assertEqual(self.manager.rejection_count(), 1)

        # Other nodes cannot take over during the protection/grace period.
        with self.assertRaises(LeaseConflictError):
            self.manager.acquire_lease("camera-1", "site-a", "edge-b", now=216.0)
        with self.assertRaises(LeaseConflictError):
            self.manager.acquire_lease(
                "camera-1",
                "site-a",
                "edge-b",
                expected_epoch=1,
                now=224.0,
            )
        self.assertEqual(
            self.manager.get_lease("camera-1", now=224.0).state,  # type: ignore[union-attr]
            LeaseState.EXPIRED,
        )

        # After grace, another node can acquire with a fenced epoch.
        reassigned = self.manager.acquire_lease(
            "camera-1", "site-a", "edge-b", ttl_seconds=10.0, now=225.0
        )
        self.assertEqual(reassigned.epoch, 2)
        self.assertEqual(reassigned.node_id, "edge-b")
        self.assertEqual(reassigned.expires_at, 235.0)
        self.assertEqual(reassigned.grace_until, 245.0)
        with self.assertRaises(StaleOwnerError) as stale:
            self.manager.validate_formal_write("camera-1", "edge-a", 1, now=226.0)
        self.assertEqual(stale.exception.reason, "stale_epoch")
        self.assertEqual(
            self.manager.validate_formal_write(
                "camera-1", "edge-b", 2, now=226.0
            ).node_id,
            "edge-b",
        )

        expired_list = self.manager.expire_leases(now=235.0)
        self.assertEqual(len(expired_list), 1)
        self.assertEqual(expired_list[0].state, LeaseState.EXPIRED)
        self.assertEqual(expired_list[0].epoch, 2)
        self.assertEqual(self.manager.expire_leases(now=235.0), [])

        # The same node may reacquire during its own grace period, with a new
        # epoch fencing old writes.
        same_node = self.manager.acquire_lease(
            "camera-1", "site-a", "edge-b", ttl_seconds=10.0, now=260.0
        )
        self.assertEqual(same_node.epoch, 3)
        self.assertEqual(same_node.expires_at, 270.0)
        with self.assertRaises(StaleOwnerError):
            self.manager.validate_formal_write("camera-1", "edge-b", 2, now=261.0)
        self.assertEqual(
            self.manager.validate_formal_write(
                "camera-1", "edge-b", 3, now=261.0
            ).epoch,
            3,
        )
        self.assertEqual(
            [lease.epoch for lease in self.manager.list_leases(now=261.0)],
            [3],
        )
        self.assertEqual(
            [entry.state for entry in self.manager.list_history("camera-1")],
            [
                LeaseState.EXPIRED,
                LeaseState.EXPIRED,
                LeaseState.ACTIVE,
            ],
        )

    def test_concurrent_acquire_and_transfer_have_single_owner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "leases.sqlite3"
            initializer = CameraLeaseManager(path, clock=lambda: 100.0)
            initializer.close()

            worker_count = 6
            managers = [
                CameraLeaseManager(path, clock=lambda: 100.0)
                for _ in range(worker_count)
            ]
            self.addCleanup(lambda: [manager.close() for manager in managers])
            barrier = threading.Barrier(worker_count)
            leases: list[CameraLease | None] = [None] * worker_count
            errors: list[BaseException | None] = [None] * worker_count

            def acquire_worker(index: int) -> None:
                barrier.wait()
                try:
                    leases[index] = managers[index].acquire_lease(
                        "shared-camera",
                        "site-a",
                        f"edge-{index}",
                        ttl_seconds=30.0,
                        grace_seconds=10.0,
                    )
                except BaseException as error:  # noqa: BLE001
                    errors[index] = error

            threads = [
                threading.Thread(target=acquire_worker, args=(index,))
                for index in range(worker_count)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10.0)
                self.assertFalse(thread.is_alive())

            winners = [
                (index, lease)
                for index, lease in enumerate(leases)
                if lease is not None
            ]
            self.assertEqual(len(winners), 1)
            winner_index, winner_lease = winners[0]
            self.assertEqual(winner_lease.epoch, 1)
            self.assertEqual(winner_lease.node_id, f"edge-{winner_index}")
            conflict_errors = [
                error for error in errors if isinstance(error, LeaseConflictError)
            ]
            self.assertEqual(len(conflict_errors), worker_count - 1)
            for index in range(worker_count):
                current = managers[index].get_lease("shared-camera")
                self.assertIsNotNone(current)
                assert current is not None
                self.assertEqual(current.epoch, 1)
                self.assertEqual(current.node_id, winner_lease.node_id)

            for index, manager in enumerate(managers):
                if index == winner_index:
                    self.assertEqual(
                        manager.validate_formal_write(
                            "shared-camera",
                            winner_lease.node_id,
                            1,
                            write_kind="recording_segment",
                            now=101.0,
                        ).epoch,
                        1,
                    )
                else:
                    with self.assertRaises(StaleOwnerError) as stale:
                        manager.validate_formal_write(
                            "shared-camera",
                            f"edge-{index}",
                            1,
                            now=101.0,
                        )
                    self.assertEqual(stale.exception.reason, "stale_owner")
            self.assertEqual(managers[0].rejection_count(), worker_count - 1)

            # Concurrent transfers from the same expected epoch fence all but
            # one winner.
            transfer_barrier = threading.Barrier(worker_count)
            transferred: list[CameraLease | None] = [None] * worker_count
            transfer_errors: list[BaseException | None] = [None] * worker_count

            def transfer_worker(index: int) -> None:
                transfer_barrier.wait()
                try:
                    transferred[index] = managers[index].transfer_lease(
                        "shared-camera",
                        f"new-edge-{index}",
                        expected_epoch=1,
                        ttl_seconds=30.0,
                        grace_seconds=10.0,
                        now=102.0,
                    )
                except BaseException as error:  # noqa: BLE001
                    transfer_errors[index] = error

            transfer_threads = [
                threading.Thread(target=transfer_worker, args=(index,))
                for index in range(worker_count)
            ]
            for thread in transfer_threads:
                thread.start()
            for thread in transfer_threads:
                thread.join(timeout=10.0)
                self.assertFalse(thread.is_alive())

            transfer_winners = [
                (index, lease)
                for index, lease in enumerate(transferred)
                if lease is not None
            ]
            self.assertEqual(len(transfer_winners), 1)
            transfer_index, transfer_winner = transfer_winners[0]
            self.assertEqual(transfer_winner.epoch, 2)
            self.assertEqual(transfer_winner.node_id, f"new-edge-{transfer_index}")
            self.assertEqual(
                len(
                    [
                        error
                        for error in transfer_errors
                        if isinstance(error, LeaseConflictError)
                    ]
                ),
                worker_count - 1,
            )
            current = managers[0].get_lease("shared-camera", now=103.0)
            self.assertIsNotNone(current)
            assert current is not None
            self.assertEqual(current.epoch, 2)
            self.assertEqual(current.node_id, f"new-edge-{transfer_index}")

            # Only the new winner token can submit formal writes.
            self.assertEqual(
                managers[0]
                .validate_formal_write(
                    "shared-camera",
                    transfer_winner.node_id,
                    2,
                    now=104.0,
                )
                .epoch,
                2,
            )
            with self.assertRaises(StaleOwnerError) as old_owner:
                managers[0].validate_formal_write(
                    "shared-camera",
                    winner_lease.node_id,
                    1,
                    now=104.0,
                )
            self.assertEqual(old_owner.exception.reason, "stale_epoch")
            for index in range(worker_count):
                if index == transfer_index:
                    continue
                with self.assertRaises(StaleOwnerError) as loser:
                    managers[0].validate_formal_write(
                        "shared-camera",
                        f"new-edge-{index}",
                        2,
                        now=104.0,
                    )
                self.assertEqual(loser.exception.reason, "stale_owner")
            self.assertEqual(
                [entry.epoch for entry in managers[0].list_history("shared-camera")],
                [1, 2],
            )

    def test_persistence_restart_closed_and_input_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lease-state.sqlite3"
            first = CameraLeaseManager(path, clock=lambda: 500.0)
            first.acquire_lease("front-door", "site-a", "edge-a", ttl_seconds=30.0)
            second_epoch = first.transfer_lease(
                "front-door", "edge-b", expected_epoch=1, now=501.0
            )
            self.assertEqual(second_epoch.epoch, 2)
            self.assertEqual(
                first.validate_formal_write(
                    "front-door", "edge-b", 2, now=502.0
                ).node_id,
                "edge-b",
            )
            first.close()
            self.assertTrue(first.closed)
            first.close()
            with self.assertRaises(LeaseClosedError):
                first.get_lease("front-door")
            with self.assertRaises(LeaseClosedError):
                first.acquire_lease("front-door", "site-a", "edge-a")
            with self.assertRaises(LeaseClosedError):
                first.validate_formal_write("front-door", "edge-b", 2)
            with self.assertRaises(LeaseClosedError):
                first.list_leases()
            with self.assertRaises(LeaseClosedError):
                first.list_rejections()
            with self.assertRaises(LeaseClosedError):
                first.expire_leases()
            with self.assertRaises(LeaseClosedError):
                first.release_lease("front-door", "edge-b", 2)

            reopened = CameraLeaseManager(path, clock=lambda: 503.0)
            self.addCleanup(reopened.close)
            restored = reopened.get_lease("front-door")
            self.assertIsNotNone(restored)
            assert restored is not None
            self.assertEqual(restored.epoch, 2)
            self.assertEqual(restored.node_id, "edge-b")
            self.assertEqual(restored.state, LeaseState.ACTIVE)
            with self.assertRaises(StaleOwnerError) as stale:
                reopened.validate_formal_write("front-door", "edge-a", 1, now=504.0)
            self.assertEqual(stale.exception.reason, "stale_epoch")
            rejections = reopened.list_rejections()
            self.assertEqual(len(rejections), 1)
            self.assertEqual(rejections[0].recorded_at, 504.0)
            self.assertEqual(rejections[0].node_id, "edge-a")
            self.assertEqual(
                [entry.epoch for entry in reopened.list_history("front-door")],
                [1, 2],
            )
            third = reopened.transfer_lease(
                "front-door", "edge-c", expected_epoch=2, now=505.0
            )
            self.assertEqual(third.epoch, 3)

            with CameraLeaseManager(path, clock=lambda: 505.0) as context:
                self.assertEqual(
                    context.get_lease("front-door").epoch,
                    3,  # type: ignore[union-attr]
                )
            self.assertTrue(context.closed)

        self.assertIs(LeaseManager, CameraLeaseManager)
        self.assertIsNone(self.manager.get_lease("missing"))
        self.assertEqual(self.manager.list_history("missing"), [])
        with self.assertRaises(LeaseNotFoundError):
            self.manager.transfer_lease("missing", "edge-a", expected_epoch=1)
        with self.assertRaises(LeaseNotFoundError):
            self.manager.release_lease("missing", "edge-a", 1)
        with self.assertRaises(LeaseNotFoundError):
            self.manager.revoke_lease("missing")
        self.assertEqual(self.manager.list_rejections(), [])

        invalid_calls: list[Any] = [
            lambda: CameraLeaseManager(":memory:", clock="now"),  # type: ignore[arg-type]
            lambda: CameraLeaseManager(":memory:", default_ttl=0.0),
            lambda: CameraLeaseManager(":memory:", default_grace=-1.0),
            lambda: CameraLeaseManager(":memory:", clock=lambda: -1.0).get_lease(
                "camera-1"
            ),
            lambda: self.manager.acquire_lease("", "site-a", "edge-a"),
            lambda: self.manager.acquire_lease(" camera ", "site-a", "edge-a"),
            lambda: self.manager.acquire_lease("camera-1", "", "edge-a"),
            lambda: self.manager.acquire_lease("camera-1", "site-a", "edge a"),
            lambda: self.manager.acquire_lease(
                "camera-1", "site-a", "edge-a", ttl_seconds=0.0
            ),
            lambda: self.manager.acquire_lease(
                "camera-1", "site-a", "edge-a", ttl_seconds=math.inf
            ),
            lambda: self.manager.acquire_lease(
                "camera-1", "site-a", "edge-a", grace_seconds=-1.0
            ),
            lambda: self.manager.acquire_lease(
                "camera-1", "site-a", "edge-a", expected_epoch=-1
            ),
            lambda: self.manager.acquire_lease(
                "camera-1", "site-a", "edge-a", now=-1.0
            ),
            lambda: self.manager.validate_formal_write("camera-1", "edge-a", 0),
            lambda: self.manager.validate_formal_write(
                "camera-1",
                "edge-a",
                True,  # type: ignore[arg-type]
            ),
            lambda: self.manager.validate_formal_write(
                "camera-1", "edge-a", 1, write_kind=""
            ),
            lambda: self.manager.validate_formal_write(
                "camera-1", "edge-a", 1, write_kind="x" * 200
            ),
            lambda: self.manager.list_rejections(limit=0),
            lambda: self.manager.renew_lease("camera-1", "edge-a", -1),
            lambda: self.manager.transfer_lease(
                "camera-1", "edge-a", expected_epoch=-1
            ),
            lambda: self.manager.acquire_lease("x" * 200, "site-a", "edge-a"),
        ]
        with self.assertRaises(LeaseConflictError):
            self.manager.acquire_lease(
                "camera-1",
                "site-a",
                "edge-a",
                expected_epoch=1,
                now=100.0,
            )
        for index, call in enumerate(invalid_calls):
            with self.subTest(index=index):
                with self.assertRaises(InvalidLeaseError):
                    call()


if __name__ == "__main__":
    unittest.main()
