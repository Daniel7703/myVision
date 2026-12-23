"""Tests for artifact storage, locking, publishing, invalidation and cleanup."""

import hashlib
import json
import multiprocessing
import os
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from myVision.detectors.adaptation.artifacts import (
    DEFAULT_STALE_STAGING_SECONDS,
    METADATA_FILE,
    STAGING_SUBDIR,
    ArtifactError,
    ArtifactStore,
    StoredArtifact,
)
from myVision.detectors.adaptation.capabilities import BackendCapability, capability_for
from myVision.util.path import is_contained_in

SOURCE_PATH = "/models/detector.onnx"
OTHER_SOURCE_PATH = "/models/other.onnx"
SOURCE_DIGEST = "d" * 64
OTHER_DIGEST = "e" * 64
MODEL_BYTES = b"original-model-bytes"
ARTIFACT_BYTES = b"rknn-artifact-bytes"


def _fingerprint(name: str) -> str:
    """A distinct, valid fingerprint per test scenario."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def _directory_bytes(path: Path) -> int:
    total = 0

    for root, _dirs, files in os.walk(path):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))

    return total


def _rknn_capability() -> BackendCapability:
    capability = capability_for("rknn")

    if capability is None:
        raise RuntimeError("the capability table no longer declares the rknn backend")

    return capability


def _hold_lock_worker(root: str, fingerprint: str, acquired: Any, release: Any) -> None:
    """Take the export lock in another process and hold it until told to let go."""
    store = ArtifactStore(root)
    lock = store.acquire(fingerprint, timeout=30)
    acquired.set()
    release.wait(30)

    if lock is not None:
        lock.release()


class _ArtifactTestCase(unittest.TestCase):
    """Gives every test its own artifact store and original model directory."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "optimized"
        self.store = ArtifactStore(self.root)
        self.capability = _rknn_capability()

        self.models = self.base / "models"
        self.models.mkdir()
        self.model = self.models / "detector.onnx"
        self.model.write_bytes(MODEL_BYTES)
        self.model_listing = sorted(os.listdir(self.models))
        self.last_staging: Path | None = None

    def publish(
        self,
        fingerprint: str,
        *,
        source_path: str = SOURCE_PATH,
        source_digest: str = SOURCE_DIGEST,
        model_id: str | None = None,
        backend: str | None = None,
        metadata_fingerprint: str | None = None,
        verification: dict[str, Any] | None = None,
        content: bytes = ARTIFACT_BYTES,
        artifact_name: str = "detector.rknn",
    ) -> StoredArtifact:
        """Stage an artifact and publish it the way a finished export would."""
        staging = self.store.new_staging_dir(fingerprint)
        self.last_staging = staging
        artifact = staging / self.capability.artifact_subdir / artifact_name
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(content)

        metadata: dict[str, Any] = {
            "fingerprint": metadata_fingerprint or fingerprint,
            "backend": backend or self.capability.key,
            "source_model": {
                "path": source_path,
                "digest": source_digest,
                "model_id": model_id,
            },
            "verification": (
                verification
                if verification is not None
                else {"passed": True, "completed": True}
            ),
        }

        return self.store.publish(fingerprint, staging, artifact, metadata)

    def metadata(self, fingerprint: str) -> dict[str, Any]:
        return json.loads(
            (self.store.artifact_dir(fingerprint) / METADATA_FILE).read_text(
                encoding="utf-8"
            )
        )

    def rewrite_metadata(self, fingerprint: str, **changes: Any) -> dict[str, Any]:
        metadata = self.metadata(fingerprint)
        metadata.update(changes)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).write_text(
            json.dumps(metadata), encoding="utf-8"
        )
        return metadata

    def assert_original_model_untouched(self) -> None:
        self.assertEqual(sorted(os.listdir(self.models)), self.model_listing)
        self.assertEqual(self.model.read_bytes(), MODEL_BYTES)


