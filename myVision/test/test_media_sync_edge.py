"""Tests for control-plane edge orchestration during media sync jobs."""

from __future__ import annotations

import asyncio
import copy
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

from myVision.jobs.manager import clear_current_job
from myVision.jobs.media_sync import (
    MediaSyncJob,
    MediaSyncRunner,
    start_media_sync_job,
)
from myVision.scale.edge_commands import EdgeCommandBroker, EdgeCommandOutcome
from myVision.types import JobStatusTypesEnum
from myVision.util.media import MediaSyncResults, SyncResult

_EDGE_RESULT_KEYS = {
    "media_type",
    "files_checked",
    "orphans_found",
    "orphans_deleted",
    "files_deleted",
    "records_deleted",
    "skipped",
    "bytes_reclaimed",
    "aborted",
    "error",
    "supported",
}


class _LoopThread:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self.loop.run_forever()

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5.0)
        self.loop.close()


class _HangingWebSocket:
    def __init__(self, node_id: str) -> None:
        self.node_id = node_id
        self.messages: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


class _FakeBroker:
    def __init__(
        self,
        nodes: tuple[str, ...] = (),
        outcomes: dict[str, EdgeCommandOutcome] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.nodes = nodes
        self.outcomes = outcomes or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def online_nodes(self) -> tuple[str, ...]:
        return self.nodes

    def send_and_wait(
        self,
        node_ids: list[str],
        name: str,
        payload: dict[str, Any],
        *,
        timeout: float = 300.0,
    ) -> dict[str, EdgeCommandOutcome]:
        self.calls.append(
            {
                "node_ids": list(node_ids),
                "name": name,
                "payload": copy.deepcopy(payload),
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        return {
            node_id: self.outcomes[node_id]
            for node_id in node_ids
            if node_id in self.outcomes
        }


def _ok_outcome(
    node_id: str,
    results: dict[str, Any],
    *,
    command_id: str | None = None,
    error: str | None = None,
) -> EdgeCommandOutcome:
    return EdgeCommandOutcome(
        node_id=node_id,
        command_id=command_id or f"cmd-{node_id}",
        status="ok",
        result={"results": results},
        error=error,
    )


def _edge_type_result(
    media_type: str,
    *,
    files_checked: int = 0,
    orphans_found: int = 0,
    orphans_deleted: int = 0,
    files_deleted: int = 0,
    records_deleted: int = 0,
    skipped: int = 0,
    bytes_reclaimed: int = 0,
    error: str | None = None,
    supported: bool = True,
) -> dict[str, Any]:
    return {
        "media_type": media_type,
        "files_checked": files_checked,
        "orphans_found": orphans_found,
        "orphans_deleted": orphans_deleted,
        "files_deleted": files_deleted,
        "records_deleted": records_deleted,
        "skipped": skipped,
        "bytes_reclaimed": bytes_reclaimed,
        "aborted": False,
        "error": error,
        "supported": supported,
    }


def _local_results(*, reset: bool = False) -> MediaSyncResults:
    return MediaSyncResults(
        reset=reset,
        recordings=SyncResult(
            media_type="recordings",
            files_checked=10,
            files_deleted=3,
            records_deleted=2,
            skipped=1,
            bytes_reclaimed=300,
        ),
    )


class TestMediaSyncEdgeOrchestration(unittest.TestCase):
    def tearDown(self) -> None:
        clear_current_job("media_sync")

    def test_reset_orchestration_sends_command_and_aggregates_results(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-b", "edge-a"),
            outcomes={
                "edge-a": _ok_outcome(
                    "edge-a",
                    {
                        "recordings": _edge_type_result(
                            "recordings",
                            files_checked=4,
                            files_deleted=2,
                            records_deleted=1,
                            bytes_reclaimed=100,
                        ),
                        "event_snapshots": _edge_type_result(
                            "event_snapshots", files_deleted=1, bytes_reclaimed=50
                        ),
                        "events": _edge_type_result("events", records_deleted=3),
                    },
                ),
                "edge-b": _ok_outcome(
                    "edge-b",
                    {
                        "recordings": _edge_type_result(
                            "recordings", files_deleted=1, skipped=1, bytes_reclaimed=25
                        ),
                        "event_snapshots": _edge_type_result("event_snapshots"),
                        "events": _edge_type_result("events", records_deleted=1),
                    },
                ),
            },
        )
        job = MediaSyncJob(reset=True, media_types=["all"])
        runner = MediaSyncRunner(
            job,
            broadcast=False,
            edge_command_broker=broker,
            edge_command_timeout=12.5,
        )

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(reset=True),
        ) as sync_mock:
            runner.run()

        sync_mock.assert_called_once_with(
            dry_run=False,
            media_types=["all"],
            force=False,
            reset=True,
        )
        self.assertEqual(job.status, JobStatusTypesEnum.success)
        self.assertEqual(len(broker.calls), 1)
        call = broker.calls[0]
        self.assertEqual(call["node_ids"], ["edge-b", "edge-a"])
        self.assertEqual(call["name"], "media_sync")
        self.assertEqual(call["timeout"], 12.5)
        self.assertEqual(
            call["payload"],
            {
                "job_id": job.id,
                "reset": True,
                "media_types": ["all"],
                "dry_run": False,
                "force": False,
                "verbose": False,
            },
        )

        results = job.results
        assert results is not None
        self.assertTrue(results["reset"])
        self.assertEqual(results["recordings"]["files_deleted"], 3)
        self.assertEqual(results["totals"]["files_deleted"], 3)
        self.assertEqual(len(results["edge_nodes"]), 2)
        self.assertEqual(
            [node["node_id"] for node in results["edge_nodes"]],
            ["edge-b", "edge-a"],
        )
        self.assertTrue(
            all(node["status"] == "success" for node in results["edge_nodes"])
        )
        self.assertEqual(
            results["edge_totals"],
            {
                "files_deleted": 4,
                "records_deleted": 5,
                "skipped": 1,
                "bytes_reclaimed": 175,
            },
        )

    def test_normal_sync_orchestration_preserves_dry_run_payload(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-1",),
            outcomes={
                "edge-1": _ok_outcome(
                    "edge-1",
                    {
                        "recordings": _edge_type_result(
                            "recordings",
                            files_checked=3,
                            orphans_found=1,
                            orphans_deleted=1,
                            files_deleted=1,
                            bytes_reclaimed=40,
                        )
                    },
                )
            },
        )
        job = MediaSyncJob(
            dry_run=True, media_types=["recordings"], force=True, verbose=True
        )
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with (
            tempfile.TemporaryDirectory() as report_dir,
            patch("myVision.jobs.media_sync.CONFIG_DIR", report_dir),
            patch(
                "myVision.jobs.media_sync.sync_all_media",
                return_value=_local_results(),
            ) as sync_mock,
        ):
            runner.run()

        sync_mock.assert_called_once_with(
            dry_run=True,
            media_types=["recordings"],
            force=True,
            reset=False,
        )
        self.assertEqual(job.status, JobStatusTypesEnum.success)
        payload = broker.calls[0]["payload"]
        self.assertEqual(payload["reset"], False)
        self.assertEqual(payload["dry_run"], True)
        self.assertEqual(payload["force"], True)
        self.assertEqual(payload["verbose"], True)
        self.assertEqual(payload["media_types"], ["recordings"])
        results = job.results
        assert results is not None
        self.assertEqual(results["edge_nodes"][0]["status"], "success")
        self.assertEqual(
            results["edge_nodes"][0]["results"]["recordings"]["orphans_deleted"], 1
        )
        self.assertEqual(results["edge_totals"]["files_deleted"], 1)

    def test_all_in_one_does_not_add_edge_fields(self) -> None:
        job = MediaSyncJob(media_types=["recordings"])
        runner = MediaSyncRunner(job, broadcast=False)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(),
        ):
            runner.run()

        self.assertEqual(job.status, JobStatusTypesEnum.success)
        results = job.results
        assert results is not None
        self.assertNotIn("edge_nodes", results)
        self.assertNotIn("edge_totals", results)
        self.assertEqual(results["recordings"]["files_deleted"], 3)

    def test_control_plane_without_nodes_completes_with_empty_edge_results(
        self,
    ) -> None:
        broker = _FakeBroker(nodes=())
        job = MediaSyncJob(media_types=["recordings"])
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(),
        ):
            runner.run()

        self.assertEqual(job.status, JobStatusTypesEnum.success)
        results = job.results
        assert results is not None
        self.assertEqual(results["edge_nodes"], [])
        self.assertEqual(
            results["edge_totals"],
            {
                "files_deleted": 0,
                "records_deleted": 0,
                "skipped": 0,
                "bytes_reclaimed": 0,
            },
        )
        self.assertEqual(broker.calls, [])

    def test_offline_node_is_reported_without_failing_job(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-offline",),
            outcomes={
                "edge-offline": EdgeCommandOutcome(
                    node_id="edge-offline",
                    command_id="cmd-offline",
                    status="offline",
                    result={},
                    error="edge node is offline",
                )
            },
        )
        job = MediaSyncJob(reset=True, media_types=["recordings"])
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(reset=True),
        ):
            runner.run()

        self.assertEqual(job.status, JobStatusTypesEnum.success)
        results = job.results
        assert results is not None
        node = results["edge_nodes"][0]
        self.assertEqual(node["node_id"], "edge-offline")
        self.assertEqual(node["status"], "offline")
        self.assertEqual(node["command_id"], "cmd-offline")
        self.assertEqual(node["results"], {})
        self.assertEqual(node["totals"]["files_deleted"], 0)
        self.assertIn("offline", node["error"])
        self.assertEqual(results["edge_totals"]["files_deleted"], 0)

    def test_mixed_node_statuses_and_partial_errors_are_aggregated(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-ok", "edge-partial", "edge-error", "edge-timeout"),
            outcomes={
                "edge-ok": _ok_outcome(
                    "edge-ok",
                    {
                        "recordings": _edge_type_result(
                            "recordings", files_deleted=2, bytes_reclaimed=20
                        )
                    },
                ),
                "edge-partial": _ok_outcome(
                    "edge-partial",
                    {
                        "recordings": _edge_type_result(
                            "recordings",
                            files_deleted=1,
                            records_deleted=2,
                            error="some recordings failed at /data/secret",
                        ),
                        "event_snapshots": _edge_type_result(
                            "event_snapshots", files_deleted=1, bytes_reclaimed=10
                        ),
                    },
                ),
                "edge-error": EdgeCommandOutcome(
                    node_id="edge-error",
                    command_id="cmd-error",
                    status="error",
                    result={},
                    error="failed at /var/lib/frigate/secret https://signed.example/x",
                ),
                "edge-timeout": EdgeCommandOutcome(
                    node_id="edge-timeout",
                    command_id="cmd-timeout",
                    status="timeout",
                    result={},
                    error="edge command timed out",
                ),
            },
        )
        job = MediaSyncJob(media_types=["recordings", "event_snapshots"])
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(),
        ):
            runner.run()

        results = job.results
        assert results is not None
        nodes = {node["node_id"]: node for node in results["edge_nodes"]}
        self.assertEqual(nodes["edge-ok"]["status"], "success")
        self.assertEqual(nodes["edge-partial"]["status"], "success")
        self.assertIn(
            "some recordings failed",
            nodes["edge-partial"]["results"]["recordings"]["error"],
        )
        self.assertNotIn(
            "/data/secret", nodes["edge-partial"]["results"]["recordings"]["error"]
        )
        self.assertEqual(nodes["edge-error"]["status"], "failed")
        self.assertIn("<path>", nodes["edge-error"]["error"])
        self.assertIn("<url>", nodes["edge-error"]["error"])
        self.assertEqual(nodes["edge-timeout"]["status"], "timeout")
        self.assertEqual(
            results["edge_totals"],
            {
                "files_deleted": 4,
                "records_deleted": 2,
                "skipped": 0,
                "bytes_reclaimed": 30,
            },
        )
        self.assertEqual(results["recordings"]["files_deleted"], 3)
        self.assertEqual(results["totals"]["files_deleted"], 3)

    def test_node_result_whitelist_sanitizes_fields_and_converts_numbers(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-1",),
            outcomes={
                "edge-1": _ok_outcome(
                    "edge-1",
                    {
                        "recordings": {
                            "media_type": "recordings",
                            "files_checked": "4",
                            "orphans_found": 1,
                            "orphans_deleted": 1,
                            "files_deleted": 2.0,
                            "records_deleted": 3,
                            "skipped": 0,
                            "bytes_reclaimed": 128,
                            "aborted": False,
                            "error": "failed /tmp/private https://signed.example/x",
                            "supported": True,
                            "orphan_paths": ["/secret/path.mp4"],
                            "token": "secret",
                        },
                        "exports": _edge_type_result("exports"),
                    },
                )
            },
        )
        job = MediaSyncJob(media_types=["recordings"])
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(),
        ):
            runner.run()

        results = job.results
        assert results is not None
        node = results["edge_nodes"][0]
        self.assertEqual(node["status"], "success")
        self.assertEqual(set(node["results"]), {"recordings"})
        recording = node["results"]["recordings"]
        self.assertEqual(set(recording), _EDGE_RESULT_KEYS)
        self.assertEqual(recording["files_checked"], 4)
        self.assertEqual(recording["files_deleted"], 2)
        self.assertIn("<path>", recording["error"])
        self.assertIn("<url>", recording["error"])
        self.assertNotIn("secret", str(node))
        self.assertEqual(node["totals"]["files_deleted"], 2)
        self.assertIsNone(node["error"])

    def test_invalid_node_results_are_rejected(self) -> None:
        invalid_results = [
            {
                "recordings": {
                    "media_type": "recordings",
                    "files_deleted": -1,
                }
            },
            {
                "recordings": {
                    "media_type": "recordings",
                    "files_deleted": True,
                }
            },
            {
                "recordings": {
                    "media_type": "recordings",
                    "error": "x" * 513,
                }
            },
            {
                "recordings": {
                    "media_type": "event_snapshots",
                    "files_deleted": 1,
                }
            },
            {"recordings": "not-a-mapping"},
        ]

        for raw_results in invalid_results:
            with self.subTest(raw_results=raw_results):
                broker = _FakeBroker(
                    nodes=("edge-1",),
                    outcomes={"edge-1": _ok_outcome("edge-1", raw_results)},
                )
                job = MediaSyncJob(media_types=["recordings"])
                runner = MediaSyncRunner(
                    job, broadcast=False, edge_command_broker=broker
                )
                with patch(
                    "myVision.jobs.media_sync.sync_all_media",
                    return_value=_local_results(),
                ):
                    runner.run()
                results = job.results
                assert results is not None
                node = results["edge_nodes"][0]
                self.assertEqual(node["status"], "failed")
                self.assertEqual(node["error"], "invalid edge node result")
                self.assertEqual(node["results"], {})
                self.assertEqual(node["totals"]["files_deleted"], 0)
                self.assertEqual(results["edge_totals"]["files_deleted"], 0)

    def test_broker_dispatch_failure_marks_nodes_failed(self) -> None:
        broker = _FakeBroker(
            nodes=("edge-1", "edge-2"),
            error=RuntimeError("broker unavailable"),
        )
        job = MediaSyncJob(media_types=["recordings"])
        runner = MediaSyncRunner(job, broadcast=False, edge_command_broker=broker)

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(),
        ):
            runner.run()

        self.assertEqual(job.status, JobStatusTypesEnum.success)
        results = job.results
        assert results is not None
        self.assertEqual(
            [node["status"] for node in results["edge_nodes"]],
            ["failed", "failed"],
        )
        self.assertEqual(results["edge_totals"]["files_deleted"], 0)

    def test_timeout_status_and_late_result_does_not_change_job_results(self) -> None:
        loop_thread = _LoopThread()
        self.addCleanup(loop_thread.close)
        broker = EdgeCommandBroker()
        self.addCleanup(broker.close)
        websocket = _HangingWebSocket("edge-slow")
        broker.register("edge-slow", websocket, loop=loop_thread.loop)

        job = MediaSyncJob(reset=True, media_types=["recordings"])
        runner = MediaSyncRunner(
            job,
            broadcast=False,
            edge_command_broker=broker,
            edge_command_timeout=0.1,
        )

        with patch(
            "myVision.jobs.media_sync.sync_all_media",
            return_value=_local_results(reset=True),
        ):
            started = time.monotonic()
            runner.run()
            elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0)
        self.assertEqual(job.status, JobStatusTypesEnum.success)
        results = job.results
        assert results is not None
        self.assertEqual(results["edge_nodes"][0]["status"], "timeout")
        self.assertEqual(len(websocket.messages), 1)
        command_id = websocket.messages[0]["command_id"]
        snapshot = copy.deepcopy(results)

        accepted = broker.handle_result(
            "edge-slow",
            {
                "type": "command_result",
                "node_id": "edge-slow",
                "command_id": command_id,
                "name": "media_sync",
                "status": "ok",
                "result": {
                    "results": {
                        "recordings": _edge_type_result("recordings", files_deleted=99)
                    }
                },
                "error": None,
            },
        )

        self.assertFalse(accepted)
        self.assertEqual(job.results, snapshot)

    def test_start_media_sync_job_passes_broker_and_keeps_single_flight(self) -> None:
        broker = _FakeBroker(nodes=("edge-1",))

        with patch("myVision.jobs.media_sync.MediaSyncRunner") as runner_cls:
            job_id = start_media_sync_job(
                reset=True,
                media_types=["recordings"],
                broadcast=False,
                edge_command_broker=broker,
                edge_command_timeout=7.5,
            )
            assert job_id is not None
            runner_cls.assert_called_once()
            call = runner_cls.call_args
            self.assertEqual(call.kwargs["broadcast"], False)
            self.assertIs(call.kwargs["edge_command_broker"], broker)
            self.assertEqual(call.kwargs["edge_command_timeout"], 7.5)
            runner_cls.return_value.start.assert_called_once()

            second = start_media_sync_job(
                reset=True,
                media_types=["recordings"],
                broadcast=False,
                edge_command_broker=broker,
            )
            self.assertIsNone(second)

    def test_invalid_edge_timeout_is_rejected(self) -> None:
        for value in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    MediaSyncRunner(
                        MediaSyncJob(),
                        broadcast=False,
                        edge_command_broker=_FakeBroker(),
                        edge_command_timeout=value,
                    )
