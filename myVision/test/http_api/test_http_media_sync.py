"""API tests for the media sync reset contract."""

from unittest.mock import patch

from myVision.jobs.manager import clear_current_job, get_current_job
from myVision.scale.edge_commands import EdgeCommandOutcome
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.media import MediaSyncResults, SyncResult


class _FakeEdgeBroker:
    def __init__(
        self,
        nodes: tuple[str, ...] = (),
        outcomes: dict[str, EdgeCommandOutcome] | None = None,
    ) -> None:
        self.nodes = nodes
        self.outcomes = outcomes or {}
        self.calls: list[dict] = []

    def online_nodes(self) -> tuple[str, ...]:
        return self.nodes

    def send_and_wait(self, node_ids, name, payload, *, timeout=300.0):
        self.calls.append(
            {
                "node_ids": list(node_ids),
                "name": name,
                "payload": dict(payload),
                "timeout": timeout,
            }
        )
        return {
            node_id: self.outcomes[node_id]
            for node_id in node_ids
            if node_id in self.outcomes
        }


def _edge_result(
    media_type: str,
    *,
    files_deleted: int = 0,
    records_deleted: int = 0,
    skipped: int = 0,
    bytes_reclaimed: int = 0,
) -> dict:
    return {
        "media_type": media_type,
        "files_checked": files_deleted,
        "orphans_found": 0,
        "orphans_deleted": 0,
        "files_deleted": files_deleted,
        "records_deleted": records_deleted,
        "skipped": skipped,
        "bytes_reclaimed": bytes_reclaimed,
        "aborted": False,
        "error": None,
        "supported": True,
    }