class TestArtifactPaths(_ArtifactTestCase):
    def test_artifact_dir_is_below_the_store_root(self) -> None:
        fingerprint = _fingerprint("paths")
        directory = self.store.artifact_dir(fingerprint)

        self.assertEqual(directory, self.root / fingerprint)
        self.assertTrue(is_contained_in(str(directory), str(self.root)))

    def test_artifact_dir_rejects_a_value_that_is_not_a_fingerprint(self) -> None:
        for value in ("not-a-fingerprint", "../escape", "A" * 64, "", "z" * 64):
            with self.subTest(value=value):
                with self.assertRaises(ArtifactError):
                    self.store.artifact_dir(value)

    def test_artifact_file_uses_the_backend_subdir_and_the_source_stem(self) -> None:
        fingerprint = _fingerprint("file")
        artifact = self.store.artifact_file(
            fingerprint, self.capability, "/models/detector.onnx"
        )

        self.assertEqual(
            artifact,
            self.root
            / fingerprint
            / self.capability.artifact_subdir
            / f"detector{self.capability.artifact_extension}",
        )
        self.assertTrue(is_contained_in(str(artifact), str(self.root)))

    def test_artifact_file_rejects_a_source_name_that_is_not_a_component(self) -> None:
        from dataclasses import replace

        fingerprint = _fingerprint("unusable")
        capability = replace(self.capability, artifact_extension="")

        with self.assertRaises(ArtifactError):
            self.store.artifact_file(fingerprint, capability, "..")

    def test_lock_path_is_below_the_store_root(self) -> None:
        fingerprint = _fingerprint("lock")
        lock_path = self.store.lock_path(fingerprint)

        self.assertTrue(is_contained_in(str(lock_path), str(self.root)))
        self.assertEqual(lock_path.parent.name, "locks")

    def test_staging_dir_is_below_the_store_root_and_unique(self) -> None:
        fingerprint = _fingerprint("staging")
        first = self.store.new_staging_dir(fingerprint)
        second = self.store.new_staging_dir(fingerprint)

        self.assertNotEqual(first, second)
        self.assertTrue(first.is_dir())
        self.assertTrue(is_contained_in(str(first), str(self.root)))
        self.assertEqual(first.parent, self.root / STAGING_SUBDIR)


class TestArtifactLocking(_ArtifactTestCase):
    def test_acquire_returns_none_while_another_process_holds_the_lock(self) -> None:
        fingerprint = _fingerprint("cross-process")
        context = multiprocessing.get_context("fork")
        acquired = context.Event()
        release = context.Event()
        process = context.Process(
            target=_hold_lock_worker,
            args=(str(self.root), fingerprint, acquired, release),
            daemon=True,
        )
        process.start()

        try:
            self.assertTrue(acquired.wait(30), "the other process never took the lock")

            started = time.monotonic()
            second = self.store.acquire(fingerprint, timeout=1)

            self.assertIsNone(second, "the export lock was granted twice")
            self.assertGreaterEqual(
                time.monotonic() - started,
                0.5,
                "acquire returned without waiting for the timeout",
            )
        finally:
            release.set()
            process.join(30)

            if process.is_alive():
                process.terminate()
                process.join(10)

        self.assertEqual(process.exitcode, 0)
        self.assertFalse(
            self.store.lock_path(fingerprint).exists(),
            "release left the lock file behind",
        )

        # a later attempt starts from a clean lock file
        third = self.store.acquire(fingerprint, timeout=5)
        self.assertIsNotNone(third)
        third.release()

    def test_acquire_returns_none_when_the_wait_times_out(self) -> None:
        fingerprint = _fingerprint("timeout")
        holder = self.store.acquire(fingerprint, timeout=5)
        self.assertIsNotNone(holder)

        try:
            self.assertIsNone(self.store.acquire(fingerprint, timeout=1))
        finally:
            holder.release()

        self.assertIsNotNone(self.store.acquire(fingerprint, timeout=5))

    def test_acquire_waits_for_the_holder_and_then_rechecks_the_artifact(self) -> None:
        fingerprint = _fingerprint("waiting")
        holder_ready = threading.Event()
        holder_finished = threading.Event()

        def holder() -> None:
            lock = ArtifactStore(self.root).acquire(fingerprint, timeout=30)

            if lock is None:
                holder_ready.set()
                return

            holder_ready.set()
            # the holder exports and publishes before it lets go of the lock
            time.sleep(0.2)
            self.publish(fingerprint)
            lock.release()
            holder_finished.set()

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 30)

        self.assertTrue(holder_ready.wait(30), "the holder never took the lock")

        waiter = self.store.acquire(fingerprint, timeout=30)

        self.assertIsNotNone(waiter, "the waiter never got the lock")
        self.assertTrue(holder_finished.is_set())

        # the artifact the holder published is already there, so a second export
        # is not needed; release may have removed the lock file, which is why
        # the artifact is checked again after acquiring
        self.assertTrue(self.store.artifact_dir(fingerprint).is_dir())
        self.assertIsNotNone(self.store.read_metadata(fingerprint))
        self.assertEqual(self.store.list_fingerprints(), [fingerprint])

        waiter.release()
        self.assert_original_model_untouched()

    def test_only_one_holder_can_hold_the_export_lock(self) -> None:
        fingerprint = _fingerprint("exclusive")
        holder = self.store.acquire(fingerprint, timeout=5)
        self.assertIsNotNone(holder)
        self.addCleanup(holder.release)

        waiter_started = threading.Event()
        waiter_locks: list[Any] = []

        def waiter() -> None:
            waiter_started.set()
            lock = ArtifactStore(self.root).acquire(fingerprint, timeout=30)

            if lock is not None:
                waiter_locks.append(lock)

        thread = threading.Thread(target=waiter, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 30)

        self.assertTrue(waiter_started.wait(30), "the waiter never started")
        # the waiter has to reach its polling loop before the holder lets go,
        # which is the state a second process is in while it waits for an export
        time.sleep(1.5)

        holder.release()
        thread.join(30)

        self.assertEqual(len(waiter_locks), 1, "the waiter never got the lock")
        self.addCleanup(waiter_locks[0].release)

        # the waiter now holds the lock, so nobody else may be given it
        third = self.store.acquire(fingerprint, timeout=1)

        if third is not None:
            self.addCleanup(third.release)

        self.assertIsNone(third, "the export lock was granted twice")


