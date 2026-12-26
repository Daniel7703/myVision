"""Tests for production SQLite and cluster vector store adapters."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
import urllib.request
from typing import Any

from myVision.scale.vector import (
    ModelVersion,
    VectorDimensionError,
    VectorFilter,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
    VectorStoreError,
)
from myVision.scale.vector_store import (
    ClusterVectorStore,
    HttpVectorTransport,
    InvalidVectorStoreError,
    SqliteVectorStore,
    VectorStoreClosedError,
    VectorStoreUnavailableError,
)
from myVision.test.scale_contract_suite import VectorStoreContractMixin


def _sample_model(
    *,
    model_version: str = "1",
    dimensions: int = 3,
    preprocessing_version: str = "prep-1",
) -> ModelVersion:
    return ModelVersion(
        model_id="embed",
        model_version=model_version,
        dimensions=dimensions,
        preprocessing_version=preprocessing_version,
    )


def _sample_record(
    event_id: str = "event-1",
    *,
    model: ModelVersion | None = None,
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id="site-a",
        camera_id="cam-a",
        modality="thumbnail",
        model=_sample_model() if model is None else model,
        embedding=(1.0, 0.0, 0.0),
        event_time=100.0,
        label="person",
        attributes={"zone": "gate"},
    )


def _sample_query(
    *,
    model: ModelVersion | None = None,
    cursor: str | None = None,
) -> VectorQuery:
    return VectorQuery(
        embedding=(1.0, 0.0, 0.0),
        model=_sample_model() if model is None else model,
        modalities=frozenset({"thumbnail"}),
        limit=10,
        cursor=cursor,
    )


class FakeVectorService:
    """In-process HTTP vector service backed by a real vector store."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.timeouts: list[float] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> bytes:
        url = request.full_url
        body = request.data
        if body is None:
            raise ValueError("request body is required")
        payload = json.loads(bytes(body).decode("utf-8"))
        headers = {key.lower(): value for key, value in request.header_items()}
        self.requests.append((url, headers, payload))
        self.timeouts.append(timeout)
        if request.get_method() != "POST":
            raise ValueError("vector requests must use POST")

        if url.endswith("/vectors/upsert"):
            records = [self._record(item) for item in payload["records"]]
            self.backend.upsert(records)
            return b""
        if url.endswith("/vectors/delete"):
            model = self._optional_model(payload["model"])
            deleted = self.backend.delete(
                payload["event_ids"],
                modality=payload["modality"],
                model=model,
            )
            return json.dumps({"deleted": deleted}).encode("utf-8")
        if url.endswith("/vectors/search"):
            result = self.backend.search(self._query(payload))
            return json.dumps(
                {
                    "matches": [
                        {
                            "event_id": match.event_id,
                            "modality": match.modality,
                            "distance": match.distance,
                            "model": self._model_payload(match.model),
                            "site_id": match.site_id,
                            "camera_id": match.camera_id,
                            "event_time": match.event_time,
                            "label": match.label,
                        }
                        for match in result.matches
                    ],
                    "next_cursor": result.next_cursor,
                }
            ).encode("utf-8")
        if url.endswith("/vectors/count"):
            model = self._optional_model(payload["model"])
            count = self.backend.count(
                model=model,
                modality=payload["modality"],
            )
            return json.dumps({"count": count}).encode("utf-8")
        raise ValueError(f"unexpected vector endpoint: {url}")

    @staticmethod
    def _model_payload(model: ModelVersion) -> dict[str, Any]:
        return {
            "model_id": model.model_id,
            "model_version": model.model_version,
            "dimensions": model.dimensions,
            "preprocessing_version": model.preprocessing_version,
        }

    @staticmethod
    def _model(payload: dict[str, Any]) -> ModelVersion:
        return ModelVersion(
            model_id=payload["model_id"],
            model_version=payload["model_version"],
            dimensions=payload["dimensions"],
            preprocessing_version=payload["preprocessing_version"],
        )

    def _optional_model(self, payload: object) -> ModelVersion | None:
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise ValueError("model payload must be an object")
        return self._model(payload)

    def _record(self, payload: dict[str, Any]) -> VectorRecord:
        return VectorRecord(
            event_id=payload["event_id"],
            site_id=payload["site_id"],
            camera_id=payload["camera_id"],
            modality=payload["modality"],
            model=self._model(payload["model"]),
            embedding=tuple(payload["embedding"]),
            event_time=payload["event_time"],
            label=payload["label"],
            attributes=payload["attributes"],
            time_partition=payload["time_partition"],
        )

    def _query(self, payload: dict[str, Any]) -> VectorQuery:
        raw_filters = payload["filters"]

        def optional_set(value: object) -> frozenset[str] | None:
            if value is None:
                return None
            if not isinstance(value, list):
                raise ValueError("filter values must be lists or null")
            return frozenset(value)

        filters = VectorFilter(
            site_ids=optional_set(raw_filters["site_ids"]),
            camera_ids=optional_set(raw_filters["camera_ids"]),
            labels=optional_set(raw_filters["labels"]),
            attributes=raw_filters["attributes"],
            start_time=raw_filters["start_time"],
            end_time=raw_filters["end_time"],
        )
        return VectorQuery(
            embedding=tuple(payload["embedding"]),
            model=self._model(payload["model"]),
            modalities=frozenset(payload["modalities"]),
            filters=filters,
            limit=payload["limit"],
            cursor=payload["cursor"],
        )


