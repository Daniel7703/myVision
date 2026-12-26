"""Tests for the SQLite local state store."""

from __future__ import annotations

import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from myVision.scale.local_state import (
    InvalidLocalStateError,
    LocalStateClosedError,
    LocalStateStore,
)


class TestLocalStateStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "state" / "local-state.sqlite3"

    def test_memory_store_is_isolated_per_instance(self) -> None:
        with (
            LocalStateStore(":memory:") as first,
            LocalStateStore(":memory:") as second,
        ):
            first.put_state("node", "identity", {"node_id": "edge-a"})
            self.assertEqual(
                first.get_state("node", "identity"),
                {"node_id": "edge-a"},
            )
            self.assertIsNone(second.get_state("node", "identity"))

    def test_config_history_checkpoint_and_offline_startup(self) -> None:
        first_snapshot = {"cameras": {"front": {"enabled": True}}}
        latest_snapshot = {
            "cameras": {"front": {"enabled": False}},
            "scale": {"workers": 2},
        }
        with LocalStateStore(self.db_path) as store:
            self.assertIsNone(store.load_config())
            saved_first = store.save_config(
                first_snapshot,
                version=1,
                etag='"v1"',
                node_id="edge-a",
            )
            saved_latest = store.save_config(
                latest_snapshot,
                version=5,
                etag='"v5"',
                node_id="edge-a",
            )
            latest_snapshot["cameras"]["front"]["enabled"] = True
            store.save_config(
                {"desired": True}, version=2, etag='"v2"', node_id="edge-a"
            )
            store.save_config({"global": "neutral"}, version=3, etag='"neutral"')

            self.assertEqual(saved_first.version, 1)
            self.assertEqual(saved_first.node_id, "edge-a")
            self.assertFalse(saved_latest.snapshot["cameras"]["front"]["enabled"])

            checkpoint = store.save_checkpoint(
                "events-outbox",
                {"cursor": 4},
                sequence=4,
            )
            self.assertEqual(checkpoint.sequence, 4)
            next_checkpoint = store.save_checkpoint(
                "events-outbox",
                {"cursor": 8},
            )
            self.assertEqual(next_checkpoint.sequence, 5)
            store.save_checkpoint("recording", ["segment-1"], sequence=0)

            entry1 = store.put_state(
                "node",
                "identity",
                {"node_id": "edge-a", "epoch": 7},
            )
            entry2 = store.put_state(
                "node",
                "identity",
                {"node_id": "edge-a", "epoch": 8},
            )
            self.assertEqual((entry1.version, entry2.version), (1, 2))

        with LocalStateStore(self.db_path) as reopened:
            config = reopened.load_config(node_id="edge-a")
            self.assertIsNotNone(config)
            assert config is not None
            self.assertEqual(config.version, 5)
            self.assertEqual(config.etag, '"v5"')
            self.assertEqual(
                config.snapshot,
                {
                    "cameras": {"front": {"enabled": False}},
                    "scale": {"workers": 2},
                },
            )
            self.assertIsNone(reopened.load_config(node_id="missing"))
            neutral = reopened.load_config()
            self.assertIsNotNone(neutral)
            assert neutral is not None
            self.assertEqual(neutral.version, 3)
            self.assertIsNone(neutral.node_id)
            versions = reopened.list_config_versions(node_id="edge-a")
            self.assertEqual([item.version for item in versions], [1, 2, 5])
            limited = reopened.list_config_versions(node_id="edge-a", limit=2)
            self.assertEqual([item.version for item in limited], [1, 2])

            loaded_checkpoint = reopened.load_checkpoint("events-outbox")
            self.assertIsNotNone(loaded_checkpoint)
            assert loaded_checkpoint is not None
            self.assertEqual(loaded_checkpoint.payload, {"cursor": 8})
            self.assertEqual(loaded_checkpoint.sequence, 5)

            startup = reopened.startup_state(node_id="edge-a")
            self.assertIsNotNone(startup.config)
            assert startup.config is not None
            self.assertEqual(startup.config.version, 5)
            self.assertEqual(
                [checkpoint.name for checkpoint in startup.checkpoints],
                ["events-outbox", "recording"],
            )
            self.assertEqual(len(startup.state_entries), 1)
            self.assertEqual(startup.state_entries[0].value["epoch"], 8)

            config.snapshot["mutated"] = True
            reloaded = reopened.load_config(node_id="edge-a")
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertNotIn("mutated", reloaded.snapshot)

    def test_checkpoint_sequence_and_generic_state_versions(self) -> None:
        fixed_time = 123.5
        with LocalStateStore(self.db_path, clock=lambda: fixed_time) as store:
            checkpoint = store.save_checkpoint("a", {"x": 1})
            self.assertEqual(checkpoint.sequence, 1)
            self.assertEqual(checkpoint.updated_at, fixed_time)
            checkpoint2 = store.save_checkpoint("a", {"x": 2})
            self.assertEqual(checkpoint2.sequence, 2)
            with self.assertRaises(InvalidLocalStateError):
                store.save_checkpoint("a", {"x": 3}, sequence=1)
            same_sequence = store.save_checkpoint("a", {"x": 4}, sequence=2)
            self.assertEqual(same_sequence.sequence, 2)
            zero_sequence = store.save_checkpoint("b", {"x": 1}, sequence=0)
            self.assertEqual(zero_sequence.sequence, 0)

            self.assertTrue(store.delete_checkpoint("a"))
            self.assertFalse(store.delete_checkpoint("a"))
            self.assertIsNone(store.load_checkpoint("a"))
            self.assertEqual(
                [item.name for item in store.list_checkpoints()],
                ["b"],
            )

            entry = store.put_state("node", "epoch", 1)
            self.assertEqual(entry.version, 1)
            entry = store.put_state("node", "epoch", 2)
            self.assertEqual(entry.version, 2)
            self.assertEqual(entry.updated_at, fixed_time)
            self.assertEqual(store.get_state("node", "epoch"), 2)
            self.assertEqual(store.get_state("node", "missing", "fallback"), "fallback")
            self.assertIsNone(store.get_state("node", "missing"))
            store.put_state("outbox", "sequence", 42)
            self.assertEqual(
                [(item.namespace, item.key) for item in store.list_state()],
                [("node", "epoch"), ("outbox", "sequence")],
            )
            self.assertEqual(
                [item.key for item in store.list_state("node")],
                ["epoch"],
            )

            mutable = [1]
            store.put_state("extra", "items", mutable)
            mutable.append(2)
            self.assertEqual(store.get_state("extra", "items"), [1])

            self.assertTrue(store.delete_state("node", "epoch"))
            self.assertFalse(store.delete_state("node", "epoch"))
            self.assertIsNone(store.get_state_entry("node", "epoch"))

    def test_concurrent_writers_persist_without_lost_updates(self) -> None:
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)
        with LocalStateStore(self.db_path) as store:

            def worker(index: int) -> None:
                try:
                    barrier.wait(timeout=2)
                    for iteration in range(25):
                        store.save_checkpoint(
                            f"worker-{index}",
                            {"iteration": iteration},
                        )
                        store.put_state("worker", str(index), iteration)
                        store.save_config(
                            {"worker": index, "iteration": iteration},
                            version=iteration + 1,
                            etag=f'"{index}-{iteration}"',
                            node_id=f"node-{index}",
                        )
                except BaseException as err:
                    errors.append(err)

            threads = [
                threading.Thread(target=worker, args=(index,)) for index in range(4)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            for thread in threads:
                self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            for index in range(4):
                checkpoint = store.load_checkpoint(f"worker-{index}")
                self.assertIsNotNone(checkpoint)
                assert checkpoint is not None
                self.assertEqual(checkpoint.sequence, 25)
                config = store.load_config(node_id=f"node-{index}")
                self.assertIsNotNone(config)
                assert config is not None
                self.assertEqual(config.version, 25)
                entry = store.get_state_entry("worker", str(index))
                self.assertIsNotNone(entry)
                assert entry is not None
                self.assertEqual(entry.version, 25)

    def test_batch_delete_namespace_and_prefix_leave_other_state(self) -> None:
        with LocalStateStore(self.db_path) as store:
            store.put_state("events", "evt-1", {"event_id": "evt-1"})
            store.put_state("events", "evt-2", {"event_id": "evt-2"})
            store.put_state("outbox_enqueued", "event:evt-1", {"kind": "event"})
            store.put_state(
                "outbox_enqueued",
                "snapshot_index:snap-1",
                {"kind": "snapshot_index"},
            )
            store.put_state("status", "summary", {"online": True})
            store.save_checkpoint("sync", {"cursor": 1})
            self.assertEqual(store.delete_namespace("events"), 2)
            self.assertEqual(store.list_state("events"), ())
            self.assertEqual(store.delete_state_prefix("outbox_enqueued", "event:"), 1)
            self.assertEqual(
                store.list_state("outbox_enqueued")[0].key,
                "snapshot_index:snap-1",
            )
            self.assertEqual(store.get_state("status", "summary"), {"online": True})
            self.assertIsNotNone(store.load_checkpoint("sync"))
            with self.assertRaises(InvalidLocalStateError):
                store.delete_namespace("")
            with self.assertRaises(InvalidLocalStateError):
                store.delete_state_prefix("outbox_enqueued", "")

    def test_validation_and_closed_errors(self) -> None:
        with LocalStateStore(self.db_path) as store:
            with self.assertRaises(InvalidLocalStateError):
                store.save_config({}, version=0, etag='"v0"')
            with self.assertRaises(InvalidLocalStateError):
                store.save_config({}, version=True, etag='"v1"')  # type: ignore[arg-type]
            with self.assertRaises(InvalidLocalStateError):
                store.save_config({}, version=1, etag="")
            with self.assertRaises(InvalidLocalStateError):
                store.save_config({}, version=1, etag='"v1"', node_id="")
            with self.assertRaises(InvalidLocalStateError):
                store.save_config({"bad": object()}, version=1, etag='"v1"')
            with self.assertRaises(InvalidLocalStateError):
                store.save_config(["not", "mapping"], version=1, etag='"v1"')  # type: ignore[arg-type]
            with self.assertRaises(InvalidLocalStateError):
                store.save_checkpoint("", {})
            with self.assertRaises(InvalidLocalStateError):
                store.save_checkpoint("a", {"bad": object()})
            with self.assertRaises(InvalidLocalStateError):
                store.save_checkpoint("a", {}, sequence=-1)
            with self.assertRaises(InvalidLocalStateError):
                store.put_state("", "key", 1)
            with self.assertRaises(InvalidLocalStateError):
                store.put_state("ns", "", 1)
            with self.assertRaises(InvalidLocalStateError):
                store.put_state("ns", "key", {"bad": object()})
            with self.assertRaises(InvalidLocalStateError):
                store.list_state("")
            with self.assertRaises(InvalidLocalStateError):
                store.list_config_versions(node_id="edge-a", limit=0)
            with self.assertRaises(InvalidLocalStateError):
                store.load_config(node_id="")

        nan_store = LocalStateStore(
            Path(self._tmp.name) / "nan.sqlite3",
            clock=lambda: float("nan"),
        )
        self.addCleanup(nan_store.close)
        with self.assertRaises(InvalidLocalStateError):
            nan_store.save_config({}, version=1, etag='"v1"')

        with LocalStateStore(self.db_path) as store:
            pass
        self.assertTrue(store.closed)
        store.close()
        with self.assertRaises(LocalStateClosedError):
            store.load_config()
        with self.assertRaises(LocalStateClosedError):
            store.save_config({}, version=1, etag='"v1"')
        with self.assertRaises(LocalStateClosedError):
            store.save_checkpoint("a", {})
        with self.assertRaises(LocalStateClosedError):
            store.load_checkpoint("a")
        with self.assertRaises(LocalStateClosedError):
            store.put_state("ns", "key", 1)
        with self.assertRaises(LocalStateClosedError):
            store.get_state("ns", "key")
        with self.assertRaises(LocalStateClosedError):
            store.delete_state("ns", "key")
        with self.assertRaises(LocalStateClosedError):
            store.list_state()
        with self.assertRaises(LocalStateClosedError):
            store.startup_state()


if __name__ == "__main__":
    unittest.main()