class TestArtifactPublish(_ArtifactTestCase):
    def test_publish_writes_the_metadata_of_the_artifact(self) -> None:
        fingerprint = _fingerprint("published")
        published = self.publish(fingerprint)
        directory = self.store.artifact_dir(fingerprint)

        self.assertTrue(directory.is_dir())
        self.assertEqual(published.directory, directory)
        self.assertEqual(published.artifact_path, published.artifact_path)
        self.assertTrue(published.artifact_path.is_file())
        self.assertEqual(published.artifact_path.read_bytes(), ARTIFACT_BYTES)

        metadata = self.metadata(fingerprint)
        self.assertEqual(metadata["fingerprint"], fingerprint)
        self.assertEqual(metadata["backend"], self.capability.key)
        self.assertEqual(
            metadata["artifact_file"],
            f"{self.capability.artifact_subdir}/detector.rknn",
        )
        self.assertGreaterEqual(metadata["size_bytes"], len(ARTIFACT_BYTES))
        self.assertEqual(
            datetime.fromisoformat(metadata["created_at"]).tzinfo is not None,
            True,
        )
        self.assertGreaterEqual(
            datetime.fromisoformat(metadata["last_used_at"]),
            datetime.fromisoformat(metadata["created_at"]),
        )
        self.assertEqual(metadata["source_model"]["digest"], SOURCE_DIGEST)
        self.assertEqual(metadata["verification"], {"passed": True, "completed": True})

    def test_publish_moves_the_staging_directory_into_place(self) -> None:
        fingerprint = _fingerprint("moved")
        self.publish(fingerprint)

        self.assertIsNotNone(self.last_staging)
        self.assertFalse(self.last_staging.exists())
        self.assertEqual(self.store.list_fingerprints(), [fingerprint])

    def test_publish_rejects_a_staging_directory_without_the_artifact_file(
        self,
    ) -> None:
        fingerprint = _fingerprint("empty-staging")
        staging = self.store.new_staging_dir(fingerprint)
        missing = staging / self.capability.artifact_subdir / "detector.rknn"

        with self.assertRaises(ArtifactError):
            self.store.publish(
                fingerprint,
                staging,
                missing,
                {"fingerprint": fingerprint, "backend": self.capability.key},
            )

        self.assertFalse(self.store.artifact_dir(fingerprint).exists())
        self.assertEqual(self.store.list_fingerprints(), [])

        self.store.discard_staging(staging)

        self.assertFalse(staging.exists())
        self.assertEqual(list((self.root / STAGING_SUBDIR).iterdir()), [])
        self.assert_original_model_untouched()

    def test_publish_rejects_an_artifact_outside_the_staging_directory(self) -> None:
        fingerprint = _fingerprint("outside")
        staging = self.store.new_staging_dir(fingerprint)
        outside = self.base / "outside" / "detector.rknn"
        outside.parent.mkdir(parents=True)
        outside.write_bytes(ARTIFACT_BYTES)

        with self.assertRaises(ArtifactError):
            self.store.publish(
                fingerprint,
                staging,
                outside,
                {"fingerprint": fingerprint, "backend": self.capability.key},
            )

        self.assertFalse(self.store.artifact_dir(fingerprint).exists())
        self.assertTrue(outside.is_file())
        self.store.discard_staging(staging)

    def test_discard_staging_leaves_nothing_behind(self) -> None:
        fingerprint = _fingerprint("discarded")
        staging = self.store.new_staging_dir(fingerprint)
        (staging / "half-written.rknn").write_bytes(b"partial")

        self.store.discard_staging(staging)

        self.assertFalse(staging.exists())
        self.assertEqual(self.store.list_fingerprints(), [])

    def test_sweep_staging_removes_only_abandoned_directories(self) -> None:
        abandoned = self.store.new_staging_dir(_fingerprint("abandoned"))
        (abandoned / "half-written.rknn").write_bytes(b"partial")
        fresh = self.store.new_staging_dir(_fingerprint("fresh"))
        (fresh / "half-written.rknn").write_bytes(b"partial")

        stale = time.time() - DEFAULT_STALE_STAGING_SECONDS - 60
        os.utime(abandoned, (stale, stale))

        removed = self.store.sweep_staging()

        self.assertEqual(removed, [abandoned.name])
        self.assertFalse(abandoned.exists())
        self.assertTrue((fresh / "half-written.rknn").is_file())
        self.assertEqual(self.store.list_fingerprints(), [])
        self.assert_original_model_untouched()

    def test_a_new_staging_dir_sweeps_abandoned_directories(self) -> None:
        abandoned = self.store.new_staging_dir(_fingerprint("swept"))
        stale = time.time() - DEFAULT_STALE_STAGING_SECONDS - 60
        os.utime(abandoned, (stale, stale))

        staging = self.store.new_staging_dir(_fingerprint("next"))

        self.assertFalse(abandoned.exists())
        self.assertTrue(staging.is_dir())
        self.assertEqual(self.store.list_fingerprints(), [])

    def test_publish_replaces_an_artifact_that_is_already_published(self) -> None:
        fingerprint = _fingerprint("replaced")
        self.publish(fingerprint, content=b"first-export")
        self.publish(fingerprint, content=b"second-export")

        directory = self.store.artifact_dir(fingerprint)
        self.assertEqual(
            (
                directory / self.capability.artifact_subdir / "detector.rknn"
            ).read_bytes(),
            b"second-export",
        )
        self.assertEqual(self.store.list_fingerprints(), [fingerprint])

    def test_publish_never_writes_next_to_the_original_model(self) -> None:
        self.publish(_fingerprint("isolated"))
        self.assert_original_model_untouched()


