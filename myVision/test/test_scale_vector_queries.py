"""Tests for ACL-aware vector query filtering and candidate prefiltering."""

from __future__ import annotations

import re
import unittest

from myVision.embeddings import EmbeddingsContext
from myVision.scale.memory import InMemoryVectorStore
from myVision.scale.vector import (
    ModelVersion,
    VectorDimensionError,
    VectorFilter,
    VectorMatch,
    VectorQuery,
    VectorRecord,
    VectorSearchResult,
    VectorStoreError,
    encode_vector_cursor,
)
from myVision.scale.vector_query import (
    AuthorizedVectorSearch,
    InvalidVectorAccessError,
    VectorAccessScope,
    apply_vector_access_scope,
    search_authorized,
)
from myVision.scale.vector_store import InvalidVectorStoreError, SqliteVectorStore

MODEL = ModelVersion("embed", "1", 3, "prep-1")
QUERY_EMBEDDING = (1.0, 0.0, 0.0)
NEAR_EMBEDDING = (1.0, 0.0, 0.0)
FAR_EMBEDDING = (0.0, 1.0, 0.0)


def _record(
    event_id: str,
    *,
    camera: str = "front",
    site: str = "site-a",
    label: str = "person",
    attributes: dict[str, object] | None = None,
    embedding: tuple[float, ...] = NEAR_EMBEDDING,
    event_time: float = 100.0,
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id=site,
        camera_id=camera,
        modality="thumbnail",
        model=MODEL,
        embedding=embedding,
        event_time=event_time,
        label=label,
        attributes=attributes or {},
    )


