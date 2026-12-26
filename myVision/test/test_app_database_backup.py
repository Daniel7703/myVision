"""Tests for the database backup path derivation."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from myVision.app import database_backup_path, migrate_legacy_database_path
from myVision.config.database import DatabaseConfig
from myVision.const import CONFIG_DIR, DEFAULT_DB_PATH


class TestDatabaseBackupPath(unittest.TestCase):
    def test_default_database_keeps_backup_db(self) -> None:
        self.assertEqual(
            database_backup_path("/config/myVision.db"), "/config/backup.db"
        )

    def test_renamed_database_backs_up_next_to_it(self) -> None:
        self.assertEqual(
            database_backup_path("/config/myVision.db"), "/config/backup.db"
        )

    def test_relative_database_path(self) -> None:
        self.assertEqual(database_backup_path("myVision.db"), "backup.db")

    def test_backup_is_never_the_database_itself(self) -> None:
        """A database named anything else must not be copied onto itself."""
        for db_path in (
            "/config/myVision.db",
            "/config/myVision.db",
            "/media/frigate/data/my.db",
            "/config/myVision.db/data.db",
            "myVision.db",
        ):
            with self.subTest(db_path=db_path):
                self.assertNotEqual(database_backup_path(db_path), db_path)


class TestDefaultDatabasePath(unittest.TestCase):
    def test_default_database_path(self) -> None:
        self.assertEqual(CONFIG_DIR, "/config")
        self.assertEqual(DEFAULT_DB_PATH, "/config/myVision.db")
        database = DatabaseConfig()
        self.assertEqual(database.path, "/config/myVision.db")
        self.assertNotIn("path", database.model_fields_set)

    def test_explicit_database_path_is_recorded(self) -> None:
        database = DatabaseConfig(path="/tmp/custom.db")
        self.assertIn("path", database.model_fields_set)


class TestLegacyDatabaseMigration(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "myVision.db"
        self.legacy_path = self.root / ("frigate" + ".db")

    def _config(self, path: Path, explicit: bool = False) -> SimpleNamespace:
        return SimpleNamespace(
            database=SimpleNamespace(
                path=str(path),
                model_fields_set={"path"} if explicit else set(),
            )
        )

    def test_renames_legacy_database_and_sidecars(self) -> None:
        self.legacy_path.write_bytes(b"database")
        Path(f"{self.legacy_path}-wal").write_bytes(b"wal")
        Path(f"{self.legacy_path}-shm").write_bytes(b"shm")

        migrate_legacy_database_path(self._config(self.db_path))

        self.assertFalse(self.legacy_path.exists())
        self.assertFalse(Path(f"{self.legacy_path}-wal").exists())
        self.assertFalse(Path(f"{self.legacy_path}-shm").exists())
        self.assertEqual(self.db_path.read_bytes(), b"database")
        self.assertEqual(Path(f"{self.db_path}-wal").read_bytes(), b"wal")
        self.assertEqual(Path(f"{self.db_path}-shm").read_bytes(), b"shm")
        self.assertEqual(
            database_backup_path(str(self.db_path)),
            str(self.root / "backup.db"),
        )

    def test_only_existing_sidecars_are_renamed(self) -> None:
        self.legacy_path.write_bytes(b"database")
        Path(f"{self.legacy_path}-wal").write_bytes(b"wal")

        migrate_legacy_database_path(self._config(self.db_path))

        self.assertEqual(self.db_path.read_bytes(), b"database")
        self.assertEqual(Path(f"{self.db_path}-wal").read_bytes(), b"wal")
        self.assertFalse(Path(f"{self.db_path}-shm").exists())

    def test_missing_databases_leave_default_path_unchanged(self) -> None:
        migrate_legacy_database_path(self._config(self.db_path))

        self.assertFalse(self.db_path.exists())
        self.assertFalse(self.legacy_path.exists())

    def test_explicit_path_is_not_renamed(self) -> None:
        self.legacy_path.write_bytes(b"legacy")

        migrate_legacy_database_path(self._config(self.db_path, explicit=True))

        self.assertTrue(self.legacy_path.exists())
        self.assertFalse(self.db_path.exists())

    def test_both_databases_exist_keeps_both_and_warns(self) -> None:
        self.legacy_path.write_bytes(b"legacy")
        self.db_path.write_bytes(b"current")

        with self.assertLogs("myVision.app", level="WARNING") as logs:
            migrate_legacy_database_path(self._config(self.db_path))

        self.assertEqual(self.legacy_path.read_bytes(), b"legacy")
        self.assertEqual(self.db_path.read_bytes(), b"current")
        output = "\n".join(logs.output)
        self.assertIn("legacy database file was not migrated", output)
        self.assertIn(str(self.db_path), output)
        self.assertIn(str(self.legacy_path), output)