class TestArtifactValidation(_ArtifactTestCase):
    def test_validate_accepts_a_published_artifact(self) -> None:
        fingerprint = _fingerprint("valid")
        published = self.publish(fingerprint)

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertEqual(reason, "")
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact.fingerprint, fingerprint)
        self.assertEqual(artifact.directory, self.store.artifact_dir(fingerprint))
        self.assertEqual(artifact.artifact_path, published.artifact_path)
        self.assertTrue(artifact.artifact_path.is_file())
        self.assertEqual(artifact.metadata["backend"], self.capability.key)

    def test_validate_rejects_a_metadata_fingerprint_that_does_not_match(self) -> None:
        fingerprint = _fingerprint("other-fingerprint")
        self.publish(fingerprint, metadata_fingerprint=_fingerprint("something-else"))

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("fingerprint", reason)

    def test_validate_rejects_an_artifact_of_another_backend(self) -> None:
        fingerprint = _fingerprint("other-backend")
        self.publish(fingerprint, backend="openvino:NPU")

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("openvino:NPU", reason)
        self.assertIn(self.capability.key, reason)

    def test_validate_rejects_an_artifact_built_from_other_model_content(self) -> None:
        fingerprint = _fingerprint("other-digest")
        self.publish(fingerprint, source_digest=OTHER_DIGEST)

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("different model content", reason)

    def test_validate_rejects_an_artifact_that_did_not_pass_verification(self) -> None:
        fingerprint = _fingerprint("unverified")
        self.publish(
            fingerprint,
            verification={"passed": False, "completed": True, "reason": "too far off"},
        )

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("equivalence", reason)

    def test_validate_rejects_a_verification_that_never_completed(self) -> None:
        fingerprint = _fingerprint("incomplete")
        self.publish(fingerprint, verification={"passed": False, "completed": False})

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("equivalence", reason)

    def test_validate_rejects_an_artifact_that_was_never_published(self) -> None:
        artifact, reason = self.store.validate(
            _fingerprint("missing"), self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("no artifact is cached", reason)

    def test_validate_rejects_an_artifact_without_metadata(self) -> None:
        fingerprint = _fingerprint("no-metadata")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).unlink()

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("metadata", reason)

    def test_validate_rejects_metadata_that_cannot_be_read(self) -> None:
        fingerprint = _fingerprint("broken-metadata")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).write_text(
            "{not json", encoding="utf-8"
        )

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("metadata", reason)

    def test_validate_rejects_metadata_that_is_not_an_object(self) -> None:
        fingerprint = _fingerprint("list-metadata")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).write_text(
            "[1, 2, 3]", encoding="utf-8"
        )

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("metadata", reason)

    def test_validate_rejects_an_artifact_file_that_is_missing(self) -> None:
        fingerprint = _fingerprint("missing-file")
        published = self.publish(fingerprint)
        published.artifact_path.unlink()

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertTrue(reason.strip())

    def test_validate_rejects_metadata_that_points_outside_the_directory(self) -> None:
        fingerprint = _fingerprint("escaping")
        self.publish(fingerprint)

        for artifact_file in ("../escape.rknn", "/etc/passwd"):
            with self.subTest(artifact_file=artifact_file):
                self.rewrite_metadata(fingerprint, artifact_file=artifact_file)

                artifact, reason = self.store.validate(
                    fingerprint, self.capability, SOURCE_DIGEST
                )

                self.assertIsNone(artifact)
                self.assertIn("unusable file", reason)

    def test_validate_rejects_a_value_that_is_not_a_fingerprint(self) -> None:
        with self.assertRaises(ArtifactError):
            self.store.validate("../escape", self.capability, SOURCE_DIGEST)

    def test_touch_updates_the_last_used_time(self) -> None:
        fingerprint = _fingerprint("touched")
        self.publish(fingerprint)
        self.rewrite_metadata(
            fingerprint, last_used_at=datetime(2020, 1, 1, tzinfo=UTC).isoformat()
        )

        self.store.touch(fingerprint)

        touched = datetime.fromisoformat(self.metadata(fingerprint)["last_used_at"])
        self.assertGreater(touched, datetime(2020, 1, 1, tzinfo=UTC))

    def test_touch_ignores_an_artifact_without_metadata(self) -> None:
        fingerprint = _fingerprint("untouched")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).unlink()

        self.store.touch(fingerprint)

        self.assertFalse(
            (self.store.artifact_dir(fingerprint) / METADATA_FILE).exists()
        )


