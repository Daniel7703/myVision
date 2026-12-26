"""HTTP tests for list pagination, field trimming, and query-count scaling."""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from fastapi import Request

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.models import (
    CameraPlacement,
    Event,
    Recordings,
    ReviewSegment,
    UserReviewStatus,
)
from myVision.scale.node_registry import NodeRegistry
from myVision.stats.emitter import StatsEmitter
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleListPagination(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(
            [
                Event,
                Recordings,
                ReviewSegment,
                UserReviewStatus,
                CameraPlacement,
            ]
        )
        self.minimal_config["cameras"]["front_door"]["site"] = "site-a"
        self.minimal_config["cameras"]["back_yard"] = {
            "site": "site-b",
            "ffmpeg": {
                "inputs": [
                    {
                        "path": "rtsp://10.0.0.2:554/video",
                        "roles": ["detect"],
                    }
                ]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
        }
        self.minimal_config["sites"] = {
            "site-a": {"name": "Site A"},
            "site-b": {"name": "Site B"},
        }
        self.minimal_config["edge_nodes"] = {
            "edge-a": {"site": "site-a", "capabilities": ["gpu"]},
            "edge-b": {"site": "site-b", "capabilities": ["npu"]},
        }
        self.minimal_config["capacity_budget"] = {"reserved_ratio": 0.0}
        self.app = super().create_app()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_events_cursor_fields_filter_and_validation(self) -> None:
        now = datetime.now().timestamp()
        with AuthTestClient(self.app) as client:
            for index in range(5):
                super().insert_mock_event(
                    f"event-{index}",
                    start_time=now + index,
                    data={"score": index + 1},
                )

            first = client.get(
                "/events",
                params={
                    "limit": 2,
                    "fields": "id,label,camera",
                    "sort": "date_desc",
                    "has_clip": 1,
                },
            )
            self.assertEqual(first.status_code, 200)
            first_rows = first.json()
            self.assertEqual(len(first_rows), 2)
            self.assertEqual(set(first_rows[0]), {"id", "label", "camera"})
            self.assertEqual(first_rows[0]["id"], "event-4")
            first_cursor = first.headers.get("X-Next-Cursor")
            self.assertIsNotNone(first_cursor)

            seen = [row["id"] for row in first_rows]
            cursor = first_cursor
            while cursor:
                response = client.get(
                    "/events",
                    params={
                        "limit": 2,
                        "fields": "id",
                        "sort": "date_desc",
                        "has_clip": 1,
                        "cursor": cursor,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(set(response.json()[0]), {"id"})
                seen.extend(row["id"] for row in response.json())
                cursor = response.headers.get("X-Next-Cursor")
            self.assertEqual(
                seen,
                ["event-4", "event-3", "event-2", "event-1", "event-0"],
            )

            default_event = client.get(
                "/events",
                params={"has_clip": 1, "sort": "date_desc", "limit": 1},
            )
            self.assertEqual(default_event.status_code, 200)
            default_event_row = default_event.json()[0]
            self.assertNotIn("data", default_event_row)
            self.assertNotIn("box", default_event_row)
            self.assertNotIn("thumbnail", default_event_row)
            self.assertIn("id", default_event_row)

            invalid_cursor = client.get("/events", params={"cursor": "bad"})
            self.assertEqual(invalid_cursor.status_code, 400)
            cursor_offset = client.get(
                "/events",
                params={"cursor": first_cursor, "offset": 1},
            )
            self.assertEqual(cursor_offset.status_code, 400)
            sort_mismatch = client.get(
                "/events",
                params={"cursor": first_cursor, "sort": "date_asc"},
            )
            self.assertEqual(sort_mismatch.status_code, 400)
            invalid_fields = client.get("/events", params={"fields": "id,secret"})
            self.assertEqual(invalid_fields.status_code, 400)

    def test_events_summary_filter_pagination_and_fields(self) -> None:
        day_one = datetime(2026, 1, 1, 12, 0, 0).timestamp()
        day_two = datetime(2026, 1, 2, 12, 0, 0).timestamp()
        with AuthTestClient(self.app) as client:
            super().insert_mock_event("front-1", start_time=day_one)
            super().insert_mock_event("front-2", start_time=day_two)
            super().insert_mock_event("back-1", start_time=day_one, camera="back_yard")

            filtered = client.get(
                "/events/summary",
                params={
                    "cameras": "front_door",
                    "fields": "camera,day,count",
                },
            )
            self.assertEqual(filtered.status_code, 200)
            rows = filtered.json()
            self.assertEqual(
                rows,
                [
                    {"camera": "front_door", "day": "2026-01-01", "count": 1},
                    {"camera": "front_door", "day": "2026-01-02", "count": 1},
                ],
            )

            first_page = client.get(
                "/events/summary",
                params={
                    "timezone": "UTC",
                    "cameras": "front_door",
                    "limit": 1,
                    "fields": "day",
                },
            )
            self.assertEqual(first_page.status_code, 200)
            self.assertEqual(first_page.json(), [{"day": "2026-01-01"}])
            cursor = first_page.headers.get("X-Next-Cursor")
            self.assertIsNotNone(cursor)
            remaining = client.get(
                "/events/summary",
                params={
                    "timezone": "UTC",
                    "cameras": "front_door",
                    "limit": 1,
                    "fields": "day",
                    "cursor": cursor,
                },
            )
            self.assertEqual(remaining.status_code, 200)
            self.assertEqual(remaining.json(), [{"day": "2026-01-02"}])

            self.assertEqual(
                client.get("/events/summary", params={"fields": "unknown"}).status_code,
                400,
            )
            self.assertEqual(
                client.get("/events/summary", params={"cursor": "bad"}).status_code,
                400,
            )

    def _insert_recording(
        self, recording_id: str, camera: str, start_time: float
    ) -> None:
        Recordings.insert(
            id=recording_id,
            path=recording_id,
            camera=camera,
            start_time=start_time,
            end_time=start_time + 20,
            duration=20,
            motion=1,
            objects=0,
            stream_type="main",
        ).execute()

    def test_recordings_pagination_fields_and_constant_query_count(self) -> None:
        with AuthTestClient(self.app) as client:
            base = 1000.0
            for index in range(3):
                self._insert_recording(
                    f"front-{index}", "front_door", base + index * 20
                )
            for index in range(20):
                self._insert_recording(f"many-{index}", f"camera-{index}", base + index)

            first = client.get(
                "/front_door/recordings",
                params={
                    "after": base - 10,
                    "before": base + 100,
                    "limit": 2,
                    "fields": "id,start_time",
                },
            )
            self.assertEqual(first.status_code, 200)
            rows = first.json()
            self.assertEqual(len(rows), 2)
            self.assertEqual(set(rows[0]), {"id", "start_time"})
            cursor = first.headers.get("X-Next-Cursor")
            self.assertIsNotNone(cursor)
            rest = client.get(
                "/front_door/recordings",
                params={
                    "after": base - 10,
                    "before": base + 100,
                    "limit": 2,
                    "fields": "id",
                    "cursor": cursor,
                },
            )
            self.assertEqual(rest.status_code, 200)
            self.assertEqual([row["id"] for row in rest.json()], ["front-2"])
            self.assertIsNone(rest.headers.get("X-Next-Cursor"))

            default_recordings = client.get(
                "/front_door/recordings",
                params={"after": base - 10, "before": base + 100},
            )
            self.assertEqual(default_recordings.status_code, 200)
            self.assertTrue(default_recordings.json())
            self.assertNotIn("motion_heatmap", default_recordings.json()[0])
            self.assertNotIn("segment_size", default_recordings.json()[0])
            self.assertIn("id", default_recordings.json()[0])

            self.assertEqual(
                client.get(
                    "/front_door/recordings", params={"fields": "secret"}
                ).status_code,
                400,
            )
            self.assertEqual(
                client.get(
                    "/front_door/recordings", params={"cursor": "bad"}
                ).status_code,
                400,
            )

            def count_selects(allowed_cameras: list[str], path: str, params: dict):
                dependency = client.app.dependency_overrides[
                    get_allowed_cameras_for_filter
                ]

                async def override(_request: Request) -> list[str]:
                    return allowed_cameras

                client.app.dependency_overrides[get_allowed_cameras_for_filter] = (
                    override
                )
                original = self.db.execute_sql
                count = [0]

                def wrapped(sql, params=None, *args, **kwargs):
                    if str(sql).lstrip().upper().startswith("SELECT"):
                        count[0] += 1
                    return original(sql, params, *args, **kwargs)

                try:
                    with patch.object(self.db, "execute_sql", side_effect=wrapped):
                        response = client.get(path, params=params)
                    self.assertEqual(response.status_code, 200)
                    return count[0]
                finally:
                    client.app.dependency_overrides[get_allowed_cameras_for_filter] = (
                        dependency
                    )

            two_cameras = count_selects(
                ["camera-0", "camera-1"],
                "/recordings/summary",
                {"timezone": "UTC", "cameras": "all"},
            )
            many_cameras = count_selects(
                [f"camera-{index}" for index in range(20)],
                "/recordings/summary",
                {"timezone": "UTC", "cameras": "all"},
            )
            self.assertEqual(two_cameras, many_cameras)
            self.assertLessEqual(many_cameras, 4)

            range_params = {
                "cameras": "all",
                "after": base - 60,
                "before": base + 120,
                "scale": 30,
            }
            two_unavailable = count_selects(
                ["camera-0", "camera-1"],
                "/recordings/unavailable",
                range_params,
            )
            many_unavailable = count_selects(
                [f"camera-{index}" for index in range(20)],
                "/recordings/unavailable",
                range_params,
            )
            self.assertEqual(two_unavailable, many_unavailable)
            self.assertEqual(many_unavailable, 1)

    def test_review_cursor_fields_and_sort_validation(self) -> None:
        now = datetime.now().timestamp()
        with AuthTestClient(self.app) as client:
            for index in range(4):
                super().insert_mock_review_segment(
                    f"review-{index}",
                    start_time=now - 40 + index * 10,
                    end_time=now - 35 + index * 10,
                )

            first = client.get(
                "/review",
                params={
                    "after": 0,
                    "before": now + 10,
                    "limit": 2,
                    "fields": "id,has_been_reviewed",
                },
            )
            self.assertEqual(first.status_code, 200)
            rows = first.json()
            self.assertEqual(
                [row["id"] for row in rows],
                ["review-3", "review-2"],
            )
            self.assertEqual(set(rows[0]), {"id", "has_been_reviewed"})
            cursor = first.headers.get("X-Next-Cursor")
            self.assertIsNotNone(cursor)
            rest = client.get(
                "/review",
                params={
                    "after": 0,
                    "before": now + 10,
                    "limit": 2,
                    "fields": "id",
                    "cursor": cursor,
                },
            )
            self.assertEqual(rest.status_code, 200)
            self.assertEqual(
                [row["id"] for row in rest.json()],
                ["review-1", "review-0"],
            )
            self.assertIsNone(rest.headers.get("X-Next-Cursor"))
            self.assertEqual(
                client.get(
                    "/review", params={"cursor": cursor, "sort": "date_asc"}
                ).status_code,
                400,
            )
            self.assertEqual(
                client.get("/review", params={"fields": "nope"}).status_code,
                400,
            )
            default_review = client.get(
                "/review",
                params={"after": 0, "before": now + 10, "limit": 1},
            )
            self.assertEqual(default_review.status_code, 200)
            self.assertNotIn("data", default_review.json()[0])
            self.assertIn("thumb_path", default_review.json()[0])

            self.assertEqual(
                client.get("/review", params={"cursor": "bad"}).status_code,
                400,
            )

    def test_nodes_and_cameras_pagination_filters_and_fields(self) -> None:
        registry = NodeRegistry(":memory:", clock=lambda: 1000.0)
        self.addCleanup(registry.close)
        self.app.node_registry = registry
        with AuthTestClient(self.app) as client:
            for node_id, site_id in (
                ("edge-a", "site-a"),
                ("edge-b", "site-a"),
                ("edge-c", "site-b"),
            ):
                response = client.post(
                    "/nodes/register",
                    json={
                        "node_id": node_id,
                        "site_id": site_id,
                        "capabilities": ["cpu"],
                    },
                )
                self.assertEqual(response.status_code, 200)

            default_nodes = client.get("/nodes")
            self.assertEqual(default_nodes.status_code, 200)
            self.assertEqual(
                set(default_nodes.json()["nodes"][0]),
                {
                    "node_id",
                    "site_id",
                    "healthy",
                    "state",
                    "degraded",
                    "cordoned",
                    "draining",
                    "last_heartbeat_at",
                },
            )

            first_nodes = client.get(
                "/nodes",
                params={
                    "site": "site-a",
                    "limit": 1,
                    "fields": "node_id,site_id",
                },
            )
            self.assertEqual(first_nodes.status_code, 200)
            body = first_nodes.json()
            self.assertEqual(body["total"], 2)
            self.assertEqual(body["count"], 1)
            self.assertEqual(
                body["nodes"], [{"node_id": "edge-a", "site_id": "site-a"}]
            )
            self.assertIsNotNone(body["next_cursor"])
            second_nodes = client.get(
                "/nodes",
                params={
                    "site": "site-a",
                    "limit": 1,
                    "fields": "node_id",
                    "cursor": body["next_cursor"],
                },
            )
            self.assertEqual(second_nodes.status_code, 200)
            self.assertEqual(second_nodes.json()["nodes"], [{"node_id": "edge-b"}])
            self.assertIsNone(second_nodes.json()["next_cursor"])
            self.assertEqual(
                client.get("/nodes", params={"cursor": "bad"}).status_code,
                400,
            )
            self.assertEqual(
                client.get("/nodes", params={"fields": "nope"}).status_code,
                400,
            )

            cameras = client.get("/cameras")
            self.assertEqual(cameras.status_code, 200)
            camera_body = cameras.json()
            self.assertEqual(camera_body["total"], 2)
            self.assertEqual(camera_body["count"], 2)
            self.assertEqual(
                set(camera_body["cameras"][0]),
                {"camera", "site", "node_id", "enabled"},
            )

            site_filtered = client.get(
                "/cameras",
                params={
                    "site": "site-a",
                    "fields": "camera,site,detect_fps,record_enabled",
                },
            )
            self.assertEqual(site_filtered.status_code, 200)
            self.assertEqual(
                site_filtered.json()["cameras"],
                [
                    {
                        "camera": "front_door",
                        "site": "site-a",
                        "detect_fps": 5,
                        "record_enabled": False,
                    }
                ],
            )

            first_camera_page = client.get(
                "/cameras",
                params={"node": "edge-a", "limit": 1, "fields": "camera"},
            )
            self.assertEqual(first_camera_page.status_code, 200)
            first_camera_body = first_camera_page.json()
            self.assertEqual(first_camera_body["total"], 1)
            self.assertEqual(first_camera_body["cameras"], [{"camera": "front_door"}])
            self.assertIsNone(first_camera_body["next_cursor"])
            self.assertEqual(
                client.get("/cameras", params={"node": "missing"}).status_code,
                404,
            )
            self.assertEqual(
                client.get("/cameras", params={"fields": "secret"}).status_code,
                400,
            )
            self.assertEqual(
                client.get("/cameras", params={"cursor": "bad"}).status_code,
                400,
            )

            all_cameras = client.get(
                "/cameras",
                params={"limit": 1, "fields": "camera"},
            ).json()
            self.assertIsNotNone(all_cameras["next_cursor"])
            second_page = client.get(
                "/cameras",
                params={
                    "limit": 1,
                    "fields": "camera",
                    "cursor": all_cameras["next_cursor"],
                },
            )
            self.assertEqual(
                [row["camera"] for row in second_page.json()["cameras"]],
                ["front_door"],
            )

    def test_semantic_index_status_endpoint(self) -> None:
        with AuthTestClient(self.app) as client:
            response = client.get("/semantic/index/status")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertIn("enabled", body)
            self.assertIn("enabled_cameras", body)
            self.assertIn("status", body)
            self.assertIn("state", body["status"])

    def test_stats_history_pagination_fields_and_validation(self) -> None:
        rows = [
            {"cameras": {"front_door": {"camera_fps": index}}} for index in range(5)
        ]
        stats = Mock(spec=StatsEmitter)
        stats.get_stats_history.return_value = rows
        app = super().create_app(stats)
        with AuthTestClient(app) as client:
            default_history = client.get("/stats/history")
            self.assertEqual(default_history.status_code, 200)
            stats.get_stats_history.assert_called_with(
                [
                    "service.last_updated",
                    "cameras.camera_fps",
                    "detectors.detection_fps",
                ]
            )
            first = client.get(
                "/stats/history",
                params={"limit": 2, "fields": "cameras.camera_fps"},
            )
            self.assertEqual(first.status_code, 200)
            self.assertEqual(len(first.json()), 2)
            stats.get_stats_history.assert_called_with(["cameras.camera_fps"])
            cursor = first.headers.get("X-Next-Cursor")
            self.assertIsNotNone(cursor)
            second = client.get(
                "/stats/history",
                params={
                    "limit": 2,
                    "fields": "cameras.camera_fps",
                    "cursor": cursor,
                },
            )
            self.assertEqual(second.status_code, 200)
            self.assertEqual(len(second.json()), 2)
            self.assertIsNotNone(second.headers.get("X-Next-Cursor"))
            self.assertEqual(
                client.get("/stats/history", params={"limit": 0}).status_code,
                400,
            )
            self.assertEqual(
                client.get("/stats/history", params={"cursor": "bad"}).status_code,
                400,
            )
            self.assertEqual(
                client.get("/stats/history", params={"fields": ","}).status_code,
                400,
            )


if __name__ == "__main__":
    unittest.main()