def _query(
    *,
    filters: VectorFilter | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> VectorQuery:
    return VectorQuery(
        embedding=QUERY_EMBEDDING,
        model=MODEL,
        modalities=frozenset({"thumbnail"}),
        filters=filters or VectorFilter(),
        limit=limit,
        cursor=cursor,
    )


class _FakeDatabase:
    def __init__(self, rows: list[tuple[str, float]]) -> None:
        self.rows = sorted(rows, key=lambda row: (row[1], row[0]))
        self.queries: list[tuple[str, list[object]]] = []

    def execute_sql(self, sql: str, parameters: list[object]) -> _FakeCursor:
        self.queries.append((sql, parameters))
        match = re.search(r"k\s*=\s*(\d+)", sql)
        limit = int(match.group(1)) if match else len(self.rows)
        return _FakeCursor(self.rows[:limit])


class _FakeCursor:
    def __init__(self, rows: list[tuple[str, float]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[str, float]]:
        return list(self._rows)


class _SpyStore:
    def __init__(
        self,
        pages: dict[str | None, VectorSearchResult],
        *,
        calls: list[VectorQuery] | None = None,
    ) -> None:
        self.pages = pages
        self.calls = calls if calls is not None else []

    def search(self, query: VectorQuery) -> VectorSearchResult:
        self.calls.append(query)
        return self.pages.get(query.cursor, VectorSearchResult((), None))


class _CountStore:
    def __init__(self) -> None:
        self.search_calls = 0

    def search(self, query: VectorQuery) -> VectorSearchResult:
        self.search_calls += 1
        raise AssertionError("empty access scope should not query the store")


class TestVectorAccessScope(unittest.TestCase):
    def test_empty_acl_is_fail_closed(self) -> None:
        store = _SpyStore({})
        count_store = _CountStore()
        query = _query(limit=10)
        scope = VectorAccessScope()

        scoped = apply_vector_access_scope(query, scope)
        self.assertEqual(scoped.filters.camera_ids, frozenset())
        result = AuthorizedVectorSearch(count_store).search(query, scope)
        self.assertEqual(result.matches, ())
        self.assertIsNone(result.next_cursor)
        self.assertEqual(count_store.search_calls, 0)

        empty_site_scope = VectorAccessScope(
            allowed_cameras=frozenset({"front"}),
            allowed_sites=frozenset(),
        )
        result = search_authorized(store, query, empty_site_scope)
        self.assertEqual(result.matches, ())
        self.assertEqual(store.calls, [])

    def test_scope_intersects_filters_and_requested_scope(self) -> None:
        scope = VectorAccessScope(
            allowed_cameras=frozenset({"front", "back"}),
            allowed_sites=frozenset({"site-a", "site-b"}),
        )
        query = _query(
            filters=VectorFilter(
                camera_ids=frozenset({"front", "side"}),
                site_ids=frozenset({"site-a", "site-c"}),
                labels=frozenset({"person"}),
                start_time=10.0,
                end_time=20.0,
            )
        )

        scoped = apply_vector_access_scope(
            query,
            scope,
            requested_cameras=["back", "front"],
            requested_sites=["site-b", "site-a"],
        )
        self.assertEqual(scoped.filters.camera_ids, frozenset({"front"}))
        self.assertEqual(scoped.filters.site_ids, frozenset({"site-a"}))
        self.assertEqual(scoped.filters.labels, frozenset({"person"}))
        self.assertEqual(scoped.filters.start_time, 10.0)
        self.assertEqual(scoped.filters.end_time, 20.0)

        without_site_filter = apply_vector_access_scope(
            _query(), scope, requested_sites=["site-b"]
        )
        self.assertEqual(without_site_filter.filters.site_ids, frozenset({"site-b"}))
        unrestricted_scope = VectorAccessScope(
            allowed_cameras=frozenset({"front"}), allowed_sites=None
        )
        unrestricted = apply_vector_access_scope(_query(), unrestricted_scope)
        self.assertIsNone(unrestricted.filters.site_ids)
        self.assertEqual(unrestricted.filters.camera_ids, frozenset({"front"}))

    def test_invalid_scope_and_query_inputs_rejected(self) -> None:
        with self.assertRaises(InvalidVectorAccessError):
            VectorAccessScope(allowed_cameras="front")  # type: ignore[arg-type]
        with self.assertRaises(InvalidVectorAccessError):
            VectorAccessScope(allowed_cameras=frozenset({""}))
        with self.assertRaises(InvalidVectorAccessError):
            VectorAccessScope(allowed_sites=["site-a", "  "])
        with self.assertRaises(InvalidVectorAccessError):
            apply_vector_access_scope(
                _query(), VectorAccessScope(), requested_cameras=[""]
            )
        scope = VectorAccessScope(allowed_cameras=frozenset({"front"}))
        with self.assertRaises(InvalidVectorAccessError):
            apply_vector_access_scope(object(), scope)  # type: ignore[arg-type]
        with self.assertRaises(InvalidVectorAccessError):
            apply_vector_access_scope(_query(), object())  # type: ignore[arg-type]
        with self.assertRaises(VectorDimensionError):
            apply_vector_access_scope(
                VectorQuery(
                    embedding=(1.0, 0.0),
                    model=MODEL,
                    modalities=frozenset({"thumbnail"}),
                ),
                scope,
            )
        with self.assertRaises(InvalidVectorAccessError):
            AuthorizedVectorSearch(object())  # type: ignore[arg-type]

    def test_authorized_search_blocks_unfiltered_unseen_results(self) -> None:
        query = _query(limit=10)
        spy = _SpyStore({})
        store = InMemoryVectorStore()
        store.upsert(
            [
                _record(
                    "secret",
                    camera="secret",
                    embedding=NEAR_EMBEDDING,
                ),
                _record(
                    "allowed",
                    camera="front",
                    embedding=(0.5, 0.5, 0.0),
                ),
            ]
        )
        scope = VectorAccessScope(allowed_cameras=frozenset({"front"}))
        result = search_authorized(store, query, scope)
        self.assertEqual([match.event_id for match in result.matches], ["allowed"])
        self.assertEqual(spy.calls, [])


class TestFilterPushdownAndStarvation(unittest.TestCase):
    def test_closer_unauthorized_or_filtered_results_never_starve_authorized(
        self,
    ) -> None:
        cases = [
            (
                "acl",
                VectorAccessScope(
                    allowed_cameras=frozenset({"front"}),
                ),
                _query(limit=100),
            ),
            (
                "camera",
                VectorAccessScope(allowed_cameras=frozenset({"front", "secret"})),
                _query(
                    filters=VectorFilter(camera_ids=frozenset({"front"})),
                    limit=100,
                ),
            ),
            (
                "site",
                VectorAccessScope(allowed_cameras=frozenset({"front", "secret"})),
                _query(
                    filters=VectorFilter(site_ids=frozenset({"site-a"})),
                    limit=100,
                ),
            ),
            (
                "label",
                VectorAccessScope(allowed_cameras=frozenset({"front", "secret"})),
                _query(
                    filters=VectorFilter(labels=frozenset({"person"})),
                    limit=100,
                ),
            ),
            (
                "time",
                VectorAccessScope(allowed_cameras=frozenset({"front", "secret"})),
                _query(
                    filters=VectorFilter(start_time=99.0, end_time=101.0),
                    limit=100,
                ),
            ),
            (
                "attribute",
                VectorAccessScope(allowed_cameras=frozenset({"front", "secret"})),
                _query(
                    filters=VectorFilter(attributes={"safe": True}),
                    limit=100,
                ),
            ),
        ]
        for name, scope, query in cases:
            with self.subTest(case=name):
                sqlite_store = SqliteVectorStore(":memory:")
                try:
                    stores: list[InMemoryVectorStore | SqliteVectorStore] = [
                        InMemoryVectorStore(),
                        sqlite_store,
                    ]
                    for store in stores:
                        records: list[VectorRecord] = [
                            _record(
                                f"crowd-{index}",
                                camera="secret",
                                site="site-secret",
                                label="car",
                                attributes={"safe": False},
                                embedding=NEAR_EMBEDDING,
                                event_time=50.0,
                            )
                            for index in range(130)
                        ]
                        records.append(
                            _record(
                                "wanted",
                                camera="front",
                                site="site-a",
                                label="person",
                                attributes={"safe": True},
                                embedding=FAR_EMBEDDING,
                                event_time=100.0,
                            )
                        )
                        store.upsert(records)
                        result = search_authorized(store, query, scope)
                        self.assertEqual(
                            [match.event_id for match in result.matches],
                            ["wanted"],
                        )
                        self.assertTrue(
                            all(
                                match.event_id != "crowd-0"
                                and match.event_id != "secret"
                                for match in result.matches
                            )
                        )
                finally:
                    sqlite_store.close()

    def test_typed_attribute_and_scope_filters_match_across_adapters(self) -> None:
        records = [
            _record(
                "int-value",
                label="person",
                attributes={
                    "count": 1,
                    "flag": True,
                    "score": 1.0,
                    "name": "alice",
                    "meta": {"b": 2, "a": 1},
                    "tags": ["x", "y"],
                    "empty": None,
                },
                event_time=100.0,
            ),
            _record(
                "bool-value",
                label="car",
                attributes={"count": True, "flag": False, "score": 2.0},
                event_time=200.0,
            ),
            _record(
                "float-value",
                label="car",
                attributes={"count": 1.0, "flag": True, "score": 1.0},
                event_time=300.0,
            ),
            _record(
                "other-site",
                camera="back",
                site="site-b",
                label="person",
                attributes={"count": 1},
                event_time=100.0,
            ),
        ]
        filters_cases = [
            (
                VectorFilter(site_ids=frozenset({"site-a"})),
                {"int-value", "bool-value", "float-value"},
            ),
            (VectorFilter(camera_ids=frozenset({"back"})), {"other-site"}),
            (VectorFilter(labels=frozenset({"car"})), {"bool-value", "float-value"}),
            (
                VectorFilter(start_time=150.0, end_time=250.0),
                {"bool-value"},
            ),
            (VectorFilter(attributes={"count": 1}), {"int-value", "other-site"}),
            (VectorFilter(attributes={"count": True}), {"bool-value"}),
            (VectorFilter(attributes={"count": 1.0}), {"float-value"}),
            (VectorFilter(attributes={"flag": True}), {"int-value", "float-value"}),
            (VectorFilter(attributes={"score": 1.0}), {"int-value", "float-value"}),
            (VectorFilter(attributes={"name": "alice"}), {"int-value"}),
            (
                VectorFilter(attributes={"meta": {"a": 1, "b": 2}}),
                {"int-value"},
            ),
            (VectorFilter(attributes={"tags": ["x", "y"]}), {"int-value"}),
            (VectorFilter(attributes={"empty": None}), {"int-value"}),
            (
                VectorFilter(
                    attributes={"count": 1, "name": "alice"},
                ),
                {"int-value"},
            ),
            (
                VectorFilter(
                    site_ids=frozenset({"site-a"}),
                    camera_ids=frozenset({"front"}),
                    labels=frozenset({"person"}),
                ),
                {"int-value"},
            ),
        ]
        for filters, expected in filters_cases:
            with self.subTest(filters=filters):
                for store in self._stores():
                    store.upsert(records)
                    result = store.search(_query(filters=filters, limit=100))
                    self.assertEqual(
                        {match.event_id for match in result.matches},
                        expected,
                        f"adapter={type(store).__name__}",
                    )
                    store.delete([record.event_id for record in records])

    def _stores(self) -> list[InMemoryVectorStore | SqliteVectorStore]:
        sqlite_store = SqliteVectorStore(":memory:")
        self.addCleanup(sqlite_store.close)
        return [InMemoryVectorStore(), sqlite_store]

    def test_sqlite_query_pushes_filters_into_where_clause(self) -> None:
        store = SqliteVectorStore(":memory:")
        self.addCleanup(store.close)
        statements: list[str] = []
        store._connection.set_trace_callback(statements.append)
        store.upsert(
            [
                _record(
                    "near-wrong",
                    label="car",
                    attributes={"safe": False},
                    event_time=50.0,
                ),
                _record(
                    "wanted",
                    label="person",
                    attributes={"safe": True},
                    embedding=(0.5, 0.5, 0.0),
                    event_time=100.0,
                ),
            ]
        )
        statements.clear()
        result = store.search(
            _query(
                filters=VectorFilter(
                    site_ids=frozenset({"site-a"}),
                    camera_ids=frozenset({"front"}),
                    labels=frozenset({"person"}),
                    attributes={"safe": True},
                    start_time=10.0,
                    end_time=200.0,
                ),
                limit=100,
            )
        )
        self.assertEqual([match.event_id for match in result.matches], ["wanted"])
        select_statements = [
            statement for statement in statements if 'FROM "eventvector"' in statement
        ]
        self.assertEqual(len(select_statements), 1)
        sql = select_statements[0]
        for clause in (
            "site_id IN",
            "camera_id IN",
            "label IN",
            "json_type(attributes,",
            "json_extract(attributes,",
            "event_time >=",
            "event_time <=",
        ):
            self.assertIn(clause, sql)

    def test_cursor_pagination_is_stable_and_complete(self) -> None:
        records = [
            _record(
                f"event-{index}",
                embedding=(1.0, 0.01 * index, 0.0),
                event_time=100.0 + index,
            )
            for index in range(7)
        ]
        for store in self._stores():
            store.upsert(records)
            seen: list[str] = []
            cursor = None
            while True:
                result = store.search(_query(limit=3, cursor=cursor))
                seen.extend(match.event_id for match in result.matches)
                cursor = result.next_cursor
                if cursor is None:
                    break
            self.assertEqual(seen, [f"event-{index}" for index in range(7)])

    def test_attribute_filter_validation_and_bad_cursors(self) -> None:
        for store in self._stores():
            with self.assertRaises(InvalidVectorStoreError):
                store.search(_query(filters=VectorFilter(attributes={"": 1})))
            with self.assertRaises(InvalidVectorStoreError):
                store.search(
                    _query(filters=VectorFilter(attributes={"bad": float("nan")}))
                )
            with self.assertRaises(VectorStoreError):
                store.search(_query(cursor="not-a-cursor"))


class TestAuthorizedVectorSearchDefense(unittest.TestCase):
    def test_leaky_store_is_paged_until_authorized_matches_found(self) -> None:
        scope = VectorAccessScope(
            allowed_cameras=frozenset({"front"}),
            allowed_sites=frozenset({"site-a"}),
        )
        unauthorized = VectorMatch(
            event_id="secret",
            modality="thumbnail",
            distance=0.0,
            model=MODEL,
            site_id="site-a",
            camera_id="secret",
            event_time=100.0,
            label="person",
        )
        allowed_a = VectorMatch(
            event_id="allowed-a",
            modality="thumbnail",
            distance=0.1,
            model=MODEL,
            site_id="site-a",
            camera_id="front",
            event_time=100.0,
            label="person",
        )
        allowed_b = VectorMatch(
            event_id="allowed-b",
            modality="thumbnail",
            distance=0.2,
            model=MODEL,
            site_id="site-a",
            camera_id="front",
            event_time=101.0,
            label="person",
        )
        leaked_page = VectorSearchResult(
            matches=(unauthorized, allowed_a), next_cursor="page-2"
        )
        second_page = VectorSearchResult(
            matches=(allowed_b, unauthorized), next_cursor=None
        )
        spy = _SpyStore({None: leaked_page, "page-2": second_page})
        searcher = AuthorizedVectorSearch(spy)
        query = _query(limit=1)
        result = searcher.search(query, scope)
        self.assertEqual([match.event_id for match in result.matches], ["allowed-a"])
        self.assertIsNotNone(result.next_cursor)
        self.assertEqual([call.cursor for call in spy.calls], [None, "page-2"])
        self.assertEqual(spy.calls[0].filters.camera_ids, frozenset({"front"}))
        self.assertEqual(spy.calls[0].filters.site_ids, frozenset({"site-a"}))
        self.assertEqual(
            result.next_cursor,
            encode_vector_cursor(0.1, "allowed-a", "thumbnail"),
        )

    def test_leaky_store_respects_requested_camera_filter(self) -> None:
        scope = VectorAccessScope(allowed_cameras=frozenset({"front", "back"}))
        out_of_request = VectorMatch(
            event_id="back-event",
            modality="thumbnail",
            distance=0.0,
            model=MODEL,
            site_id="site-a",
            camera_id="back",
            event_time=100.0,
        )
        allowed = VectorMatch(
            event_id="front-event",
            modality="thumbnail",
            distance=0.1,
            model=MODEL,
            site_id="site-a",
            camera_id="front",
            event_time=100.0,
        )
        spy = _SpyStore(
            {
                None: VectorSearchResult((out_of_request, allowed), None),
            }
        )
        result = search_authorized(
            spy,
            _query(limit=5),
            scope,
            requested_cameras=["front"],
        )
        self.assertEqual([match.event_id for match in result.matches], ["front-event"])


class TestLegacyFilteredCandidateExpansion(unittest.TestCase):
    def _context(self, db: _FakeDatabase) -> EmbeddingsContext:
        context = EmbeddingsContext.__new__(EmbeddingsContext)
        context.db = db
        return context

    def test_filtered_search_expands_past_unauthorized_top_100(self) -> None:
        rows = [(f"crowd-{index}", 0.01 + index * 0.001) for index in range(130)]
        rows.append(("allowed", 0.9))
        db = _FakeDatabase(rows)
        context = self._context(db)
        context.candidate_limit = 100

        result = context._search_vector_candidates(
            "vec_thumbnails", "thumbnail_embedding", b"embedding", ["allowed"]
        )

        self.assertEqual(result, [("allowed", 0.9)])
        self.assertEqual(len(db.queries), 2)
        self.assertIn("k = 100", db.queries[0][0])
        self.assertIn("k = 200", db.queries[1][0])
        self.assertNotIn("IN (", db.queries[0][0])
        self.assertEqual(db.queries[0][1], [b"embedding"])

    def test_filtered_search_returns_multiple_allowed_and_stops_when_exhausted(
        self,
    ) -> None:
        rows = [(f"crowd-{index}", 0.01 + index * 0.001) for index in range(105)]
        rows.extend([("allowed-a", 0.8), ("allowed-b", 0.7), ("allowed-c", 0.6)])
        db = _FakeDatabase(rows)
        context = self._context(db)
        context.candidate_limit = 100

        result = context._search_vector_candidates(
            "vec_descriptions",
            "description_embedding",
            b"embedding",
            ["allowed-b", "allowed-a"],
        )

        self.assertEqual(result, [("allowed-b", 0.7), ("allowed-a", 0.8)])
        self.assertEqual(len(db.queries), 2)
        self.assertEqual(
            context._search_vector_candidates(
                "vec_descriptions", "description_embedding", b"embedding", []
            ),
            [],
        )
        self.assertEqual(len(db.queries), 2)

    def test_filtered_search_deduplicates_and_removes_default_top_100_cap(
        self,
    ) -> None:
        rows = [
            ("same", 0.4),
            ("same", 0.2),
            ("other", 0.1),
        ] + [(f"crowd-{index}", 0.5 + index) for index in range(110)]
        db = _FakeDatabase(rows)
        context = self._context(db)

        result = context._search_vector_candidates(
            "vec_thumbnails", "thumbnail_embedding", b"embedding", ["same"]
        )
        self.assertEqual(result, [("same", 0.2)])

        db_default = _FakeDatabase(rows)
        default_context = self._context(db_default)
        default_result = default_context._search_vector_candidates(
            "vec_thumbnails", "thumbnail_embedding", b"embedding"
        )
        self.assertEqual(len(default_result), 112)
        self.assertEqual(len(db_default.queries), 1)
        self.assertIn("k = 500", db_default.queries[0][0])
        self.assertEqual(db_default.queries[0][1], [b"embedding"])

    def test_configured_candidate_limit_above_100_is_used(self) -> None:
        rows = [(f"event-{index:03d}", 0.01 + index * 0.001) for index in range(650)]
        db = _FakeDatabase(rows)
        context = self._context(db)
        context.candidate_limit = 600

        result = context._search_vector_candidates(
            "vec_thumbnails", "thumbnail_embedding", b"embedding"
        )
        self.assertEqual(len(result), 600)
        self.assertIn("k = 600", db.queries[0][0])

        db_expanded = _FakeDatabase(rows)
        expanded_context = self._context(db_expanded)
        expanded_context.candidate_limit = 700
        expanded = expanded_context._search_vector_candidates(
            "vec_thumbnails", "thumbnail_embedding", b"embedding"
        )
        self.assertEqual(len(expanded), 650)
        self.assertIn("k = 700", db_expanded.queries[0][0])
        self.assertIn("ORDER BY distance, id", db_expanded.queries[0][0])

    def test_candidate_limit_argument_validated(self) -> None:
        rows = [("allowed", 0.1)]
        context = self._context(_FakeDatabase(rows))
        with self.assertRaises(ValueError):
            context._search_vector_candidates(
                "vec_thumbnails",
                "thumbnail_embedding",
                b"embedding",
                ["allowed"],
                candidate_limit=0,
            )
        with self.assertRaises(ValueError):
            context._search_vector_candidates(
                "vec_thumbnails",
                "thumbnail_embedding",
                b"embedding",
                ["allowed"],
                candidate_limit=True,  # type: ignore[arg-type]
            )
        result = context._search_vector_candidates(
            "vec_thumbnails",
            "thumbnail_embedding",
            b"embedding",
            ["allowed"],
            candidate_limit=150,
        )
        self.assertEqual(result, [("allowed", 0.1)])


if __name__ == "__main__":
    unittest.main()