class TestArtifactInvalidation(_ArtifactTestCase):
    def test_a_corrupt_artifact_without_metadata_can_be_discarded(self) -> None:
        fingerprint = _fingerprint("corrupt-metadata")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).unlink()

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )
        self.assertIsNone(artifact)

        self.store.discard(fingerprint, reason=reason)

        self.assertFalse(self.store.artifact_dir(fingerprint).exists())
        self.assertEqual(self.store.list_fingerprints(), [])
        self.assert_original_model_untouched()

    def test_a_corrupt_artifact_with_unreadable_metadata_can_be_discarded(self) -> None:
        fingerprint = _fingerprint("corrupt-json")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).write_text(
            "not json at all", encoding="utf-8"
        )

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )
        self.assertIsNone(artifact)

        self.store.discard(fingerprint, reason=reason)

        self.assertFalse(self.store.artifact_dir(fingerprint).exists())
        self.assert_original_model_untouched()

    def test_a_corrupt_artifact_without_its_file_can_be_discarded(self) -> None:
        fingerprint = _fingerprint("corrupt-file")
        published = self.publish(fingerprint)
        published.artifact_path.unlink()

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )
        self.assertIsNone(artifact)

        self.store.discard(fingerprint, reason=reason)

        self.assertFalse(self.store.artifact_dir(fingerprint).exists())
        self.assert_original_model_untouched()

    def test_discard_is_safe_for_an_artifact_that_is_not_there(self) -> None:
        self.store.discard(_fingerprint("never-published"), reason="nothing to do")
        self.assertEqual(self.store.list_fingerprints(), [])

    def test_list_fingerprints_ignores_directories_that_are_not_artifacts(self) -> None:
        fingerprint = _fingerprint("listed")
        self.publish(fingerprint)
        (self.root / "not-a-fingerprint").mkdir(parents=True, exist_ok=True)
        (self.root / STAGING_SUBDIR).mkdir(parents=True, exist_ok=True)

        self.assertEqual(self.store.list_fingerprints(), [fingerprint])

    def test_list_fingerprints_is_empty_without_a_store(self) -> None:
        self.assertEqual(ArtifactStore(self.base / "missing").list_fingerprints(), [])


