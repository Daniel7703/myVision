"""Tests for scale topology persistence models and migration."""

import datetime
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

from peewee import SqliteDatabase
from peewee_migrate import Router
from peewee_migrate.migrator import Migrator

from myVision.models import (
    CameraPlacement,
    CapacityBudget,
    EdgeNode,
    Event,
    NodeLease,
    Site,
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
MIGRATION_NAME = "047_create_scale_topology"
TOPOLOGY_TABLES = {
    "site",
    "edgenode",
    "cameraplacement",
    "nodelease",
    "capacitybudget",
}


def _load_migration() -> ModuleType:
    path = MIGRATIONS_DIR / f"{MIGRATION_NAME}.py"
    spec = importlib.util.spec_from_file_location(MIGRATION_NAME, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestScaleTopologyMigration(unittest.TestCase):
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

    def test_migration_creates_topology_tables(self) -> None:
        applied = self.migrate()

        self.assertIn(MIGRATION_NAME, applied)
        self.assertTrue(TOPOLOGY_TABLES.issubset(self.tables()))

    def test_camera_groups_is_not_persisted_in_topology_models(self) -> None:
        for model in (Site, EdgeNode, CameraPlacement, NodeLease, CapacityBudget):
            self.assertNotIn("camera_groups", model._meta.fields)

    def test_existing_camera_events_survive_upgrade(self) -> None:
        self.migrate()
        self.db.bind([Event, Site, CameraPlacement])
        self._insert_event("back")

        for table in sorted(TOPOLOGY_TABLES):
            self.db.execute_sql(f'DROP TABLE IF EXISTS "{table}"')
        self.db.execute_sql(
            "DELETE FROM migratehistory WHERE name = ?", (MIGRATION_NAME,)
        )

        applied = self.migrate()

        self.assertEqual(applied, [MIGRATION_NAME])
        self.assertTrue(TOPOLOGY_TABLES.issubset(self.tables()))
        self.assertTrue(Event.select().where(Event.id == "event-1").exists())

        now = datetime.datetime(2026, 1, 1, 12, 0, 0)
        Site.create(site_id="site-a", name="Site A", created_at=now, updated_at=now)
        CameraPlacement.create(
            camera_id="back",
            site_id="site-a",
            node_id="edge-1",
            epoch=1,
            created_at=now,
            updated_at=now,
        )
        placement = CameraPlacement.get(CameraPlacement.camera_id == "back")
        self.assertEqual(placement.site_id, "site-a")
        self.assertEqual(placement.node_id, "edge-1")

    def test_migration_sql_is_idempotent(self) -> None:
        self.migrate()
        module = _load_migration()

        for _ in range(2):
            migrator = Migrator(self.db)
            module.migrate(migrator, self.db)
            migrator()

        self.assertTrue(TOPOLOGY_TABLES.issubset(self.tables()))


class TestScaleTopologyCrud(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.db = SqliteDatabase(os.path.join(self._tempdir.name, "myVision.db"))
        self.addCleanup(self.db.close)
        Router(self.db, migrate_dir=MIGRATIONS_DIR).run()
        self.models = [Site, EdgeNode, CameraPlacement, NodeLease, CapacityBudget]
        self.db.bind(self.models)
        self.now = datetime.datetime(2026, 1, 1, 12, 0, 0)
        self.later = self.now + datetime.timedelta(hours=1)

    def test_crud_roundtrip_for_topology_models(self) -> None:
        Site.create(
            site_id="site-a",
            name="Site A",
            semantic_search_enabled=True,
            retention_days=90,
            created_at=self.now,
            updated_at=self.now,
        )
        EdgeNode.create(
            node_id="edge-1",
            site_id="site-a",
            version="1.2.3",
            capabilities=["gpu", "npu"],
            healthy=True,
            cordoned=False,
            draining=False,
            registered_at=self.now,
            last_heartbeat_at=self.now,
            updated_at=self.now,
        )
        CameraPlacement.create(
            camera_id="front-gate",
            site_id="site-a",
            node_id="edge-1",
            epoch=3,
            lease_expires_at=self.later,
            created_at=self.now,
            updated_at=self.now,
        )
        NodeLease.create(
            node_id="edge-1",
            lease_token="lease-abc",
            epoch=3,
            expires_at=self.later,
            last_heartbeat_at=self.now,
            released=False,
            updated_at=self.now,
        )
        CapacityBudget.create(
            scope_type="global",
            scope_id="default",
            max_cameras=1000,
            max_event_rate=2000000.0,
            max_embedding_rate=1000.0,
            max_storage_bytes=10**12,
            max_accelerator_slots=4,
            reserved_ratio=0.3,
            updated_at=self.now,
        )
        CapacityBudget.create(
            scope_type="site",
            scope_id="site-a",
            max_cameras=120,
            reserved_ratio=0.25,
            updated_at=self.now,
        )

        site = Site.get_by_id("site-a")
        self.assertTrue(site.semantic_search_enabled)
        self.assertEqual(site.retention_days, 90)

        node = EdgeNode.get_by_id("edge-1")
        self.assertEqual(node.capabilities, ["gpu", "npu"])
        self.assertTrue(node.healthy)

        placement = CameraPlacement.get_by_id("front-gate")
        self.assertEqual(placement.epoch, 3)
        self.assertEqual(placement.site_id, "site-a")
        self.assertEqual(placement.node_id, "edge-1")

        lease = NodeLease.get_by_id("edge-1")
        self.assertEqual(lease.lease_token, "lease-abc")
        self.assertFalse(lease.released)

        global_budget = CapacityBudget.get(
            (CapacityBudget.scope_type == "global")
            & (CapacityBudget.scope_id == "default")
        )
        self.assertEqual(global_budget.max_cameras, 1000)
        self.assertEqual(global_budget.max_storage_bytes, 10**12)
        site_budget = CapacityBudget.get(
            (CapacityBudget.scope_type == "site")
            & (CapacityBudget.scope_id == "site-a")
        )
        self.assertEqual(site_budget.max_cameras, 120)
        self.assertEqual(site_budget.reserved_ratio, 0.25)

        node.cordoned = True
        node.updated_at = self.later
        node.save()
        placement.node_id = None
        placement.epoch += 1
        placement.save()
        lease.released = True
        lease.save()

        self.assertTrue(EdgeNode.get_by_id("edge-1").cordoned)
        self.assertIsNone(CameraPlacement.get_by_id("front-gate").node_id)
        self.assertEqual(CameraPlacement.get_by_id("front-gate").epoch, 4)
        self.assertTrue(NodeLease.get_by_id("edge-1").released)
