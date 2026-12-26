"""HTTP tests for the center idempotent batch ingest endpoint."""

from __future__ import annotations

import unittest

from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.ingest import IdempotentBatchIngestor
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleIngest(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.app = super().create_app()
        self.ingestor = IdempotentBatchIngestor(":memory:")
        self.app.batch_ingestor = self.ingestor
        self.addCleanup(self.ingestor.close)

    def test_batch_ingest_dedupe_partial_failure_and_malformed(self) -> None:
        items = [
            {
                "item_id": "evt-http-1",
                "idempotency_key": "idem-http-1",
                "kind": "event",
                "payload": {"camera_id": "front_door", "label": "person"},
                "sequence": 1,
            },
            {
                "item_id": "rec-http-2",
                "idempotency_key": "idem-http-2",
                "kind": "recording_index",
                "payload": {"segment_id": "node:front_door:main:1:000001"},
                "sequence": 2,
            },
        ]
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/ingest/batch",
                json={"node_id": "edge-a", "batch_id": "http-batch-1", "items": items},
            )
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["status"], "applied")
            self.assertEqual(body["applied"], 2)
            self.assertEqual(body["duplicates"], 0)
            self.assertEqual(body["failed"], 0)
            self.assertTrue(body["acknowledged"])
            self.assertEqual(body["batch_id"], "http-batch-1")
            self.assertEqual(body["node_id"], "edge-a")
            self.assertEqual(
                body["acknowledged_item_ids"], ["evt-http-1", "rec-http-2"]
            )
            self.assertEqual(
                body["acknowledged_idempotency_keys"],
                ["idem-http-1", "idem-http-2"],
            )
            self.assertEqual(
                body["counts_by_kind"],
                {"event": 1, "recording_index": 1, "snapshot_index": 0, "vector": 0},
            )

            duplicate = client.post(
                "/ingest/batch",
                json={"node_id": "edge-a", "batch_id": "http-batch-2", "items": items},
            )
            self.assertEqual(duplicate.status_code, 200)
            duplicate_body = duplicate.json()
            self.assertEqual(duplicate_body["status"], "duplicate")
            self.assertEqual(duplicate_body["applied"], 0)
            self.assertEqual(duplicate_body["duplicates"], 2)
            self.assertEqual(duplicate_body["failed"], 0)
            self.assertTrue(duplicate_body["acknowledged"])
            self.assertEqual(body["status"], "applied")

            partial = client.post(
                "/ingest/batch",
                json={
                    "node_id": "edge-a",
                    "batch_id": "http-batch-3",
                    "items": [
                        {
                            "item_id": "snap-http-3",
                            "idempotency_key": "idem-http-3",
                            "kind": "snapshot_index",
                            "payload": {"snapshot_id": "snap-1"},
                        },
                        {
                            "item_id": "bad-http-4",
                            "idempotency_key": "idem-http-4",
                            "kind": "invalid_kind",
                            "payload": {},
                        },
                    ],
                },
            )
            self.assertEqual(partial.status_code, 200)
            partial_body = partial.json()
            self.assertEqual(partial_body["status"], "partial_failure")
            self.assertEqual(partial_body["applied"], 1)
            self.assertEqual(partial_body["failed"], 1)
            self.assertEqual(partial_body["acknowledged_item_ids"], ["snap-http-3"])
            self.assertFalse(partial_body["acknowledged"])
            self.assertTrue(
                any(result["status"] == "failed" for result in partial_body["results"])
            )

            for malformed in (
                {"items": items},
                {"node_id": "edge-a", "items": "not-a-list"},
                {"node_id": 123, "items": items},
                {"node_id": "edge-a", "batch_id": 123, "items": items},
            ):
                with self.subTest(malformed=malformed):
                    bad = client.post("/ingest/batch", json=malformed)
                    self.assertEqual(bad.status_code, 400)

        self.assertEqual(self.ingestor.stats().total_items, 3)


if __name__ == "__main__":
    unittest.main()