class TestArtifactSizeCap(_ArtifactTestCase):
    def _publish_three(self) -> tuple[str, str, str]:
        oldest = _fingerprint("oldest")
        middle = _fingerprint("middle")
        newest = _fingerprint("newest")

        for fingerprint, day in ((oldest, 1), (middle, 2), (newest, 3)):
            self.publish(fingerprint, content=b"x" * 2048)
            self.rewrite_metadata(
                fingerprint,
                last_used_at=datetime(2026, 1, day, tzinfo=UTC).isoformat(),
            )

        return oldest, middle, newest

    def test_size_cap_evicts_the_least_recently_used_artifact(self) -> None:
        oldest, middle, newest = self._publish_three()
        sizes = {
            fingerprint: _directory_bytes(self.store.artifact_dir(fingerprint))
            for fingerprint in (oldest, middle, newest)
        }
        total = sum(sizes.values())
        capped = ArtifactStore(self.root, max_total_bytes=total - sizes[oldest] + 1)

        evicted = capped.enforce_size_cap()

        self.assertEqual(evicted, [oldest])
        self.assertFalse(self.store.artifact_dir(oldest).exists())
        self.assertTrue(self.store.artifact_dir(middle).exists())
        self.assertTrue(self.store.artifact_dir(newest).exists())
        self.assert_original_model_untouched()

    def test_size_cap_never_evicts_a_protected_fingerprint(self) -> None:
        oldest, middle, newest = self._publish_three()
        sizes = {
            fingerprint: _directory_bytes(self.store.artifact_dir(fingerprint))
            for fingerprint in (oldest, middle, newest)
        }
        total = sum(sizes.values())
        capped = ArtifactStore(self.root, max_total_bytes=total - sizes[oldest] + 1)

        evicted = capped.enforce_size_cap(protect=(oldest,))

        self.assertEqual(evicted, [middle])
        self.assertTrue(self.store.artifact_dir(oldest).exists())
        self.assertFalse(self.store.artifact_dir(middle).exists())
        self.assertTrue(self.store.artifact_dir(newest).exists())

    def test_size_cap_evicts_nothing_below_the_cap(self) -> None:
        oldest, middle, newest = self._publish_three()
        total = sum(
            _directory_bytes(self.store.artifact_dir(fingerprint))
            for fingerprint in (oldest, middle, newest)
        )

        evicted = ArtifactStore(self.root, max_total_bytes=total).enforce_size_cap()

        self.assertEqual(evicted, [])
        self.assertEqual(
            self.store.list_fingerprints(), sorted([oldest, middle, newest])
        )

    def test_size_cap_evicts_until_the_total_fits(self) -> None:
        oldest, middle, newest = self._publish_three()
        sizes = {
            fingerprint: _directory_bytes(self.store.artifact_dir(fingerprint))
            for fingerprint in (oldest, middle, newest)
        }
        total = sum(sizes.values())
        capped = ArtifactStore(self.root, max_total_bytes=total - sizes[oldest])

        evicted = capped.enforce_size_cap()

        self.assertEqual(evicted, [oldest])
        self.assertEqual(self.store.list_fingerprints(), sorted([middle, newest]))

    def test_touch_keeps_an_artifact_from_being_the_least_recently_used(self) -> None:
        oldest, middle, newest = self._publish_three()
        self.store.touch(oldest)
        sizes = {
            fingerprint: _directory_bytes(self.store.artifact_dir(fingerprint))
            for fingerprint in (oldest, middle, newest)
        }
        total = sum(sizes.values())
        capped = ArtifactStore(self.root, max_total_bytes=total - sizes[middle] + 1)

        evicted = capped.enforce_size_cap()

        self.assertEqual(evicted, [middle])
        self.assertTrue(self.store.artifact_dir(oldest).exists())