class SqliteVectorStoreContractTest(VectorStoreContractMixin, unittest.TestCase):
    vector_store: SqliteVectorStore

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.vector_store = SqliteVectorStore(
            os.path.join(self._tempdir.name, "vectors.db")
        )
        self.addCleanup(self.vector_store.close)


class ClusterVectorStoreContractTest(VectorStoreContractMixin, unittest.TestCase):
    vector_store: ClusterVectorStore

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.backend = SqliteVectorStore(os.path.join(self._tempdir.name, "vectors.db"))
        self.addCleanup(self.backend.close)
        self.service = FakeVectorService(self.backend)
        self.transport = HttpVectorTransport(
            "https://vectors.example.test/api/",
            token="test-token",
            timeout=2.5,
            sender=self.service,
        )
        self.vector_store = ClusterVectorStore(self.transport)
        self.addCleanup(self.vector_store.close)


class TestVectorStoreAdapters(unittest.TestCase):
    def test_http_transport_wire_payload_and_auth(self) -> None:
        backend = SqliteVectorStore()
        self.addCleanup(backend.close)
        service = FakeVectorService(backend)
        transport = HttpVectorTransport(
            "https://vectors.example.test/api/",
            token="secret-token",
            timeout=3.5,
            sender=service,
        )
        store = ClusterVectorStore(transport)
        self.addCleanup(store.close)

        store.upsert([_sample_record()])
        url, headers, payload = service.requests[-1]
        self.assertEqual(url, "https://vectors.example.test/api/vectors/upsert")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["accept"], "application/json")
        self.assertEqual(headers["authorization"], "Bearer secret-token")
        self.assertEqual(service.timeouts[-1], 3.5)
        self.assertEqual(payload["records"][0]["model"]["model_id"], "embed")
        self.assertEqual(
            payload["records"][0]["model"]["preprocessing_version"], "prep-1"
        )
        self.assertEqual(payload["records"][0]["time_partition"], "1970-01-01")

        result = store.search(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=_sample_model(),
                modalities=frozenset({"thumbnail", "description"}),
                filters=VectorFilter(
                    site_ids=frozenset({"site-b", "site-a"}),
                    labels=frozenset({"person"}),
                    attributes={"zone": "gate"},
                    start_time=10.0,
                    end_time=200.0,
                ),
                limit=5,
            )
        )
        self.assertEqual(len(result.matches), 1)
        search_url, _, search_payload = service.requests[-1]
        self.assertEqual(search_url, "https://vectors.example.test/api/vectors/search")
        self.assertEqual(search_payload["modalities"], ["description", "thumbnail"])
        self.assertEqual(search_payload["filters"]["site_ids"], ["site-a", "site-b"])
        self.assertIsNone(search_payload["filters"]["camera_ids"])
        self.assertEqual(search_payload["filters"]["labels"], ["person"])
        self.assertEqual(search_payload["filters"]["attributes"], {"zone": "gate"})
        self.assertEqual(search_payload["filters"]["start_time"], 10.0)
        self.assertEqual(search_payload["filters"]["end_time"], 200.0)

        store.delete(
            ["event-1"],
            modality="thumbnail",
            model=_sample_model(),
        )
        _delete_url, _, delete_payload = service.requests[-1]
        self.assertEqual(delete_payload["event_ids"], ["event-1"])
        self.assertEqual(delete_payload["modality"], "thumbnail")
        self.assertEqual(delete_payload["model"]["model_version"], "1")

        self.assertEqual(store.count(), 0)
        _count_url, _, count_payload = service.requests[-1]
        self.assertIsNone(count_payload["model"])
        self.assertIsNone(count_payload["modality"])

    def test_http_transport_validates_configuration_and_transport(self) -> None:
        invalid_options: list[dict[str, Any]] = [
            {"base_url": ""},
            {"base_url": "ftp://vectors.example.test"},
            {"base_url": "https://"},
            {"base_url": "https://vectors.example.test?x=1"},
            {"base_url": "https://vectors.example.test", "token": ""},
            {"base_url": "https://vectors.example.test", "token": " bad"},
            {"base_url": "https://vectors.example.test", "timeout": 0},
            {
                "base_url": "https://vectors.example.test",
                "timeout": float("nan"),
            },
            {"base_url": "https://vectors.example.test", "timeout": True},
            {
                "base_url": "https://vectors.example.test",
                "sender": "not-callable",
            },
        ]
        for options in invalid_options:
            with self.subTest(options=options):
                with self.assertRaises(InvalidVectorStoreError):
                    HttpVectorTransport(**options)
        with self.assertRaises(InvalidVectorStoreError):
            ClusterVectorStore(object())  # type: ignore[arg-type]
        with self.assertRaises(InvalidVectorStoreError):
            SqliteVectorStore("")

    def test_http_transport_maps_network_and_protocol_failures(self) -> None:
        def failing_sender(request: urllib.request.Request, timeout: float) -> bytes:
            raise OSError("connection refused")

        store = ClusterVectorStore(
            HttpVectorTransport("https://vectors.example.test", sender=failing_sender)
        )
        with self.assertRaises(VectorStoreUnavailableError):
            store.upsert([_sample_record()])
        with self.assertRaises(VectorStoreUnavailableError):
            store.delete(["event-1"])
        with self.assertRaises(VectorStoreUnavailableError):
            store.search(_sample_query())
        with self.assertRaises(VectorStoreUnavailableError):
            store.count()
        store.close()

        def malformed_sender(request: urllib.request.Request, timeout: float) -> bytes:
            return b"not-json"

        malformed_store = ClusterVectorStore(
            HttpVectorTransport("https://vectors.example.test", sender=malformed_sender)
        )
        with self.assertRaises(VectorStoreUnavailableError):
            malformed_store.delete(["event-1"])
        with self.assertRaises(VectorStoreUnavailableError):
            malformed_store.search(_sample_query())
        with self.assertRaises(VectorStoreUnavailableError):
            malformed_store.count()
        malformed_store.close()

        wrong_responses = (
            (b'{"deleted": true}', "delete", "event-1"),
            (b'{"deleted": -1}', "delete", "event-1"),
            (b'{"count": true}', "count", None),
            (b'{"matches": "bad"}', "search", None),
            (
                json.dumps(
                    {
                        "matches": [
                            {
                                "event_id": "event-1",
                                "modality": "thumbnail",
                                "distance": 0.1,
                                "model": {
                                    "model_id": "embed",
                                    "model_version": "2",
                                    "dimensions": 3,
                                    "preprocessing_version": "prep-1",
                                },
                                "site_id": "site-a",
                                "camera_id": "cam-a",
                                "event_time": 100.0,
                                "label": "person",
                            }
                        ],
                        "next_cursor": None,
                    }
                ).encode("utf-8"),
                "search",
                None,
            ),
        )
        for raw_response, operation, event_id in wrong_responses:
            with self.subTest(operation=operation, response=raw_response):

                def wrong_sender(
                    request: urllib.request.Request,
                    timeout: float,
                    response: bytes = raw_response,
                ) -> bytes:
                    return response

                wrong_store = ClusterVectorStore(
                    HttpVectorTransport(
                        "https://vectors.example.test", sender=wrong_sender
                    )
                )
                try:
                    with self.assertRaises(VectorStoreUnavailableError):
                        if operation == "delete":
                            wrong_store.delete([event_id or "event-1"])
                        elif operation == "count":
                            wrong_store.count()
                        else:
                            wrong_store.search(_sample_query())
                finally:
                    wrong_store.close()

    def test_cluster_preserves_domain_errors(self) -> None:
        class FailingTransport:
            def upsert(self, records: object) -> None:
                raise VectorStoreError("remote rejected write")

            def delete(self, event_ids: object, **kwargs: object) -> int:
                raise VectorStoreError("remote rejected delete")

            def search(self, query: object) -> VectorSearchResult:
                raise VectorStoreError("remote rejected search")

            def count(self, **kwargs: object) -> int:
                raise VectorStoreError("remote rejected count")

            def close(self) -> None:
                pass

        store = ClusterVectorStore(FailingTransport())  # type: ignore[arg-type]
        with self.assertRaises(VectorStoreError) as context:
            store.search(_sample_query())
        self.assertNotIsInstance(context.exception, VectorStoreUnavailableError)
        store.close()

    def test_cluster_maps_transport_faults_and_validates_locally(self) -> None:
        class BrokenTransport:
            def upsert(self, records: object) -> None:
                raise ConnectionError("offline")

            def delete(self, event_ids: object, **kwargs: object) -> int:
                raise TimeoutError("timed out")

            def search(self, query: object) -> VectorSearchResult:
                raise ConnectionError("offline")

            def count(self, **kwargs: object) -> int:
                raise ConnectionError("offline")

            def close(self) -> None:
                raise ConnectionError("offline")

        store = ClusterVectorStore(BrokenTransport())  # type: ignore[arg-type]
        invalid = _sample_record()
        invalid_record = VectorRecord(
            event_id=invalid.event_id,
            site_id=invalid.site_id,
            camera_id=invalid.camera_id,
            modality=invalid.modality,
            model=invalid.model,
            embedding=(1.0, 0.0),
            event_time=invalid.event_time,
        )
        with self.assertRaises(VectorDimensionError):
            store.upsert([invalid_record])
        with self.assertRaises(VectorStoreUnavailableError):
            store.upsert([_sample_record()])
        with self.assertRaises(VectorStoreUnavailableError):
            store.delete(["event-1"])
        with self.assertRaises(VectorStoreUnavailableError):
            store.search(_sample_query())
        with self.assertRaises(VectorStoreUnavailableError):
            store.count()
        with self.assertRaises(VectorStoreUnavailableError):
            store.close()
        self.assertTrue(store.closed)

    def test_sqlite_store_persists_eventvector_schema_and_partition(self) -> None:
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        path = os.path.join(tempdir.name, "vectors.db")
        with SqliteVectorStore(path) as store:
            store.upsert([_sample_record()])
            self.assertEqual(store.count(), 1)
        self.assertTrue(store.closed)
        with self.assertRaises(VectorStoreClosedError):
            store.count()

        connection = sqlite3.connect(path)
        try:
            columns = {
                str(row[1])
                for row in connection.execute(
                    'PRAGMA table_info("eventvector")'
                ).fetchall()
            }
            self.assertTrue(
                {
                    "event_id",
                    "site_id",
                    "camera_id",
                    "modality",
                    "model_id",
                    "model_version",
                    "dimensions",
                    "preprocessing_version",
                    "embedding",
                    "event_time",
                    "label",
                    "attributes",
                    "time_partition",
                }.issubset(columns)
            )
            indexes = {
                str(row[1])
                for row in connection.execute(
                    'PRAGMA index_list("eventvector")'
                ).fetchall()
            }
            self.assertTrue(
                {
                    "eventvector_time_partition",
                    "eventvector_scope_time",
                    "eventvector_model_identity",
                }.issubset(indexes)
            )
            partition = connection.execute(
                'SELECT time_partition FROM "eventvector"'
            ).fetchone()
            self.assertEqual(partition[0], "1970-01-01")
        finally:
            connection.close()

        with SqliteVectorStore(path) as reopened:
            self.assertEqual(reopened.count(), 1)
            result = reopened.search(_sample_query())
            self.assertEqual([match.event_id for match in result.matches], ["event-1"])

    def test_closed_stores_reject_all_operations(self) -> None:
        sqlite_store = SqliteVectorStore()
        sqlite_store.close()
        cluster_backend = SqliteVectorStore()
        cluster_store = ClusterVectorStore(cluster_backend)
        cluster_store.close()
        self.assertTrue(cluster_backend.closed)

        for store in (sqlite_store, cluster_store):
            self.assertTrue(store.closed)
            store.close()
            with self.subTest(store=type(store).__name__):
                with self.assertRaises(VectorStoreClosedError):
                    store.upsert([_sample_record()])
                with self.assertRaises(VectorStoreClosedError):
                    store.delete(["event-1"])
                with self.assertRaises(VectorStoreClosedError):
                    store.search(_sample_query())
                with self.assertRaises(VectorStoreClosedError):
                    store.count()

        with ClusterVectorStore(SqliteVectorStore()) as store:
            store.upsert([_sample_record()])
            self.assertEqual(store.count(), 1)
        self.assertTrue(store.closed)
        with self.assertRaises(VectorStoreClosedError):
            store.search(_sample_query())

    def test_model_version_isolation_in_sqlite_store(self) -> None:
        model_v1 = _sample_model()
        model_v2 = _sample_model(model_version="2", preprocessing_version="prep-2")
        model_v3 = _sample_model(dimensions=4)
        with SqliteVectorStore() as store:
            store.upsert(
                [
                    _sample_record("event-1", model=model_v1),
                    _sample_record("event-1", model=model_v2),
                    VectorRecord(
                        event_id="event-1",
                        site_id="site-a",
                        camera_id="cam-a",
                        modality="thumbnail",
                        model=model_v3,
                        embedding=(0.0, 1.0, 0.0, 0.0),
                        event_time=100.0,
                    ),
                ]
            )
            self.assertEqual(store.count(), 3)
            self.assertEqual(store.count(model=model_v1), 1)
            self.assertEqual(store.count(model=model_v2), 1)
            self.assertEqual(store.count(model=model_v3), 1)
            result_v1 = store.search(_sample_query(model=model_v1))
            self.assertEqual(len(result_v1.matches), 1)
            self.assertEqual(result_v1.matches[0].model, model_v1)
            self.assertAlmostEqual(result_v1.matches[0].distance, 0.0)
            result_v2 = store.search(_sample_query(model=model_v2))
            self.assertEqual(len(result_v2.matches), 1)
            self.assertEqual(result_v2.matches[0].model, model_v2)
            self.assertEqual(store.delete(["event-1"], model=model_v2), 1)
            self.assertEqual(store.count(), 2)
            self.assertEqual(store.count(model=model_v2), 0)


if __name__ == "__main__":
    unittest.main()
