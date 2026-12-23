"""API tests for the media sync reset contract."""

from unittest.mock import patch

from myVision.jobs.manager import clear_current_job, get_current_job
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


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