class TestHttpMediaSync(BaseTestHttp):
    """Test media sync reset validation and job propagation."""

    def setUp(self):
        super().setUp([])
        # The default detector model reads /labelmap.txt, which only exists in
        # the container image; these tests never touch detection.
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels.start()
        self.addCleanup(labels.stop)
        self.app = super().create_app()
        clear_current_job("media_sync")

    def tearDown(self):
        clear_current_job("media_sync")
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_reset_rejects_ordinary_sync_options(self):
        client = AuthTestClient(self.app)

        for payload in (
            {"reset": True},
            {"reset": True, "dry_run": True},
            {"reset": True, "dry_run": False, "force": True},
            {"reset": True, "dry_run": False, "verbose": True},
        ):
            response = client.post("/media/sync", json=payload)
            assert response.status_code == 422, payload

        assert get_current_job("media_sync") is None

    def test_reset_request_starts_job_with_reset_flag(self):
        client = AuthTestClient(self.app)

        with patch("myVision.jobs.media_sync.MediaSyncRunner.start", lambda self: None):
            response = client.post(
                "/media/sync",
                json={
                    "reset": True,
                    "dry_run": False,
                    "force": False,
                    "verbose": False,
                    "media_types": [
                        "event_snapshots",
                        "event_thumbnails",
                        "events",
                        "face_attempts",
                    ],
                },
            )

        assert response.status_code == 202
        job_id = response.json()["job"]["id"]

        status = client.get(f"/media/sync/status/{job_id}")
        assert status.status_code == 200
        job = status.json()["job"]
        assert job["id"] == job_id
        assert job["reset"] is True
        assert job["dry_run"] is False
        assert job["media_types"] == [
            "event_snapshots",
            "event_thumbnails",
            "events",
            "face_attempts",
        ]

    def test_reset_requires_admin_role(self):
        client = AuthTestClient(self.app)

        response = client.post(
            "/media/sync",
            json={"reset": True, "dry_run": False},
            headers={"remote-role": "viewer"},
        )

        assert response.status_code == 403
        assert get_current_job("media_sync") is None

    def test_control_plane_status_includes_edge_nodes_and_totals(self):
        client = AuthTestClient(self.app)
        self.app.state.running_deployment_mode = "control-plane"
        broker = _FakeEdgeBroker(
            nodes=("edge-ok", "edge-failed", "edge-offline"),
            outcomes={
                "edge-ok": EdgeCommandOutcome(
                    node_id="edge-ok",
                    command_id="cmd-ok",
                    status="ok",
                    result={
                        "results": {
                            "recordings": _edge_result(
                                "recordings",
                                files_deleted=2,
                                records_deleted=1,
                                bytes_reclaimed=200,
                            )
                        }
                    },
                    error=None,
                ),
                "edge-failed": EdgeCommandOutcome(
                    node_id="edge-failed",
                    command_id="cmd-failed",
                    status="error",
                    result={},
                    error="failed at /var/lib/frigate/private https://signed.example/x",
                ),
                "edge-offline": EdgeCommandOutcome(
                    node_id="edge-offline",
                    command_id="cmd-offline",
                    status="offline",
                    result={},
                    error="edge node is offline",
                ),
            },
        )
        self.app.edge_command_broker = broker
        local_results = MediaSyncResults(
            reset=True,
            recordings=SyncResult(
                media_type="recordings",
                files_checked=5,
                files_deleted=3,
                records_deleted=2,
                skipped=1,
                bytes_reclaimed=300,
            ),
        )

        with (
            patch(
                "myVision.jobs.media_sync.sync_all_media",
                return_value=local_results,
            ),
            patch(
                "myVision.jobs.media_sync.MediaSyncRunner.start",
                lambda self: self.run(),
            ),
        ):
            response = client.post(
                "/media/sync",
                json={
                    "reset": True,
                    "dry_run": False,
                    "force": False,
                    "verbose": False,
                    "media_types": ["recordings"],
                },
            )

        assert response.status_code == 202
        job_id = response.json()["job"]["id"]

        status = client.get(f"/media/sync/status/{job_id}")
        assert status.status_code == 200
        job = status.json()["job"]
        results = job["results"]
        assert results["reset"] is True
        assert results["recordings"]["files_deleted"] == 3
        assert results["totals"]["files_deleted"] == 3
        nodes = {node["node_id"]: node for node in results["edge_nodes"]}
        assert nodes["edge-ok"]["status"] == "success"
        assert nodes["edge-ok"]["totals"]["files_deleted"] == 2
        assert nodes["edge-failed"]["status"] == "failed"
        assert "<path>" in nodes["edge-failed"]["error"]
        assert "<url>" in nodes["edge-failed"]["error"]
        assert nodes["edge-offline"]["status"] == "offline"
        assert results["edge_totals"] == {
            "files_deleted": 2,
            "records_deleted": 1,
            "skipped": 0,
            "bytes_reclaimed": 200,
        }
        serialized = status.text
        assert "/var/lib/frigate/private" not in serialized
        assert "https://signed.example" not in serialized

        current = client.get("/media/sync/current")
        assert current.status_code == 200
        current_job = current.json()["job"]
        assert current_job["id"] == job_id
        assert current_job["results"]["edge_nodes"] == results["edge_nodes"]

        assert len(broker.calls) == 1
        call = broker.calls[0]
        assert call["node_ids"] == ["edge-ok", "edge-failed", "edge-offline"]
        assert call["name"] == "media_sync"
        assert set(call["payload"]) == {
            "job_id",
            "reset",
            "media_types",
            "dry_run",
            "force",
            "verbose",
        }
        assert call["payload"]["reset"] is True
        assert call["payload"]["media_types"] == ["recordings"]

    def test_control_plane_without_nodes_returns_empty_edge_results(self):
        client = AuthTestClient(self.app)
        self.app.state.running_deployment_mode = "control-plane"
        broker = _FakeEdgeBroker(nodes=())
        self.app.edge_command_broker = broker

        with (
            patch(
                "myVision.jobs.media_sync.sync_all_media",
                return_value=MediaSyncResults(
                    recordings=SyncResult(
                        media_type="recordings",
                        files_checked=2,
                        orphans_found=1,
                        orphans_deleted=1,
                        files_deleted=1,
                        bytes_reclaimed=10,
                    )
                ),
            ),
            patch(
                "myVision.jobs.media_sync.MediaSyncRunner.start",
                lambda self: self.run(),
            ),
        ):
            response = client.post(
                "/media/sync",
                json={"dry_run": False, "media_types": ["recordings"]},
            )

        assert response.status_code == 202
        job_id = response.json()["job"]["id"]
        status = client.get(f"/media/sync/status/{job_id}")
        assert status.status_code == 200
        results = status.json()["job"]["results"]
        assert results["edge_nodes"] == []
        assert results["edge_totals"] == {
            "files_deleted": 0,
            "records_deleted": 0,
            "skipped": 0,
            "bytes_reclaimed": 0,
        }
        assert broker.calls == []

    def test_all_in_one_status_omits_edge_fields_even_with_broker(self):
        client = AuthTestClient(self.app)
        self.app.state.running_deployment_mode = "all-in-one"
        broker = _FakeEdgeBroker(nodes=("edge-1",))
        self.app.edge_command_broker = broker

        with (
            patch(
                "myVision.jobs.media_sync.sync_all_media",
                return_value=MediaSyncResults(
                    recordings=SyncResult(
                        media_type="recordings",
                        files_checked=2,
                        orphans_found=1,
                        orphans_deleted=1,
                        files_deleted=1,
                        bytes_reclaimed=10,
                    )
                ),
            ),
            patch(
                "myVision.jobs.media_sync.MediaSyncRunner.start",
                lambda self: self.run(),
            ),
        ):
            response = client.post(
                "/media/sync",
                json={"dry_run": True, "media_types": ["recordings"]},
            )

        assert response.status_code == 202
        job_id = response.json()["job"]["id"]
        status = client.get(f"/media/sync/status/{job_id}")
        assert status.status_code == 200
        results = status.json()["job"]["results"]
        assert "edge_nodes" not in results
        assert "edge_totals" not in results
        assert results["recordings"]["files_deleted"] == 1
        assert results["totals"]["files_deleted"] == 1
        assert broker.calls == []