class TestArtifactRemovalForSource(_ArtifactTestCase):
    def test_remove_for_source_deletes_every_artifact_of_a_source_path(self) -> None:
        first = self.publish(_fingerprint("path-first"))
        second = self.publish(_fingerprint("path-second"))
        other = self.publish(_fingerprint("path-other"), source_path=OTHER_SOURCE_PATH)

        removed = self.store.remove_for_source(source_path=SOURCE_PATH)

        self.assertEqual(
            sorted(removed), sorted([first.fingerprint, second.fingerprint])
        )
        self.assertEqual(self.store.list_fingerprints(), [other.fingerprint])
        self.assert_original_model_untouched()

    def test_remove_for_source_refines_a_source_path_with_a_digest(self) -> None:
        matching = self.publish(
            _fingerprint("digest-match"), source_digest=OTHER_DIGEST
        )
        same_path = self.publish(_fingerprint("digest-other"))

        removed = self.store.remove_for_source(
            source_path=SOURCE_PATH, source_digest=OTHER_DIGEST
        )

        self.assertEqual(removed, [matching.fingerprint])
        self.assertEqual(self.store.list_fingerprints(), [same_path.fingerprint])

    def test_remove_for_source_deletes_every_artifact_of_a_model_id(self) -> None:
        first = self.publish(_fingerprint("id-first"), model_id="plus-1234")
        second = self.publish(
            _fingerprint("id-second"),
            source_path=OTHER_SOURCE_PATH,
            model_id="plus-1234",
        )
        other = self.publish(_fingerprint("id-other"), model_id="plus-9999")

        removed = self.store.remove_for_source(model_id="plus-1234")

        self.assertEqual(
            sorted(removed), sorted([first.fingerprint, second.fingerprint])
        )
        self.assertEqual(self.store.list_fingerprints(), [other.fingerprint])

    def test_remove_for_source_deletes_every_artifact_of_a_digest_alone(self) -> None:
        # model content identifies a model on its own, so a digest selects the
        # artifacts that were built from it without naming a path
        matching = self.publish(
            _fingerprint("digest-alone"), source_digest=OTHER_DIGEST
        )
        other = self.publish(_fingerprint("digest-alone-other"))

        removed = self.store.remove_for_source(source_digest=OTHER_DIGEST)

        self.assertEqual(removed, [matching.fingerprint])
        self.assertFalse(self.store.artifact_dir(matching.fingerprint).exists())
        self.assertTrue(self.store.artifact_dir(other.fingerprint).exists())

    def test_remove_for_source_removes_nothing_for_an_unknown_model(self) -> None:
        published = self.publish(_fingerprint("unknown"))

        self.assertEqual(self.store.remove_for_source(source_path="/models/none"), [])
        self.assertEqual(self.store.remove_for_source(model_id="plus-none"), [])
        self.assertEqual(
            self.store.remove_for_source(
                source_path=SOURCE_PATH, source_digest="f" * 64
            ),
            [],
        )
        self.assertEqual(self.store.list_fingerprints(), [published.fingerprint])

    def test_find_for_source_skips_artifacts_without_metadata(self) -> None:
        fingerprint = _fingerprint("no-metadata")
        self.publish(fingerprint)
        (self.store.artifact_dir(fingerprint) / METADATA_FILE).unlink()

        self.assertEqual(self.store.find_for_source(source_path=SOURCE_PATH), [])
