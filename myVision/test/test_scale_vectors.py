"""Tests for persisted vector records, time partitions, and migration 048."""

import datetime
import importlib.util
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

from peewee import IntegrityError, SqliteDatabase
from peewee_migrate import Router
from peewee_migrate.migrator import Migrator

from myVision.models import Event, EventVector
from myVision.scale import (
    ModelVersion,
    VectorDimensionError,
    VectorQuery,
    VectorRecord,
    VectorStoreError,
    time_partition_for_event,
    validate_vector_query,
    validate_vector_record,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
MIGRATION_NAME = "048_create_scale_vectors"
EVENT_VECTOR_COLUMNS = {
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
}
PRIMARY_KEY_COLUMNS = [
    "event_id",
    "modality",
    "model_id",
    "model_version",
    "dimensions",
    "preprocessing_version",
]
VECTOR_INDEXES = {
    "eventvector_time_partition": ["time_partition"],
    "eventvector_scope_time": ["site_id", "camera_id", "event_time"],
    "eventvector_model_identity": [
        "model_id",
        "model_version",
        "dimensions",
        "preprocessing_version",
    ],
}


def _load_migration() -> ModuleType:
    path = MIGRATIONS_DIR / f"{MIGRATION_NAME}.py"
    spec = importlib.util.spec_from_file_location(MIGRATION_NAME, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestScaleVectorMigration(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db_path = os.path.join(self._tempdir.name, "myVision.db")
        self.db = SqliteDatabase(self.db_path)
        self.addCleanup(self.db.close)

    def migrate(self) -> list[str]:
        return Router(self.db, migrate_dir=MIGRATIONS_DIR).run()

    def tables(self) -> set[str]:
        return set(self.db.get_tables())

    def _insert_event(self, camera: str) -> None:
        now = datetime.datetime(2026, 1, 1, 12, 0, 0)
        Event.create(
            id="event-1",
            label="person",
            camera=camera,
            start_time=now,
            end_time=now,
            top_score=0.9,
            score=0.9,
            false_positive=False,
            zones=[],
            thumbnail="",
            has_clip=True,
            has_snapshot=True,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data={},
        )

    def test_migration_creates_event_vector_table_and_indexes(self) -> None:
        applied = self.migrate()

        self.assertIn(MIGRATION_NAME, applied)
        self.assertIn("eventvector", self.tables())
        self.assertEqual(EventVector._meta.table_name, "eventvector")
        self.assertEqual(set(EventVector._meta.fields), EVENT_VECTOR_COLUMNS)

        columns = self.db.execute_sql('PRAGMA table_info("eventvector")').fetchall()
        self.assertEqual({row[1] for row in columns}, EVENT_VECTOR_COLUMNS)
        primary_key = [
            row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5] > 0
        ]
        self.assertEqual(primary_key, PRIMARY_KEY_COLUMNS)

        indexes = {
            row[1]
            for row in self.db.execute_sql(
                'PRAGMA index_list("eventvector")'
            ).fetchall()
        }
        self.assertTrue(set(VECTOR_INDEXES).issubset(indexes))
        for index_name, expected_columns in VECTOR_INDEXES.items():
            with self.subTest(index=index_name):
                info = self.db.execute_sql(
                    f'PRAGMA index_info("{index_name}")'
                ).fetchall()
                ordered = [row[2] for row in sorted(info, key=lambda row: row[0])]
                self.assertEqual(ordered, expected_columns)

    def test_existing_events_survive_vector_migration_upgrade(self) -> None:
        self.migrate()
        self.db.bind([Event, EventVector])
        self._insert_event("back")

        self.db.execute_sql('DROP TABLE IF EXISTS "eventvector"')
        self.db.execute_sql(
            "DELETE FROM migratehistory WHERE name = ?", (MIGRATION_NAME,)
        )

        applied = self.migrate()

        self.assertEqual(applied, [MIGRATION_NAME])
        self.assertIn("eventvector", self.tables())
        self.assertTrue(Event.select().where(Event.id == "event-1").exists())

        EventVector.create(
            event_id="event-1",
            site_id="site-a",
            camera_id="back",
            modality="thumbnail",
            model_id="clip",
            model_version="1",
            dimensions=3,
            preprocessing_version="prep-1",
            embedding=struct.pack("<3f", 1.0, 0.0, 0.0),
            event_time=100.0,
            label="person",
            attributes={"zone": "gate"},
            time_partition="1970-01-01",
        )
        persisted = EventVector.get(EventVector.event_id == "event-1")
        self.assertEqual(persisted.model_version, "1")
        self.assertEqual(persisted.attributes, {"zone": "gate"})

    def test_migration_sql_is_idempotent(self) -> None:
        self.migrate()
        module = _load_migration()

        for _ in range(2):
            migrator = Migrator(self.db)
            module.migrate(migrator, self.db)
            migrator()

        self.assertIn("eventvector", self.tables())

    def test_rollback_drops_only_event_vector_table(self) -> None:
        self.migrate()
        self.db.bind([Event, EventVector])
        self._insert_event("back")
        module = _load_migration()

        migrator = Migrator(self.db)
        module.rollback(migrator, self.db)
        migrator()

        self.assertNotIn("eventvector", self.tables())
        self.assertTrue(Event.select().where(Event.id == "event-1").exists())


class TestScaleVectorModel(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db = SqliteDatabase(os.path.join(self._tempdir.name, "myVision.db"))
        self.addCleanup(self.db.close)
        Router(self.db, migrate_dir=MIGRATIONS_DIR).run()
        self.db.bind([EventVector])

    def _create_vector(
        self,
        *,
        event_id: str = "event-1",
        modality: str = "thumbnail",
        model_id: str = "clip",
        model_version: str = "1",
        dimensions: int = 3,
        preprocessing_version: str = "prep-1",
        embedding: tuple[float, ...] = (1.0, 0.0, 0.0),
        label: str = "person",
        time_partition: str = "1970-01-01",
        event_time: float = 100.0,
    ) -> EventVector:
        return EventVector.create(
            event_id=event_id,
            site_id="site-a",
            camera_id="cam-a",
            modality=modality,
            model_id=model_id,
            model_version=model_version,
            dimensions=dimensions,
            preprocessing_version=preprocessing_version,
            embedding=struct.pack(f"<{dimensions}f", *embedding),
            event_time=event_time,
            label=label,
            attributes={"zone": "entry"},
            time_partition=time_partition,
        )

    @staticmethod
    def _get_vector(
        *,
        event_id: str = "event-1",
        modality: str = "thumbnail",
        model_version: str = "1",
        preprocessing_version: str = "prep-1",
    ) -> EventVector:
        return EventVector.get(
            (EventVector.event_id == event_id)
            & (EventVector.modality == modality)
            & (EventVector.model_id == "clip")
            & (EventVector.model_version == model_version)
            & (EventVector.dimensions == 3)
            & (EventVector.preprocessing_version == preprocessing_version)
        )

    def test_crud_roundtrip_and_model_version_isolation(self) -> None:
        self._create_vector(model_version="1", preprocessing_version="prep-1")
        self._create_vector(model_version="2", preprocessing_version="prep-2")
        self._create_vector(modality="description", model_version="1")

        self.assertEqual(EventVector.select().count(), 3)
        v1 = self._get_vector(model_version="1", preprocessing_version="prep-1")
        v2 = self._get_vector(model_version="2", preprocessing_version="prep-2")
        description = self._get_vector(
            modality="description", model_version="1", preprocessing_version="prep-1"
        )

        self.assertEqual(v1.site_id, "site-a")
        self.assertEqual(v1.camera_id, "cam-a")
        self.assertEqual(v1.model_id, "clip")
        self.assertEqual(v1.dimensions, 3)
        self.assertEqual(v1.label, "person")
        self.assertEqual(v1.attributes, {"zone": "entry"})
        self.assertEqual(v1.time_partition, "1970-01-01")
        self.assertEqual(struct.unpack("<3f", v1.embedding), (1.0, 0.0, 0.0))
        self.assertEqual(v2.preprocessing_version, "prep-2")
        self.assertEqual(description.modality, "description")

        v2.label = "vehicle"
        v2.save()
        self.assertEqual(
            self._get_vector(model_version="2", preprocessing_version="prep-2").label,
            "vehicle",
        )

        with self.assertRaises(IntegrityError):
            self._create_vector(model_version="1", preprocessing_version="prep-1")

        v1.delete_instance()
        self.assertEqual(EventVector.select().count(), 2)
        self.assertTrue(
            EventVector.select()
            .where(
                (EventVector.model_id == "clip") & (EventVector.model_version == "2")
            )
            .exists()
        )


class TestVectorPartitionAndValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.model = ModelVersion(
            model_id="clip",
            model_version="1",
            dimensions=3,
            preprocessing_version="prep-1",
        )

    def _record(self, **overrides: object) -> VectorRecord:
        values: dict[str, object] = {
            "event_id": "event-1",
            "site_id": "site-a",
            "camera_id": "cam-a",
            "modality": "thumbnail",
            "model": self.model,
            "embedding": (1.0, 0.0, 0.0),
            "event_time": 0.0,
        }
        values.update(overrides)
        return VectorRecord(**values)  # type: ignore[arg-type]

    def test_time_partition_is_derived_from_utc_event_day(self) -> None:
        moment = datetime.datetime(2026, 1, 2, 23, 30, tzinfo=datetime.UTC)
        self.assertEqual(time_partition_for_event(moment.timestamp()), "2026-01-02")
        self.assertEqual(time_partition_for_event(0.0), "1970-01-01")
        self.assertEqual(self._record().time_partition, "1970-01-01")
        self.assertEqual(
            self._record(time_partition="  ").time_partition,
            "1970-01-01",
        )
        self.assertEqual(
            self._record(time_partition="custom-window").time_partition,
            "custom-window",
        )

        with self.assertRaises(VectorStoreError):
            time_partition_for_event(float("nan"))
        with self.assertRaises(VectorStoreError):
            time_partition_for_event(float("inf"))

    def test_validation_requires_model_identity_and_preprocessing_version(self) -> None:
        validate_vector_record(self._record())
        validate_vector_query(
            VectorQuery(
                embedding=(1.0, 0.0, 0.0),
                model=self.model,
                modalities=frozenset({"thumbnail"}),
            )
        )

        for field in ("model_id", "model_version", "preprocessing_version"):
            with self.subTest(field=field):
                values = {
                    "model_id": "clip",
                    "model_version": "1",
                    "dimensions": 3,
                    "preprocessing_version": "prep-1",
                }
                values[field] = ""
                invalid_model = ModelVersion(**values)
                with self.assertRaises(VectorStoreError):
                    validate_vector_record(self._record(model=invalid_model))
                with self.assertRaises(VectorStoreError):
                    validate_vector_query(
                        VectorQuery(
                            embedding=(1.0, 0.0, 0.0),
                            model=invalid_model,
                            modalities=frozenset({"thumbnail"}),
                        )
                    )

        with self.assertRaises(VectorDimensionError):
            validate_vector_record(self._record(embedding=(1.0, 0.0)))

        invalid_record = self._record()
        object.__setattr__(invalid_record, "time_partition", "")
        with self.assertRaises(VectorStoreError):
            validate_vector_record(invalid_record)


if __name__ == "__main__":
    unittest.main()
