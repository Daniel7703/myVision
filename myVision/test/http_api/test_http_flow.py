"""Tests for the flow counting API."""

import datetime
import unittest
from unittest.mock import patch

from fastapi import Request
from fastapi.testclient import TestClient

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.models import FlowCount
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


def flow_row(
    row_id: str,
    camera: str,
    bucket_start: datetime.datetime,
    count: int,
    line: str = "gate",
    direction: str = "in",
    label: str = "person",
) -> FlowCount:
    return FlowCount(
        id=row_id,
        camera=camera,
        line=line,
        direction=direction,
        label=label,
        bucket_start=bucket_start,
        count=count,
    )


class TestHttpFlow(BaseTestHttp):
    def setUp(self):
        super().setUp([FlowCount])
        self.minimal_config["cameras"]["back_yard"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        for camera in ("front_door", "back_yard"):
            self.minimal_config["cameras"][camera]["flow_counting"] = {
                "enabled": True,
                "lines": [
                    {
                        "name": "gate",
                        "coordinates": [[0.0, 0.5], [1.0, 0.5]],
                        "labels": ["person"],
                        "forward": "in",
                        "reverse": "out",
                        "anchor": "bottom_center",
                    }
                ],
            }
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels.start()
        self.addCleanup(labels.stop)
        self.app = self.create_app()

    def client(self) -> TestClient:
        return AuthTestClient(self.app)

    def insert_rows(self, rows):
        for row in rows:
            FlowCount.insert(
                id=row.id,
                camera=row.camera,
                line=row.line,
                direction=row.direction,
                label=row.label,
                bucket_start=row.bucket_start,
                count=row.count,
            ).execute()

    def test_lines_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/flow/lines")

        self.assertEqual(response.status_code, 401)

    def test_lines_lists_configured_lines(self):
        with self.client() as client:
            response = client.get("/flow/lines")

        self.assertEqual(response.status_code, 200)
        lines = response.json()["lines"]
        self.assertEqual(
            {line["camera"] for line in lines}, {"front_door", "back_yard"}
        )
        self.assertEqual(lines[0]["coordinates"], [[0.0, 0.5], [1.0, 0.5]])

    def test_summary_totals_and_series(self):
        self.insert_rows(
            [
                flow_row(
                    "a",
                    "front_door",
                    datetime.datetime(2026, 1, 1, 10),
                    2,
                ),
                flow_row(
                    "b",
                    "front_door",
                    datetime.datetime(2026, 1, 1, 10),
                    1,
                    direction="out",
                ),
                flow_row(
                    "c",
                    "front_door",
                    datetime.datetime(2026, 1, 1, 11),
                    4,
                ),
            ]
        )

        start = datetime.datetime(2026, 1, 1, 9, tzinfo=datetime.UTC).timestamp()
        end = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC).timestamp()

        with self.client() as client:
            response = client.get(
                "/flow/summary",
                params={
                    "camera": "front_door",
                    "line": "gate",
                    "start": start,
                    "end": end,
                    "timezone": "UTC",
                },
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        totals = {row["direction"]: row["count"] for row in body["totals"]}
        self.assertEqual(totals, {"in": 6, "out": 1})
        self.assertEqual(
            sum(row["count"] for row in body["totals"]),
            sum(row["count"] for row in body["series"]),
        )
        self.assertEqual(len(body["series"]), 3)

    def test_summary_rolls_hours_into_days_across_dst(self):
        # America/New_York springs forward on 2026-03-08.
        self.insert_rows(
            [
                flow_row("a", "front_door", datetime.datetime(2026, 3, 8, 4, 30), 1),
                flow_row("b", "front_door", datetime.datetime(2026, 3, 8, 7, 30), 2),
                flow_row("c", "front_door", datetime.datetime(2026, 3, 9, 3, 30), 3),
            ]
        )

        start = datetime.datetime(2026, 3, 8, 0, tzinfo=datetime.UTC).timestamp()
        end = datetime.datetime(2026, 3, 10, 0, tzinfo=datetime.UTC).timestamp()

        with self.client() as client:
            response = client.get(
                "/flow/summary",
                params={
                    "camera": "front_door",
                    "start": start,
                    "end": end,
                    "bucket": "day",
                    "timezone": "America/New_York",
                },
            )

        self.assertEqual(response.status_code, 200)
        series = response.json()["series"]
        by_day = {row["bucket_start"][:10]: row["count"] for row in series}
        self.assertEqual(by_day, {"2026-03-07": 1, "2026-03-08": 5})

    def test_summary_enforces_camera_permissions(self):
        other = flow_row("a", "back_yard", datetime.datetime(2026, 1, 1, 10), 5)
        self.insert_rows([other])

        async def only_front_door(request: Request):
            return ["front_door"]

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = only_front_door

        with self.client() as client:
            response = client.get("/flow/summary", params={"camera": "back_yard"})

        self.assertEqual(response.status_code, 403)

        with self.client() as client:
            response = client.get("/flow/summary")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["totals"], [])

    def test_summary_rejects_invalid_timezone(self):
        with self.client() as client:
            response = client.get("/flow/summary", params={"timezone": "Not/AZone"})

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
